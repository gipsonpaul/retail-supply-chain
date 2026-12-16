import csv
import logging
import os
import time
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

load_dotenv()
from .logging_setup import setup_logging  # noqa: E402

setup_logging()
log = logging.getLogger("app.api")

from . import accounts, data_import, knowledge  # noqa: E402
from .agents.pipeline import handle_chat  # noqa: E402
from .db import DEMO_DIR, conn, init_db  # noqa: E402
from .guardrails import gateway  # noqa: E402
from .guardrails.output_rails import audit, sigma_event  # noqa: E402
from .guardrails.tool_policy import OBOContext, decide_refund, opa_decide  # noqa: E402

@asynccontextmanager
async def lifespan(_app):
    _startup()
    yield


app = FastAPI(title="Retail CX Orchestrator", lifespan=lifespan)
init_db()

TOKEN_TTL = int(os.getenv("TOKEN_TTL_SECONDS", "28800"))      # 8 hours


def dev_login_on() -> bool:
    return os.getenv("ALLOW_DEV_LOGIN", "0") == "1"


def _startup():
    from . import llm_router
    log.info("Starting Retail CX Orchestrator | mode=%s dev_login=%s",
             os.getenv("GUARDRAILS_MODE", "FULL_PRODUCTION"), dev_login_on())
    if dev_login_on():
        log.warning("Dev login is ON (ALLOW_DEV_LOGIN=1). Anyone can mint a token. Use only for tests; turn it off.")
    if os.getenv("OIDC_SECRET", "dev-secret") in ("dev-secret", "change-me-dev-secret"):
        log.warning("OIDC_SECRET is the default value. Change it before production.")
    if accounts.active_admin_count() == 0:
        log.error("No active admin account exists, so nobody can manage data. Create one: python scripts/create_account.py <name> --role admin")
    llm_router.check_models()
    if os.getenv("RETRIEVER", "bm25").lower() != "bm25":        # load the meaning-search model now, not on the first customer question
        st = knowledge.get_retriever().stats()
        log.info("Knowledge search: retriever=%s chunks=%s semantic_ready=%s", st.get("retriever"), st["chunks"], st.get("semantic_ready"))


@app.exception_handler(Exception)
async def unhandled_error(request: Request, exc: Exception):
    """Any bug or crash is written to the log as an ERROR with the full traceback; the caller gets a safe 500."""
    log.error("UNHANDLED ERROR %s %s: %s: %s", request.method, request.url.path, type(exc).__name__, exc, exc_info=exc)
    return JSONResponse({"detail": "internal error"}, status_code=500)


@app.middleware("http")
async def access_log(request: Request, call_next):
    t0 = time.time()
    try:
        resp = await call_next(request)
    except Exception:
        log.exception("UNHANDLED ERROR %s %s", request.method, request.url.path)
        raise
    ms = (time.time() - t0) * 1000
    lvl = logging.ERROR if resp.status_code >= 500 else logging.WARNING if resp.status_code >= 400 else logging.INFO
    log.log(lvl, "%s %s -> %s (%.0f ms)", request.method, request.url.path, resp.status_code, ms)
    return resp


# ---------------------------------------------------------------- who is calling
def current_user(authorization: str = Header(default="")) -> OBOContext:
    claims = gateway.verify_token(authorization.removeprefix("Bearer ").strip())
    if not claims:
        log.warning("Auth failed: missing, invalid or expired token")
        raise HTTPException(401, "invalid or expired token")
    if claims.get("acct"):
        # Real login. The role comes from the database on EVERY request, so disabling an account or changing its
        # role takes effect immediately, even for a token that was issued earlier.
        acc = accounts.get_account(claims["sub"])
        if not acc or not acc["active"]:
            log.warning("Auth failed: account '%s' is missing or disabled", claims["sub"])
            raise HTTPException(401, "account is not active")
        return OBOContext(acc["username"], accounts.ROLE_TO_INTERNAL[acc["role"]], acc["customer_id"])
    if not dev_login_on():
        log.warning("Auth failed: token without an account rejected (ALLOW_DEV_LOGIN is off)")
        raise HTTPException(401, "invalid or expired token")
    role = claims.get("role", "customer")                    # dev tokens only (tests / local scripts)
    return OBOContext(claims["sub"], role, claims["sub"] if role == "customer" else None)


def require_approver(ctx: OBOContext = Depends(current_user)) -> OBOContext:
    if ctx.role not in ("supervisor", "admin"):
        log.warning("DENIED approver action for user=%s role=%s", ctx.user_id, ctx.role)
        raise HTTPException(403, "approvers and admins only")
    return ctx


def require_admin(ctx: OBOContext = Depends(current_user)) -> OBOContext:
    if not opa_decide("manage_data", role=ctx.role)["allow"]:
        log.warning("DENIED admin action for user=%s role=%s", ctx.user_id, ctx.role)
        raise HTTPException(403, "admins only")
    return ctx


# ---------------------------------------------------------------- models
class LoginIn(BaseModel):
    username: str = Field(max_length=60)
    password: str = Field(max_length=200)


class ChangePasswordIn(BaseModel):
    old_password: str = Field(max_length=200)
    new_password: str = Field(max_length=200)


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    act_as: str = ""             # approvers/admins: which customer to chat as


class DecideIn(BaseModel):
    approve: bool


class ImportIn(BaseModel):
    kind: str
    csv_text: str = Field(max_length=1_000_000)
    dry_run: bool = False
    partial: bool = False


class UserIn(BaseModel):
    user_id: str
    display_name: str


class AccountIn(BaseModel):
    username: str
    password: str = Field(max_length=200)
    role: str
    customer_id: str = ""
    display_name: str = ""


class PasswordIn(BaseModel):
    password: str = Field(max_length=200)


class ActiveIn(BaseModel):
    active: bool


class OrderIn(BaseModel):
    order_id: str
    user_id: str
    sku: str
    item: str
    price: float
    status: str = "PROCESSING"
    carrier: str = ""
    tracking: str = ""
    eta: str = ""
    delivered_on: str = ""
    final_sale: str = "0"


class StockIn(BaseModel):
    sku: str
    warehouse: str
    qty: int
    distance_km: int = 0
    name: str


# ---------------------------------------------------------------- public
@app.get("/healthz")
def healthz():
    return {"status": "ok", "mode": os.getenv("GUARDRAILS_MODE", "FULL_PRODUCTION")}


@app.post("/api/v1/dev-token/{user_id}")
def dev_token(user_id: str, role: str = "customer"):
    """Test/dev shortcut: a token for any user without a password. OFF unless ALLOW_DEV_LOGIN=1. Never enable in production."""
    if not dev_login_on():
        raise HTTPException(404)
    return {"token": gateway.issue_token(user_id, role)}


@app.get("/api/v1/auth/demo-logins")
def demo_logins():
    """Shown on the login page ONLY while demo data is on (SEED_DEMO_DATA=1). Empty in production."""
    if os.getenv("SEED_DEMO_DATA", "1") != "1" or os.getenv("SHOW_DEMO_LOGINS", "1") == "0":
        return []
    try:
        with open(os.path.join(DEMO_DIR, "accounts.csv"), encoding="utf8") as f:
            return [{"username": r["username"], "password": r["password"], "role": r["role"]} for r in csv.DictReader(f)]
    except OSError:
        return []


@app.post("/api/v1/auth/login")
def login(body: LoginIn, request: Request):
    ip = request.client.host if request.client else "unknown"
    if not gateway.rate_limit_ok(f"login:{ip}"):
        log.warning("LOGIN rate limit hit from %s", ip)
        raise HTTPException(429, "too many login attempts, wait a minute")
    acc, reason = accounts.authenticate(body.username, body.password)
    shown = body.username if accounts.USERNAME_RX.match(body.username.lower()) else "<not a valid username>"   # never log a pasted password
    if not acc:
        log.warning("LOGIN FAILED username=%s ip=%s: %s", shown, ip, reason)
        audit("login_failed", shown, reason=reason, ip=ip)
        if "LOCKED" in reason:
            sigma_event("account_locked", "high", shown, f"too many failed logins from {ip}")
        raise HTTPException(401, "Invalid username or password (or the account is temporarily locked).")
    token = gateway.issue_token(acc["username"], accounts.ROLE_TO_INTERNAL[acc["role"]], ttl=TOKEN_TTL, acct=True)
    log.info("LOGIN ok username=%s role=%s ip=%s", acc["username"], acc["role"], ip)
    audit("login_ok", acc["username"], role=acc["role"], ip=ip)
    return {"token": token, "expires_in": TOKEN_TTL, **accounts.public_view(acc)}


@app.get("/api/v1/auth/me")
def me(ctx: OBOContext = Depends(current_user)):
    acc = accounts.get_account(ctx.user_id)
    return accounts.public_view(acc) if acc else {"username": ctx.user_id, "role": accounts.INTERNAL_TO_ROLE.get(ctx.role, ctx.role),
                                                  "customer_id": ctx.customer_id or "", "display_name": ctx.user_id}


@app.post("/api/v1/auth/change-password")
def change_password(body: ChangePasswordIn, ctx: OBOContext = Depends(current_user)):
    acc = accounts.get_account(ctx.user_id)
    if not acc or not accounts.verify_password(body.old_password, acc["password_hash"]):
        log.warning("PASSWORD CHANGE refused for %s: current password wrong", ctx.user_id)
        raise HTTPException(400, "current password is wrong")
    problem = accounts.set_password(ctx.user_id, body.new_password)
    if problem:
        raise HTTPException(400, problem)
    log.info("PASSWORD changed by %s", ctx.user_id)
    audit("password_changed", ctx.user_id)
    return {"ok": True}


# ---------------------------------------------------------------- chat
def _customer_exists(customer_id: str) -> bool:
    c = conn()
    try:
        return c.execute("SELECT 1 FROM users WHERE user_id=?", (customer_id,)).fetchone() is not None
    finally:
        c.close()


def _resolve_target(act_as: str, ctx: OBOContext, what: str = "chat") -> str:
    """Which customer this request is for. Customers: only themselves. Approvers/admins: any existing customer (audited)."""
    act_as = (act_as or "").strip()
    if ctx.role in ("supervisor", "admin"):
        target = act_as or ctx.customer_id
        if not target:
            raise HTTPException(400, "choose which customer to chat as")
        if not _customer_exists(target):
            raise HTTPException(404, "unknown customer")
        log.info("%s as customer=%s by %s (%s)", what, target, ctx.user_id, ctx.role)
        audit("act_as_customer", ctx.user_id, customer=target, via=what)
        return target
    target = ctx.customer_id
    if not target:
        raise HTTPException(403, "this login is not linked to a customer")
    if act_as and act_as != target:
        log.warning("DENIED act_as: %s (customer %s) tried to use %s as %s", ctx.user_id, target, what, act_as)
        sigma_event("act_as_denied", "high", ctx.user_id, f"tried to act as {act_as[:40]}")
        raise HTTPException(403, "you can only chat as yourself")
    return target


@app.post("/api/v1/chat")
def chat(body: ChatIn, ctx: OBOContext = Depends(current_user)):
    return handle_chat(_resolve_target(body.act_as, ctx), ctx.role, body.message)


@app.get("/api/v1/orders/mine")
def my_orders(act_as: str = "", ctx: OBOContext = Depends(current_user)):
    """The signed-in customer's own orders (for the order panel in the chat screen), newest first."""
    from . import tools
    return sorted(tools.list_orders(_resolve_target(act_as, ctx, "orders")), key=lambda o: o["order_id"], reverse=True)


@app.get("/api/v1/customers")
def customers(ctx: OBOContext = Depends(require_approver)):
    c = conn()
    rows = [dict(r) for r in c.execute("SELECT user_id, display_name FROM users ORDER BY user_id")]
    c.close()
    return rows


# ---------------------------------------------------------------- knowledge base (RAG)
@app.get("/api/v1/knowledge/search")
def knowledge_search(q: str = "", ctx: OBOContext = Depends(require_approver)):
    """Try the help-center search: what the assistant would be given for this question."""
    return knowledge.search(q[:300], ctx.role) if q.strip() else []


@app.get("/api/v1/admin/knowledge")
def knowledge_stats(ctx: OBOContext = Depends(require_admin)):
    return knowledge.get_retriever().stats()


# ---------------------------------------------------------------- refunds (approver + admin)
@app.get("/api/v1/refunds/pending")
def pending(ctx: OBOContext = Depends(require_approver)):
    c = conn()
    rows = [dict(r) for r in c.execute("SELECT * FROM refunds WHERE status='PENDING_HITL'")]
    c.close()
    return rows


@app.post("/api/v1/refunds/{refund_id}/decision")
def decision(refund_id: int, body: DecideIn, ctx: OBOContext = Depends(current_user)):
    r = decide_refund(refund_id, body.approve, ctx)
    if not r["allow"]:
        raise HTTPException(r.get("http", 403), r["reason"])
    return r


@app.post("/api/v1/smoke-test")
def smoke(ctx: OBOContext = Depends(current_user)):
    r = handle_chat(ctx.customer_id or "smoke-test", ctx.role, "Where is my order?")
    return {"ok": True, "provider": r.get("provider")}


# ---------------------------------------------------------------- admin: data
@app.get("/api/v1/admin/templates/{kind}")
def template(kind: str, ctx: OBOContext = Depends(require_admin)):
    if kind not in data_import.TEMPLATES:
        raise HTTPException(404, "unknown kind")
    return {"kind": kind, "csv": data_import.TEMPLATES[kind], "help": data_import.HELP}


@app.post("/api/v1/admin/import")
def admin_import(body: ImportIn, ctx: OBOContext = Depends(require_admin)):
    return data_import.import_csv(body.kind, body.csv_text, dry_run=body.dry_run, partial=body.partial, actor=ctx.user_id)


@app.post("/api/v1/admin/users")
def admin_add_user(body: UserIn, ctx: OBOContext = Depends(require_admin)):
    return data_import.import_rows("users", [body.model_dump()], actor=ctx.user_id)


@app.post("/api/v1/admin/orders")
def admin_add_order(body: OrderIn, ctx: OBOContext = Depends(require_admin)):
    return data_import.import_rows("orders", [{**body.model_dump(), "price": str(body.price)}], actor=ctx.user_id)


@app.post("/api/v1/admin/inventory")
def admin_add_stock(body: StockIn, ctx: OBOContext = Depends(require_admin)):
    return data_import.import_rows("inventory", [{k: str(v) for k, v in body.model_dump().items()}], actor=ctx.user_id)


@app.get("/api/v1/admin/users")
def admin_users(ctx: OBOContext = Depends(require_admin)):
    c = conn()
    rows = [dict(r) for r in c.execute("""SELECT u.user_id, u.display_name, COUNT(o.order_id) AS orders
                                          FROM users u LEFT JOIN orders o ON o.user_id=u.user_id GROUP BY u.user_id ORDER BY u.user_id""")]
    c.close()
    return rows


@app.get("/api/v1/admin/orders")
def admin_orders(user_id: str = "", ctx: OBOContext = Depends(require_admin)):
    c = conn()
    q, args = "SELECT * FROM orders", ()
    if user_id:
        q, args = q + " WHERE user_id=?", (user_id,)
    rows = [dict(r) for r in c.execute(q + " ORDER BY order_id", args)]
    c.close()
    return rows


@app.get("/api/v1/admin/inventory")
def admin_inventory(ctx: OBOContext = Depends(require_admin)):
    c = conn()
    rows = [dict(r) for r in c.execute("SELECT * FROM inventory ORDER BY sku, distance_km")]
    c.close()
    return rows


# ---------------------------------------------------------------- admin: login accounts
@app.get("/api/v1/admin/accounts")
def admin_accounts(ctx: OBOContext = Depends(require_admin)):
    c = conn()
    rows = [accounts.public_view(dict(r)) for r in c.execute("SELECT * FROM accounts ORDER BY username")]
    c.close()
    return rows                                                    # never includes password hashes


@app.post("/api/v1/admin/accounts")
def admin_add_account(body: AccountIn, ctx: OBOContext = Depends(require_admin)):
    return data_import.import_rows("accounts", [body.model_dump()], actor=ctx.user_id)


@app.post("/api/v1/admin/accounts/{username}/password")
def admin_reset_password(username: str, body: PasswordIn, ctx: OBOContext = Depends(require_admin)):
    problem = accounts.set_password(username.lower(), body.password)
    if problem:
        raise HTTPException(400, problem)
    log.warning("PASSWORD RESET for %s by admin %s", username, ctx.user_id)
    audit("password_reset", ctx.user_id, target=username)
    return {"ok": True}


@app.post("/api/v1/admin/accounts/{username}/active")
def admin_set_active(username: str, body: ActiveIn, ctx: OBOContext = Depends(require_admin)):
    username = username.lower()
    if not body.active and username == ctx.user_id:
        raise HTTPException(400, "you cannot disable your own account")
    problem = accounts.set_active(username, body.active)
    if problem:
        raise HTTPException(400, problem)
    log.warning("ACCOUNT %s %s by admin %s", username, "ENABLED" if body.active else "DISABLED", ctx.user_id)
    audit("account_enabled" if body.active else "account_disabled", ctx.user_id, target=username)
    return {"ok": True}


@app.post("/api/v1/admin/accounts/{username}/unlock")
def admin_unlock(username: str, ctx: OBOContext = Depends(require_admin)):
    if not accounts.unlock(username.lower()):
        raise HTTPException(404, "no such account")
    log.warning("ACCOUNT %s UNLOCKED by admin %s", username, ctx.user_id)
    audit("account_unlocked", ctx.user_id, target=username)
    return {"ok": True}
