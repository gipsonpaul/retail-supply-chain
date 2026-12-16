"""Saved knowledge vectors in SQLite (sqlite-vec). Uses a tiny fake encoder, so no model download is needed."""
import builtins
import hashlib
import logging
import sqlite3

import numpy as np
import pytest

from app import knowledge, vector_store

pytest.importorskip("sqlite_vec")

DIM = 16


class FakeModel:
    """Bag-of-words vectors: texts sharing words point the same way. Counts how many texts it encoded."""
    def __init__(self):
        self.encoded = 0

    def encode(self, texts, normalize_embeddings=True, show_progress_bar=False):
        self.encoded += len(texts)
        out = []
        for t in texts:
            v = np.zeros(DIM, dtype=np.float32)
            for w in knowledge.tokenize(t):
                v[int(hashlib.md5(w.encode()).hexdigest(), 16) % DIM] += 1.0
            n = np.linalg.norm(v)
            out.append(v / n if n else v)
        return np.array(out)


def _doc(title, audience, sections):
    body = "".join(f"## {h}\n{t}\n" for h, t in sections)
    return f"---\ntitle: {title}\naudience: {audience}\n---\n# {title}\n{body}"


@pytest.fixture
def kb(tmp_path, monkeypatch):
    d = tmp_path / "kb"
    d.mkdir()
    (d / "ship.md").write_text(_doc("Shipping", "public", [("Delivery time", "parcels arrive in five days"),
                                                           ("Abroad", "we ship to canada and mexico")]), encoding="utf-8")
    (d / "staff.md").write_text(_doc("Playbook", "staff", [("Fraud", "fraud signals need escalation")]), encoding="utf-8")
    monkeypatch.setenv("VECTOR_DB_PATH", str(tmp_path / "vec.db"))
    monkeypatch.delenv("VECTOR_STORE", raising=False)
    model = FakeModel()
    monkeypatch.setattr(knowledge, "load_embedding_model", lambda: model)
    return d, model, tmp_path / "vec.db"


def _rows(db):
    c = sqlite3.connect(db)
    try:
        return c.execute("select count(*) from kb_embeddings").fetchone()[0]
    finally:
        c.close()


# ------------------------------------------------------------------ the store itself
def test_store_saves_searches_and_prunes(tmp_path):
    st = vector_store.SqliteVecStore(str(tmp_path / "s.db"))
    a, b = np.eye(3, dtype=np.float32)[0], np.eye(3, dtype=np.float32)[1]
    ids = st.add("m", [("ha", a), ("hb", b)])
    assert st.lookup("m", ["ha", "hb", "hz"]) == ids
    assert st.add("m", [("ha", a)]) == {"ha": ids["ha"]}                 # same text is not saved twice
    found = st.search("m", a, 5)
    assert [i for i, _ in found] == [ids["ha"], ids["hb"]]
    assert found[0][1] == pytest.approx(1.0) and found[1][1] == pytest.approx(0.0, abs=1e-6)   # cosine similarity
    assert st.prune("m", {ids["ha"]}) == 1 and st.count("m") == 1
    assert [i for i, _ in st.search("m", a, 5)] == [ids["ha"]]


def test_store_keeps_models_apart(tmp_path):
    st = vector_store.SqliteVecStore(str(tmp_path / "s.db"))
    st.add("m1", [("h", np.ones(4, dtype=np.float32) / 2)])
    st.add("m2", [("h", np.ones(8, dtype=np.float32) / np.sqrt(8))])    # other model, other size
    assert st.count("m1") == 1 and st.count("m2") == 1
    st.prune("m1", set())
    assert st.count("m1") == 0 and st.count("m2") == 1


def test_model_key_ignores_folder():
    assert vector_store.model_key("/srv/models/all-MiniLM-L6-v2") == vector_store.model_key(r"C:\x\models\all-MiniLM-L6-v2/")


# ------------------------------------------------------------------ the retriever using it
def test_vectors_are_saved_and_reused_after_restart(kb):
    d, model, db = kb
    r = knowledge.SemanticRetriever(str(d))
    hits = r.search("do you ship to canada", "customer", 2)
    assert hits and hits[0]["section"] == "Abroad" and "vid" not in hits[0] and "vec" not in hits[0]
    assert model.encoded == 3 + 1 and _rows(db) == 3                    # 3 chunks + the question
    st = r.stats()
    assert st["vector_store"].startswith("sqlite-vec") and st["saved_vectors"] == 3

    model.encoded = 0
    r2 = knowledge.SemanticRetriever(str(d))                            # "restart": new retriever, same database
    assert r2.search("do you ship to canada", "customer", 2)[0]["section"] == "Abroad"
    assert model.encoded == 1                                           # only the question; chunks came from SQLite


def test_edited_article_encodes_only_what_changed(kb):
    d, model, db = kb
    knowledge.SemanticRetriever(str(d)).stats()
    model.encoded = 0
    (d / "ship.md").write_text(_doc("Shipping", "public", [("Delivery time", "parcels arrive in five days"),
                                                           ("Abroad", "we ship worldwide now")]), encoding="utf-8")
    r = knowledge.SemanticRetriever(str(d))
    r.stats()
    assert model.encoded == 1 and _rows(db) == 3                        # one new vector, the old one removed


def test_staff_chunks_stay_hidden_with_saved_vectors(kb):
    d, _, _ = kb
    r = knowledge.HybridRetriever(str(d))
    assert all(h["audience"] == "public" for h in r.search("fraud signals escalation", "customer", 5, 0.0))
    assert any(h["doc"] == "staff.md" for h in r.search("fraud signals escalation", "supervisor", 5, 0.0))


def test_memory_mode_saves_nothing(kb, monkeypatch):
    d, _, db = kb
    monkeypatch.setenv("VECTOR_STORE", "memory")
    r = knowledge.SemanticRetriever(str(d))
    assert r.search("do you ship to canada", "customer", 2)[0]["section"] == "Abroad"
    assert r.stats()["vector_store"] == "memory" and not db.exists()


def test_without_sqlite_vec_falls_back_to_memory(kb, monkeypatch, caplog):
    d, _, _ = kb
    real = builtins.__import__

    def fake(name, *a, **k):
        if name == "sqlite_vec":
            raise ImportError("no sqlite_vec here")
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", fake)
    r = knowledge.SemanticRetriever(str(d))
    assert r.search("do you ship to canada", "customer", 2)[0]["section"] == "Abroad"
    assert r.stats()["vector_store"] == "memory"
    assert any(rec.levelno == logging.WARNING and "keeping vectors in memory" in rec.getMessage() for rec in caplog.records)


def test_broken_vector_search_falls_back_to_keywords(kb, monkeypatch, caplog):
    d, _, _ = kb
    r = knowledge.SemanticRetriever(str(d))
    r.stats()

    def boom(*a, **k):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(r._store, "search", boom)
    hits = r.search("ship canada mexico", "customer", 2, 0.0)
    assert hits and hits[0]["section"] == "Abroad"                      # keyword search answered
    assert "vector search failed" in caplog.text
