"""Claude via the Anthropic SDK, directly or through a company proxy.

.env settings
  ANTHROPIC_API_KEY      key (sent as x-api-key)
  ANTHROPIC_AUTH_TOKEN   optional: send "Authorization: Bearer <token>" instead (some proxies need this)
  ANTHROPIC_BASE_URL     optional: proxy URL, e.g. https://llmproxy.ustrnd.com/   (empty = api.anthropic.com)
  PRIMARY_MODEL          model name, e.g. claude-sonnet-5-gama
  CLAUDE_TIMEOUT_SECONDS default 20
Settings are read on every call, so a restart is only needed because .env is read at startup.
"""
import os
from urllib.parse import urlparse

from .base import LLMAdapter


class ClaudeAdapter(LLMAdapter):
    name = "claude"

    # ---- settings (read live from the environment)
    @property
    def model(self) -> str:
        return os.getenv("PRIMARY_MODEL", "claude-haiku-4-5").strip()

    @property
    def base_url(self):
        return (os.getenv("ANTHROPIC_BASE_URL") or "").strip() or None

    @property
    def _timeout(self) -> float:
        return float(os.getenv("CLAUDE_TIMEOUT_SECONDS", "20"))

    def _client(self, timeout=None):
        from anthropic import Anthropic
        # Always pass base_url: the SDK also reads ANTHROPIC_BASE_URL itself and an empty value would break it.
        kw = {"timeout": timeout or self._timeout, "base_url": self.base_url or "https://api.anthropic.com"}
        key, token = os.getenv("ANTHROPIC_API_KEY"), os.getenv("ANTHROPIC_AUTH_TOKEN")
        if key:
            kw["api_key"] = key
        if token:
            kw["auth_token"] = token
        return Anthropic(**kw)

    def describe(self) -> str:
        return f"model={self.model} endpoint={self.base_url or 'https://api.anthropic.com (default)'}"

    # ---- contract
    def is_configured(self):
        if not (os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN")):
            return False, "ANTHROPIC_API_KEY (or ANTHROPIC_AUTH_TOKEN) is not set. Create .env and restart the server."
        return True, ""

    def generate(self, system_prompt, user_prompt, max_tokens):
        resp = self._client().messages.create(model=self.model, max_tokens=max_tokens, system=system_prompt,
                                              messages=[{"role": "user", "content": user_prompt}])
        return resp.content[0].text

    def explain_error(self, exc):
        n, t = type(exc).__name__, str(exc)
        low, where = t.lower(), (self.base_url or "api.anthropic.com")
        if n == "NotFoundError" or "not_found" in low or ("model" in low and "404" in low):
            return (f"MODEL NOT AVAILABLE: '{self.model}' was not found at {where}. "
                    f"Check PRIMARY_MODEL and ANTHROPIC_BASE_URL. ({n})")
        if n in ("AuthenticationError", "PermissionDeniedError"):
            return f"AUTH FAILED at {where}: key/token rejected or no access to '{self.model}'. Check ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN. ({n})"
        if n == "RateLimitError":
            return f"RATE LIMITED or OUT OF CREDIT at {where} (429). ({n})"
        if n in ("APITimeoutError", "ReadTimeout", "TimeoutException"):
            return f"TIMEOUT: {where} did not answer within {self._timeout:.0f}s. ({n})"
        if n in ("APIConnectionError", "ConnectError", "ConnectionError"):
            return f"NETWORK: cannot reach {where}. Check ANTHROPIC_BASE_URL, VPN/proxy and firewall. ({n}: {t[:120]})"
        if n in ("InternalServerError", "BadGatewayError") or any(c in t for c in ("500", "502", "503", "529")) or "overloaded" in low:
            return f"SERVER ERROR/OVERLOADED at {where}. ({n})"
        if n == "BadRequestError":
            return f"BAD REQUEST sent to {where} (model/params not accepted by this endpoint): {t[:200]} ({n})"
        return f"{n}: {t[:200]}"

    def health_check(self):
        ok, why = self.is_configured()
        if not ok:
            return False, why
        try:  # a 1-token ping proves key + endpoint + model all work together (works through proxies too)
            self._client(timeout=10.0).messages.create(model=self.model, max_tokens=1,
                                                       messages=[{"role": "user", "content": "ping"}])
            return True, self.describe()
        except Exception as e:
            return False, self.explain_error(e)


def proxy_host():
    """Host of ANTHROPIC_BASE_URL (used by the egress allowlist), or None."""
    u = (os.getenv("ANTHROPIC_BASE_URL") or "").strip()
    return urlparse(u).hostname if u else None
