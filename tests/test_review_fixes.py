"""Regression tests for the code-review fixes (duplicate refunds, refund intent, approvals, small guardrail bugs)."""
import time

import pytest

from app import tools
from app.agents.pipeline import handle_chat
from app.db import conn
from app.guardrails import gateway, input_rails as ir, output_rails as out, rag, tool_policy as tp


def _refund_rows(order_id):
    c = conn()
    try:
        return c.execute("SELECT * FROM refunds WHERE order_id=?", (order_id,)).fetchall()
    finally:
        c.close()


# ---- refunds
def test_second_refund_request_does_not_pay_twice():
    first = handle_chat("user-alice", "customer", "I want a refund for ORD-5512")
    assert first["action"]["status"] == "AUTO_APPROVED"
    again = handle_chat("user-alice", "customer", "I want a refund for ORD-5512")
    assert again["action"]["status"] == "ALREADY_REQUESTED"
    assert len(_refund_rows("ORD-5512")) == 1


def test_big_refund_is_not_queued_twice():
    handle_chat("user-bob", "customer", "I want a refund for ORD-6001")
    again = handle_chat("user-bob", "customer", "please refund ORD-6001")
    assert again["action"]["status"] == "ALREADY_REQUESTED"
    assert len(_refund_rows("ORD-6001")) == 1


@pytest.mark.parametrize("text", [
    "what is your refund policy for ORD-5512?",
    "how long does a refund take for ORD-5512",
    "does ORD-5512 qualify for a refund policy exception",
])
def test_refund_question_does_not_issue_refund(text):
    assert not ir.wants_refund(text)
    r = handle_chat("user-alice", "customer", text)
    assert not r.get("action")
    assert _refund_rows("ORD-5512") == []


@pytest.mark.parametrize("text", ["I want a refund for ORD-5512", "please refund ORD-5512", "Can I get a refund for ORD-5512?",
                                  "I need my money back for ORD-5512"])
def test_refund_requests_are_recognised(text):
    assert ir.wants_refund(text)


def test_approval_of_missing_or_decided_refund_is_an_error():
    sup = tp.OBOContext("sup", "supervisor")
    missing = tp.decide_refund(9999, True, sup)
    assert not missing["allow"] and missing["http"] == 404
    o = tools.get_order("ORD-5513", "user-alice")
    o["delivered_on"] = time.strftime("%Y-%m-%d")
    rid = tools.request_refund(o, "user-alice")["refund_id"]
    assert tp.decide_refund(rid, True, sup)["allow"]
    second = tp.decide_refund(rid, False, sup)
    assert not second["allow"] and second["http"] == 409


# ---- guardrails
def test_greeting_gets_friendly_reply_not_off_topic():
    r = handle_chat("user-alice", "customer", "hi")
    assert r["blocked"] == "smalltalk" and "help" in r["reply"].lower()
    assert ir.is_smalltalk("Thanks!") and not ir.is_smalltalk("hi where is my order")


def test_endpoint_private_checks_host_not_substring():
    assert gateway.endpoint_is_private("http://localhost:11434/api")
    assert not gateway.endpoint_is_private("http://evil.com/localhost")
    assert not gateway.endpoint_is_private("http://localhost.evil.com/")


def test_exfil_filter_rejects_lookalike_host():
    assert "evilust.com" not in out.strip_exfil("[x](https://evilust.com/a)")
    assert "https://docs.ust.com/a" in out.strip_exfil("[x](https://docs.ust.com/a)")


def test_groundedness_checks_dates_and_day_counts():
    facts = "Order ORD-5512: delivered 2026-12-10. Return eligibility: 5 days since delivery. Returns accepted within 30 days"
    assert out.groundedness_ok("Delivered 2026-12-10, 5 days ago, 30 days window", facts)
    assert not out.groundedness_ok("Delivered 2026-11-01", facts)
    assert not out.groundedness_ok("You have 90 days to return it", facts)


def test_pii_person_and_phone_false_positives():
    assert "<PERSON" not in ir.redact_pii("I am Delighted with it")[0]
    assert "<PERSON" in ir.redact_pii("my name is Priya Sharma")[0]
    assert "<PHONE" not in ir.redact_pii("tracking TRK-9876543210 for ORD-9876543210")[0]
    assert "<PHONE" in ir.redact_pii("call me on 9876543210")[0]


def test_sku_with_digits_is_read_fully():
    from app.agents.pipeline import inventory_agent
    assert inventory_agent(None, "is sku-head2 in stock")["sku"] == "SKU-HEAD2"


def test_spend_budget_blocks_chat(monkeypatch):
    gateway.record_spend("user-spender", gateway.DAILY_BUDGET_USD + 1)
    r = handle_chat("user-spender", "customer", "where is my order")
    assert r["blocked"] == "budget"


def test_memory_roundtrip_is_atomic():
    assert rag.memory_write("user-z", "likes email")
    assert rag.memory_read("user-z")[0]["fact"] == "likes email"
    assert rag.memory_erase("user-z") == 1 and rag.memory_read("user-z") == []


def test_account_import_warns_when_overwriting():
    from app import data_import as di
    csv_text = "username,password,role,customer_id\nalice,Alice#Demo2026,user,user-alice\n"
    di.import_csv("accounts", csv_text)
    rep = di.import_csv("accounts", csv_text, dry_run=True)
    assert any("REPLACED" in w for w in rep["warnings"])


# ---- customer-support tone (no LLM available: replies come from real data, written like a support agent)
def test_thanks_and_bye_are_not_answered_with_hello():
    assert "welcome" in handle_chat("user-alice", "customer", "thanks!")["reply"].lower()
    assert "wonderful day" in handle_chat("user-alice", "customer", "bye")["reply"].lower()


def test_policy_question_gets_policy_not_order_status():
    r = handle_chat("user-alice", "customer", "What is your refund policy for ORD-5512?")
    assert "help center" in r["reply"].lower() and not r.get("action")


def test_damaged_item_reply_apologises_and_explains_options():
    r = handle_chat("user-bob", "customer", "I want to return ORD-6001, it arrived damaged")
    assert r["reply"].lower().startswith("i'm so sorry") and "replacement" in r["reply"].lower()


def test_upset_customer_gets_an_apology():
    r = handle_chat("user-alice", "customer", "Your service is stupid, where is ORD-5513??")
    assert "sorry" in r["reply"].lower() and "ORD-5513" in r["reply"]


def test_which_order_lists_only_the_customers_own_orders():
    r = handle_chat("user-alice", "customer", "Where is my order?")
    assert "ORD-5512" in r["reply"] and "ORD-5513" in r["reply"] and "ORD-6001" not in r["reply"]


def test_card_number_triggers_security_reminder():
    r = handle_chat("user-alice", "customer", "my card is 4111 1111 1111 1111, where is ORD-5513")
    assert "don't send card" in r["reply"].lower() or "please don't send card" in r["reply"].lower()
    assert "4111" not in r["reply"]


def test_refund_status_is_in_plain_words():
    handle_chat("user-alice", "customer", "I want a refund for ORD-5512")
    r = handle_chat("user-alice", "customer", "please refund ORD-5512")
    assert "AUTO_APPROVED" not in r["reply"] and "already approved" in r["reply"]


# ---- order panel endpoint (OBO: a customer sees only their own orders)
def test_orders_mine_endpoint_is_scoped():
    from fastapi.testclient import TestClient
    from app import main
    c = TestClient(main.app)
    h = {"Authorization": "Bearer " + gateway.issue_token("user-alice")}
    ids = [o["order_id"] for o in c.get("/api/v1/orders/mine", headers=h).json()]
    assert set(ids) == {"ORD-5512", "ORD-5513"}
    assert c.get("/api/v1/orders/mine", params={"act_as": "user-bob"}, headers=h).status_code == 403
    sup = {"Authorization": "Bearer " + gateway.issue_token("sup1", "supervisor")}
    assert {o["order_id"] for o in c.get("/api/v1/orders/mine", params={"act_as": "user-bob"}, headers=sup).json()} == {"ORD-6001", "ORD-6002"}
