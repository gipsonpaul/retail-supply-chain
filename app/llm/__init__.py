"""LLM adapter registry. To add a provider: write an adapter (see base.py), then add one line below."""
from .base import LLMAdapter
from .claude_adapter import ClaudeAdapter
from .ollama_adapter import OllamaAdapter

ADAPTERS: dict[str, type] = {
    "claude": ClaudeAdapter,
    "ollama": OllamaAdapter,
    # "openai": OpenAIAdapter,   <- example: add your new adapter here
}


def register_adapter(name: str, cls: type) -> None:
    ADAPTERS[name] = cls
