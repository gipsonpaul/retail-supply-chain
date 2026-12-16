"""Load customers, orders and stock from CSV (command line, API or the Admin page all use this one module).

Rules
  * Strict checks on every row; the error list names the CSV line number.
  * All-or-nothing by default: if any row is bad, nothing is written (partial=True imports the good rows).
  * dry_run=True checks the file and reports, but writes nothing.
  * Roles (customer / supervisor / admin) can NEVER come from a CSV. They come only from the login token.
  * Free-text fields must not contain card numbers, IDs or secrets (demo data must be fake).
  * An existing order can be updated, but never moved to a different customer.
"""
import csv
import io
import logging
import re
from datetime import date, timedelta

from .accounts import ROLES, USERNAME_RX, active_admin_count, hash_password, is_hash, password_problem
from .db import conn
from .guardrails.input_rails import detect_pii

log = logging.getLogger("app.import")

MAX_ROWS = 5000
KINDS = ("users", "accounts", "orders", "inventory")
STATUSES = {"PROCESSING", "IN_TRANSIT", "DELIVERED", "CANCELLED"}

# kind -> (required columns, optional columns)
COLUMNS = {
    "users": (["user_id", "display_name"], []),
    "accounts": (["username", "role"], ["password", "password_hash", "customer_id", "display_name"]),
    "orders": (["order_id", "user_id", "sku", "item", "price", "status"],
               ["carrier", "tracking", "eta", "delivered_on", "final_sale"]),
    "inventory": (["sku", "warehouse", "qty", "distance_km", "name"], []),
}
TEMPLATES = {
    "users": "user_id,display_name\nuser-erin,Erin (Demo)\n",
    "accounts": ("username,password,role,customer_id,display_name\n"
                 "erin,Erin#Pass2026,user,user-erin,Erin (Demo)\n"
                 "approver2,Review#Pass2026,approver,,Second Approver\n"),
    "orders": ("order_id,user_id,sku,item,price,status,carrier,tracking,eta,delivered_on,final_sale\n"
               "ORD-9001,user-erin,SKU-HEAD,Wireless Headphones,39.99,DELIVERED,DHL,TRK900,,-3d,0\n"
               "ORD-9002,user-erin,SKU-LAPT,Laptop 14in,899.00,IN_TRANSIT,UPS,TRK901,+2d,,0\n"),
    "inventory": "sku,warehouse,qty,distance_km,name\nSKU-HEAD,WH-South,10,200,Wireless Headphones\n",
}
HELP = {
    "username": "lowercase letters, digits, . _ - (3-40 chars), e.g. erin",
    "role": "user (own chat only), approver (approvals + chat for any customer) or admin (everything)",
    "password": "8+ characters with a letter and a digit. It is hashed on import and never stored. Or use password_hash instead",
    "customer_id": "for role 'user': the customer this login belongs to (must already exist). Leave empty for approver/admin",
    "user_id": "lowercase letters, digits, - or _ (3-40 chars), e.g. user-erin",
    "order_id": "ORD- followed by digits, e.g. ORD-9001",
    "sku": "SKU- followed by capitals/digits/dashes, e.g. SKU-HEAD",
    "status": "one of " + ", ".join(sorted(STATUSES)),
    "eta/delivered_on": "a date like 2026-12-24, or relative like -5d (5 days ago) or +2d (in 2 days)",
    "final_sale": "0 or 1 (or yes/no)",
}

MAX_ROWS_BY_KIND = {"accounts": 500}
_USER_RX = re.compile(r"^[a-z0-9][a-z0-9_-]{2,39}$")
_ORDER_RX = re.compile(r"^ORD-\d{3,12}$")
_SKU_RX = re.compile(r"^SKU-[A-Z0-9-]{2,30}$")
_SENSITIVE = {"CREDIT_CARD", "US_SSN", "AADHAAR", "PAN", "IBAN", "PASSPORT", "API_KEY", "JWT", "UK_NINO", "GSTIN", "UPI_ID"}


class RowError(ValueError):
    pass


def _clean(row: dict) -> dict:
    return {(k or "").strip().lower(): (v or "").strip() for k, v in row.items() if k is not None}


def _text(row, field, required=True, maxlen=80):
    v = row.get(field, "")
    if required and not v:
        raise RowError(f"'{field}' is empty")
    if len(v) > maxlen:
        raise RowError(f"'{field}' is longer than {maxlen} characters")
    bad = {t for _, _, _, t in detect_pii(v)} & _SENSITIVE
    if bad:
        raise RowError(f"'{field}' looks like personal or secret data ({', '.join(sorted(bad))}). Do not import real personal data")
    return v


def _date(v: str, field: str, today: date):
    if not v:
        return None
    m = re.fullmatch(r"([+-])(\d{1,4})d", v)
    if m:
        return str(today + timedelta(days=int(m.group(2)) * (1 if m.group(1) == "+" else -1)))
    try:
        return str(date.fromisoformat(v))
    except ValueError:
        raise RowError(f"'{field}' must be like 2026-12-24 or -5d / +2d, got '{v}'")


def _int(v: str, field: str, lo=0, hi=10_000_000):
    try:
        n = int(v)
    except ValueError:
        raise RowError(f"'{field}' must be a whole number, got '{v}'")
    if not lo <= n <= hi:
        raise RowError(f"'{field}' must be between {lo} and {hi}")
    return n


def _validate(kind: str, r: dict, today: date) -> dict:
    if kind == "accounts":
        uname, role = r.get("username", "").lower(), r.get("role", "").lower()
        if not USERNAME_RX.match(uname):
            raise RowError(f"username '{uname}' is not valid ({HELP['username']})")
        if role not in ROLES:
            raise RowError(f"role '{r.get('role', '')}' is not valid ({HELP['role']})")
        pw, ph = r.get("password", ""), r.get("password_hash", "")
        if bool(pw) == bool(ph):
            raise RowError("give exactly one of 'password' or 'password_hash'")
        if pw and password_problem(pw, uname):
            raise RowError(password_problem(pw, uname))          # the message never contains the password
        if ph and not is_hash(ph):
            raise RowError("password_hash is not in the expected format (pbkdf2_sha256$...)")
        cid = r.get("customer_id", "")
        if role == "user" and not _USER_RX.match(cid):
            raise RowError("role 'user' needs a valid customer_id (an existing customer)")
        if role != "user" and cid:
            raise RowError("only role 'user' has a customer_id; leave it empty for approver and admin")
        return {"username": uname, "role": role, "password": pw, "password_hash": ph, "customer_id": cid or None,
                "display_name": _text(r, "display_name", required=False, maxlen=60) or uname}
    if kind == "users":
        uid = r.get("user_id", "")
        if not _USER_RX.match(uid):
            raise RowError(f"user_id '{uid}' is not valid ({HELP['user_id']})")
        return {"user_id": uid, "display_name": _text(r, "display_name", maxlen=60)}
    if kind == "orders":
        oid, uid, sku = r.get("order_id", ""), r.get("user_id", ""), r.get("sku", "")
        if not _ORDER_RX.match(oid):
            raise RowError(f"order_id '{oid}' is not valid ({HELP['order_id']})")
        if not _USER_RX.match(uid):
            raise RowError(f"user_id '{uid}' is not valid ({HELP['user_id']})")
        if not _SKU_RX.match(sku):
            raise RowError(f"sku '{sku}' is not valid ({HELP['sku']})")
        try:
            price = round(float(r.get("price", "")), 2)
        except ValueError:
            raise RowError(f"price must be a number, got '{r.get('price', '')}'")
        if not 0 < price <= 100_000:
            raise RowError("price must be more than 0 and at most 100000")
        status = r.get("status", "").upper()
        if status not in STATUSES:
            raise RowError(f"status '{r.get('status', '')}' is not valid ({HELP['status']})")
        delivered, eta = _date(r.get("delivered_on", ""), "delivered_on", today), _date(r.get("eta", ""), "eta", today)
        if status == "DELIVERED" and not delivered:
            raise RowError("a DELIVERED order needs a delivered_on date")
        if status != "DELIVERED" and delivered:
            raise RowError(f"delivered_on is set but status is {status}")
        fs = r.get("final_sale", "0").lower() or "0"
        if fs not in ("0", "1", "yes", "no", "true", "false"):
            raise RowError(f"final_sale must be 0 or 1, got '{fs}'")
        return {"order_id": oid, "user_id": uid, "sku": sku, "item": _text(r, "item"), "price": price, "status": status,
                "carrier": _text(r, "carrier", False, 30) or "-", "tracking": _text(r, "tracking", False, 40) or "-",
                "eta": eta, "delivered_on": delivered, "final_sale": 1 if fs in ("1", "yes", "true") else 0}
    sku = r.get("sku", "")
    if not _SKU_RX.match(sku):
        raise RowError(f"sku '{sku}' is not valid ({HELP['sku']})")
    wh = _text(r, "warehouse", maxlen=30)
    return {"sku": sku, "warehouse": wh, "qty": _int(r.get("qty", ""), "qty"),
            "distance_km": _int(r.get("distance_km", ""), "distance_km", 0, 40000), "name": _text(r, "name", maxlen=60)}


def import_rows(kind: str, rows: list, *, dry_run=False, partial=False, create_missing_users=True, actor="system", today=None) -> dict:
    """Validate and (unless dry_run) write rows. Returns a report dict; never raises for bad data."""
    today = today or date.today()
    rep = {"kind": kind, "dry_run": dry_run, "rows": len(rows), "added": 0, "updated": 0, "created_users": [],
           "errors": [], "warnings": [], "committed": False}
    if kind not in KINDS:
        rep["errors"].append({"line": 0, "error": f"unknown kind '{kind}' (use {', '.join(KINDS)})"})
        return rep
    limit = MAX_ROWS_BY_KIND.get(kind, MAX_ROWS)
    if len(rows) > limit:
        rep["errors"].append({"line": 0, "error": f"too many rows ({len(rows)}); the limit is {limit} per import"})
        return rep
    good, seen = [], set()
    for i, raw in enumerate(rows, start=2):               # line 1 is the header
        try:
            row = _validate(kind, _clean(raw), today)
            key = tuple(row[k] for k in {"users": ("user_id",), "accounts": ("username",), "orders": ("order_id",), "inventory": ("sku", "warehouse")}[kind])
            if key in seen:
                raise RowError(f"duplicate {'/'.join(key)} earlier in this file")
            seen.add(key)
            good.append((i, row))
        except RowError as e:
            rep["errors"].append({"line": i, "error": str(e)})
    if rep["errors"] and not partial:
        log.warning("import %s REJECTED by %s: %d error(s) in %d rows (nothing written)", kind, actor, len(rep["errors"]), len(rows))
        return rep

    c = conn()
    try:
        users = {r[0] for r in c.execute("SELECT user_id FROM users")}
        applied, touched = [], []
        for line, row in good:
            if kind == "users":
                exists = row["user_id"] in users
                if not dry_run:
                    c.execute("INSERT INTO users(user_id, display_name) VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET display_name=excluded.display_name",
                              (row["user_id"], row["display_name"]))
                users.add(row["user_id"])
            elif kind == "accounts":
                prev = c.execute("SELECT role FROM accounts WHERE username=?", (row["username"],)).fetchone()
                if row["role"] == "user" and row["customer_id"] not in users:
                    rep["errors"].append({"line": line, "error": f"unknown customer_id '{row['customer_id']}' (import customers first)"})
                    continue
                if prev and prev["role"] == "admin" and row["role"] != "admin" and active_admin_count(exclude=row["username"]) == 0:
                    rep["errors"].append({"line": line, "error": "this would remove the last active admin"})
                    continue
                exists = prev is not None
                if exists:
                    rep["warnings"].append(f"line {line}: account '{row['username']}' already exists. Its password, role and customer "
                                           f"are REPLACED{' (dry run: nothing changed)' if dry_run else ''}")
                touched.append(f"{row['username']}:{row['role']}")
                if not dry_run:
                    ph = row["password_hash"] or hash_password(row["password"])
                    c.execute("""INSERT INTO accounts(username,password_hash,role,customer_id,display_name) VALUES(?,?,?,?,?)
                                 ON CONFLICT(username) DO UPDATE SET password_hash=excluded.password_hash, role=excluded.role,
                                 customer_id=excluded.customer_id, display_name=excluded.display_name, failed_attempts=0, locked_until=0""",
                              (row["username"], ph, row["role"], row["customer_id"], row["display_name"]))
            elif kind == "orders":
                prev = c.execute("SELECT user_id FROM orders WHERE order_id=?", (row["order_id"],)).fetchone()
                if prev and prev["user_id"] != row["user_id"]:
                    rep["errors"].append({"line": line, "error": f"{row['order_id']} already belongs to {prev['user_id']}; an order can't be moved to another customer"})
                    continue
                if row["user_id"] not in users:
                    if not create_missing_users:
                        rep["errors"].append({"line": line, "error": f"unknown user_id '{row['user_id']}' (import users first)"})
                        continue
                    rep["created_users"].append(row["user_id"])
                    rep["warnings"].append(f"line {line}: customer '{row['user_id']}' did not exist and is created automatically. Check for typos")
                    if not dry_run:
                        c.execute("INSERT INTO users(user_id, display_name) VALUES(?,?)", (row["user_id"], row["user_id"]))
                    users.add(row["user_id"])
                exists = prev is not None
                if not dry_run:
                    c.execute("""INSERT INTO orders(order_id,user_id,sku,item,price,status,carrier,tracking,eta,delivered_on,final_sale)
                                 VALUES(:order_id,:user_id,:sku,:item,:price,:status,:carrier,:tracking,:eta,:delivered_on,:final_sale)
                                 ON CONFLICT(order_id) DO UPDATE SET sku=excluded.sku,item=excluded.item,price=excluded.price,status=excluded.status,
                                 carrier=excluded.carrier,tracking=excluded.tracking,eta=excluded.eta,delivered_on=excluded.delivered_on,final_sale=excluded.final_sale""", row)
            else:
                prev = c.execute("SELECT 1 FROM inventory WHERE sku=? AND warehouse=?", (row["sku"], row["warehouse"])).fetchone()
                exists = prev is not None
                if not dry_run:
                    if exists:
                        c.execute("UPDATE inventory SET qty=?, distance_km=?, name=? WHERE sku=? AND warehouse=?",
                                  (row["qty"], row["distance_km"], row["name"], row["sku"], row["warehouse"]))
                    else:
                        c.execute("INSERT INTO inventory(sku,warehouse,qty,distance_km,name) VALUES(?,?,?,?,?)",
                                  (row["sku"], row["warehouse"], row["qty"], row["distance_km"], row["name"]))
            applied.append(exists)
        if rep["errors"] and not partial:                 # a row failed during the write phase: undo everything
            c.rollback()
            log.warning("import %s REJECTED by %s during write (rolled back)", kind, actor)
            rep["created_users"] = []
            return rep
        rep["added"], rep["updated"] = applied.count(False), applied.count(True)
        if dry_run:
            c.rollback()
        else:
            c.commit()
            rep["committed"] = True
    except Exception:
        c.rollback()
        log.error("import %s FAILED unexpectedly (rolled back)", kind, exc_info=True)
        rep["errors"].append({"line": 0, "error": "internal error while writing; nothing was saved. See the server log"})
        rep["committed"] = False
    finally:
        c.close()
    log.info("import %s by %s: dry_run=%s added=%d updated=%d errors=%d created_users=%s", kind, actor, dry_run,
             rep["added"], rep["updated"], len(rep["errors"]), rep["created_users"])
    if rep["committed"]:
        from .guardrails.output_rails import audit
        audit("data_import", actor, kind=kind, added=rep["added"], updated=rep["updated"],
              **({"accounts": ",".join(touched)} if kind == "accounts" else {}))
    return rep


def import_csv(kind: str, text: str, **kw) -> dict:
    """Parse CSV text, check the header, then import_rows()."""
    rep_err = lambda msg: {"kind": kind, "dry_run": kw.get("dry_run", False), "rows": 0, "added": 0, "updated": 0,
                           "created_users": [], "errors": [{"line": 1, "error": msg}], "warnings": [], "committed": False}
    if kind not in KINDS:
        return rep_err(f"unknown kind '{kind}' (use {', '.join(KINDS)})")
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    head = [(h or "").strip().lower() for h in (reader.fieldnames or [])]
    req, opt = COLUMNS[kind]
    missing = [c for c in req if c not in head]
    if missing:
        return rep_err(f"missing column(s): {', '.join(missing)}. Expected: {', '.join(req + opt)}")
    unknown = [h for h in head if h and h not in req + opt]
    rows = list(reader)
    rep = import_rows(kind, rows, **kw)
    for u in unknown:
        rep["warnings"].append(f"column '{u}' is not used and was ignored" + (" (roles can only come from login, never from a file)" if u == "role" else ""))
    return rep
