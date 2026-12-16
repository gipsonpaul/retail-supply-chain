"""Knowledge base search (the "R" in RAG).

Documents (FAQs, shipping rules, product manuals...) are markdown files in data/knowledge/ (env KNOWLEDGE_DIR).
Each file starts with a small header:

    ---
    title: Shipping FAQ
    category: faq
    audience: public        # public = everyone, staff = approvers/admins only
    updated: 2026-11-03
    ---

The text is cut into chunks at every "## " heading, then ranked with BM25 (a classic keyword-ranking formula).
No model download or GPU is needed, results are repeatable and every score can be explained.
Set RETRIEVER in .env: bm25 (keywords, default), semantic (meaning, sentence-transformers) or hybrid (both merged, recommended).
Semantic/hybrid vectors are saved in SQLite with sqlite-vec (app/vector_store.py, VECTOR_STORE=sqlite|memory), so a
restart only encodes new or changed chunks. To use another search backend, write a class like BM25Retriever and
register it in RETRIEVERS.

Safety: every chunk is cleaned with sanitise_doc (control 10) when the index is built, and documents marked
audience=staff are never returned to customers (control 9, permission-aware retrieval).
"""
import logging
import math
import os
import re
import threading
from collections import Counter

from .guardrails.rag import sanitise_doc

log = logging.getLogger("app.knowledge")

KNOWLEDGE_DIR = os.getenv("KNOWLEDGE_DIR", os.path.join(os.path.dirname(__file__), "..", "data", "knowledge"))
STOPWORDS = set("""a an and are as at be but by can do does for from has have how i if in is it its me my of on or our so than that the
their them then there these they this to us was we were what when where which who why will with you your""".split())
STAFF_ROLES = ("supervisor", "admin")


def _stem(w: str) -> str:
    for suf in ("ing", "ed", "es", "s"):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            return w[: -len(suf)]
    return w


def tokenize(text: str) -> list:
    return [_stem(w) for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOPWORDS and len(w) > 1]


def parse_document(raw: str, filename: str) -> tuple:
    """Return (meta, body). Missing header fields get safe defaults (audience defaults to staff = hidden from customers)."""
    meta = {"title": filename, "category": "general", "audience": "staff", "updated": ""}
    body = raw
    m = re.match(r"\A---\s*\n(.*?)\n---\s*\n", raw, flags=re.S)
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip().lower()] = v.split("#")[0].strip()
        body = raw[m.end():]
    return meta, body


def chunk_document(body: str) -> list:
    """Split at '## ' headings. Returns [(section_title, text)]."""
    parts = re.split(r"(?m)^##\s+", body)
    chunks = []
    intro = re.sub(r"(?m)^#\s+.*$", "", parts[0]).strip()
    if intro:
        chunks.append(("Overview", intro))
    for p in parts[1:]:
        head, _, text = p.partition("\n")
        text = text.strip()
        if text:
            chunks.append((head.strip(), text))
    return chunks


class Retriever:
    """Contract for any search backend."""

    def search(self, query: str, role: str = "customer", k: int = 4, min_score: float = 0.0) -> list:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError


class BM25Retriever(Retriever):
    K1, B = 1.5, 0.75

    def __init__(self, directory: str | None = None):
        self.dir = directory or KNOWLEDGE_DIR
        self._lock = threading.RLock()
        self._sig = None
        self.chunks: list[dict] = []
        self._df: Counter = Counter()
        self._avg = 1.0

    # ---- index -------------------------------------------------------
    def _signature(self):
        if not os.path.isdir(self.dir):
            return ()
        out = []
        for f in sorted(os.listdir(self.dir)):
            if f.endswith(".md"):
                st = os.stat(os.path.join(self.dir, f))
                out.append((f, st.st_mtime_ns, st.st_size))
        return tuple(out)

    def _ensure(self):
        sig = self._signature()
        if sig == self._sig:
            return
        with self._lock:                                  # two requests must not rebuild the index at the same time
            sig = self._signature()
            if sig != self._sig:
                self._build(sig)

    def _build(self, sig):
        chunks, df = [], Counter()
        for f, _, _ in sig:
            try:
                with open(os.path.join(self.dir, f), encoding="utf-8") as fh:
                    raw = fh.read()
                meta, body = parse_document(raw, f)
                for section, text in chunk_document(body):
                    clean = sanitise_doc(text)
                    # headings count double so a question matching a heading ranks that section first
                    toks = tokenize(f"{meta['title']} {section} {section} {clean}")
                    chunks.append({"doc": f, "title": meta["title"], "section": section, "category": meta["category"],
                                   "audience": meta["audience"], "updated": meta["updated"], "text": clean,
                                   "tf": Counter(toks), "len": len(toks) or 1})
                    df.update(set(toks))
            except Exception as e:                       # one broken file must not take the whole knowledge base down
                log.error("KNOWLEDGE: could not index %s: %s: %s", f, type(e).__name__, e)
        self.chunks, self._df, self._sig = chunks, df, sig
        self._avg = sum(c["len"] for c in chunks) / len(chunks) if chunks else 1.0
        log.info("KNOWLEDGE index built: %d files, %d chunks from %s", len(sig), len(chunks), os.path.abspath(self.dir))
        if not chunks:
            log.warning("KNOWLEDGE base is empty. Answers will use the return policy only. Put .md files in %s", os.path.abspath(self.dir))

    # ---- search ------------------------------------------------------
    def _allowed(self, role: str) -> tuple:
        return ("public", "staff") if role in STAFF_ROLES else ("public",)          # control 9: permission-aware retrieval

    def _rank_bm25(self, query: str, role: str) -> list:
        """All matching chunks with their BM25 score, best first: [(score, chunk)]."""
        self._ensure()
        q = tokenize(query)
        if not q or not self.chunks:
            return []
        n, allowed, scored = len(self.chunks), self._allowed(role), []
        for c in self.chunks:
            if c["audience"] not in allowed:
                continue
            s = 0.0
            for t in set(q):
                f = c["tf"].get(t, 0)
                if not f:
                    continue
                idf = math.log(1 + (n - self._df[t] + 0.5) / (self._df[t] + 0.5))
                s += idf * f * (self.K1 + 1) / (f + self.K1 * (1 - self.B + self.B * c["len"] / self._avg))
            if s > 0:
                scored.append((s, c))
        scored.sort(key=lambda x: x[0], reverse=True)
        return scored

    @staticmethod
    def _public(c: dict, score: float, **extra) -> dict:
        return {**{k_: v for k_, v in c.items() if k_ not in ("tf", "len", "vec", "vid")}, "score": round(score, 2), **extra}

    def search(self, query: str, role: str = "customer", k: int = 4, min_score: float = 0.0) -> list:
        hits = [self._public(c, s) for s, c in self._rank_bm25(query, role)[:k] if s >= min_score]
        log.debug("KNOWLEDGE search %r role=%s -> %s", query[:80], role, [(h["doc"], h["section"], h["score"]) for h in hits])
        return hits

    def stats(self) -> dict:
        self._ensure()
        docs = {}
        for c in self.chunks:
            d = docs.setdefault(c["doc"], {"doc": c["doc"], "title": c["title"], "category": c["category"],
                                           "audience": c["audience"], "updated": c["updated"], "chunks": 0})
            d["chunks"] += 1
        return {"documents": list(docs.values()), "chunks": len(self.chunks), "directory": os.path.abspath(self.dir),
                "retriever": getattr(self, "kind", "bm25")}


# ======================================================================
# Meaning-based search (sentence-transformers) and the hybrid of both
# ======================================================================
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_model_cache: dict = {}


def _model_name() -> str:
    """EMBEDDING_MODEL, or the local copy in models/all-MiniLM-L6-v2 if present, or the Hugging Face name."""
    name = os.getenv("EMBEDDING_MODEL", "").strip()
    if name:
        local = name if os.path.isabs(name) else os.path.join(PROJECT_ROOT, name)
        return local if os.path.isdir(local) else name
    local = os.path.join(PROJECT_ROOT, "models", "all-MiniLM-L6-v2")
    return local if os.path.isdir(local) else "sentence-transformers/all-MiniLM-L6-v2"


def load_embedding_model():
    """Load once. Raises with a plain-English reason if the package or model is missing."""
    name = _model_name()
    if name not in _model_cache:
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as e:
            raise RuntimeError("the sentence-transformers package is not installed (pip install sentence-transformers)") from e
        log.info("KNOWLEDGE loading embedding model %s (first time takes a few seconds)", name)
        _model_cache[name] = SentenceTransformer(name)
    return _model_cache[name]


class SemanticRetriever(BM25Retriever):
    """Ranks by meaning: question and sections become vectors, and the closest vectors win.
    "stop my order" finds the cancellation section even though the word "stop" never appears.
    If the model cannot be loaded, an ERROR is logged and keyword (BM25) search is used instead, so chat never breaks."""
    kind = "semantic"

    def __init__(self, directory: str | None = None):
        super().__init__(directory)
        self._np = None
        self.model_error = ""
        self._store = None                                 # SqliteVecStore, opened on first build (VECTOR_STORE)
        self._store_tried = False
        self._by_id: dict = {}                             # saved vector id -> chunks with that exact text

    def _get_store(self):
        if not self._store_tried:
            self._store_tried = True
            from . import vector_store
            self._store = vector_store.open_store()
        return self._store

    def _build(self, sig):
        super()._build(sig)
        self._np = None
        self._by_id = {}
        if not self.chunks:
            return
        try:
            import numpy as np
            self._np = np
            model = load_embedding_model()                 # also when every vector is saved: a missing model shows at start-up
            texts = [f"{c['title']}. {c['section']}. {c['text']}" for c in self.chunks]
            store = self._get_store()
            if store is not None:
                try:
                    self._build_saved(store, model, texts)
                    self.model_error = ""
                    return
                except Exception as e:                     # database trouble: this build keeps vectors in memory
                    log.error("KNOWLEDGE could not use saved vectors, encoding in memory instead: %s: %s", type(e).__name__, e)
                    for c in self.chunks:
                        c.pop("vid", None)
                    self._by_id = {}
            vecs = model.encode(texts, normalize_embeddings=True, show_progress_bar=False)
            for c, v in zip(self.chunks, vecs):
                c["vec"] = v
            self.model_error = ""
            log.info("KNOWLEDGE embeddings ready: %d chunks, %d dimensions (in memory)", len(self.chunks), len(vecs[0]))
        except Exception as e:
            self.model_error = f"{type(e).__name__}: {e}"
            log.error("KNOWLEDGE semantic search is OFF, using keyword search instead. Reason: %s", self.model_error)

    def _build_saved(self, store, model, texts: list) -> None:
        """Encode only chunks whose text has no saved vector yet; reuse the rest; drop vectors no chunk uses any more."""
        from . import vector_store
        key = vector_store.model_key(_model_name())
        hashes = [vector_store.text_hash(t) for t in texts]
        ids = store.lookup(key, hashes)
        todo = {h: t for h, t in zip(hashes, texts) if h not in ids}
        if todo:
            vecs = model.encode(list(todo.values()), normalize_embeddings=True, show_progress_bar=False)
            ids.update(store.add(key, list(zip(todo.keys(), vecs))))
        for c, h in zip(self.chunks, hashes):
            c["vid"] = ids[h]
            self._by_id.setdefault(ids[h], []).append(c)
        dropped = store.prune(key, set(self._by_id))
        log.info("KNOWLEDGE embeddings ready: %d chunks (%d encoded now, %d reused, %d old removed) saved in %s",
                 len(self.chunks), len(todo), len(self.chunks) - sum(1 for h in hashes if h in todo), dropped, store.path)

    @property
    def semantic_ready(self) -> bool:
        return bool(self.chunks) and not self.model_error and ("vec" in self.chunks[0] or "vid" in self.chunks[0])

    def _rank_semantic(self, query: str, role: str) -> list:
        """[(cosine similarity, chunk)] best first, or None if embeddings are unavailable."""
        self._ensure()
        if not self.semantic_ready or not query.strip():
            return None
        try:
            qv = load_embedding_model().encode([query], normalize_embeddings=True, show_progress_bar=False)[0]
        except Exception as e:
            self.model_error = f"{type(e).__name__}: {e}"
            log.error("KNOWLEDGE query embedding failed, using keyword search instead: %s", self.model_error)
            return None
        allowed = self._allowed(role)
        if self._by_id:                                    # vectors saved in SQLite: nearest-neighbour search there
            from . import vector_store
            try:
                found = self._store.search(vector_store.model_key(_model_name()), qv, len(self._by_id))
            except Exception as e:
                log.error("KNOWLEDGE vector search failed, using keyword search instead: %s: %s", type(e).__name__, e)
                return None
            return [(float(s), c) for vid, s in found for c in self._by_id.get(vid, ()) if c["audience"] in allowed]
        sims = [(float(self._np.dot(qv, c["vec"])), c) for c in self.chunks if c["audience"] in allowed]
        sims.sort(key=lambda x: x[0], reverse=True)
        return sims

    def search(self, query: str, role: str = "customer", k: int = 4, min_score: float = 0.0) -> list:
        ranked = self._rank_semantic(query, role)
        if ranked is None:
            return super().search(query, role, k, min_score)
        floor = float(os.getenv("RAG_MIN_SEMANTIC", "0.30"))
        hits = [self._public(c, s, semantic=round(s, 3)) for s, c in ranked[:k] if s >= floor]
        log.debug("KNOWLEDGE semantic search %r role=%s -> %s", query[:80], role, [(h["doc"], h["section"], h["score"]) for h in hits])
        return hits

    def stats(self) -> dict:
        st = super().stats()
        st.update(embedding_model=_model_name(), semantic_ready=self.semantic_ready, model_error=self.model_error,
                  vector_store=f"sqlite-vec {self._store.version}" if self._by_id else "memory",
                  saved_vectors=len(self._by_id))
        return st


class HybridRetriever(SemanticRetriever):
    """Best of both: keyword ranking AND meaning ranking, merged with weighted Reciprocal Rank Fusion (RRF).
    A section is kept if it is close in meaning (RAG_MIN_SEMANTIC) OR a strong keyword match (RAG_BM25_STRONG), so a
    weak keyword accident like "weather" matching a "Delays" section is dropped. Meaning counts double when ranking."""
    kind = "hybrid"
    RRF_K = 60
    W_SEMANTIC, W_BM25 = 2.0, 1.0

    def search(self, query: str, role: str = "customer", k: int = 4, min_score: float = 0.0) -> list:
        sem = self._rank_semantic(query, role)
        if sem is None:                                   # no embeddings: plain keyword search
            return BM25Retriever.search(self, query, role, k, min_score)
        floor = float(os.getenv("RAG_MIN_SEMANTIC", "0.30"))
        strong = float(os.getenv("RAG_BM25_STRONG", "6.0"))
        bm = self._rank_bm25(query, role)
        sem_score = {id(c): s for s, c in sem}
        bm_score = {id(c): s for s, c in bm}
        fused: dict = {}
        chunk_of: dict = {}
        for rank, (s, c) in enumerate(bm):
            key = id(c)
            if s >= max(min_score, 0.0) and (sem_score.get(key, 0.0) >= floor or s >= strong):
                fused[key] = fused.get(key, 0.0) + self.W_BM25 / (self.RRF_K + rank + 1)
                chunk_of[key] = c
        for rank, (s, c) in enumerate(sem):
            if s >= floor:
                key = id(c)
                fused[key] = fused.get(key, 0.0) + self.W_SEMANTIC / (self.RRF_K + rank + 1)
                chunk_of[key] = c
        top = sorted(fused, key=fused.get, reverse=True)[:k]
        hits = [self._public(chunk_of[key], fused[key] * 100,
                             bm25=round(bm_score[key], 2) if key in bm_score else None,
                             semantic=round(sem_score[key], 3)) for key in top]
        log.debug("KNOWLEDGE hybrid search %r role=%s -> %s", query[:80], role, [(h["doc"], h["section"], h["score"]) for h in hits])
        return hits


RETRIEVERS: dict[str, type] = {"bm25": BM25Retriever, "semantic": SemanticRetriever, "hybrid": HybridRetriever}
_instance: Retriever | None = None


def get_retriever() -> Retriever:
    global _instance
    if _instance is None:
        name = os.getenv("RETRIEVER", "bm25").lower()
        cls = RETRIEVERS.get(name)
        if cls is None:
            log.error("RETRIEVER=%s is unknown (known: %s). Using bm25.", name, ", ".join(RETRIEVERS))
            cls = BM25Retriever
        _instance = cls()
    return _instance


def reset() -> None:
    global _instance
    _instance = None


def search(query: str, role: str = "customer", k: int | None = None) -> list:
    """Top matching chunks for a question. k and the minimum score come from RAG_TOP_K / RAG_MIN_SCORE."""
    k = k or int(os.getenv("RAG_TOP_K", "4"))
    return get_retriever().search(query, role, k, float(os.getenv("RAG_MIN_SCORE", "3.0")))
