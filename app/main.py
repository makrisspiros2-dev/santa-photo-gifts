"""HTTP/WebSocket API and pages.

Security model
* Admin screen, TV screen, photos and print files: only from the MacBook itself (127.0.0.1).
* iPhone: only /phone and /api/phone/*, over HTTPS, with the pairing key from the QR code.
* /setup and /ca.crt: public on the booth Wi-Fi, to install the certificate on the iPhone once.
"""
import asyncio
import hmac
import io
from contextlib import asynccontextmanager

import qrcode
from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from . import VERSION, certs, config, db, imaging, netinfo, printing, service
from .events import hub

LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}
PUBLIC_PREFIXES = ("/setup", "/ca.crt", "/phone", "/api/phone/", "/static/phone/", "/favicon.ico")


@asynccontextmanager
async def lifespan(app):
    config.ensure_dirs()
    db.connect()
    hub.bind(asyncio.get_running_loop())
    task = asyncio.create_task(_retention_loop())
    yield
    task.cancel()


async def _retention_loop():
    while True:
        try:
            await asyncio.to_thread(service.run_retention)
        except Exception as e:  # pragma: no cover
            print("retention error", e)
        await asyncio.sleep(3600)


app = FastAPI(title="Santa Photo Gifts", version=VERSION, lifespan=lifespan, docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=str(config.STATIC_DIR)), name="static")


def is_local(client):
    return bool(client) and client.host in LOCAL_HOSTS


@app.middleware("http")
async def guard(request: Request, call_next):
    path = request.url.path
    if not is_local(request.client):
        if not path.startswith(PUBLIC_PREFIXES):
            return HTMLResponse("<h1>403</h1><p>Η σελίδα είναι διαθέσιμη μόνο από το MacBook.</p>", status_code=403)
        st = config.load_settings()
        if path.startswith(("/phone", "/api/phone/")) and st["phone_https"] and request.url.scheme != "https":
            if path == "/phone":
                host = request.url.hostname
                q = ("?" + request.url.query) if request.url.query else ""
                return RedirectResponse(f"https://{host}:{st['https_port']}/phone{q}")
            return JSONResponse({"detail": "Απαιτείται HTTPS"}, status_code=403)
    try:
        resp = await call_next(request)
    except service.Conflict as e:
        resp = JSONResponse({"detail": str(e)}, status_code=409)
    except service.NotFound as e:
        resp = JSONResponse({"detail": str(e)}, status_code=404)
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    if path.startswith(("/api/", "/media/")) or path in ("/", "/tv", "/phone", "/setup"):
        resp.headers.setdefault("Cache-Control", "no-store")
    elif path.startswith("/static/"):
        # always check with the server (ETag): after an upgrade the browser must not mix old and new files
        resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.exception_handler(service.Conflict)
async def _conflict(_, e):
    return JSONResponse({"detail": str(e)}, status_code=409)


@app.exception_handler(service.NotFound)
async def _notfound(_, e):
    return JSONResponse({"detail": str(e)}, status_code=404)


def _page(name):
    """HTML page with the version on its .js/.css links, so that after an upgrade the browser
    loads the new files and never mixes a new page with old cached code."""
    import re
    html = (config.STATIC_DIR / name).read_text(encoding="utf-8")
    html = re.sub(r'((?:src|href)="/static/[^"?]+\.(?:js|css))"', rf'\1?v={VERSION}"', html)
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


# ------------------------------------------------------------------ pages

@app.get("/")
def admin_page():
    return _page("admin.html")


@app.get("/tv")
def tv_page():
    return _page("tv.html")


@app.get("/phone")
def phone_page():
    return _page("phone/phone.html")


@app.get("/setup")
def setup_page():
    return _page("phone/setup.html")


@app.get("/setup/info")
def setup_info():
    st = config.load_settings()
    return {"phone_https": st["phone_https"], "https_port": st["https_port"]}


@app.get("/notice")
def notice_page():
    return _page("notice.html")


@app.get("/ca.crt")
def ca_cert():
    return Response(certs.ca_der(), media_type="application/x-x509-ca-cert",
                    headers={"Content-Disposition": 'attachment; filename="SantaPhotoGifts-CA.crt"'})


@app.get("/favicon.ico")
def favicon():
    return Response(status_code=204)


# ------------------------------------------------------------------ helpers

def urls():
    st = config.load_settings()
    ip = netinfo.primary_ip(st.get("lan_ip"))
    key = config.get_secret("phone_key")
    if st["phone_https"]:
        phone = f"https://{ip}:{st['https_port']}/phone?k={key}"
    else:
        phone = f"http://{ip}:{st['http_port']}/phone?k={key}"
    return {"ip": ip, "phone": phone, "setup": f"http://{ip}:{st['http_port']}/setup",
            "all_ips": netinfo.lan_ips(), "hostname": netinfo.local_hostname()}


def check_phone_key(key):
    if not key or not hmac.compare_digest(key, config.get_secret("phone_key")):
        raise HTTPException(401, "Το iPhone δεν είναι συνδεδεμένο. Σκανάρετε ξανά το QR από το MacBook.")


# ------------------------------------------------------------------ admin API

@app.get("/api/state")
def api_state(family: int = 0):
    """family: a window kept open for one family (Νέα οικογένεια → new window); else the family being photographed."""
    active = service.active_session_id()
    sid = family or active
    st = config.load_settings()
    session = service.session_payload(sid) if sid else None
    return {"version": VERSION, "session": session, "active_session_id": active,
            "active_number": service.get_session_row(active)["number"] if active else None,
            "active_session": session if sid == active else None,
            "printers": {k: v.get("label") or k for k, v in st["printers"].items()},
            "tv": service.tv_state(), "urls": urls(), "stats": service.stats(),
            "require_consent": st["require_consent"], "photos_per_session": st["photos_per_session"],
            "phone_last_seen": db.kv_get("phone_last_seen"), "data_dir": str(config.DATA_DIR)}


@app.post("/api/sessions")
async def api_new_session(request: Request):
    body = {}
    if (await request.body()).strip():
        body = await request.json()
    return service.new_session(keep_tv=bool(body.get("keep_tv")))


@app.get("/api/sessions")
def api_sessions(limit: int = 30):
    rows = db.q("SELECT s.*, (SELECT COUNT(*) FROM photos p WHERE p.session_id=s.id AND p.deleted=0) AS n_photos,"
                " (SELECT o.id FROM orders o WHERE o.session_id=s.id AND o.status!='cancelled') AS order_id "
                "FROM sessions s ORDER BY id DESC LIMIT ?", (limit,))
    return rows


@app.get("/api/sessions/{sid}")
def api_session(sid: int):
    return service.session_payload(sid)


@app.post("/api/sessions/{sid}/activate")
def api_activate(sid: int):
    return service.activate_session(sid)


@app.post("/api/sessions/{sid}/confirm")
async def api_confirm(sid: int, request: Request):
    body = await request.json()
    return await asyncio.to_thread(service.confirm, sid, int(body["photo_id"]))


@app.put("/api/sessions/{sid}/products/{key}/template")
async def api_family_template(sid: int, key: str, request: Request):
    body = await request.json()
    return await asyncio.to_thread(service.set_family_template, sid, key, bool(body.get("on")), body.get("style"))


@app.post("/api/sessions/{sid}/autoprint")
async def api_autoprint(sid: int, request: Request):
    """🖨️ again: print the automatic products (10x15) of this family once more."""
    body = await request.json() if (await request.body()).strip() else {}
    s = service.get_session_row(sid)
    if not s["confirmed_at"] or not s["selected_photo_id"]:
        raise service.Conflict("Πρώτα επιβεβαιώστε φωτογραφία")
    res = await asyncio.to_thread(service.auto_print, sid, s["selected_photo_id"], body.get("key"), True)
    if not res:
        raise service.Conflict("Δεν υπάρχει προϊόν με αυτόματη εκτύπωση")
    return {"ok": all(r["ok"] for r in res), "message": " · ".join(r["message"] for r in res)}


@app.post("/api/sessions/{sid}/unconfirm")
def api_unconfirm(sid: int):
    return service.unconfirm(sid)


@app.post("/api/sessions/{sid}/purge")
def api_purge(sid: int):
    return {"purged": service.purge_session(sid)}


@app.post("/api/sessions/{sid}/upload")
async def api_admin_upload(sid: int, file: UploadFile = File(...)):
    """Fallback: add a photo from the MacBook (e.g. via AirDrop/USB)."""
    raw = await file.read()
    return await asyncio.to_thread(service.add_photo, sid, raw, False)


@app.delete("/api/photos/{pid}")
def api_delete_photo(pid: int):
    service.delete_photo(pid)
    return {"ok": True}


@app.put("/api/photos/{pid}/crop/{key}")
async def api_crop(pid: int, key: str, request: Request):
    body = await request.json()
    crop = None if body.get("reset") else body
    service.set_crop(pid, key, crop)
    await asyncio.to_thread(service.preview_path, pid, key)
    return {"ok": True}


@app.post("/api/orders")
async def api_create_order(request: Request):
    b = await request.json()
    return service.create_order(int(b["session_id"]), b.get("items", []), b.get("customer_name", ""),
                                b.get("notes", ""), bool(b.get("consent")))


@app.put("/api/orders/{oid}/items")
async def api_update_order(oid: int, request: Request):
    b = await request.json()
    return service.update_order(oid, b.get("items", []), b.get("customer_name"), b.get("notes"))


@app.get("/api/orders")
def api_orders(status: str = "", q: str = ""):
    return service.list_orders(status or None, q or None)


@app.get("/api/orders/{oid}")
def api_order(oid: int):
    return service.order_payload(oid)


@app.post("/api/orders/{oid}/status")
async def api_order_status(oid: int, request: Request):
    b = await request.json()
    return service.set_order_status(oid, b["status"])


@app.post("/api/orders/{oid}/print")
async def api_print(oid: int, request: Request):
    b = await request.json()
    return await asyncio.to_thread(service.print_order, oid, b.get("printer", "all"))


@app.post("/api/orders/{oid}/rebuild")
async def api_rebuild(oid: int):
    return await asyncio.to_thread(service.build_print_files, oid)


@app.post("/api/orders/{oid}/open-folder")
def api_open_folder(oid: int):
    o = service.order_payload(oid)
    ok, msg = printing.open_path(service.order_dir(o["number"]))
    return {"ok": ok, "message": msg}


SERVERS = []   # filled by run.py: the HTTP and HTTPS servers of this process


@app.post("/api/shutdown")
async def api_shutdown():
    """⏻ in the admin page: stop the program (the Mac app has no Terminal window to close)."""
    async def later():
        await asyncio.sleep(0.6)
        for s in SERVERS:
            s.should_exit = True
    asyncio.get_running_loop().create_task(later())
    return {"ok": True, "message": "Το πρόγραμμα τερματίζεται."}


@app.post("/api/tv/clear")
def api_tv_clear():
    service.set_tv("idle")
    return {"ok": True}


@app.post("/api/tv/show/{sid}")
def api_tv_show(sid: int):
    s = service.get_session_row(sid)
    if not s["confirmed_at"]:
        raise service.Conflict("Δεν υπάρχει επιβεβαιωμένη φωτογραφία")
    service.set_tv("products", session_id=sid)
    return {"ok": True}


@app.get("/api/tv/state")
def api_tv_state():
    return service.tv_payload()


@app.get("/api/settings")
def api_settings():
    return {"settings": config.load_settings(), "products": config.load_products(),
            "printers_available": printing.list_printers(), "sheets": list(config.SHEETS_MM), "urls": urls()}


@app.get("/api/enhance/preview")
def api_enhance_preview(level: str = "normal"):
    return Response(service.enhance_preview_jpg(level), media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.put("/api/settings")
async def api_save_settings(request: Request):
    b = await request.json()
    if "settings" in b:
        allowed = {"retention_days", "unordered_retention_hours", "require_consent", "photos_per_session",
                   "allow_phone_new_session", "printers", "tv", "lan_ip", "phone_https", "http_port", "https_port",
                   "enhance"}
        if b["settings"].get("enhance", "normal") not in imaging.ENHANCE_LEVELS:
            b["settings"].pop("enhance")
        config.save_settings({k: v for k, v in b["settings"].items() if k in allowed})
    if "products" in b:
        data = config.load_products()
        upd = {p["key"]: p for p in b["products"]}
        for p in data["products"]:
            u = upd.get(p["key"], {})
            if "price" in u:
                p["price"] = round(max(0.0, float(u["price"])), 2)
            if "enabled" in u:
                p["enabled"] = bool(u["enabled"])
            if "name" in u and str(u["name"]).strip():
                p["name"] = str(u["name"]).strip()[:40]
            if "printer" in u and u["printer"] in config.load_settings()["printers"]:
                p["printer"] = u["printer"]
        config.save_products(data)
    hub.notify("tv")
    hub.notify("settings")
    return api_settings()


# ------------------------------------------------------------------ product editor

def _product_editor_payload():
    st = config.load_settings()
    sheets = {k: {"sheet": v.get("sheet", "A4"), "size": config.SHEETS_MM.get(v.get("sheet", "A4")),
                  "margin_mm": v.get("margin_mm", 5)} for k, v in st["printers"].items()}
    return {"products": config.load_products(), "sheets": sheets, "has_photo": service.latest_photo() is not None,
            "template": service.template_info()}


@app.put("/api/template")
async def api_template_settings(request: Request):
    return service.save_template_settings(await request.json())


@app.post("/api/template/logo")
async def api_template_logo(file: UploadFile = File(...)):
    raw = await file.read()
    return await asyncio.to_thread(service.save_logo, raw)


@app.delete("/api/template/logo")
def api_template_logo_delete():
    return service.delete_logo()


@app.get("/api/template/logo")
def api_template_logo_file():
    from . import template
    lp = template.logo_path()
    if not lp:
        raise service.NotFound("Δεν υπάρχει λογότυπο")
    return FileResponse(lp, headers={"Cache-Control": "no-store"})


@app.get("/api/products")
def api_products():
    return _product_editor_payload()


@app.put("/api/products/{key}")
async def api_save_product(key: str, request: Request):
    body = await request.json()
    service.save_product(key, body)
    return _product_editor_payload()


@app.post("/api/products/{key}/reset")
def api_reset_product(key: str):
    service.reset_product_size(key)
    return _product_editor_payload()


@app.post("/api/products/{key}/preview")
async def api_product_preview(key: str, request: Request):
    body = await request.json()
    png = await asyncio.to_thread(service.product_preview_png, key, body)
    return Response(png, media_type="image/png")


@app.post("/api/products/{key}/test-print")
async def api_product_test_print(key: str, request: Request):
    body = await request.json()
    return await asyncio.to_thread(service.test_print, key, body)


@app.get("/api/test-file/{name}")
def api_test_file(name: str):
    path = config.TMP_DIR / name
    if "/" in name or not name.startswith(("test_", "calibration_")) or not path.is_file():
        raise service.NotFound("Δεν βρέθηκε")
    return FileResponse(path)


@app.post("/api/printers/{printer}/calibration")
async def api_calibration(printer: str):
    if printer not in config.load_settings()["printers"]:
        raise service.NotFound("Άγνωστος εκτυπωτής")
    return await asyncio.to_thread(service.calibration, printer)


@app.post("/api/phone-key/rotate")
def api_rotate_key():
    config.rotate_secret("phone_key")
    return urls()


@app.post("/api/maintenance/retention")
def api_retention():
    return {"purged": service.run_retention()}


@app.get("/api/qr")
def api_qr(data: str):
    img = qrcode.make(data, box_size=8, border=2)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return Response(buf.getvalue(), media_type="image/png")


# ------------------------------------------------------------------ media (local only, see guard)

@app.get("/media/thumb/{pid}")
def media_thumb(pid: int):
    return FileResponse(service.photo_paths(service.get_photo(pid))["thumb"])


@app.get("/media/photo/{pid}")
def media_photo(pid: int):
    return FileResponse(service.photo_paths(service.get_photo(pid))["disp"])


@app.get("/media/preview/{pid}/{key}")
async def media_preview(pid: int, key: str):
    path = await asyncio.to_thread(service.preview_path, pid, key)
    return FileResponse(path, headers={"Cache-Control": "private, max-age=86400"})


@app.get("/media/order/{oid}/{name}")
def media_order_file(oid: int, name: str):
    o = service.order_payload(oid)
    if name not in o["files"]:
        raise service.NotFound("Δεν βρέθηκε")
    return FileResponse(service.order_dir(o["number"]) / name)


# ------------------------------------------------------------------ iPhone API

@app.get("/api/phone/state")
def phone_state(x_phone_key: str = Header(None)):
    check_phone_key(x_phone_key)
    db.kv_set("phone_last_seen", db.now())
    sid = service.active_session_id()
    st = config.load_settings()
    out = {"session": None, "allow_new_session": st["allow_phone_new_session"],
           "photos_per_session": st["photos_per_session"]}
    if sid:
        s = service.get_session_row(sid)
        n = db.q1("SELECT COUNT(*) AS n FROM photos WHERE session_id=? AND deleted=0", (sid,))["n"]
        out["session"] = {"id": sid, "number": s["number"], "status": s["status"], "photos": n}
    return out


@app.post("/api/phone/new-session")
def phone_new_session(x_phone_key: str = Header(None)):
    check_phone_key(x_phone_key)
    if not config.load_settings()["allow_phone_new_session"]:
        raise HTTPException(403, "Νέα οικογένεια μόνο από το MacBook")
    s = service.new_session()
    return {"id": s["id"], "number": s["number"]}


@app.post("/api/phone/upload")
async def phone_upload(session_id: int = Form(...), file: UploadFile = File(...), x_phone_key: str = Header(None)):
    check_phone_key(x_phone_key)
    raw = await file.read()
    res = await asyncio.to_thread(service.add_photo, session_id, raw)
    db.kv_set("phone_last_seen", db.now())
    return res


# ------------------------------------------------------------------ websocket

@app.websocket("/ws/{role}")
async def ws(websocket: WebSocket, role: str):
    if not is_local(websocket.client) or role not in ("admin", "tv"):
        await websocket.close(code=4403)
        return
    await websocket.accept()
    await hub.add(websocket, role)
    try:
        while True:
            await websocket.receive_text()   # keep-alive pings from the page
    except WebSocketDisconnect:
        pass
    finally:
        hub.remove(websocket)
