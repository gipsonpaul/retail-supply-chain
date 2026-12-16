"""Saved embeddings for the knowledge base, in SQLite with the sqlite-vec extension.

Why: without this, every API start re-encodes every knowledge chunk. With it, a chunk is encoded once and its
vector is kept in the database; on the next start (or after an article changes) only new or changed chunks are
encoded. Search also runs in SQLite (sqlite-vec KNN).

Layout (in DB_PATH, or VECTOR_DB_PATH if set):
  kb_embeddings   one row per (model, chunk text hash): id, model, dim, hash, created_at
  kb_vec_<key>    sqlite-vec vec0 table per model, rowid = kb_embeddings.id, embedding float[dim]

Vectors are normalised, so cosine similarity = 1 - L2_distance^2 / 2.
Set VECTOR_STORE=memory to switch this off. If sqlite-vec cannot be loaded, a WARNING is logged and the
retriever keeps vectors in memory as before, so chat never breaks.
"""
import contextlib
import hashlib
import logging
import os
import sqlite3
import threading
import time

log = logging.getLogger("app.vector_store")

MAX_K = 4096                                              # sqlite-vec limit for k in one KNN query


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def model_key(model_name: str) -> str:
    """Same model, same key on Windows and in Docker: a local folder counts by its name, not its full path."""
    return os.path.basename(model_name.rstrip("/\\")) or model_name


def _db_path() -> str:
    p = os.getenv("VECTOR_DB_PATH", "").strip()
    if p:
        return p
    from . import db
    return db.DB_PATH


class SqliteVecStore:
    def __init__(self, path: str | None = None):
        import sqlite_vec                                 # ImportError -> caller falls back to memory
        self._sqlite_vec = sqlite_vec
        self.path = path or _db_path()
        self._lock = threading.Lock()
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        with self._connect() as c:
            self.version = c.execute("select vec_version()").fetchone()[0]
            c.execute("""CREATE TABLE IF NOT EXISTS kb_embeddings(
                           id INTEGER PRIMARY KEY, model TEXT NOT NULL, dim INTEGER NOT NULL, hash TEXT NOT NULL,
                           created_at REAL NOT NULL, UNIQUE(model, hash))""")

    @contextlib.contextmanager
    def _connect(self):
        """One connection per call: commit on success, roll back on error, always close."""
        c = sqlite3.connect(self.path, timeout=30)
        try:
            c.enable_load_extension(True)
            try:
                self._sqlite_vec.load(c)
            finally:
                c.enable_load_extension(False)
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            c.close()

    @staticmethod
    def _table(model: str) -> str:
        return "kb_vec_" + hashlib.sha1(model.encode()).hexdigest()[:10]

    @staticmethod
    def _blob(vec) -> bytes:
        import numpy as np
        return np.asarray(vec, dtype=np.float32).tobytes()

    def lookup(self, model: str, hashes: list) -> dict:
        """{hash: id} for the hashes already saved for this model."""
        out: dict = {}
        want = list(dict.fromkeys(hashes))
        with self._connect() as c:
            for i in range(0, len(want), 500):
                part = want[i:i + 500]
                q = f"SELECT hash, id FROM kb_embeddings WHERE model=? AND hash IN ({','.join('?' * len(part))})"
                out.update(dict(c.execute(q, [model, *part]).fetchall()))
        return out

    def add(self, model: str, items: list) -> dict:
        """Save [(hash, vector)]. Returns {hash: id}. A hash another process saved meanwhile is kept, not duplicated."""
        if not items:
            return {}
        dim = len(items[0][1])
        table = self._table(model)
        out: dict = {}
        with self._lock, self._connect() as c:
            c.execute("BEGIN IMMEDIATE")
            c.execute(f"CREATE VIRTUAL TABLE IF NOT EXISTS {table} USING vec0(embedding float[{dim}])")
            for h, vec in items:
                row = c.execute("SELECT id FROM kb_embeddings WHERE model=? AND hash=?", (model, h)).fetchone()
                if row:
                    out[h] = row[0]
                    continue
                cur = c.execute("INSERT INTO kb_embeddings(model, dim, hash, created_at) VALUES(?,?,?,?)",
                                (model, dim, h, time.time()))
                c.execute(f"INSERT INTO {table}(rowid, embedding) VALUES(?,?)", (cur.lastrowid, self._blob(vec)))
                out[h] = cur.lastrowid
        return out

    def prune(self, model: str, keep_ids: set) -> int:
        """Delete this model's vectors that no current chunk uses (an article was edited or removed)."""
        table = self._table(model)
        with self._lock, self._connect() as c:
            ids = [r[0] for r in c.execute("SELECT id FROM kb_embeddings WHERE model=?", (model,))]
            stale = [i for i in ids if i not in keep_ids]
            if not stale:
                return 0
            c.execute("BEGIN IMMEDIATE")
            for i in stale:
                c.execute(f"DELETE FROM {table} WHERE rowid=?", (i,))
                c.execute("DELETE FROM kb_embeddings WHERE id=?", (i,))
        return len(stale)

    def search(self, model: str, query_vec, k: int) -> list:
        """[(id, cosine similarity)] closest first."""
        if k <= 0:
            return []
        table = self._table(model)
        with self._connect() as c:
            rows = c.execute(f"SELECT rowid, distance FROM {table} WHERE embedding MATCH ? AND k = ? ORDER BY distance",
                             (self._blob(query_vec), min(k, MAX_K))).fetchall()
        return [(rid, 1.0 - (d * d) / 2.0) for rid, d in rows]

    def count(self, model: str) -> int:
        with self._connect() as c:
            return c.execute("SELECT count(*) FROM kb_embeddings WHERE model=?", (model,)).fetchone()[0]


def open_store():
    """A SqliteVecStore, or None (with a log line saying why) when VECTOR_STORE=memory or sqlite-vec is unusable."""
    mode = os.getenv("VECTOR_STORE", "sqlite").strip().lower()
    if mode == "memory":
        return None
    if mode != "sqlite":
        log.error("VECTOR_STORE=%s is unknown (known: sqlite, memory). Using sqlite.", mode)
    try:
        st = SqliteVecStore()
        log.info("VECTOR STORE: sqlite-vec %s in %s", st.version, os.path.abspath(st.path))
        return st
    except Exception as e:
        log.warning("VECTOR STORE: sqlite-vec is not usable, keeping vectors in memory. Reason: %s: %s", type(e).__name__, e)
        return None
