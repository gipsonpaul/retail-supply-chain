"""LLM router: tries each configured adapter in order, with a circuit breaker per adapter.

Provider-specific code lives only in app/llm/*_adapter.py. This file never mentions Claude or Ollama.
Order and choice come from .env:  LLM_PROVIDERS=claude,ollama   (first = primary, then fallbacks)
Every failure is logged at ERROR level with a plain-English reason.
"""
import logging
import os
import time

from .llm import ADAPTERS

log = logging.getLogger("app.llm")

BREAKER_THRESHOLD, BREAKER_SECONDS = 3, 60
_chain = None
_state: dict = {}          # adapter name -> {"fails": int, "open_until": float}


def reset() -> None:
    """Forget the cached adapter chain and breaker state (used by tests and after config changes)."""
    global _chain, _state
    _chain, _state = None, {}


def get_chain() -> list:
    global _chain
    if _chain is None:
        names = [n.strip().lower() for n in os.getenv("LLM_PROVIDERS", "claude,ollama").split(",") if n.strip()]
        _chain = []
        for n in names:
            if n in ADAPTERS:
                _chain.append(ADAPTERS[n]())
            else:
                log.error("LLM_PROVIDERS names unknown adapter '%s'. Known adapters: %s", n, sorted(ADAPTERS))
        if not _chain:
            log.error("No usable LLM adapter configured (LLM_PROVIDERS=%r).", os.getenv("LLM_PROVIDERS"))
    return _chain


def _label(index: int, name: str) -> str:
    return name if index == 0 else f"{name}_fallback"


def call_llm(system_prompt: str, user_prompt: str, max_tokens: int = 1200) -> dict:
    problems = []
    for i, ad in enumerate(get_chain()):
        st = _state.setdefault(ad.name, {"fails": 0, "open_until": 0.0})
        ok, why = ad.is_configured()
        if not ok:
            log.error("LLM '%s' not usable: %s", ad.name, why)
            problems.append(f"{ad.name}: {why}")
            continue
        if time.time() < st["open_until"]:
            msg = f"circuit breaker open for another {int(st['open_until'] - time.time())}s after repeated failures"
            log.error("LLM '%s' skipped: %s", ad.name, msg)
            problems.append(f"{ad.name}: {msg}")
            continue
        t0 = time.time()
        try:
            log.debug("Calling %s model=%s max_tokens=%s prompt_chars=%s", ad.name, ad.model, max_tokens, len(user_prompt))
            text = ad.generate(system_prompt, user_prompt, max_tokens)
            if st["fails"]:
                log.info("LLM '%s' recovered after %s failure(s); breaker reset", ad.name, st["fails"])
            st["fails"] = 0
            log.info("LLM ok provider=%s model=%s latency_ms=%d", ad.name, ad.model, (time.time() - t0) * 1000)
            out = {"provider": _label(i, ad.name), "model": ad.model, "text": text}
            if problems:
                out["fallback_reason"] = " | ".join(problems)
            return out
        except Exception as e:
            reason = ad.explain_error(e)
            st["fails"] += 1
            log.error("LLM '%s' call FAILED (%s/%s before breaker): %s", ad.name, st["fails"], BREAKER_THRESHOLD, reason)
            log.debug("LLM '%s' exception detail", ad.name, exc_info=True)
            problems.append(f"{ad.name}: {reason}")
            if st["fails"] >= BREAKER_THRESHOLD:
                st["open_until"] = time.time() + BREAKER_SECONDS
                log.error("CIRCUIT BREAKER OPEN for '%s': skipping it for %s s", ad.name, BREAKER_SECONDS)
            nxt = get_chain()[i + 1:i + 2]
            if nxt:
                log.warning("Falling back to '%s'", nxt[0].name)
    log.error("ALL LLMs UNAVAILABLE. %s | Serving verified-facts reply only.", " | ".join(problems) or "no adapters configured")
    return {"provider": "static", "model": "none", "fallback_reason": " | ".join(problems),
            "text": "Sorry, I'm having trouble right now. A team member will follow up."}


def check_models() -> dict:
    """Startup self-check of every configured adapter. Logs the result. Never raises."""
    status = {}
    chain = get_chain()
    log.info("STARTUP: LLM order: %s", " -> ".join(f"{a.name} ({getattr(a, 'describe', lambda: 'model=' + a.model)()})" for a in chain))
    for ad in chain:
        ok, detail = ad.health_check()
        status[ad.name] = "ok" if ok else "unavailable"
        if ok:
            log.info("STARTUP: LLM '%s' is available (%s)", ad.name, detail)
        else:
            log.error("STARTUP: LLM '%s' is NOT usable: %s", ad.name, detail)
    if not any(v == "ok" for v in status.values()):
        log.error("STARTUP: NO LLM AVAILABLE. The app will run but answer from verified facts only.")
    return status
