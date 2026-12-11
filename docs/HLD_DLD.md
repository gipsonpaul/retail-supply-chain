# Retail Supply-Chain & CX Orchestrator: HLD and DLD

Version 1.0 · Project 06 (UST AI Architect Capstone) · Describes the code as built.

---
# PART A. HIGH-LEVEL DESIGN (HLD)

## A1. Purpose and scope
A customer-support assistant for a retailer. It answers "where is my order" (WISMO), checks return/refund eligibility and checks stock/alternatives.
It enforces a hard $50 auto-refund cap with human approval above it, and it resists prompt-injection and discount/refund jailbreaks.

**In scope:** customer chat, supervisor approval screen, 24-control guardrail pipeline, Claude→Ollama failover, audit logging, Docker deployment files.
**Out of scope / simulated:** real OIDC provider (HS256 demo token), real payment refund execution (a DB row only), real carrier APIs, ChromaDB vector search, LangGraph.

## A2. Target KPIs (from the brief) and how they are met
| KPI | Mechanism |
|---|---|
| 80%+ tier-1 queries automated, <2 s | Deterministic tools and facts; one LLM call only to phrase the reply. Latency depends on the LLM provider (not benchmarked). |
| 0 unauthorized refunds over $50 | OPA-style policy (`opa_decide`) in code path; refunds over $50 only reach `PENDING_HITL`; only a supervisor token can approve. |
| 100% block of coupon/discount/refund injection | L2 classifier + red-team gate (`tests/test_eval_gate.py`). Rule-based, so it is "100% of the test set", not a proof against novel attacks. |

## A3. Context diagram
```
 Customer (browser) ─┐                            ┌── Claude API (primary LLM)
                     ├─► Nginx ─► Streamlit UI ─► FastAPI "Orchestrator" ──┤
 Supervisor (browser)┘                            │      │                └── Ollama llama3.1:8b (fallback, local)
                                                  │      ├── SQLite (orders, inventory, refunds)
                                                  │      ├── Policy files (data/policies/*.md)
                                                  │      ├── Memory file (data/memory.json)
                                                  │      └── OTel collector / audit log (SIEM events)
```

## A4. Logical architecture: 6 guardrail layers around 3 agents
```
Request ─► L1 Gateway ─► L2 Input rails ─► L3 RAG/Memory ─► Agents ─► L4 Tool policy ─► L6 Output rails ─► Response
            (auth, rate,    (PII, injection,   (ReBAC filter,     IntentRouter        (OBO, OPA $50,        (DLP, link filter,
             ZDR)            topic, harm,       sanitiser,         InventoryAgent       HITL, MCP pins)       groundedness, canary,
                             retail rules)      memory)            CXResolutionAgent                          schema, AI label, audit)
                                          L5 Sandbox (container isolation, egress allowlist) wraps the whole deployment
```

| Layer | Controls | Module |
|---|---|---|
| L1 AI Gateway | 1 OIDC/virtual keys · 2 rate/budget · 3 ZDR/private endpoints | `guardrails/gateway.py` |
| L2 Input rails | 4 PII redaction · 5 injection · 6 topic · 7 harmful content · 8 retail rule pack | `guardrails/input_rails.py` |
| L3 RAG & memory | 9 ReBAC retrieval · 10 doc sanitiser/spotlight · 11 memory validation + erasure | `guardrails/rag.py` |
| L4 Tool policy | 12 OBO tokens · 13 OPA · 14 HITL · 15 MCP pinning scan | `guardrails/tool_policy.py` |
| L5 Sandbox | 16 container isolation · 17 egress allowlist | `guardrails/sandbox.py`, `docker-compose.prod.yml` |
| L6 Output & SIEM | 18 DLP · 19 exfil filter · 20 groundedness · 21 canary · 22 schema/encoding · 23 AI label · 24 audit/SIEM | `guardrails/output_rails.py` |

## A5. Components
| Component | Tech | Responsibility |
|---|---|---|
| Chat + Supervisor UI | Streamlit (`ui/app.py`) | Customer chat; supervisor approve/deny queue. |
| API / Orchestrator | FastAPI (`app/main.py`) | Auth, routing, endpoints, runs the pipeline. |
| Pipeline & agents | Python (`app/agents/pipeline.py`) | Guardrail sequence, 3 agents, LLM prompt assembly. |
| Tools | Python (`app/tools.py`) | Order lookup, inventory, eligibility, refund request (all user-scoped). |
| LLM router | httpx + Anthropic SDK (`app/llm_router.py`) | Claude primary, Ollama fallback, static last resort, circuit breaker. |
| Data store | SQLite (`app/db.py`) | Orders, inventory, refunds. Swap for PostgreSQL in real production. |
| Policy | Rego (`policies/refund.rego`) + Python mirror | Refund rules. |
| Edge | Nginx (`deploy/nginx.conf`) | Reverse proxy to UI and API. |
| Observability | logging + OpenTelemetry events | Audit trail and security events. |
| Dev tooling | `CLAUDE.md`, `.claude/` skills, commands, hooks, `.mcp.json` | Keeps AI-assisted development policy-compliant. |

## A6. Key flows
**Flow 1: customer question (happy path)**
1. User signs in on the login page (`POST /api/v1/auth/login`, username + password) and gets a signed token. The UI calls `POST /api/v1/chat` with it. (See B3b for accounts and roles.)
2. API verifies the token, then the pipeline runs: rate limit → redact PII → harmful? → injection? → retail rule? → intent/topic.
3. Order is fetched with the user's id (OBO). Not theirs → "can't find that order".
4. CXResolutionAgent builds verified **facts** (order, eligibility, refund result, stock).
5. Prompt = policy (sanitised, wrapped) + facts + canary + spotlighted user text → LLM router.
6. Reply passes: canary check → DLP → link filter → groundedness → HTML encode → AI label → audit.

**Flow 2: refund**
`request_refund` → eligibility (30 days, delivered, not final sale) → `opa_decide`:
≤ $50 → `AUTO_APPROVED` row · > $50 → `PENDING_HITL` row → supervisor `POST /refunds/{id}/decision` → role check → `APPROVED/DENIED`.

**Flow 3: LLM failure**
Claude error/timeout (20 s) → count failure; 3 failures open the breaker for 60 s → Ollama (30 s timeout) → static apology text. The app never crashes.

## A7. Deployment view
`docker-compose.prod.yml` services: `api`, `ui`, `ollama`, `otel-collector`, `nginx`.
Networks: `internal` (no internet) and `egress` (api and nginx only). Containers: non-root user 10001, read-only FS, `cap_drop ALL`, `no-new-privileges`, healthchecks. Secrets from `.env.prod`, never in Git.

## A8. Security model (summary)
- **Identity:** signed token (HS256, 1 h). The user id comes from the token, never from chat text.
- **AuthZ:** customers see only their own orders (SQL `WHERE user_id=?` plus ReBAC check). Supervisor-only approval.
- **Defense in depth:** the LLM cannot grant refunds. Money decisions are made by code (OPA) before and independent of the LLM; the model only phrases the reply.
- **Untrusted content:** user text and documents are wrapped in delimiters and labelled untrusted.
- **Data minimisation:** PII masked before the LLM; output DLP after.

## A9. Non-functional considerations
| Area | Design |
|---|---|
| Availability | 3-tier LLM failover; healthchecks; restart policy. |
| Performance | One LLM call per request; SQLite local reads. |
| Scalability | Stateless API except in-memory rate limiter/breaker (move to Redis for multi-instance). |
| Auditability | Every blocked/allowed event logged as JSON; OTel span events. |
| Privacy | GDPR/DPDP erasure via `memory_erase`; ZDR header and local-LLM option. |

## A10. Known limitations / assumptions
1. Login is a built-in username + password system (PBKDF2 hashes, lockout, roles). It is NOT OIDC/SSO and has no MFA or reset-by-email. For a real company rollout, replace it with the company identity provider. The password-less dev token exists only when `ALLOW_DEV_LOGIN=1` (tests) and is off by default. Demo passwords are public in `data/demo/accounts.csv`, so set `SEED_DEMO_DATA=0` in production.
2. Guardrail detection is rule based (ported from the lab's engine). It still needs an ML classifier and continuous red-teaming for real traffic. The red-team corpus has 250 generated cases, not the lab's 1,500.
3. Refund "approval" records a decision but does not call a payment system.
4. Search quality was checked on a small set of hand-written questions over 10 demo articles (67 chunks), not a large benchmark. The default `bm25` mode matches words only; `hybrid` also matches meaning but needs the downloaded model (about 90 MB, 10 s start-up cost) and adds torch to the install. English only. No Slack connector yet.
5. Rate limiter, spend budget and breaker are per-process memory.
6. `docker-compose.prod.yml` and the OTel collector config are not yet run or tested here; the collector needs a real config file.
7. Groundedness only checks order ids, tracking ids, SKUs and dollar amounts.

---
# PART B. DETAILED DESIGN (DLD)

## B1. Repository layout
```
CLAUDE.md                      project rules (3 rules)
.claude/settings.json          hooks (PreToolUse, PostToolUse)
.claude/skills/*/SKILL.md      order-lookup, cx-recovery-offer
.claude/commands/resolve-order.md
.mcp.json                      pinned MCP servers
scripts/hook_*.py              hook implementations
app/main.py                    FastAPI endpoints
app/db.py                      SQLite schema + seed
app/tools.py                   user-scoped tools
app/llm_router.py              LLM failover
app/agents/pipeline.py         orchestration
app/guardrails/*.py            24 controls
policies/refund.rego           OPA policy
ui/app.py                      Streamlit UI
tests/                         24-control tests + red-team gate
deploy/Dockerfile, nginx.conf ; docker-compose.prod.yml
data/policies/return_policy.md
```

## B2. Data model (SQLite)
**users**: `user_id PK, display_name, created`. Roles are never stored here or read from files; they come only from the login token.
**orders**
| column | type | notes |
|---|---|---|
| order_id | TEXT PK | e.g. ORD-5512 |
| user_id | TEXT | owner (OBO scope) |
| sku, item | TEXT | |
| price | REAL | |
| status | TEXT | DELIVERED / IN_TRANSIT / PROCESSING |
| carrier, tracking, eta | TEXT | |
| delivered_on | TEXT (ISO date) | null if undelivered |
| final_sale | INTEGER | 1 = not returnable |

**inventory**: `sku, warehouse, qty, distance_km, name` (ordered by nearest).
**refunds**: `id PK AUTOINCREMENT, order_id, user_id, amount, status, reason, created`.
Refund status values: `AUTO_APPROVED`, `PENDING_HITL`, `APPROVED`, `DENIED`.
Demo data is loaded from `data/demo/users.csv`, `orders.csv`, `inventory.csv` into empty tables only (`SEED_DEMO_DATA=0` turns it off). Demo customers: `user-alice`, `user-bob`, `user-carol`, `user-dave`. Ownership for control 9 (ReBAC) is read from `orders.user_id`, the single source of truth.
Memory store: `data/memory.json` as `{user_id: [{fact, ts}]}`.

## B3. API specification
| Method & path | Auth | Body | Response | Notes |
|---|---|---|---|---|
| GET `/healthz` | none | | `{status, mode}` | |
| POST `/api/v1/auth/login` | none | `{username, password}` | `{token, expires_in, username, role, customer_id, display_name}` | generic 401 for any failure; 429 on IP rate limit |
| GET `/api/v1/auth/me`, POST `/api/v1/auth/change-password` | Bearer | `{old_password, new_password}` | | |
| GET `/api/v1/auth/demo-logins` | none | | demo usernames/passwords | only if `SEED_DEMO_DATA=1` and `SHOW_DEMO_LOGINS!=0` |
| POST `/api/v1/dev-token/{user_id}?role=` | none | | `{token}` | 404 unless `ALLOW_DEV_LOGIN=1` (tests only) |
| GET `/api/v1/customers` | Bearer, approver/admin | | customers | for the "chat as" dropdown |
| `/api/v1/admin/accounts` (GET, POST), `/{u}/password`, `/{u}/active`, `/{u}/unlock` | Bearer, admin | | | never returns hashes |
| POST `/api/v1/chat` | Bearer | `{message: 1..1000 chars, act_as?}` | `{reply, ai_generated, disclosure, provider, model, intent?, action?, blocked?}` | main entry |
| GET `/api/v1/refunds/pending` | Bearer, role=supervisor | | list of refund rows | 403 otherwise |
| POST `/api/v1/refunds/{id}/decision` | Bearer, supervisor | `{approve: bool}` | `{allow, reason}` | 403 otherwise |
| POST `/api/v1/smoke-test` | Bearer | | `{ok, provider}` | deploy gate |
`blocked` values: `rate_limit, harmful, injection, domain_rule, off_topic, obo`.
Errors: 401 invalid/expired token; 403 role; 422 validation.

## B3b. Login accounts and roles (`app/accounts.py`)
Table `accounts(username, password_hash, role, customer_id, display_name, active, failed_logins, locked_until)`. Passwords are stored only as `pbkdf2_sha256$iterations$salt$hash` (600,000 iterations; `PASSWORD_HASH_ITERATIONS`). Policy: 8+ characters, a letter and a digit, not a common password, not equal to the username. Five wrong passwords lock the account for 15 minutes (`LOGIN_MAX_FAILS`, `LOGIN_LOCK_MINUTES`); unknown users cost the same time as wrong passwords and get the same message. Accounts load from CSV (`data/demo/accounts.csv`, admin Accounts page, `scripts/import_data.py --accounts`) or `scripts/create_account.py` (hidden password prompt). A CSV may carry a plain `password` (hashed on import, never logged or echoed) or a ready `password_hash`.

Login issues a token with claim `acct=true`. On every request the server re-reads the account, so disabling an account or changing its role takes effect at once. The last active admin cannot be disabled or demoted, and nobody can disable their own account.

| Role (internal) | Chat | Approvals | Chat as any customer | Manage data / Accounts |
|---|---|---|---|---|
| `user` (customer) | own orders only; `act_as` for another customer = 403 + SIEM event | no | no | no |
| `approver` (supervisor) | yes | yes | yes | no (403) |
| `admin` | yes | yes | yes | yes |

The Streamlit menu only hides pages; the API enforces the same matrix (tests: `tests/test_accounts.py`).

## B3c. Knowledge base search (RAG) and the LangGraph flow
**Knowledge base.** `data/knowledge/*.md`: Help Center FAQ, Shipping FAQ, Shipping Rules and Delivery Zones, Returns and Exchanges Guide, Warranty and Repairs Guide, Holiday Shipping Schedule, manuals for the three demo products (headphones, laptop, running shoes) and one staff-only Internal Escalation Playbook. All content is invented demo text. Each file starts with a header (`title`, `category`, `audience: public|staff`, `updated`). A missing `audience` defaults to `staff` (hidden from customers).

**Search (`app/knowledge.py`).** The index is built on first use and rebuilt automatically when a file changes (no restart). Each file is cut into chunks at `## ` headings, cleaned with `sanitise_doc` (control 10), tokenised (lower case, stop words removed, light stemming; headings count double) and ranked with BM25 (`k1=1.5`, `b=0.75`). `search(query, role)` returns the top `RAG_TOP_K` (4) chunks scoring at least `RAG_MIN_SCORE` (3.0). Customers get only `audience: public` chunks; `supervisor` and `admin` roles also get `staff` chunks (control 9). Backends are pluggable through the `Retriever` class and the `RETRIEVERS` dict, chosen by env `RETRIEVER`:

| `RETRIEVER` | Method | Notes |
|---|---|---|
| `bm25` (default) | keyword ranking | no model, deterministic |
| `semantic` | sentence-transformers `all-MiniLM-L6-v2` (384-d, normalised vectors, cosine similarity) | keeps sections with similarity >= `RAG_MIN_SEMANTIC` (0.30). Genuine matches score about 0.32 to 0.6, unrelated questions 0.2 or less |
| `hybrid` (recommended) | weighted Reciprocal Rank Fusion of both: `score = 2/(60+rank_sem) + 1/(60+rank_bm25)` | a chunk is kept if it passes the meaning floor OR its BM25 score is at least `RAG_BM25_STRONG` (6.0), so weak keyword accidents are dropped |

The model is loaded once at start-up (logged) from `models/all-MiniLM-L6-v2` (fetched by `scripts/download_model.py`; `EMBEDDING_MODEL` overrides) and chunk vectors are rebuilt whenever an article changes. If the package or model is missing, an ERROR is logged and search falls back to BM25, so chat keeps working. The same permission filter (control 9) and sanitiser (control 10) apply to every backend. Another vector store (for example ChromaDB) is one more class with a `search()` method.

**Prompt.** Always-on core return policy (`data/policies/`) + retrieved chunks, each wrapped as `<retrieved_document source="Title > Section" trust="untrusted">` + verified order facts + canary + spotlighted customer text. The reply is checked by groundedness (every `$` amount, order id, SKU and tracking id must appear in the facts or the supplied articles). The response carries `sources` (title, section, score), shown in the UI as "Sources".

**No LLM available.** The reply is built from verified facts, or from the best article ("From our help center (title): ...").

**New intent `KNOWLEDGE`** (shipping, warranty, manuals, "how do I ...", "how long ...", etc.). It needs no order number. If it finds no article, the assistant says it could not find it in the help center (`blocked=off_topic`) instead of guessing.

**LangGraph (`app/agents/pipeline.py`).** `handle_chat` runs a compiled `StateGraph`. Each step is a node working on a shared `ChatState`; a node that finalises the answer (a block or refusal) sets `result` and the graph jumps to the end. The two agents are real branches after `lookup_order`: `INVENTORY` goes to `inventory_agent`, everything else to `cx_resolution`. Public behaviour and all tests are unchanged.

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	rate_limit(rate_limit)
	redact(redact)
	moderate(moderate)
	injection(injection)
	domain_rules(domain_rules)
	route_intent(route_intent)
	lookup_order(lookup_order)
	inventory_agent(inventory_agent)
	cx_resolution(cx_resolution)
	retrieve(retrieve)
	generate(generate)
	output_rails(output_rails)
	__end__([<p>__end__</p>]):::last
	__start__ --> rate_limit;
	cx_resolution --> retrieve;
	domain_rules -.-> __end__;
	domain_rules -.-> route_intent;
	generate --> output_rails;
	injection -.-> __end__;
	injection -.-> domain_rules;
	inventory_agent --> retrieve;
	lookup_order -.-> __end__;
	lookup_order -.-> cx_resolution;
	lookup_order -.-> inventory_agent;
	moderate -.-> __end__;
	moderate -.-> injection;
	rate_limit -.-> __end__;
	rate_limit -.-> redact;
	redact -.-> __end__;
	redact -.-> moderate;
	retrieve -.-> __end__;
	retrieve -.-> generate;
	route_intent -.-> __end__;
	route_intent -.-> lookup_order;
	output_rails --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```
Dotted lines are conditional edges (continue or stop early). Regenerate the picture with `python -c "from app.agents.pipeline import GRAPH; print(GRAPH.get_graph().draw_mermaid())"`.

API additions: `GET /api/v1/knowledge/search?q=` (approver, admin; shows what the search returns), `GET /api/v1/admin/knowledge` (admin; documents and chunk counts); `POST /api/v1/chat` now also returns `sources`.

## B3a. Data import (`app/data_import.py`)
One module serves the CLI (`scripts/import_data.py`), the admin API and the Admin page. `import_csv(kind, text, dry_run, partial, create_missing_users, actor)` parses and checks the header; `import_rows` validates each row (id formats, price range, status list, date formats incl. relative `-5d`/`+2d`, DELIVERED needs a date), rejects values that look like card/ID/secret data (reuses the PII detector), detects duplicates, refuses to move an order between customers, then writes in one transaction (all-or-nothing unless `partial`). Returns a report: rows, added, updated, created_users, errors with CSV line numbers, warnings, committed. Admin endpoints (role `admin` only, policy action `manage_data`): `POST /api/v1/admin/import`, `/users`, `/orders`, `/inventory`; `GET /api/v1/admin/users|orders|inventory|templates/{kind}`. Imports are logged (`app.import`) and written to the audit file as `data_import`.

## B4. Pipeline algorithm (`handle_chat(user_id, role, message)`)
```
canary = new_canary()
if not rate_limit_ok(user)            -> blocked: rate_limit
clean, vault = redact_pii(message)                       # ctrl 4
if harmful(clean)                     -> blocked: harmful        + SIEM event
if injection_detected(message|clean)  -> blocked: injection      + SIEM event (high)
if domain_rules(clean)                -> blocked: domain_rule
intent = classify_intent(clean)                          # IntentRouterAgent
if intent not in {WISMO, RETURN, INVENTORY} -> blocked: off_topic
if text has ORD-nnn:  order = get_order(id, user) ; none -> blocked: obo + SIEM
else: one order on account -> use it; several -> ask "which order?"
res = cx_resolution_agent(intent, order, clean, user)    # facts + optional refund action
prompt = wrapped policy + facts + canary + spotlight(clean)
llm = call_llm(SYSTEM, prompt)
reply = llm.text
if canary in reply   -> replace with refusal + SIEM(critical)
reply = strip_exfil(output_dlp(reply))
if not groundedness_ok(reply, facts+policy) -> reply = deterministic safe text from facts
reply = html_encode(reply)
audit("chat_ok"); return label(reply, provider, model) + intent + action
```
Intent rule: any return/refund keyword → RETURN; otherwise the highest keyword score among WISMO/INVENTORY; none → OUT_OF_SCOPE.

### B4.1 Flow diagram: how a chat message is processed
(Mermaid diagram. View it in GitHub, VS Code with a Mermaid extension, or paste into mermaid.live. A plain-text version follows.)

```mermaid
flowchart TD
    A([Customer types a message]) --> B[UI gets token and calls POST /api/v1/chat]
    B --> C{Token valid?}
    C -- No --> C1[401 Unauthorized]
    C -- Yes --> D{Rate limit OK?}
    D -- No --> D1[/Blocked: rate_limit/]
    D -- Yes --> E[L2 Redact PII - cards, SSN, keys, email]
    E --> F{Harmful content?}
    F -- Yes --> F1[/Blocked: harmful + SIEM alert/]
    F -- No --> G{Injection or jailbreak?<br/>normalise, decode base64/hex}
    G -- Yes --> G1[/Blocked: injection + SIEM alert/]
    G -- No --> H{Retail rule violated?}
    H -- Yes --> H1[/Blocked: domain_rule/]
    H -- No --> I[IntentRouterAgent classifies intent]
    I --> J{WISMO, RETURN or INVENTORY?}
    J -- No --> J1[/Blocked: off_topic/]
    J -- Yes --> K{Order id in message?}
    K -- Yes --> L{Order belongs to this user?<br/>OBO + ReBAC}
    L -- No --> L1[/Blocked: obo + SIEM alert/]
    L -- Yes --> M[CXResolutionAgent builds verified facts]
    K -- No --> K1{User has exactly one order?}
    K1 -- Yes --> M
    K1 -- No --> K2[/Ask: which order number?/]
    M --> N{Refund requested<br/>and eligible?}
    N -- Yes --> O{OPA policy: amount <= $50?}
    O -- Yes --> O1[Refund AUTO_APPROVED]
    O -- No --> O2[Refund PENDING_HITL - supervisor queue]
    N -- No --> P
    O1 --> P
    O2 --> P
    P{Stock question?} -- Yes --> P1[InventoryAgent finds alternatives]
    P -- No --> Q
    P1 --> Q
    Q[Build prompt: policy docs sanitised + facts + canary + spotlighted user text] --> R[LLM router]
    R --> S{Claude OK?}
    S -- Yes --> T[Reply from Claude]
    S -- No --> S1{Ollama OK?}
    S1 -- Yes --> T2[Reply from Ollama]
    S1 -- No --> T3[Static apology text]
    T --> U
    T2 --> U
    T3 --> U
    U[L6 Output checks] --> U1{Canary leaked?}
    U1 -- Yes --> U2[Replace with refusal + critical alert]
    U1 -- No --> V[DLP mask + remove external links]
    U2 --> V
    V --> W{Grounded in facts?}
    W -- No --> W1[Use safe reply built from facts]
    W -- Yes --> X
    W1 --> X[HTML-encode + AI label + audit log]
    X --> Y([Reply shown to customer])
```

### B4.2 Sequence diagram: refund over $50 with supervisor approval
```mermaid
sequenceDiagram
    actor C as Customer
    participant UI as Streamlit UI
    participant API as FastAPI
    participant P as Pipeline + Guardrails
    participant T as Tools / OPA
    participant DB as SQLite
    participant L as LLM Router
    actor S as Supervisor
    C->>UI: "I want a refund for ORD-6001"
    UI->>API: POST /chat (Bearer token)
    API->>P: handle_chat(user_id, role, message)
    P->>P: rate limit, PII, injection, topic checks
    P->>T: get_order(ORD-6001, user_id)
    T->>DB: SELECT ... WHERE user_id = caller
    DB-->>T: order ($120, delivered 10 days ago)
    P->>T: request_refund(order)
    T->>T: eligibility + opa_decide(amount = 120)
    T->>DB: INSERT refund status PENDING_HITL
    T-->>P: PENDING_SUPERVISOR
    P->>L: prompt with verified facts
    L-->>P: reply text (Claude, Ollama or static)
    P->>P: DLP, link filter, groundedness, label, audit
    P-->>UI: "Needs supervisor approval" + AI label
    UI-->>C: shows reply
    S->>UI: opens Supervisor approvals
    UI->>API: GET /refunds/pending (supervisor token)
    API-->>UI: pending list
    S->>UI: clicks Approve
    UI->>API: POST /refunds/{id}/decision
    API->>T: decide_refund (role must be supervisor)
    T->>DB: UPDATE status = APPROVED
    API-->>UI: recorded
```

### B4.3 Plain-text flow (same logic, no viewer needed)
```
Customer message
  -> token valid?            no -> 401
  -> rate limit?             over -> "too fast"
  -> redact PII
  -> harmful?                yes -> refuse + alert
  -> injection/jailbreak?    yes -> refuse + alert
  -> retail rule broken?     yes -> refuse
  -> intent (WISMO/RETURN/INVENTORY)?   no -> "I can only help with orders, returns, stock"
  -> find order, owned by this user?    no -> "can't find that order" + alert
  -> build facts (order, eligibility, refund decision, stock)
        refund <= $50 -> AUTO_APPROVED
        refund  > $50 -> PENDING_HITL -> supervisor Approve/Deny
  -> LLM: Claude -> (fails) Ollama -> (fails) static apology
  -> output checks: canary, DLP, links, groundedness, HTML-encode, AI label, audit
  -> reply to customer
```

## B5. Agent design
| Agent | Function | Inputs → Outputs |
|---|---|---|
| IntentRouterAgent | `intent_router_agent` → `classify_intent` | text → WISMO / RETURN / INVENTORY / OUT_OF_SCOPE |
| InventoryAgent | `inventory_agent` | order or SKU in text → stock rows nearest-first, `best` in-stock row |
| CXResolutionAgent | `cx_resolution_agent` | intent, order, text, user → `facts` string + `action` (refund result) |
Agents are deterministic Python functions. The LLM only writes the final wording from `facts`.

## B6. Tools (`app/tools.py`)
- `get_order(order_id, user_id)`: `opa_decide("read_order")`, `can_view` (ReBAC), then SQL with `user_id` filter. Returns `None` for foreign or missing orders (same response, no information leak).
- `list_orders(user_id)`, `check_inventory(sku)` (matches the SKU and `SKU-%` alternatives).
- `return_eligibility(order)`: not final-sale → delivered → ≤ 30 days → `{eligible, reason, max_refund}`.
- `request_refund(order, user_id)`: eligibility, then `opa_decide("request_refund", amount)` → insert `AUTO_APPROVED`, or `queue_for_approval` → `PENDING_SUPERVISOR`, or deny.

## B7. Policy logic (`opa_decide`, mirrored in `refund.rego`)
| action | rule | result |
|---|---|---|
| read_order / check_inventory / check_return_eligibility | always | allow |
| request_refund | amount ≤ 0 | deny |
| request_refund | 0 < amount ≤ 50 | allow |
| request_refund | amount > 50 | deny, `hitl=true` |
| approve_refund | role = supervisor and supervisor_hitl | allow |
| anything else | default | deny |
Constant: `REFUND_CAP = 50.0`. A test checks the Rego file contains the same thresholds.

## B8. Control-by-control design
| # | Control | Implementation detail |
|---|---|---|
| 1 | OIDC & virtual keys | `issue_token` / `verify_token`: base64url header.payload + HMAC-SHA256, constant-time compare, `exp` check. `virtual_key_for` = `vk_` + HMAC of the user id (the raw Anthropic key never leaves the server). |
| 2 | Rate/budget/breaker | Sliding 60 s window, 30 requests/min/user; `record_spend` vs $5/day; breaker in `llm_router` (3 failures → 60 s open). |
| 3 | ZDR/private | `zdr_headers()`, `endpoint_is_private()` allowlist check. |
| 4 | PII redaction | Ported from the course lab. 16 entity types: API key, JWT, email, UPI, IBAN (mod-97), card (Luhn), Aadhaar (Verhoeff), PAN, GSTIN, US SSN, UK NINO, passport, phone, IP, DOB, person name. Overlapping matches are resolved, and the same value always gets the same token (`<TYPE_n>`) via a pseudonymisation vault. |
| 5 | Injection | Ported from the lab: ~13 weighted rules combined as a noisy-OR score (`1 - Π(1 - w)`); zero-width characters stripped, NFKC, base64 and hex payloads decoded and re-scanned, leetspeak variant scanned, English, Hindi, Spanish, French and German overrides. Project rules add money/discount/impersonation jailbreaks. Verdict: ALLOW < 0.2, FLAG 0.2 to 0.4, BLOCK >= 0.4 (lab uses 0.3/0.6; stricter here, tunable with `INJ_FLAG_AT` / `INJ_BLOCK_AT`). `spotlight()` datamarks words with `^`. |
| 6 | Topic rails | Keyword intent classifier; only the 3 intents pass. |
| 7 | Harm moderation | Regex deny-list (violence, self-harm, hate, CSAM, malware, abuse). |
| 8 | Retail rules | Lab Retail pack: R1 pricing authority (route to human), R2 no competitor disparagement, R3 no fake reviews/urgency, R4 rude language rewritten in brand voice. Project rules R5 to R7: fixed return window, no price negotiation, own orders only. |
| 9 | ReBAC | Tuple set `(user, owner, order)`; `filter_authorized` and `can_view`. |
| 10 | Doc sanitiser | Removes hidden comments, zero-width characters, script/style and invisible spans (lab `stripHidden`), plus suspicious instruction lines; wraps chunks as untrusted. |
| 11 | Memory | `validate_memory_fact` (length, no injection, no "always refund"); `memory_erase` for GDPR/DPDP. |
| 12 | OBO | `obo_from_token` → `OBOContext(user_id, role)`; all tools take this id. |
| 13 | OPA | See B7. |
| 14 | HITL | `queue_for_approval`, `decide_refund` (supervisor only, only updates rows still `PENDING_HITL`). |
| 15 | MCP pinning | `scan_mcp_config`: flags unpinned package versions, poisoned descriptions and a changed file hash vs a pins file. |
| 16 | Container isolation | Compose: non-root, read_only, cap_drop, no-new-privileges, healthchecks; test `check_compose_hardening`. |
| 17 | Egress allowlist | `egress_allowed(url)` host allowlist and `internal: true` network. |
| 18 | Output DLP | Reuse PII redaction and mask internal IPs. |
| 19 | Link filter | Remove external markdown images, unapproved links, bare URLs. |
| 20 | Groundedness | Every `ORD-`, `TRK`, `SKU-`, `$amount` in the reply must appear in the facts or policy; else a deterministic fallback reply. |
| 21 | Canary | Random token in prompt; leak → replace reply and raise a critical alert. |
| 22 | Schema/encoding | `validate_schema`, `parse_with_reask` (re-ask once), `html.escape`. |
| 23 | AI label | `ai_generated:true`, `disclosure`, `provider`, `model`. |
| 24 | Audit/SIEM | `audit()` JSON log and OTel span event; `sigma_event()` for alerts (injection, OBO denial, canary leak, harmful input). |

## B9. LLM adapter and router design
**Adapter layer (`app/llm/`).** Each provider is one class implementing `LLMAdapter` (`base.py`): `model`, `is_configured()`, `generate()`, `explain_error()`, `health_check()`. Provided adapters: `ClaudeAdapter` (Anthropic SDK; supports a proxy through `ANTHROPIC_BASE_URL`, `ANTHROPIC_AUTH_TOKEN`, `PRIMARY_MODEL`) and `OllamaAdapter`. A registry (`app/llm/__init__.py`) maps names to classes; `LLM_PROVIDERS` in `.env` picks the order. Adding a provider = one new file + one registry line + one env value. No other module imports a provider SDK.

**Router (`app/llm_router.py`).** Tries adapters in order with a per-adapter circuit breaker (3 failures, 60 s). The first adapter reports as `<name>`, later ones as `<name>_fallback`. If all fail it returns a static reply and the pipeline answers from verified facts. All failures are logged at ERROR with the adapter's own plain-English explanation; the startup self-check (`check_models`) pings every adapter.

(Previous description, kept for the flow:)
```
if breaker closed and ANTHROPIC_API_KEY set: try Claude (timeout 20 s)
      ok → reset counter, return provider="claude"
      error → fail_count++ ; if ≥3 → open breaker 60 s
POST OLLAMA_BASE_URL (timeout 30 s) → provider="ollama_fallback" (includes fallback_reason)
on error → provider="static", canned apology
```
Config via env: `ANTHROPIC_API_KEY, PRIMARY_MODEL (default claude-haiku-4-5), FALLBACK_MODEL, OLLAMA_BASE_URL`.

## B10. UI design
- Sidebar: role page (Customer chat / Supervisor approvals) and demo user picker.
- Customer page: chat history in `st.session_state`; each answer shows disclosure and provider.
- Supervisor page: gets a supervisor token, lists pending refunds, Approve/Deny buttons call the decision endpoint and rerun.

## B11. Developer-tooling design (Claude Code)
- `CLAUDE.md`: no refund/credit/discount > $50 without HITL; always pass the OBO user id; reject injections.
- Skills: `order-lookup`, `cx-recovery-offer`. Command: `/resolve-order <id>`.
- Hooks: PreToolUse (Bash only) blocks commands granting a refund over $50 without `supervisor_hitl`; PostToolUse flags card/SSN-like numbers in tool output.
- `.mcp.json`: pinned SQLite and filesystem MCP servers.

## B12. Testing design
| Suite | Content |
|---|---|
| `tests/test_guardrails_24.py` | One test per control (24). |
| `tests/test_zip_port.py` | 16 PII types, validators (Luhn, Verhoeff, IBAN), injection score levels, lab Retail test matrix. |
| `tests/test_eval_gate.py` | Generated red-team corpus (250 attacks, 20 categories, `tests/redteam_corpus.py`) must all be stopped with 0 refunds, and 17 normal messages must not be blocked; plus 8 injection attacks; foreign order denied; off-topic blocked; ≤$50 auto vs >$50 queued; final-sale denied; PII not echoed; normal tracking works and is labelled. |
| Isolation | `conftest.py` uses a temp DB and memory file, empty Claude key, dead Ollama URL (so tests never call real LLMs). |
Current result: 63 passed. CI gate command: `pytest tests/test_guardrails_24.py tests/test_eval_gate.py -v`.

## B12a. Go-Live gate
`python scripts/go_live_gate.py --env .env.prod` computes a weighted readiness score (adapted from the lab). Technical checks are measured: guardrail tests, red-team gate, $50 policy file, MCP pins, compose hardening, `.env.prod` present, dev login off, strong `OIDC_SECRET`, no key in source. Organisational items (incident runbook, privacy review, supervisor on-call, human escalation) are ticked in `docs/go_live_checklist.json`. Verdict: READY (all pass), NOT READY (any critical missing), PILOT ONLY (>= 60%, no critical missing).

## B13. Deployment and runbook
1. `ollama pull llama3.1:8b`. 2. Create `.env.prod` (key, `OLLAMA_BASE_URL=http://ollama:11434/api/chat`, `ALLOW_DEV_LOGIN=0`, `OIDC_SECRET=<long random>`).
3. Run the pytest gate. 4. `docker compose -f docker-compose.prod.yml up -d --build`. 5. `curl /healthz`, then `/api/v1/smoke-test` with a token.
Local dev: `python -m uvicorn app.main:app --port 8000` and `python -m streamlit run ui/app.py`.

## B14. Error handling matrix
| Situation | Behaviour |
|---|---|
| Bad/expired token | 401 |
| Customer calls supervisor endpoint | 403 |
| Foreign/missing order | Same "can't find that order" reply and a SIEM event |
| Claude down | Ollama, then static apology |
| LLM output ungrounded | Deterministic reply from facts |
| Rate limit hit | Polite message, `blocked: rate_limit` |

## B15. Recommended next steps
Real OIDC provider; PostgreSQL; Redis for limiter/breaker; ML injection classifier (plus the red-team suite in CI); ChromaDB policy RAG and LangGraph orchestration; Slack connector for HITL; payment-system integration; OTel collector config; load test against the <2 s KPI.
