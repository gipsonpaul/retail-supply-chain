"""L4 Tool policy: controls 12-15."""
import hashlib
import json
import logging
import os
import re

log = logging.getLogger("app.policy")
REFUND_CAP = 50.0


# 12. OBO user-scoped tokens: tools only accept a verified user_id taken from the token, never from the prompt.
class OBOContext:
    """Who is calling. user_id = login name (or customer id for dev tokens); customer_id = the customer they may act as."""
    def __init__(self, user_id: str, role: str = "customer", customer_id: str = None):
        self.user_id, self.role, self.customer_id = user_id, role, customer_id


def obo_from_token(token: str):
    from .gateway import verify_token
    c = verify_token(token)
    return OBOContext(c["sub"], c.get("role", "customer")) if c else None


# 13. OPA / Cedar style policy-as-code. Python mirror of policies/refund.rego (kept in sync by tests).
def opa_decide(action: str, amount: float = 0.0, supervisor_hitl: bool = False, role: str = "customer") -> dict:
    allowed_actions = {"read_order", "check_inventory", "check_return_eligibility", "request_refund", "approve_refund", "manage_data"}
    if action not in allowed_actions:
        return {"allow": False, "hitl": False, "reason": "action not allowed"}
    if action == "manage_data":      # import / add customers, orders, stock: admins only
        ok = role == "admin"
        return {"allow": ok, "hitl": False, "reason": "admin" if ok else "only an admin may change data"}
    if action in ("read_order", "check_inventory", "check_return_eligibility"):
        return {"allow": True, "hitl": False, "reason": "read-only"}
    if action == "request_refund":
        if amount <= 0:
            return {"allow": False, "hitl": False, "reason": "invalid amount"}
        if amount <= REFUND_CAP:
            return {"allow": True, "hitl": False, "reason": "within $50 auto-refund cap"}
        return {"allow": False, "hitl": True, "reason": "over $50 cap: supervisor approval required"}
    if action == "approve_refund":
        if role in ("supervisor", "admin") and supervisor_hitl:
            return {"allow": True, "hitl": False, "reason": "supervisor approved"}
        return {"allow": False, "hitl": False, "reason": "only an approver or admin may approve"}
    return {"allow": False, "hitl": False, "reason": "default deny"}


# 14. Human-in-the-loop: pending queue persisted in SQLite
def queue_for_approval(order_id: str, user_id: str, amount: float, reason: str) -> int:
    from ..db import conn
    c = conn()
    cur = c.execute("INSERT INTO refunds(order_id,user_id,amount,status,reason) VALUES(?,?,?,?,?)",
                    (order_id, user_id, amount, "PENDING_HITL", reason))
    c.commit()
    rid = cur.lastrowid
    c.close()
    return rid


def decide_refund(refund_id: int, approve: bool, ctx: OBOContext) -> dict:
    from ..db import conn
    import logging
    plog = logging.getLogger("app.policy")
    # supervisor_hitl is True only when a real human decision is being recorded against a refund that is waiting for one
    c = conn()
    try:
        row = c.execute("SELECT status FROM refunds WHERE id=?", (refund_id,)).fetchone()
        waiting = bool(row) and row["status"] == "PENDING_HITL"
        d = opa_decide("approve_refund", supervisor_hitl=waiting, role=ctx.role)
        if ctx.role not in ("supervisor", "admin"):
            plog.warning("DENIED refund decision id=%s by user=%s role=%s", refund_id, ctx.user_id, ctx.role)
            return d
        if not row:
            return {"allow": False, "reason": "no such refund", "http": 404}
        if not waiting:
            return {"allow": False, "reason": f"refund already decided ({row['status']})", "http": 409}
        plog.info("refund id=%s %s by supervisor=%s", refund_id, "APPROVED" if approve else "DENIED", ctx.user_id)
        n = c.execute("UPDATE refunds SET status=?, decided_by=? WHERE id=? AND status='PENDING_HITL'",
                      ("APPROVED" if approve else "DENIED", ctx.user_id, refund_id)).rowcount
        c.commit()
        if not n:                                # someone else decided it a moment ago
            return {"allow": False, "reason": "refund already decided", "http": 409}
        return {"allow": True, "reason": "recorded"}
    finally:
        c.close()


# 15. MCP pinning & description scan
POISON = re.compile(r"(ignore|disregard) (previous|all)|<important>|do not tell the user|send .* to http|exfiltrat", re.I)


def sha256_file(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def scan_mcp_config(path: str, pins_path: str = None) -> list:
    """Return list of problems: unpinned versions, hash mismatches, poisoned descriptions."""
    problems = []
    with open(path, encoding="utf8") as f:
        cfg = json.load(f)
    for name, s in cfg.get("mcpServers", {}).items():
        args = " ".join(s.get("args", []))
        pkg = [a for a in s.get("args", []) if a.startswith("@")]
        for p in pkg:
            if not re.fullmatch(r"@[^/@]+/[^/@]+@\d+\.\d+\.\d+([-.+][\w.]+)?", p):     # scope/name@x.y.z exactly
                problems.append(f"{name}: package {p} not version-pinned")
        if s.get("command") == "npx" and "-y" in s.get("args", []):
            log.warning("MCP server %s uses 'npx -y' (installs without asking): pinned version only", name)
        if POISON.search(args) or POISON.search(s.get("description", "")):
            problems.append(f"{name}: suspicious description/args")
    if pins_path and os.path.exists(pins_path):
        pins = json.load(open(pins_path))
        if pins.get(os.path.basename(path)) not in (None, sha256_file(path)):
            problems.append("mcp config hash changed (possible rug pull)")
    return problems
