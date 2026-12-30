"""Business logic: families (sessions), photos, crops, orders, printing, retention."""
import json
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from PIL import Image, ImageCms, ImageOps

from . import config, db, imaging, mockups, printing, template
from .events import hub

STATUS_LABELS = {"new": "Νέα", "in_production": "Σε παραγωγή", "ready": "Έτοιμη",
                 "delivered": "Παραδόθηκε", "cancelled": "Ακυρώθηκε"}
_bg = ThreadPoolExecutor(max_workers=2, thread_name_prefix="render")
_render_locks = {}
_render_guard = threading.Lock()
try:
    SRGB = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
except Exception:  # pragma: no cover
    SRGB = None


class Conflict(Exception):
    """Operation not allowed in the current state (shown to the operator)."""


class NotFound(Exception):
    pass


# ------------------------------------------------------------------ paths

def session_dir(sid):
    return config.SESSIONS_DIR / f"s{sid:06d}"


def photo_paths(photo):
    d = session_dir(photo["session_id"])
    pid = photo["id"]
    return {"work": d / f"p{pid}_work.jpg", "disp": d / f"p{pid}_disp.jpg", "thumb": d / f"p{pid}_thumb.jpg",
            "orig": d / f"p{pid}_orig.jpg", "renders": d / "renders"}


def order_dir(number):
    return config.ORDERS_DIR / f"{number:04d}"


# ------------------------------------------------------------------ sessions

def active_session_id():
    return db.kv_get("active_session_id")


def get_photo(pid):
    p = db.q1("SELECT * FROM photos WHERE id=? AND deleted=0", (pid,))
    if not p:
        raise NotFound("Η φωτογραφία δεν βρέθηκε")
    return p


def get_session_row(sid):
    s = db.q1("SELECT * FROM sessions WHERE id=?", (sid,))
    if not s:
        raise NotFound("Η συνεδρία δεν βρέθηκε")
    return s


def new_session(keep_tv=False):
    """keep_tv: the previous family is still deciding in its own window: the TV keeps showing its products."""
    with db.transaction():
        prev = active_session_id()
        if prev:
            s = db.q1("SELECT * FROM sessions WHERE id=?", (prev,))
            if s and s["status"] in ("capturing", "confirmed"):
                db.ex("UPDATE sessions SET status='closed' WHERE id=?", (prev,))
        num = (db.q1("SELECT MAX(number) AS m FROM sessions")["m"] or 0) + 1
        sid = db.ex("INSERT INTO sessions(number, created_at, status) VALUES(?,?, 'capturing')", (num, db.now()))
        db.kv_set("active_session_id", sid)
    if not keep_tv:
        set_tv("idle")
    hub.notify("session", session_id=sid)
    return session_payload(sid)


def activate_session(sid):
    s = get_session_row(sid)
    if s["status"] == "purged":
        raise Conflict("Οι φωτογραφίες αυτής της οικογένειας έχουν διαγραφεί")
    with db.transaction():
        if s["status"] == "closed":
            db.ex("UPDATE sessions SET status=? WHERE id=?",
                  ("confirmed" if s["confirmed_at"] and s["selected_photo_id"] else "capturing", sid))
        db.kv_set("active_session_id", sid)
    hub.notify("session", session_id=sid)
    return session_payload(sid)


def _swap(q):
    q = dict(q)
    w, h = q["canvas_mm"]
    q["canvas_mm"] = [h, w]
    if q.get("photo_box_mm"):
        x, y, bw, bh = q["photo_box_mm"]
        q["photo_box_mm"] = [y, x, bh, bw]
    q["sizes"] = [{"w": z["h"], "h": z["w"], "price": z["price"]} for z in q.get("sizes") or []]
    return q


def orient_to(q, photo):
    """Products marked orient=photo (the 10x15 print) turn to the photo: portrait photo -> portrait print."""
    if q.get("orient") != "photo" or not photo or not photo.get("width") or not photo.get("height"):
        return q
    w, h = q["canvas_mm"]
    return _swap(q) if (photo["height"] > photo["width"]) != (h > w) else q


def family_product(sid, p, photo=None):
    """The product as this family will get it: its own template choice (🎄 checkbox) and photo orientation."""
    q = dict(p)
    if sid:
        row = db.q1("SELECT template FROM session_products WHERE session_id=? AND product_key=?", (sid, p["key"]))
        if row is not None:
            q["template"] = row["template"] or None
    return orient_to(q, photo)


def session_payload(sid):
    s = get_session_row(sid)
    photos = db.q("SELECT * FROM photos WHERE session_id=? AND deleted=0 ORDER BY seq", (sid,))
    prods = config.load_products()
    out = dict(s)
    out["active"] = active_session_id() == sid
    out["photos"] = [{"id": p["id"], "seq": p["seq"], "width": p["width"], "height": p["height"],
                      "thumb": f"/media/thumb/{p['id']}", "display": f"/media/photo/{p['id']}"} for p in photos]
    out["products"] = []
    sel = s["selected_photo_id"] if s["confirmed_at"] else None
    selphoto = next((ph for ph in photos if ph["id"] == sel), None) if sel else None
    for base in prods["products"]:
        p = family_product(sid, base, selphoto)
        item = {"key": p["key"], "name": p["name"], "price": p["price"], "printer": p["printer"],
                "enabled": p.get("enabled", True), "aspect": imaging.product_aspect(p), "shape": p.get("shape"),
                "width": p["canvas_mm"][0], "height": p["canvas_mm"][1], "sizes": p.get("sizes") or [],
                "template": bool(p.get("template")), "template_key": p.get("template") or "",
                "style": family_style(sid, base["key"], base), "auto_print": bool(p.get("auto_print"))}
        if sel:
            crop = get_crop(sel, p)
            item["crop"] = crop
            item["preview"] = f"/media/preview/{sel}/{p['key']}?h={imaging.crop_hash(p, crop)}"
        out["products"].append(item)
    out["currency"] = prods.get("currency", "€")
    order = db.q1("SELECT * FROM orders WHERE session_id=? AND status!='cancelled' ORDER BY id DESC", (sid,))
    out["order"] = order_payload(order["id"]) if order else None
    return out


# ------------------------------------------------------------------ photos

def add_photo(sid, raw: bytes, from_phone=True):
    """from_phone: the iPhone may only add to the family being photographed now (no mixing).
    From the MacBook (⤓ Από αρχείο) the operator picks the family window, so any family is fine."""
    if not raw or len(raw) > 60 * 1024 * 1024:
        raise Conflict("Μη έγκυρο αρχείο")
    s = get_session_row(sid)
    if from_phone and active_session_id() != sid:
        raise Conflict("Η οικογένεια άλλαξε στο MacBook – η φωτογραφία ΔΕΝ αποθηκεύτηκε")
    if s["status"] == "purged" or s["confirmed_at"] or s["locked"]:
        raise Conflict("Η φωτογραφία της οικογένειας έχει ήδη επιβεβαιωθεί/κλειδωθεί")
    with db.transaction():
        seq = (db.q1("SELECT MAX(seq) AS m FROM photos WHERE session_id=?", (sid,))["m"] or 0) + 1
        pid = db.ex("INSERT INTO photos(session_id, seq, created_at) VALUES(?,?,?)", (sid, seq, db.now()))
    photo = {"id": pid, "session_id": sid}
    paths = photo_paths(photo)
    session_dir(sid).mkdir(parents=True, exist_ok=True)
    try:
        w, h = imaging.import_photo(raw, paths["work"], paths["thumb"], paths["disp"],
                                    config.load_settings().get("enhance", "normal"), paths["orig"])
    except Exception:
        db.ex("DELETE FROM photos WHERE id=?", (pid,))
        raise Conflict("Το αρχείο δεν είναι αναγνωρίσιμη φωτογραφία")
    db.ex("UPDATE photos SET width=?, height=? WHERE id=?", (w, h, pid))
    hub.notify("photo", session_id=sid, photo_id=pid)
    _bg.submit(_prepare_photo, pid)  # faces + previews ready before the operator clicks
    return {"id": pid, "seq": seq}


def _prepare_photo(pid):
    try:
        photo = get_photo(pid)
        faces(photo)
        for p in config.load_products()["products"]:
            if p.get("enabled", True):
                preview_path(pid, p["key"])
    except Exception as e:  # never crash the worker
        print("prepare_photo error", pid, e)


def faces(photo):
    if photo.get("faces_json") is not None:
        return json.loads(photo["faces_json"])
    f = imaging.detect_faces(photo_paths(photo)["disp"])
    db.ex("UPDATE photos SET faces_json=? WHERE id=?", (json.dumps(f), photo["id"]))
    photo["faces_json"] = json.dumps(f)
    return f


def delete_photo(pid):
    photo = get_photo(pid)
    s = get_session_row(photo["session_id"])
    if s["locked"] or (s["confirmed_at"] and s["selected_photo_id"] == pid):
        raise Conflict("Η φωτογραφία είναι επιβεβαιωμένη/κλειδωμένη")
    db.ex("UPDATE photos SET deleted=1 WHERE id=?", (pid,))
    for k, path in photo_paths(photo).items():
        if k != "renders" and path.exists():
            path.unlink()
    hub.notify("photo", session_id=s["id"])


# ------------------------------------------------------------------ crops & previews

def get_crop(pid, p):
    row = db.q1("SELECT cx, cy, zoom FROM crops WHERE photo_id=? AND product_key=?", (pid, p["key"]))
    if row:
        return {"cx": row["cx"], "cy": row["cy"], "zoom": row["zoom"], "manual": True}
    photo = get_photo(pid)
    c = imaging.auto_crop(photo["width"], photo["height"], imaging.product_aspect(p), faces(photo))
    c["manual"] = False
    return c


def set_crop(pid, key, crop):
    photo = get_photo(pid)
    s = get_session_row(photo["session_id"])
    if s["locked"]:
        raise Conflict("Η παραγγελία έχει καταχωρηθεί – το κάδρο είναι κλειδωμένο")
    if crop is None:
        db.ex("DELETE FROM crops WHERE photo_id=? AND product_key=?", (pid, key))
    else:
        c = {"cx": min(20, max(-20, float(crop["cx"]))), "cy": min(20, max(-20, float(crop["cy"]))),   # <0 or >1: photo smaller than the frame, moved to a side
             "zoom": min(imaging.ZOOM_MAX, max(imaging.ZOOM_MIN, float(crop["zoom"])))}
        db.ex("INSERT INTO crops(photo_id, product_key, cx, cy, zoom) VALUES(?,?,?,?,?) "
              "ON CONFLICT(photo_id, product_key) DO UPDATE SET cx=excluded.cx, cy=excluded.cy, zoom=excluded.zoom",
              (pid, key, c["cx"], c["cy"], c["zoom"]))
    hub.notify("session", session_id=s["id"])
    if tv_state().get("session_id") == s["id"]:
        hub.notify("tv")


def preview_path(pid, key):
    p = config.product_map().get(key)
    if not p:
        raise NotFound("Άγνωστο προϊόν")
    photo = get_photo(pid)
    p = family_product(photo["session_id"], p, photo)
    crop = get_crop(pid, p)
    h = imaging.crop_hash(p, crop)
    rdir = photo_paths(photo)["renders"]
    path = rdir / f"{pid}_{key}_{h}.png"
    if path.exists():
        return path
    with _render_guard:
        lock = _render_locks.setdefault(str(path), threading.Lock())
    with lock:
        if not path.exists():
            rdir.mkdir(parents=True, exist_ok=True)
            img = Image.open(photo_paths(photo)["disp"]).convert("RGB")
            out = mockups.render_preview(img, p, crop)
            tmp = path.with_suffix(".tmp.png")
            out.save(tmp, "PNG", compress_level=3)
            tmp.replace(path)
    return path


# ------------------------------------------------------------------ confirm / TV

def confirm(sid, pid):
    s = get_session_row(sid)
    photo = get_photo(pid)
    if photo["session_id"] != sid:
        raise Conflict("Η φωτογραφία ανήκει σε άλλη οικογένεια")
    if s["locked"]:
        return change_order_photo(sid, pid)
    for p in config.load_products()["products"]:   # make sure every preview exists before the TV asks
        if p.get("enabled", True):
            preview_path(pid, p["key"])
    db.ex("UPDATE sessions SET selected_photo_id=?, confirmed_at=?, status='confirmed' WHERE id=?",
          (pid, db.now(), sid))
    _bg.submit(_safe_auto_print, sid, pid)
    set_tv("products", session_id=sid)
    hub.notify("session", session_id=sid)
    return session_payload(sid)


def change_order_photo(sid, pid):
    """The family changed its mind after the order: another of its photos goes into the order.
    Every product of the order takes the new photo (with its own crop); the print files are made again."""
    s = get_session_row(sid)
    photo = get_photo(pid)
    if photo["session_id"] != sid:
        raise Conflict("Η φωτογραφία ανήκει σε άλλη οικογένεια")
    o = db.q1("SELECT * FROM orders WHERE session_id=? AND status!='cancelled' ORDER BY id DESC", (sid,))
    if not o:
        raise Conflict("Η οικογένεια δεν έχει παραγγελία")
    if o["purged"]:
        raise Conflict("Οι φωτογραφίες αυτής της παραγγελίας έχουν διαγραφεί (χρόνος διατήρησης)")
    if o["status"] == "delivered":
        raise Conflict("Η παραγγελία έχει παραδοθεί – η φωτογραφία δεν αλλάζει πια")
    if o["photo_id"] == pid:
        return session_payload(sid)
    for p in config.load_products()["products"]:   # the previews of the new photo, before the TV asks
        if p.get("enabled", True):
            preview_path(pid, p["key"])
    with _build_guard:
        lock = _build_locks.setdefault(o["id"], threading.Lock())
    with lock:
        with db.transaction():
            for it in db.q("SELECT id, product_key, product_json FROM order_items WHERE order_id=?", (o["id"],)):
                snap = orient_to(json.loads(it["product_json"]), photo)
                db.ex("UPDATE order_items SET crop_json=?, product_json=? WHERE id=?",
                      (json.dumps(get_crop(pid, snap)), json.dumps(snap), it["id"]))
            db.ex("UPDATE orders SET photo_id=?, updated_at=? WHERE id=?", (pid, db.now(), o["id"]))
            db.ex("UPDATE sessions SET selected_photo_id=? WHERE id=?", (pid, sid))
        _clear_print_files(o)
    _bg.submit(_safe_build, o["id"])
    _bg.submit(_safe_auto_print, sid, pid)
    hub.notify("order", order_id=o["id"])
    hub.notify("session", session_id=sid)
    if tv_state().get("session_id") == sid:
        hub.notify("tv")
    return session_payload(sid)


def family_style(sid, key, base):
    """The template style this family last chose for the product (kept while 🎄 is off)."""
    row = db.q1("SELECT template FROM session_products WHERE session_id=? AND product_key=?", (sid, key))
    return ((row["template"] if row and row["template"] else None) or db.kv_get(f"tplstyle:{sid}:{key}")
            or base.get("template") or "xmas")


def set_family_template(sid, key, on, style=None):
    """🎄 checkbox on a product card: this family's product with or without the Christmas template + logo.
    After the order the order's lines of that product change too and the print files are made again."""
    s = get_session_row(sid)
    base = config.product_map().get(key)
    if not base:
        raise NotFound("Άγνωστο προϊόν")
    if style not in (None, "") and style not in template.TEMPLATES:
        raise Conflict("Μη έγκυρο template")
    if not on:
        tpl = ""
    elif style:
        tpl = style
    else:
        tpl = family_style(sid, key, base)
    if tpl:
        db.kv_set(f"tplstyle:{sid}:{key}", tpl)
    o = db.q1("SELECT * FROM orders WHERE session_id=? AND status!='cancelled' ORDER BY id DESC", (sid,))
    if o and o["status"] == "delivered":
        raise Conflict("Η παραγγελία έχει παραδοθεί – δεν αλλάζει πια")
    if o and o["purged"]:
        raise Conflict("Οι φωτογραφίες αυτής της παραγγελίας έχουν διαγραφεί (χρόνος διατήρησης)")
    db.ex("INSERT INTO session_products(session_id, product_key, template) VALUES(?,?,?) "
          "ON CONFLICT(session_id, product_key) DO UPDATE SET template=excluded.template", (sid, key, tpl))
    if s["locked"] and o:
        with _build_guard:
            lock = _build_locks.setdefault(o["id"], threading.Lock())
        with lock:
            changed = False
            for it in db.q("SELECT id, product_json FROM order_items WHERE order_id=? AND product_key=?", (o["id"], key)):
                snap = json.loads(it["product_json"])
                snap["template"] = tpl or None
                db.ex("UPDATE order_items SET product_json=? WHERE id=?", (json.dumps(snap), it["id"]))
                changed = True
            if changed:
                db.ex("UPDATE orders SET updated_at=? WHERE id=?", (db.now(), o["id"]))
                _clear_print_files(o)
        if changed:
            _bg.submit(_safe_build, o["id"])
            hub.notify("order", order_id=o["id"])
    if s["confirmed_at"] and s["selected_photo_id"]:
        preview_path(s["selected_photo_id"], key)
    hub.notify("session", session_id=sid)
    if tv_state().get("session_id") == sid:
        hub.notify("tv")
    return session_payload(sid)


# ------------------------------------------------------------------ automatic print (10x15 photo)

_auto_locks = {}


def _safe_auto_print(sid, pid, only_key=None, force=False):
    try:
        return auto_print(sid, pid, only_key, force)
    except Exception as e:  # never crash the worker
        print("auto_print error", sid, pid, e)
        hub.notify("autoprint", session_id=sid, ok=False, message=f"Αυτόματη εκτύπωση: σφάλμα {e}")
        return []


def auto_print(sid, pid, only_key=None, force=False):
    """Products marked auto_print go to their printer as soon as the family's photo is confirmed.
    The same photo with the same frame is not printed twice by itself (force: print again)."""
    with _build_guard:
        lock = _auto_locks.setdefault(sid, threading.Lock())
    results = []
    with lock:
        s = get_session_row(sid)
        photo = get_photo(pid)
        settings = config.load_settings()
        for base in config.load_products()["products"]:
            if not base.get("enabled", True) or not base.get("auto_print"):
                continue
            if only_key and base["key"] != only_key:
                continue
            p = family_product(sid, base, photo)
            crop = get_crop(pid, p)
            sig = f"{pid}:{p['key']}:{imaging.crop_hash(p, crop)}"
            done = db.kv_get(f"autoprint:{sid}", [])
            if sig in done and not force:
                continue
            pcfg = settings["printers"].get(p["printer"], config.PRINTER_DEFAULTS)
            dpi = int(pcfg.get("dpi", 300))
            img = Image.open(photo_paths(photo)["work"]).convert("RGB")
            piece = imaging.render_print_piece(img, p, crop, dpi)
            sheet = config.SHEETS_MM.get(pcfg.get("sheet", "A4"), config.SHEETS_MM["A4"])
            margin, gap = float(pcfg.get("margin_mm", 0)), float(pcfg.get("gap_mm", 0))
            layout, size, warnings = imaging.pack_sheets([(p["name"], piece)], sheet, margin, gap, dpi)
            name = f"{p['name']} #{s['number']:04d}"
            if not layout:
                ok, msg, pdf = False, f"δεν χωράει στο φύλλο {pcfg.get('sheet')}", ""
            else:
                pages = imaging.compose_sheets(layout, size, dpi, pcfg.get("cut_marks", False), gap,
                                               f"Family #{s['number']:04d}" if margin >= 4.5 else "")
                d = session_dir(sid) / "autoprint"
                d.mkdir(parents=True, exist_ok=True)
                pdf = d / f"{p['key']}_p{pid}.pdf"
                imaging.save_pdf(pages, pdf, dpi)
                ok, msg = printing.send(pdf, pcfg)
            db.ex("INSERT INTO print_jobs(order_id, printer, file, created_at, ok, message) VALUES(NULL,?,?,?,?,?)",
                  (p["printer"], str(pdf), db.now(), 1 if ok else 0, f"#{s['number']:04d} {p['key']}: {msg}"))
            if ok:
                db.kv_set(f"autoprint:{sid}", done + [sig])
            label = pcfg.get("label") or p["printer"]
            text = (f"📸 {name}: στάλθηκε στον {label}" if ok and pcfg.get("mode") == "direct"
                    else f"📸 {name}: {msg}" if ok else f"📸 {name} ΔΕΝ τυπώθηκε: {msg}")
            hub.notify("autoprint", session_id=sid, ok=ok, message=text)
            results.append({"key": p["key"], "ok": ok, "message": text, "file": str(pdf)})
    return results


def _clear_print_files(o):
    """Old print files no longer match the order."""
    d = order_dir(o["number"])
    if d.exists():
        for f in d.iterdir():
            if f.suffix.lower() in (".pdf", ".png") or f.name == "info.json":
                f.unlink()


def unconfirm(sid):
    s = get_session_row(sid)
    if s["locked"]:
        raise Conflict("Η οικογένεια έχει παραγγελία – η φωτογραφία είναι κλειδωμένη")
    db.ex("UPDATE sessions SET confirmed_at=NULL, status='capturing' WHERE id=?", (sid,))
    if tv_state().get("session_id") == sid:
        set_tv("idle")
    hub.notify("session", session_id=sid)
    return session_payload(sid)


def tv_state():
    return db.kv_get("tv", {"mode": "idle"})


def set_tv(mode, **extra):
    st = dict(extra, mode=mode, ts=time.time())
    db.kv_set("tv", st)
    hub.notify("tv")


def tv_payload():
    st = tv_state()
    settings = config.load_settings()
    prods = config.load_products()
    out = {"mode": st["mode"], "tv": settings["tv"], "currency": prods.get("currency", "€"), "ts": st.get("ts"),
           "products": [{"key": p["key"], "name": p["name"], "price": p["price"]}
                        for p in prods["products"] if p.get("enabled", True)]}
    sid = st.get("session_id")
    if st["mode"] in ("products", "thanks") and sid:
        s = db.q1("SELECT * FROM sessions WHERE id=?", (sid,))
        if not s or not s["confirmed_at"] or s["status"] == "purged":
            out["mode"] = "idle"
            return out
        out["number"] = s["number"]
        photo = get_photo(s["selected_photo_id"])
        for item in out["products"]:
            p = family_product(sid, config.product_map()[item["key"]], photo)
            crop = get_crop(s["selected_photo_id"], p)
            item["preview"] = f"/media/preview/{s['selected_photo_id']}/{p['key']}?h={imaging.crop_hash(p, crop)}"
        if st["mode"] == "thanks":
            o = db.q1("SELECT * FROM orders WHERE session_id=? AND status!='cancelled' ORDER BY id DESC", (sid,))
            if o:
                out["ordered"] = [i["product_key"] for i in db.q("SELECT product_key FROM order_items WHERE order_id=?", (o["id"],))]
    return out


# ------------------------------------------------------------------ orders

def sized_product(p, w, h):
    """Copy of the product at another size (custom size of one order line)."""
    q = dict(p)
    q["canvas_mm"] = [w, h]
    if p.get("photo_box_mm"):
        _, _, bw, bh = p["photo_box_mm"]
        bw, bh = min(bw, w), min(bh, h)
        q["photo_box_mm"] = [round((w - bw) / 2, 2), round((h - bh) / 2, 2), bw, bh]
    if q.get("shape") == "rounded":
        q["corner_mm"] = min(q.get("corner_mm") or 0, min(w, h) / 2)
    return q


def size_label(w, h):
    return f"{w:g}×{h:g}"


def _clean_lines(items, keep=None, sid=None, photo=None):
    """[(product snapshot, qty, unit price, name)] from what the operator chose.
    An item: {key, qty, width?, height?, price?}. Without width/height: the product's normal size.
    keep: {(key, w, h): (product_json, crop_json)} of an order being edited (sizes and crops stay as printed)."""
    pm = config.product_map()
    settings = config.load_settings()
    out = []
    for it in items:
        qty = int(it.get("qty", 0) or 0)
        if qty <= 0:
            continue
        p = pm.get(it.get("key"))
        if not p:
            raise Conflict(f"Άγνωστο προϊόν {it.get('key')}")
        if sid:
            p = family_product(sid, p, photo)
        w0, h0 = p["canvas_mm"]
        w = _num(it.get("width", w0) or w0, f"{p['name']}: πλάτος", 5, 400)
        h = _num(it.get("height", h0) or h0, f"{p['name']}: ύψος", 5, 400)
        prev = (keep or {}).get((p["key"], w, h))
        if prev:
            snap = prev[0]
        else:
            snap = p if (w, h) == (w0, h0) else sized_product(p, w, h)
            pcfg = settings["printers"].get(snap["printer"], config.PRINTER_DEFAULTS)
            sheet = config.SHEETS_MM.get(pcfg.get("sheet", "A4"), config.SHEETS_MM["A4"])
            ok, (uw, uh) = imaging.fits_sheet(snap, sheet, float(pcfg.get("margin_mm", 5)))
            if not ok:
                raise Conflict(f"{p['name']} {size_label(w, h)} mm δεν χωράει στο φύλλο (μέγιστο {uw:g} × {uh:g} mm)")
        preset = next((z for z in p.get("sizes") or [] if (z["w"], z["h"]) == (w, h)), None)
        default_price = p["price"] if (w, h) == (w0, h0) else (preset["price"] if preset else p["price"])
        price = _num(it["price"], f"{p['name']}: τιμή", 0, 9999) if it.get("price") not in (None, "") else default_price
        name = p["name"] if (w, h) == (w0, h0) else f"{p['name']} {size_label(w, h)}"
        out.append((snap, min(qty, 99), price, name, prev[1] if prev else None))
    if not out:
        raise Conflict("Δεν επιλέχθηκε κανένα προϊόν")
    return out


def _insert_lines(oid, pid, lines):
    for snap, q, price, name, crop_json in lines:
        if crop_json is None:
            crop_json = json.dumps(get_crop(pid, snap))
        db.ex("INSERT INTO order_items(order_id, product_key, product_name, qty, unit_price, printer, crop_json,"
              " product_json) VALUES(?,?,?,?,?,?,?,?)",
              (oid, snap["key"], name, q, price, snap["printer"], crop_json, json.dumps(snap)))


def create_order(sid, items, customer_name="", notes="", consent=False):
    settings = config.load_settings()
    if settings["require_consent"] and not consent:
        raise Conflict("Επιβεβαιώστε ότι ο γονέας ενημερώθηκε για τη χρήση των φωτογραφιών")
    s = get_session_row(sid)
    if not s["confirmed_at"] or not s["selected_photo_id"]:
        raise Conflict("Πρώτα επιβεβαιώστε φωτογραφία")
    lines = _clean_lines(items, sid=sid, photo=get_photo(s["selected_photo_id"]))
    with db.transaction():
        s = get_session_row(sid)
        if not s["confirmed_at"] or not s["selected_photo_id"]:
            raise Conflict("Πρώτα επιβεβαιώστε φωτογραφία")
        if db.q1("SELECT id FROM orders WHERE session_id=? AND status!='cancelled'", (sid,)):
            raise Conflict("Υπάρχει ήδη παραγγελία για αυτή την οικογένεια")
        pid = s["selected_photo_id"]
        total = round(sum(price * q for _, q, price, _, _ in lines), 2)
        oid = db.ex("INSERT INTO orders(number, session_id, photo_id, created_at, status, customer_name, notes, total,"
                    " consent, updated_at) VALUES(?,?,?,?, 'new', ?,?,?,?,?)",
                    (s["number"], sid, pid, db.now(), (customer_name or "").strip()[:80], (notes or "").strip()[:500],
                     total, 1 if consent else 0, db.now()))
        _insert_lines(oid, pid, lines)
        # lock: this family's photo and crops can no longer change
        db.ex("UPDATE sessions SET locked=1, status='ordered' WHERE id=?", (sid,))
    tv = tv_state()
    if tv.get("mode") == "idle" or tv.get("session_id") == sid:   # never cover another family on the TV
        set_tv("thanks", session_id=sid)
    _bg.submit(_safe_build, oid)
    hub.notify("order", order_id=oid)
    hub.notify("session", session_id=sid)
    return order_payload(oid)


def _safe_build(oid):
    try:
        build_print_files(oid)
        hub.notify("order", order_id=oid)
    except Exception as e:
        print("build_print_files error", oid, e)


def update_order(oid, items, customer_name=None, notes=None):
    """Change the products of an order already placed: add, remove, change quantity or size.
    Lines that stay the same keep the size and crop they were ordered with; the print files are made again."""
    o = _order_row(oid)
    if o["status"] == "cancelled":
        raise Conflict("Η παραγγελία είναι ακυρωμένη")
    if o["purged"]:
        raise Conflict("Οι φωτογραφίες αυτής της παραγγελίας έχουν διαγραφεί (χρόνος διατήρησης)")
    old = db.q("SELECT * FROM order_items WHERE order_id=?", (oid,))
    keep = {}
    for i in old:
        snap = json.loads(i["product_json"])
        keep[(i["product_key"], snap["canvas_mm"][0], snap["canvas_mm"][1])] = (snap, i["crop_json"])
    lines = _clean_lines(items, keep, o["session_id"], get_photo(o["photo_id"]))
    with _build_guard:
        lock = _build_locks.setdefault(oid, threading.Lock())
    with lock:
        with db.transaction():
            db.ex("DELETE FROM order_items WHERE order_id=?", (oid,))
            _insert_lines(oid, o["photo_id"], lines)
            total = round(sum(price * q for _, q, price, _, _ in lines), 2)
            upd = ["total=?", "updated_at=?"]
            args = [total, db.now()]
            if customer_name is not None:
                upd.append("customer_name=?"); args.append(str(customer_name).strip()[:80])
            if notes is not None:
                upd.append("notes=?"); args.append(str(notes).strip()[:500])
            db.ex(f"UPDATE orders SET {', '.join(upd)} WHERE id=?", (*args, oid))
        _clear_print_files(o)
    _bg.submit(_safe_build, oid)
    hub.notify("order", order_id=oid)
    hub.notify("session", session_id=o["session_id"])
    return order_payload(oid)


def cancel_order(oid):
    o = _order_row(oid)
    with db.transaction():
        db.ex("UPDATE orders SET status='cancelled', updated_at=? WHERE id=?", (db.now(), oid))
        db.ex("UPDATE sessions SET locked=0, status='confirmed' WHERE id=? AND status!='purged'", (o["session_id"],))
    hub.notify("order", order_id=oid)
    hub.notify("session", session_id=o["session_id"])
    return order_payload(oid)


def _order_row(oid):
    o = db.q1("SELECT * FROM orders WHERE id=?", (oid,))
    if not o:
        raise NotFound("Η παραγγελία δεν βρέθηκε")
    return o


def order_payload(oid):
    o = _order_row(oid)
    items = db.q("SELECT * FROM order_items WHERE order_id=? ORDER BY id", (oid,))
    out = dict(o)
    out["status_label"] = STATUS_LABELS.get(o["status"], o["status"])
    out["items"] = []
    for i in items:
        snap = json.loads(i["product_json"])
        out["items"].append({"key": i["product_key"], "name": i["product_name"], "qty": i["qty"],
                             "unit_price": i["unit_price"], "printer": i["printer"],
                             "width": snap["canvas_mm"][0], "height": snap["canvas_mm"][1]})
    out["printers"] = sorted({i["printer"] for i in items})
    out["thumb"] = None if o["purged"] else f"/media/thumb/{o['photo_id']}"
    d = order_dir(o["number"])
    out["files"] = sorted(f.name for f in d.iterdir()) if d.exists() else []
    out["jobs"] = db.q("SELECT printer, created_at, ok, message FROM print_jobs WHERE order_id=? ORDER BY id DESC LIMIT 10",
                       (oid,))
    return out


def list_orders(status=None, query=None, limit=300):
    sql, args = "SELECT id FROM orders WHERE 1=1", []
    if status:
        sql += " AND status=?"
        args.append(status)
    if query:
        sql += " AND (CAST(number AS TEXT) LIKE ? OR customer_name LIKE ?)"
        args += [f"%{query.lstrip('#').lstrip('0') or query}%", f"%{query}%"]
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    return [order_payload(r["id"]) for r in db.q(sql, args)]


def set_order_status(oid, status):
    if status not in STATUS_LABELS:
        raise Conflict("Μη έγκυρη κατάσταση")
    o = _order_row(oid)
    if status == "cancelled":
        return cancel_order(oid)
    if o["status"] == "cancelled":
        raise Conflict("Η παραγγελία είναι ακυρωμένη")
    db.ex("UPDATE orders SET status=?, updated_at=? WHERE id=?", (status, db.now(), oid))
    hub.notify("order", order_id=oid)
    return order_payload(oid)


_build_locks = {}
_build_guard = threading.Lock()


def build_print_files(oid):
    """Create exact-size piece PNGs and one PDF of packed sheets per printer.
    One build per order at a time: the background build after the order and a quick click on
    «Εκτύπωση» used to write the same PDF together on slower Macs."""
    with _build_guard:
        lock = _build_locks.setdefault(oid, threading.Lock())
    with lock:
        return _build_print_files(oid)


def _build_print_files(oid):
    o = _order_row(oid)
    if o["purged"]:
        raise Conflict("Οι φωτογραφίες αυτής της παραγγελίας έχουν διαγραφεί (χρόνος διατήρησης)")
    photo = get_photo(o["photo_id"])
    settings = config.load_settings()
    items = db.q("SELECT * FROM order_items WHERE order_id=? ORDER BY id", (oid,))
    d = order_dir(o["number"])
    d.mkdir(parents=True, exist_ok=True)
    img = Image.open(photo_paths(photo)["work"]).convert("RGB")
    result = {}
    by_printer = {}
    for idx, it in enumerate(items, 1):
        p = json.loads(it["product_json"])
        crop = json.loads(it["crop_json"])
        pcfg = settings["printers"].get(it["printer"], config.PRINTER_DEFAULTS)
        dpi = int(pcfg.get("dpi", 300))
        piece = imaging.render_print_piece(img, p, crop, dpi)
        imaging.save_atomic(d / f"{idx:02d}_{p['key']}.png",
                            lambda t: piece.save(t, "PNG", dpi=(dpi, dpi), icc_profile=SRGB))
        by_printer.setdefault(it["printer"], []).extend([(f"{p['name']} ({idx})", piece)] * it["qty"])
    for printer, pieces in by_printer.items():
        pcfg = settings["printers"].get(printer, config.PRINTER_DEFAULTS)
        dpi = int(pcfg.get("dpi", 300))
        sheet = config.SHEETS_MM.get(pcfg.get("sheet", "A4"), config.SHEETS_MM["A4"])
        layout, size, warnings = imaging.pack_sheets(pieces, sheet, float(pcfg["margin_mm"]), float(pcfg["gap_mm"]), dpi)
        pdf = d / f"{printer}.pdf"
        if layout:
            pages = imaging.compose_sheets(layout, size, dpi, pcfg.get("cut_marks", True), float(pcfg["gap_mm"]),
                                           f"Order #{o['number']:04d}  {printer}" if float(pcfg["margin_mm"]) >= 4.5 else "")
            imaging.save_pdf(pages, pdf, dpi)
        result[printer] = {"pdf": str(pdf) if layout else None, "sheets": len(layout), "warnings": warnings}
    (d / "info.json").write_text(json.dumps({"order": o["number"], "result": result}, ensure_ascii=False, indent=2))
    return result


def print_order(oid, printer):
    o = _order_row(oid)
    if o["status"] == "cancelled":
        raise Conflict("Η παραγγελία είναι ακυρωμένη")
    settings = config.load_settings()
    printers = [printer] if printer != "all" else order_payload(oid)["printers"]
    msgs, ok_all = [], True
    built = None
    with _build_guard:
        lock = _build_locks.setdefault(oid, threading.Lock())
    with lock:   # wait for a build of this order that is still running
        pass
    for pr in printers:
        pdf = order_dir(o["number"]) / f"{pr}.pdf"
        if not pdf.exists():
            built = built or build_print_files(oid)
        if not pdf.exists():
            info = (built or {}).get(pr, {})
            msgs.append(f"{pr}: δεν υπάρχουν προϊόντα για εκτύπωση {'; '.join(info.get('warnings', []))}")
            ok_all = False
            continue
        ok, msg = printing.send(pdf, settings["printers"].get(pr, {}))
        db.ex("INSERT INTO print_jobs(order_id, printer, file, created_at, ok, message) VALUES(?,?,?,?,?,?)",
              (oid, pr, str(pdf), db.now(), 1 if ok else 0, msg))
        msgs.append(f"{settings['printers'].get(pr, {}).get('label', pr)}: {msg}")
        ok_all = ok_all and ok
    if ok_all and o["status"] == "new":
        db.ex("UPDATE orders SET status='in_production', updated_at=? WHERE id=?", (db.now(), oid))
    hub.notify("order", order_id=oid)
    return {"ok": ok_all, "message": "\n".join(msgs), "order": order_payload(oid)}


def calibration(printer):
    settings = config.load_settings()
    pcfg = settings["printers"][printer]
    dpi = int(pcfg.get("dpi", 300))
    sheet = config.SHEETS_MM.get(pcfg.get("sheet", "A4"), config.SHEETS_MM["A4"])
    page = imaging.calibration_page(sheet, dpi, pcfg.get("label", printer))
    path = config.TMP_DIR / f"calibration_{printer}.pdf"
    imaging.save_pdf([page], path, dpi)
    ok, msg = printing.send(path, pcfg)
    return {"ok": ok, "message": msg, "file": str(path)}


# ------------------------------------------------------------------ privacy / retention

def purge_session(sid, reason="manual"):
    s = get_session_row(sid)
    shutil.rmtree(session_dir(sid), ignore_errors=True)
    with db.transaction():
        db.ex("UPDATE photos SET deleted=1 WHERE session_id=?", (sid,))
        db.ex("DELETE FROM crops WHERE photo_id IN (SELECT id FROM photos WHERE session_id=?)", (sid,))
        db.ex("UPDATE sessions SET status='purged', locked=1 WHERE id=?", (sid,))
        for o in db.q("SELECT id, number FROM orders WHERE session_id=?", (sid,)):
            shutil.rmtree(order_dir(o["number"]), ignore_errors=True)
            db.ex("UPDATE orders SET purged=1 WHERE id=?", (o["id"],))
        if active_session_id() == sid:
            db.kv_set("active_session_id", None)
    if tv_state().get("session_id") == sid:
        set_tv("idle")
    hub.notify("session", session_id=sid)
    hub.notify("order")
    return s["number"]


def run_retention():
    st = config.load_settings()
    now = db.now()
    purged = []
    active = active_session_id()
    cutoff_unordered = now - float(st["unordered_retention_hours"]) * 3600
    for s in db.q("SELECT id FROM sessions WHERE status IN ('capturing','confirmed','closed') AND created_at < ?",
                  (cutoff_unordered,)):
        if s["id"] != active and not db.q1("SELECT id FROM orders WHERE session_id=? AND status!='cancelled'", (s["id"],)):
            purged.append(purge_session(s["id"], "retention"))
    cutoff = now - float(st["retention_days"]) * 86400
    for o in db.q("SELECT DISTINCT session_id FROM orders WHERE purged=0 AND created_at < ?", (cutoff,)):
        purged.append(purge_session(o["session_id"], "retention"))
    # leftover temp files
    for f in config.TMP_DIR.glob("*"):
        if f.is_file() and f.stat().st_mtime < now - 86400:
            f.unlink(missing_ok=True)
    return purged


def stats():
    today0 = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))
    r = db.q1("SELECT COUNT(*) AS n, COALESCE(SUM(total),0) AS t FROM orders WHERE status!='cancelled' AND created_at>=?",
              (today0,))
    fam = db.q1("SELECT COUNT(*) AS n FROM sessions WHERE created_at>=?", (today0,))
    return {"orders_today": r["n"], "revenue_today": round(r["t"], 2), "families_today": fam["n"]}


# ------------------------------------------------------------------ product editor

SPEC_FIELDS = ("canvas_mm", "photo_box_mm", "bleed_mm", "shape", "corner_mm", "mirror", "template", "sizes", "auto_print")


def _num(v, name, lo, hi):
    try:
        x = float(str(v).replace(",", "."))
    except (TypeError, ValueError):
        raise Conflict(f"{name}: γράψτε έναν αριθμό")
    if not (lo <= x <= hi):
        raise Conflict(f"{name}: πρέπει να είναι από {lo:g} έως {hi:g}")
    return round(x, 2)


def clean_product(key, body):
    """Validate what the operator typed. Returns the full product dict (not saved)."""
    current = config.product_map().get(key)
    if not current:
        raise NotFound("Άγνωστο προϊόν")
    p = dict(current)
    if "name" in body:
        name = str(body["name"]).strip()[:40]
        if not name:
            raise Conflict("Το όνομα δεν μπορεί να είναι κενό")
        p["name"] = name
    if "price" in body:
        p["price"] = _num(body["price"], "Τιμή", 0, 9999)
    if "enabled" in body:
        p["enabled"] = bool(body["enabled"])
    w = _num(body.get("width", p["canvas_mm"][0]), "Πλάτος", 5, 400)
    h = _num(body.get("height", p["canvas_mm"][1]), "Ύψος", 5, 400)
    p["canvas_mm"] = [w, h]
    p["bleed_mm"] = _num(body.get("bleed", p.get("bleed_mm", 0)), "Περιθώριο ασφαλείας (bleed)", 0, 10)
    shape = body.get("shape", p.get("shape", "rect"))
    if shape not in imaging.SHAPES:
        raise Conflict("Μη έγκυρο σχήμα")
    p["shape"] = shape
    p["corner_mm"] = _num(body.get("corner", p.get("corner_mm", 0)), "Ακτίνα γωνιών", 0, min(w, h) / 2) if shape == "rounded" else 0
    p["mirror"] = bool(body.get("mirror", p.get("mirror", True)))
    tpl = body.get("template", p.get("template") or "")
    if tpl not in template.TEMPLATES:
        raise Conflict("Μη έγκυρο template")
    p["template"] = tpl or None
    if "auto_print" in body:
        p["auto_print"] = bool(body["auto_print"])
    if body.get("photo_mode", "part" if p.get("photo_box_mm") else "full") == "part":
        pw = _num(body.get("photo_width", (p.get("photo_box_mm") or [0, 0, w, h])[2]), "Πλάτος φωτογραφίας", 5, w)
        ph = _num(body.get("photo_height", (p.get("photo_box_mm") or [0, 0, w, h])[3]), "Ύψος φωτογραφίας", 5, h)
        p["photo_box_mm"] = [round((w - pw) / 2, 2), round((h - ph) / 2, 2), pw, ph]
    else:
        p["photo_box_mm"] = None
    pcfg = config.load_settings()["printers"].get(p["printer"], config.PRINTER_DEFAULTS)
    sheet = config.SHEETS_MM.get(pcfg.get("sheet", "A4"), config.SHEETS_MM["A4"])
    if "sizes" in body:
        sizes = []
        for z in body["sizes"] or []:
            if not str(z.get("width", "")).strip() and not str(z.get("height", "")).strip():
                continue
            zw = _num(z.get("width"), "Επιπλέον μέγεθος: πλάτος", 5, 400)
            zh = _num(z.get("height"), "Επιπλέον μέγεθος: ύψος", 5, 400)
            zp = _num(z.get("price", p["price"]), "Επιπλέον μέγεθος: τιμή", 0, 9999)
            if (zw, zh) == (w, h) or any((x["w"], x["h"]) == (zw, zh) for x in sizes):
                continue
            ok, (uw, uh) = imaging.fits_sheet(sized_product(p, zw, zh), sheet, float(pcfg.get("margin_mm", 5)))
            if not ok:
                raise Conflict(f"Το μέγεθος {size_label(zw, zh)} mm δεν χωράει στο φύλλο. Μέγιστο: {uw:g} × {uh:g} mm.")
            sizes.append({"w": zw, "h": zh, "price": zp})
        p["sizes"] = sizes[:12]
    ok, (uw, uh) = imaging.fits_sheet(p, sheet, float(pcfg.get("margin_mm", 5)))
    if not ok:
        b = p["bleed_mm"]
        raise Conflict(f"Το προϊόν με το bleed ({w + 2 * b:g} × {h + 2 * b:g} mm) δεν χωράει στο φύλλο "
                       f"{pcfg.get('sheet', 'A4')}. Μέγιστο: {uw:g} × {uh:g} mm.")
    return p


def save_product(key, body):
    p = clean_product(key, body)
    data = config.load_products()
    for i, q in enumerate(data["products"]):
        if q["key"] == key:
            q = dict(q)
            for k in ("name", "price", "enabled") + SPEC_FIELDS:
                if k in p:
                    q[k] = p[k]
            q.pop("preview_scale", None) if q.get("preview") == "magnet" else None
            data["products"][i] = q
    config.save_products(data)
    hub.notify("tv")
    hub.notify("settings")
    sid = active_session_id()
    if sid:
        hub.notify("session", session_id=sid)
    return config.product_map()[key]


def reset_product_size(key):
    d = config.default_product(key)
    if not d:
        raise NotFound("Άγνωστο προϊόν")
    return save_product(key, {"width": d["canvas_mm"][0], "height": d["canvas_mm"][1], "bleed": d.get("bleed_mm", 0),
                              "shape": d.get("shape", "rect"), "corner": d.get("corner_mm", 0),
                              "mirror": d.get("mirror", True),
                              "photo_mode": "part" if d.get("photo_box_mm") else "full",
                              "photo_width": (d.get("photo_box_mm") or [0, 0, 0, 0])[2],
                              "photo_height": (d.get("photo_box_mm") or [0, 0, 0, 0])[3]})


def latest_photo():
    """The confirmed photo of the active family, else of the most recent family that still has one."""
    sid = active_session_id()
    rows = []
    if sid:
        rows = db.q("SELECT selected_photo_id FROM sessions WHERE id=? AND confirmed_at IS NOT NULL AND status!='purged'", (sid,))
    if not rows:
        rows = db.q("SELECT selected_photo_id FROM sessions WHERE confirmed_at IS NOT NULL AND status!='purged' "
                    "ORDER BY id DESC LIMIT 1")
    if not rows or not rows[0]["selected_photo_id"]:
        return None
    try:
        return get_photo(rows[0]["selected_photo_id"])
    except NotFound:
        return None


def _sample_image(use_photo, size="disp"):
    if use_photo:
        ph = latest_photo()
        if not ph:
            raise Conflict("Δεν υπάρχει ακόμη επιβεβαιωμένη φωτογραφία – χρησιμοποιήστε το δοκιμαστικό μοτίβο")
        return Image.open(photo_paths(ph)[size]).convert("RGB")
    return imaging.test_pattern()


def enhance_preview_jpg(level):
    """Settings: the latest photo as taken (left) and with the chosen enhancement (right)."""
    if level not in imaging.ENHANCE_LEVELS:
        raise Conflict("Άγνωστο επίπεδο βελτίωσης")
    ph = latest_photo()
    if not ph:
        rows = db.q("SELECT id, session_id FROM photos WHERE deleted=0 ORDER BY id DESC LIMIT 1")
        ph = dict(rows[0]) if rows else None
    if not ph:
        raise Conflict("Δεν υπάρχει ακόμη φωτογραφία. Τραβήξτε μία με το iPhone και ξαναδοκιμάστε.")
    paths = photo_paths(ph)
    src = paths["orig"] if paths["orig"].exists() else paths["disp"]   # photos before v0.7.1: not enhanced
    before = Image.open(src).convert("RGB")
    before.thumbnail((900, 900), Image.LANCZOS)
    after = imaging.enhance(before, level)
    gap = 16
    out = Image.new("RGB", (before.width * 2 + gap, before.height), (255, 255, 255))
    out.paste(before, (0, 0))
    out.paste(after, (before.width + gap, 0))
    import io
    buf = io.BytesIO()
    out.save(buf, "JPEG", quality=85)
    return buf.getvalue()


def product_preview_png(key, body):
    """Live preview for the editor (values not saved yet)."""
    p = clean_product(key, body)
    img = _sample_image(bool(body.get("use_photo")))
    out = mockups.render_preview(img, p, {"cx": 0.5, "cy": 0.5 if not body.get("use_photo") else 0.45, "zoom": 1.0})
    import io
    buf = io.BytesIO()
    out.save(buf, "PNG", compress_level=1)
    return buf.getvalue()


def test_print(key, body):
    """Print N copies of one product at its real size (test image or latest photo), with the cut line."""
    p = clean_product(key, body)
    copies = int(_num(body.get("copies", 1), "Αντίτυπα", 1, 40))
    use_photo = bool(body.get("use_photo"))
    settings = config.load_settings()
    pcfg = settings["printers"].get(p["printer"], config.PRINTER_DEFAULTS)
    dpi = int(pcfg.get("dpi", 300))
    img = _sample_image(use_photo, "work")
    w, h = p["canvas_mm"]
    piece = imaging.render_test_piece(p, dpi, img, f"{p['name']} {w:g}x{h:g} mm")
    sheet = config.SHEETS_MM.get(pcfg.get("sheet", "A4"), config.SHEETS_MM["A4"])
    layout, size, warnings = imaging.pack_sheets([(p["name"], piece)] * copies, sheet, float(pcfg["margin_mm"]),
                                                 float(pcfg["gap_mm"]), dpi)
    if not layout:
        raise Conflict("; ".join(warnings) or "Δεν χωράει στο φύλλο")
    pages = imaging.compose_sheets(layout, size, dpi, pcfg.get("cut_marks", True), float(pcfg["gap_mm"]),
                                   f"TEST {key} {w:g}x{h:g}mm bleed {p['bleed_mm']:g}mm mirror={'on' if p['mirror'] else 'off'}")
    path = config.TMP_DIR / f"test_{key}.pdf"
    imaging.save_pdf(pages, path, dpi)
    ok, msg = printing.send(path, pcfg)
    return {"ok": ok, "message": msg, "file": str(path), "sheets": len(pages)}


# ------------------------------------------------------------------ Christmas template (frame + logo)

def template_info():
    t = template.settings()
    lp = template.logo_path()
    return {"style": t["style"], "text": t["text"],
            "styles": {k: v["label"] for k, v in template.STYLES.items()},
            "logo": "user" if lp == template.user_logo_path() else ("bundled" if lp else None),
            "logo_version": int(lp.stat().st_mtime) if lp else 0}


def _template_changed():
    hub.notify("tv")
    hub.notify("settings")
    sid = active_session_id()
    if sid:
        hub.notify("session", session_id=sid)


def save_template_settings(body):
    upd = {}
    if "style" in body:
        if body["style"] not in template.STYLES:
            raise Conflict("Μη έγκυρο χρώμα")
        upd["style"] = body["style"]
    if "text" in body:
        upd["text"] = str(body["text"] or "").strip()[:40]
    config.save_settings({"template": upd})
    _template_changed()
    return template_info()


def save_logo(raw: bytes):
    """Store the shop logo (PNG with transparency is best; JPG works on the cream plate)."""
    import io
    if len(raw) > 25 * 1024 * 1024:
        raise Conflict("Το αρχείο είναι πολύ μεγάλο (μέγιστο 25 MB)")
    try:
        im = Image.open(io.BytesIO(raw))
        im.load()
    except Exception:
        raise Conflict("Δεν είναι εικόνα που μπορώ να ανοίξω. Στείλτε PNG ή JPG.")
    im = ImageOps.exif_transpose(im).convert("RGBA")
    im.thumbnail((2400, 2400), Image.LANCZOS)
    if not im.getchannel("A").point(lambda a: 255 if a > 8 else 0).getbbox():
        raise Conflict("Η εικόνα είναι εντελώς διάφανη")
    im = template.clean_logo(im)     # plain white background → transparent, margins trimmed
    path = template.user_logo_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp.png")
    im.save(tmp, "PNG")
    tmp.replace(path)
    _template_changed()
    return template_info()


def delete_logo():
    template.user_logo_path().unlink(missing_ok=True)
    _template_changed()
    return template_info()
