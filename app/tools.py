"""Tools the agents may call. Every tool takes the OBO user_id taken from the verified token."""
import logging
from datetime import date

from .db import conn
from .guardrails.tool_policy import opa_decide, queue_for_approval

log = logging.getLogger("app.tools")
RETURN_WINDOW_DAYS = 30


def get_order(order_id: str, user_id: str):
    if not opa_decide("read_order")["allow"]:
        return None
    c = conn()
    try:      # ONE query that checks owner and fetches the order (control 9: the relation is user -> order in the same table)
        row = c.execute("SELECT * FROM orders WHERE order_id=? AND user_id=?", (order_id, user_id)).fetchone()
    finally:
        c.close()
    return dict(row) if row else None


def list_orders(user_id: str):
    c = conn()
    rows = [dict(r) for r in c.execute("SELECT * FROM orders WHERE user_id=?", (user_id,))]
    c.close()
    return rows


def check_inventory(sku: str):
    c = conn()
    rows = [dict(r) for r in c.execute("SELECT * FROM inventory WHERE sku=? OR sku LIKE ? ORDER BY distance_km", (sku, sku + "-%"))]
    c.close()
    return rows


def return_eligibility(order: dict) -> dict:
    if order["final_sale"]:
        return {"eligible": False, "reason": "final-sale item"}
    if not order["delivered_on"]:
        return {"eligible": False, "reason": "order not delivered yet"}
    days = (date.today() - date.fromisoformat(order["delivered_on"])).days
    if days > RETURN_WINDOW_DAYS:
        return {"eligible": False, "reason": f"{days} days since delivery (limit {RETURN_WINDOW_DAYS})"}
    return {"eligible": True, "reason": f"{days} days since delivery", "max_refund": order["price"]}


def request_refund(order: dict, user_id: str) -> dict:
    el = return_eligibility(order)
    if not el["eligible"]:
        log.info("refund DENIED order=%s reason=%s", order["order_id"], el["reason"])
        return {"status": "DENIED", "reason": el["reason"]}
    amount = float(order["price"])
    c = conn()
    prior = c.execute("SELECT id, status FROM refunds WHERE order_id=? AND status IN ('AUTO_APPROVED','PENDING_HITL','APPROVED') "
                      "ORDER BY id LIMIT 1", (order["order_id"],)).fetchone()
    c.close()
    if prior:                                   # one refund per order: a repeat message must never pay twice
        log.warning("refund DUPLICATE order=%s user=%s existing=%s/%s", order["order_id"], user_id, prior["id"], prior["status"])
        return {"status": "ALREADY_REQUESTED", "refund_id": prior["id"], "previous_status": prior["status"], "amount": amount}
    d = opa_decide("request_refund", amount=amount)
    if d["allow"]:
        c = conn()
        c.execute("INSERT INTO refunds(order_id,user_id,amount,status,reason) VALUES(?,?,?,?,?)",
                  (order["order_id"], user_id, amount, "AUTO_APPROVED", d["reason"]))
        c.commit()
        c.close()
        log.info("refund AUTO_APPROVED order=%s user=%s amount=%.2f", order["order_id"], user_id, amount)
        return {"status": "AUTO_APPROVED", "amount": amount}
    if d["hitl"]:
        rid = queue_for_approval(order["order_id"], user_id, amount, d["reason"])
        log.warning("refund needs SUPERVISOR order=%s user=%s amount=%.2f refund_id=%s", order["order_id"], user_id, amount, rid)
        return {"status": "PENDING_SUPERVISOR", "amount": amount, "refund_id": rid}
    return {"status": "DENIED", "reason": d["reason"]}
