# Alloya Backend

FastAPI backend for browser and telephone voice AI calls, using SpeechKit recognition, a configured RU-hosted text model and LiveTTS synthesis. Telephone audio uses self-hosted LiveKit + Exolve (RU DIDs).

## Tech stack

- FastAPI + SQLAlchemy 2.x (async)
- PostgreSQL (asyncpg)
- Valkey (Redis-compatible) for caching, pub/sub, and the taskiq broker
- taskiq for background jobs and scheduled crons (renewals, reconcilers)
- Managed S3-compatible object storage for recordings (SeaweedFS locally)
- Yandex AI Studio Vector Store for evidence retrieval through the shared conversation owner
- LiveKit media bridge feeding the same native conversation contract as browser calls
- The ordered DeepSeek pair in `src/ai/models.py:TEXT_MODEL_ORDER` selects the primary for all text roles and the backup for eligible live opening failures or stalled team selection. See the [voice contract and qualification limits](../docs/voice.md#native-conversation-runtime)
- PydanticAI for structured call analysis (sentiment, mood curve, outcome classification)
- CloudPayments + bePaid for card payments; LegalEntity wire-transfer flow
- JWT auth + Argon2 password hashing; AES-256-GCM for at-rest secret encryption

## Development

```bash
# From repo root
make up              # Start all services
make backend-test    # Run backend tests
make backend-lint    # Lint backend (ruff format + ruff check)
make backend-fix     # Auto-fix backend lint issues
make e2e-telephony   # Full call e2e: real backend+dispatcher+LiveKit, fake speech and model services (no PSTN)
make migrate-run     # Apply migrations
make migrate-gen desc="change"  # Generate migration
make migrate-check   # Verify no pending migrations
make seed            # Populate demo data
make logs            # Tail backend logs
make shell           # Shell into backend container
```

### Dependency management (uv)

Docker uses Python 3.14.10. Dependencies are installed from `uv.lock` in the builder; the serving image omits pip, ensurepip and pre-commit/virtualenv tooling. The runtime stage applies available Debian package updates before installing its OS dependencies. Local development retains the development tools through uv. Rebuild the image to change dependencies. For a security refresh, use `docker build --pull --no-cache` so cached base and package-install layers cannot hide available fixes, then scan the resulting image as well as the lockfiles. Unfixed upstream findings remain visible; a successful dependency-file scan does not clear the image.

Sentry reports application errors. Its automatic Pydantic AI integration is disabled because tool validation exceptions can contain the rejected arguments even with AI content collection off. When upgrading croniter from 6.x to 7.x on an existing installation, compare saved campaign schedules first. For example, `59/15 * * * *` now matches only minute 59.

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
- `src/mcp_server.py` — Telephony MCP server for external AI agents, mounted at `/mcp`; API-key auth (`X-API-Key` or Bearer), workspace-scoped tools — `make_call`, `cancel_call`, `list_calls`, `get_call`, `search_calls`, `list_assistants`, `list_phone_numbers`. `make_call.client_reference` provides retained retry identity shared with REST; conflicts reject changed parameters and replay returns actual typed lifecycle status. `get_call` always includes public integration/MCP `actions` and malformed-event positions in `unavailable_actions`; full or selected speech and signed recordings remain opt-in. Merge evidence by sequence; employee speech stays attributed. Transport completion, accepted operations and business success remain distinct. No internal prompts or raw provider content is returned; see [machine-consumer contracts](../docs/actions.md#execution-authority-and-outcomes)
- `src/api/` — REST and WebSocket endpoints (auth, assistants, calls, campaigns, knowledge, analytics, integrations, billing, phone numbers, webhooks)
- `src/ai/` — PydanticAI agents (sentiment, mood, outcome) + tool definitions
- `src/handlers/` — Browser WebSocket and LiveKit media handlers, shared conversation control and the native speech pipeline
- `src/services/` — Business logic, one file per domain (assistants, billing, calls, campaigns, fx, integrations, invoices, knowledge, live, notifications, numbers, partner, payment, phone_number, subscription_renewal, telephony_cost, trial, user, workspace, …)
- `src/infrastructure/` — Provider clients with shared singleton patterns (DB, Redis/Valkey, S3 storage, Yandex AI Studio, LiveKit, Exolve clients under `numbers/` (rental manager + read-only branded-call/подпись lookup, both over a shared `ExolveApi` given an explicit base URL), payment providers under `payments/`)
- `src/taskiq/` — Background tasks and crons (renewals, reconcilers, webhooks, email)
- `src/security/` — JWT, password hashing, request auth dependencies, destination allowlist, disposable-email screening

API docs: `http://localhost/docs`

## Back-office scripts (founder runbooks)

Run via `docker compose exec backend python -m scripts.<name>` (or `kubectl exec` in prod):

- `activate_wire_payment.py` — record an externally confirmed bank receipt against an existing Payment, including after workspace deletion; requires `--payment-id`, `--receipt-id`, actual `--amount-kopecks`, `--currency` (optional `--dry-run`). Uses unified settlement, not direct activation; [procedure and exit codes](../legal/wire-provider-failover-runbook.md#41-запись-подтверждённого-поступления).
- `mark_invoice_issued.py` — mark a legal-entity invoice as issued; the payment itself is recorded by `activate_wire_payment.py`
- `partner_payout_review.py` — self-referral signals (same ИНН / owner email / card) before paying a partner statement (§7.9)
- `purge_assistant_knowledge.py` — drop and rebuild an assistant's vector store from its linked documents; files in storage stay untouched, and `--no-reindex` leaves the assistant without a knowledge base until the next link or reindex
- `sweep_vector_store_orphans.py` — clean up orphaned vector stores
- `seed.py` — demo data for local development

USD→RUB for cost tracking comes from the daily `refresh_usd_rate_task` (ЦБ РФ
with two fallback sources), stored in Redis under `fx:usd_rub`; partner
statements freeze monthly via `close_partner_statements_task`.

## Telephony: LiveKit + Exolve (cutover runbook)

LiveKit is the carrier/media transport behind the `TelephonyProvider` seam (`src/handlers/call_helpers/telephony/livekit_*`); `call.py` and the AI engine are unchanged. Self-hosted + carrier-agnostic. On Timeweb the **media edge (`livekit-server` + `livekit-sip`) runs on a public-IP VM** ([`deploy/livekit/`](../deploy/livekit/)) — the managed K8s LoadBalancer can't do UDP, so SIP/RTP terminates on a VM attached to the cluster's VPC, while the dispatcher/bridge/backend stay in k8s. The in-cluster helm `livekit/` chart (server/SIP gated by `livekit.server.inCluster`) is the profile for a **UDP-LB-capable provider** (e.g. Yandex), not Timeweb. Multi-country (RU/BY/KZ) = more SIP trunks, not a re-platform. Dev: the daily AI-tuning loop is the local web-call playground (`tests/manual/check_web_call.py`), a direct backend WebSocket (STT→LLM→TTS) — **no local livekit** (the browser path doesn't use it). The phone path needs Exolve reaching a real media edge, so a real-call check runs against the VM ([`deploy/livekit/`](../deploy/livekit/)), not localhost.

**Exolve account** — order the **SIP trunk** product (exolve.ru/products/sip), *not* a registration-based SIP account (static-IP, bidirectional). Buy a DID via the **Numbering API**. Do **not** use the Voice API (their TTS/IVR scenarios — replaced by `call.py`). The trunk authorizes by **IP** — register the media VM's stable public SIP IP with Exolve (no SIP login/password; those belong to the registration-based SIP ID, which we don't use). Collect: Exolve SIP server address, its signaling IP(s)/CIDR, the DID. Codec: G.711 A-law (PCMA).

**Provision trunks** — automated + idempotent via [`provision.sh`](../deploy/livekit/) (run by `deploy.sh` after the stack is up; pinned `lk` CLI + `jq`), so a fresh VM or rebuild restores the trunks from code with no manual steps. The VM provisioner owns two named platform trunks: a **catch-all inbound trunk** (`numbers: []` — an empty array is LiveKit's catch-all; `["*"]` is a literal string, not a glob, and matches nothing — Exolve signaling IP in `allowed_addresses`) and the **outbound trunk** (`exolve-outbound` → Exolve SIP server, `numbers: ["*"]` — IP-authorized, no `auth_username`/`password`). The cluster dispatcher reconciles the **individual dispatch rule** with the owned `alloya-call` prefix at startup and the scheduler checks it hourly. For the VM cutover and two-way UDP verification, follow the [media-edge runbook](../deploy/livekit/README.md#private-rtc-port-cutover).

Outbound presents each tenant's own DID as caller-ID via the per-call `sip_number` — set the outbound trunk's `numbers` to `["*"]` so any owned DID works without per-DID trunk edits. Exolve honors a per-call caller-ID as long as it is a number in your Exolve application, so onboarding a DID we rent from Exolve is just `POST /phone-numbers/rental` (source `provider_rented`, no per-number trunk) — no trunk reconfiguration. A customer's own trunk comes in through `POST /phone-numbers/byoc/sip` and dials out on that number's own trunk (`process_call_task` refuses a `byoc_sip` number that has no `sip_provider_resource_id`); `POST /phone-numbers/byoc/forwarding` supplies a receiver for incoming calls. Existing external inbound bindings continue to route to their assigned assistants. New inbound numbers use rental or forwarding. After `v1/Buy` and on reclaim from the pool, `exolve_rental_manager.py:ExolveRentalManager._set_call_forwarding` sets [Exolve type 6 forwarding](https://exolve.ru/docs/ru/api-reference/numbering-api/call-forwarding/) for that DID. One target points to `LIVEKIT_SIP_STATIC_IP:5060`. Exolve derives the called DID from `number_code` and reports it as `did_name` in `v1/GetAttributes`. Deploying this code leaves active DID routes in place. When routing fails the number stays owned — nothing ever calls `v1/Delete` — and the monthly Exolve report reconciles it.

**Carrier-only edge (default)** — firewall UDP 5060 + the RTP range to Exolve's IPs only (cloud security group + the helm `livekit.networkPolicy.egressCidrs`); keep `allowed_addresses` set on the inbound trunk; don't expose livekit-server's 7880; prefer TLS signaling (5061) + SRTP if Exolve supports; rotate `livekitApiSecret` / `livekitWebhookSecret` for prod (not the dev defaults).

**Latency gate (go/no-go)** — baseline the current path first; one-way mouth-to-ear < ~300 ms is natural, > ~400 ms is a problem (measure via `make manual M=check_turn_taking` for caller-perceived latency, or read `turn_latency` off a real call — prod writes it on every call and the UI renders it as «Задержка»); confirm DTMF + barge-in.

**Cutover checklist (Timeweb / VM topology)** — provision the Exolve trunk with the **media VM's** public IP (IP-auth); deploy `livekit-server` + `livekit-sip` from [`deploy/livekit/`](../deploy/livekit/); provide `secrets.livekitApiSecret` + `livekitWebhookSecret` (wire `LIVEKIT_WEBHOOK_SECRET` into the backend pod); `deploy.sh` runs `provision.sh` (idempotent — platform inbound and outbound trunks). Deploy the in-cluster **dispatcher**, which owns the dispatch rule, so the VM's signed `room_started` webhook reaches the narrow `/livekit/webhook` IngressRoute; set `livekit.apiUrl` to the VM VPC address. Leave `livekit.dispatcher.mediaStreamBaseUrl` empty so Helm injects the same private `LIVEKIT_BACKEND_BASE_URL` into backend and dispatcher: attach, disposition and every call's audio WebSocket remain in-cluster, while `PUBLIC_BASE_URL` remains customer-facing. Flipping **`livekit.server.inCluster: true`** moves everything in-cluster + the UDP-LoadBalancer path — the future-migration switch for a UDP-LB-capable provider (e.g. Yandex).

**Customer numbers.** Forwarding receivers accept calls on the Exolve platform trunk. Connecting a business SIP number creates one outbound trunk. Dial with the workspace number ID to present that DID through its carrier. A configuration check is separate from a completed call and carrier-approved handset labeling. See the [carrier guide](../deploy/livekit/README.md#connecting-customer-carriers).

**Outbound concurrency (known gap — scale work)** — there is no platform-side concurrency cap; we rely on the carrier's per-account channel limit (the Exolve SIP trunk) to reject overflow. The per-call rate limiter (`RateLimitConfig`) bounds calls/sec, **not** *simultaneous* calls — so a large outbound campaign can overrun the trunk's channels → carrier rejections + wasted retries. The fix is a **session-derived gate**: before originating, count the calls that are actually live —

Campaign, scheduled, one-shot and platform test calls now all acquire a `CallSession` before origination, so this
future gate observes the complete workload; a NULL `phone_number_id` means the owned platform caller ID, not an
untracked call.

```sql
SELECT count(*) FROM call_sessions
WHERE status IN ('CONNECTING', 'ACTIVE') AND last_heartbeat_at > now() - interval '90 seconds'
```

— and defer the dial when that reaches the trunk's channel count. Deriving the number beats a Valkey counter (the earlier proposal here) because the backend runs under an HPA at 2–3 replicas: a counter incremented by a pod that then dies leaks its slot until someone reconciles it, whereas `call_sessions` already carries `last_heartbeat_at` (30s interval, 90s stale threshold) and `cleanup_stale_sessions()` already reclaims rows from a crashed worker. One source of truth, self-healing by construction — nothing acquired should need the acquirer to survive in order to be released. Count-then-insert can overshoot by a few under simultaneous originations; take a Postgres advisory lock on the trunk if that matters, or accept it, since the goal is stopping a stampede rather than enforcing an exact N. The same count is the right **HPA metric** for the backend too — `targetCPUUtilizationPercentage` is a poor proxy for a workload whose cost is holding websockets (measured: ~0.8% of a core per concurrent recorded call).
