"""Server logs: every failure is an ERROR with a plain-English reason, and secrets never appear."""
import logging

import httpx
import pytest

from app import llm_router
from app.llm.claude_adapter import ClaudeAdapter
from app.llm.ollama_adapter import OllamaAdapter
from app.logging_setup import _SecretFilter


def _errors(caplog):
    return [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_no_key_and_no_ollama_logs_errors(caplog):
    caplog.set_level(logging.DEBUG, logger="app.llm")
    r = llm_router.call_llm("sys", "hi")
    assert r["provider"] == "static"
    msgs = " ".join(x.getMessage() for x in _errors(caplog))
    assert "ANTHROPIC_API_KEY" in msgs                 # claude not configured -> ERROR
    assert "NOT REACHABLE" in msgs                     # ollama down -> ERROR
    assert "ALL LLMs UNAVAILABLE" in msgs
    assert all(x.levelno == logging.ERROR for x in _errors(caplog))   # all logged as ERROR, none worse


def test_missing_ollama_model_is_explained():
    err = httpx.HTTPStatusError("404", request=httpx.Request("POST", "http://x"), response=httpx.Response(404))
    msg = OllamaAdapter().explain_error(err)
    assert "MODEL NOT AVAILABLE" in msg and "ollama pull" in msg


def test_claude_error_classes_are_explained(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://llmproxy.example.com/")
    ad = ClaudeAdapter()

    class NotFoundError(Exception): pass
    class AuthenticationError(Exception): pass
    class RateLimitError(Exception): pass
    assert "MODEL NOT AVAILABLE" in ad.explain_error(NotFoundError("model: x"))
    assert "llmproxy.example.com" in ad.explain_error(NotFoundError("model: x"))      # tells you WHICH endpoint
    assert "AUTH FAILED" in ad.explain_error(AuthenticationError("bad key"))
    assert "RATE LIMITED" in ad.explain_error(RateLimitError("429"))


def test_breaker_opens_after_repeated_failures(monkeypatch, caplog):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-0000000000000000")
    monkeypatch.setattr(ClaudeAdapter, "generate", lambda self, *a: (_ for _ in ()).throw(ConnectionError("no network (test)")))
    monkeypatch.setattr(OllamaAdapter, "generate", lambda self, *a: (_ for _ in ()).throw(ConnectionError("down (test)")))
    caplog.set_level(logging.ERROR, logger="app.llm")
    for _ in range(llm_router.BREAKER_THRESHOLD):
        llm_router.call_llm("s", "u")
    assert "CIRCUIT BREAKER OPEN for 'claude'" in caplog.text


def test_startup_check_reports_status(monkeypatch, caplog):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:9/api/chat")
    caplog.set_level(logging.INFO, logger="app.llm")
    st = llm_router.check_models()
    assert st == {"claude": "unavailable", "ollama": "unavailable"}
    assert "NO LLM AVAILABLE" in caplog.text
    assert all(r.levelno == logging.ERROR for r in caplog.records if "NOT usable" in r.getMessage())


def test_secrets_are_masked_in_logs():
    rec = logging.LogRecord("x", logging.INFO, "", 0, "key sk-ant-api03-ABCDEFGHIJKLMNOP and Bearer abc.def.ghi", (), None)
    _SecretFilter().filter(rec)
    assert "ABCDEFGHIJKLMNOP" not in rec.msg and "abc.def.ghi" not in rec.msg


def test_unhandled_exception_is_logged_as_error(caplog, monkeypatch):
    from fastapi.testclient import TestClient
    from app import main
    from app.guardrails import gateway

    def boom(*a, **k): raise RuntimeError("kaboom (test)")
    monkeypatch.setattr(main, "handle_chat", boom)
    c = TestClient(main.app, raise_server_exceptions=False)
    caplog.set_level(logging.ERROR)
    r = c.post("/api/v1/chat", json={"message": "hi"}, headers={"Authorization": "Bearer " + gateway.issue_token("user-alice")})
    assert r.status_code == 500 and r.json() == {"detail": "internal error"}      # caller sees nothing sensitive
    assert any(x.levelno == logging.ERROR and "kaboom" in x.getMessage() for x in caplog.records)
