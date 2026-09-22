# Quality and verification reference

This is the current procedure. [AGENTS.md](../AGENTS.md) is the compact checklist; [architecture](architecture.md) routes domain contracts. Dated checkpoints are [historical evidence](#checkpoint-log), not additional instructions or current release clearance.

## Run / test / lint

Run from the repository root and retain the complete verdict, including ERROR and coverage:

| Scope | Gates |
| --- | --- |
| Backend code | `make backend-fix` → `make backend-lint` → `make backend-test` |
| Frontend | `make frontend-ci` for a clean install; `make frontend-generate`, `make frontend-lint`, `make frontend-check`, `make frontend-test`, `make frontend-build` |
| API contract | `make generate-api`, `make frontend-generate`, then `make check-api` and affected frontend gates |
| Cross-cutting voice/media | `make e2e-matrix`; focused targets for isolated iteration |
| Prompt/control behavior | Restart the development backend, then `make vitals`; additional matched live cases by risk |
| Documentation only | Citation/matrix checker, local links/anchors, preserved scenario IDs and evidence; no paid or full runtime gate solely for prose |

`make all` runs local lint/test/frontend-build gates. GitHub additionally checks Helm and security; inspect the current workflow before claiming parity. A local pass does not mean a remote workflow ran. Backend lint owns its guard list in the Makefile; do not duplicate a versioned count here.

For focused Ruff use the repository root and `--config backend/pyproject.toml`. A filtered `PYTEST_ARGS` run may pass its selected tests but fail full-suite coverage; report both, never call that a passed full gate. Inspect prerequisites from a clean checkout, not only generated files left locally.

E2E and paid/model evaluation remain local and risk-based, never scheduled, per-PR or CI gates. See the [E2E guide](../backend/tests/e2e/README.md) and [manual harness guide](../backend/tests/manual/README.md) for commands and artifact contracts. Paid harnesses require spending authority. Fake-stack, live browser-provider, synthetic codec degradation and physical PSTN evidence are different.

### Test startup isolation

Ordinary pytest and migrations use isolated Compose infrastructure, never seeded development or production. `scripts/check_test_environment.py:require_test_environment` validates effective database, Redis and storage endpoints; shell bootstrap checks before migrations, and `tests/conftest.py:pytest_configure` before collection, including overridden pytest configuration. Imports may construct clients but must not connect. Subprocess controls deny network during ordinary/E2E conftest imports. This guard is not live-spending authorization.

Coordinate one Docker test stack at a time; never purge another active run. Freeze source during a gate or use an immutable snapshot. Do not edit shared environment files. Backend runs retain their stack/log when pytest never reports a verdict or reports FAILED/ERROR; the next run reaps only finished orphan stacks. Read each target's cleanup behavior rather than assuming an interrupt always removes evidence.

## Testing strategy

Prefer a thick behavioral middle: real services/database, dual-handler `ParityLeg`, fake external providers at the seam; small pure-function tests and a thin fake-stack E2E top. Real-model quality is measured separately, not inferred from mocks.

- Construct handlers through `tests/handlers/_factories.py`. Shared setup belongs in existing conftests; module-only setup stays local. Never import another test module's fixtures or duplicate root fixtures.
- Message/wire lifecycle tests use `tests/conftest.py:lifecycle_leg`: close admission, stop producers and drain admitted work before rollback. Its serialized single connection is not concurrency evidence; database races need committed fixtures and independent connections.
- Assert heard answers, persisted rows and wire/external outcomes. Instruction strings, mock calls and flags are diagnostics, not sufficient customer-outcome evidence.
- Prove a fixture reaches the intended branch using a positive control; prefer real ORM objects when properties, identity or lazy loading matter. Await transcript publication for history assertions without making audio wait for it.
- Mutate a guard/scorer at its real entry point: reproduce red, repair green, retain failing controls and both arrival orders. Validate the measuring instrument before trusting zero failures.
- Keep exhaustive sequence sweeps inside tests instead of exploding collection into tens of thousands of parametrized items. Retain failing sequences in the assertion output.
- Promote retained live failures through the existing handler replay and stateful external seams. A canned success cannot prove retry or duplicate-write safety. Fresh model/acoustic evaluation remains necessary.

## Definition of done — the QA procedure

1. Inspect current symbols and dirty work before trusting a ticket, matrix or earlier review.
2. Enumerate states, event orders, callers, generations and persistence boundaries. Update the relevant matrix before expanding tests.
3. Reproduce the defect, including both race orders and both handler legs where applicable. Prove branch reachability and guard sensitivity.
4. Repair through the shared owner; remove what the change makes obsolete. A per-leg workaround is not a shared-contract repair.
5. Run affected gates on stable source, retaining failures and missing attempts. Verify the E2E subject actually fired: caller speech, routing, playback or external write.
6. For UI, complete the state and visual pass below. Functionality alone does not establish design consistency.
7. Refresh false documentation and provider claims with symbol citations and dated provenance.
8. Obtain an independent adversarial review for shared/live-call changes through an authorized review workflow; do not silently start agents. Triage against code, report incomplete review, and rerun affected gates after review fixes. Self-review is not independent review.
9. Handoff source/configuration identity, results, untested boundaries, remaining risks and environment hygiene. Passing suites alone are not production clearance.

## UI verification

Before testing, enumerate off/empty/loading/error/one/many/long-content states and meaningful combinations with adjacent controls. Inspect 390/768/1440, light/dark, keyboard focus and accessible names. Use stress values: long Russian names, large minute counts, negative balances and reopened pickers.

Iterate against current Vite :5173. Authentication, payment-return and media/CSP journeys require a freshly rebuilt same-origin Compose frontend and its served source identity; that build has no source mount. Emulated widths or desktop background transitions do not certify physical iOS/Android behavior.

Prove fixture data reached the DOM before accepting assertions. Inspect below-the-fold controls and full-page captures; check horizontal overflow, wrapping and truncation, not just screenshot counts. Read the finished screen for repeated facts, conflicting numbers, obsolete controls, hierarchy, native copy and clear next actions.

`npm run audit-dashboard` is the objective half, not a substitute for inspection. Its truncation REVIEW items require judgment. `npm run audit-billing-states` covers status/provider/admission combinations; verify stubbed permissions agree with the backend. Validate new audit rules with known defects and count false positives.

For playback/visibility issues, use `make verify-sync`, checking actual playback progression, visibility and WebAudio state. Hidden browser surfaces may suspend rAF or throttle timers. Finishing animations can inspect final layout only; it cannot certify motion or return-from-background playback. Recorder capacity uses `make manual M=probe_recorder_concurrency`; measure each recorder's own lifetime rather than charging thread-startup delay to every recording.

## Did the added complexity help?

Compare baseline and candidate on the same declared cases and scoring contract. Report customer outcomes, whether the mechanism ran, latency/cost and safety failures separately. Keep missing replies, unknown costs and incomplete/unstarted attempts visible. A weighted score cannot compensate for an unsafe action.

Use the existing offline report and replay-minimization workflow in the [manual guide](../backend/tests/manual/README.md). Record source/configuration and unmatched inputs; pooled means alone do not establish a causal improvement. No additional evaluation framework or scheduled live gate is needed.

### Development-efficiency comparison

Use the next few comparable tasks, not artificial code changes made for a benchmark. Start with three matched pairs in one task family; keep UI, money and shared-voice work separate because their verification costs differ. Select the tasks and acceptance criteria before work. If no genuinely comparable baseline exists, collect one rather than inventing it.

Keep one table in the existing ignored `backend/output/<run>/RESULTS.md`:

| Task / comparison | Source + model/settings | Context | Elapsed / external wait | Review corrections | Verification / outcome |
| --- | --- | --- | --- | --- | --- |
| Baseline or consolidated docs | Commit + dirty-diff identity; task scope | Actual reported tokens, or unavailable; separately named documentation-token proxy and read manifest | Start → accepted handoff; separately tool/wait and rework time when available | Unique substantive corrections by severity; reviewer and review completeness | Same risk-appropriate gates; regressions and unresolved issues |

A documentation-token estimate uses one named tokenizer/encoding on the exact loaded text, with a declared common task scope. It is not total context, reasoning tokens, billing or a measured development-speed gain. Include repeated reads and tool output in actual context measurements when available; unavailable telemetry/review is not zero.

Compare within each pair, retaining scope and gate differences. Lower context or elapsed time is useful only without worse outcomes, more review corrections or weakened verification. A few tasks provide directional evidence, not a statistically calibrated productivity claim.

## Provider behaviour needs provenance

Provider claims need a dated row in [PROVIDER_FACTS.md](../backend/tests/manual/PROVIDER_FACTS.md): primary contract or live observation, exact reproducer, scope and limitations. Re-run stale probes before relying on them. A row is evidence, not doctrine; a provider acknowledgement is not an inferred readiness guarantee.

## Coverage and harness contracts

- **Every phone number a model can read or say uses national code `000`.** `tests/test_reserved_phone_numbers.py` scans `src`, `tests/manual` and `tests/e2e` for written literals AND for numbers dictated in Russian words (folding them through the product's own `ai/grounding.py:spoken_digits`), then asserts each one reaches nobody by running it through `utils/phone.py:normalize_to_e164` — the guard tests the resolved destination, not a prefix, so it cannot drift from the pipeline. Code `000` is unallocated in BOTH plans that normalizer targets: the E.164 form `+7 000 …` stays Russian, and the authentic keypad/trunk form `8 000 …` maps to `+375 00 …` because RU national codes never start with `0` (so `normalize_to_e164` reads `80…` as Belarusian) — `00` is not a BY operator code either. Write `+7 000 …` wherever the field is E.164 and `8 000 …` wherever the caller's keypad or voice produces it; harness expectations then read `+375 00 …` for a dictated number, which is what the pipeline actually returns. `tests/manual/sim_unit_economics.py` is the one exemption and names its reason: `exolve_pricing.py` prices by ABC/DEF prefix, so `79`/`7495` ARE its inputs. This began as prompt examples: a real Tele2 number sat in the callback-extraction prompt, and the extractor will hand any shape-valid number straight to `_cp_schedule_callback`.

- **The behaviour scenario domain is enumerated in [backend/tests/BEHAVIOUR_MATRIX.md](../backend/tests/BEHAVIOUR_MATRIX.md)** — caller/assistant/team scenarios with coverage, gaps, the instrument that closes each gap, the ranked defects and their status, and the Gemini caller-actor corpus. Add a scenario there before building its test; mark a gap closed with the file:symbol of the guard.

- **The money obligation domain is enumerated in [backend/tests/MONEY_MATRIX.md](../backend/tests/MONEY_MATRIX.md)**, and money work starts there — 82 obligations from the оферта, the docs, the code, past incidents, the providers' real behaviour and the billing UI, each with the guard that would go red if it broke. Money was rebuilt five times and each rebuild re-derived the rules from the code it replaced, which is why prose invariants kept evaporating: a rule survives a refactor only if it has a row, a name and a guard. The executable half is `services/billing_invariants.py:billing_violations` — ten named invariants that the ops digest checks nightly and the autouse `_money_specification_holds` fixture (`tests/conftest.py`) asserts after every money test. Switching that gate on found **74 green tests leaving the money in a state the specification called broken**; triage cleared all 74 — four invariants were over-claiming and were corrected, several fixtures were building states production cannot build, and 18 tests that construct such a state on purpose now carry `@pytest.mark.breaks_money_specification` with a reason. The debt list is empty, the gate is unconditional, and a new money test either satisfies the specification or carries `@pytest.mark.breaks_money_specification` with a stated reason. A money state that can block a customer also needs a row in `_spec.py:BLOCKING_STATES`, which proves its freeing function is reachable from production code or an ops script — not merely present.

- **Echo tapes voice the fake model's replies.** The per-call `provider_shape(audible=True)` makes reply audio audible so the rig's carrier echo carries it back, and the fake transcribes a commit inside its own reply window as the reply's text (what STT would hear) instead of consuming the caller script; `e2e-echo`, `e2e-echotalk`, `e2e-monologue` run that way, `e2e-replyecho` and `e2e-replyecho-noaec` guard the class with and without the canceller. A rig caller must be REAL speech (`hesitant-monologue.mp3`), never the fake's own synthetic waveform — a canceller rightly treats the same stationary signal on both sides as echo. Assistant transcripts are read per workspace: every tape counts from what was there before its call. The provider fake decides what a commit transcribes to by looking at the committed audio (`caller_speech_present`: energy outside the known synthetic tones above a floor = a caller spoke) and by a spoken-clip ledger the synthesizer fake writes (`FAKE_SPOKEN_LEDGER`, shared through the `./backend` bind mount) — an echo of a reply or a clip returns our own words, a caller returns the script. Distinct injected/realtime markers in received PCM separate adjacent speech sources without assuming a silence gap; the marker floor derives from its share of the synthetic voice's RMS. This is a calibrated fake-transport instrument, not recognition of real callers.

- **An e2e suite is a marker on one shared stack, never a stack of its own.** Every fake starts in its code-level baseline and each test shapes it per call through the control endpoints; `compose.test.yml` and the per-suite Makefile targets carry no per-suite environment, and a wait that must land inside or outside the product's idle timing derives from `LIMITS.SILENCE_TIMEOUT` and `TIMEOUTS.IDLE_REENGAGE_LEAD` (the test stack runs `SILENCE_TIMEOUT_SECONDS=20`). Measured 2026-09-17: the whole matrix on one stack in 956 s instead of ten stack boots.

- **A manual harness is an entry point that imports only `_` modules.** The shared drivers are `backend/tests/manual/_web_call.py` (the real `/web-call`), `backend/tests/manual/_caller_bridge.py` (an AI caller bridged to the assistant) and `backend/tests/manual/_provider_socket.py` (the raw provider socket); verdicts come from `backend/tests/manual/_judge.py` on one pinned model; `backend/scripts/detect_harness_imports.py` refuses an entry point importing another in `make backend-lint`. A harness that needs a sibling's helper moves the helper into a `_` module.

- ✅ **Bind typing is enforced on every statement the backend suite executes** (`backend/tests/_bind_typing.py`, session-autouse in `tests/conftest.py`) — an enum member bound with NO type gets no bind processor, so psycopg writes its lowercase `.value` where the column stores the NAME, and because these columns are VARCHAR with no CHECK, ONE such row raises `LookupError` on every read of the whole table (the 2026-08-26 dashboard outage; root cause was a value nested in a `case()`, which binds by its own Python type). The same hook rejects a naive datetime bound to a `timezone=True` column. This is deliberately ONE invariant over every write path instead of a read-back test per site: it covers writers that do not exist yet. Typed `String` binds are NOT flagged — `cost_events.category` and `assistants.voice` are String columns that deliberately store enum VALUES, and four partial UNIQUE indexes match on `category = 'telephony_voice'`. Prod keeps `validate_enum_storage_task` (every 15 min) as the safety net; it REFUSES a verdict below `ENUM_COLUMN_FLOOR` so a shrinking population cannot read as healthy.

## Checkpoint log

The [checkpoint archive through 2026-09-19](history/quality-2026-09-19.md#checkpoint-log) retains the prior reports, original denominators, rejected experiments and open limitations. The archived procedure explains historical decisions; current instructions are above.

### KB verdict alongside synthesis — 2026-09-22

Review of the assistant-behaviour commit found the `kb_answer_agent` verdict sharing `KB_ANSWER_DEADLINE` with generation: a generation that spent the budget discarded its own completed answer, and the verdict was a serial hop before synthesis on every rescued answer. Fixed with `control_plane.py:KbGeneration` (verdict as a tracked task under `KB_VERDICT_DEADLINE`, synthesis started immediately, `_cp_deliver_off_band_answer` the single gate). The defect was reproduced red only after the fake verdict yielded once — an `AsyncMock` never suspends, so `asyncio.timeout(0)` cannot fire against it. Component timing on the real providers (12 runs, `backend/output/kb-verdict-overlap-20260922.*/RESULTS.md`): verdict p50 367 ms, synthesis p50 365 ms, serial 786 ms → overlapped 422 ms, **343 ms saved per rescued answer**, no false rejections observed. Not an end-to-end felt-latency claim; rescue path only.

The stage budget itself (`backend/output/latency-stage-budget-20260922.*/RESULTS.md`, from retained real-provider banks, no new calls): a native turn is ≈1.2 s felt and its slices are the provider's; rescue and handoff turns are 7.8–8.2 s p50 with 6 s of it after the first sound. The tape could not split that tail, so the ruler came first: `turn_tape.py:TurnStageEnum` stage stamps on the rescue and handoff paths, nine new `turn_budget` slices, and `stages` in `cost_details` for production. Gates on the instrumented source: backend 9 769 passed / 1 xfail / 92.94 %, `make backend-lint` with 48 validated citations in `voice.md`, e2e matrix 46 + 2 passed. The retained banks predate the stamps; the first stage-split numbers need a fresh bank.

Do not append a second running report to this guide. New runs belong in ignored output artifacts, with durable changes reflected in the owning contract, decision, provider-fact row or scenario status. A docs cleanup does not close any open production finding.
