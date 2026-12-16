"""The help-center articles themselves: well-formed, safe to index, and found for the questions real customers ask."""
import os
import re

import pytest

from app import knowledge
from app.guardrails.rag import sanitise_doc

KB = knowledge.KNOWLEDGE_DIR
FILES = sorted(f for f in os.listdir(KB) if f.endswith(".md"))
needs_model = pytest.mark.skipif(not os.path.isdir(os.path.join(knowledge.PROJECT_ROOT, "models", "all-MiniLM-L6-v2")),
                                 reason="model not downloaded (python scripts/download_model.py)")


@pytest.fixture(autouse=True)
def _reset():
    knowledge.reset()
    yield
    knowledge.reset()


def _read(f):
    with open(os.path.join(KB, f), encoding="utf-8") as fh:
        return fh.read()


# ------------------------------------------------------------------ hygiene (no model needed)
def test_knowledge_base_is_a_real_help_center():
    st = knowledge.BM25Retriever().stats()
    assert len(st["documents"]) >= 20 and st["chunks"] >= 120
    cats = {d["category"] for d in st["documents"]}
    assert {"faq", "policy", "manual", "shipping", "internal"} <= cats


@pytest.mark.parametrize("f", FILES)
def test_every_article_has_a_complete_header(f):
    meta, body = knowledge.parse_document(_read(f), f)
    assert meta["title"] != f and meta["audience"] in ("public", "staff") and re.match(r"\d{4}-\d{2}-\d{2}$", meta["updated"])
    assert len(knowledge.chunk_document(body)) >= 3, "an article needs at least three ## sections"
    if f.startswith("internal_"):
        assert meta["audience"] == "staff", "internal articles must be hidden from customers"


@pytest.mark.parametrize("f", FILES)
def test_no_article_line_is_removed_by_the_injection_filter(f):
    _, body = knowledge.parse_document(_read(f), f)
    assert sanitise_doc(body) == body                                   # real content must never look like an attack


@pytest.mark.parametrize("f", FILES)
def test_articles_never_ask_for_sensitive_details(f):
    text = _read(f).lower()
    assert not re.search(r"\b(send|tell|give|share) us (your )?(password|full card number|card number|id number|passport)", text)


def test_articles_agree_on_the_core_policy():
    """New articles must not contradict the official return policy."""
    allt = " ".join(_read(f) for f in FILES)
    assert "within 30 days of delivery" in allt or "within 30 days of the delivery date" in allt
    assert not re.search(r"\b(14|60|90)[- ]day return", allt, re.I)
    assert not re.search(r"refunds? (up to|of up to) \$(?!50\b)\d+ (are|is) approved automatically", allt, re.I)


@pytest.mark.parametrize("q,doc", [("how do I download my data", "privacy_and_data_requests.md"),
                                   ("I forgot my password", "account_and_sign_in.md"),
                                   ("can I use two discount codes", "promotions_and_discount_codes.md"),
                                   ("gift card balance", "gift_cards.md")])
def test_keyword_search_finds_new_articles(q, doc):
    hits = knowledge.BM25Retriever().search(q, "customer", 3, 3.0)
    assert hits and hits[0]["doc"] == doc, [(h["doc"], h["section"]) for h in hits]


def test_staff_guides_are_hidden_from_customers_in_keyword_search():
    r = knowledge.BM25Retriever()
    q = "partial refund supervisor decline goodwill credit carrier trace signature"
    assert all(h["audience"] == "public" for h in r.search(q, "customer", 10, 0.0))
    assert {"internal_refund_decision_guide.md", "internal_carrier_claims.md"} & {h["doc"] for h in r.search(q, "supervisor", 10, 0.0)}


# ------------------------------------------------------------------ meaning-based search over the full set
@needs_model
@pytest.mark.parametrize("q,doc", [
    ("how do I get a copy of everything you know about me", "privacy_and_data_requests.md"),
    ("my account is locked", "account_and_sign_in.md"),
    ("why was I charged twice", "payments_and_billing.md"),
    ("do you price match", "payments_and_billing.md"),
    ("my discount code does not work", "promotions_and_discount_codes.md"),
    ("how do I check my gift card balance", "gift_cards.md"),
    ("what does IN_TRANSIT mean", "order_status_and_tracking.md"),
    ("when will headphones be back in stock", "stock_and_availability.md"),
    ("are trail runners waterproof", "manual_trail_runner_shoes.md"),
    ("can I return the cap", "product_cap.md"),
    ("my laptop battery is swelling", "product_safety_and_recalls.md"),
    ("do you recycle old phones", "sustainability_and_recycling.md"),
    ("how can I stop my order", "faq_general.md"),
    ("how long does shipping take", "faq_shipping.md"),
])
def test_hybrid_finds_the_right_article(q, doc):
    hits = knowledge.HybridRetriever().search(q, "customer", 3, 3.0)
    assert hits and hits[0]["doc"] == doc, [(h["doc"], h["section"]) for h in hits]


@needs_model
def test_staff_guides_reach_supervisors_only():
    r = knowledge.HybridRetriever()
    q = "parcel delivered with signature but customer says it never arrived"
    assert all(h["audience"] == "public" for h in r.search(q, "customer", 4, 3.0))
    assert r.search(q, "supervisor", 4, 3.0)[0]["doc"] == "internal_carrier_claims.md"
