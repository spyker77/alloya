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

For a first checkout, follow the [dashboard setup](../README.md#development-dashboard) to configure the local environment and seed the database. Run tasks independently from the repository root. To check a backend change with uv and Docker:

```bash
make backend-fix && make backend-lint && make backend-test
```

The first target applies formatting and lint fixes. Tests use an isolated stack. Use `make e2e-telephony` for inbound calls over local LiveKit with synthetic providers. On the running development stack, `make shell` opens a backend shell and `make migrate-check` checks model drift. When deliberately changing the schema, `make migrate-gen desc="change"` creates a migration for review. `make migrate-run` applies pending migrations.

### Migrating existing local object storage

When upgrading an existing local MinIO setup, change `STORAGE_ENDPOINT` to `http://storage:9000` and
remove `MINIO_ROOT_USER` / `MINIO_ROOT_PASSWORD` from `.env`. Copy wanted objects through the S3 API
into the new `storage_data` volume and verify their bytes and metadata before retiring the old
`alloya_minio_data` volume. The disk formats are not interchangeable; never mount that volume into
SeaweedFS. Existing local Helm volumes need the same copy-and-verify procedure.
After copying and verifying the objects, apply the new endpoint and reload Caddy's mounted configuration from the repository root:

```sh
docker compose up -d backend taskiq-worker && docker compose exec caddy caddy reload --config /etc/caddy/Caddyfile
```

Keep the old volume until browser playback and file access pass.

### Dependency management (uv)

The backend image downloads two speech models at fixed revisions and verifies their SHA-256 digests. Silero VAD detects speech and Smart Turn estimates when the caller has finished speaking. Their upstream licenses ship in the image at `/app/MODEL_NOTICES`. [Model sources and notices](MODEL_NOTICES)

Docker uses Python 3.14.10. The builder installs dependencies from `uv.lock`. The serving image omits pip, ensurepip and pre-commit/virtualenv tooling, and its runtime stage applies available Debian package updates. To review a fresh backend image locally, run from the repository root with Docker and Trivy installed:

```sh
docker build --pull --no-cache -t alloya-backend:local-audit backend && trivy image alloya-backend:local-audit
```

This lets you inspect the OS packages and runtime dependencies shipped in the image alongside the lockfile scan.

Sentry reports application errors. Its automatic Pydantic AI integration is disabled because tool validation exceptions can contain the rejected arguments even with AI content collection off. When upgrading croniter from 6.x to 7.x on an existing installation, compare saved campaign schedules first. For example, `59/15 * * * *` now matches only minute 59.

To install the locked backend dependencies from the repository root:

```sh
uv sync --project backend --locked --group dev
```

For an intentional dependency change, run `uv add PACKAGE` or `uv add --group dev PACKAGE` from `backend/`, substituting the package name. If you edit the manifest directly, run `uv lock` there. Review the manifest and lockfile together.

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

Browse the [local OpenAPI reference](http://localhost/docs). A signed-in person uses a JWT. A workspace API key can act on workspace resources according to its assigned role. Account identity operations such as password changes and `/api/users/me` require a personal session. [Identity and roles](../docs/platform.md#identity-and-consent)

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

The Russian deployment terminates SIP signalling and RTP audio on a public-IP VM running LiveKit Server and LiveKit SIP. The dispatcher and backend run in Kubernetes and reach the VM over the private network. A browser microphone call goes straight to `WS /api/playground/web-call`. “Playground” is the internal route name for the **Браузер** option in the assistant profile. [Browser call handler](src/api/playground.py) · [Media topology and provisioning](../deploy/livekit/README.md)

Run `make e2e-telephony` for the local LiveKit path with synthetic providers. To establish that a carrier actually delivers a call, verify the carrier leg and two-way audio on controlled lines.

**Exolve account** — order the **SIP trunk** product (exolve.ru/products/sip), *not* a registration-based SIP account (static-IP, bidirectional). Buy a DID via the **Numbering API**. Do **not** use the Voice API (their TTS/IVR scenarios — replaced by `call.py`). The trunk authorizes by **IP** — register the media VM's stable public SIP IP with Exolve (no SIP login/password; those belong to the registration-based SIP ID, which we don't use). Collect: Exolve SIP server address, its signaling IP(s)/CIDR, the DID. Codec: G.711 A-law (PCMA).

**Trunk ownership.** The VM provisioner creates the shared Exolve trunks. The in-cluster dispatcher reconciles their dispatch rule. Follow the media-edge runbook to [provision trunks](../deploy/livekit/README.md#provision-the-sip-trunks-automatic-idempotent) or [verify two-way audio after a port change](../deploy/livekit/README.md#private-rtc-port-cutover).

Outbound presents each tenant's own DID as caller-ID via the per-call `sip_number` — set the outbound trunk's `numbers` to `["*"]` so any owned DID works without per-DID trunk edits. Exolve honors a per-call caller-ID as long as it is a number in your Exolve application, so onboarding a DID we rent from Exolve is just `POST /phone-numbers/rental` (source `provider_rented`, no per-number trunk) — no trunk reconfiguration. A customer's own trunk comes in through `POST /phone-numbers/byoc/sip` and dials out on that number's own trunk (`process_call_task` refuses a `byoc_sip` number that has no `sip_provider_resource_id`); `POST /phone-numbers/byoc/forwarding` supplies a receiver for incoming calls. Existing external inbound bindings continue to route to their assigned assistants. New inbound numbers use rental or forwarding. After `v1/Buy` and on reclaim from the pool, `exolve_rental_manager.py:ExolveRentalManager._set_call_forwarding` sets [Exolve type 6 forwarding](https://exolve.ru/docs/ru/api-reference/numbering-api/call-forwarding/) for that DID. One target points to `LIVEKIT_SIP_STATIC_IP:5060`. Exolve derives the called DID from `number_code` and reports it as `did_name` in `v1/GetAttributes`. Deploying this code leaves active DID routes in place. When routing fails the number stays owned — nothing ever calls `v1/Delete` — and the monthly Exolve report reconciles it.

**Carrier-only edge (default)** — firewall UDP 5060 + the RTP range to Exolve's IPs only (cloud security group + the helm `livekit.networkPolicy.egressCidrs`); keep `allowed_addresses` set on the inbound trunk; don't expose livekit-server's 7880; prefer TLS signaling (5061) + SRTP if Exolve supports; rotate `livekitApiSecret` / `livekitWebhookSecret` for prod (not the dev defaults).

**Cutover audio checks.** Verify two-way audio, DTMF and interruption on a controlled line. Compare the time from the caller finishing a question to hearing the answer against the same call before cutover. The journal’s «Задержка» comes from backend turn events. Measuring one-way media transit requires timestamps at the sending and receiving ends. [Timing definitions](../docs/voice.md#measurement)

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
