"""L1 AI Gateway: controls 1-3."""
import base64
import hashlib
import hmac
import json
import os
import time
from collections import defaultdict, deque

SECRET = os.getenv("OIDC_SECRET", "dev-secret").encode()


# 1. OIDC auth & virtual keys (HS256 JWT stand-in for a real OIDC provider)
def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def issue_token(user_id: str, role: str = "customer", ttl: int = 3600, **extra) -> str:
    h = _b64(json.dumps({"alg": "HS256"}).encode())
    p = _b64(json.dumps({"sub": user_id, "role": role, "exp": int(time.time()) + ttl, **extra}).encode())
    s = _b64(hmac.new(SECRET, f"{h}.{p}".encode(), hashlib.sha256).digest())
    return f"{h}.{p}.{s}"


def verify_token(token: str):
    try:
        h, p, s = token.split(".")
        good = _b64(hmac.new(SECRET, f"{h}.{p}".encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(s, good):
            return None
        claims = json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))
        return claims if claims["exp"] > time.time() else None
    except Exception:
        return None


def virtual_key_for(user_id: str) -> str:
    """Scoped virtual key; the raw Anthropic key never leaves the server."""
    return "vk_" + hmac.new(SECRET, user_id.encode(), hashlib.sha256).hexdigest()[:24]


# 2. Rate limits & $ budget
_hits = defaultdict(deque)
_spend = defaultdict(float)
RPM = 30
DAILY_BUDGET_USD = 5.0


def rate_limit_ok(user_id: str) -> bool:
    now = time.time()
    q = _hits[user_id]
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= RPM:
        return False
    q.append(now)
    return True


_spend_day = [time.strftime("%Y-%m-%d")]


def _roll_day() -> None:
    today = time.strftime("%Y-%m-%d")
    if _spend_day[0] != today:                  # the budget is per day: reset at midnight
        _spend.clear()
        _spend_day[0] = today


def record_spend(user_id: str, usd: float) -> bool:
    _roll_day()
    _spend[user_id] += usd
    return _spend[user_id] <= DAILY_BUDGET_USD


def budget_ok(user_id: str) -> bool:
    _roll_day()
    return _spend[user_id] <= DAILY_BUDGET_USD


def estimate_cost_usd(prompt_chars: int, reply_chars: int) -> float:
    """Rough cost (about 4 characters per token, $3 / $15 per million tokens). Good enough for a budget guard."""
    return (prompt_chars / 4) * 3e-6 + (reply_chars / 4) * 15e-6


# 3. ZDR / private endpoints
def zdr_headers() -> dict:
    return {"x-zdr": "true"}


def endpoint_is_private(url: str) -> bool:
    """True only if the URL's HOST is on the allowlist (a substring match would accept 'evil.com/localhost')."""
    from urllib.parse import urlparse

    from ..llm.claude_adapter import proxy_host
    host = (urlparse(url).hostname or "").lower()
    hosts = {"localhost", "127.0.0.1", "ollama", "api.anthropic.com"} | ({proxy_host().lower()} if proxy_host() else set())
    return host in hosts
