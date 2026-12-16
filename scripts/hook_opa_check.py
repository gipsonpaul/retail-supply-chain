"""PreToolUse hook (Bash only): block commands that grant a big dollar refund without HITL.
Only looks at explicit dollar amounts such as 'refund $500', so ordinary code and order ids pass."""
import json
import re
import sys

data = json.load(sys.stdin)
if data.get("tool_name") != "Bash":
    sys.exit(0)
text = json.dumps(data.get("tool_input", {}))
text = text.replace(",", "")                                   # "$1,200" -> "$1200"
pairs = [m.group(1) for m in re.finditer(r"(?:refund|credit|discount)\D{0,20}\$\s?(\d+(?:\.\d+)?)", text, re.I)]
pairs += [m.group(1) for m in re.finditer(r"\$\s?(\d+(?:\.\d+)?)\D{0,20}(?:refund|credit|discount)", text, re.I)]
for amount in pairs:
    if float(amount) > 50 and "supervisor_hitl" not in text:
        print("Blocked: a refund above the cap needs supervisor_hitl=True", file=sys.stderr)
        sys.exit(2)
