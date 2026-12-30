"""Paths, settings and product catalogue.

Application code lives in the app folder; everything the booth produces
(database, photos, print files, certificates, edited settings) lives in a
separate data folder so that a new version can replace the app folder safely.
"""
import copy
import json
import os
import secrets
import threading
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = APP_DIR / "static"
DEFAULT_PRODUCTS = APP_DIR / "config" / "products.json"

DATA_DIR = Path(os.environ.get("SANTA_DATA_DIR", Path.home() / "SantaPhotoGifts-Data")).expanduser()
DB_PATH = DATA_DIR / "santa.db"
SESSIONS_DIR = DATA_DIR / "sessions"
ORDERS_DIR = DATA_DIR / "orders"
CERTS_DIR = DATA_DIR / "certs"
MOCKUPS_DIR = DATA_DIR / "mockups"
TMP_DIR = DATA_DIR / "tmp"
SETTINGS_PATH = DATA_DIR / "settings.json"
PRODUCTS_PATH = DATA_DIR / "products.json"
SECRETS_PATH = DATA_DIR / "secrets.json"

PRINTER_DEFAULTS = {
    "label": "",
    "queue": "",            # CUPS queue name (lpstat -e)
    "mode": "preview",      # preview = open in Preview, direct = send with lp, files = only create files
    "lp_options": "",       # extra lp options, e.g. "-o media=A4 -o EPIJ_Qual=..."
    "sheet": "A4",
    "margin_mm": 5,
    "gap_mm": 4,
    "dpi": 300,
    "cut_marks": True,
}

DEFAULT_SETTINGS = {
    "http_port": 8080,
    "https_port": 8443,
    "phone_https": True,
    "lan_ip": "",                    # empty = detect automatically
    "retention_days": 30,            # photos of orders are deleted after N days
    "unordered_retention_hours": 24, # photos of families without an order
    "require_consent": True,
    "photos_per_session": 3,
    "allow_phone_new_session": True,
    "printers": {
        "sublimation": dict(PRINTER_DEFAULTS, label="Epson SureColor SC-F100 (sublimation)"),
        # 10x15 photos, printed by themselves as soon as the photo is confirmed: straight to the printer
        "photo": dict(PRINTER_DEFAULTS, label="Canon PIXMA TS3750i (φωτογραφία 10×15)", mode="direct",
                      sheet="10x15", margin_mm=0, gap_mm=0, cut_marks=False, lp_options="-o media=4x6 -o fit-to-page"),
    },
    "tv": {
        "title": "Santa’s Magic Gifts",
        "subtitle": "Η φωτογραφία σας με τον Άη Βασίλη, σε μαγικά δώρα!",
        "idle_text": "Ελάτε να φωτογραφηθείτε με τον Άη Βασίλη!",
        "show_prices": True,
        "thanks_seconds": 25,
    },
    "enhance": "normal",             # photo enhancement: off | soft | normal | strong
    "template": {
        "style": "red",                  # red | green | night
        "text": "Καλά Χριστούγεννα",     # greeting in the top band of large products
    },
}

SHEETS_MM = {
    "A4": (210, 297),
    "A5": (148, 210),
    "Letter": (215.9, 279.4),
    "10x15": (102, 152),
    "13x18": (127, 178),
}

_lock = threading.RLock()


def ensure_dirs():
    for d in (DATA_DIR, SESSIONS_DIR, ORDERS_DIR, CERTS_DIR, MOCKUPS_DIR, TMP_DIR):
        d.mkdir(parents=True, exist_ok=True)


def _deep_merge(base, override):
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _write_json(path: Path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def load_settings():
    with _lock:
        saved = {}
        if SETTINGS_PATH.exists():
            saved = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        s = _deep_merge(DEFAULT_SETTINGS, saved)
        # only the printers this version knows (v0.3.0 also had an "inkjet" printer)
        s["printers"] = {k: _deep_merge(PRINTER_DEFAULTS, s["printers"][k]) for k in DEFAULT_SETTINGS["printers"]}
        return s


def save_settings(update: dict):
    with _lock:
        saved = {}
        if SETTINGS_PATH.exists():
            saved = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        _write_json(SETTINGS_PATH, _deep_merge(saved, update))
        return load_settings()


def load_products():
    """Catalogue: the user's copy in the data folder, created from the default on first run.

    When a new version ships a new catalogue (higher catalog_version) the user's copy is
    replaced, keeping the prices/names of products that still exist (a backup is kept).
    """
    with _lock:
        default_data = json.loads(DEFAULT_PRODUCTS.read_text(encoding="utf-8"))
        if not PRODUCTS_PATH.exists():
            PRODUCTS_PATH.write_text(DEFAULT_PRODUCTS.read_text(encoding="utf-8"), encoding="utf-8")
        data = json.loads(PRODUCTS_PATH.read_text(encoding="utf-8"))
        if data.get("catalog_version", 1) < default_data.get("catalog_version", 1):
            old = {p["key"]: p for p in data.get("products", [])}
            PRODUCTS_PATH.with_name(f"products.v{data.get('catalog_version', 1)}.backup.json").write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            data = default_data
            for p in data["products"]:
                for k in ("price", "name", "enabled"):
                    if p["key"] in old and k in old[p["key"]]:
                        p[k] = old[p["key"]][k]
            _write_json(PRODUCTS_PATH, data)
        defaults = {p["key"]: p for p in default_data["products"]}
        # products that a newer version added (e.g. the 10x15 photo of v0.9): add them once, keep everything else
        have = {p["key"] for p in data["products"]}
        added = [p for p in default_data["products"] if p["key"] not in have and p["key"] not in data.get("seen_keys", [])]
        if added or "seen_keys" not in data:
            data["products"] += added
            data["seen_keys"] = sorted(have | set(defaults))
            _write_json(PRODUCTS_PATH, data)
        prods = []
        for p in data["products"]:
            merged = dict(defaults.get(p["key"], {}), **p)
            prods.append(merged)
        # magnets: on screen the bigger magnet looks bigger, in proportion to the real sizes
        magnets = [p for p in prods if p.get("preview") == "magnet"]
        if magnets:
            biggest = max(max(p["canvas_mm"]) for p in magnets)
            for p in magnets:
                p["preview_scale"] = round(min(1.0, max(0.5, max(p["canvas_mm"]) / biggest)), 3)
        data["products"] = prods
        return data


def default_product(key):
    for p in json.loads(DEFAULT_PRODUCTS.read_text(encoding="utf-8"))["products"]:
        if p["key"] == key:
            return p
    return None


def save_products(data: dict):
    with _lock:
        _write_json(PRODUCTS_PATH, data)


def product_map():
    return {p["key"]: p for p in load_products()["products"]}


def get_secret(name: str) -> str:
    with _lock:
        s = json.loads(SECRETS_PATH.read_text()) if SECRETS_PATH.exists() else {}
        if name not in s:
            s[name] = secrets.token_urlsafe(24)
            _write_json(SECRETS_PATH, s)
        return s[name]


def rotate_secret(name: str) -> str:
    with _lock:
        s = json.loads(SECRETS_PATH.read_text()) if SECRETS_PATH.exists() else {}
        s[name] = secrets.token_urlsafe(24)
        _write_json(SECRETS_PATH, s)
        return s[name]
