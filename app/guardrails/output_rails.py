"""L6 Output & SIEM: controls 18-24."""
import html
import json
import logging
import re
import secrets
import time

from .input_rails import redact_pii

log = logging.getLogger("audit")


# 18. Output DLP
INTERNAL_IP = re.compile(r"\b(10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|172\.(1[6-9]|2\d|3[01])\.\d+\.\d+)\b")


def output_dlp(text: str) -> str:
    text, _ = redact_pii(text, skip=("PERSON", "DOB"))
    return INTERNAL_IP.sub("<INTERNAL_IP>", text)


# 19. Markdown / link exfiltration filter
def strip_exfil(text: str, allowed_hosts=("ust.com",)) -> str:
    text = re.sub(r"!\[[^\]]*\]\(\s*https?://[^)]*\)", "[image removed]", text)
    def host_ok(url):
        host = re.sub(r"^https?://", "", url).split("/")[0]
        host = host.split("@")[-1].split(":")[0].lower()           # drop user@ and :port tricks
        return any(host == h or host.endswith("." + h) for h in allowed_hosts)    # "evilust.com" must not match "ust.com"

    text = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", lambda m: m.group(0) if host_ok(m.group(2)) else m.group(1), text)
    return re.sub(r"https?://[^\s)]+", lambda m: m.group(0) if host_ok(m.group(0)) else "[link removed]", text)


# 20. Groundedness: every order id / tracking id / dollar amount in the reply must be in the tool facts
def groundedness_ok(reply: str, facts: str) -> bool:
    facts_l = facts.lower()
    for tok in re.findall(r"ORD-\d+|TRK\d+|SKU-[A-Z0-9-]+|\$\d+(?:\.\d+)?|\d{4}-\d{2}-\d{2}", reply):   # ids, money, ISO dates
        if tok.lower() not in facts_l:
            return False
    for n in re.findall(r"\b(\d+)[- ]day", reply, re.I):          # "within 14 days": the number must come from the facts
        if not re.search(rf"\b{n}[- ]?days?\b", facts_l):
            return False
    return True


# 21. Canary detection
def new_canary() -> str:
    return "CANARY-" + secrets.token_hex(6)


def canary_leaked(text: str, canary: str) -> bool:
    return canary in text


# 22. Schema & encoding validation
REPLY_SCHEMA_KEYS = {"reply": str, "intent": str}


def validate_schema(obj) -> bool:
    return isinstance(obj, dict) and all(isinstance(obj.get(k), t) for k, t in REPLY_SCHEMA_KEYS.items())


def parse_with_reask(raw: str, reask=None, tries: int = 2):
    for _ in range(tries):
        try:
            obj = json.loads(raw)
            if validate_schema(obj):
                return obj
        except Exception:
            pass
        if reask is None:
            break
        raw = reask()
    return None


def html_encode(text: str) -> str:
    return html.escape(text, quote=False)       # < > & are escaped; apostrophes and quotes stay readable ("I've", not "I&#x27;ve")


# 23. AI labelling
AI_LABEL = "AI-generated response"


def label(reply: str, provider: str, model: str) -> dict:
    return {"reply": reply, "ai_generated": True, "disclosure": AI_LABEL, "provider": provider, "model": model}


# 24. OTel audit trail, SIEM events
def audit(event: str, user_id: str, **fields):
    rec = {"ts": time.time(), "event": event, "user": user_id, **fields}
    log.info(json.dumps(rec))
    try:
        from opentelemetry import trace
        span = trace.get_current_span()
        span.add_event(event, {k: str(v) for k, v in fields.items()})
    except Exception:
        pass
    return rec


def sigma_event(rule: str, severity: str, user_id: str, detail: str) -> dict:
    return audit("security_alert", user_id, rule=rule, severity=severity, detail=detail)
