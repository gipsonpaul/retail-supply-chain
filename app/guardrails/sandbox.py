"""L5 Sandbox: controls 16-17 (enforced in docker-compose.prod.yml; checked here)."""
import os
import re
from urllib.parse import urlparse

EGRESS_ALLOWLIST = {"api.anthropic.com", "ollama", "localhost", "127.0.0.1", "otel-collector"}


# 17. Egress allowlist
def egress_allowed(url: str) -> bool:
    from ..llm.claude_adapter import proxy_host   # the LLM proxy named in .env is allowed too
    host = urlparse(url).hostname or ""
    return host in EGRESS_ALLOWLIST or (proxy_host() is not None and host == proxy_host())


# 16. Container isolation: verify compose file really sets hardening flags
def check_compose_hardening(path: str) -> list:
    txt = open(path, encoding="utf8").read()
    problems = []
    for needle, msg in [("read_only: true", "containers must be read_only"), ("no-new-privileges", "no-new-privileges missing"),
                        ("cap_drop", "capabilities not dropped"), ("user:", "must run as non-root user"),
                        ("internal: true", "need an internal (no egress) network"), ("healthcheck", "healthcheck missing")]:
        if needle not in txt:
            problems.append(msg)
    if re.search(r"privileged:\s*true", txt):
        problems.append("privileged container")
    return problems


def running_as_root() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0
