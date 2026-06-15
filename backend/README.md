# Alloya Backend

FastAPI backend for voice AI calls via Twilio / Voximplant + Yandex AI Studio Realtime API.

## Tech stack

- FastAPI + SQLAlchemy 2.x (async)
- PostgreSQL (asyncpg)
- Valkey (Redis-compatible) for caching, pub/sub, and the taskiq broker
- taskiq for background jobs and scheduled crons (renewals, reconcilers)
- Managed S3-compatible object storage for recordings (MinIO locally)
- Yandex AI Studio Vector Store for knowledge-base retrieval (native `file_search`)
- Voximplant scenarios (WebSocket bridge)
- Yandex AI Studio realtime + Responses API
- PydanticAI for structured call analysis (sentiment, mood curve, outcome classification)
- CloudPayments + bePaid for card payments; LegalEntity wire-transfer flow
- JWT auth + Argon2 password hashing; Fernet for at-rest secret encryption

## Development

```bash
# From repo root
make up              # Start all services
make backend-test    # Run backend tests
make backend-lint    # Lint backend (ruff format + ruff check)
make backend-fix     # Auto-fix backend lint issues
make migrate-run     # Apply migrations
make migrate-gen desc="change"  # Generate migration
make migrate-check   # Verify no pending migrations
make seed            # Populate demo data
make logs            # Tail backend logs
make shell           # Shell into backend container
```

### Dependency management (uv)

```bash
# From backend repo
uv venv                       # Create .venv (first time)
source .venv/bin/activate     # Activate venv
uv sync --group dev           # Install deps into venv
uv add <package>              # Add runtime dependency
uv add --group dev <package>  # Add dev dependency
uv lock                       # Update uv.lock after changes
```

## App structure (high level)

- `src/main.py` — App setup, lifespan startup/shutdown hooks
- `src/mcp_server.py` — Telephony MCP server (FastMCP) for external AI agents, mounted at `/mcp`; Bearer-token auth, workspace-scoped tools — `make_call`, `list_calls`, `get_call` (with optional transcript/recording), `list_assistants`
- `src/api/` — REST and WebSocket endpoints (auth, assistants, calls, campaigns, knowledge, analytics, integrations, billing, phone numbers, webhooks)
- `src/ai/` — PydanticAI agents (sentiment, mood, outcome) + tool definitions
- `src/handlers/` — Call handlers (Twilio / Voximplant ↔ Yandex Realtime bridge)
- `src/services/` — Business logic, one file per domain (assistants, billing, calls, campaigns, fx, integrations, invoices, knowledge, live, notifications, numbers, partner, payment, phone_number, subscription_renewal, telephony_cost, trial, user, workspace, …)
- `src/infrastructure/` — Provider clients with shared singleton patterns (DB, Redis/Valkey, MinIO storage, Yandex AI Studio, Voximplant managers under `numbers/`, payment providers under `payments/`)
- `src/taskiq/` — Background tasks and crons (renewals, reconcilers, webhooks, email)
- `src/security/` — JWT, password hashing, request auth dependencies, destination allowlist, disposable-email screening

API docs: `http://localhost/docs`

## Back-office scripts (founder runbooks)

Run via `docker compose exec backend python -m scripts.<name>` (or `kubectl exec` in prod):

- `activate_wire_payment.py` — record a wire-transfer payment and activate the subscription
- `mark_invoice_issued.py` — mark a legal-entity invoice as issued
- `partner_payout_review.py` — self-referral signals (same ИНН / owner email / card) before paying a partner statement (§7.9)
- `purge_assistant_knowledge.py` — remove an assistant's knowledge documents + vector store
- `sweep_vector_store_orphans.py` — clean up orphaned vector stores
- `seed.py` — demo data for local development

USD→RUB for cost tracking comes from the daily `refresh_usd_rate_task` (ЦБ РФ
with two fallback sources), stored in Redis under `fx:usd_rub`; partner
statements freeze monthly via `close_partner_statements_task`.
