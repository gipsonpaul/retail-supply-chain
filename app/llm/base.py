"""The contract every LLM adapter must follow. The rest of the app never talks to a provider directly.

To add a new LLM (OpenAI, Azure, Gemini, a local server ...):
  1. Copy app/llm/claude_adapter.py to app/llm/<name>_adapter.py and change the 5 methods below.
  2. Register it in app/llm/__init__.py:   ADAPTERS["<name>"] = <Name>Adapter
  3. Put it in .env:                       LLM_PROVIDERS=<name>,ollama      (first = primary, next = fallbacks)
Nothing else changes: not the pipeline, guardrails, API or UI.
"""
from abc import ABC, abstractmethod


class LLMAdapter(ABC):
    #: short unique name used in LLM_PROVIDERS and in logs
    name: str = "base"

    @property
    @abstractmethod
    def model(self) -> str:
        """The model name this adapter will call (shown in logs and in the reply metadata)."""

    @abstractmethod
    def is_configured(self) -> tuple[bool, str]:
        """(True, "") if the adapter has what it needs (keys, URLs). Else (False, plain-English reason)."""

    @abstractmethod
    def generate(self, system_prompt: str, user_prompt: str, max_tokens: int) -> str:
        """Return the model's reply text. Raise any exception on failure; the router logs and fails over."""

    @abstractmethod
    def explain_error(self, exc: Exception) -> str:
        """Turn an exception from generate() into one plain sentence an operator can act on."""

    @abstractmethod
    def health_check(self) -> tuple[bool, str]:
        """Startup self-check. (True, detail) if usable now, else (False, reason). Must not raise."""
