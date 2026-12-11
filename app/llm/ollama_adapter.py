"""Local Ollama (air-gapped / zero-data-retention fallback).

.env settings: OLLAMA_BASE_URL (default http://localhost:11434/api/chat), FALLBACK_MODEL (default llama3.1:8b),
               OLLAMA_TIMEOUT_SECONDS (default 30)
"""
import os

import httpx

from .base import LLMAdapter


class OllamaAdapter(LLMAdapter):
    name = "ollama"

    @property
    def model(self) -> str:
        return os.getenv("FALLBACK_MODEL", "llama3.1:8b").strip()

    @property
    def url(self) -> str:
        return os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/api/chat").strip()

    @property
    def _timeout(self) -> float:
        return float(os.getenv("OLLAMA_TIMEOUT_SECONDS", "30"))

    def describe(self) -> str:
        return f"model={self.model} endpoint={self.url}"

    def is_configured(self):
        return (True, "") if self.url else (False, "OLLAMA_BASE_URL is empty")

    def generate(self, system_prompt, user_prompt, max_tokens):
        r = httpx.post(self.url, json={"model": self.model, "stream": False,
                                       "options": {"num_predict": max_tokens},
                                       "messages": [{"role": "system", "content": system_prompt},
                                                    {"role": "user", "content": user_prompt}]},
                       timeout=httpx.Timeout(self._timeout, connect=2.0))
        r.raise_for_status()
        return r.json()["message"]["content"]

    def explain_error(self, exc):
        n, t = type(exc).__name__, str(exc)
        if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)) or "actively refused" in t or "10061" in t:
            return f"NOT REACHABLE at {self.url}. Is Ollama running? Start it with 'ollama serve'. ({n})"
        if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 404:
            return f"MODEL NOT AVAILABLE: Ollama model '{self.model}' is not installed. Run: ollama pull {self.model}"
        if isinstance(exc, httpx.TimeoutException):
            return f"TIMEOUT: Ollama did not answer in {self._timeout:.0f}s (model may still be loading). ({n})"
        return f"{n}: {t[:200]}"

    def health_check(self):
        try:
            tags = self.url.split("/api/")[0] + "/api/tags"
            names = [m.get("name", "") for m in httpx.get(tags, timeout=3.0).json().get("models", [])]
        except Exception as e:
            return False, self.explain_error(e)
        if self.model in names or (":" not in self.model and f"{self.model}:latest" in names):
            return True, self.describe()
        return False, f"MODEL NOT AVAILABLE: Ollama is running but '{self.model}' is not installed (found: {names or 'none'}). Run: ollama pull {self.model}"
