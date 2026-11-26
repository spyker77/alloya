# Alloya

аллоя is a voice AI platform for Russian-speaking businesses. A caller can interrupt an answer, ask for a specialist or change the time of a callback. The business can replay the call and see what the assistant actually did.

I’m Evgeni Sautin, co-founder and CTO. I led engineering from the voice engine shared by browser and SIP calls to the production deployment on Russian infrastructure.

## Quick Start

Run a team handoff with Docker Compose and Make from the repository root.

```sh
make e2e-handoff
```

A simulated caller speaks to the first assistant, transfers to a specialist and goes quiet. The test checks that the backend loads the specialist’s instructions and records their check-in. Look for `e2e-handoff PASSED` in the terminal. It runs against a local LiveKit server with synthetic speech services. Docker downloads the images on first use. No account, phone number or API keys are required.

With [uv](https://docs.astral.sh/uv/) installed, `make simulate ARGS="--seeds 10 --legs web,telephony"` simulates browser and telephone conversations offline after dependency installation. On macOS, install the Xcode Command Line Tools for the native audio dependency.

## Inside a call

“Actually, don’t transfer me. What’s the address?” A caller can say this while a transfer is already underway. Each pending reply belongs to the assistant and caller turn that started it. When the correction arrives before the switch, the first assistant stays on the line and the caller’s new question is preserved. The same regression test exercises both the browser and telephone handlers. [Read the test](backend/tests/handlers/call_helpers/test_control_plane_team_parity.py) or [see the voice architecture and matched call results](docs/architecture.md#why-a-voice-cascade).

The dashboard below shows a seeded support call, including sample timing and cost. An owner can go from the summary to the transcript and recording.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="frontend/static/images/platform/call-detail-dark.webp">
  <img src="frontend/static/images/platform/call-detail-light.webp" width="760" alt="Sample support call in the Russian dashboard with the conversation transcript, summary, mood and audio recording">
</picture>

## Features

- **Multi-user auth** - Register/login with JWT, workspace invites
- **AI Assistants** - Configure prompts, voice, amplua, language, knowledge, teams, and tools
- **Knowledge base** - Assistants answer from their attached documents. [Follow a price and its conditions from upload to spoken answer](docs/architecture.md#how-a-price-list-becomes-a-spoken-answer).
- **Call management** - Outbound queue, history, transcripts with timestamps, recordings, cost tracking
- **Campaigns** - Outbound call campaigns with scheduling and batch dialing
- **Playground** - Talk to an assistant from an authenticated browser session
- **AI Analysis** - Automatic call summaries, sentiment analysis, mood curve (per-turn caller mood), and outcome classification
- **Self-learning** - When enabled, post-call review can update an assistant’s instructions for future calls. [How a lesson is checked and saved](docs/actions.md#learning-and-evidence).
- **CRM and tools** - Assistants can use a connected MCP server during a call. Webhooks deliver call events to external systems. Built-in CRM connectors, including Bitrix24, are in development.
- **MCP server** - Model Context Protocol endpoint at `/mcp` so external AI agents (Yandex AI Studio, Claude Desktop, Cursor, OpenClaw, Hermes) can place calls and read history, transcripts, recordings, and numbers; API-key auth (`X-API-Key` or Bearer), workspace-scoped
- **Live monitoring** - WebSocket stream of real-time call events (Valkey pub/sub for multi-instance)
- **Object Storage** - Recordings stored in managed S3-compatible object storage (SeaweedFS locally)
- **Dashboard UI** - SvelteKit frontend (single Russian locale today; i18n scaffolding lives in `frontend/src/lib/i18n/` for future locales) with keyboard, touch and accessibility checks
- **Kubernetes-native** - Graceful shutdown with connection draining (runs on Timeweb Managed Kubernetes in prod)

See the [contributor guide](CONTRIBUTING.md) for local development, the [telephony test guide](backend/tests/e2e/README.md) for more call scenarios, and the [architecture](docs/architecture.md) and [deployment](deploy/README.md) guides for the serving stack. Report vulnerabilities through the [security policy](SECURITY.md).

## Workspace Roles

Users are organized into **workspaces** with role-based access:

| Role       | Capabilities                                                 |
| ---------- | ------------------------------------------------------------ |
| **Owner**  | Manage the workspace and transfer ownership            |
| **Admin**  | Manage members, invites, API keys, assistants, phone numbers |
| **Member** | Work with assistants and calls within the workspace |
| **Viewer** | Read workspace resources, including the call journal |

- Users can belong to multiple workspaces.
- Invite links support optional expiration and usage limits.
- All resources (assistants, calls, API keys) are scoped to a workspace.

## Development dashboard

1. **Configure environment** — copy the template and fill real values:

   ```bash
   cp .env.example .env
   $EDITOR .env    # paste real keys: SELECTEL_API_KEY, YANDEX_API_KEY, YANDEX_FOLDER_ID and the app secrets
   ```

   `.env` is gitignored. Compose reads the development configuration from this file.
   Defaults in `.env.example` (database URL, storage endpoint, Redis URL) work
   unchanged for local dev.

2. **Start services:**

   ```bash
   make up-d
   make seed  # Optional: populate demo data
   ```

3. **Open:**
   - App: <http://localhost>
   - API docs: <http://localhost/docs>
   - Storage console: <http://localhost:9001> (`STORAGE_ACCESS_KEY` / `STORAGE_SECRET_KEY`)

**Local demo dashboard login:** `demo@alloya.ru` / `DemoPass0+` for a new account.
`make seed` uses `CONFIG.EMAIL_DEMO` and the account's first workspace, matching ordinary login.
It refuses production and preserves existing passwords and phone-number ownership. Manual harnesses
use the established demo login; their authentication helpers accept explicit credentials and workspace
selection when a check needs another workspace. Frontend scripts retain their existing credential
overrides. No separate QA account or QA credential environment variables are required.
Previously created QA accounts and their data are left intact.

The public demo owner (`CONFIG.EMAIL_DEMO`) is created with `DemoPass0+`; bootstrap never changes
an existing password. Change that known default manually through account settings or password reset
when securing the production demo account. Treat the bootstrap password as public. Rotate it on each hosted installation before inviting visitors.

Local/test S3 uses [SeaweedFS](https://github.com/seaweedfs/seaweedfs) in single-node mode, pinned by release
and multi-architecture digest in `compose.yml`, `compose.test.yml` and `helm/values.yaml`; update these
together. The storage service uses `STORAGE_ACCESS_KEY` / `STORAGE_SECRET_KEY` for S3 and console access.
It creates `STORAGE_BUCKET` at startup. Production keeps managed S3 (`storage.enabled=false` in Helm).

When upgrading an existing local MinIO setup, change `STORAGE_ENDPOINT` to `http://storage:9000` and
remove `MINIO_ROOT_USER` / `MINIO_ROOT_PASSWORD` from `.env`. Copy wanted objects through the S3 API
into the new `storage_data` volume and verify their bytes and metadata before retiring the old
`alloya_minio_data` volume. The disk formats are not interchangeable; never mount that volume into
SeaweedFS. Existing local Helm volumes need the same copy-and-verify procedure.
Recreate the backend and worker with the new endpoint, then reload Caddy with
`docker compose exec caddy caddy reload --config /etc/caddy/Caddyfile`; `compose up` alone does not
reload its mounted configuration. Keep the old volume until browser playback and file access pass.

## Testing calls locally

No ngrok or carrier webhooks needed for the day-to-day loop:

- **Web-call playground** (the daily AI-tuning loop) — the browser microphone connects to the backend over WebSocket. The call exercises live recognition, generation and synthesis without a carrier. See `backend/tests/manual/check_web_call.py`.
- **Real phone calls** — the LiveKit + Exolve media edge runs on a VM ([`deploy/livekit/`](./deploy/livekit/)), so a real-call go/no-go runs against that VM, not localhost (the browser path doesn't exercise SIP/RTP). See [`backend/README.md`](./backend/README.md) → "Telephony: LiveKit + Exolve".

## Production Deployment

Release images are built from a version tag and deployed to **Kubernetes** — Timeweb Managed Kubernetes via the Helm chart in `helm/` (Traefik ingress + cert-manager TLS); images in the Timeweb Container Registry; secrets via GitHub Actions Secrets (CI) or a gitignored local file (manual). See [`helm/README.md`](./helm/README.md) for setup, the deploy workflow, and CI notes.

**Versioning** — releases are semantic-version git tags (`vX.Y.Z`); the tag is both the release identity and the deployed image tag, and CI's build+deploy jobs are gated on it (`refs/tags/v*`).

**Cut a release**

1. Land the changes on `main` — CI runs lint and tests on code pushes to `main` and on pull requests. Documentation-only changes are skipped (see [`CONTRIBUTING.md`](./CONTRIBUTING.md)).
2. Tag and push (this is the release trigger):

   ```bash
   git checkout main && git pull
   git tag v1.2.3 && git push origin v1.2.3
   ```

3. Ship: the tag drives the CI build+deploy to **Kubernetes** (gated on `refs/tags/v*`), with the cluster + `prod` Environment secrets set up (see `helm/README.md`).

**Roll back**

- **Kubernetes** → `helm rollback` — `helm/README.md` has the commands and how to find the last-good version.
- **Across a DB migration**, roll *forward* with a fix instead: an image that predates an `alembic upgrade` runs old code against the new schema. Only roll back past a migration if you also revert it.

## Development

```bash
make            # Show all available commands
make up         # Start the dev stack
make down       # Stop the stack
make logs       # Tail backend logs
make seed       # Populate demo data
make all        # Run the local code gates
```

## Tech Stack

- **Backend:** FastAPI + SQLAlchemy 2.x (async) + PostgreSQL
- **Frontend:** SvelteKit 3 + Svelte 5 (runes) + TypeScript + Tailwind CSS v4
- **UI:** bits-ui v2, @lucide/svelte, svelte-sonner
- **AI Analysis:** PydanticAI agents using the selected text model for sentiment, mood curve, and outcome classification
- **Voice:** SpeechKit recognition → validated text generation → LiveTTS. See [provider selection and fallback](docs/voice.md#native-conversation-runtime).
- **Storage:** managed S3-compatible object storage for recordings + uploaded knowledge files (SeaweedFS locally)
- **Knowledge:** Yandex AI Studio vector stores, searched by the backend
- **Agent integration:** MCP server (Model Context Protocol) via the `mcp` SDK / FastMCP, mounted at `/mcp`
- **Messaging:** Valkey pub/sub for live updates
- **Auth:** JWT + Argon2
- **Deployment:** Timeweb Managed Kubernetes (Helm + Traefik ingress + cert-manager TLS); local dev via Docker Compose + Caddy

## Structure

```bash
backend/     FastAPI + SQLAlchemy + Yandex AI Studio
frontend/    SvelteKit + Tailwind
helm/        Kubernetes chart — prod deploy (see helm/README.md)
Caddyfile    Local-dev reverse proxy (Caddy)
deploy/      Out-of-cluster: LiveKit media edge (VM) + static placeholder site
```

## API

REST routes are under `/api/*`. Browse the local OpenAPI reference at `http://localhost/docs`.

Two credentials reach the API and they are **not** interchangeable. A JWT is a signed-in **person**;
an `X-API-Key` is a **workspace** service credential that names nobody — its role is granted
independently of whoever created it. So anything acting on a person — `/api/users/me` (read, update,
delete, export), consents, password change, session switching — requires the JWT and refuses a key
(`security/auth.py:reject_api_key`). Workspace resources stay open to both.

**Main endpoints:**

- Auth: `/api/auth/{register,login,refresh,logout,switch-workspace,password/*}`
- Users: `/api/users/me` (signed-in person only — not reachable with an API key)
- Workspace: `/api/workspace` (current workspace; members, invites, transfer, leave, legal-entity profile)
- Assistants: `/api/assistants`
- Calls: `/api/calls`, `/api/calls/dial`, `/api/calls/test` (test call via platform number)
- Campaigns: `/api/campaigns`
- Knowledge: `/api/knowledge` (manage documents and request index synchronization)
- Playground: `/api/playground`
- Phone Numbers: `/api/phone-numbers`
- API Keys: `/api/api-keys`
- Analytics: `/api/analytics`
- Partner: `/api/partner/stats` (referral program: tier, accrued commission, statements)
- Compliance: `/api/compliance/{export,erase}` (152-ФЗ data-subject requests)
- Integrations: `/api/integrations` (Integration Hub connections)
- Live: `WS /api/live/ws`
- Webhooks: `/api/webhook/*` (LiveKit / Exolve call events, payment provider, notification channel callbacks)

The **MCP server** (Model Context Protocol, for external AI agents) is mounted separately at `/mcp` — not under `/api`. Agents authenticate with a workspace API key, in `X-API-Key` as on the REST API or as a Bearer token (`Authorization: Bearer …`), and call self-documenting tools (`make_call`, `list_calls`, `get_call` — with optional transcript/recording — and `list_assistants`); the public setup page is at `/mcp` (frontend). See `src/mcp_server.py`.

Outbound destinations (dial, test calls, campaigns) are allowlisted to +7/+375
with premium ranges blocked (`src/security/destination_filter.py`); registration
screens disposable email domains (`src/security/disposable_email.py`). A new
account is usable immediately but must **confirm its email** before anything
that spends money — dialling, renting a number, paying (`security/auth.py:require_verified_email`,
enforced on the routes pinned in `tests/security/test_auth_verification_gate.py`, and on
MCP `make_call`). Changing the address re-arms the requirement. Referral
links land on `/referral?code=...` and attribute the new workspace to the partner.

## Architecture & business logic

Two load-bearing flows worth documenting since they evolve together: phone
numbers (how customers get a working number) and billing (how we charge for
calls and number rentals). Source-of-truth is the code; this is a map.

### Phone numbers — three sources, three customer profiles

Every `phone_numbers` row has a `source` (`PhoneNumberSourceEnum`) that
determines who's the legal subscriber, who pays whom, and which call
directions are supported.

| Source            | Legal subscriber           | Customer needs                  | Inbound | Outbound | Wallet fee |
| ----------------- | -------------------------- | ------------------------------- | ------- | -------- | ---------- |
| `byoc_sip`        | Customer                   | Outbound SIP trunk              | Legacy bindings only | ✅       | No         |
| `byoc_forwarding` | Customer's carrier         | Existing number + carrier `*21` | ✅      | ❌       | Yes        |
| `provider_rented` | Us (Exolve account holder) | Carrier DID — Exolve (RU)       | ✅      | ✅       | Yes        |

For incoming calls to an existing business number, forward it to an assigned receiver. For outgoing calls showing the business number, connect its authorized carrier trunk. The two work independently. Rent a platform number when a new number is needed.

**Lifecycle** (`PhoneNumberStatusEnum`): PROVISIONING → ACTIVE →
[SUSPENDED → ] POOLED or RELEASED, or PROVISIONING → FAILED. SUSPENDED is
billable rentals whose monthly debit failed; after a 30-day grace
(`PHONE_SUSPEND_GRACE_DAYS`) `release_expired_suspended_phones` returns a rented
DID to platform inventory (POOLED, re-claimable with no setup fee) and tombstones
everything else as RELEASED — the number stays on our Exolve account either way.

**Carrier model — Exolve (RU).** RU rented DIDs are provisioned via the Exolve
Numbering API and carried over our self-hosted LiveKit edge; each rented DID's
inbound is pointed at livekit-sip via Exolve `SetCallForwarding` at attach time.
BYOC-SIP trunks are recorded against the LiveKit edge (SIP trunks are configured
on the media VM), so the customer never sees a cloud provider. Exolve
(АО «МТТ») is the licensed RU operator under 126-ФЗ.
For a workspace dial, the service uses the selected eligible number or, when none is specified, the oldest eligible number. A forwarding receiver can only receive calls. The assistant’s platform test call uses the platform caller ID. See the [media edge guide](deploy/livekit/README.md) for routing and transport requirements.

### Billing — two-bucket model

Every workspace has one `Subscription` row with two independent buckets:

```bash
  Usage-cycle bundle (included_minutes) Wallet (credit_balance, minor units)
  Resets monthly on the billing anchor  Doesn't reset
  Pays for: call minutes only           Pays for: rentals, overflow minutes,
  Source: period grant/renewal                    anything variable
                                        Source: card top-up, wire transfer,
                                                SBP B2B QR
```

Both buckets are denominated in `Workspace.billing_currency` — RUB for the
RU deployment, BYN/KZT for BY/KZ when those launch. `Payment.currency` is
derived from the workspace at issuance, never hardcoded. The split between
bundle and wallet is the architecture: bundle minutes never debit for a
phone fee; the wallet never debits for in-bundle minutes. The pricing-page
promise of "X minutes included" stays honest under BYOC SIP (no extra fee)
and accurate under rental / BYOC FWD (where the wallet covers the recurring
receiver fee on top).

**One function** moves the wallet in either direction —
`services/ledger.apply_balance_delta`:

- Every move writes a signed `BalanceEntry`, so the wallet is independently
  re-derivable and the nightly reconciler can detect drift.
- A debit clamps at the available balance and records any shortfall; a live call
  is therefore settled without a balance race cutting it off mid-conversation.
- Reasons in `CAPPED_SPEND_REASONS` advance `Subscription.cycle_debit_minor`,
  the spend-cap odometer for the current monthly usage cycle. The same service
  rolls a stale cycle before reading or moving either value.
- The function flushes and locks the subscription row itself before computing
  the move, so stale ORM state or concurrent debits cannot lose an update.

**A credit and its consequences commit together.** Every site that raises
`credit_balance` — card top-up, wire-transfer reconciliation, plan-downgrade
proration, rental-attach compensation, provider fee-delta refunds — calls
`PhoneNumberService.revive_suspended_phones` before its own commit, while it
still holds the `Subscription` row lock. The revive is pure DB (fee debit,
`CostEvent`, status flip), so it shares the crediting transaction: a broker
outage or a dead worker cannot lose it, and a failed revive rolls the credit
back rather than leaving a funded workspace with dead numbers. The websocket
notification is the only post-commit step.

**Cancellation is not a saga.** Releasing a number is pure DB — rented DIDs
go back to the reuse pool and forwarding receivers become RELEASED
tombstones, with no carrier API call, because numbers are never deleted at
the carrier (the platform absorbs the small rolling fee and truly stale
inventory is reconciled manually via the Exolve dashboard). So all three
cancel paths — cancel-at-period-end, wire auto-cancel after retries, full
plan refund — release inside the transaction that writes
`status = CANCELLED`.

**Two crons repair, and still shout.** `revive_funded_suspended_phones_task` and
`release_unreleased_cancelled_phones_task` scan for the state pairs the above
transactions are supposed to make impossible (funded wallet + SUSPENDED phone;
CANCELLED subscription + live rented phone). They used to only log, on the
principle that a hit is a transactional bug rather than a state to sweep — but
both pairs were reachable in practice (a renewal refund restored the wallet and
left the phone suspended until it was pooled 30 days later), and a log nobody
reads costs the customer their number. They now perform the repair AND keep the
error log with the offending workspace ids, so the underlying bug stays visible
instead of being silently absorbed. Reconcilers that talk to an external party —
`reconcile_pending_payments`, `reconcile_wire_invoices`,
`reconcile_provisioning_phones` — were always repairers, because you cannot share
a transaction with a PSP or a carrier.

**Catalog cache lives in Valkey** — shared across all FastAPI workers in a
k8s deployment. Without this, autoscaling out from 1 → N workers triggers
N upstream carrier catalog calls on every worker's first cold catalog fetch.
With it, the first hit warms the cache for all replicas. 1h TTL.

**Multi-worker correctness:** all wallet mutations and SUSPENDED revivals
serialise through row-level `SELECT ... FOR UPDATE` locks on the relevant
`Subscription` and `PhoneNumber` rows. Two concurrent top-ups racing the
same suspended phone won't double-debit because they wait on the same
subscription row lock; the second one sees no SUSPENDED rows after the
first commits and is a no-op.

**Subscription lifecycle**: TRIALING → ACTIVE → [PAST_DUE → ] CANCELLED —
but never one-way: PAST_DUE and CANCELLED both recover to ACTIVE through a
fresh checkout, and the legal moves are declared in
`services/subscription_state.py:ALLOWED_TRANSITIONS`, which is the only place
a status is written.
Trial customers can use bundle minutes but **cannot** rent phones (no
balance commitment without a paid sub). Cancellation immediately releases
billable rented numbers (PROVIDER_RENTED + BYOC_FORWARDING); BYOC SIP is
untouched (customer's own carrier owns those).

**Pass-through pricing**: rentals and forwarding receivers are charged at
the carrier's wholesale rate (Exolve for RU rentals), **no markup**. The
platform fee is what we make money on; the
number is a pass-through enabler.

**B2B payment rails — three of them, automated end-to-end:**

1. **Wire transfer (`/request-invoice`)** — for legal entities that prefer
   traditional B2B accounting. Customer fills `LegalEntityProfile` (polymorphic
   tax ID — `tax_id` + `tax_id_kind` covers INN_RU_LLC/IP, UNP_BY, BIN_KZ,
   IIN_KZ) → backend calls the configured wire bank's API to issue a PDF
   invoice → customer wires from their РС → bank webhook fires → Payment
   marked SUCCEEDED → wallet credited via `on_wallet_credited`. The
   `reconcile_wire_invoices` cron polls bank `/info` endpoints to catch
   missed webhooks (T-Bank's `InvoicePaidEvent` only fires on PAID; EXPIRED
   states surface via polling only).

2. **SBP B2B QR (`/request-sbp-payment`)** — instant-rail sibling for the
   same legal-entity workspace. Backend generates a one-time NSPK deeplink
   via the wire bank's SBP API → frontend renders the QR → customer scans
   in their corporate banking app → SBP webhook fires within seconds →
   wallet credited. No `LegalEntityProfile` required — the payer's bank
   knows their company at confirm time. UX win: T+seconds instead of
   T+days for wire.

3. **Card checkout (`/checkout`)** — CloudPayments (RU) / bePaid (BY) for
   smaller customers and individual proprietors. Tokenised for auto-reload.

**Dual-bank failover for wire rails.** `CONFIG.PRIMARY_WIRE_PROVIDER`
(env var, defaults to `TOCHKA_BUSINESS`; `TBANK_BUSINESS` is the failover)
picks which bank new invoices are issued through. When one bank suspends or its API breaks
operationally, ops flips the env, redeploys, and new invoices go through
the other. In-flight PENDING invoices keep being reconciled against the
bank they were issued from — `Payment.payment_provider` is per-row, so a
mid-failover flip doesn't orphan them. Per-rail debounce on
`LegalEntityProfile.invoiced_via` prevents the 1h re-issue debounce from
short-circuiting a legitimate fallback re-issue. See
`legal/wire-provider-failover-runbook.md` for the operational procedure.

### Open questions / not yet built

- **No low-runway warning** before phone-number suspension. Surprise
  suspensions are bad UX — should warn 3 days before next renewal when
  projected runway < a few days
- **No "test forwarding configured" feature** for BYOC FWD — customer
  follows the carrier `**21*<receiver>#` dial code and trusts it
- **Outbound caller-ID for BYOC FWD** is a hard regulatory problem
  (caller-ID rewrite to a customer-owned number we don't subscribe to).
  Receptionist-only is intentional v1 scope
- **No reseller / child-account path** for enterprise customers who want
  their own carrier subscriber relationship. The Protocol pattern in
  `services/numbers.py` would absorb it without architectural changes

### Region cells — single codebase, per-region deployment

RU is the current deployment. The regional design keeps storage, provider accounts, billing and legal identity separate. Before launching another region, verify its actual infrastructure, provider agreements and data flows. See the [regional billing model](backend/BILLING.md) and [data-processing inventory](COMPLIANCE.md).

The backend reads settings from its environment. Build the frontend for its public origin using `PUBLIC_BASE_URL`. SvelteKit uses that origin for prerendered URLs and runtime origin checks. Review the regional identity and legal copy as part of that build. See the [frontend guide](frontend/README.md).

**Tax-ID polymorphism**: `LegalEntityProfile.tax_id` + `tax_id_kind`
(INN_RU_LLC/IP, UNP_BY, BIN_KZ, IIN_KZ) — never add a country-specific
column. New country = one new `TaxIdKindEnum` value + a validator branch
in `LegalEntityProfileUpsertRequest`.

Payments carry their currency. Billing messages use `utils/currency.py:format_amount` to render minor units in that currency.

**AI prompts** (`schemas/role_config.py`) are neutral on local law — the
sales/reminder agents reference "местное законодательство о персональных
данных", not 152-ФЗ specifically, so a BY deployment doesn't lecture
Belarusian users about a Russian statute.

**i18n** stays deliberately framework-free — Paraglide was removed for DX
reasons. UI strings live in `frontend/src/lib/i18n/messages-{shared,dashboard,website,legal}.ts` as plain
TypeScript functions. See the [i18n guide](frontend/src/lib/i18n/README.md#adding-a-second-locale) for the proposed second-locale workflow.

#### What NOT to do during future development

| Anti-pattern | Why it bites | Use instead |
| --- | --- | --- |
| `"alloya.ru"` in code | Would misroute on BY/KZ images | `CONFIG.PUBLIC_BASE_URL` and the frontend’s configured public origin |
| `"ООО «Аллоя»"` in an email template | Same | `{{ entity_name }}` (Jinja global, set in `services/email.py`) |
| `currency=CurrencyEnum.RUB` in a Payment row | A workspace may use another currency | Capture the workspace currency when creating the payment |
| New `LegalEntityProfile.${country}_tax_field` column | TIN polymorphism is already solved | Add a `TaxIdKindEnum` value + validator |
| Reference to "152-ФЗ" / specific RU law in runtime code | Wrong jurisdiction for BY/KZ users | Use "местное законодательство" or i18n-localized copy |
| Adding a hardcoded mailbox like `"compliance@alloya.ru"` | DMARC + per-region SMTP varies | Add `EMAIL_COMPLIANCE_OVERRIDE` config field + `_mailbox()` derivation |
| Bringing back Paraglide / i18next / another i18n framework | Was removed deliberately to cut CI/CD ceremony | Clone the messages file per locale + Vite alias |

#### Per-region deployment artifacts

- **Same backend source** with regional configuration. Build the frontend for each public origin.
- **Per-region Helm values** (`values-prod.yaml` today is RU; future
  `values-by.yaml` / `values-kz.yaml` swap the env + secrets + ingress host
  - image tag — no chart-template changes)
- **Per-region Postgres** (separate instance per cluster, satisfies data
  residency; Alembic migrations apply uniformly)
- **Per-region observability** — logs/traces stay in-country (operational,
  not yet wired with OTel region tags)
- **Per-region legal entity** with its own bank account, API credentials,
  webhook URLs, and translated legal documents

When in doubt: assume two of your readers are running this image in
Almaty and Minsk under different legal entities, watching for Cyrillic
billing copy that doesn't quote the wrong country's tax code.

### Modular monolith, not microservices — and why

Phone management and billing share strong invariants — the wallet debit and
the phone state flip have to land atomically (see `revive_suspended_phones`,
`process_phone_renewal_task`, the rental-attach saga). Splitting them into
separate services would convert these single-transaction operations into
distributed sagas with their own reconcile crons, paid in network hops and
eventual consistency, with no offsetting benefit at this team size:

- Single deployment, single team — no independent release cadence to gain
- Both domains are IO-bound on the same Postgres — no per-workload scaling win
- The k8s autoscaler already replicates the monolith horizontally
- The Protocol seams (`RentablePhoneNumberManager`, `TelephonyProvider`,
  `TelephonyWebhookAdapter`) already give us swappable implementations and
  clean domain boundaries without cross-network coupling

The saga-and-reconcile pattern we DO use (`reconcile_*_task` crons) is
reserved for boundaries we don't own — Exolve, taskiq broker delivery,
payment provider webhooks. Inside the system, atomic DB transactions stay
atomic.

When to revisit: a bounded context with truly disjoint data and a real
independent-deploy or independent-scale need. Most likely candidate is the
live call orchestration layer (LiveKit media bridge and the native conversation session) — stateful, scales differently, fails independently. Phone management
and billing stay together regardless.

## License

Copyright 2026 Evgeni Sautin. The original аллоя source code and technical documentation are available under the [Apache License 2.0](LICENSE.md). This grant covers those original works in the published Git history. Third-party components retain their own licenses. Model weights, recordings, brand artwork and commercial presentations are outside this grant.
