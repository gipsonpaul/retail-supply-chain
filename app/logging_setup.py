"""Server logging.

Console (always) + files (when the folder is writable):
  logs/app.log    everything at LOG_LEVEL (rotating, 5 x 2 MB)
  logs/audit.jsonl  one JSON line per audit / security event (used for SIEM)
Env: LOG_LEVEL (default INFO, use DEBUG for dev logs), LOG_DIR (default ./logs)

Rules: never log API keys, tokens or raw customer PII. Messages are logged only after PII redaction and truncated.
"""
import logging
import logging.handlers
import os

_DONE = False
FMT = "%(asctime)s %(levelname)-7s %(name)-14s %(message)s"


class _SecretFilter(logging.Filter):
    """Last line of defence: blank out anything that looks like an API key or bearer token."""
    import re as _re
    _rx = _re.compile(r"(sk-[A-Za-z0-9_-]{8})[A-Za-z0-9_-]+|(Bearer\s+)[A-Za-z0-9._-]+", _re.I)

    def filter(self, record):
        try:
            msg = record.getMessage()
            record.msg, record.args = self._rx.sub(lambda m: (m.group(1) or m.group(2)) + "***", msg), ()
        except Exception:
            pass
        return True


def setup_logging() -> None:
    global _DONE
    if _DONE:
        return
    _DONE = True
    level = getattr(logging, os.getenv("LOG_LEVEL", "INFO").upper(), logging.INFO)
    root = logging.getLogger()
    root.setLevel(level)
    sf = _SecretFilter()

    console = logging.StreamHandler()
    console.setFormatter(logging.Formatter(FMT))
    console.addFilter(sf)
    root.addHandler(console)

    log_dir = os.getenv("LOG_DIR", os.path.join(os.path.dirname(__file__), "..", "logs"))
    try:
        os.makedirs(log_dir, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(os.path.join(log_dir, "app.log"), maxBytes=2_000_000,
                                                  backupCount=5, encoding="utf8")
        fh.setFormatter(logging.Formatter(FMT))
        fh.addFilter(sf)
        root.addHandler(fh)
        ah = logging.handlers.RotatingFileHandler(os.path.join(log_dir, "audit.jsonl"), maxBytes=5_000_000,
                                                  backupCount=5, encoding="utf8")
        ah.setFormatter(logging.Formatter("%(message)s"))
        ah.addFilter(sf)
        audit = logging.getLogger("audit")
        audit.setLevel(logging.INFO)
        audit.addHandler(ah)
    except OSError as exc:
        logging.getLogger("app.logging").warning("File logging disabled (%s). Console logging only.", exc)

    # quiet noisy libraries unless debugging
    for noisy in ("httpx", "httpcore", "anthropic", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.DEBUG if level <= logging.DEBUG else logging.WARNING)
    logging.getLogger("app.logging").info("Logging ready: level=%s dir=%s", logging.getLevelName(level), os.path.abspath(log_dir))
