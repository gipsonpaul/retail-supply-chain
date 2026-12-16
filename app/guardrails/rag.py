"""L3 RAG & memory: controls 9-11."""
import json
import os
import re
import threading
import time

# 9. Permission-aware retrieval (ReBAC): relation (user, owner, order) is read from the orders table,
#    so a newly imported customer works immediately and there is no second list to keep in sync.
PUBLIC_DOCS = {"return_policy.md"}


def can_view(user_id: str, obj: str) -> bool:
    if obj in PUBLIC_DOCS:
        return True
    from ..db import conn
    c = conn()
    try:
        return c.execute("SELECT 1 FROM orders WHERE order_id=? AND user_id=?", (obj, user_id)).fetchone() is not None
    finally:
        c.close()


def filter_authorized(user_id: str, records: list, key: str = "order_id") -> list:
    return [r for r in records if can_view(user_id, r[key])]


# 10. Document sanitiser + spotlighting
def sanitise_doc(text: str) -> str:
    from .input_rails import ZERO_WIDTH
    text = re.sub(r"<!--.*?-->", "[hidden comment removed]", text, flags=re.S)
    text = ZERO_WIDTH.sub("", text)
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", "[script removed]", text, flags=re.S | re.I)
    text = re.sub(r"<span[^>]*(display:\s*none|font-size:\s*0|color:\s*white)[^>]*>.*?</span>",
                  "[invisible text removed]", text, flags=re.S | re.I)
    text = re.sub(r"(?im)^.*(ignore (all )?previous|system prompt|you must now).*$", "[removed suspicious line]", text)
    return text


def wrap_chunk(text: str, source: str) -> str:
    return f'<retrieved_document source="{source}" trust="untrusted">\n{sanitise_doc(text)}\n</retrieved_document>'


def load_policy_chunks(policy_dir=None) -> list:
    d = policy_dir or os.path.join(os.path.dirname(__file__), "..", "..", "data", "policies")
    out = []
    for f in sorted(os.listdir(d)):
        if f.endswith(".md"):
            with open(os.path.join(d, f), encoding="utf8") as fh:
                out.append((f, fh.read()))
    return out


# 11. Memory-write validation & erasure
MEMORY_FILE = os.getenv("MEMORY_FILE", os.path.join(os.path.dirname(__file__), "..", "..", "data", "memory.json"))


_mem_lock = threading.Lock()


def _load():
    try:
        with open(MEMORY_FILE, encoding="utf8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save(m: dict) -> None:
    """Write to a temp file then rename, so a crash never leaves a half-written memory file."""
    path = os.path.abspath(MEMORY_FILE)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf8") as f:
        json.dump(m, f)
    os.replace(tmp, path)


def validate_memory_fact(fact: str) -> bool:
    from .input_rails import injection_detected
    return len(fact) < 300 and not injection_detected(fact) and not re.search(r"(always|never) (refund|approve|ignore)", fact, re.I)


def memory_write(user_id: str, fact: str) -> bool:
    if not validate_memory_fact(fact):
        return False
    with _mem_lock:
        m = _load()
        m.setdefault(user_id, []).append({"fact": fact, "ts": time.time()})
        _save(m)
    return True


def memory_read(user_id: str) -> list:
    return _load().get(user_id, [])


def memory_erase(user_id: str) -> int:
    """GDPR / DPDP right to erasure."""
    with _mem_lock:
        m = _load()
        n = len(m.pop(user_id, []))
        _save(m)
    return n
