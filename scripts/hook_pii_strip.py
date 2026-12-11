"""PostToolUse hook: warn if output seems to contain card/SSN-like numbers."""
import json, re, sys
data = json.load(sys.stdin)
out = json.dumps(data.get("tool_response", ""))
if re.search(r"\b(?:\d[ -]?){13,16}\b|\b\d{3}-\d{2}-\d{4}\b", out):
    print("Possible PII in tool output; do not repeat it to the user.", file=sys.stderr)
    sys.exit(2)
