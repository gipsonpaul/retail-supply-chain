"""Orders / inventory / refunds database (SQLite).

Demo data lives in data/demo/*.csv and is loaded only into EMPTY tables, so real data is never overwritten.
Set SEED_DEMO_DATA=0 in production so no demo customers are created.
"""
import logging
import os
import sqlite3

log = logging.getLogger("app.db")
DB_PATH = os.getenv("DB_PATH", os.path.join(os.path.dirname(__file__), "..", "data", "retail_orders.db"))
DEMO_DIR = os.getenv("DEMO_DATA_DIR", os.path.join(os.path.dirname(__file__), "..", "data", "demo"))


def conn():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    return c


def init_db(reset=False):
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    if reset and os.path.exists(DB_PATH):
        os.remove(DB_PATH)
    c = conn()
    c.executescript("""
    CREATE TABLE IF NOT EXISTS users(user_id TEXT PRIMARY KEY, display_name TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE IF NOT EXISTS accounts(username TEXT PRIMARY KEY, password_hash TEXT NOT NULL, role TEXT NOT NULL,
        customer_id TEXT, display_name TEXT, active INTEGER DEFAULT 1, failed_attempts INTEGER DEFAULT 0,
        locked_until REAL DEFAULT 0, last_login TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE IF NOT EXISTS orders(order_id TEXT PRIMARY KEY, user_id TEXT, sku TEXT, item TEXT,
        price REAL, status TEXT, carrier TEXT, tracking TEXT, eta TEXT, delivered_on TEXT, final_sale INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS inventory(sku TEXT, warehouse TEXT, qty INTEGER, distance_km INTEGER, name TEXT);
    CREATE TABLE IF NOT EXISTS refunds(id INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT, user_id TEXT,
        amount REAL, status TEXT, reason TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP);
    """)
    if "decided_by" not in [r[1] for r in c.execute("PRAGMA table_info(refunds)")]:      # older databases
        c.execute("ALTER TABLE refunds ADD COLUMN decided_by TEXT")
    c.commit()
    empty = {t: not c.execute(f"SELECT 1 FROM {t}").fetchone() for t in ("users", "accounts", "orders", "inventory")}
    c.close()
    if os.getenv("SEED_DEMO_DATA", "1") != "1":
        log.info("Demo data seeding is OFF (SEED_DEMO_DATA=0)")
        return
    from .data_import import import_csv
    for kind in ("users", "accounts", "orders", "inventory"):   # customers first: accounts and orders refer to them
        path = os.path.join(DEMO_DIR, f"{kind}.csv")
        if empty[kind] and os.path.exists(path):
            rep = import_csv(kind, open(path, encoding="utf8").read(), actor="seed")
            if rep["errors"]:
                log.error("Demo %s data could not be loaded: %s", kind, rep["errors"][:3])
