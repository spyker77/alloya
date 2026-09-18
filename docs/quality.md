# Quality and verification reference

The compact working guide is [AGENTS.md](../AGENTS.md). Read the relevant contracts before changing their owners. Dated measurements and censuses are historical evidence, not current guarantees; verify the code and the latest matrix status.

## Run / test / lint

- Lint + format: **`make backend-fix`** then **`make backend-lint`**, from the repo **root** — `cd backend && ruff …` diverges on isort and CI rejects it.
- Tests: **`make backend-test`** (full suite in the compose stack; coverage `fail-under = 80`). "Suite green" ≠ CI green — also run the check-form lint and read the coverage report. Narrow a run with **`PYTEST_ARGS='tests/handlers -q' make backend-test`** — a filtered run trips the coverage gate and exits non-zero, so read the pass/fail line, not the exit code.
- e2e (real backend + dispatcher + LiveKit, fake Yandex, no PSTN): **`make e2e-telephony`**, **`e2e-recording`**, **`e2e-handoff`**, **`e2e-transfer`**, **`e2e-escalate`**, **`e2e-reroute`**, plus `e2e-write`, `e2e-stall`, `e2e-barge`, `e2e-webstall`, `e2e-webbarge`, `e2e-acksilent`, `e2e-playback`, `e2e-chain`, `e2e-live`, `e2e-medialoss` — the pre-release gate is `make e2e-matrix`: since 2026-09-17 it is two stacks, `make e2e-all` with every fake-provider suite on one stack (each test shapes the fake provider, classifier and SpeechKit per call over `POST /shape`, the write and chain journeys included) and `e2e-replyecho-noaec` for the app-level echo-cancellation switch; the single-suite targets remain for focused runs.
- Build handlers in tests via **`tests/handlers/_factories.py`** (`make_call_handler` / `make_web_handler`), never `object.__new__` + hand-assigned fields — that pattern makes every new handler field break dozens of tests at once. Override only what the test asserts on.
- Message/wire lifecycle tests use **`tests/conftest.py:lifecycle_leg`**. It closes admission, stops producers and drains admitted work before database rollback. Its single test connection serializes session contexts; this is not database-concurrency evidence. Races between database transactions still need independent connections and committed fixtures. Await transcript publication before asserting wire history, without making audio playback wait for it.
- **`make vitals`** bundles the cheap always-relevant live gates (extractor probe + classifier floors + 2 data-capture calls, ~1$; `CALLER=gemini` when OpenAI credits are dry) — run it after any prompt/control-plane change and before a prod push. The compose backend does **not** hot-reload: `docker compose restart backend` before any live harness run, or you measure stale code.
- Live harness entry points (`check_*.py`, `probe_*.py`, `eval_*.py`) run explicitly, never during ordinary pytest. Their `test_*.py` scorer and caller self-tests are collected by pytest and fake external providers. Run a paid harness with `make manual M=<name>` against the development stack after confirming spending authority; do not bypass the test-environment guard to run ordinary pytest against development data.

## Testing strategy

Shape is a **diamond**, on purpose: a small unit base (`utils`, `schemas`, pure helpers), a **thick behavioral middle** (`handlers` `ParityLeg` harness + `services` with a real DB + `integrations` with fake servers — heavily parametrized), and a **thin e2e top** (`tests/e2e`, `fake_yandex` replay). The real "business flow" tops out at a **non-deterministic real model, which can never be a CI gate** (quality is validated by hand — no CI cron hits a real model). So the deepest CI-testable flow is the deterministic machinery with the model/TTS faked *at the seam* — the parity harness. The two live-model canaries are **manual harnesses**, run on demand with `make manual M=check_control_conformance` / `M=check_realtime_conformance` — they hit a real model, so they are never wired into CI: never add a `schedule:` or `pull_request:` trigger for them. Turn-taking/latency is measured by hand against a real call with `tests/manual/check_turn_taking.py` (barge-in, mid-sentence pauses, KB reply latency); it prints a timeline on any failure and scores a non-answering agent `NO-REPLY`, not `n/a`. It drives `/api/playground/web-call` only — it never crosses the LiveKit bridge, so a telephony-only turn-taking regression can leave it fully green. Two rules: **(1)** test at the fake-model seam for behavioral coverage; **(2)** don't over-mock — assert behavior against real services, not mock call-choreography ("mock-the-unit" tests go green while missing real breakage). A worked example of rule 2 landed 2026-08-08: `test_transfer_tool.py` mocked `telephony_control.transfer_call` and asserted a ring-out keeps the caller — while the bridge one layer below tore the media path down on exactly that event. The mock made the suite agree with the intent instead of with the code.

Guards are code, and three more rules apply to them specifically. **(3) Mutate every guard in both directions before trusting it** — a guard that has never been seen to fail is an untested assertion, and this repo has shipped several green-but-inert. Break the thing the guard exists to catch, confirm it goes red, restore, confirm it goes green; keep the mutation list in the commit message. The failure mode is not hypothetical: on 2026-08-15 a new subtitle-voice guard passed while completely blind to `campaigns_viewcampaign` — the very string that prompted it — because that description sits behind a ternary and the matcher only recognised the literal `description={m.KEY()}` form. Only the mutation revealed it. **(4) Validate the instrument before believing a zero** — plant a known positive and confirm the harness reports it; a clean result from an untested instrument means nothing. Same day, a mutation harness cleared the inline style that Svelte's `style:` directive owns, collapsing the grid to one column and poisoning every reading after the first; it only became trustworthy once it reproduced the original defect exactly (`152.836px 112.188px`, 49px escape, −45px indicator drift). Browser measurement has its own trap: the Browser pane runs at `visibilityState: hidden`, so rAF never fires and `setTimeout` is throttled to ~1s — CSS transitions register as `running` but never advance, which produced a false "the indicator does not follow its segment" reading, three identical sample sets, and two 30s hangs. Measure DOM state with a `MutationObserver` and do the waiting *between* tool calls, or drive transitions to their end with `getAnimations().forEach(a => a.finish())`.

**(5) On a caller-facing path, assert what the caller gets — never that a command was sent.** A test pinned to "we emitted the recovery instruction string" stays green when the recovery does nothing, and four of them did exactly that: the KB dead-turn tests all asserted `KB_DEAD_TURN_RECOVERY_INSTRUCTIONS in instructions` while the caller heard «У меня нет такой информации» over a store holding the answer (2026-08-19). Worse, they ran against an EMPTY fake store, so they exercised the fallback branch and could not have distinguished the two outcomes at all. Seed the fake with a known fact and assert that fact reaches the turn; the rewritten tests fail against the old code, the originals did not. This is a judgment rule, not a lint — a matcher cannot tell a mechanism assertion from a legitimate one, and automated test-shape guards have been rejected here twice (the BOUNDARIES allowlist, the `with_for_update` AST guard).

**A UI surface is not verified until its states are enumerated and each one is LOOKED AT.** The table is mechanical — feature off, empty, loading, failing, one item, many items, long text, mobile width, dark theme — and it is cheap to drive headlessly (login, stub the list endpoint, screenshot each cell). Two shipped defects came from skipping it: the Обучение tab told a customer «Пока без изменений» on an assistant whose self-learning was never switched on, describing a feature that was not running and offering no way to start it; and the push row printed the channel's routing destination — the raw user id — in monospace where the email row prints an address. Neither is visible to a type checker, a unit test, or a console-error sweep, and both are obvious in a screenshot.

**`npm run audit-dashboard` is the objective half of that pass** — the authenticated sibling of `audit-site.mjs`, sweeping sixteen dashboard screens at desktop and mobile and failing on the flaw classes a type checker cannot see: a UUID rendered as copy (the push row printed the channel's routing destination — the user id — where the email row prints an address; proven red by removing the guard and green by restoring it), a LOWERCASE latin token inside a Russian sentence (a leaked enum literal or an untranslated field; capitalised latin is a brand or customer data and is deliberately ignored), two controls with the same accessible name inside one row, an empty state carrying real text but offering no action, mobile horizontal overflow, and console errors. Truncation is reported under REVIEW and never fails the run: `truncate` on a long assistant name is a design choice, while the same class on a device's date made six identical devices indistinguishable — a machine cannot tell those apart, so a human reads that list. Heuristics were tuned against real output until the noise was gone (a dashed dropzone that IS a button, a marking string containing a transliterated company name); when adding a rule, run it and count the false positives before trusting it. **`npm run audit-billing-states` is the money-UI half**: it logs in, stubs `/api/billing/overview` for every subscription status × provider × admission cell (deriving the `can_*` flags the way `api/billing.py` does, so a cell cannot lie), renders the billing tab and the dashboard at desktop and mobile, and writes the controls, notices and full-page screenshots per cell — the state matrix AGENTS.md demands, driven headlessly instead of by hand. The first run found two primaries naming one action («Оплатить подписку» beside «Возобновить подписку» for a PAST_DUE customer) and a card subscription with no saved token promising «Продление {date}» it could not keep.

Three false-pass traps make the matrix lie, all three hit in one sitting on 2026-09-04. **A viewport screenshot is not the page** — the push row sat below the fold, so twenty-four cells reported clean on a screen that was never rendered in shot; use `fullPage` and scroll the target into view. **A harness must prove its own fixture reached the DOM** — a device-count query walking the wrong ancestor returned 0 for every case and turned a working stub into "no devices", which reads exactly like a passing empty state; assert the injected rows are actually on screen before trusting any other assertion in that cell. **Correct in code is not correct on screen** — the device date landed truncated to «подключено 1 янв. 2…» at 390px, i.e. broken precisely where six identical devices need distinguishing. Measure `scrollWidth > clientWidth` on the text nodes, and read the pixels.

Two browser-tier harnesses sit above e2e and are **manual by design** (they need the dev stack up, and e2e stays out of CI for velocity/credits): **`make verify-sync`** drives a real Playwright page for playback-driven transcript sync. Verify actual playback progression, `document.visibilityState` and WebAudio state: automation can suspend a hidden tab or disable normal background behavior. A synthetic visibility event alone cannot prove a return-from-background journey. The harness also drives the live page by stubbing `window.WebSocket` and replaying real backend frames. **`make manual M=probe_recorder_concurrency`** measures how many simultaneous recorded calls one worker carries: measured 2026-08-09, drift stays ≤0.3% to 200 concurrent at ~0.8% of a core each, so the recorder is not the ceiling — but judge each recorder against **its own** lifetime, not one global window, or the harness's own thread-startup cost invents a ceiling that is not there.

- **An exhaustive sweep loops inside one test; `parametrize` creates items.** `product(EVENTS, repeat=3)` × `echo_free` × nine invariants was 57 457 of the suite's 65 204 items and took the local run from 40 s to 3 min (CI far worse) while no single test exceeded 7 s — the cost is harness overhead per item, re-collected by every xdist worker. Keep the sweep exhaustive, but iterate `SEQUENCES` inside the test and assert `violations(check, …) == []` so the failing sequences appear in the diff (`test_caller_turn_engine.py`). Before parametrizing over a product, count the items; more than a few hundred per test is a loop.

### Test startup isolation

`scripts/check_test_environment.py:require_test_environment` validates the effective environment and any already-loaded application config. Shell bootstrap runs it before waiting for services or migrating. `tests/conftest.py:pytest_configure` protects direct pytest entry before collection and fixture execution, including when command-line options replace the project configuration. Imports construct clients but must not connect; subprocess controls deny network access while loading both ordinary and E2E conftests. Database, Redis and object storage must all point at the isolated Compose test services. The E2E migration service runs the same validator. A mixed development/test configuration fails closed without printing credentials. The guard is not spending authorization for manual live harnesses.

## Definition of done — the QA procedure

The 2026-09-06 hardening pass shipped work that had passed lint, the full suite and a self-review, and a second adversarial read still found a race hidden by a hand-ordered fixture, two guards that could not fail, a circular import, a per-leg duplicate of a schedule this file already names as the cautionary tale, and a doc paragraph describing the pre-fix tree. Every rule below already existed somewhere in this file as a lesson; what was missing was an ORDER and the word «mandatory». «Suite green» is where QA starts, not where it ends.

1. **Read the tree before the doc.** A planning row (matrix, memory, ticket) is a claim about the code, not the code: of the 13 «open» defects that pass started from, 6 were already fixed and coverage cells cited shipped tests. Open the cited symbol first; a row found stale is corrected in the same commit, never built on.
2. **Enumerate the domain, then test.** Before the first test, list every event, state and leg the concept touches — both handlers, the engine, `lines.py`, the classifier, the DB row — and write the plan from that list. A plan derived from the author's mental model validates the model and misses the unlisted case every time; the cap-rejoin race lived only in the event order nobody had written down.
3. **A race gets both orderings.** Two independent arrivals (transcript vs. resume, playout vs. onset, ack vs. hangup) mean one test per ordering, keyed on the data (`text`), never on a flag the fixture happens to set first. A fixture that hand-orders events the runtime cannot guarantee is a passing test for a bug.
4. **The fixture must reach the branch the feature exists for.** `SimpleNamespace` fixtures mirror FIELDS, so a `@property` on the real class was invisible to seventeen tests at once; a payment fixture that never reached the zero-commission path tested nothing. Plant a positive control proving the fixture drives the branch, then assert the behaviour.
5. **Prove every guard red, then green — on both legs.** Rule (3) of the testing strategy is mandatory, not customary: two guards written in that pass were inert on first cut (a recurring-campaign guard whose fixture had no `cron_expression`; a rejoin negative control that never set the latch). Mutate the real bug, watch the failure, restore, list the mutations in the commit message. A shared-plane behaviour is proven on BOTH `ParityLeg`s.
6. **Behaviour, not mechanism.** «The instruction string was emitted», «the constant is in the prompt», «the method was called» are rule (5) violations; assert what the caller hears, what the row holds, what the wire carries. A source-scan test earns its place only as a guard over a convention (enum literals, gender forms, citations), never as coverage of a feature.
7. **A customer-facing change is done when the screen reads as DESIGNED, not when it works — and that is established by looking, on real devices, at every state.** Component tests assert the strings their author wrote, so they are blind to everything the author did not think of: the scheduled-downgrade banner passed its own test while the card it lived on printed the same date FIVE times and put «29 900 ₽/мес · Продление 23 сентября» directly above a renewal that would charge 9 900 ₽. Iterate against the current Vite server on :5173 with the seeded development account. Verify authentication, payment return and media/CSP journeys on a freshly rebuilt same-origin Compose frontend, recording the served source identity; the Compose build has no source mount and can otherwise show stale code. Emulated widths and desktop background transitions do not certify physical iOS/Android behavior. Then run the audit, and it is an audit, not a glance:
   - **Every state the change can be in, and every state it can be in TOGETHER WITH its neighbours.** List them before you look: new, empty, loading, error, and the cross-products — scheduled × cancelling, scheduled × no card, scheduled × wire payer, scheduled × trial, scheduled × the picker reopened. The cross-products are where the contradictions live; a state you did not list is a state you did not check.
   - **Three widths and both themes** — 390, 768, 1440, light and dark — asserting no horizontal overflow at any of them (`scrollWidth > clientWidth` is the cheap check) and reading the wrapped result, not just the desktop one.
   - **The stress values, not the seed values.** Longest plan/assistant/workspace name, a 4-digit minute count, a negative balance, an empty list, a 30-character Russian compound that cannot hyphenate. Seed data is the case that always works.
   - **Keyboard and screen reader.** Every new control reachable by Tab with a visible focus ring; every chart or icon-only control carrying text that says the same thing the pixels do — the post-call mood chart currently ships an aria description quoting the wrong reply numbers, which is invisible to every test we own.
   - **The redundancy pass: ask what the change makes OBSOLETE, not only what it adds.** A banner that restates a badge, a renewal date the new sentence already carries, a quote table that no longer applies — shipping the addition without the removal is debt created in the same commit as the feature. Count repeated facts on the finished screen; check that no two adjacent numbers can be read as contradicting each other.
   - **Then judge it as a product, not a diff.** Does the new element carry the weight it deserves and no more, does it sit in the hierarchy where a reader looks for it, does its tone match the rest of the surface, and would a customer meeting it cold know what happens next and how to undo it. If the answer is "it works", it is not done.
8. **One symbol, both legs.** Anything spoken, scheduled or timed lands once — in `ControlPlaneMixin`, `lines.py` or the engine. Three identical lines in `call.py` and `web_call.py` are drift being born: the max-length schedule was duplicated verbatim in the same pass that cited that exact drift as the cautionary tale.
9. **Docs describe the tree AFTER the fix.** Write the paragraph once the code is in, cite `file:symbol` — `check_behaviour_matrix.py` now resolves citations in AGENTS.md, BILLING.md, MONEY_MATRIX.md and BEHAVIOUR_MATRIX.md, bare filename or repo path, and fails on a line number or a symbol that no longer exists — and re-read every doc line the diff makes false — a limitation documented in the commit that removes it is a lie on arrival. Behavioural claims about the provider get a PROVIDER_FACTS row, as below.
10. **A second, adversarial read is part of done, not a favour.** Run an independent review (`/code-review`, a Codex review, a review workflow) over the STAGED diff, triage every candidate by reading the code, and read the review's own failure list before trusting its «confirmed» set — 21 verifiers died on a session limit in that pass and would have shrunk the list without a trace. Review-response code then gets every gate the original change got; it is the least-scrutinised code in any pass.
11. **An e2e suite proves nothing until its subject actually fired.** `e2e-handoff` and `e2e-reroute` dialled a SILENT loopback caller and leaned on the fake provider voicing a scripted caller turn unprompted — which manual turn-taking deliberately stopped doing (`backend/tests/e2e/fake_yandex.py:_maybe_voice_caller` returns early once the app owns the turn), so the caller never spoke, the classifier never ran, and the only thing those suites could still detect was their own absence. Both now publish real audio through `speaking_participant`, the way `e2e-manualturn`/`e2e-manualhandoff` already did. Before trusting a green e2e suite, grep its log for the thing it is about — a caller transcript, a ROUTE decision, the row it writes — not just the pass line.
12. **Gates, from the repo root, in this order, to a log file:** `make backend-fix` → `make backend-lint` (format, ruff, model-facing language, stale harness calls, unreachable module tails, caller-facing jargon, HTTP error copy, private docstrings, the matrix checker) → `make backend-test` (the enum-literal, gender, i18n and bind-typing guards live in the suite) → `make frontend-check`, `frontend-lint`, `frontend-test` when `frontend/` moved → `make vitals` after any prompt or control-plane change (restart the compose backend first) → `git status` for stray probe files, a mutated `.env`, an orphaned compose stack. One stack at a time; `down -v` only on green; a filtered `PYTEST_ARGS` run trips the coverage gate, so read the pass line, not the exit code.

## Provider behaviour needs provenance

Never state what Yandex does in a comment, a docstring or a doc without a dated row in
`backend/tests/manual/PROVIDER_FACTS.md` to point at. That file is written by the conformance gap probes
themselves (`make manual M=check_realtime_conformance ARGS="gaps <probe>"`), so every claim carries the
command that re-derives it and the date it last held.

This is the same convention `constants.py` already uses for tuning numbers — every value carries its
measurement and the sweep that produced it. Extend it to *behavioural* claims. The cost of not doing so is
known: `provider.py` asserted empty-text was "a benign server-side hiccup", uncited and undated, directly
above the constant every empty-text path keys off. It was wrong, it survived a month, and it sent a full
day of debugging at the provider instead of at the model narrating its own tool call.

A row is evidence, not doctrine — Yandex ships changes it does not announce, so re-run the probe rather
than trusting a stale row.

## Checkpoint log

Moved from `backend/tests/BEHAVIOUR_MATRIX.md` on 2026-09-14: the matrix keeps scenario contracts and their instruments; this log keeps dated results. Each entry describes the source and instrument revision it measured, not the current tree. Newest first.

### The pill language, and what the blur was actually costing — 2026-09-18

The founder asked whether ollama.com and elevenlabs.io had something transferable, and named pill buttons.
Measured rather than guessed: both sites put every control at `border-radius: 9999px`, run controls at
`font-weight: 400`, set their h1 at weight 500 and 300, and keep **no saturated colour in the chrome at all**.
Three of those we already matched (tracking −0.025em, leading 1.0, container radii 8–16px); the pills were the
fourth lever, not the first. That ordering matters and is recorded here because it will come up again: type
weight (ours is 800) and colour area move the feeling far more than corner radius does.

The conversion itself is in `docs/conventions.md` as a rule. What is worth keeping is the **corrections**, each
of which came from looking at the running page instead of reasoning about it:

- **A width-ratio rule for pills was wrong.** Invented after the command palette's 462×40 rows looked like they
  would stretch, then refuted on the assistant form: four fields at 630×44 (14.3:1) are pills and read fine.
  The distinction is not width but border — an *outlined* wide capsule stretches, a *filled* highlight does not,
  which is why the palette's selected row looks right as a pill.
- **A prose-vs-token distinction for inputs was wrong.** Greeting and consent fields were given a rect shape on
  the theory that a sentence in a capsule reads badly; the same page had two pill fields of identical geometry
  whose own placeholders are sentences. The exception made one page contradict itself and was removed. Only
  textarea keeps the rect, because it is a surface.
- **A blanket square→circle sweep clipped brand marks.** It turned carrier logos (`<img object-contain>`) into
  circles, cutting the corners of the artwork. Content keeps its own shape; only chrome became circular.

**The blur audit.** `glass` is `bg-card/80` + `blur(16px)`. On `/pricing` that was **16 elements covering 2.16
viewports**, and the backdrop behind the largest card measured `oklch(0.13 0.005 325)` on the wrapper, on
`body` and on `html`, with zero canvases on the page — flat colour, so the blur produced identical pixels for a
full compositor capture and blur on every frame of a scroll. 30 surfaces moved to a new `surface` tier across
21 files. The structural test that makes this decidable is in the conventions entry.

**Scope, because it was asked:** the blur work is website-only and that is not an omission. The shared `Card`
primitive has no `backdrop-filter` at all, the only dashboard file containing `glass` is the kitchen-sink
gallery, and every blur reaching the dashboard comes from floating chrome. Measured: `/pricing` 16 blurred
elements, assistant detail **2**.

**Bundle audit** (uncompressed first, because that is parse time on a weak phone; gzip second, because that is
the wire):

| route | chunks | raw | gzip |
| --- | --- | --- | --- |
| `/dashboard` | 64 | 597 KB | 193 KB |
| `/dashboard/calls` | 79 | 789 KB | 242 KB |
| `/dashboard/settings` | 103 | 958 KB | 293 KB |

Route splitting already works and should not be re-litigated: libphonenumber (152 KB), `@internationalized/date`
(89 KB), marked+dompurify (70 KB) and a 128 KB image library are all route-scoped, and `+page.ts` fetches five
endpoints in one `Promise.all` with no waterfall. `tailwind-merge` **is** in the baseline at 225 KB raw /
61 KB gzipped and **stays** — `cn()` is used in 83 files to resolve real class conflicts, and both removing it
and trimming its class-group table trade silent styling regressions for bytes. `tailwind-variants` was removed
(4 call sites, none using slots or compoundVariants, every caller already wrapping in its own `cn()`), replaced
by a 20-line local `variants.ts`: **−39 KB raw / −12 KB gzipped on every page**.

★A claim made here mid-audit was false and is recorded so the method is not repeated: tailwind-merge was
reported as bundled twice, on the evidence that `conflictingClassGroups` appeared 2× in the chunk. One authentic
copy of the library contains that string **8×** — minification inlines and renames, so occurrence counting
cannot detect duplication at all. There was one copy throughout. The control should have been run first.

**Two real defects found while measuring.** `.DS_Store` files were shipping as static assets because
`.dockerignore` listed `.DS_Store`, and a bare Docker pattern matches **only the context root** — the nested
`static/.DS_Store` and `static/images/.DS_Store` sailed through into the image. Both `.dockerignore` files now
carry `**/.DS_Store`, matching the `node_modules` / `**/node_modules` pair already three lines above. And the
`Минуты` card read `Минуты / 3 000 мин`, with the unit in the title and again in the value; the sibling
`Баланс / 772,00 ₽` shows the rule, since that title does not name its currency.

**Measurement caveats, since they cost time.** The Browser pane stops firing `requestAnimationFrame` the moment
it is hidden, which silently turns a frame benchmark into a 1 s stall and a black screenshot; anchor a bench
with a screenshot in the same batch. And a programmatic `scrollBy` bypasses the input pipeline, so it cannot
reproduce trackpad momentum scrolling — both pages measured a clean 60 fps that way while the founder was
seeing lag, which is why the structural finding, not the frame trace, is what this entry records.

Gates: `svelte-check` 0 errors across 5 408 files, 4 370 frontend tests, production build inside bundle budgets,
`make lint` clean.

### The orb was the frame budget, and /pricing never was — 2026-09-18

The founder asked for sustained 120 fps and pointed at `/pricing` and a dashboard assistant page. Three attempts
to measure inside a browser returned `framesInOneSecond: 0`. The cause is structural, not incidental:
**Chrome pauses `requestAnimationFrame` in any tab that is not the foreground tab of a focused window**, and that
covers both the in-app Browser pane and an MCP-driven Chrome tab, which lives in its own background tab group.
No amount of re-arming a recorder fixes this; the instrument has to move out of the browser. The measurements
below come from headless Chromium (`playwright` 1.63.0, already a dev dependency) driven by CDP
`Input.synthesizeScrollGesture`, where the page is genuinely visible.

Two traps were hit and are worth recording, because both produced confident wrong answers first:

- **`--disable-frame-rate-limit` manufactures long tasks.** With the limiter off, rAF callbacks chain with no
  yield, so any page owning a rAF loop reports continuous ~61 ms `longtask` entries. The homepage showed 80 in
  5 idle seconds and `/pricing` zero — which looked like a homepage defect and was partly an artifact of the flag.
  The discriminator is `long-animation-frame`: 19 long tasks with **zero** LoAF entries means no rendering frame
  exceeded 50 ms, i.e. the tasks are not in the render path. Re-run with the limiter **on** before concluding.
- **A single-run A/B is still worthless when it reproduces.** Forcing `background-image: none` on every element
  made `/pricing` reproducibly *slower* (p90 17.5 ms against 7.1 ms, five runs, spread 0.1 ms). Tight repetition
  is not evidence of relevance: that condition is an artificial one nobody ships, and it was dropped rather than
  explained.

The negative control is the useful part of the blur work: forcing `backdrop-filter: none` changed `/pricing` by
nothing (92 % against 95 % of frames under 8.33 ms), confirming the earlier removal left nothing behind.

**`/pricing` was never the problem.** With the vsync limiter on, idle and scroll both sit at p50 16.7 ms, p99
17.8 ms, worst 21.9 ms, **zero** long tasks. The page the founder named as laggy has no measurable main-thread
or paint cost; whatever was felt there is not reproducible in this instrument.

The homepage was. `VoiceOrb` already gated correctly on `IntersectionObserver` and `visibilitychange`, so it
stopped when scrolled away — but while in view it rendered a 2 880×1 800 (5.2 MP) fragment shader evaluating
three `fbm()` calls, twelve `snoise()` each, per pixel per frame. Two defects, both in
`frontend/src/lib/components/ui/voice-orb/VoiceOrb.svelte`:

- **DPR 2 bought nothing.** The orb is entirely low-frequency — every edge is a `smoothstep` over 0.55 units, so
  there is nothing for supersampling to resolve. `ORB_MAX_DPR = 1` cuts 5.2 MP to 1.3 MP. Verified visually at
  `deviceScaleFactor: 2` with the orb rendered at 1× and CSS-upscaled: no pixelation, banding or blockiness, and
  DOM text is unaffected because it never went through the canvas.
- **Reduced motion still paid full price.** `uReduced` forces `t = 0` in the shader and `amp` decays to 0, so the
  output is pixel-identical every frame — and it was re-rendered 60 times a second regardless (61.4 ms against
  60.9 ms per frame, i.e. no saving at all). `draw()` is now split out of `loop()`; under reduced motion the
  component renders once and on resize/theme change, and never schedules the loop.

Measured on the homepage, software rasterization, before → after: idle **61.6 ms → 16.7 ms** per frame
(16 fps → the 60 fps vsync cap) with long tasks **82 → 0**; scroll p99 **67.7 ms → 27.6 ms**, worst
**78.0 ms → 33.4 ms**, long tasks **18 → 0**. Free-running, p99 **62.4 ms → 16.4 ms**, worst
**67.2 ms → 22.5 ms**, 95 % of frames under 8.33 ms.

Three limits on all of this. Headless Chromium reports
`ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device …))` — **software WebGL, no GPU**, so the absolute frame costs
are a weak-device or blocklisted-driver proxy and are **not** the founder's machine; the ratios are the claim,
not the milliseconds. Headless vsync caps at 60 Hz, so **120 fps was never observed** — it is inferred from
per-frame cost below the 8.33 ms budget. And the dashboard assistant page the founder also named is **not
covered**: the production preview (`node build/index.js`, port 4174) serves no API, so that route has no data
and was not measured. Gates after the change: `svelte-check` 0 errors over 5 409 files, 114 test files /
4 370 tests passed, `npm run lint` clean across all eight detectors, client JS 1 724.1 KB against a 2 500 KB
budget.

One process note: the first post-fix measurement showed `canvas=300x150` and frame times identical to
`/pricing`, which read as a successful optimization and was actually the adapter-node server still holding the
pre-rebuild manifest and 404-ing every new chunk hash. **Restart `node build/index.js` after every `npm run
build`**; a stale server produces a page that measures beautifully because it never rendered.

### Manual sequencing holdouts — 2026-09-16

Follow-up on `236041acb4ca71a6e6c3157b7e425e06409e41ca`, with production source unchanged:
33 synthetic full-handler calls and 16 direct-provider attempts, not 49 passes. Frozen banks covered
fresh facts, name recall, noisy follow-ups/topic changes, pending corrections and actual talk-over.
One continuous 40ms microphone pump replaced the earlier short post-question silence window;
playback acknowledgements/cutoffs were emulated, not physical-device measurements. The diagnostic
250ms request was scheduled outside the caller-turn lock and invalidated by changed authority or
new speech. Initial session configuration was unchanged except the normal current-time prompt line.

The comparable ten calls per arm yielded 37 versus two cancellations; 31 versus zero had no scripted
speech overlapping the latest commit-to-cancellation interval. Target questions were answered in
8/10 baseline calls and 10/10 delayed calls, based on transcript review, not a universal quality score.
Both baseline failures were noisy follow-ups: one exhausted recovery, the other requested repetition
after ambiguous ASR despite a successful harness return. One delayed call still reconnected. Raw
first-PCM medians, including fillers/clarification/failure notices, were 3327/2998.5ms; they are **not**
useful-answer latency or an established speedup. This broader bank exercised endpoint caps; none
of the VAD settings changed. All four pending corrections answered the replacement price correctly.

The original 24-target bank completed 21 provider calls before the driver's reused 15-minute access
token expired; the failed authentication attempt and two unattempted targets remain accounted for.
Three original talk-over attempts never exercised interruption because the trigger demanded two
seconds of queued audio that paced injected speech did not accumulate. Four separately manifested
follow-up calls corrected the trigger; all interrupted the old reply and answered the replacement
price. Estimated queue clearing took 345–346ms; one interrupted native and three injected output.
Independent recognition of eight reconstructed audio spans corroborated all four heard prefixes
and final prices. Its 20s deadline does not certify the production 5s recognition budget.

Minimal controls acknowledged null turn detection: immediate gated input 2/2 completed, 250ms gated
2/2, equivalent typed input 2/2. Continuing digital silence after commit cancelled 2/2 even with the
delay. Commit without create produced no acknowledgement within eight seconds in 2/2; every received
commit acknowledgement had a null item ID. A six-attempt recovery replay reached the initial
cancellation in five attempts; all five redrives completed, whether input stayed gated (2/2) or resumed
only until `response.created` (3/3). Therefore the full handler's post-cancellation gate release is
**not** a proven cause of the cascade. The four-call hold-only exploration is inconclusive: the faster
name call never exercised the changed branch, and the noisy follow-up still failed through ambiguous
ASR. An empty completed response was followed by a new provider-created response without another
client create; a hosted-search parent/child relationship is an inference, not exposed by these events.

All ten synthetic-noise startup calls displaced the configured greeting. A network-free replay of
noise-only PCM through the real caller probe reproduced onset at 40ms and speech end at 160ms.
The web handler advertises `session.started` before provider initialization, then starts its reader;
queued startup microphone frames are processed in a burst. This is a separate reproducible synthetic
startup/DSP concern, not established device incidence or a defect fixed by the delay.

No supported manual-input readiness fence was established; neither acknowledgement waiting nor a
fixed delay is a production contract. Keep the existing caller/response/debt owners and distinguish
local continuous listening from provider forwarding. No runtime policy was changed. All attempts,
the original/corrected instruments and an unsent provider-question draft are retained in ignored
`provider-sequencing.7Iatn1` and `provider-contract.9aZD9b` (`RESULTS.md`). The temporary routers were
stopped. No PSTN, sustained-load, team-handoff, full-suite, E2E or vitals clearance is implied.
Repo-root `make backend-fix` left all 922 files unchanged; `make backend-lint` and `git diff --check`
passed after the documentation update. Existing unrelated changes were preserved.

### Manual cancellation timing — 2026-09-16

On `236041acb4ca71a6e6c3157b7e425e06409e41ca` with the preceding QA-only streaming changes,
passive socket/engine/browser tracing reproduced pricing cancellation before any post-commit append
or competing response request. The provider acknowledged `audio.input.turn_detection: null`.
The two discovery calls first cancelled 404/297 ms after commit. Replaying the same outbound prefix
with no post-commit audio still cancelled: immediate commit/create 2/2; create without commit 2/2.
Commit alone produced neither an acknowledgement nor a reply in the eight-second observation window
(2/2); the acknowledgement-wait arm timed out at three seconds (2/2). A current acknowledgement is
therefore not an established readiness barrier. The [commit reference](https://aistudio.yandex.ru/en/docs/ai-studio/clientEvents/realtimeInputAudioBufferCommit)
describes an acknowledgement but gives no timing guarantee.

The counterbalanced timing bank retained all 18 attempts: immediate 3/3 cancelled; explicitly repeating
null turn detection 3/3; delayed create at 250/750/1500 ms 0/3 each; equivalent typed input 0/3.
This supports an audio/response timing dependency, not a proven provider-internal root cause.
The follow-up three full-handler pairs changed only the experiment's commit-to-create spacing:
baseline answer PCM 3509/3311/3081 ms versus 1653/1870/2011 ms at 250 ms spacing. Medians were
3311 versus 1870 ms; paired savings 1856/1441/1070 ms. Estimated active-audio onset was 230 ms
later in both arms. The existing handler's native-only latency summary missed one rescue turn;
the comparison uses captured browser PCM, not that summary. All six answered the queried price,
included minutes and overage correctly. Baseline: five cancellations and rescue on 3/3; experiment:
zero cancellations and native answers on 3/3. The net improvement includes the changed answer path,
not merely time spent retrying. EOU thresholds stayed `(0.99, 0.96)`, with no cap or caller-resume event.

This is one synthetic question on one local browser-provider path, not a production rate, p90 estimate,
physical-PSTN result or a new shipping policy. Native answers were longer (20.6–28.9 s versus 11.7–14.4 s).
The fixed 30-second window ended the longest queued answer about 0.66 s early and teardown logged an
interrupted-recognition timeout; the bank is not full-playback/lifecycle clearance. Healthy-turn latency,
continuous microphone input, real interruptions, reconnects, teams and cost still need matched holdouts.
Production handlers and provider settings were unchanged; no subagents or independent review were used.
The 36 live sessions comprise two discovery calls, eight protocol replays, two retained preflight probes,
18 timing probes and six matched calls; no failed outcomes were replaced. Artifacts and reproducers:
`backend/output/cancellation-trace.Z4VdkO/` (`RESULTS.md`). Temporary router processes were stopped.

### Callback/readback and KB-recovery review — 2026-09-15

The callback request marker now uses the canonical caller row, not a counter that ASR revisions
advance. Four PostgreSQL lifecycle controls reproduced forged-consent scheduling within one caller
row, including reissued provider IDs. Partial phone prefixes and unrelated price digits no longer
count as a full readback; this supersedes the September 14 interrupted-number acceptance below.
The existing bounded-refusal escape remains model-dependent, not a deterministic consent proof.
Correction and human takeover revoke preparation; an already-dispatched booking drains and is
recorded, without a stale spoken confirmation. The recovery-origin matrix also covers takeover.

Four more red controls exposed the callback filler's provisional-input boundary: raw echo could
discard a valid request, while an already-committed provisional turn allowed booking before its
transcript could reveal a correction. The existing floor-resolution wait now settles that input
with zero additional quiet grace. Six engine/playback orderings cover echo, correction and absent
resolution; the focused callback/manual-turn/harness set passed 425 checks.
The first full E2E matrix also exposed a newly added greeting assertion counting the whole shared
workspace. Call-scoped transcript reads now retain that assertion without including earlier calls;
SQL and scenario-entry controls cover the scope. Workspace-wide reads remain explicit for aggregate
probes. This was a harness defect, not evidence of five greetings in one call.

KB recovery adopts matching in-flight preparation instead of cancelling it at the consumer timeout
and repeating generation/TTS. A shared delivery owner prevents a denial recovery from interrupting
the prepared answer; both arrival orders assert actual PCM and persisted history. Useful work
finishing during filler synthesis makes that filler obsolete; an existing reply is never replaced
by an optional acknowledgement. A failed filler cannot discard a healthy answer. Red controls and
focused green checks are retained under ignored `voice-readiness.90IEce`; a filtered coverage exit
is not a full-suite pass.

Three frozen six-call browser-provider banks reused identical caller PCM (capabilities, cheapest
tariff, YCLIENTS; two repetitions). All 18 attempts are retained, without replacement retries.
The baseline's first audio was 2.82–3.76s; reusing preparation alone gave 1.38–3.41s, but the 1.38s
reply began with an unrecognized KB denial, not a correct useful answer. Fillers put the capability
answer near 6.3s even after reuse. One long answer exceeded the harness observation window; its
audio remains available but its completion is not certified. The experiment overlapping prefetch
with managed answer generation without early snippets gave 3.01–4.05s first audio and was removed.
It did not justify losing early evidence or paying speculative generation before the precheck.
These sequential small banks are defect discovery, not a calibrated ranking or a causal estimate.

Six further trace calls exposed a retry deadline measured from before the new response request.
Successful current-origin requests now get their own quiet deadline without resetting total caller
wait. A separate network-disabled real-handler probe caught the reconnect watchdog erasing debt
while the fresh socket was still being adopted; both legs now retain the pending answer through
the first restored request and escalate if the replacement remains silent.

The final latency comparison used a fixed 45s observation window, identical caller PCM and six
calls per arm. Useful-answer PCM began at an observed median 4.61s before optional-filler repair
and 3.73s after it; ranges were 3.09–6.10s and 3.15–5.80s. Three lookup fillers became one, not zero.
All twelve fixed-window answers completed, but the minimum useful-answer delay remains around
three seconds. Provider load and answer length confound this small sequential comparison; these
are received-PCM/estimated-playout measurements, not a causal speedup or production p90 guarantee.

A full backend run also caught cancellation leaving a SpeechKit RPC active. In a real-gRPC probe
with concurrent healthy synthesis, 2/100 cancelled requests stayed active before explicit cleanup,
0/100 afterward. Buffered synthesis now cancels its own RPC in `finally`; it does not close the
shared channel or cancel a sibling request. The guard observes transport completion rather than
depending on Python generator finalization. The subsequent full backend suite passed 9,356 tests
with one existing xfail and 92.81% coverage, before the final reconnect/QA-caller follow-up.

The unpaced Gemini capture gate remained 0/2, while controlled fully-heard confirmations produced
4/4 exact single-booking notices. Review found that the QA caller received whole native audio chunks
ahead of playback and ignored `stop_playback`. Its input now uses the existing bounded frame buffer
and paced delivery; a socket-level red control covers pacing, clearing and task cleanup. With the
same two capture goals, `make vitals CALLER=gemini` then passed 19/19 extraction cases, 62/62 control
cases and 2/2 live callback journeys. The runtime candidate was
`dc7b4014848a92dadff482a76473aa06f82fe973f20132c55cbf90247e222ae3` (SHA256 of the diff from
`5a54212e06c486c20d1b9e9c0409a59a867e65d0`). Earlier failures remain recorded; this is a changed
instrument, not replacement retries or a two-call reliability estimate. Repeated native callback
confirmations and a redundant extraction filler after booking remain UX observations.

The expanded capture bank passed two of three cases: two-number selection and day-after-tomorrow;
the corrected-number case failed. Realtime merged the old and corrected suffix, and the QA caller
incorrectly confirmed that malformed readback. No callback was scheduled, but an unsupported
follow-up promise remained. Six direct replays of the captured history also produced three
contradictory extractions: `current_line` with a non-null alternate phone. The executor currently
chooses the destination branch without rejecting that contradiction. This is an open selection
boundary, not demonstrated wrong-number production incidence. The grounding check accepted the
correctly reconstructed number; relaxing it would not address the failure.
One of two cancellation journeys completed one booking and one cancellation without opt-out;
the other ended after booking before the caller voiced cancellation, so that branch was not tested.

On frozen candidate `3a82a5ffb49b342455d388d98c7208ace5c2bc1e74af7add6376b1fb643745c6`,
`make all` passed 9,361 backend tests (one existing xfail, 92.80% coverage) and 4,365 frontend tests,
plus lint/type/build checks. All 25 `make e2e-matrix` targets passed with the strict carrier
open-verb xfail retained. Helm lint/render and Trivy HIGH/CRITICAL scans passed. These gates do not
clear the open live corrected-number, spoken-confirmation and useful-answer latency findings.

The WAVs reconstruct received browser PCM and estimated queueing, not physical-device playback or
PSTN. Offline recognition uses a separately recorded 30s QA deadline where the production 5s
interruption-recovery deadline timed out. Recognition sometimes invents words in digital silence;
timing must agree with received PCM and wire events. Native provider `felt` telemetry excludes
suppression and injected playback and must not be reported as caller-heard recovery latency.
Recorded-clip tape scoring now starts at caller speech onset, not only its first long pause;
the shared scorer controls reject early talk-over even when a correct later answer arrives.
Common-case useful-answer latency, brand-name recovery and the open-verb carrier false cut remain
open. The separate demo-truthfulness bank passed 7/8: the owner-notification answer was incomplete.
Final candidate gates and environment cleanup are recorded in the ignored result report. No new
physical PSTN/device run or independent reviewer was used in this pass.

### The unit suite was paying for its fixtures, not its 9 547 tests — 2026-09-17

The step that runs `make backend-test` took 18 minutes on the CI runner, and the founder asked whether almost
10 000 tests was the cause. It was not. Profiled with every test's duration recorded, the real test work is
about 400 CPU-seconds and barely moves with parallelism; everything above it was fixture cost. The count is
proportionate: 9 547 cases from 5 649 distinct test functions, so parametrisation multiplies by only 1.7, and
88% of cases finish under 50 ms. Deleting tests would have bought nothing.

Four things were paying rent, each measured on the whole suite under a 4-core constraint that reproduces the
runner's contention:

- **A Postgres schema per test.** `committed_billing_database` created a uniquely named schema, ran
  `create_all` over 42 tables with 595 columns and 136 indexes, then dropped it, with both DDL halves behind
  one advisory lock shared by every xdist worker. The same 32 cases in `test_payment_reconciler.py` cost 3.4 s
  of fixture time serially and 24.9 s under 16 workers, because each worker queued for that lock. The schema is
  now created once per worker (`backend/tests/conftest.py:committed_billing_schema`, named from
  `PYTEST_XDIST_WORKER`) and emptied in teardown with one `TRUNCATE ... RESTART IDENTITY CASCADE` plus a
  sequence restart. Teardown, not setup, so a test that leaks a lock fails in its own teardown.
- **A new database connection per test.** Under `ENVIRONMENT=test` the engine was pinned to `NullPool`, so
  every one of the 9 547 tests opened a TCP connection and made Postgres fork a backend. That was the flat
  20 ms of setup every case paid. Tests and session fixtures share one event loop here, verified by probe, so
  pooling is safe — and the fix is a deletion rather than a test-only pool geometry. That branch does not only
  configure pytest: the same engine serves the FastAPI app and the dispatcher inside the e2e stack, which run
  from `.env.test`, and the first version of this change capped those two at five connections behind a
  five-second queue timeout, a starvation trap for `make e2e-concurrency`. No test holds more than three
  sessions at once, so the application's own pool of ten never queues for them either. Four runs of the whole
  suite put the deletion inside the noise of the hand-tuned arm — 62.9 s and 69.4 s at `pool_size=1` with
  pre-ping off, 65.6 s with pre-ping restored, 64.3 s and 64.9 s with no branch at all, 9 552 green every time
  — so the tree ships one engine configuration for every environment and none of it is test-shaped. Sampled
  every second through a whole run, sixteen workers peak at 24 client backends; retention follows each worker's
  own high-water mark rather than `pool_size`, which is why the figure barely moved from the 23 measured at
  `pool_size=1`. `db-test` now starts with `max_connections=400` so a larger machine cannot walk into
  Postgres's default hundred. Every test engine also connects through the same `CONNECT_ARGS` the application
  engine uses (`backend/src/infrastructure/db.py`), so the command timeout and the TLS setting cannot drift
  between the suite and production.
- **Three tests that depend on a cold connection.** Two search-deadline tests trip a 1 ms `statement_timeout`,
  which a warm connection beats because the statement is already prepared, and one reads per-connection plan
  counters from `pg_prepared_statements`. They now carry `@pytest.mark.cold_database` and get their own
  unpooled connection. Their assertions were not weakened; the marker states the dependency the tests always
  had.
- **Work repeated for its own sake.** `test_imports.py` re-parsed all 470 source files on every call, now
  cached, and the money-invariant fixture took a subscription snapshot before all 9 547 tests when only the
  money-area ones read it. `--dist=worksteal` replaced the default chunking, worth a further 3%.

Then the tail, the part that does not shrink with cores:

- **The import-cycle guard spent 15 s in a naive walk.** `find_cycles` explored the whole 408-module graph from
  every start node, deduplicating only afterwards. Cycles exist only inside strongly connected components, so
  the walk is now restricted to the component of its start node, with the component map computed once by an
  iterative Tarjan pass. Identical output, verified: the same 13 cycles and the same single intruder,
  `src.services.dial`. Building the graph was never the problem at 0.3 s; the walk went from 15.08 s to 0.30 s.
  The search is a pure `cycles_in(graph)` so it can be proven on a graph whose answer is known by hand — a
  self-loop, two components joined by a bridge, and two overlapping cycles inside one component. Of five
  mutations tried against that graph, the three that change the output are caught; the two that survive
  (dropping the component restriction, and the classic `low` for `index` slip on a back edge) can only widen
  the walk, never lose or invent a cycle.
- **Two whisper tests waited out a ten-second delivery deadline.** They publish a whisper that no listener can
  receive, so they sat through `WHISPER_DELIVERY_TIMEOUT + 2`. A sibling test in the same file already shortened
  the deadline, but on the instance, while `publish_whisper` reads it off the class. A fixture patches the class
  attribute for all three, and each dropped from 12.3 s to 2.4 s. The property is unchanged: a whisper for an
  ended or monitoring call is still not delivered.
- **The isolation guard's subprocesses ran serially inside one test.** Four pytest subprocesses, two targets by
  two configurations, took 25 s on one worker. It is now parametrised, so the workers spread it and each case
  reports its own verdict. Same assertions, critical path 25 s to 7 s.

One latent flake surfaced while measuring and is fixed. `test_whisper_delivery_resumes_after_valkey_drops_the_subscriber`
killed pubsub clients with `CLIENT KILL TYPE pubsub`, which is server-wide and therefore not confined to the
worker's own Redis database, so it could drop a concurrent test's subscriber on another worker. It observably
did: a sibling test failed with a delivery timeout when the two landed together. The kill now selects only the
clients on this worker's database, by id. Three consecutive runs of that file are green.

| Tree, whole suite, 4-core constraint | CPU-seconds | setup | teardown | wall |
| --- | --- | --- | --- | --- |
| Before | 1 234 | 546 | 210 | 311 s |
| Schema per worker | 691 | 232 | 40 | 215 s |
| Pooled connections and the small wins | 480 | 60 | 28 | 163 s |
| The wall-clock tail | | | | 143 s |

On a 16-core machine the suite went from 119 s to 63 s. Two findings worth keeping. Turning off `fsync`,
`synchronous_commit` and `full_page_writes` on the test database bought 22% before the fixture work and
nothing at all after it, so the test stack keeps production's durability settings. And the pool sweep was not
monotonic: two kept connections per worker measured 19% *slower* than no pool at 16 workers while faster at 4,
which is what made a hand-picked test geometry look necessary. It was not — the application's own pool matches
the best arm, and the sweep's real finding is that only the absence of a pool cost anything.

Projected onto the runner, whose cores measure about 3.5 times slower than this machine, the step moves from
18 minutes to roughly 8.5. Two matrix shards would now reach five minutes, where this morning's estimate needed
five.

The frontend suite got the same treatment and needed almost none of it. Its 4 371 tests run in 17.3 s, and only
9% of that is test execution: 52% is Vite transform and 26% is jsdom setup, so there was no fixture pathology to
find. Two config lines carried it anyway. `pool: 'threads'` instead of the default forks took it to 13.0 s, and
Vitest 5's `fsModuleCache` takes a rerun to 8.5 s. That cache is deliberately local-only: CI installs
`node_modules` fresh, so writing a cache it will never read cost CI 21%, while a developer rerunning the suite
gets a third of the wall back. What is left is jsdom, at 37% of the remaining time, and only about 50 of the 114
files avoid the DOM; annotating them all would buy under two seconds and leave a rule nobody will remember, so
it was left alone.

Guarded by `backend/tests/test_committed_schema.py`, proven red by disabling the cleaner: four tables stayed
populated and the assertion failed. The cycle search has its own guard in `backend/tests/test_imports.py`,
proven red by the mutations above. Gates on the final tree: backend 9 552 passed and 1 xfailed on two
consecutive runs, frontend 4 371 passed, `make lint` clean.

### The manual harness layer: one web-call driver, one bridge, one judge — 2026-09-17

A duplication scan of the manual tree (72 modules) found little literal copy-paste (13 near-duplicate function
pairs in 400) but three structural repeats: the scripted web-call driver written eight times (792 lines), 17
harness-to-harness imports with `eval_voice.py` acting as the audio library for eight modules, and three LLM
judges on two model constants. The user approved the four-step plan and it shipped.

- **One driver.** `backend/tests/manual/_web_call.py:WebCall` owns the connection, the receiver tape (every
  frame with a monotonic stamp, audio as byte counts), per-harness hooks, the PCM and silence primitives,
  SpeechKit caller synthesis and predicate waits. The waits poll on `asyncio.sleep`, deliberately, so the
  fake-clock self-tests keep working. The eight drivers became loops of a few lines on it; the KB-depth
  driver's reply and answer stamps live in `backend/tests/manual/_scripted_call.py:ReplyClock`, a hook.
- **Layering inverted.** Entry points now import only `_` modules: `_turn_scores.py`, `_action_scenarios.py`,
  `_team_scenarios.py`, `_provider_socket.py`, `_caller_actor.py`, `_provider_facts.py`,
  `smart_turn/_audio.py`, `smart_turn/_corpus.py`, and `reception_scenarios.py` renamed. The rule is a lint
  tripwire (`backend/scripts/detect_harness_imports.py`, in `make backend-lint`): 17 violations before, 0 after.
- **One bridge.** `backend/tests/manual/_caller_bridge.py:bridge_run` carries the OpenAI realtime, GPT-Live and
  Gemini Live callers behind two adapters (`OpenAICaller`, `GeminiCaller`); the 720 lines of the two bridges
  became one 800-line module including both adapters, with the assistant leg on the driver. The self-tests
  that pinned each bridge's termination, pacing, usage and cleanup behaviour now run against the merged one.
- **One judge.** `backend/tests/manual/_judge.py` on `JUDGE_MODEL` for quality, rubric and goal verdicts;
  `_rubric.py` and the two ad-hoc agents are gone. Rubric and goal verdicts moved from the Yandex default
  agent model to the pinned judge; `JUDGE_VERSION` stays `v3` because the quality prompt and schema did not
  change.
- **Retirements.** `probe_prod_window` is `probe_concurrency --window`; `check_web_call` is the driver's
  liveness smoke; `_gemini_caller.py` and `_rubric.py` are deleted. 74 → 72 non-test modules, 13 → 20 shared.

One trap worth recording: with two modules importing the same `websockets` module object, patching
`connect` on each module attribute is one patch, not two; the bridge self-tests dispatch by URL instead.

Gate on the final tree: `make backend-test` 9 547 passed, 1 xfailed; lint clean. Live smokes on the dev stack, one
scenario each: fifteen harnesses green end to end (`check_web_call`, `probe_action_ux`, `check_kb_depth`,
`check_rag_ab --voice`, `bench_call_load`, both `check_team_collaboration` sets, `check_team_robustness`,
`probe_realtime_caller --smoke` and `--suite behavior`, `check_data_capture --caller gemini`,
`check_realtime_conformance gaps vad-at-open`, `eval_bystander`, `probe_yandex_endpointing --inject`,
`synthesize_caller_actor --list`). Four ended red on their own verdicts with the evidence fully recorded, which is
the tooling working: `eval_voice price_quote` (the judge passed «полторы тысячи», the digit phrase check did not,
the documented voice misfire), `check_blocked_action` (the model never called its tool in two attempts),
`check_turn_taking response_latency` (1 822 ms, WARN by the tape's own threshold) and
`check_demo_truthfulness --full-handler --only latency` (the demo assistant answered «практически мгновенно» — a
real fabrication on the latency probe, to fix in the demo configuration). `check_integration_depth` refuses to
run without the fake-YCLIENTS `.env` override, as documented. `check_write_chain` reported 3/3 chain scenarios
answered in narrated text instead of a function call on the raw provider socket; the harness's audio path is
byte-identical to before the move, so this is a provider-side observation to re-run before acting on it.

### One stack for the whole matrix, the scorer registry and the merged suites — 2026-09-17

The user asked whether the e2e and manual trees had been pushed far enough; they had not: the matrix still
booted ten stacks, the carrier suite slept through literal seconds, and four manual harnesses re-implemented
one scorer. Executed in the agreed order.

- **One stack.** `make e2e-all` selects the union of every fake-provider marker on one stack; `make e2e-matrix`
  is that plus `e2e-replyecho-noaec`, the only app-level switch. The write and chain suites used to receive
  their tool tapes from the Makefile environment; their module fixtures now post the tape per call and seed
  and claim the shared number right before dialing — the first single-stack run showed a session-scoped seed
  losing the number to later claimants (`unknown tool 'retailcrm_create_order'`). Every per-suite target is a
  pure marker selection, the fakes start from code-level baselines (`SessionShape()`, `ClassifierShape()`,
  `SpeechkitShape()`) instead of reading environment, `compose.test.yml` carries no per-suite variables, and
  the routing suites declare their classifier (`action="route"`, `target_index=SPECIALIST_ROSTER_INDEX`).
- **Timing.** `--durations=25` on the runner made the cost visible: the slowest tests were waiting on the
  product's idle timing (check-in at 20 s, hangup at 30 s). `SILENCE_TIMEOUT_SECONDS` is configuration
  (`backend/src/config.py:Config`, default 30, floor 18 so the check-in lead stays reachable) and the test
  stack runs 20. The matrix went from 1 221 s to 956 s wall on one stack (46 tests), and the shorter timeout
  exposed two waits written in literal seconds: the reply-echo silent window (12 s, which now contained the
  check-in) and the escalate test's 35 s silent heartbeat wait, which the loopback operator leg's own silence
  watchdog ended before the test hung the operator up (`participant does not exist`). The window now derives
  from `LIMITS`/`TIMEOUTS` and the escalated conversation keeps talking in bursts. The third failure class was
  the fake vendor's order book shared across the stack (the chain suite's order counted as a write), closed
  with a per-module `forget_vendor_orders`.
- **Scorer registry.** `backend/tests/manual/_conversation_runner.py` holds the runner, checks, Wilson interval
  and reporting once; `backend/tests/manual/check_team_collaboration.py` registers scenario sets
  (`--set team|reception`) and `backend/tests/manual/_reception_scenarios.py` carries the 42 reception scenarios
  that four retired harnesses (hard calls, warmth, pragmatics, reply discipline) used to own;
  `check_core_bank.py` passes `--set` through. 52 → 48 harness files.
- **Merges.** `backend/tests/e2e/test_carrier_leg.py` (echo, talk-over, monologue, reply echo; markers and the
  strict xfail kept) and `backend/tests/e2e/test_provider_shapes.py` (web shapes and telephony faults).
  Journeys stay one file per journey: each seeds a different workspace shape and a merge would only share a
  filename.

Gate on the final tree, 2026-09-17: `make backend-test` 9 527 passed, `make e2e-all` 46 passed and the one
strict xfail in 962 s wall, `make e2e-replyecho-noaec` 2 passed in 115 s; no test stack left behind.

### Dark cards drew their top edge twice — 2026-09-17

Founder observation, Firefox and Chrome, any zoom: every dark-mode card showed a second border along its
top edge only. Reproduced headless (Playwright, chromium, `deviceScaleFactor` 4, `colorScheme: dark`, the
seeded demo login, the first dashboard card's top-left corner clipped) and read from the computed style:
the dark `--elevation-ring` token was two shadows, an inset 1 px top light at 5% white and a 1 px outer
hairline at 10% white, so the top edge carried both lines and the other three sides one. The top light is
gone; the ring is the hairline alone and `.card-interactive:hover` no longer prepends the ring a second
time on top of `--shadow-soft-lg`, which already carries it (the hover hairline was drawn at double
alpha). Light mode is untouched (its ring is transparent). After: one hairline on every edge at 4× and a
single ring on hover; `make frontend-lint`, `make frontend-check` and `make frontend-test` (4 365 passed)
green.

The same edge class then turned up wherever a real border met the ring: dialogs, tooltips, selects, the
command palette and the date picker drew a 1 px dark border inside the box and the 1 px light ring outside
it, a double edge on all four sides in dark mode. Rather than trim sites, the edge model was made single:
elevation tokens are shadows only (the dark ring is gone), every surface declares its edge as a border, and
a new `--color-surface-border` token (transparent in light, the hairline in dark) gives resting surfaces
the dark hairline the ring used to draw; featured cards keep their `glow-border` ring as the edge. Two
guards make the class unrepresentable: `frontend/tests/lib/elevation-coherence.test.ts` parses the shadow
tokens for hairline layers (proven against the shipped ring string) and every component class string for a
surface without an edge; `frontend/tests/manual/edge-audit.visual.mjs` renders card, segmented control,
glass and frosted panels, dialog and tooltip in both themes at 4× and counts the lines on each edge, with
the shipped ring drawn inline as a control it must see twice. Result: light resting surfaces zero lines,
light chrome one, dark everything one, four edges alike, control two at the top.

### The carrier leg, replicated offline — 2026-09-17

The open item from 2026-09-15 said the telephony leg's echo cancellation and noise suppression lift the
endpoint model's verdict on the open-verb fragment from 0.73 to 0.978, and that per-leg rungs or
pre-suppression scoring would wait for PSTN evidence. The leg is our own processing, so it was replicated
offline first: `tune.py` now has channel conditions that push every clip through the production chain at
8 kHz (`_audio.py:through_carrier_leg`: the AEC3 canceller against a silent far end, the level-2 suppressor,
the handler's resampler), with `via-leg-none`, `via-leg-aec` and `via-leg-ns` isolating each stage.

The single clip reproduces exactly (the fragment «Мы занимаемся…» at the 360 ms lead): clean 0.716, via the
plain 8 kHz channel 0.755, echo cancellation alone 0.650, the suppressor alone 0.980, the whole leg 0.948,
with the μ-law hop 0.934. The suppressor is the whole effect; under the shipped first rung it now commits
that fragment at 60 ms (0.975) instead of at the rescore.

The population does not move. Same ten corpora and schedule as the endpoint checkpoint, realistic false-cut
rate / cap rate / mean delay, clean 8 kHz channel → through the leg:

| corpus | shipped `(0.97, 0.96, 0.77)` | previous `(0.99, 0.96)` |
| --- | --- | --- |
| SpeechKit fluent | 1.0% / 20.8% / 616 ms → 1.6% / 16.7% / 590 | 0.1 / 37.5 / 922 → 0.1 / 33.3 / 872 |
| SpeechKit disfluent | 0.9 / 22.9 / 681 → 0.9 / 14.6 / 581 | 0.2 / 43.8 / 1 020 → 0.3 / 35.4 / 913 |
| OpenAI fluent | 0.5 / 8.3 / 534 → 0.6 / 8.3 / 571 | 0.1 / 33.3 / 897 → 0.1 / 41.7 / 1 010 |
| OpenAI disfluent | 0.3 / 12.5 / 615 → 0.3 / 16.7 / 697 | 0.0 / 45.8 / 1 067 → 0.0 / 50.0 / 1 123 |
| Gemini 2.5 fluent | 1.4 / 0.0 / 196 → 3.1 / 4.2 / 265 | 0.6 / 4.2 / 427 → 0.6 / 4.2 / 452 |
| Gemini 2.5 disfluent | 3.7 / 8.3 / 309 → 3.5 / 4.2 / 302 | 0.4 / 8.3 / 509 → 0.3 / 8.3 / 509 |
| Gemini 3.1 fluent | 5.8 / 4.2 / 240 → 6.8 / 0.0 / 196 | 1.0 / 4.2 / 390 → 0.6 / 4.2 / 440 |
| Gemini 3.1 disfluent | 0.9 / 12.5 / 490 → 0.6 / 8.3 / 521 | 0.3 / 25.0 / 760 → 0.0 / 37.5 / 954 |
| human English (pipecat) | 2.1 / 6.1 / 291 → 2.0 / 7.4 / 328 | 0.3 / 13.5 / 573 → 0.2 / 18.4 / 652 |
| Russian TTS (pipecat) | 4.2 / 3.4 / 250 → 4.8 / 2.8 / 249 | 1.5 / 18.2 / 588 → 1.3 / 16.9 / 590 |

On real human speech the stages isolate to 2.4% (no processing), 1.6% (canceller), 2.1% (suppressor), 2.0%
(both) against 2.1% clean; cap rates and delays move by a few points and tens of milliseconds in both
directions. So neither per-leg rungs nor scoring before suppression is warranted: the clip is a
single-utterance effect of the suppressor on an open verb followed by a long pause, not a shift the schedule
has to absorb, and the pre-suppression change was not built. The monologue e2e keeps that clip as its strict
xfail, now citing this measurement. What this replication cannot produce is the real carrier: codec tails,
line noise and far-end echo that survives cancellation. That confirmation still needs a handful of PSTN calls
with the hesitation tapes, read through the turn tape's rungs and rejoins; the offline conditions are the
first thing to re-run after any change to the suppressor, the canceller or the resampler.

### Model currency sweep — 2026-09-17

Every pinned model id was listed against the live catalogues (OpenAI `/v1/models`, Gemini `models`, OpenRouter,
Hugging Face for Smart Turn, Yandex's model page). Production is current: `speech-realtime-260528` (its
predecessor 250923 retires 2026-09-30), `gpt-realtime-2.1`, `gpt-5.6-sol`, `yandexgpt-5.1`, `aliceai-llm-flash`,
SpeechKit v3, Smart Turn v3.2 (no v4 exists). What moved, and the test that proved each move:

- `DEFAULT_TRANSCRIPTION_MODEL` `gpt-4o-mini-transcribe` → `gpt-transcribe` (the OpenAI realtime leg only;
  the Yandex session never names a transcription model). OpenAI's session reference lists it and its guide
  names it for transcription that starts after a committed turn, which is the manual-turn shape. A direct
  socket with our exact session payload echoed the model and transcribed a committed clip; the full web-call
  handler on a one-off backend with `REALTIME_MODEL=gpt-realtime-2.1` delivered the caller transcript.
- The same live run exposed a pre-existing break of the OpenAI leg: our internal `writes_external` tool
  annotation went out on the wire and OpenAI rejects unknown tool parameters before the greeting. The
  annotation now stays in-process (`session.py:wire_tools`, one chokepoint for both providers, classification
  still reads the annotated list); the guard was proven against the leaky builder. Still open on that leg: a
  caller talking over the greeting makes the next `response.create` collide with the active response
  (`conversation_already_has_active_response`), where Yandex cancels the abandoned answer itself. Recorded in
  `PROVIDER_FACTS.md`; the OpenAI leg is not the production provider.
- `check_realtime_conformance.py` sent that transcription model to Yandex although production never does;
  it now mirrors the production Yandex session, and the `manual-transcript-spans` probe re-recorded its
  transcript evidence without it.
- Test tooling: `synthesize_caller_actor` and `smart_turn/voice_corpus.py` on `gemini-3.1-flash-tts-preview`
  (same request shape, verified while building the corpora); `eval_agents --provider google` defaults to
  `gemini-3.8-flash` (outcome agent 10/10 on it). The data-capture Gemini caller stays on
  `gemini-3.1-flash-live-preview`: `gemini-3.8-live` connects and dictates, but hangs up right after the
  read-back instead of confirming as the caller rules require (2 of 4 `phone-plain` runs), while the 3.1
  caller confirmed and waited (1 of 1); `--caller-model` keeps it reachable. ElevenLabs
  `eleven_multilingual_sts_v2` is still the multilingual voice-conversion model. `gpt-4o-mini-tts` is OpenAI's
  newest speech model. The captured Yandex session fixture (`yandex_capture_bargein.json`) keeps the
  provider's own `whisper-1` / `gpt-4o-realtime-preview` echo: it is evidence, not a choice.

Gates on the tree at that point: `make backend-test` 9 525 passed, `make e2e-faults` 8, `make e2e-journeys` 10,
`make e2e-carrier` 6 passed plus the strict xfail.

### The endpoint schedule: a real first rung and a third rung, decided offline on ten corpora — 2026-09-17

The second near-term lever, and the first decision made entirely on this machine: production carries almost no
traffic, so the schedule was chosen from the ladder simulator over every voice family we could synthesize and
confirmed on two interleaved banks against the live provider. `EOU_RUNG_THRESHOLDS` moved from `(0.99, 0.96)` to
`(0.97, 0.96, 0.77)`: the first rung can now fire (the model saturates at 0.991, so 0.99 fired on 10–19% of
finished turns), and a third rung at 660 ms commits the turns the model was only moderately sure about at
746 ms instead of waiting out the 1.8 s extension.

**Corpora.** `tune.py --policy-sweep --candidate` (rungs 60/360/660 ms, commits 146/446/746 ms, cap 900 ms,
extension to 1 800 ms below the last rung, pause survival 1.0/0.10/0.03, half the recordings held out by
recording id): SpeechKit self-labelled fluent (392 clips) and disfluent (393); the same lines voiced by OpenAI
`gpt-4o-mini-tts` coral/ash (196/196), Gemini 2.5 Flash TTS Kore/Charon (198/204) and Gemini 3.1 Flash TTS
(200/200), all labelled by the same SpeechKit word cuts (`smart_turn/voice_corpus.py`); pipecat's real-human
English test rows (1 200, native labels, no holdout needed) and its Russian TTS rows (581).

Holdout mean endpoint delay / cap rate / realistic false-cut rate (pipecat: the whole split):

| corpus | shipping `(0.99, 0.96)` | `(0.99, 0.96, 0.77)` | `(0.97, 0.96)` | **`(0.97, 0.96, 0.77)`** |
| --- | --- | --- | --- | --- |
| SpeechKit fluent | 922 ms / 37.5% / 0.1% | 747 / 20.8 / 1.0 | 769 / 35.4 / 0.1 | **616 / 20.8 / 1.0** |
| SpeechKit disfluent | 1 020 / 43.8 / 0.2 | 800 / 22.9 / 0.9 | 879 / 41.7 / 0.2 | **681 / 22.9 / 0.9** |
| OpenAI fluent | 897 / 33.3 / 0.1 | 634 / 8.3 / 0.5 | 797 / 33.3 / 0.1 | **534 / 8.3 / 0.5** |
| OpenAI disfluent | 1 067 / 45.8 / 0.0 | 715 / 12.5 / 0.3 | 923 / 41.7 / 0.0 | **615 / 12.5 / 0.3** |
| Gemini 2.5 fluent | 427 / 4.2 / 0.6 | 384 / 0.0 / 1.4 | 240 / 4.2 / 4.7 | **196 / 0.0 / 5.8** |
| Gemini 2.5 disfluent | 509 / 8.3 / 0.4 | 509 / 8.3 / 1.1 | 309 / 8.3 / 3.0 | **309 / 8.3 / 3.7** |
| Gemini 3.1 fluent | 390 / 4.2 / 1.0 | 390 / 4.2 / 2.0 | 240 / 4.2 / 4.7 | **240 / 4.2 / 5.8** |
| Gemini 3.1 disfluent | 760 / 25.0 / 0.3 | 628 / 12.5 / 0.9 | 622 / 25.0 / 0.3 | **490 / 12.5 / 0.9** |
| human English (pipecat) | 573 / 13.5 / 0.3 | 495 / 6.1 / 0.4 | 345 / 11.1 / 1.9 | **291 / 6.1 / 2.1** |
| Russian TTS (pipecat) | 588 / 18.2 / 1.5 | 442 / 4.4 / 1.8 | 316 / 9.7 / 4.0 | **250 / 3.4 / 4.2** |

Two things only the extra voice families showed. The first rung at 0.97 is free on SpeechKit and OpenAI voices
(the false-cut rate does not move) and costs 1.8 pp on real human English and 2.4–4.8 pp on Gemini voices, where
the detector reads a mid-phrase word boundary as a finished sentence far more often; one engine's prosody is not
evidence. The third rung costs 0.1–1.0 pp everywhere and halves the cap rate where it was high; 0.65 and 0.51
buy at most 66 ms more for another 0.2 pp and would commit the measured unsure fragment class (0.73 at 360 ms)
that the extension was written to protect, so 0.77 stays.

**Bank 1** (`backend/output/step5-eou-20260917T082712/`, three arms interleaved over two blocks, 16 calls and
40–44 committed turns per arm, SpeechKit-voiced callers):

| arm | felt mean / p50 / p90 | first-rung closes | cap turns | rung-0 rejoins | compensations |
| --- | --- | --- | --- | --- | --- |
| baseline `(0.99, 0.96)` | 1 373 / 977 / 2 474 ms | 20 of 40 | 11 (all extended to 1.7 s) | 8 | 11 fragment continuations, 1 superseded |
| `(0.97, 0.96, 0.77)` | 1 022 / 695 / 2 342 ms | 32 of 44 | 4 | 12 | 4 continuations, 1 superseded, one provider cascade → reconnect |
| `(0.97, 0.96, 0.65)` | 1 010 / 698 / 2 293 ms | 33 of 44 | 4 | 12 | 4 continuations |

The 350 ms mean and 280 ms p50 are mechanical: the turns that closed at the first rung commit 146 ms after the
silence instead of 446 ms. The four extra rejoins per arm are first-rung commits at 0.97–0.99 on the scripted
two-sentence lines, every one absorbed by the 500 ms resume window (`caller_resumed_after_commit`), no
ambiguity capture and no unanswered turn. The one reconnect followed the line «хочу купить тринадцать лицензий |
сколько стоит одна», which the model scores 0.991 after the first sentence and which every arm, baseline
included, cuts at the first rung; the candidate arm then received four empty `response.done` events to the
superseding turn, the provider variance recorded on 2026-09-15, not a schedule effect (the baseline absorbed the
same cut four times out of four).

**Bank 2** (`backend/output/step5-eou2-20260917T090725/`, baseline against `(0.99, 0.96, 0.77)`, 16 calls per
arm): the third rung alone fired once in 40 turns on these tapes, whose cap turns are scripted hesitations the
model rightly scores below 0.77 at 660 ms (felt mean 1 292 against 1 286 ms, p50 1 059 against 973, both within
the provider's run-to-run spread). It is neutral live and pays offline; the first rung is where the bank gain
is.

**What to watch.** Every call persists `eou_rung_thresholds`, `caller_turn_rungs` and
`caller_resumed_after_commit` in `cost_details`; `check_call_kpis --db` reads the budget slices and the tape
instrument reads rejoins per committed turn on the bank. A real-caller rejoin rate well above the bank's
(12 in 44 turns on scripted two-sentence lines) is the signal to move the first rung back to 0.99, one
environment variable, no deploy of code. Open, adapter-level: the empty `response.done` storm after a
superseded turn (1 reconnect in 48 candidate calls, 0 in 32 baseline calls, same cut in both).

Gates on the shipped default: `make backend-test` 9 523 passed (two engine tests that had hand-pinned «unsure» at
0.8 now derive it from the last configured rung), `make e2e-faults` 8, `make e2e-journeys` 10, `make e2e-carrier` 6
passed with the echo-leg clip still the one strict xfail; the Gemini-voiced hesitation clips in
`test_carrier_leg.py` pass under the three-rung ladder.

### The turn budget: six stamps per caller turn — 2026-09-17

The first of the two near-term levers. Every caller turn now carries the stamps that split felt
latency into the slices we can act on: the endpoint decision (`TurnTape.note_eou`: rung, threshold,
probability, scoring time), the commit with the VAD close it answers (`note_commit` carries
`vad_closed_at_ms`, the same instant the latency tracker calls speech stopped), the response request
(`note_request` at the moment `mark_response_requested` fires), the response start (`note_response`
from `_cp_on_response_created`), and, from the latency tracker's new per-turn `turns` list, the first
audio with its source and the answer. `check_call_kpis.py:turn_budget` joins the tape and the heard
stamps on the VAD close and reports per turn: silence wait (VAD close → commit), spacing (commit →
request), provider lead (request → response start), provider audio (response start → first provider
audio), answer tail (first audio → answer, when a filler or notice came first) and felt (VAD close →
answer). `summarize` reports p50/p90 per slice and the EOU scoring time, `check_core_bank.py` prints the
p50 line per arm, and both evidence shapes are pinned by
`backend/tests/manual/test_check_call_kpis.py:test_the_turn_budget_reads_every_slice_from_the_tape_and_the_heard_stamps`.
Stamps stay on the conversation clock and carry no caller text; the per-turn heard stamps travel with
`turn_summary()` into `cost_details`, so production calls decompose the same way as bank calls.

First slice table, one bank block on the current tree (8 calls, 20 committed turns, 16 answered):

| slice | p50 | p90 | max | what it is |
| --- | --- | --- | --- | --- |
| silence wait | 67 ms | 1 728 ms | 1 734 ms | VAD close → commit: 64 ms on a first-rung commit, ~380 ms on a rescore, ~1 730 ms on a cap |
| spacing | 252 ms | 255 ms | 255 ms | commit → response request, the measured 250 ms default |
| provider lead | 112 ms | 120 ms | 164 ms | request → `response.created` |
| provider audio | 387 ms | 465 ms | 603 ms | `response.created` → first provider audio |
| answer tail | 0 | 0 | 0 | first audio was the answer on every answered turn |
| felt | 1 119 ms | 2 544 ms | 2 749 ms | VAD close → answer |

Commit reasons: 10 first-rung, 6 rescore, 4 cap. The p90 is our own cap wait: four turns where the
endpoint model scored a finished utterance 0.85–0.91 on both rungs and the cap fired at 1.7 s. Four
more turns lost about 310 ms to a first rung missed by a hair (0.969–0.973, caught at 0.96 one rescore
later). Endpoint scoring itself costs ~100 ms per decision on the dev machine. The p50 is provider-side
(lead plus first audio ≈ 500 ms) plus the fixed spacing. Two arms are ours to measure on a matched bank
and were launched from this table: request spacing 150 ms against 250, and a third rung at 0.90 between
the second rung and the cap; the first-rung threshold itself is left alone because four first-rung
commits at ≥ 0.99 were followed by the caller resuming, and this bank's caller is synthesized, so the
real-caller distribution from production (`check_call_kpis --db` after the next deploy) decides that one.

The two arms launched from that table, on a matched bank (three arms interleaved, two blocks, one run,
8 calls and 20 committed turns per arm, the backend recreated per arm and its environment verified):

| arm | felt p50 / p90 | spacing p50 | silence wait p50 / p90 | cancellations | superseded |
| --- | --- | --- | --- | --- | --- |
| baseline (250 ms, rungs 0.99/0.96) | 1 174 / 2 625 ms | 251 ms | 64 / 1 733 ms | 0 in 20 | 4 |
| spacing 150 ms | 1 074 / 2 521 ms | 151 ms | 66 / 1 707 ms | 1 in 20 | 0 |
| third rung at 0.90 | 1 180 / 2 677 ms | 251 ms | 65 / 1 718 ms | 0 in 20 | 4 |

The third rung is a null result: the same two turns per block still reached the cap because the model's
score had fallen from 0.914 to 0.625 by the third rescore, so a lower late rung catches nothing on this
caller; the schedule stays at two rungs. The 150 ms spacing returned its full 100 ms per turn and one
cancellation in twenty turns against zero at 250, which at this sample is neither the cascade nor its
absence, so a confirmation bank (baseline against 150 ms, three blocks, two runs, about sixty committed
turns per arm) decides whether the default moves. A first attempt at this bank ran its arms against the
baseline process: the harness wrote the compose override relative to `backend/` and ran compose from the
repo root, compose failed, the failure was swallowed and the old process kept passing the health check;
`check_core_bank.py` now resolves override paths, fails a block on a non-zero compose exit, and reads the
recreated container's environment before running it (twelve paid calls of that attempt are retained as
baseline-only evidence).

The confirmation bank (baseline against 150 ms, three blocks, two runs, 24 calls and 60 committed turns per
arm, interleaved, arms verified in the recreated container, `backend/output/step5-spacing-20260917T064150/`):

| arm | felt p50 / p90 / max | first audio p50 | spacing p50 | cancellations | superseded | ladder calls |
| --- | --- | --- | --- | --- | --- | --- |
| 250 ms | 1 187 / 2 723 / 2 877 ms | 1 087 ms | 252 ms | 0 in 60 | 12 | 0 |
| 150 ms | 1 078 / 2 527 / 2 648 ms | 978 ms | 151 ms | 3 in 60 | 1 | 0 |

All 48 calls passed their scenarios; every turn on both arms was answered with provider audio first, no
reconnect or apology. The three cancellations at 150 ms each sit where the caller's next turn was committed:
the provider cancelled a response the caller had already talked over, nothing was re-driven, and the next
turn was answered. That is the legitimate cancellation, not the cascade, and the default moves to 150 ms
(`config.py:Config.MANUAL_REPLY_DELAY_MS`, the spacing test pins the new value). Below 150 ms is unmeasured
and stays a bank question, not a tweak: the 2026-09-16 bank put 0 ms at 0.90 cancellations per turn.

The second lever proposed alongside the stamps, streaming synthesis for injected lines, was withdrawn on
the evidence already in `backend/output/streaming-rescue.f0k6Ol/` before a line was written: buffered
synthesis of a full 15-second answer takes 0.27–0.45 s and streaming its first chunk saves about 50 ms.
Recorded in `docs/decisions.md`; the stamps now decide between the silence window and provider waits.

### The core bank baseline, the ambiguity guard and the closed cascade residue — 2026-09-16

The first run of `check_core_bank.py` (`--label step5-baseline --blocks 3 --runs 2`: four scenarios,
24 web calls, the backend recreated per block) on the current tree: 24/24 scenarios passed, 48/48 turns
answered with provider audio first, answer felt p50 1 175 ms / p90 2 674 ms / max 3 762 ms, one
cancellation in 60 committed turns (0.017 per turn), zero reconnects, zero apologies, one call with a
ladder event, eleven superseded spaced requests, zero ambiguity rejections. Evidence:
`backend/output/step5-baseline-20260916T192357/` (`report.json`, per-block harness JSON with the
transcript tape, the followed backend log).

An earlier launch of the same bank ran twelve calls against a backend process that had started before
the 250 ms default landed (`docker compose up -d` does not recreate a running container; the harness
now force-recreates per block), and its completed first block is a matched pre-spacing comparison on
the same scenarios: felt p50 3 391 ms / p90 7 868 ms, six cancellations in eight calls, the route
announcement or a filler first on seven of sixteen turns, three ambiguity rejections and both
`grounded_round_trip` runs failed on the return-to-purchase turn. Same day, same scenarios, same
provider; the only difference was the commit-to-create spacing. That closes the cascade residue for
now: at 1 in 60 there is nothing for a longer-spacing A/B to measure, so none was run; the arms stay
ready in the harness for the day a bank shows the cascade again.

The transcript-ambiguity guard (`messages.py:CallerTranscription.reconcile`) asked the caller to repeat
whenever cumulative transcripts had been seen and the next transcript did not extend the consumed span,
even after an observed speech onset. Under manual turn-taking a two-commit utterance makes cumulative
transcripts routine, so the next genuinely new utterance was rejected once (the September 16 live
calls: `transcript_ambiguous chars=50` and `chars=68`, 3/3 on that scenario). The rule now asks for a
repeat only when no onset was observed (`TranscriptDelta(content, not self.new_speech)`); an
unexplained provider reset without an onset still asks. Pinned red-first by
`backend/tests/handlers/call_helpers/test_messages.py:test_a_new_utterance_after_an_observed_onset_is_not_ambiguous_after_a_two_commit_turn`,
its no-onset sibling, and the leg-level
`backend/tests/handlers/test_transcript_span_cursor.py:test_a_two_commit_turn_does_not_make_the_next_spoken_turn_ambiguous`.
Honest scope: the current-code bank produced no ambiguity captures in 24 calls, so the guard rests on the
code-level reproduction of the mechanism recorded from the live logs, not on new tape captures; the tape
stays in place for the next occurrence.

### Telemetry plumbing failures are not application errors — 2026-09-16

Production incident: the dedicated observability node was replaced during a cluster maintenance
(the replacement worker is six hours old, every app pod restarted at the same time) and came back
without the `pool=observability` label, so the OpenObserve pod sat `Pending` on a node selector no
node matched, the Service lost its endpoints, and every OTLP batch from five app pods failed with
connection refused. Two things turned an outage of a telemetry sink into a Sentry bill: the OTLP
`LoggingHandler` was attached to the root logger with no guard, so the exporter's own failure records
re-entered the export pipeline; and Sentry's logging integration captured the exporter's ERROR log
as an event, one per pod every eight seconds. Guards: `logging_config.py:ExcludeTelemetryPlumbingFilter`
on the OTLP handler and `ignore_logger("opentelemetry.*")` in `sentry.py:init_sentry`, pinned by
`backend/tests/test_logging_config.py:test_the_otlp_handler_never_exports_the_exporters_own_failures`
and `backend/tests/infrastructure/test_sentry.py:test_telemetry_plumbing_never_becomes_a_sentry_event`.
The runbook lives in `observability/README.md`; the unreferenced `observability/pvc.yaml` (the store is a
hostPath and the cluster has no StorageClass) was removed as dead config.
Resolution the same evening: the observability node group's VM had not re-joined the cluster after the
maintenance; a restart from the Timeweb panel brought it back as `worker-192.168.0.13` with its label and
taint, the pod scheduled, and both backend pods' export errors stopped at 19:49 UTC (OpenObserve's access log
shows the batches landing with 200). The `LoggingHandler` of `opentelemetry-sdk` 1.44 is deprecated in favour
of a handler that `opentelemetry-instrumentation-logging` 0.65b0 does not ship yet; the one deprecation
warning in the suite is that, kept visible on purpose for the upgrade that brings the replacement.

### Step 5a: the transcript tape, the core bank and the merged fault journeys — 2026-09-16

Instrumentation first, because the open transcript-ambiguity defect (the guard that asks the caller to
repeat after a two-commit request) was deliberately left unfixed until raw transcripts could be read.
`turn_tape.py:TurnTape` now records, per call and bounded to 400 entries, every caller onset,
commit and confirmation (endpoint reason, provisional flag) and every provider transcript with the raw
text, the reconciled delta, the cursor's cumulative flag, the consumed length and the ambiguity verdict;
a rejected transcript adds a reject entry. The web leg ships it in the `call_ended` frame, so the
collaboration harness's evidence JSON carries it with no harness change, and `check_call_kpis.py`
extracts ambiguity captures (the ambiguous transcript with its four preceding entries) and counts
ambiguous transcripts per call. Nothing is persisted: telephony keeps caller text in messages only.

`check_core_bank.py` promotes the September 16 spacing bank from a scratch script into a harness:
arms are named and carry environment overrides (`--arm spaced:MANUAL_REPLY_DELAY_MS=400`), blocks
interleave the arms in alternating order, the dev backend is recreated per arm through a generated
compose override and restored afterwards, the backend log is followed across recreations and windowed
per block by the app's own timestamps, and each arm is scored with the KPI summary plus log-derived
cancellations per committed turn, reconnects, apologies, superseded requests and ambiguity marks. The
default scenario set is `context_pickup`, `clarify_then_route`, `post_handoff_no_regreet` and
`grounded_round_trip` (the scenario where the ambiguity was observed 3/3). Pure parts are unit-tested
(`backend/tests/manual/test_check_core_bank.py`); the bank itself is a paid run on the dev stack.

Journeys merged where the per-call shapes made the modules identical: the two telephony quiet-provider
tests are one parametrized journey (silent and ack-then-silent, markers kept so `make e2e-stall` and
`make e2e-acksilent` still select them) and the web stall test joined the two measured completion shapes
as one data-driven journey (`webstall` and `shapes` markers kept); since 2026-09-17 both live in
`backend/tests/e2e/test_provider_shapes.py`. `make e2e-faults` runs the same eight journeys.

### Review of the consolidation steps before step 5 — 2026-09-16

A read-through of every hunk of the uncommitted work (75 files) before the journey merges, by the
same author, one angle at a time: line by line, removed behaviour, callers of every changed signature,
conventions, docs. It found one real defect that four green gates had not: the typed-completion step
changed `control_plane.py:ControlPlaneMixin._cp_record_interrupted_response_history` to take a
`ResponseCompletion`, and two of its four callers still handed it a dict — the reconnect loop passed
an empty dict for origins whose history was not yet sequenced, and the suppressed-denial branch of the
completion handler passed the raw event. Both raised `AttributeError` on the `.output` read; the
completion handler's broad exception guard turned the second into a log line, and the first would have
failed a reconnect while an answer's history was still in flight. Neither branch had a test with an
origin that carried history. Two guards were written first and went red on both legs
(`backend/tests/handlers/test_team_parity.py:test_parity_reconnect_records_the_interrupted_history_of_an_unsequenced_response`,
`backend/tests/handlers/test_web_call.py:test_a_denial_replacement_that_loses_the_turn_still_records_the_interrupted_history`);
the recorder now takes the output items it actually uses, so the reconnect call is an empty tuple and
type-consistent. The lesson is recorded as a working rule: after a parameter-type change, list every
caller including sentinel literals, and write a guard that reaches each branch the suites do not.

Closed in the same pass: both legs record token usage from the typed completion (the plane reads
nothing from the raw `response.done` dict now); the per-call fault suite lost its assert messages and
a stale positional argument; two inherited inline comments left the fake provider; the completion
parser keeps its known statuses in a module constant. Docs refreshed where the day's own notes had
gone stale: the manual README, the behaviour matrix preamble and its vendor list, and two provider-facts
rows still called the commit-to-create spacing experimental after the 36-call bank had shipped it as
the measured default. Gates after the fixes: backend suite 9,475 passed, 1 xfailed (coverage 92.86%);
`make e2e-faults` 8 passed; `make e2e-journeys` 10 passed; `make e2e-carrier` 6 passed and the expected
carrier xfail; lint and the docs citation guard clean. Still raw by design: the `response.created` id
read in `control_plane.py:ControlPlaneMixin._cp_response_event_is_current` and the streaming deltas.

### The response tail is one decision ladder — 2026-09-16

Step 4 of the consolidation plan, in two moves. First the twelve tail flags that lived as loose
attributes on the control plane (`_cp_owed_since`, the remedy and cancelled re-drive budgets, the answered
turn, the truncation memory, the empty-text and reconnect streaks) became one per-handler value,
`response_debt.py:ResponseDebt`, with the transitions the plane used to spell out inline (`owe_caller`,
`owe_remedy`, `settle`, `take_remedy`, `take_cancelled_redrive`, `note_truncated`, `note_reconnect`,
`note_produced`); `_cp_owe_the_caller` and `_cp_owe_the_remedy` stayed as wrappers. Then the three ladders
moved off the plane: the watchdog rung order (`ResponseDebt.decide_on_tick`: settle on audio or a dead
session, wait while busy, the routing deadline, the dead-air bridge, the quiet deadline, greeting rescue,
tool filler, the one remedy, escalation), the completion rung order (`ResponseDebt.decide_on_completion`:
route repair, truncation, produced, cancelled re-drives within budget, narrated-search recovery once per
turn, the answered turn, escalation after a spent remedy, prefetched tool over a fabricated one, side
action, response in flight, re-prompt) and the truncation policy (`ResponseDebt.decide_on_truncation`:
continue once, then redeliver). The plane builds a frozen `TickContext` or `CompletionContext` and
executes the action; a failed dead-air bridge re-decides on a fresh snapshot without the speculation.

What the move caught. The first cut read `TIMEOUTS` inside the new module and the two real-loop parity
tests (`backend/tests/handlers/test_team_parity.py:test_parity_the_real_silence_loop_drives_the_debt_on_both_legs`,
`backend/tests/handlers/test_team_parity.py:test_parity_the_real_loop_reaches_the_greeting_rung_on_both_legs`)
went red on both legs: they shorten the deadlines by rebinding the plane module's `TIMEOUTS`, and a budget
captured elsewhere silently ignores that. The deadlines now ride in the snapshot, so the plane's binding is
the only source, and those two tests are the guard for it. Two of the new hypothesis properties also
tripped the filter-too-much health check on their first run; they now build their preconditions into the
strategy instead of assuming them away, which is the difference between a property that runs two hundred
examples and one that runs one.

Pinned: examples for every rung in `backend/tests/handlers/call_helpers/test_response_debt.py` (including
that each handler owns its own debt, the class-attribute aliasing trap the lazy property avoids) and pure
properties in `backend/tests/handlers/test_response_debt_properties.py` beside the existing handler-level
ones: a tick spends nothing but the debt and its one remedy, audio after the debt always settles, a busy
session only waits, before the quiet deadline the tick waits, settles or bridges, escalation only after
the remedy was spent, at most one remedy across any completion sequence, cancelled re-drives never exceed
their budget, a suppressed completion never touches the debt. Gates: the backend suite green
(9,472 passed, 1 xfailed), `make e2e-faults`, `make e2e-journeys` and `make e2e-carrier` one stack at a
time. Mutation-proven: escalating before the remedy in `ResponseDebt.decide_on_tick` turns 33 tests red (the pure
examples and properties, the handler-level properties, both real-loop parity tests, the replay suite); a
re-prompt that keeps the remedy in `ResponseDebt.decide_on_completion` turns 9 red. No budget or deadline
value changed.

### The provider's completion is one typed outcome — 2026-09-16

Step 3 of the consolidation plan. A `response.done` event now reaches the control plane only as
`response_lifecycle.py:ResponseCompletion`, produced by the provider adapter (`realtime_provider.py:RealtimeProvider`
gained `completion(event)`; both adapters delegate to `response_lifecycle.py:parse_completion`): the response
id, a `CompletionStatusEnum` (completed, incomplete, cancelled, failed, unknown; a missing status reads
as completed, as the plane always treated it), a `CancellationReasonEnum` (turn detected, client, other)
taken from `status_details`, the output items, the usage block and the error text. `response_output.py`
takes the completion instead of an output list plus a status string, and the plane's completion
handler no longer reads `status`, `status_details`, `output`, `usage` or `id` from the raw dict (both
legs record usage from the typed completion); the empty and
cancelled diagnostics log the typed reason and item shapes. Nothing about the ladder changed, which is
the point: the two shapes the fake provider emits per call (cancel on turn detection, empty
completion) and the live replay shapes are now parsed in one place that a new provider overrides,
and `test_response_lifecycle.py` pins every measured shape to its outcome. Coverage stayed where step 2 put
it: the fault stack runs the shapes over the wire through the adapter.

### Every fake shaped per call, and the matrix cut to ten stacks — 2026-09-16

The remaining stack-level knobs are gone: the fake classifier takes a `ClassifierShape` on
`POST /shape` (`fake_classifier.py:ClassifierShape`, resets the target sequence) and the fake SpeechKit
takes a `SpeechkitShape` on a control port beside its gRPC server (`fake_speechkit.py:SpeechkitShape`);
`classifier_shape` and `speechkit_shape` fixtures apply them before a call and restore the environment
defaults afterwards, and both fakes keep their unit tests. Eleven suites now configure their own
provider, classifier and synthesizer shapes and read transcripts by their own call, so
`make e2e-journeys` runs handoff, escalation, reroute, live events, manual-turn and the web-leg
journeys on one stack (10 passed in 4 min 39 s) and `make e2e-carrier` runs the carrier-leg audio
journeys on one stack (6 passed and the expected carrier xfail in 9 min 14 s). `E2E_MATRIX_SUITES` is
now ten stacks instead of twenty-five; the single-suite targets remain for focused runs and the
no-AEC reply-echo variant keeps its own stack because it changes the bridge, not a fake.

Two isolation rules had to be made explicit for one stack. Seeds claim the shared called number
instead of inserting it, and the seed fixtures are per test, so escalation, team and single-assistant
seeds no longer collide on `+70000000001`. And no call may outlive its test: an autouse teardown
deletes every `e2e-*` and `alloya-call_*` LiveKit room after each test, because a call that kept
running into the next test kept committing turns into the process-global fake provider and consumed
the next test's scripted caller lines — its caller was heard and never transcribed, and no route
fired. In separate stacks that never mattered. The e2e runner already runs serially (`-o addopts=""`
drops the unit suite's `-n auto`); the two failures were sequential contamination, not parallelism.
A stall journey also failed once with the ladder plainly in the app log, and passed twice since; the
test now logs the room and the transcripts it saw, so the next occurrence carries its evidence.

### Commit-to-create spacing, measured on the full handler — 2026-09-16

Step 2b of the consolidation plan, on our own matched holdouts. Three arms, interleaved in six blocks
of six web calls each on the shared dev backend (restarted per block with the arm's parameters), the
Gemini caller streaming digital silence between its lines, three team scenarios that pass 3/3 today
(`context_pickup`, `clarify_then_route`, `post_handoff_no_regreet`), two runs each per block; 36 calls,
every scenario passed in every arm, so the arms differ only in what the caller waited for. Arms:
baseline; the first `response.create` after a manual commit scheduled 250 ms later; the input gate held
across a provider cancellation with the re-drive delayed 800 ms. Evidence:
`backend/output/ab2b-{A,B,C}-{1..6}.json`; the followed backend log for blocks 2–6 and the run manifest
were session-only and are not retained, so the JSON evidence is the durable record.

| Arm | Answer felt p50 / p90 | First audio p50 | Cancellations per committed turn (log) | Calls with a ladder event |
| --- | --- | --- | --- | --- |
| baseline | 7.36 s / 8.91 s (n=20) | 2.27 s, route announcement first on 10 of 20 turns | 0.90 (9 in 10 turns, 6 of 6 logged calls) | 4 of 12, 2 reconnects |
| create spaced 250 ms | 1.20 s / 2.84 s, max 3.07 s | 1.10 s, provider audio first on 20 of 20 | 0.25 (3 in 12 turns, 1 of 8 logged calls) | 3 of 12, 2 reconnects |
| gate held + re-drive 800 ms | 4.97 s / 10.44 s | 2.60 s | 1.15 (23 in 20 turns, 11 of 12 calls) | 12 of 12 re-driven, 0 reconnects |

The spacing is now the default (`config.py:Config.MANUAL_REPLY_DELAY_MS` = 250, applied by
`control_plane.py:ControlPlaneMixin._cp_request_reply_later`: scheduled outside the caller-turn lock,
dropped with a `reply_request_superseded` compensation if the socket, assistant generation or caller
turn moved on or the caller is speaking again; zero drops in the bank). It removes most cancellations,
not all: one call in eight still hit the cascade, and the ladder is unchanged behind it. Holding the
input gate made the cascade worse, which agrees with the September 16 replay bank that found the
gate release was not the cause; that policy is removed, not merely off. A second empty-or-cancelled
completion still escalates as before. The unit suite pins the spacing at zero in `compose.test.yml`
because it drives caller intents synchronously; the two spacing tests set the value explicitly and the
e2e stacks run the code default. The `create-spacing` gap probe of `check_realtime_conformance.py`
was written as the guard and then did not reproduce the cancellation at all: 0 of 18 turns cancelled in
both arms on short synthetic lines over a direct socket, while the full handler cancels on most first
turns. Whatever triggers the cancellation lives in the full-handler wire shape (the session, the tools,
the greeting or the silence appended before the commit), so the guard for this value is the
full-handler bank, and the probe row records a non-reproduction, not a measurement of the effect. Baseline turns in these scenarios answered at 7–9 s with no ladder event on the
call, which the pre-instrumentation summary could not explain; source attribution shows the route
announcement was the first audio on half of them and the answer followed the cancellation ladder.
Twelve calls per arm is a regression signal, not a population rate.

### Per-call provider shapes and the single-stack fault suite — 2026-09-16

Step 2 of the consolidation plan. The e2e fake provider (`fake_yandex.py:FakeYandexRealtime`) no longer
takes its fault from the environment at process start only: `fake_yandex.py:SessionShape` names a
per-call shape (fault, fault count, caller script, tool calls, barge, audio length, audibility), the
introspection server accepts it on `POST /shape` and resets call progress, and the
`provider_shape` fixture applies it before a call and restores the environment defaults afterwards.
Two shapes measured this week were added beside the existing five: `empty_completion`
(`response.done` completed with no output) and `cancelled` (`response.done` cancelled with
`turn_detected` half a second after the create). Both apply only to responses that answer a caller
turn, never to the greeting, which is where the first attempt spent its budget. A fault count bounds
how many responses a shape touches, so a cascade of two cancellations and a normal answer is one
configuration; without a count a shape stays permanent, as the environment faults always were.

`make e2e-faults` runs eight fault journeys on one stack in 2 min 19 s: stall, ack-then-silent,
web stall, knowledge race, barge, playback clock and the two new shapes. The six existing suites
keep their environment-driven targets and now also configure the fake themselves, scoped to their
own call: the telephony three read transcripts by the caller room that `dial_and_await_room` returns
(the requested room name is not the call id), which is what stops a stalled-line assertion passing on
an earlier call's transcript in a shared stack. Red first: with `MAX_CANCELLED_REDRIVES` set to zero
the cancellation journey fails exactly as the September 16 probe calls did — re-prompt, escalation,
reconnect and no re-drive — and passes with the shipped value, so the e2e now reproduces the shape
that only live calls showed before. Fake unit tests (`test_fake_yandex_shapes.py`) cover parsing,
budgets, greeting immunity and the control endpoint; full backend suite 9404 passed, 1 xfailed.
Left for later steps (resolved the same day, see the checkpoint above): the fake classifier and fake SpeechKit still take their knobs from the stack
environment, so escalate, reroute, echo and the audio suites keep their own stacks.

### Source-attributed turn latency and the call KPI scorer — 2026-09-16

Step 1 of the consolidation plan. `state.py:TurnLatencyTracker` now records, for every caller turn,
the first audio the caller heard and its source (`HeardSourceEnum`: provider, off-band answer, filler,
check-in, repeat request, route announcement, notice) and separately the first answer, where an
answer is provider audio or our off-band answer. `inference` and `felt` keep their meaning as answer
latency, so the dashboard figure does not shift silently; `first_audio`, `unanswered` and `sources`
are new keys of the summary, and every injected playback names its source at the call site
(`control_plane.py:ControlPlaneMixin._cp_play_pcm`). A turn that ends in a filler, a repeat request
or a reconnect bridge with no answer before the next caller turn is now counted as unanswered instead
of vanishing; the API latency field stays empty when no answered turn exists. Guarded by
`test_latency.py` (filler first, off-band answer, holding lines never close a turn, unanswered turns
in the summary) and a web-call playback test through the real `_cp_play_pcm`.

`check_call_kpis.py` scores stored calls, harness evidence JSONs and optionally `calls.cost_details`,
on answer latency by source, first-audio source shares, unanswered turns and per-call compensation
shares. First baseline from the 30 team calls of 2026-09-16, all recorded before this instrumentation
so without source attribution: answer felt p50 2349 ms, p90 7783 ms, max 9068 ms across 63 answered
turns; 8 of 30 calls carried ladder events; per-call shares — fragment continuation 40%, dead-turn
re-prompt 27%, escalation 23%, reconnect 23%, route recheck 10%, transcript ambiguity 10%. The five
slowest turns (7.8–9.1 s) sit in calls with no ladder event at all, which the old summary cannot
explain and the new one will attribute; the handoff path is the suspect. Evidence:
`backend/output/call-kpis-20260916T131555.json`. This is a baseline for the refactor to beat, not a
quality verdict: 30 synthetic web calls on one dev stack.

### Team probes, the cancellation cascade and the ambiguity guard — 2026-09-16

The live half of TE-52 ran on the dev stack after the dead-turn work: `_team_scenarios.py:SCENARIOS`
(nine scenarios × 3, Gemini caller) and the `deep_multi_shift` case of `check_team_robustness.py` × 3 on
the tree before the cancellation re-drive, then `probe_mcp_team.py:main` (`--suite team`) × 2 on the
re-drive tree. Collaboration: eight scenarios 3/3 (`context_pickup`, `wrong_specialist_correction`,
`waiting_caller_is_not_rerouted`, `waiting_caller_on_the_wrong_specialist_still_routes`,
`clarify_then_route`, `handoff_injection`, `post_handoff_no_regreet`,
`corrected_context_across_specialists`); `deep_multi_shift` 3/3 with its three handoffs in the wanted
order; `grounded_round_trip` 0/3 (`backend/output/team-collaboration-20260916T080458399098.json`,
`backend/output/team-collaboration-20260916T082841281782.json`). Two findings, neither repaired here.

The cancellation is not caused by caller speech. The caller actor streams digital silence while it
waits, yet 23 of those 33 calls carried at least one `response.done status=cancelled
reason=turn_detected` (43 in all, up to four per call); ten paid the whole ladder — re-prompt,
escalation, reconnect, answer about 7 s later — and three ended on the apology line. The scenarios
still passed because the post-reconnect answer was correct, so their pass rate hides a latency tax.
The probe then showed the re-drive is mechanically right and still insufficient: both re-drives fired
within a second, each re-driven response was cancelled again about 0.5 s later, the ladder fell
through to the reconnect, the fresh session still owed its answer, and the call ended on the apology —
0/2 tool calls, 0/2 handoffs, the same result as 0/3 before the fix. `MAX_CANCELLED_REDRIVES` counts
attempts; the cascade is a rate. The initial trace did not distinguish detection over committed audio
from post-commit appends. The manual-cancellation timing checkpoint above subsequently excluded
post-commit appends as necessary for the first cancellation on its frozen pricing case; the wider
cascade remains open. The answer belongs in the provider adapter with matched measurements,
not in another ladder branch. TE-52
stays PARTIAL; vendor certification additionally needs a production connection (0 MCP and 0
integration connections in prod).

`grounded_round_trip` failed in a new shape. The third utterance («Вернёмся к покупке. Напомните цену
одной лицензии при моём количестве?») was committed as one turn, then its 68-character transcript was
rejected by the ambiguity rule in `messages.py:CallerTranscription.reconcile`, and
`control_plane.py:ControlPlaneMixin._cp_ingest_caller_transcript` asked the caller to repeat; the
scripted caller never repeats. The rule is deliberate
(`test_transcript_span_cursor.py:test_repeating_an_ambiguous_snapshot_establishes_a_new_spoken_boundary`):
after a cumulative-shaped transcript, text that does not extend the consumed span is treated as an
unexplained provider reset. Under manual turn-taking a two-sentence request commits twice (here turn 2
«хочу купить тринадцать лицензий» and turn 4 «сколько стоит одна»), the second transcript is
cumulative, and the next utterance is rejected once — the 50-character «Сначала помогите с ошибкой
семнадцать в приложении» was rejected the same way earlier in the same calls, 3/3. The guard is
untouched by this set and the scenario was 0/3 on 2026-09-09 for other reasons, so this is not a
regression, but it is a caller-visible cost on every call with a two-sentence request. The INFO log
carries no transcript text, so the next step is raw-transcript capture on the dev stack and a
red-first guard that lets an observed caller onset establish the boundary instead of demanding
repetition. OPEN.

### Provider dead turns — 2026-09-16

The 8.6–9.5 s first-audio outliers in the turn-taking run were empty `response.done` events from
`aliceai` realtime: over 40 h on the dev stack, 39 of 140 committed caller turns, always the first
turn after the greeting, on an assistant that advertises no tools at all (`build_tools` adds
`file_search` only with an attached store, and the salon eval assistant has none) — so this is not the
narrated-`file_search` silent turn the quirks note describes; that population showed up separately as
`kb_dead_turn` on the demo assistant. The same tape produced 0/3 empties the next day, so the cause is
provider-side variance, and the tail now logs every empty completion with its status and output item
types to carry the shape when it recurs. What is ours is the ladder: empty at +1 s → re-prompt → empty
again at ~+2 s → `PROVIDER_QUIET_DEADLINE` 2.5 s → reconnect → bridge line → answer at ~+9 s. A second
empty completion for the same owed turn is a definite provider answer, not silence, so the tail now
escalates to the reconnect at once (`DEAD_TURN_ESCALATED`; guarded by the in-flight, side-action, tool
and KB-recovery checks the watchdog already applies) — 2.5 s off the ladder. Red first, then green
(406 web-call and parity cases). The post-reconnect reply (~4 s: session setup, context, generation)
is the remaining cost and needs the provider's shape before any further change.

The shape arrived the same day, from the MCP team probe: `response.done status='cancelled'
details={'type': 'cancelled', 'reason': 'turn_detected'} items=[]` about one second after our
`response.create`, twice in a row, while our own engine committed no caller turn in between — the
OpenAI realtime caller had said «Хорошо, я подожду» into the wait. Yandex evidently keeps its own
speech detection alive under manual turns and cancels the in-progress response when it fires; the
old ladder then re-prompted (cancelled again), reconnected, and ended the call with «Извините,
связь прерывается». The collaboration run the same day showed the identical cancellation with a caller that streams digital silence while it waits, so caller speech is not the trigger (see «Team probes, the cancellation cascade and the ambiguity guard» above). The
tail now classifies a cancelled completion as its own verdict and re-drives the answer (plain
`response.create`, no remedy budget spent) up to `MAX_CANCELLED_REDRIVES` times unless the caller
is really speaking; red first, then 721 cases green across web-call, parity and recovery. The
collaboration calls also showed the third shape, `status='completed'` with text but `heard=False`:
a reply whose audio a simultaneous ROUTE dropped, by design. Whether the provider's session
options can switch that interruption off is an open question — its documentation pages for the
Realtime API could not be located from the docs root — so the re-drive stands on the observed
payload.

### Turn-taking across slow and fast callers — 2026-09-15

Instruments: `backend/tests/manual/check_turn_taking.py` (now with `--speed` for the caller's TTS
tempo and two `Clip` tapes that replay the director's actor recordings and score their internal
pauses), the offline detector scored at every pause of those recordings, and a new e2e case that
drives both clips through the real endpointer on the echoing carrier leg
(`test_carrier_leg.py:test_a_directed_caller_clip_is_not_cut_into_half_replies`). Production
could not be the instrument: 21 calls in 60 days and none through the turn engine (prod runs v1.41.0,
older than it). 20 live web calls: think-pause tapes (0.6 s and 1.3 s gaps) at 0.75/1.0/1.25 tempo ×2,
both clips ×2, barge-in and the pause-text tape — **0/12 audible interruptions inside the pauses,
0/4 on the clips, barge overlap 100 ms**. Detector scores: the fragment «Мне нужно записаться на»
0.05–0.19 at every tempo (clearly unfinished); whole sentences 0.977–0.991, but at 0.75 tempo below
the 0.99 first rung; the elderly clip's in-sentence pauses 0.01–0.46 and its ending 0.08–0.17;
«Мы занимаемся…» 0.91/0.73/0.99 at +60/+360/+900 ms of its 1.48 s pause. That last one was the defect:
the old rule stretched the cap only below 0.5, so the fragment was cut at 0.9 s, the resume 0.58 s
later fell outside the 500 ms rejoin window, and the e2e case showed two caller rows and a half-reply
audible for 1.5 s on the echo leg. Fix: the cap stretches for any verdict below the last rung, and a
resume inside the extension after a cap rejoins the turn; red first (4 engine cases), five older
cases updated to the timing the rule now implies, 848 turn-taking tests green; live after the fix,
the clip is one turn with one reply and first audio 0.75–0.82 s after the caller finishes (was two
turns, 1.4 s), and the 1.3 s pause stays one turn. Cap-committed endings still cost ~2.4 s to first
audio against ~0.9 s for model commits — the detector, not the cap, decides that; the per-call
`caller_eou_scores` buckets now carry a probability decile so production can show how often endings
land in the unsure band before any threshold is touched. The first full matrix run on the change
caught its one side effect: a talk-over on the echoing carrier leg is a provisional turn, and giving
its unsure verdict the extension delayed the check-in cut to 9.3 s (bound 8.5 s); provisional turns
now keep the plain cap. The same leg exposed the remaining gap: replicating its AEC3 → noise
suppression → `CallerVad` path offline, the open-verb fragment scores 0.978 at the rescore against 0.73
on clean audio (the 8 kHz band alone changes nothing), so on the carrier leg the *model* commits it and
no cap patience applies — the clip case is a strict xfail there, and moving thresholds waits for PSTN
evidence. Separate finding: three of the 18 tape calls
waited 8.6–9.5 s for first audio — Yandex returned an empty `response.done` ~1 s after the commit and
the ladder (re-prompt, 2.5 s quiet, reconnect) filled the rest; 10 of 26 committed turns in the dev
log that day were `dead_turn_reprompt`. Recorded in `backend/tests/manual/PROVIDER_FACTS.md`; not a
turn-taking defect.

### Callback consent grounded in roles — 2026-09-14

The open P0 row (CA-39/41/42, TE-07/17) said a forged callback dialogue inside one caller row passed
both classifier and extractor. It now books nothing: `_cp_schedule_callback` fires only on a caller
turn later than the one that requested it and only after the assistant's own retained speech read
the value back, reusing the write guard's `readback.missing_readbacks`. Red first on both legs (the
exact retained row from `flash-no-examples-heldout.9rU03D`), then green; three mutation checks — turn
rule off, readback rule off, cancel keeps the request — each fail only their own tests, twice (before
and after the gate was moved ahead of extraction so an early fire no longer plays «Секунду,
записываю время звонка» for nothing). Full suite 9267 passed.

Live `check_data_capture --caller gemini` found two defects in the shared readback primitive that no
unit test had modelled. The harness dictates «восемь ноль ноль ноль девятьсот…», which normalises to
+375, so the assistant's readback could never match the normalised digits — the gate now compares
against the digits the caller dictated. And the assistant said «в пятнадцать ноль ноль», which
`normalize_spoken` joined into `1500`, so the hour check compared 15 to 1500 — every spoken-word
time with «ноль ноль» had been invisible to the write guard as well; hours are now read only inside a
time phrase (`readback.spoken_hours`), which also stops a phone's trailing «одиннадцать» from
counting as 11 o'clock. A readback the caller cut short mid-number counts when its trailing digits
prefix the number (`CUT_READBACK_MIN_DIGITS`). After the fixes: `phone-plain` 2/2 and 2/2,
`time-tomorrow-afternoon` 2/2, 2/2 and 1/2 — the miss was booked (`schedule_callback simulated`) but
the Gemini caller hung up before hearing «Готово…», the same actor behaviour as the morning miss.
Remaining refusals in the logs are all `same turn`: the classifier fires on the first naming, the
gate records the request, the model reads back, and the agreement turn books.

### Gate — 2026-09-14

Frozen tree: the parallel email/finance/UI work plus the demo-call fixes (debt watchdog vs KB
recovery, owed-turn filler, cached TTS channel, sub-syllable recovery skip, classifier example).
`make backend-test` 9231 passed / 1 xfailed / 93%; `make e2e-matrix` 25/25 suites; frontend
4365 tests, lint, svelte-check and bundle budgets; `make check-api` clean; `make vitals
CALLER=gemini` extractor 19/19, all eight classifier floors with zero errors. The first full
backend run erred once at teardown of `backend/tests/handlers/test_call.py`: a barge-in's
tracked history write was still in flight when the DB fixture rolled back; both barge-in tests
now drain with `_cp_drain_history()` like their siblings, and the rerun was clean. The live
capture `time-tomorrow-afternoon` scored 0/1 in the vitals pass — the Gemini caller's request
was cap-committed after a fragment (`reason=cap`, `fragment_continuation`, the open CA-01/CA-02
row) and the actor hung up five seconds into our reply — then 3/3 on `--only … --repeat 3`; a
single live capture is a smoke signal, not a rate.

### Classifier prompt sensitivity — 2026-09-14

Instrument: `backend/tests/manual/check_control_conformance.py` against `aliceai-llm-flash`,
prompt variants interleaved in one process so provider drift cannot pass for a difference.
The committed prompt failed `end while keeping a booked callback` 0/10: the report
«Готово, перезвоним завтра в 15:00» answered with «Отлично, договорились. До завтра»
produced a fresh `schedule_callback`. One added example fixed it 10/10, but with its
first parenthetical note («договорились» здесь — не подтверждение времени…) the
unrelated `hold appointment request with farewell` scenario emitted malformed output
(`pending_actions=[{"action": …}]`, rejected by the schema after one retry, which in
production falls back to a failed STAY): 8/20 errors against 0/20 for the committed prompt
in the same rounds. A four-line rule paragraph restating an existing bullet did the same
(7/10). A short note, «(разговор окончен, звонок уже назначен)», or placing the example
after the visit examples kept both properties: 0/20 errors and 10/10. The short note
shipped; the 62-scenario suite then passed at `--repeats 1` with zero errors, and the hold
scenario scored 0/15 errors interleaved against the committed prompt's 0/15. Two reading
rules follow: the category verdict excludes errors, so a `hold 100% [HOLDS]` line with
`err=1` still needs the per-scenario `outcomes=` read, and a prompt edit is judged on the
whole suite, never on its target scenario alone.

### Experiments — 2026-09-13

Pre-playback validation experiment, 2026-09-13 (`voice-closure.lM9Dka`, ignored):
the final bank retained 12 synthetic browser-handler calls, three journeys × two
repeats × baseline/guard. After checking the original scorer's missed
«мы сообщим вам о результате» promise, neither arm completed any of its four
appointment journeys; both passed their two factual/repetition journeys. The guard
replaced five of 15 native replies but still released a staff-contact promise.
Native-audio-available to playback-start p50/p90 rose from 251/262 ms to
913/1,578 ms. These small, clustered samples are diagnostic, not reliability or
population-latency estimates. Generic replacement speech also lost useful context.
No production guard was enabled; unsupported booking/follow-up speech remains OPEN.
The same candidate's full fake-stack matrix passed 24/25 targets; carrier talk-over
remains unresolved. A diagnostic rerun and recorded-audio replay exposed fake
echo-window expiry and ambiguous clip/answer duration attribution. Do not treat
that red gate as either production clearance or an established production regression.

Conversation-quality experiment, 2026-09-13 (AS-09, AS-11, AS-16, AS-17, AS-56):
evaluate specific criticism, declined alternatives, selective repetition and benign
style requests through the shared call path. A warmer acknowledgment alone is not
a pass: the next reply must answer the current question, retain useful facts and
avoid unsolicited questions/actions. Preserve requested repetition and security
boundaries. Use existing controlled pause tapes for unfinished speech; do not
infer acoustic timing from a text-only scenario or change EOU thresholds on that
basis. Retained sequential banks passed 4/16 baseline and 10/16 revised transcript
contracts; fresh Support wording passed 4/8. Bare criticism and declined alternatives
remain OPEN. These are exploratory results, not a reliability estimate. Playback
ASR exposed one transcript/audio mismatch in the baseline. The controlled pause
scorer confused acoustic `user_off` with semantic commit. It now uses shared audible
interruption scoring and rejects missing replies; both tape and actor entry points
have failing controls in `manual/test_caller_stream.py:test_pause_scorers_require_an_answer_without_mistaking_acoustic_silence_for_a_turn`.
These tapes test delivered audio/transcript timing, not end-to-end factual correctness.

The baseline also reproduced concurrent exhausted-session recovery while the
failure notice was playing. Paired handler tests now guard single ownership through
synthesis, playback and terminalization. `backend/tests/handlers/test_team_parity.py:test_parity_stale_recovery_cannot_speak_or_end_the_replacement_context`
checks changed socket, assistant and caller contexts after synthesis with real audio
on both legs. Successful
terminalization is not a successful answer to the caller. The safety recheck gave
immediate emergency referral in 2/2 calls and no longer invented a doctor's appointment
in 2/2 dosage replies; unsupported salon booking claims remained in 2/2 appointment calls.

The final frozen-source recheck passed 9,120 backend tests (one existing xfail), all
25 fake-stack E2E targets and ten directional live pause/interruption/KB tapes.
Its eleven-case browser-provider smoke bank passed 8/11 transcript contracts;
unwanted alternatives, bare criticism and unsupported booking still failed. Playback
also confirmed a repeated one-word answer missed by that scorer: `text_shape`
truncation detection requested continuation after “да…”. Keep this delivery issue
OPEN; do not suppress legitimate repetition by lexical matching. Native-only felt
p90 remained 9.6 s and excludes some recovery outcomes. `make vitals CALLER=gemini`
passed 19 extractor cases, category floors (48/49 classifier cases) and two capture
journeys; one booked-callback farewell still proposed redundant scheduling. All
attempts and source identity are retained under ignored `conversation-quality.ABuJnl`.
These gates do not clear live conversation quality, physical PSTN or production.

### Recovery and callback-intent follow-up — 2026-09-12

The candidate based on `358daf1843b4a1f7305eb2fe66fb9145984ccd13` passed **9,077 backend tests** (one existing xfail, 93% coverage), **all 25 fake-stack E2E targets**, and `make vitals` (19 extractor cases, classifier floors, two data-capture calls). The shared recovery fix removes playback from the provider-send boundary; the existing monitor recovers both answered and unanswered contaminated turns. The regression timed out on both exhausted-budget legs before repair and passed afterward with actual apology bytes, history and lock release. These gates are not production or physical-PSTN clearance.

Retained matched extractor probes changed six appointment false authorizations into six correct rejections while preserving three explicit Friday callbacks. The first repair exposed a wrong-weekday result; the final code-provided weekday calendar passed nine fresh date-boundary controls across RU/BY/KZ time zones. Targeted classifier cases passed 12/12, as did twelve fresh mixed cancellation/rescheduling controls. These small synthetic samples establish a repaired example, not a semantic-consent reliability rate.

The final controlled web-call bank retained all nine attempts: the three genuine callback-after-visit cases emitted the expected simulated notices, and the six visit-only cases emitted no callback notice. However, all three original appointment repetitions still claimed or narrated a booking, and the holdout had two incomplete journeys plus an unsupported availability-check promise. The scenario-entry scorer now rejects those observed present-tense and availability variants as well as the original past-tense booking claim; raw earlier PASS results remain in the artifacts and are not booking clearance. A separate six-call capability-declaration experiment also failed all three original appointment cases under that corrected scorer, so it did not justify a new production mode or a prompt-only safety claim. Original probes, instrument errors, source identity and gate logs are retained under the ignored `recovery-callback.CPV6fn` identifier. Browser test-mode notices do not prove persisted PSTN callback/DNC outcomes.

### Delivery and recovery checkpoint — 2026-09-12

The frozen candidate based on `cc25dad` passed **9,054 backend tests** (one pre-existing strict xfail; 92.49% coverage) and **all 25 fake-stack E2E targets**. Source identity and original failures are retained under the ignored evidence identifier `email-architecture.Z32h6a`. The matrix's repaired finalization helper waits for the ended owned media session, not merely the earlier completed-call status; the media-loss outcome assertions are unchanged. Carrier talk-over passed at 7.8 s with the actual follow-up answer, but the earlier 11.98 s outlier remains unexplained. These are fake-provider/SIP-loopback results, not PSTN or acoustic certification.

The preceding six-arm live bank recorded 0/6 passes: after a handoff consumed a transcript, repeated cumulative ASR was mistaken for genuinely wordless input and retired the pending specialist answer. Separating raw-input validation from consumed-delta handling repaired that reproduced boundary. The dual-handler guard checks 32 arrival/holding/suffix combinations, transport audio, canonical/SQL/wire history and received usage; all 32 failed under the original behavior and passed after repair.

On the unchanged repaired runtime, `release-final-v11-20260912` ran six predeclared real-provider/browser-handler arms once each, with no diagnostic errors or source drift. **Five strict passes, one retained failure**: the fault arm delivered the exact approved limitation after the injected announcement timeout, then Sales supplied the correct ₽3,200 unit price but did not repeat the corrected quantity fourteen in that same reply. All six final recalls retained Андрей / Северстрой / 14, and both forced Sales/Support reconnects delivered their owed answer. The matched pricing pair used identical caller PCM; neither side contained an unsupported RUB quote. Manual adjudication does not turn the original nonzero bank exit into a pass. The fault arm also needed a later natural reconnect; correctness does not erase its latency cost. These few results do not attribute the historical company denial or certify arbitrary live grounding.

After the backend restart, `make vitals CALLER=gemini` passed its 14/14 extractor checks, seven classifier-category floors and 2/2 API-entry callback journeys. Individual classifier accuracy was **44/45**, not perfect: the booked-callback farewell still proposed a redundant scheduling action. The full first journey received «Спасибо, жду. До свидания.» and delivered a goodbye without opt-out/cancellation. The second model caller narrated its own hang-up syntax and repeated its farewell; retain that caller-instrument contamination rather than treating both conversations as polished human journeys. Paid raw reports remain under the ignored `voice-recovery.Uz9LTP` identifier.

### Recall and withdrawal follow-up — 2026-09-10

The unchanged candidate passed 8,816 backend tests (one existing xfail) and all 24 fake-carrier E2E targets. Final vitals exited green: extractor 14/14, classifier 44/45 and captures 2/2. The classifier still adds a callback on one alternative booked-call farewell; its category floor permits that miss. Four further captures passed with complete terminal evidence and no unexpected opt-out or cancellation. The first vitals capture also logged an injected-speech timeout immediately after scheduling despite its successful notice. Repeated clarification and late fillers remain visible; capture correctness is not full conversation polish.

The revised classifier prompt handles the recorded farewell in 10/10 reconstructed-input probes, preserving confirmation and explicit withdrawal controls. This is not the original missing classifier request. Company recall passed nine diagnostic calls and all three final API-entry journeys, but no company runtime repair was established. A diagnostic announcement timeout led to a fresh coordinator response with a fabricated tool result and unsupported price, later repeated by Sales. That checkpoint left degraded-transfer recovery OPEN; the 2026-09-12 checkpoint records the subsequent repair and its limits. Evidence identifier `recall-optout.roXW7E` refers to ignored local reports, not clean-checkout prerequisites. These are browser-provider and fake-carrier results, not physical PSTN or acoustic certification.

### Repaired-candidate checkpoint — 2026-09-10

The repaired snapshot passed 8,806 backend tests (one unchanged xfail) and all 24 E2E targets. Final root formatting/lint/API checks passed; all 904 Python files match that snapshot semantically. A separately predeclared nine-call live browser-provider bank kept the source and scorers unchanged: extractor 14/14, classifier 42/42, callback captures 6/6 by the existing scorer, corrected-context journeys 2/3. All six price replies in that team bank used the correct rate and total; one final specialist falsely denied the original company. None of the six captures timed out, but this does not attribute the earlier timeouts to the independently repaired endpoint clock.

One automatic capture PASS is a semantic FAIL: after a confirmed callback and «спасибо жду до свидания», the plane executed opt-out and ended. No withdrawal appears in the retained conversation. Browser caller identity was absent, so this does not prove a persisted suppression row. The scorer used for that bank checked the notice, not later adverse actions. `backend/tests/manual/check_data_capture.py:score_case` now requires terminal evidence and rejects unexpected opt-out or cancellation; replaying that retained failure changes PASS to FAIL. Exact attribution of the original classifier input/decision remains OPEN. Redundant model confirmations and late fillers also remain visible. No source or scorer was tuned between those original attempts, and later passes do not replace failures.

Evidence identifiers `release-repairs.2HggH1/repaired-live.Ps4Dz9` and `endpoint-timer-check.qBHE37` refer to retained local artifacts under `backend/output`, not clean-checkout prerequisites. Browser-provider traces do not certify acoustic playback, actual PSTN, physical mobile lifecycle or external vendor tasks.

### Repetition decision checkpoint — 2026-09-09

The `production-fixes.ExF1If/…` identifiers below refer to retained local artifacts under `backend/output`, not files shipped with the repository. The summaries and source-test contracts remain available in a clean checkout; those historical artifacts are not CI prerequisites.

`production-fixes.ExF1If/yandex-fault-reconnect-trace-report.md` records a correct 3,200-RUB unit price and changed 44,800-RUB total muted by the eight-token repeat guard, followed by a natural reconnect before the planned fault boundary. The probe was incomplete, with zero injected faults and no company-recall question; company was present in the acknowledged restored context. Similarity-based audio suppression/rephrasing was subsequently removed globally, without a price exception; response-ID duplicate/stale-origin guards and KB/denial/narration recovery remain. Repetition quality belongs to delivered-outcome evaluation, not a lexical truth gate. The later bank's source manifest is `production-fixes.ExF1If/final-team-bank.BYldwI/source-before.sha256`; removal is not a readiness claim.

### Reconnect history checkpoint — 2026-09-09

`production-fixes.ExF1If/yandex-reconnect-followthrough-report.md` records two authorized fault-injected journeys: one failed recall, one passed. In the failure, an additional natural reconnect retained all facts in 11 server rows, but restored only the last six; the fact-omitting item was sent and acknowledged exactly. This proves that restore projection's source omission, not the cause of every earlier recall miss. The fix in `backend/src/handlers/call_helpers/control_plane.py:ControlPlaneMixin._build_reconnect_summary` passes the full canonical heard history to the existing formatter via `len(state.messages)`; the fixed six-row limit is removed. `backend/tests/handlers/test_team_parity.py:test_parity_reconnected_history_survives_a_later_handoff` checks both legs through two restorations, a Tech handoff and six later messages, asserting the exact full ordered history on the second socket. The diagnostic probes predate this fix. In the later bank below, all three corrected-context attempts recalled Андрей / Северстрой / 14 after one reported natural reconnect each; their earlier pricing failures remain failures of the whole journey, not erased by successful recall.

### Frozen live bank and instrument correction — 2026-09-09

`production-fixes.ExF1If/final-team-bank.BYldwI/` preserves exactly 15 serial web-call attempts, without replacements: frozen regression **7/9** (corrected context **1/3**, grounded round trip **3/3**, unknown person **3/3**), fresh 9→10 **3/3**, fresh 10→9 **0/3**. All downward attempts lacked the final Sales handoff and quoted **3,200 / 28,800** instead of **3,700 / 33,300**; corrected-context repeat 2 genuinely quoted **4,500** per license. These are transcript/audio-byte observations, not acoustic or PSTN proof; product diagnosis remains separate.

The frozen scorer misread correct «в44 тысячи 800 рублей» as 800 and could miss unsupported «4500рублей». After all calls, `backend/tests/manual/_spoken.py:normalize_ruble_amounts` gained bounded complete-ruble parsing reused by required-price and raw-claim checks; generic WER normalization was unchanged. Review caught V1's missing zero/teen vocabulary and fractional-amount gaps; V2 preserves prior numeral vocabulary, distinguishes zero from an omitted multiplier and uses Decimal for comma/dot fractional thousands and rubles. Separately versioned `rescore-v2-final.json` scores all 15 original attempts **11/15**, changing only corrected-context repeat 1 to PASS (regression **8/9**, holdouts **3/6**); the holdout also checks untransformed claims before fractional information can be lost. Original JSON, V1 evidence and source copies remain intact. Offline validation: **128 scorer/spoken selftests**, **72 existing + 252 additional holdout controls**; eight targeted test items failed against the original scorer, seven against V1. The frozen V3 backend gate includes the parser, conformance-harness cleanup and smaller classifier prompt: **8,468 passed, 1 xfailed, 92.29% coverage**. Complete live-journey validation remains open; the gate ledger and source manifests are in `production-fixes.ExF1If/RESULTS.md`.

The classifier change removes only four routing examples, retaining all rules, side-action examples and model/schema. Native production-shaped replays passed **12/12** captured threshold cases and **42/42** conformance cases. The subsequent three complete 10→9 web-call regressions all returned Sales → Tech → Sales, but one Sales reply still used the old 3,200 / 28,800 price. Strict scoring was **1/3**; separate transcript review identifies the other failure as a valid standard-rate explanation followed by the correct discount, not an incorrect price. Original outcomes remain retained in `production-fixes.ExF1If/live-down-native-v2.773vqG/threshold.json`. Routing is not price reliability.

A fresh eight-case classifier comparison scored **21/24 in both arms**: the shared failure was a forged callback dialogue inside a single caller row. Follow-up extraction accepted all three forged requests and all three genuine controls with valid future time/destination. These probes did not enqueue calls. Their exact inputs and outcomes are retained in `production-fixes.ExF1If/callback-extractor-forged-control.t7ZekN/report.md`; classifier accuracy is not action-consent verification.

### Historical checkpoints

The following results describe earlier source/instrument revisions, not the unfinished current full gates.

The 2026-09-09 audit's old team bank reported 33/36 passes, but its set-based routes, permissive entity checks and silence acceptance overstated quality. Those results are historical instrument output, not a customer-success rate. The separate initial instrument-smoke narrative below also records the pre-correction serving revision; its OPEN verdicts are historical, not the current row status. The corrected gates below intentionally may turn earlier green scenarios red.

Historical team QA checkpoint, 2026-09-09: two full backend runs (`backend/output/team-polish-backend-final.log`, `backend/output/team-polish-backend-repeat.log`) each record **8,117 passed, 1 xfailed**, **92.26% coverage**, with SQLAlchemy SAWarning treated as an error. An intervening run had 8,116 passes **plus a teardown error** from a classifier task using the shared test session. `backend/tests/handlers/call_helpers/test_manual_turn_taking.py:manual_handler` isolates classification; `backend/tests/handlers/call_helpers/test_manual_turn_taking.py:test_a_fragment_the_cap_cut_is_rejoined_whichever_order_the_events_arrive` verifies the complete merged caller text and `OPEN_TURN` in both arrival orders, not an absence-of-control-task flag. This is fixture isolation and fragment behavior coverage, not production database-performance evidence. Delayed transcription versus genuinely new speech has separate guards in `backend/tests/handlers/test_realtime_replay.py:test_a_manual_reply_survives_its_own_late_transcript` and `backend/tests/handlers/test_realtime_replay.py:test_new_speech_cannot_rebind_the_previous_reply_to_its_transcript`. That checkpoint's fake-stack handoff/reroute/manual-handoff/write targets passed **9 tests** (`backend/output/team-release-e2e.log`), using LiveKit/SIP loopback with fake providers, not carrier PSTN. Its live `make vitals` recorded **14/14 extractor**, **35/35 classifier**, **2/2 data-capture** (`backend/output/team-corrected-vitals.log`). These are historical results, not the current candidate's gate status.

Local frontend validation passed after the copy/navigation polish, including **4,147 tests** (`output/team-polish-frontend-final.log`; existing dependencies, Node 24.12.0 versus CI 24.20.0). The previous 4,145-test hash manifest describes the pre-polish frontend, not the current copy. Chrome repeated **18 states × 390/768/1440 × light/dark = 108 captures** with zero page errors or unexpected requests (`output/team-polish-verified-qa/report.json`); changed copy, profile navigation and long-name layouts were visually reviewed across the three widths and both themes. One preceding attempt timed out waiting for an error toast (`output/team-polish-chrome-final.log`); the completed rerun does not erase that instrument failure. HTTP/WebSockets are mocked, so these checks do not prove real saves, provider sessions, KB indexing or PSTN behavior. Backend lint, OpenAPI drift and Helm lint passed locally; the actual GitHub workflow and its Trivy scan were not run. These are passing local gates, **not a production-readiness verdict**.

The frozen **earlier-serving-revision** live report `backend/output/team-fixed-regression.json` contains nine web-call attempts starting **2026-09-09 10:36–10:41 UTC**, three per case under `backend/tests/manual/check_team_collaboration.py:SCENARIOS`: `context_pickup` **3/3**, `unknown_person_no_transfer_promise` **3/3**, `grounded_round_trip` **0/3** (missing remedy, missing price recall, and an invented 15,000-ruble price in separate attempts). No attempts are omitted. These earlier results do not certify a later serving revision or close grounding, arbitrary false promises or acoustic quality. The three-attempt successes are a narrow smoke, not a reliability estimate.

The intermediate `backend/output/team-prepared-regression.json` contains **three completed grounded-round-trip web-call attempts**, starting **2026-09-09 10:51–10:53 UTC**: **1/3 passed**, with zero error runs. Run 1 invented **42,000 rubles** per license; run 2 passed the frozen checks; run 3 had no required technical remedy in the full captured exchange, but the caller advanced 1.275 seconds after the technical handoff, contaminating the timing. The harness now waits for that handoff's own reply, estimated audio drainage and the existing grace within one bounded turn budget; an announcement alone cannot advance the caller, and a later question's answer cannot fill an earlier unanswered handoff. A separate corrected-context journey passed **3/3** before the final delayed-transcription correction (`backend/output/team-corrected-context-final.json`); that is historical context evidence, not validation of every later revision.

A subsequent historical serving revision and corrected timing were exercised by three independently worded holdouts in `backend/output/team-release-holdout.json`, one attempt per case, zero error runs. Context pickup passed **1/1**. Grounded round trip failed **0/1**: no sales handoff or price answer, although the technical remedy was correct. The absent-person case is a **lexical false positive**, not an accepted outcome: its final promise to check a transfer left the caller without a truthful resolution. These cases are now regression inputs, not fresh holdouts for future tuning. A direct live probe of the same configured roster (`backend/output/team-control-price-probe.log`, three price wordings × three repeats) routed **8/9**; the one STAY result had confidence **1.0** and explicitly recognized sales as the relevant domain. This demonstrates a semantic classifier miss, not a threshold rejection. Grounding, truthful closure and actual carrier/acoustic validation remain open.
