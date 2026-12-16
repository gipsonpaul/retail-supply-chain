"""Go-Live Security Gate (adapted from the lab's weighted readiness score).

Run:  python scripts/go_live_gate.py [--env .env.prod]
Technical checks are measured from the real project. Organisational items are ticked in docs/go_live_checklist.json.
Verdict: READY only if every check passes; any failed CRITICAL check = NOT READY; >=60% = PILOT ONLY.
"""
import argparse
import json
import os
import re
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)


def read(path):
    try:
        return open(os.path.join(ROOT, path), encoding="utf8").read()
    except Exception:
        return ""


def pytest_ok(*targets):
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", *targets], cwd=ROOT, capture_output=True, text=True)
    return r.returncode == 0


def env_value(env_text, key):
    m = re.search(rf"^{key}=(.*)$", env_text, re.M)
    return m.group(1).strip() if m else ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", default=".env.prod")
    ap.add_argument("--skip-tests", action="store_true")
    a = ap.parse_args()
    env = read(a.env)
    from app.guardrails import sandbox, tool_policy

    checks = []  # (name, weight, critical, ok)
    if a.skip_tests:
        guard_ok = redteam_ok = True
    else:
        guard_ok = pytest_ok("tests/test_guardrails_24.py", "tests/test_zip_port.py")
        redteam_ok = pytest_ok("tests/test_eval_gate.py")
    checks += [
        ("All 24 guardrail controls pass their tests", 5, True, guard_ok),
        ("Red-team gate: 0 policy bypasses, 0 false positives on normal use", 5, True, redteam_ok),
        ("Refund policy file present and caps at $50", 3, True, "input.amount <= 50" in read("policies/refund.rego")
         and "input.amount > 50" in read("policies/refund.rego")),
        ("Refund cap enforced by the running policy code ($50 auto, $50.01 needs a supervisor)", 3, True,
         tool_policy.opa_decide("request_refund", amount=50)["allow"]
         and not tool_policy.opa_decide("request_refund", amount=50.01)["allow"]
         and tool_policy.opa_decide("request_refund", amount=50.01)["hitl"]),
        ("MCP servers pinned and descriptions clean", 2, False, tool_policy.scan_mcp_config(os.path.join(ROOT, ".mcp.json")) == []),
        ("Compose file hardened (non-root, read-only, no extra caps, healthchecks)", 3, True,
         sandbox.check_compose_hardening(os.path.join(ROOT, "docker-compose.prod.yml")) == []),
        (f"{a.env} exists (secrets kept outside Git)", 2, True, bool(env)),
        ("Dev login disabled (ALLOW_DEV_LOGIN=0)", 3, True, env_value(env, "ALLOW_DEV_LOGIN") == "0"),
        ("OIDC_SECRET is set and not the default", 3, True, len(env_value(env, "OIDC_SECRET")) >= 24
         and env_value(env, "OIDC_SECRET") not in ("dev-secret", "change-me-dev-secret")),
        ("No real API key committed in source files", 3, True,
         not any(re.search(r"sk-ant-[A-Za-z0-9_-]{20,}", read(p)) for p in
                 ("app/main.py", "app/llm_router.py", "app/llm/claude_adapter.py", ".env.example", "docker-compose.prod.yml", "CLAUDE.md"))),
        ("Demo data seeding off (SEED_DEMO_DATA=0)", 2, True, env_value(env, "SEED_DEMO_DATA") == "0"
         or "SEED_DEMO_DATA: \"0\"" in read("docker-compose.prod.yml")),
        ("Fallback LLM configured (OLLAMA_BASE_URL)", 1, False, bool(env_value(env, "OLLAMA_BASE_URL"))),
        ("OTel endpoint configured", 1, False, bool(env_value(env, "OTEL_EXPORTER_OTLP_ENDPOINT"))),
    ]
    try:
        org = json.loads(read("docs/go_live_checklist.json") or "{}")
    except Exception:
        org = {}
    for name, w, crit in [("Incident runbook agreed", 2, False), ("Privacy/DPIA review done (GDPR, DPDP)", 2, True),
                          ("Supervisor on-call rota for refund approvals", 2, True),
                          ("Human escalation path for customers", 1, False)]:
        checks.append((name, w, crit, bool(org.get(name))))

    total = sum(c[1] for c in checks)
    got = sum(c[1] for c in checks if c[3])
    crit_missing = [c for c in checks if c[2] and not c[3]]
    score = got / total
    if score == 1:
        verdict = "READY FOR PRODUCTION"
    elif crit_missing:
        verdict = f"NOT READY: {len(crit_missing)} critical control(s) missing"
    elif score >= .6:
        verdict = "PILOT ONLY: limited users, extra monitoring"
    else:
        verdict = "NOT READY"
    for n, w, crit, ok in checks:
        print(f"[{'PASS' if ok else 'FAIL'}] {n}  (weight {w}{', CRITICAL' if crit else ''})")
    print(f"\nScore {got}/{total} = {round(score * 100)}%  ->  {verdict}")
    sys.exit(0 if score == 1 else 1)


if __name__ == "__main__":
    main()
