"""SQLite storage. One shared connection guarded by a lock (the booth has a handful of users)."""
import json
import sqlite3
import threading
import time

from . import config

_lock = threading.RLock()
_conn = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    number INTEGER NOT NULL,
    created_at REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'capturing',   -- capturing | confirmed | ordered | closed | purged
    selected_photo_id INTEGER,
    confirmed_at REAL,
    locked INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS photos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    seq INTEGER NOT NULL,
    created_at REAL NOT NULL,
    width INTEGER, height INTEGER,
    faces_json TEXT,
    deleted INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS crops (
    photo_id INTEGER NOT NULL,
    product_key TEXT NOT NULL,
    cx REAL NOT NULL, cy REAL NOT NULL, zoom REAL NOT NULL,
    PRIMARY KEY (photo_id, product_key)
);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    number INTEGER NOT NULL,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    photo_id INTEGER NOT NULL,
    created_at REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'new',      -- new | in_production | ready | delivered | cancelled
    customer_name TEXT, notes TEXT,
    total REAL NOT NULL,
    consent INTEGER NOT NULL DEFAULT 0,
    purged INTEGER NOT NULL DEFAULT 0,
    updated_at REAL
);
CREATE TABLE IF NOT EXISTS order_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    product_key TEXT NOT NULL,
    product_name TEXT NOT NULL,
    qty INTEGER NOT NULL,
    unit_price REAL NOT NULL,
    printer TEXT NOT NULL,
    crop_json TEXT NOT NULL,
    product_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS print_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER,
    printer TEXT NOT NULL,
    file TEXT NOT NULL,
    created_at REAL NOT NULL,
    ok INTEGER NOT NULL,
    message TEXT
);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS session_products (   -- per family: template on/off for one product
    session_id INTEGER NOT NULL,
    product_key TEXT NOT NULL,
    template TEXT,
    PRIMARY KEY (session_id, product_key)
);
"""


def connect():
    global _conn
    with _lock:
        if _conn is None:
            config.ensure_dirs()
            _conn = sqlite3.connect(str(config.DB_PATH), check_same_thread=False, isolation_level=None)
            _conn.row_factory = sqlite3.Row
            _conn.execute("PRAGMA journal_mode=WAL")
            _conn.execute("PRAGMA synchronous=NORMAL")
            _conn.executescript(SCHEMA)
        return _conn


def close():
    global _conn
    with _lock:
        if _conn is not None:
            _conn.close()
            _conn = None


def q(sql, args=()):
    with _lock:
        return [dict(r) for r in connect().execute(sql, args).fetchall()]


def q1(sql, args=()):
    rows = q(sql, args)
    return rows[0] if rows else None


def ex(sql, args=()):
    with _lock:
        cur = connect().execute(sql, args)
        return cur.lastrowid


class transaction:
    """with db.transaction(): ...  (re-entrant thanks to the RLock)"""

    def __enter__(self):
        _lock.acquire()
        connect().execute("BEGIN IMMEDIATE")
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            connect().execute("ROLLBACK" if exc_type else "COMMIT")
        finally:
            _lock.release()
        return False


def kv_get(k, default=None):
    r = q1("SELECT v FROM kv WHERE k=?", (k,))
    return json.loads(r["v"]) if r else default


def kv_set(k, v):
    ex("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, json.dumps(v)))


def now():
    return time.time()
