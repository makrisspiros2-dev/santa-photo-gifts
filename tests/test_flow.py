"""End-to-end tests: run with  python -m pytest -q  (uses a temporary data folder)."""
import io
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ["SANTA_DATA_DIR"] = tempfile.mkdtemp(prefix="santa-test-")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

from app import certs, config, db, imaging, service  # noqa: E402
from app.main import app  # noqa: E402

PHONE = dict(base_url="https://192.168.1.20:8443", client=("192.168.1.50", 50000))


def jpeg(color=(200, 40, 40), size=(1600, 1200), exif_rotate=False):
    im = Image.new("RGB", size, color)
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, size[0] // 4, size[1] // 4), fill=(0, 0, 255))   # marker top-left
    buf = io.BytesIO()
    if exif_rotate:
        ex = Image.Exif()
        ex[0x0112] = 6   # rotate 90 CW on display
        im.save(buf, "JPEG", exif=ex)
    else:
        im.save(buf, "JPEG")
    return buf.getvalue()


@pytest.fixture(scope="module")
def admin():
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="module")
def phone(admin):
    c = TestClient(app, **PHONE)
    c.headers["X-Phone-Key"] = config.get_secret("phone_key")
    return c


def upload(phone, sid, data=None):
    return phone.post("/api/phone/upload", data={"session_id": sid}, files={"file": ("p.jpg", data or jpeg(), "image/jpeg")})


def test_full_flow(admin, phone):
    s = admin.post("/api/sessions").json()
    sid = s["id"]
    assert phone.get("/api/phone/state").json()["session"]["id"] == sid
    ids = []
    for c in [(200, 40, 40), (40, 200, 40), (40, 40, 200)]:
        r = upload(phone, sid, jpeg(c))
        assert r.status_code == 200, r.text
        ids.append(r.json()["id"])
    sess = admin.get(f"/api/sessions/{sid}").json()
    assert [p["seq"] for p in sess["photos"]] == [1, 2, 3]
    # TV must not show anything before confirmation
    assert admin.get("/api/tv/state").json()["mode"] == "idle"
    r = admin.post(f"/api/sessions/{sid}/confirm", json={"photo_id": ids[1]})
    assert r.status_code == 200
    tv = admin.get("/api/tv/state").json()
    assert tv["mode"] == "products" and [p["key"] for p in tv["products"]] == ["mug", "magnet_small", "magnet_large", "mousepad", "keychain", "photo10x15"]
    assert all(f"/media/preview/{ids[1]}/" in p["preview"] for p in tv["products"])
    img = admin.get(tv["products"][0]["preview"])
    assert img.status_code == 200 and img.headers["content-type"] == "image/png"
    # manual crop changes the preview url
    old = tv["products"][4]["preview"]
    assert admin.put(f"/api/photos/{ids[1]}/crop/keychain", json={"cx": 0.3, "cy": 0.4, "zoom": 1.5}).status_code == 200
    assert admin.get("/api/tv/state").json()["products"][4]["preview"] != old
    # consent is required
    r = admin.post("/api/orders", json={"session_id": sid, "items": [{"key": "mug", "qty": 1}]})
    assert r.status_code == 409
    r = admin.post("/api/orders", json={"session_id": sid, "consent": True, "customer_name": "Test",
                                        "items": [{"key": "mug", "qty": 1}, {"key": "keychain", "qty": 3},
                                                  {"key": "magnet_large", "qty": 1}, {"key": "magnet_small", "qty": 0}]})
    assert r.status_code == 200, r.text
    order = r.json()
    assert order["total"] == 15 + 18 + 7
    assert order["printers"] == ["sublimation"] and [i["key"] for i in order["items"]] == ["mug", "keychain", "magnet_large"]
    assert admin.get("/api/tv/state").json()["mode"] == "thanks"
    # locked: no crop change, no second order (another photo is possible: test_change_photo_after_order)
    assert admin.put(f"/api/photos/{ids[1]}/crop/mug", json={"cx": .5, "cy": .5, "zoom": 1}).status_code == 409
    assert admin.post("/api/orders", json={"session_id": sid, "consent": True, "items": [{"key": "mug", "qty": 1}]}).status_code == 409
    # print files (files mode so nothing is really printed)
    config.save_settings({"printers": {"sublimation": {"mode": "files"}}})
    r = admin.post(f"/api/orders/{order['id']}/print", json={"printer": "all"}).json()
    assert r["ok"], r
    d = service.order_dir(order["number"])
    assert (d / "sublimation.pdf").exists() and not (d / "inkjet.pdf").exists()
    piece = Image.open(d / "01_mug.png")
    assert piece.size == (imaging.mm2px(200, 300), imaging.mm2px(85, 300))
    key = Image.open(d / "02_keychain.png")
    assert key.size == (imaging.mm2px(39, 300), imaging.mm2px(54, 300))   # 35x50 + 2 mm bleed each side
    assert r["order"]["status"] == "in_production"
    # status workflow + history
    for st in ("ready", "delivered"):
        assert admin.post(f"/api/orders/{order['id']}/status", json={"status": st}).json()["status"] == st
    assert any(o["id"] == order["id"] for o in admin.get("/api/orders?q=Test").json())
    # reprint after delivery still possible
    assert admin.post(f"/api/orders/{order['id']}/print", json={"printer": "sublimation"}).json()["ok"]


def test_no_mixing_between_families(admin, phone):
    a = admin.post("/api/sessions").json()["id"]
    assert upload(phone, a).status_code == 200
    b = admin.post("/api/sessions").json()["id"]
    r = upload(phone, a)          # photo in flight for the previous family
    assert r.status_code == 409
    assert len(admin.get(f"/api/sessions/{a}").json()["photos"]) == 1
    assert len(admin.get(f"/api/sessions/{b}").json()["photos"]) == 0
    # photo of another family can not be confirmed
    pa = admin.get(f"/api/sessions/{a}").json()["photos"][0]["id"]
    assert admin.post(f"/api/sessions/{b}/confirm", json={"photo_id": pa}).status_code == 409
    # new family puts the TV back to idle
    assert admin.get("/api/tv/state").json()["mode"] == "idle"
    # after confirmation the phone can not add more photos
    assert upload(phone, b).status_code == 200
    pb = admin.get(f"/api/sessions/{b}").json()["photos"][0]["id"]
    admin.post(f"/api/sessions/{b}/confirm", json={"photo_id": pb})
    assert upload(phone, b).status_code == 409


def test_security(admin):
    remote = TestClient(app, **PHONE)
    for url in ("/", "/tv", "/api/state", "/api/tv/state", "/media/thumb/1", "/api/settings", "/api/orders"):
        assert remote.get(url).status_code == 403, url
    assert remote.post("/api/sessions").status_code == 403
    assert remote.get("/api/phone/state").status_code == 401                       # no key
    assert remote.get("/api/phone/state", headers={"X-Phone-Key": "wrong"}).status_code == 401
    plain = TestClient(app, base_url="http://192.168.1.20:8080", client=("192.168.1.50", 50000))
    assert plain.get("/api/phone/state", headers={"X-Phone-Key": config.get_secret("phone_key")}).status_code == 403
    r = plain.get("/phone?k=abc", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"].startswith("https://192.168.1.20:8443/phone?k=abc")
    assert plain.get("/setup").status_code == 200
    assert plain.get("/ca.crt").headers["content-type"] == "application/x-x509-ca-cert"
    with pytest.raises(Exception):
        with remote.websocket_connect("/ws/admin") as ws:
            ws.receive_text()


def test_exif_orientation(admin, phone):
    sid = admin.post("/api/sessions").json()["id"]
    r = upload(phone, sid, jpeg(exif_rotate=True))
    p = admin.get(f"/api/sessions/{sid}").json()["photos"][0]
    assert (p["width"], p["height"]) == (1200, 1600)


def test_mirror_and_shapes():
    photo = Image.open(io.BytesIO(jpeg()))
    p = config.product_map()["magnet_large"]
    crop = {"cx": 0.5, "cy": 0.5, "zoom": 1}
    normal = imaging.render_print_piece(photo, dict(p, mirror=False), crop, 100)
    mirrored = imaging.render_print_piece(photo, dict(p, mirror=True), crop, 100)
    assert normal.getpixel((40, 40))[2] > 200          # blue marker top-left
    assert mirrored.getpixel((mirrored.width - 41, 40))[2] > 200
    circle = dict(p, shape="circle", canvas_mm=[70, 70])
    orn = imaging.render_print_piece(photo, circle, crop, 100)
    assert orn.getpixel((1, 1)) == (255, 255, 255)     # outside the circle stays white
    rounded = imaging.render_print_piece(photo, dict(p, mirror=False), crop, 100)
    assert rounded.getpixel((0, 0)) == (255, 255, 255)  # rounded corner


def test_packing():
    dpi = 100
    key = Image.new("RGB", (imaging.mm2px(39, dpi), imaging.mm2px(54, dpi)))
    pad = Image.new("RGB", (imaging.mm2px(236, dpi), imaging.mm2px(196, dpi)))   # wider than A4 → rotated
    sheets, size, warn = imaging.pack_sheets([("k", key)] * 12, (210, 297), 5, 4, dpi)
    assert len(sheets) == 1 and not warn
    sheets, size, warn = imaging.pack_sheets([("pad", pad)], (210, 297), 5, 4, dpi)
    assert len(sheets) == 1 and sheets[0][0][1].size == (pad.height, pad.width)
    huge = Image.new("RGB", (imaging.mm2px(400, dpi), imaging.mm2px(300, dpi)))
    sheets, size, warn = imaging.pack_sheets([("huge", huge)], (210, 297), 5, 4, dpi)
    assert not sheets and warn
    for sh in imaging.pack_sheets([("k", key)] * 30 + [("pad", pad)], (210, 297), 5, 4, dpi)[0]:
        boxes = [(x, y, x + im.width, y + im.height) for _, im, x, y in sh]
        for i, a in enumerate(boxes):
            assert a[2] <= size[0] and a[3] <= size[1]
            for b in boxes[i + 1:]:
                assert a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1], "overlap"


def test_retention(admin, phone):
    sid = admin.post("/api/sessions").json()["id"]
    upload(phone, sid)
    admin.post("/api/sessions")                        # family left without ordering
    d = service.session_dir(sid)
    assert d.exists()
    db.ex("UPDATE sessions SET created_at=? WHERE id=?", (time.time() - 25 * 3600, sid))
    assert admin.post("/api/maintenance/retention").status_code == 200
    assert not d.exists()
    assert admin.get(f"/api/sessions/{sid}").json()["status"] == "purged"
    # old orders are purged too, the order record stays (without photo)
    oid = db.q1("SELECT id, session_id FROM orders ORDER BY id LIMIT 1")
    db.ex("UPDATE orders SET created_at=? WHERE id=?", (time.time() - 31 * 86400, oid["id"]))
    service.run_retention()
    o = admin.get(f"/api/orders/{oid['id']}").json()
    assert o["purged"] == 1 and o["thumb"] is None
    assert admin.post(f"/api/orders/{oid['id']}/print", json={"printer": "all"}).status_code == 409


def test_certificates():
    from cryptography import x509
    cert_path, key_path = certs.ensure_server_cert(["192.168.1.20"], ["santa-mac.local"])
    cert = x509.load_pem_x509_certificates(cert_path.read_bytes())[0]
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert "santa-mac.local" in san.get_values_for_type(x509.DNSName)
    assert (cert.not_valid_after_utc - cert.not_valid_before_utc).days <= 825
    ca = x509.load_der_x509_certificate(certs.ca_der())
    cert.verify_directly_issued_by(ca)
    # same addresses → same certificate; new IP → new certificate, same CA
    assert certs.ensure_server_cert(["192.168.1.20"], ["santa-mac.local"])[0].read_bytes() == cert_path.read_bytes()
    certs.ensure_server_cert(["192.168.1.33"], ["santa-mac.local"])
    cert2 = x509.load_pem_x509_certificates(cert_path.read_bytes())[0]
    cert2.verify_directly_issued_by(ca)
    assert cert2.serial_number != cert.serial_number


def test_calibration_and_settings(admin):
    r = admin.put("/api/settings", json={"products": [{"key": "mug", "price": 16.5}],
                                         "settings": {"retention_days": 14, "evil": 1}}).json()
    assert config.product_map()["mug"]["price"] == 16.5
    assert r["settings"]["retention_days"] == 14 and "evil" not in r["settings"]
    r = admin.post("/api/printers/sublimation/calibration").json()
    assert r["ok"] and Path(r["file"]).exists()


def test_auto_crop_follows_faces():
    faces = [(0.70, 0.30, 0.10, 0.13), (0.82, 0.32, 0.09, 0.12), (0.05, 0.05, 0.01, 0.01)]  # 2 people right + tiny false hit
    c = imaging.auto_crop(1600, 1200, 1.0, faces)
    l, t, r, b = imaging.crop_box(1600, 1200, 1.0, c)
    for fx, fy, fw, fh in faces[:2]:
        assert l <= fx * 1600 and (fx + fw) * 1600 <= r and t <= fy * 1200 and (fy + fh) * 1200 <= b
    assert l > 0   # moved toward the people, not centred


def test_catalogue_migration_from_v030():
    """A v0.3.0 data folder (7 products, inkjet printer) is upgraded keeping the user's prices."""
    import json
    saved_products = config.PRODUCTS_PATH.read_text(encoding="utf-8")
    saved_settings = config.SETTINGS_PATH.read_text(encoding="utf-8") if config.SETTINGS_PATH.exists() else None
    try:
        old = {"currency": "€", "products": [
            {"key": "mug", "name": "Κούπα", "price": 17.0, "enabled": True},
            {"key": "keychain", "name": "Μπρελόκ", "price": 6.5, "enabled": True},
            {"key": "ornament", "name": "Στολίδι", "price": 8.0, "enabled": True},
            {"key": "snowframe", "name": "Κορνίζα", "price": 14.0, "enabled": True}]}
        config.PRODUCTS_PATH.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
        config.save_settings({"printers": {"inkjet": {"queue": "x"}}})
        prods = config.load_products()["products"]
        assert [p["key"] for p in prods] == ["mug", "magnet_small", "magnet_large", "mousepad", "keychain", "photo10x15"]
        pm = {p["key"]: p for p in prods}
        assert pm["mug"]["price"] == 17.0 and pm["keychain"]["price"] == 6.5 and pm["mousepad"]["price"] == 12.0
        assert all(p["printer"] == "sublimation" for p in prods if p["key"] != "photo10x15")
        assert pm["photo10x15"]["printer"] == "photo"
        assert list(config.load_settings()["printers"]) == ["sublimation", "photo"]
        assert config.PRODUCTS_PATH.with_name("products.v1.backup.json").exists()
    finally:
        config.PRODUCTS_PATH.write_text(saved_products, encoding="utf-8")
        if saved_settings is not None:
            config.SETTINGS_PATH.write_text(saved_settings, encoding="utf-8")


def test_product_editor_sizes_and_print(admin, phone):
    config.save_settings({"printers": {"sublimation": {"mode": "files"}}})
    # keychain 50 x 50, heart shape, 2 mm bleed
    r = admin.put("/api/products/keychain", json={"width": "50", "height": "50", "shape": "heart", "bleed": 2,
                                                   "price": "6,5", "name": "Μπρελόκ καρδιά"})
    assert r.status_code == 200, r.text
    p = config.product_map()["keychain"]
    assert p["canvas_mm"] == [50, 50] and p["shape"] == "heart" and p["price"] == 6.5 and p["name"] == "Μπρελόκ καρδιά"
    # validation errors are explained, nothing saved
    for bad in ({"width": 0}, {"width": "abc"}, {"width": 260, "height": 300}, {"shape": "star"}, {"bleed": 50}):
        r = admin.put("/api/products/keychain", json=bad)
        assert r.status_code == 409 and r.json()["detail"], bad
    assert config.product_map()["keychain"]["canvas_mm"] == [50, 50]
    # live preview of unsaved values + test print at real size
    r = admin.post("/api/products/magnet_small/preview", json={"width": 70, "height": 70, "shape": "circle"})
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    r = admin.post("/api/products/keychain/test-print", json={"copies": 6}).json()
    assert r["ok"] and r["sheets"] == 1
    assert admin.get("/api/test-file/test_keychain.pdf").status_code == 200
    assert admin.get("/api/test-file/..%2Fsantab.db").status_code == 404
    # a new order uses the new size; mug with photo on a part of the wrap
    r = admin.put("/api/products/mug", json={"width": 210, "height": 90, "photo_mode": "part", "photo_width": 100,
                                              "photo_height": 80, "bleed": 0, "shape": "rect"})
    assert config.product_map()["mug"]["photo_box_mm"] == [55, 5, 100, 80]
    sid = admin.post("/api/sessions").json()["id"]
    pid = upload(phone, sid).json()["id"]
    admin.post(f"/api/sessions/{sid}/confirm", json={"photo_id": pid})
    o = admin.post("/api/orders", json={"session_id": sid, "consent": True,
                                        "items": [{"key": "keychain", "qty": 2}, {"key": "mug", "qty": 1}]}).json()
    assert admin.post(f"/api/orders/{o['id']}/print", json={"printer": "all"}).json()["ok"]
    d = service.order_dir(o["number"])
    key = Image.open(d / "01_keychain.png")
    assert key.size == (imaging.mm2px(54, 300), imaging.mm2px(54, 300))
    assert key.getpixel((5, 5)) == (255, 255, 255)        # outside the heart stays white
    assert Image.open(d / "02_mug.png").size == (imaging.mm2px(210, 300), imaging.mm2px(90, 300))
    # the test photo can be used once a photo is confirmed
    assert admin.post("/api/products/magnet_large/preview", json={"use_photo": True}).status_code == 200
    # reset goes back to the catalogue defaults
    admin.post("/api/products/keychain/reset")
    assert config.product_map()["keychain"]["canvas_mm"] == [35, 50]
    admin.post("/api/products/mug/reset")


def test_magnet_preview_scale_follows_sizes(admin):
    admin.put("/api/products/magnet_small", json={"width": 50, "height": 50})
    admin.put("/api/products/magnet_large", json={"width": 100, "height": 70})
    pm = config.product_map()
    assert pm["magnet_large"]["preview_scale"] == 1.0 and pm["magnet_small"]["preview_scale"] == 0.5
    admin.post("/api/products/magnet_small/reset"); admin.post("/api/products/magnet_large/reset")


def test_christmas_template_with_logo(admin, phone):
    from app import template
    # logo upload: transparent margins are trimmed, non-images are refused, phone has no access
    logo = Image.new("RGBA", (400, 200), (0, 0, 0, 0))
    ImageDraw.Draw(logo).rectangle((50, 40, 350, 160), fill=(20, 90, 200, 255))
    buf = io.BytesIO(); logo.save(buf, "PNG")
    r = admin.post("/api/template/logo", files={"file": ("logo.png", buf.getvalue(), "image/png")})
    assert r.status_code == 200 and r.json()["logo"] == "user", r.text
    assert Image.open(template.user_logo_path()).size == (301, 121)
    assert admin.post("/api/template/logo", files={"file": ("x.png", b"not an image", "image/png")}).status_code == 409
    assert phone.get("/api/template/logo").status_code == 403
    assert admin.put("/api/template", json={"style": "green", "text": "Καλά Χριστούγεννα 2026"}).json()["style"] == "green"
    assert admin.put("/api/template", json={"style": "pink"}).status_code == 409
    # enable on the large magnet: the crop now follows the photo window inside the frame
    m = config.product_map()["magnet_large"]
    r = admin.put("/api/products/magnet_large", json={"template": "xmas"})
    assert r.status_code == 200, r.text
    p = config.product_map()["magnet_large"]
    assert p["template"] == "xmas" and p["canvas_mm"] == m["canvas_mm"]
    assert abs(imaging.product_aspect(p) - template.window_aspect(p)) < 1e-9
    assert admin.put("/api/products/magnet_large", json={"template": "bogus"}).status_code == 409
    # the printed piece keeps the exact size; the frame colour is at the edge and the photo in the middle
    red = Image.new("RGB", (1600, 1200), (250, 0, 0))
    piece = imaging.render_print_piece(red, dict(p, mirror=False), {"cx": .5, "cy": .5, "zoom": 1}, 300)
    b = p.get("bleed_mm", 0)
    assert piece.size == (imaging.mm2px(p["canvas_mm"][0] + 2 * b, 300), imaging.mm2px(p["canvas_mm"][1] + 2 * b, 300))
    cx, cy = piece.width // 2, piece.height // 3
    assert piece.getpixel((cx, cy))[0] > 230 and piece.getpixel((cx, cy))[1] < 30          # photo
    edge = piece.getpixel((imaging.mm2px(b + 1.2, 300), piece.height // 2))
    assert edge[1] > edge[0]                                                                   # green band
    # previews change when the logo changes (cache key), every shape renders, mug frames only the photo box
    h1 = imaging.crop_hash(p, {"cx": .5, "cy": .5, "zoom": 1})
    time.sleep(1.1)
    admin.post("/api/template/logo", files={"file": ("logo.png", buf.getvalue(), "image/png")})
    assert imaging.crop_hash(p, {"cx": .5, "cy": .5, "zoom": 1}) != h1
    for shape in imaging.SHAPES:
        r = admin.post("/api/products/keychain/preview", json={"shape": shape, "template": "xmas", "corner": 4})
        assert r.status_code == 200, (shape, r.text)
    r = admin.post("/api/products/mug/preview", json={"template": "xmas_nologo"})
    assert r.status_code == 200
    # a test print with the template, then remove the logo again (placeholder is used)
    assert admin.post("/api/products/magnet_large/test-print", json={"copies": 2}).json()["ok"]
    assert admin.delete("/api/template/logo").json()["logo"] == "bundled"      # back to the Magic Fix logo
    # a JPG logo on a white background: the white around it becomes transparent, the white inside stays
    jl = Image.new("RGB", (600, 300), (255, 255, 255))
    dj = ImageDraw.Draw(jl)
    dj.ellipse((100, 50, 500, 250), fill=(150, 10, 20))
    dj.rectangle((280, 130, 320, 170), fill=(255, 255, 255))
    bj = io.BytesIO(); jl.save(bj, "JPEG", quality=90)
    assert admin.post("/api/template/logo", files={"file": ("l.jpg", bj.getvalue(), "image/jpeg")}).json()["logo"] == "user"
    saved = Image.open(template.user_logo_path())
    assert abs(saved.width - 401) <= 3 and template.is_badge(saved)
    assert saved.getpixel((saved.width // 2, saved.height // 2))[3] == 255                # white inside kept
    admin.delete("/api/template/logo")
    admin.put("/api/products/magnet_large", json={"template": ""})
    assert config.product_map()["magnet_large"]["template"] is None


def test_print_files_built_twice_at_once(admin, phone):
    """The background build after an order and a quick «Εκτύπωση» click must not mix the same PDF."""
    import threading
    config.save_settings({"printers": {"sublimation": {"mode": "files"}}})
    sid = admin.post("/api/sessions").json()["id"]
    pid = upload(phone, sid).json()["id"]
    admin.post(f"/api/sessions/{sid}/confirm", json={"photo_id": pid})
    o = admin.post("/api/orders", json={"session_id": sid, "consent": True,
                                        "items": [{"key": "mousepad", "qty": 1}, {"key": "keychain", "qty": 3}]}).json()
    errors = []

    def build():
        try:
            service.build_print_files(o["id"])
        except Exception as e:  # pragma: no cover
            errors.append(e)
    threads = [threading.Thread(target=build) for _ in range(4)]
    for t in threads:
        t.start()
    assert admin.post(f"/api/orders/{o['id']}/print", json={"printer": "all"}).json()["ok"]
    for t in threads:
        t.join()
    assert not errors
    d = service.order_dir(o["number"])
    data = (d / "sublimation.pdf").read_bytes()
    assert data.startswith(b"%PDF") and data.rstrip().endswith(b"%%EOF")
    assert not list(d.glob("*.tmp"))


def test_order_sizes_and_changes(admin, phone):
    """Preset and custom sizes per order line, and changing an order already placed."""
    config.save_settings({"printers": {"sublimation": {"mode": "files"}}})
    r = admin.put("/api/products/keychain", json={"sizes": [{"width": 50, "height": 50, "price": "7,5"},
                                                            {"width": "", "height": ""}]})
    assert r.status_code == 200, r.text
    assert config.product_map()["keychain"]["sizes"] == [{"w": 50, "h": 50, "price": 7.5}]
    assert admin.put("/api/products/keychain", json={"sizes": [{"width": 300, "height": 300}]}).status_code == 409
    sid = admin.post("/api/sessions").json()["id"]
    pid = upload(phone, sid).json()["id"]
    s = admin.post(f"/api/sessions/{sid}/confirm", json={"photo_id": pid}).json()
    kc = next(p for p in s["products"] if p["key"] == "keychain")
    assert kc["sizes"] == [{"w": 50, "h": 50, "price": 7.5}] and kc["width"] == 35
    # normal keychain, preset 50x50 (its own price) and a custom 60x40 magnet at a typed price
    o = admin.post("/api/orders", json={"session_id": sid, "consent": True, "items": [
        {"key": "keychain", "qty": 1},
        {"key": "keychain", "qty": 2, "width": 50, "height": 50},
        {"key": "magnet_small", "qty": 1, "width": "60", "height": "40,5", "price": "4"}]}).json()
    assert o["total"] == round(config.product_map()["keychain"]["price"] + 7.5 * 2 + 4, 2)
    names = [i["name"] for i in o["items"]]
    assert names[0] == config.product_map()["keychain"]["name"] and names[1].endswith(" 50×50") and names[2].endswith(" 60×40.5")
    assert admin.post(f"/api/orders/{o['id']}/print", json={"printer": "all"}).json()["ok"]
    d = service.order_dir(o["number"])
    assert Image.open(d / "02_keychain.png").size == (imaging.mm2px(54, 300), imaging.mm2px(54, 300))
    # too big custom size is refused with a clear message
    r = admin.put(f"/api/orders/{o['id']}/items", json={"items": [{"key": "mousepad", "qty": 1, "width": 300, "height": 300}]})
    assert r.status_code == 409 and "χωράει" in r.json()["detail"]
    # change the order: drop the magnet, 3 keychains 50x50, add a mug
    r = admin.put(f"/api/orders/{o['id']}/items", json={"items": [
        {"key": "keychain", "qty": 1}, {"key": "keychain", "qty": 3, "width": 50, "height": 50, "price": 7.5},
        {"key": "mug", "qty": 1}]})
    assert r.status_code == 200, r.text
    o2 = r.json()
    assert [(i["key"], i["qty"], i["width"]) for i in o2["items"]] == [("keychain", 1, 35), ("keychain", 3, 50), ("mug", 1, 200)]
    assert o2["total"] == round(config.product_map()["keychain"]["price"] + 3 * 7.5 + config.product_map()["mug"]["price"], 2)
    service.build_print_files(o["id"])
    assert (d / "03_mug.png").exists() and (d / "sublimation.pdf").exists()
    # the session stays locked; a cancelled order cannot be changed
    assert admin.get(f"/api/sessions/{sid}").json()["locked"]
    admin.post(f"/api/orders/{o['id']}/status", json={"status": "cancelled"})
    assert admin.put(f"/api/orders/{o['id']}/items", json={"items": [{"key": "mug", "qty": 1}]}).status_code == 409
    admin.put("/api/products/keychain", json={"sizes": []})


def test_pages_load_current_code_after_upgrade(admin):
    """After an upgrade the browser must not mix a new page with old cached .js/.css files."""
    from app import VERSION
    html = admin.get("/").text
    assert f'/static/admin.js?v={VERSION}"' in html and f'/static/admin.css?v={VERSION}"' in html
    assert f'/static/tv.js?v={VERSION}"' in admin.get("/tv").text
    r = admin.get("/static/admin.js")
    assert r.headers["cache-control"] == "no-cache" and r.headers.get("etag")


def test_photo_enhancement(admin, phone):
    """v0.7.1: iPhone photos are made brighter and livelier; before/after preview in the settings."""
    import numpy as np
    # dim, orange, flat photo (indoor light in Santa's house)
    im = Image.new("RGB", (1200, 900), (70, 45, 25))
    d = ImageDraw.Draw(im)
    d.ellipse((450, 200, 750, 560), fill=(120, 75, 45))     # face
    d.rectangle((0, 500, 300, 900), fill=(110, 10, 8))      # Santa's red suit
    d.rectangle((900, 100, 1200, 900), fill=(15, 55, 15))    # tree
    buf = io.BytesIO(); im.save(buf, "JPEG", quality=92)

    out = imaging.enhance(im, "normal")
    assert out.size == im.size
    a, b = np.asarray(im, float), np.asarray(out, float)
    assert b.mean() > a.mean() * 1.4                         # brighter
    assert b.std() > a.std()                                 # more contrast
    suit = b[600:850, 20:280].mean(axis=(0, 1))
    assert suit[0] > suit[1] * 2.5 and suit[0] > suit[2] * 2.5   # the red suit stays red
    assert imaging.enhance(im, "off") is im
    assert np.asarray(imaging.enhance(im, "strong"), float).mean() >= b.mean() - 2

    r = admin.put("/api/settings", json={"settings": {"enhance": "nonsense"}})
    assert config.load_settings()["enhance"] == "normal"
    sid = admin.post("/api/sessions").json()["id"]
    pid = upload(phone, sid, buf.getvalue()).json()["id"]
    paths = service.photo_paths(service.get_photo(pid))
    assert paths["orig"].exists()
    assert np.asarray(Image.open(paths["work"]), float).mean() > a.mean() * 1.4
    assert abs(np.asarray(Image.open(paths["orig"]), float).mean() - a.mean()) < 3   # as taken
    r = admin.get("/api/enhance/preview?level=strong")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    pv = Image.open(io.BytesIO(r.content))
    assert pv.width > pv.height
    assert admin.get("/api/enhance/preview?level=bad").status_code == 409
    assert phone.get("/api/enhance/preview").status_code == 403     # admin only

    admin.put("/api/settings", json={"settings": {"enhance": "off"}})
    pid = upload(phone, sid, buf.getvalue()).json()["id"]
    paths = service.photo_paths(service.get_photo(pid))
    assert abs(np.asarray(Image.open(paths["work"]), float).mean() - a.mean()) < 3
    admin.put("/api/settings", json={"settings": {"enhance": "normal"}})
    service.delete_photo(pid)
    assert not paths["orig"].exists() and not paths["work"].exists()


def test_family_keeps_its_window_while_the_next_is_photographed(admin, phone):
    """v0.8.0: «Νέα οικογένεια» → new window; the previous family stays in its own window and can still order."""
    a = admin.post("/api/sessions").json()["id"]
    pa = [upload(phone, a, jpeg(c)).json()["id"] for c in [(200, 40, 40), (40, 200, 40)]]
    admin.post(f"/api/sessions/{a}/confirm", json={"photo_id": pa[0]})
    assert admin.get("/api/tv/state").json()["mode"] == "products"

    b = admin.post("/api/sessions", json={"keep_tv": True}).json()["id"]
    tv = admin.get("/api/tv/state").json()
    assert tv["mode"] == "products" and tv["number"] == service.get_session_row(a)["number"]   # still family A
    st = admin.get(f"/api/state?family={a}").json()
    assert st["session"]["id"] == a and st["active_session_id"] == b and st["active_session"] is None
    assert admin.get("/api/state").json()["session"]["id"] == b

    # the iPhone can only send to B; a late photo for A is refused (no mixing)
    assert upload(phone, a).status_code == 409
    assert upload(phone, b).status_code == 200

    # B confirms: the TV now shows B; A orders in its window: the TV is NOT switched to A's "thank you"
    pb = service.session_payload(b)["photos"][0]["id"]
    admin.post(f"/api/sessions/{b}/confirm", json={"photo_id": pb})
    o = admin.post("/api/orders", json={"session_id": a, "items": [{"key": "mug", "qty": 1}], "consent": True})
    assert o.status_code == 200, o.text
    tv = admin.get("/api/tv/state").json()
    assert tv["mode"] == "products" and tv["number"] == service.get_session_row(b)["number"]
    assert admin.post(f"/api/tv/show/{a}").status_code == 200
    assert admin.get("/api/tv/state").json()["number"] == service.get_session_row(a)["number"]
    assert admin.post("/api/sessions").status_code == 200          # old clients: empty body still works
    assert admin.get("/api/tv/state").json()["mode"] == "idle"
    assert admin.get("/api/state?family=999999").status_code == 404
    # a family still choosing its photo in its own window: ⤓ Από αρχείο from the MacBook still works there
    c = admin.post("/api/sessions").json()["id"]
    admin.post("/api/sessions", json={"keep_tv": True})
    r = admin.post(f"/api/sessions/{c}/upload", files={"file": ("x.jpg", jpeg((90, 90, 90)), "image/jpeg")})
    assert r.status_code == 200, r.text
    assert upload(phone, c).status_code == 409


def test_change_photo_after_order(admin, phone):
    """v0.8.0: after the order, the family can still pick another of its photos; the order follows."""
    sid = admin.post("/api/sessions").json()["id"]
    ids = [upload(phone, sid, jpeg(c)).json()["id"] for c in [(200, 40, 40), (40, 200, 40), (40, 40, 200)]]
    admin.post(f"/api/sessions/{sid}/confirm", json={"photo_id": ids[0]})
    o = admin.post("/api/orders", json={"session_id": sid, "consent": True,
                                         "items": [{"key": "mug", "qty": 2}, {"key": "magnet_small", "qty": 1}]}).json()
    files = service.build_print_files(o["id"])
    piece = next(f for f in service.order_dir(o["number"]).iterdir() if f.suffix == ".png")
    before = Image.open(piece).convert("RGB").getpixel((Image.open(piece).width // 2, Image.open(piece).height // 2))

    r = admin.post(f"/api/sessions/{sid}/confirm", json={"photo_id": ids[2]})
    assert r.status_code == 200, r.text
    s = r.json()
    assert s["selected_photo_id"] == ids[2] and s["locked"]
    assert s["order"]["photo_id"] == ids[2] and s["order"]["total"] == o["total"]
    assert [(i["key"], i["qty"]) for i in s["order"]["items"]] == [(i["key"], i["qty"]) for i in o["items"]]
    service.build_print_files(o["id"])
    piece = next(f for f in sorted(service.order_dir(o["number"]).iterdir()) if f.suffix == ".png")
    im = Image.open(piece).convert("RGB")
    after = im.getpixel((im.width // 2, im.height // 2))
    assert after[2] > after[0] and after != before                # the blue photo is printed now
    assert files and Path(next(iter(files.values()))["pdf"]).exists()

    other = admin.post("/api/sessions").json()["id"]
    po = upload(phone, other).json()["id"]
    assert admin.post(f"/api/sessions/{sid}/confirm", json={"photo_id": po}).status_code == 409   # not this family's
    admin.post(f"/api/orders/{o['id']}/status", json={"status": "delivered"})
    assert admin.post(f"/api/sessions/{sid}/confirm", json={"photo_id": ids[1]}).status_code == 409


def test_zoom_out_whole_photo_in_frame():
    """v0.9.0: «Μέγεθος φωτογραφίας» below 100%: the whole photo inside the frame, white around."""
    im = Image.new("RGB", (400, 100), (200, 0, 0))     # a wide picture (e.g. from a file) in a square frame
    full = imaging.cropped(im, 1.0, {"cx": .5, "cy": .5, "zoom": 1.0}, 200)
    assert full.getpixel((5, 100)) == (200, 0, 0)         # 100%: the photo fills the frame
    fit = imaging.cropped(im, 1.0, {"cx": .5, "cy": .5, "zoom": 0.25}, 200)
    assert fit.size == (200, 200)
    assert fit.getpixel((100, 5)) == (255, 255, 255) and fit.getpixel((100, 195)) == (255, 255, 255)
    r, g, b = fit.getpixel((100, 100)); assert r > 150 and g < 60          # the photo, centred
    assert fit.getpixel((2, 100))[0] > 150 and fit.getpixel((197, 100))[0] > 150   # all of its width is in
    top = imaging.cropped(im, 1.0, {"cx": .5, "cy": 2.0, "zoom": 0.25}, 200)   # moved: still whole, now at the top
    assert top.getpixel((100, 5))[1] < 60 and top.getpixel((100, 195)) == (255, 255, 255)
    assert imaging.crop_box(400, 100, 1.0, {"cx": .5, "cy": .5, "zoom": 0.01})[2] - \
        imaging.crop_box(400, 100, 1.0, {"cx": .5, "cy": .5, "zoom": 0.01})[0] == 100 / imaging.ZOOM_MIN   # limit


def test_template_checkbox_per_family(admin, phone):
    """v0.9.0: 🎄 on a product card: this family's product with or without the template (also after the order)."""
    config.save_settings({"printers": {"sublimation": {"mode": "files"}, "photo": {"mode": "files"}}})
    sid = admin.post("/api/sessions").json()["id"]
    pid = upload(phone, sid).json()["id"]
    s = admin.post(f"/api/sessions/{sid}/confirm", json={"photo_id": pid}).json()
    mug = next(p for p in s["products"] if p["key"] == "mug")
    assert mug["template"] is True
    r = admin.put(f"/api/sessions/{sid}/products/mug/template", json={"on": False})
    assert r.status_code == 200, r.text
    mug2 = next(p for p in r.json()["products"] if p["key"] == "mug")
    assert mug2["template"] is False and mug2["preview"] != mug["preview"] and mug2["aspect"] != mug["aspect"]
    assert admin.get(mug2["preview"]).status_code == 200
    other = admin.post("/api/sessions").json()["id"]           # other families keep the template
    assert next(p for p in service.session_payload(other)["products"] if p["key"] == "mug")["template"] is True
    service.activate_session(sid)

    o = admin.post("/api/orders", json={"session_id": sid, "consent": True, "items": [{"key": "mug", "qty": 1}]}).json()
    import json as _j
    snap = _j.loads(db.q1("SELECT product_json FROM order_items WHERE order_id=?", (o["id"],))["product_json"])
    assert not snap.get("template")                            # ordered as chosen: without template
    service.build_print_files(o["id"])
    r = admin.put(f"/api/sessions/{sid}/products/mug/template", json={"on": True})
    assert r.status_code == 200, r.text
    snap = _j.loads(db.q1("SELECT product_json FROM order_items WHERE order_id=?", (o["id"],))["product_json"])
    assert snap["template"] == "xmas"
    assert not any(f.suffix == ".pdf" for f in service.order_dir(o["number"]).iterdir())   # old files gone, rebuilt
    admin.post(f"/api/orders/{o['id']}/status", json={"status": "delivered"})
    assert admin.put(f"/api/sessions/{sid}/products/mug/template", json={"on": False}).status_code == 409


def test_photo_10x15_prints_by_itself(admin, phone):
    """v0.9.0: the 10x15 photo goes to the 2nd printer (Canon) as soon as the photo is confirmed."""
    config.save_settings({"printers": {"photo": {"mode": "files"}}})
    sid = admin.post("/api/sessions").json()["id"]
    portrait = upload(phone, sid, jpeg((40, 120, 200), size=(900, 1200))).json()["id"]
    land = upload(phone, sid, jpeg((200, 120, 40), size=(1200, 900))).json()["id"]
    s = admin.post(f"/api/sessions/{sid}/confirm", json={"photo_id": portrait}).json()
    ph = next(p for p in s["products"] if p["key"] == "photo10x15")
    assert ph["auto_print"] and (ph["width"], ph["height"]) == (102, 152)      # turns with the photo
    service._bg.submit(lambda: None).result()
    for _ in range(100):
        jobs = db.q("SELECT * FROM print_jobs WHERE order_id IS NULL AND message LIKE ?", (f"#{s['number']:04d} photo10x15%",))
        if jobs:
            break
        time.sleep(0.1)
    assert len(jobs) == 1 and jobs[0]["ok"] and jobs[0]["printer"] == "photo"
    pdf = Path(jobs[0]["file"])
    assert pdf.exists() and pdf.parent.name == "autoprint"
    import re
    w, h = (float(x) for x in re.search(rb"/MediaBox \[ ?0 0 ([\d.]+) ([\d.]+)", pdf.read_bytes()).groups())
    assert abs(w / 72 * 25.4 - 102) < 1 and abs(h / 72 * 25.4 - 152) < 1          # one 10x15 sheet
    # confirming the same photo again: not printed twice; «🖨️ Ξανά» prints again
    admin.post(f"/api/sessions/{sid}/unconfirm")
    admin.post(f"/api/sessions/{sid}/confirm", json={"photo_id": portrait})
    time.sleep(1.0)
    assert len(db.q("SELECT id FROM print_jobs WHERE message LIKE ?", (f"#{s['number']:04d} photo10x15%",))) == 1
    r = admin.post(f"/api/sessions/{sid}/autoprint", json={"key": "photo10x15"})
    assert r.status_code == 200 and r.json()["ok"], r.text
    # order: landscape photo chosen after the order -> the 10x15 line turns too
    o = admin.post("/api/orders", json={"session_id": sid, "consent": True,
                                         "items": [{"key": "photo10x15", "qty": 1, "width": 102, "height": 152}]}).json()
    assert o["items"][0]["width"] == 102 and o["printers"] == ["photo"]
    s = admin.post(f"/api/sessions/{sid}/confirm", json={"photo_id": land}).json()
    import json as _j
    snap = _j.loads(db.q1("SELECT product_json FROM order_items WHERE order_id=?", (o["id"],))["product_json"])
    assert snap["canvas_mm"] == [152, 102]
    files = service.build_print_files(o["id"])
    assert files["photo"]["sheets"] == 1 and not files["photo"]["warnings"]


def test_torn_photo_template(admin, phone):
    """v0.10.0: 📄 torn-photo template (photo with torn top/bottom edges, logo under it), chosen per family."""
    from PIL import Image as _I
    from app import imaging, template
    config.save_settings({"printers": {"sublimation": {"mode": "files"}, "photo": {"mode": "files"}}})
    sid = admin.post("/api/sessions").json()["id"]
    pid = upload(phone, sid).json()["id"]
    s = admin.post(f"/api/sessions/{sid}/confirm", json={"photo_id": pid}).json()
    mug = next(p for p in s["products"] if p["key"] == "mug")
    assert mug["template_key"] == "xmas"
    assert admin.put(f"/api/sessions/{sid}/products/mug/template", json={"on": True, "style": "nope"}).status_code == 409
    r = admin.put(f"/api/sessions/{sid}/products/mug/template", json={"on": True, "style": "torn"})
    assert r.status_code == 200, r.text
    mug2 = next(p for p in r.json()["products"] if p["key"] == "mug")
    assert mug2["template_key"] == "torn" and mug2["template"] is True
    assert mug2["aspect"] != mug["aspect"] and mug2["preview"] != mug["preview"]
    assert admin.get(mug2["preview"]).status_code == 200
    # off and on again keeps the family's style
    admin.put(f"/api/sessions/{sid}/products/mug/template", json={"on": False})
    r = admin.put(f"/api/sessions/{sid}/products/mug/template", json={"on": True})
    assert next(p for p in r.json()["products"] if p["key"] == "mug")["template_key"] == "torn"
    # other families keep the shop default
    other = admin.post("/api/sessions").json()["id"]
    assert next(p for p in service.session_payload(other)["products"] if p["key"] == "mug")["template_key"] == "xmas"

    # the render: white page, photo in the middle, torn pale strip at top, logo below, aspect as in the crop editor
    p = dict(config.product_map()["mug"], template="torn", mirror=False)
    w, h = p["photo_box_mm"][2], p["photo_box_mm"][3]
    box, logo = template.torn_layout(w, h)
    assert abs(template.window_aspect(p) - (box[2] - box[0]) / (box[3] - box[1])) < 1e-9
    red = _I.new("RGB", (1200, 900), (200, 20, 20))
    piece = imaging.render_print_piece(red, p, {}, 150)
    x0, y0 = imaging.mm2px(p["photo_box_mm"][0], 150), imaging.mm2px(p["photo_box_mm"][1], 150)
    pw, ph = imaging.mm2px(w, 150), imaging.mm2px(h, 150)
    px = lambda fx, fy: piece.getpixel((x0 + int(pw * fx), y0 + int(ph * fy)))
    assert px(0.5, 0.45)[0] > 150 and px(0.5, 0.45)[1] < 80            # photo in the middle
    assert min(px(0.5, 0.005)) > 245                                  # white above the tear
    assert min(px(0.02, 0.9)) > 245 and min(px(0.98, 0.9)) > 245      # white beside the logo
    strip = [px(fx, (box[1] + 0.012 * min(w, h)) / h) for fx in (0.2, 0.4, 0.6, 0.8)]
    assert any(abs(c[0] - c[1]) < 40 and c[0] > 170 for c in strip)    # pale (washed-out) torn strip
    logo_px = [px(fx / 20, fy / 20) for fx in range(6, 15) for fy in range(17, 20)]
    assert any(max(c) - min(c) > 60 for c in logo_px)                 # coloured logo under the photo

    # in an order the print file uses it
    service.activate_session(sid)
    o = admin.post("/api/orders", json={"session_id": sid, "consent": True, "items": [{"key": "mug", "qty": 1}]}).json()
    import json as _j
    snap = _j.loads(db.q1("SELECT product_json FROM order_items WHERE order_id=?", (o["id"],))["product_json"])
    assert snap["template"] == "torn"
    service.build_print_files(o["id"])
    assert any(f.suffix == ".pdf" for f in service.order_dir(o["number"]).iterdir())


def test_torn_photo_without_logo(admin, phone):
    """v0.10.1: 📄 torn photo without the logo: only the photo, over the whole height."""
    from PIL import Image as _I
    from app import imaging, template
    sid = admin.post("/api/sessions").json()["id"]
    pid = upload(phone, sid).json()["id"]
    admin.post(f"/api/sessions/{sid}/confirm", json={"photo_id": pid})
    r = admin.put(f"/api/sessions/{sid}/products/mug/template", json={"on": True, "style": "torn_nologo"})
    assert r.status_code == 200, r.text
    mug = next(p for p in r.json()["products"] if p["key"] == "mug")
    assert mug["template_key"] == "torn_nologo" and admin.get(mug["preview"]).status_code == 200
    base = config.product_map()["mug"]
    with_logo = dict(base, template="torn", mirror=False)
    no_logo = dict(base, template="torn_nologo", mirror=False)
    assert template.window_aspect(no_logo) < template.window_aspect(with_logo)   # taller photo
    piece = imaging.render_print_piece(_I.new("RGB", (1200, 900), (200, 20, 20)), no_logo, {}, 150)
    x0, y0 = imaging.mm2px(base["photo_box_mm"][0], 150), imaging.mm2px(base["photo_box_mm"][1], 150)
    pw, ph = imaging.mm2px(base["photo_box_mm"][2], 150), imaging.mm2px(base["photo_box_mm"][3], 150)
    px = lambda fx, fy: piece.getpixel((x0 + int(pw * fx), y0 + int(ph * fy)))
    assert px(0.5, 0.5)[0] > 150 and px(0.5, 0.5)[1] < 80
    assert px(0.5, 0.82)[0] > 150 and px(0.5, 0.82)[1] < 80         # photo where the logo used to be
    assert min(px(0.5, 0.995)) > 245                                 # white under the bottom tear
    region = [px(fx / 20, fy / 40) for fx in range(1, 20) for fy in range(37, 40)]
    assert not any(c[0] < 160 and c[0] - c[2] > 60 for c in region if c[1] < 60 and c[0] < 150)   # no dark-red logo
