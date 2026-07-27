# AGENTS.md — working guide for AI agents (and humans)

alloya is a Russian voice-AI SaaS: businesses get AI phone "employees" that answer and place calls in Russian on Yandex realtime speech-to-speech. Founder-led, ships fast; **152-ФЗ (RU data residency) is a hard constraint**. This file is the **shared, versioned** convention + architecture guide — the stable subset every AI tool and teammate should follow. Deeper, session-by-session working notes live in the maintainer's private assistant memory; keep those out of here.

## Architecture you must not break

- **Off-band control plane.** The Yandex realtime model gets **NO action tools** — it can't be trusted to call tools or be steered (forced `tool_choice` + `response.create` are ignored; `input_audio_buffer.clear` kills the session). So: the model just converses; a deterministic plane classifies `stay / route / end / escalate` + confirmed side-actions (`backend/src/ai/agents/control_agent.py` → `ai/control.py:decide_action`), and the executors run off-band in `handlers/call_helpers/control_plane.py`. This is a deliberate **compensation layer with a revisit trigger**, not a quirk — if realtime tool-calling becomes reliable, some can move back on-model (KB search-decision first).
- **Action behavioral contract (P1–P5)** — documented in the `ControlPlaneMixin` docstring, obeyed by every off-band write: **P1** commit-on-settle (hold the latest value, never the first mention); **P2** read-back before irreversible writes; **P3** filler-ack then firm confirm (no silent gap); **P4** one confirmation, spoken by the plane (the model must not also claim it did it); **P5** settle keys off the classifier, not a timer.
- **Dual handlers, one contract.** `handlers/call.py` (telephony) and `handlers/web_call.py` (browser) share `ControlPlaneMixin`. **Both realtime handlers run in the FastAPI backend process** (the WS routes live in `api/playground.py`); the taskiq worker's `process_call_task` only *originates* the outbound dial and returns (`tasks/call.py` → `_initiate_livekit_call`), after which the telephony media connects back to the backend (LiveKit room / webhook). So `ShutdownManager` (backend lifespan) shares a process with all of a pod's live calls — the real shutdown risk is a global `Call.status==PROCESSING` query draining *other pods'* calls under `replicaCount>1`, not a cross-process split. Provider differences (Yandex vs OpenAI realtime) go through the `RealtimeProvider` Protocol (`realtime_provider.py`) — an abstraction, **not** divergence to "fix".
- **Voice = biometric PII → stays in RU.** No OpenAI/ElevenLabs in the **prod caller path**. They're fine for *offline* test tooling on synthetic audio (see `tests/manual/probe_realtime_caller.py`).
- **Billing = subscription (a recurring fee unlocking included minutes) ≠ `credit_balance` (a separate prepaid wallet for overage + phone rentals).** These two are constantly confused; the full model, state machine, and known gotchas live in **[BILLING.md](backend/BILLING.md)** — read it before touching `services/billing.py`, `payment.py`, or `subscription_renewal.py`. The spend cap is a **total-period-spend** ceiling (rentals count), enforced as a single boundary override in `resolve_entitlement`, not per-branch.

## Conventions (house style — non-negotiable)

- Module-level constants are **PUBLIC**: name them `UPPER`, never `_UPPER`.
- **No** keyword-only `*` params; **no** stringly/callable default args — explicit + unambiguous.
- **No** module docstrings, **no** prose comment blocks — terse one-liners only when the *why* is non-obvious.
- Enums are stored **VARCHAR** (`native_enum=False`) → adding/renaming/removing a VALUE needs **no migration** (a new column does).
- **No provider Deletes** anywhere (the number pool is terminal; cleanup is manual).
- **Prefer depth over patches:** a sentinel / magic-string / `if leg == X` on a *shared* path means go deeper (extract the primitive) or name the structural fix + when — don't silently ship the patch.
- Always verify current library/API versions and read the per-method docs verbatim before coding against them — don't trust training data.
- **Frontend module placement** — components go in `lib/components/ui/` (reusable) or `lib/components/<feature>/`; pure stateless helpers in `lib/utils/*.ts`. For the one ambiguous case, a **`.svelte.ts` rune module**: a *global* reactive singleton → `lib/stores/` (`theme`, `auth`); a *per-consumer* reactive behavior → `lib/utils/` (`resource`, `amplitude-meter`, `title-flourish`). Import `.svelte.ts` modules directly (`$lib/utils/x.svelte`), never via the `utils/index.ts` barrel.

## Time & timezones

Storage is **already UTC everywhere** (every datetime column is `timestamptz`; all writes are `utcnow()`/aware). Keep it that way, and touch local time **only at the edges, with an explicit `tz`**:

- **Store / compute / compare** in aware UTC — `utcnow()`, `timestamptz`; never assign `current_business_time()` (local) to a column.
- **Ingest of human time** (spoken callback, picked schedule): convert local→UTC at the edge. A **naive** ISO from a human means **local**, not UTC — use `parse_local_future_iso(value, tz)`, never `from_iso`'s naive→UTC default. Reject naive input on API schemas with `AwareDatetime` (a naive value's offset is process-dependent under asyncpg).
- **Business windows** (calling-hours, recurring cron, business-month): evaluate on the **local** clock — `is_within_calling_hours(hours, tz)`, `cron_matches_now(cron, current_business_time())`.
- **Display**: localize UTC→local only at the edge (`astimezone` server-side; browser tz client-side); for SQL day/hour buckets use `... AT TIME ZONE '<zone>'` — do **not** pin the DB session tz.
- `from_iso`'s naive→UTC is correct **only** for genuine machine-UTC ISO (fx cache, MCP `AwareDatetime` round-trips).

Every edge fn takes `tz` explicitly (today `CONFIG.TIMEZONE`) so a future per-workspace/per-caller timezone is a parameter change, not a rewrite.

## Run / test / lint

- Lint + format: **`make backend-fix`** then **`make backend-lint`**, from the repo **root** — `cd backend && ruff …` diverges on isort and CI rejects it.
- Tests: **`make backend-test`** (full suite in the compose stack; coverage `fail-under = 80`). "Suite green" ≠ CI green — also run the check-form lint and read the coverage report.
- Manual harness scripts (`backend/tests/manual/*`) are **not** collected by pytest. Run them from the app container (`docker compose exec -T backend python -m tests.manual.<name>`) or from the host with `DATABASE_URL=postgresql+asyncpg://postgres:postgres@localhost:5432/alloya` — the app default is the docker hostname `db:5432`, unresolvable from the host.

## Testing strategy

Shape is a **diamond**, on purpose: a small unit base (`utils`, `schemas`, pure helpers), a **thick behavioral middle** (`handlers` `ParityLeg` harness + `services` with a real DB + `integrations` with fake servers — heavily parametrized), and a **thin e2e top** (`tests/e2e`, `fake_yandex` replay). The real "business flow" tops out at a **non-deterministic real model, which can never be a CI gate** (quality is validated by hand — no CI cron hits a real model). So the deepest CI-testable flow is the deterministic machinery with the model/TTS faked *at the seam* — the parity harness. Two rules: **(1)** test at the fake-model seam for behavioral coverage; **(2)** don't over-mock — assert behavior against real services, not mock call-choreography ("mock-the-unit" tests go green while missing real breakage).

## Settled decisions — DO NOT re-propose

The point of this section: stop re-litigating decisions that were already made and rejected. *(Being finalized from a standing adversarial audit of the architecture claims — treat entries below as verified; more will be added from the audit ledger.)*

- The **stateful cross-turn settle-gate / hangup-flush was built then removed** as unsound. `pending_actions` is kept only as a prompt scratchpad (the model's confirmed-vs-unconfirmed split); the plane commits only `actions`. Don't resurrect the stateful cross-turn version — the read-back/settle is the prompt-driven P1/P2, not code state.
- The `RealtimeProvider` port, the dual-handler split, and the barge-in/dead-turn/idle/reconnect compensation are **deliberate**, not divergence or over-engineering — don't propose collapsing them.
- Enum changes and integration-value additions need no migration (see conventions) — don't propose one.
