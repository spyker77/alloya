# AGENTS.md — working guide

alloya is a Russian voice-AI SaaS for SMBs. Founder-led and bootstrapped: favor coherent shared mechanisms, concise native Russian copy and fast, risk-based verification. Production caller audio and personal data stay in RU.

## Start here

1. Inspect `git status` and current symbols before trusting a review, ticket or matrix. Preserve staged/unstaged work; do not stage, reset or overwrite another contributor's changes.
2. Read the complete relevant sections below before changing that area, following cross-boundary links. For behavior use the [matrix navigation](backend/tests/BEHAVIOUR_MATRIX.md#navigation), affected full ID rows, current notes/status and related journeys. Follow dated evidence links when needed; do not preload unrelated references or checkpoint archives. This guide holds working rules; references retain contracts and rationale.
3. Enumerate affected states, event orderings, callers and persistence boundaries. Fix the concept through its existing owner, not one failing instance.
4. Name the next causal hypothesis, its falsifying observation and the smallest check that changes the implementation decision before editing or spending. Follow the [diagnosis loop](docs/quality.md#diagnosis-before-live-qualification); repeated failed approaches need new evidence, not another wording variant. Production deployment and destructive provider operations require explicit authorization.
5. Keep this guide compact. Detailed contracts belong in references, scenarios in matrices and run results in ignored output artifacts.

| Work | Read first |
| --- | --- |
| Voice, teams, ASR, playback | Relevant [voice contracts](docs/voice.md) and [behavior matrix](backend/tests/BEHAVIOUR_MATRIX.md) rows |
| Tools, MCP, knowledge, learning | Relevant [action/evidence contracts](docs/actions.md) and behavior-matrix rows |
| Identity, infrastructure, storage, jobs | Relevant [platform contracts](docs/platform.md) |
| Money, numbers, partners | [BILLING.md](backend/BILLING.md), [money matrix](backend/tests/MONEY_MATRIX.md), [financial mutation owners](docs/platform.md#financial-and-dial-mutations) |
| UI, copy, components | [Conventions](docs/conventions.md), existing components/kitchen sink, [frontend guide](frontend/README.md) |
| Fixtures, harnesses, quality claims | [Quality procedure](docs/quality.md), [E2E guide](backend/tests/e2e/README.md), [first voice check and harness selection](backend/tests/manual/README.md#run-a-first-voice-check) |
| Reconsidering product/provider choices | Relevant [settled decision](docs/decisions.md), [provider facts](backend/tests/manual/PROVIDER_FACTS.md) |
| Deployment, personal data | [Deployment](deploy/README.md), [compliance](COMPLIANCE.md), relevant legal runbook |

## Code and copy

- No private module/class/function docstrings or explanatory code comments. Descriptions belong only on public FastAPI/MCP/agent tools and schema fields. Keep machine-read directives and standard Alembic revision headers, which supply migration history metadata.
- Flat ORM models; no helper property between fields. Derived domain behavior belongs in its owning service/read helper.
- No keyword-only `*` parameters. Domain behavior/mode arguments are required; no stringly/callable defaults hiding behavior. Framework transport defaults are different.
- Module constants are public `UPPER_CASE`. Bounded domain states use enums; omissions in mappings/matches must fail loudly.
- Raise typed exception instances (`Error()`). Successful service results describe outcomes; provider results may model wire outcomes. Map identical exception/status/copy once in `setup_exception_handlers`; keep route-specific translations local.
- API errors are Russian sentence case, punctuation between sentences but none at the end. No internal route/method or raw provider exception in customer copy. Service codes stay snake_case.
- Follow existing logging conventions; no verbose hot-path frame/rung diagnostics.
- Docs cite `file.py:symbol`, not line numbers. Refresh claims made false by the change. Historical evidence is not a current guarantee.
- Store/compare aware UTC; convert human time at the edge with explicit `tz`. Business windows use local time; spoken/picked naive times use `parse_local_future_iso`.
- Enum columns use VARCHAR. Adding values needs no data migration; removing values requires reconciling rows. New values are a rollback compatibility boundary.
- Expected duplicate inserts use `ON CONFLICT DO NOTHING`, not a caught exception that rolls back unrelated work.
- A lock does not refresh ORM state: use `lock_and_refresh`, flushing intended changes first. Recheck with independent sessions; do not hold transactions over provider I/O.

## Architectural boundaries

- Two media handlers, one native conversation contract: `ControlPlaneMixin` owns shared caller-visible behavior; legs supply transport mechanics. `CascadeSession` owns STT, validated generation and LiveTTS; no serving STS adapter or engine toggle.
- A team handoff changes authority. Bind responses to their originating assistant generation and caller turn. Stale work cannot speak, execute tools or steer a replacement session. Dispatched writes finish under captured permissions. Delivery authority is separate from received usage and already-heard transcript history.
- Team configuration/cloning uses existing assistant/team services. Preserve NULL versus empty connection allowlists, commit staged copies once, then enqueue indexing. Team/assistant mutations need consistent lock ordering.
- Manual endpointing is shipped policy. Missing EOU model fails boot; missing media-leg caller-voice capability fails closed. Both pure, clock-injected turn engines return intents.
- Carrier echo and echo-free browser input are different capabilities. Never cut injected carrier speech on raw onset. Preserve provisional caller audio through transcript-based echo reconciliation. Every audio path feeds the audible clock.
- Native generation selects speech/control/wait; teams additionally use the roster-bound selector. Existing action owners execute built-ins; the shared dispatcher owns scoped integration/MCP tools. Retrieval is prepared as evidence, never execution authority.
- Exactly two action-tool sources: integrations and customer MCP. Classify every tool read/write and destructive/non-destructive; unknown MCP annotations mean write. Narrated writes never execute.
- Dispatch reserves the per-call write ledger before vendor I/O, replays identical attempts and caps writes. Tool work never blocks the receive loop; teardown drains dispatched writes.
- Retain P1–P5: latest settled values, irreversible-write read-back, filler then firm confirmation, one plane-owned confirmation, classifier-driven settlement.
- Normalize KB content at ingest; retain original bytes. Retrieval has a provenance boundary: never inline a KB into the persistent prompt. Reuse bounded current-origin prefetch; no parallel answer/rescue pipeline.
- Buffered injected speech retries own complete utterances; failed partial bytes never reach playback. Native LiveTTS requires validated conversational authority: QUESTION/STAY and actionless OTHER/STAY units may stream early, including with an external catalog; only QUESTION may accompany a callback proposal or precede its pending notice. Action/control/tool/ending authority still waits for full validation.
- Learning stores server-selected structured evidence and reconciles input claims. Recheck ownership, enablement, duplicates and automatic cap under the assistant lock; rebuild the prompt in the same transaction. No customer approval queue. Redis leases avoid redundant inference, not concurrent writes.
- Workspace API keys are not people: identity routes take `JwtUser`. Roles use the rank ladder. Verification gates new spending, not existing service.
- Live calls have owned active `CallSession` rows; only the media-serving backend drains them. In-cluster media URLs must not be rebuilt from public `DOMAIN`.
- Browser sockets accept before meaningful close codes; connected means the authenticated server frame, not `onopen`. Receive explicitly rather than swallowing disconnects in an iterator.
- Outbound webhooks project `EVENT_SPECS` over current state with natural-key dedupe, signed delivery and guarded transport; no ordering promise. Webhooks never register tools.
- Retention follows object namespaces; KB deletion fails closed. Never apply recording expiration to a shared bucket.
- Treat external URLs, MCP names/schemas/results and model input claims as untrusted. Use existing safe transports, bounds and evidence reconcilers, not prompt-only safety.

## Domain mutation owners

| Domain | Existing owner |
| --- | --- |
| Wallet and spend-cap debit | `services/ledger.py:apply_balance_delta` |
| Paid boundaries | `services/subscription_period.py` |
| Usage cycles, rebasing, late-call history | `services/usage_cycle.py`, `services/call_billing.py` |
| Subscription status, dunning, entitlement holds | `services/subscription_state.py` |
| Immutable commercial terms | `services/plan_catalog.py` |
| Scheduled tariff selection | `services/subscription_schedule.py` |
| Pending payment lifetime | `services/payment_lifetime.py` |
| Rental clock, number state | `services/rental_period.py`, `services/phone_number_state.py` |
| Partner tier/protection clock | `services/partner_tier.py` |
| Integration connection state | `services/integration_state.py` |
| Dial enqueue, claim, terminalization | `services/dial.py`, `services/call_state.py` |

Financial locks follow Workspace → Subscription/Payment, then PhoneNumber; archived settlement takes FinancialArchive before Payment. Payments pin their own terms; calls atomically capture theirs with billable start at locked financial admission, excluding lock wait. Paid/usage anchors are independent. Early renewal is not a new usage bundle; tariff transitions reconcile allowance without resetting spend or minting credit. Unknown costs are not zero. Keep currency/provider/rail explicit for independent RU/BY/KZ operation.

## UI and brand

- Reuse shared primitives, navigation data and design tokens. Update the kitchen sink when primitives change.
- 44px touch floor uses `pointer-coarse:`, not screen width. Tables/cards switch together at `md`; container-query columns/spans/gaps use the same measurement.
- Copy feedback is on the button; only failures toast. `RowActions` owns universal row verbs. Destructive controls are calm at rest, red on intent and solid red only at confirmation.
- Comparable headers use `SortableTableHead`; expose sort/current-page state. Controls need accessible names and visible keyboard focus.
- Motion uses shared fast/slow/entrance tokens, named properties and reduced-motion handling.
- UI vocabulary: «ассистент», «специалист» for another assistant, «человек» for human takeover, «расшифровка», «тариф», «почта», lowercase «аллоя»/«вы». Positioning uses «ИИ-сотрудник». Model-facing human target is «оператор»; in telephony UI it means the carrier.
- Prices use `formatPriceMinor`/`formatPriceMajor`; ledger amounts use `formatCostMinor`. Lists use `callCounterparty`, not our inbound number.
- Remove repeated facts and obsolete controls. Keep copy idiomatic and truthful to backend behavior.

## Verification and handoff

1. Before adding or changing tests, name the protected contract, credible failing regression, gap in existing proof and any test-only production seam; use the [test-value gate](docs/quality.md#test-value-gate-and-bounded-audits). Update the relevant matrix before expanding tests. Prefer the behavioral middle: real services/DB, dual-handler `ParityLeg`, fake providers at the external seam.
2. Construct handlers through `tests/handlers/_factories.py`. A test module is `tests/<src path>/test_<module>[_<facet>].py`; only repo-wide guards and script tests sit at the `tests/` root, and `billing/`, `e2e/` and `manual/` are the concern suites. Fixtures live only in `tests/conftest.py` (Docker suite: `tests/e2e/conftest.py`); setup one module needs is a private function there, a helper several modules share is a `_*.py` module. Never import another test module, reuse a fixture name or add unrelated root-autouse work; `tests/test_suite_layout.py` enforces the layout (frontend: `frontend/tests/suite-layout.test.ts`).
3. Assert persisted rows, caller-heard results and wire outcomes—not just flags, instruction strings or mock calls. Use provider-shaped IDs and real ORM objects where identity/lazy-loading matters.
4. Races need both arrival orders and independent sessions. Prove fixtures reach the intended branch. Scorers need failing controls at the scenario entry point.
5. Prove guards red on the defect, then green. Keep exhaustive sweeps inside tests instead of multiplying tens of thousands of collected items.
   For batch/job changes, compare query and commit growth across batch boundaries, narrow projections and lock hold time with independent sessions. Retain a scaling guard when a credible per-row regression exists; benchmark latency separately, not with machine-dependent CI deadlines.
6. Ordinary pytest/migrations run only against isolated test infrastructure, never seeded dev/production. Do not edit shared env files or purge another run's stack. Coordinate one Docker test stack at a time. Freeze source throughout each gate; use an immutable snapshot when parallel edits continue.
7. From repo root, log `make backend-fix` → `make backend-lint` → `make backend-test`. Focused Ruff checks use the same root and explicit `--config backend/pyproject.toml`; implicit discovery can change import grouping. For frontend changes run generation, lint, check, tests and build. Inspect ERROR as well as FAILED; a filtered coverage failure is not a passed full gate.
8. Verify clean-checkout prerequisites. `make all` covers local code gates; GitHub also checks Helm/security. Do not claim a remote workflow ran unless it did.
9. Cross-cutting voice changes require `make e2e-matrix`. Iterate with focused checks; after selecting the final prompt/control candidate restart the dev backend, then `make vitals` (Gemini Live caller by default). Paid harnesses require spending authority. Fake-stack, live browser-provider and physical PSTN evidence are distinct.
   Turn-taking, reply-debt and provider-lifecycle changes also run `make simulate` (seeded simulated calls on both legs, no spend); a failing seed replays exactly and its tape lands in `backend/output/simulation`. Production anomalies reach the suite through `make scan-tapes` → `make tape-fixture` (docs/quality.md, "Production tapes feed the suite").
10. UI verification enumerates empty/off/loading/error/stress and interacting states; inspect 390/768/1440, light/dark, keyboard and accessible labels. Use the configured Vite development server for iteration and a freshly rebuilt same-origin Compose frontend for authentication, payment return and media/CSP journeys. Prove fixture data reached the DOM. Emulated widths are not physical-device lifecycle testing.
11. Independent adversarial review is required for shared/live-call changes. Review fixes get the same affected gates. End with verified results, remaining risks, source identity and environment/stack hygiene.

## Decisions to retain

- No slow E2E or paid/model evaluation in CI, per-PR or scheduled. Run locally by regression risk; no Make target for every manual probe.
- No custom HTTP functions, KB website scraping, persistent KB prompt injection, learning approval queue or speculative orchestration framework.
- No persisted PSTN `test_mode`. Only browser playground has ephemeral tool-safety test behavior; PSTN calls are live.
- Native cascade is the selected runtime; STS remains a Git evaluation baseline. Model/policy changes require matched full-handler measurements and provider evidence; runtime retirement is not release clearance.
- No provider number deletes; the pool is terminal and provider cleanup is manual.
- A narrow fix is not permission to reverse product decisions.
