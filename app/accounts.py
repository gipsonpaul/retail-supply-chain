"""Login accounts: username + password + role. (Customers' order data lives in the separate `users` table.)

Account roles (what people see in files and screens)  ->  internal role used by the policy code
    user      -> customer     chats as their own customer only
    approver  -> supervisor   approvals + chat as any customer
    admin     -> admin        everything

Passwords are never stored: only a salted PBKDF2-SHA256 hash. Wrong passwords lock the account for a while.
"""
import hashlib
import hmac
import logging
import os
import re
import secrets
import time

from .db import conn

log = logging.getLogger("app.accounts")

ROLES = ("user", "approver", "admin")
ROLE_TO_INTERNAL = {"user": "customer", "approver": "supervisor", "admin": "admin"}
INTERNAL_TO_ROLE = {v: k for k, v in ROLE_TO_INTERNAL.items()}
USERNAME_RX = re.compile(r"^[a-z0-9][a-z0-9._-]{2,39}$")
MAX_FAILS = int(os.getenv("LOGIN_MAX_FAILS", "5"))
LOCK_SECONDS = int(os.getenv("LOGIN_LOCK_MINUTES", "15")) * 60
_COMMON = {"password", "password1", "12345678", "123456789", "qwerty123", "letmein123", "admin123", "welcome1", "iloveyou1"}


# ----------------------------------------------------------------- hashing
def _iterations() -> int:
    return int(os.getenv("PASSWORD_HASH_ITERATIONS", "600000"))


def hash_password(password: str, iterations: int = None) -> str:
    it, salt = iterations or _iterations(), secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf8"), salt, it)
    return f"pbkdf2_sha256${it}${salt.hex()}${dk.hex()}"


def is_hash(value: str) -> bool:
    return bool(re.fullmatch(r"pbkdf2_sha256\$\d{3,9}\$[0-9a-f]{32}\$[0-9a-f]{64}", value or ""))


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, it, salt, good = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf8"), bytes.fromhex(salt), int(it))
        return hmac.compare_digest(dk.hex(), good)
    except Exception:
        return False


def password_problem(password: str, username: str = "") -> str:
    """Return why a password is not acceptable, or '' if it is fine. Never echoes the password."""
    if len(password) < 8:
        return "password must be at least 8 characters"
    if len(password) > 128:
        return "password is too long (max 128)"
    if not (re.search(r"[A-Za-z]", password) and re.search(r"\d", password)):
        return "password must contain at least one letter and one digit"
    if password.lower() in _COMMON or (username and password.lower() == username.lower()):
        return "password is too easy to guess"
    return ""


# ----------------------------------------------------------------- lookups
def get_account(username: str):
    c = conn()
    try:
        row = c.execute("SELECT * FROM accounts WHERE username=?", ((username or "").strip().lower(),)).fetchone()
        return dict(row) if row else None
    finally:
        c.close()


def public_view(acc: dict) -> dict:
    """Account fields that are safe to send to a browser (never the hash)."""
    return {"username": acc["username"], "role": acc["role"], "customer_id": acc["customer_id"] or "",
            "display_name": acc["display_name"] or acc["username"], "active": bool(acc["active"]),
            "locked": (acc["locked_until"] or 0) > time.time(), "last_login": acc["last_login"] or ""}


_DUMMY = None


def authenticate(username: str, password: str):
    """Returns (account, reason). reason is for the server log only; callers show one generic message."""
    global _DUMMY
    username = (username or "").strip().lower()
    acc = get_account(username)
    if acc is None:
        _DUMMY = _DUMMY or hash_password("not-a-real-password-1")
        verify_password(password or "", _DUMMY)                        # same work as a real check: no timing hint
        return None, "unknown username"
    if not acc["active"]:
        verify_password(password or "", acc["password_hash"])
        return None, "account is disabled"
    now = time.time()
    if (acc["locked_until"] or 0) > now:
        return None, f"account is locked for another {int(acc['locked_until'] - now)}s"
    c = conn()
    try:
        if verify_password(password or "", acc["password_hash"]):
            c.execute("UPDATE accounts SET failed_attempts=0, locked_until=0, last_login=datetime('now') WHERE username=?", (username,))
            c.commit()
            return acc, "ok"
        fails = (acc["failed_attempts"] or 0) + 1
        if fails >= MAX_FAILS:
            c.execute("UPDATE accounts SET failed_attempts=0, locked_until=? WHERE username=?", (now + LOCK_SECONDS, username))
            reason = f"wrong password; account LOCKED for {LOCK_SECONDS // 60} min after {MAX_FAILS} failures"
        else:
            c.execute("UPDATE accounts SET failed_attempts=? WHERE username=?", (fails, username))
            reason = f"wrong password ({fails}/{MAX_FAILS})"
        c.commit()
        return None, reason
    finally:
        c.close()


# ----------------------------------------------------------------- changes
def active_admin_count(exclude: str = "") -> int:
    c = conn()
    try:
        return c.execute("SELECT COUNT(*) FROM accounts WHERE role='admin' AND active=1 AND username<>?", (exclude,)).fetchone()[0]
    finally:
        c.close()


def set_password(username: str, new_password: str) -> str:
    """Returns '' on success or a problem text."""
    problem = password_problem(new_password, username)
    if problem:
        return problem
    c = conn()
    try:
        n = c.execute("UPDATE accounts SET password_hash=?, failed_attempts=0, locked_until=0 WHERE username=?",
                      (hash_password(new_password), username)).rowcount
        c.commit()
    finally:
        c.close()
    return "" if n else "no such account"


def set_active(username: str, active: bool) -> str:
    acc = get_account(username)
    if not acc:
        return "no such account"
    if not active and acc["role"] == "admin" and active_admin_count(exclude=username) == 0:
        return "this is the last active admin; create another admin first"
    c = conn()
    try:
        c.execute("UPDATE accounts SET active=? WHERE username=?", (1 if active else 0, username))
        c.commit()
    finally:
        c.close()
    return ""


def unlock(username: str) -> bool:
    c = conn()
    try:
        n = c.execute("UPDATE accounts SET failed_attempts=0, locked_until=0 WHERE username=?", (username,)).rowcount
        c.commit()
        return bool(n)
    finally:
        c.close()
