import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
_tmp = tempfile.mkdtemp()
os.environ["DB_PATH"] = os.path.join(_tmp, "t.db")
os.environ["MEMORY_FILE"] = os.path.join(_tmp, "mem.json")
os.environ["LOG_DIR"] = os.path.join(_tmp, "logs")
os.environ["ALLOW_DEV_LOGIN"] = "1"            # tests may use password-less dev tokens
os.environ["PASSWORD_HASH_ITERATIONS"] = "1000"   # fast hashing in tests only
os.environ["ANTHROPIC_API_KEY"] = ""          # tests never call Claude
os.environ["ANTHROPIC_BASE_URL"] = ""
os.environ["LLM_PROVIDERS"] = "claude,ollama"
os.environ["OLLAMA_BASE_URL"] = "http://127.0.0.1:9/none"   # nothing listens: static fallback

import pytest  # noqa: E402

from app.db import init_db  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_db():
    init_db(reset=True)
    from app.guardrails import gateway
    gateway._hits.clear()
    from app import llm_router
    llm_router.reset()
