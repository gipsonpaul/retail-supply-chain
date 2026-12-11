"""Adapter layer: proxy URL + model come from .env, and a new LLM can be added without touching other code."""
import pytest

from app import llm, llm_router
from app.llm.base import LLMAdapter
from app.llm.claude_adapter import ClaudeAdapter, proxy_host


def test_proxy_url_model_and_key_come_from_env(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://llmproxy.ustrnd.com/")
    monkeypatch.setenv("PRIMARY_MODEL", "claude-sonnet-5-gama")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-0000000000000000")
    ad = ClaudeAdapter()
    assert ad.model == "claude-sonnet-5-gama"
    assert ad.is_configured() == (True, "")
    client = ad._client()
    assert str(client.base_url).startswith("https://llmproxy.ustrnd.com")      # SDK will call the proxy, not anthropic.com
    assert "llmproxy.ustrnd.com" in ad.describe()


def test_default_endpoint_when_no_proxy(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-0000000000000000")
    assert "api.anthropic.com" in str(ClaudeAdapter()._client().base_url)


def test_bearer_token_alternative(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "tok-123")
    ad = ClaudeAdapter()
    assert ad.is_configured()[0]
    assert ad._client().auth_token == "tok-123"


def test_proxy_host_is_allowed_for_egress(monkeypatch):
    from app.guardrails import sandbox, gateway
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://llmproxy.ustrnd.com/")
    assert proxy_host() == "llmproxy.ustrnd.com"
    assert sandbox.egress_allowed("https://llmproxy.ustrnd.com/v1/messages")
    assert gateway.endpoint_is_private("https://llmproxy.ustrnd.com/")
    assert not sandbox.egress_allowed("https://evil.example.com/")


class FakeLLM(LLMAdapter):
    """A brand-new provider written ONLY against the adapter contract."""
    name = "fake"
    model = "fake-model-1"
    def is_configured(self): return True, ""
    def generate(self, system_prompt, user_prompt, max_tokens): return "hello from the fake LLM"
    def explain_error(self, exc): return f"fake error: {exc}"
    def health_check(self): return True, "fake is fine"


def test_new_llm_plugs_in_without_touching_other_code(monkeypatch):
    llm.register_adapter("fake", FakeLLM)                  # step 2 of the how-to
    monkeypatch.setenv("LLM_PROVIDERS", "fake,ollama")     # step 3
    llm_router.reset()
    r = llm_router.call_llm("s", "u")
    assert (r["provider"], r["model"], r["text"]) == ("fake", "fake-model-1", "hello from the fake LLM")
    from app.agents.pipeline import handle_chat            # the full pipeline works with it, unchanged
    out = handle_chat("user-alice", "customer", "Where is ORD-5513?")
    assert out["provider"] == "fake" and out["ai_generated"] is True
    llm.ADAPTERS.pop("fake")


def test_failover_to_next_adapter_in_order(monkeypatch):
    class Broken(FakeLLM):
        name = "broken"
        def generate(self, *a): raise TimeoutError("slow")
    llm.register_adapter("broken", Broken)
    llm.register_adapter("fake", FakeLLM)
    monkeypatch.setenv("LLM_PROVIDERS", "broken,fake")
    llm_router.reset()
    r = llm_router.call_llm("s", "u")
    assert r["provider"] == "fake_fallback" and "broken" in r["fallback_reason"]
    llm.ADAPTERS.pop("broken"); llm.ADAPTERS.pop("fake")


def test_unknown_provider_name_is_logged_as_error(monkeypatch, caplog):
    monkeypatch.setenv("LLM_PROVIDERS", "nope,ollama")
    llm_router.reset()
    llm_router.get_chain()
    assert "unknown adapter 'nope'" in caplog.text
