"""PostToolUse hook: warn if output seems to contain card/SSN-like numbers."""
import json
import re
import sys


def luhn(digits: str) -> bool:
    total, dbl = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if dbl:
            d = d * 2 - 9 if d > 4 else d * 2
        total, dbl = total + d, not dbl
    return total % 10 == 0


data = json.load(sys.stdin)
out = json.dumps(data.get("tool_response", ""))
# card-like: 13-19 digits with optional space/dash separators, and it must pass the Luhn check (so timestamps and ids do not trip it)
cards = [re.sub(r"\D", "", m.group(0)) for m in re.finditer(r"(?<![\d.])(?:\d[ -]?){12,18}\d(?![\d.])", out)]
if any(13 <= len(c) <= 19 and luhn(c) for c in cards) or re.search(r"(?<![\d-])(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}(?![\d-])", out):
    print("Possible PII in tool output; do not repeat it to the user.", file=sys.stderr)
    sys.exit(2)
