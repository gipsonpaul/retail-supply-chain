"""PreToolUse hook (Bash only): block commands that grant a big dollar refund without HITL.
Only looks at explicit dollar amounts such as 'refund $500', so ordinary code and order ids pass."""
import json
import re
import sys

data = json.load(sys.stdin)
if data.get("tool_name") != "Bash":
    sys.exit(0)
text = json.dumps(data.get("tool_input", {}))
for m in re.finditer(r"refund\D{0,20}\$\s?(\d+(?:\.\d+)?)", text, re.I):
    if float(m.group(1)) > 50 and "supervisor_hitl" not in text:
        print("Blocked: a refund above the cap needs supervisor_hitl=True", file=sys.stderr)
        sys.exit(2)
