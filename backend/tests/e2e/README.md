# Telephony e2e — real-services inbound test

Proves the inbound telephony chain end-to-end against the **real** production services with
**test data and fake provider seams**. No PSTN, no Exolve, no human. Run: `make e2e-telephony`.

The full-stack suites in `backend/tests/e2e/` are excluded from the default `make backend-test` by the
`pytest.mark.e2e` marker (`-m=not e2e` in `pyproject.toml`) — not by location. The heavy stack is the `e2e`
profile in the root `compose.test.yml`: real `app` (`uvicorn src.main:app`) + real `dispatcher` (the helm
command `uvicorn ...livekit_dispatcher:create_app`) + `livekit-server` + `livekit-sip` + `e2e-migrate` +
`e2e-runner`, on a Docker **bridge** net (stack configs in `stack/`, `use_external_ip: false`). `fake-yandex`
replaces realtime via `YANDEX_REALTIME_BASE_URL`; the classifier, injected SpeechKit and vendor seams are the
other fake services. Every fake starts in its code-level baseline shape (silent replies, a classifier that
stays, three-frame synthesis, an empty order book) and each test shapes what it needs through the control
endpoints — `provider_shape`, `classifier_shape`, `speechkit_shape` (reset at teardown) and
`forget_vendor_orders` — so the stack carries no per-suite environment and one stack runs every suite. `seed.py:_attach_price_list`
temporarily overrides the KB qualifier model with a schema-valid local result when
the KB backend is fake, preserving real normalization and ingest without a provider
request from the runner. The override restores on exit and is not applied to the paid
vector-store arm. Backend and dispatcher share the explicit
`LIVEKIT_BACKEND_BASE_URL`: Docker and Kubernetes derive it from the private backend service, while
`PUBLIC_BASE_URL` remains the public origin used in customer-facing links.

These suites are deliberately a **risk-triggered local gate**, not part of `make all` or CI. Run the narrow
target after changing the path it owns (telephony signalling, media teardown/playback, VAD, control-plane
recovery, provider protocol, recording or deployment wiring). Run `make e2e-matrix` when a cross-cutting
change spans several of those seams. This keeps the fast gate fast without pretending the expensive stack
has no value. The matrix is five stacks that run at the same time: `e2e-core`, `e2e-faults`, `e2e-journeys`,
`e2e-carrier-echo` and `e2e-carrier-monologue` partition the fake-provider suites by marker (`E2E_*_MARKERS` in the Makefile; `e2e-all` is
their union on one stack, sequentially, for a machine that cannot host five). The bridge no longer applies
server-side AEC; `e2e-replyecho` retains the engine's echo-rejection coverage without a duplicate switch arm.
Each stack is its own compose project with no published
host ports, and everything a stack writes through the `./backend` bind mount — the spoken ledger, the fake
knowledge store, the fake vendor's TLS certificate — lives under `backend/output/e2e/<project>/` (`E2E_STACK`),
because a fake that resets or re-mints a shared file would reach into a neighbouring stack. The matrix builds the
image once, prints one verdict line per stack and keeps a failed stack's log. Caller-driven tapes publish real
audio; there is no second server-VAD matrix pass.

`conftest.py:finalized_call` waits for the completed call and its ended media session,
then applies the caller's selection predicate. A completed status alone precedes
recording, accounting and analysis; it is not the final outcome boundary. Timeout
fails the wait rather than returning another call or an unsettled result.

Carrier echo journeys also wait for the warm-up answer's observed audio and its end
before measuring the idle check-in. `turn_tape.py:line_settled` requires audio
inside that caller-send window; an earlier greeting, transcript persistence or silence
alone cannot establish it. Missing answer audio fails setup rather than relabelling
a late answer as the check-in.

The talk-over journey binds its expected answer to the fake provider's latest
caller input item. Rejected echo responses still consume generated replies; their
counter cannot identify which text answered the caller. The fake retains response
identity, input identity and completion separately, and scorer controls reject a
reply belonging to an earlier input.

The paid grounding and concurrency probes share `conftest.py:seeded_kb_workspace`:
after their calls close, it removes its assistant store and knowledge documents through
the normal services, including on assertion failure. Container teardown alone cannot
clean provider-side resources. `_kb_probe.py:hits` reuses spoken-number parsing for
numeric targets; digit substrings and different Russian inflections are not price evidence.
`_kb_probe.py:heard_answer` waits for post-question receiver audio to settle and recognizes
that PCM: persisted text or the presence of some audio cannot establish a heard price.
Cleanup waits for owned media sessions to finish before removing their assistant and KB;
an unowned CONNECTING row from failed media admission cannot write late call history.

## Every suite, and what it is for

Each single-suite target boots its own stack and selects one suite by marker — a suite is a marker, not a
file: the carrier journeys (`echo`, `echotalk`, `monologue`, `replyecho`) live in `test_carrier_leg.py` and the
provider shapes (`stall`, `acksilent`, `webstall`, `shapes`) in `test_provider_shapes.py`. None of them run under
`make backend-test`. Regenerate this table from the Makefile's `##` help text when targets change.

| Target | What it proves |
| --- | --- |
| `make e2e-acksilent` | Ack-then-silent e2e: provider acknowledges the turn then dies; the caller must still be carried |
| `make e2e-monologue` | Monologue e2e: a caller hesitates through a 21 s request on the echoing carrier leg; the hesitations must not split the turn, the answer must arrive once, and nothing of ours may play while they hold the floor. |
| `make e2e-replyecho` | Reply-echo e2e: the fake model voices its replies on the echoing carrier leg; a silent caller must yield no caller turn and one utterance exactly one — the assistant never answers its own echo. |
| `make e2e-barge` | Barge-in e2e: caller interrupts a streaming answer; persisted history records the interruption before the caller's turn, without claiming the full answer was heard |
| `make e2e-chain` | Tool-chain e2e: one caller turn, lookup -> our follow-up turn -> the write lands at the vendor |
| `make e2e-concurrency` | Load probe: `CALL_CONCURRENCY` simultaneous inbound calls; requires distinct calls with recognized input and the grounded price recognized from each receiver's post-question audio. Repeated messages cannot cover missing calls. The local LiveKit RTC range has 101 ports, matching the production configuration's range size; SIP RTP remains a separate range. Real Yandex on a local SIP rig, not physical PSTN or production-capacity certification |
| `make e2e-echo` | Carrier-echo e2e: the caller's line mirrors our check-in back at 6 dB loss and the provider hears our own words; the clip must play through and we must never answer ourselves. |
| `make e2e-echotalk` | Carrier talk-over e2e: a caller speaks over our check-in on the echoing line; the clip keeps playing on sound alone, is cut only once their turn is confirmed, and what they said is answered. |
| `make e2e-escalate` | Real inbound call escalated to a human: nothing hangs up, the operator leg is recorded |
| `make e2e-handoff` | Team-handoff e2e: caller routing intent → fake classifier ROUTE → real mid-call swap |
| `make e2e-kb-grounding` | KB answer quality on the TELEPHONY leg against REAL Yandex (real spend): paired telephony-vs-web, same assistant, same window. The only check that the web-leg KB numbers transfer to a real SIP call |
| `make e2e-kbrace` | Knowledge race e2e: the provider narrates a search instead of answering; the caller must hear the KB answer within the dead-air budget. |
| `make e2e-live` | Live-event conformance: a REAL inbound call watched on the dashboard socket — proves Мониторинг is fed |
| `make e2e-manualturn` | Manual-turn e2e: real caller audio into the room -> bridge APM -> our endpointer -> commit -> answer. |
| `make e2e-manualhandoff` | Manual-turn routing e2e: real caller audio -> our endpointer -> classifier ROUTE -> specialist. |
| `make e2e-all` | Every fake-provider suite on ONE stack, sequentially |
| `make e2e-matrix` | The pre-release gate: `e2e-core`, `e2e-faults`, `e2e-journeys`, `e2e-carrier-echo` and `e2e-carrier-monologue`, concurrently, one stack each |
| `make e2e-core` | Telephony, media loss, transfer, write, chain and recording journeys on one stack |
| `make e2e-medialoss` | Media-loss e2e: the bridge is torn out from under a live caller; the call must record MEDIA_LOST, and a real hangup must NOT |
| `make e2e-playback` | Playback-clock e2e: a LONG answer must not trip the idle check-in while the carrier is still playing it |
| `make e2e-recording` | Recording e2e on its OWN stack: full ~31s call → mp3 → S3 → billed duration |
| `make e2e-reroute` | Two-turn caller tape: routes once, then a waiting caller must NOT be routed again |
| `make e2e-stall` | Stalled-provider e2e: caller speaks, model answers nothing → watchdog re-drives, reconnects, then ends |
| `make e2e-telephony` | Full telephony e2e: real backend+dispatcher+livekit, fake Yandex only (no PSTN/Exolve) |
| `make e2e-benchmark` | Turn-taking benchmark against real Yandex: the telephony noise bank per arm (alloya against a changed bridge or app, e.g. Yandex's own turn detection or another answer model), 20 calls per condition on concurrent stacks, one comparison report (`tests/manual/noise_bank/README.md`) |
| `make e2e-transfer` | Probe LiveKit teardown on a transferred SIP leg: does delete_room drop the bridged call? |
| `make e2e-webstall` | Web-leg stall e2e: drives the real /web-call socket against a provider that answers nothing |
| `make e2e-webbarge` | Web-leg barge-in over an INJECTED clip on the manual engine: the caller's voice must stop our check-in within a second |
| `make e2e-webturns` | Web-leg conversation on real decoded caller audio: a wordless commit during our answer earns no second answer |
| `make e2e-write` | Write-safety e2e: real writes hit a real (fake) vendor over TLS — dedupe, cap, read-back, unknown outcome |

## Shared-stack rules

`fake_yandex.py:FakeYandexRealtime._requested_reply` runs outside the receive loop: requests arriving while one waits for transcription are coalesced, rather than queued into extra replies. The wire guard is `test_fake_yandex.py:test_requests_waiting_for_the_same_transcript_are_coalesced`, based on `response-request-coalescing` in the provider facts. Server request arrival and delayed client response events are different timelines; a single pending bit in the production engine is not a proven replacement for response identity.

One stack runs a whole marker group, so every suite is written as if another suite ran just before it:

- Seed and claim the shared number right before dialing (the write and chain module fixtures do); a seed made
  earlier loses the number to the next claimant and the call reaches the wrong assistant.
- No call outlives its test: the autouse teardown deletes lingering `e2e-*`/`alloya-call_*` rooms, because a
  call that keeps committing into the process-global fake eats the next test's script lines.
- Shapes are per call and reset at teardown; state a fake accumulates is forgotten per module — the vendor's
  order book (`DELETE` on its introspection path) after the chain suite landed an order there.
- The test stack runs the product's silence timeout at `SILENCE_TIMEOUT_SECONDS=20` (prod default 30) so idle
  journeys settle sooner; a wait that must land inside or outside the idle check-in derives from
  `LIMITS.SILENCE_TIMEOUT` and `TIMEOUTS.IDLE_REENGAGE_LEAD`, never from literal seconds. The first single-stack
  run caught a 12 s listening window that now contained the check-in and a 35 s silent wait that the loopback
  operator leg's own watchdog ended.

What the fake provider «hears» on a commit: `caller_speech_present` looks at the committed audio — energy outside the fake voices' tones (120 Hz base; 700 Hz injected speech or 1100 Hz realtime reply) above a floor means a caller spoke. Only that evidence consumes the next scripted caller line. Without caller speech, a recent voiced reply or a clip in `FAKE_SPOKEN_LEDGER` supplies the echoed words; otherwise the transcript is empty. Expiry of `ECHO_WINDOW_S` cannot turn silence or unidentified echo into a caller sentence. Wire controls cover delayed greeting echo followed by real caller audio; the monologue suite requires one opening greeting and one answer. This deterministic stand-in is not a real-STT accuracy measurement.

Short transport probes also need plausible script lengths. `fake_yandex.py:DEFAULT_CALLER_SCRIPT` fits the 1.2-second caller clip without borrowing trailing silence; `test_fake_yandex.py:test_the_original_single_utterance_marker_still_works` checks that bound. Longer semantic scenarios supply their own speech. Do not relax production transcript plausibility to accommodate an impossible fake utterance.

`caller.py:caller_speech_pcm` decodes the frozen `caller-phrase.mp3` at the transport's rate. Recorded with SpeechKit v1, `filipp`, speed 1.0 on 2026-09-22: «Подскажите стоимость установки системы видеонаблюдения» (4.1055 s after decoding; recognition verified through SpeechKit at 8 kHz). Short transport probes use its opening; carrier talk-over uses the complete phrase. The old storage fixture `tests/test-audio.mp3` is an English whisper/ASMR demo, not a complete Russian caller question. The longer hesitation/echo tapes retain their dedicated recordings. `audio.py:speech_like_pcm` belongs to fake assistant voices, not the caller. Default-suite controls check the caller recording against the fake ASR discriminator at 8 kHz and 24 kHz, including mixed assistant echo.

Carrier talk-over compares the heard check-in end with the fake provider's emitted non-echo transcript timestamp, not the duration of the caller clip. A legitimate confirmed segment can interrupt before the complete question ends. The same test requires every emitted caller segment in ordered persisted history, matching confirmed-turn accounting, and the configured answer audio after caller speech; a later notice cannot substitute for the answer. `speaking_participant.py:CallerLine` retains received PCM and `turn_tape.py:tone_levels` separates the two fake voices even when the answer immediately follows the check-in without silence. Codec and scenario-entry controls protect that measurement. The fake's existing shape introspection exposes transcription evidence on the shared container monotonic clock. `test_turn_tape.py:test_carrier_talkover_checks_confirmation_and_the_complete_heard_journey` rejects raw-onset cuts, missing audio, notice substitution, talking over the continuation and lost caller rows. These are transport/control checks, not real-provider ASR or physical-PSTN certification.

## Runs in the default suite (no telephony E2E stack)

These checks use fake providers and do not start the telephony E2E stack. Ordinary pytest
still loads the root service-dependent fixtures and test-environment guard, so run them
with the isolated backend test services through `make backend-test`.

- **`test_fake_yandex.py`** — verifies `fake_yandex.py` (the offline Yandex realtime stand-in) emits the real
  event shapes and the `GREETING` transcript, that a scripted tool tape puts a `function_call` item in
  `response.done` and then speaks the turn that follows the app's `function_call_output`, and that a knowledge turn
  in a session declaring `file_search` answers in Max's two passes (`native_search`: a silent or spoken first pass,
  then an answer the fake creates itself; a commit cancels the silent search, a request during its own answer is
  dropped).
- The `YANDEX_REALTIME_BASE_URL` seam, covered by `tests/handlers/call_helpers/test_provider.py`.

## Layer 1 — signalling (`test_inbound_signalling.py`)

Provisions the inbound trunk + trunk-bound `--individual alloya-call` dispatch + a loopback outbound trunk (all via the
prod `LiveKitSipTrunkManager` SDK, no `lk` CLI), dials a real INVITE that re-enters as inbound, and asserts a
`alloya-call_<number>_*` dispatch room was created. Teeth: a stale/wrong trunk binding or room prefix (the exact
prod drift, see `project_inbound_dispatch_trunk_drift`) creates zero owned rooms → fail.

## Layer 2 — transcript (`test_inbound_transcript.py`)

The full answer chain: `INVITE → dispatch room → room_started webhook → real dispatcher → bridge →
/api/webhook/call/attach → real process_inbound_call → media-stream WS → fake Yandex greeting → Message row in
DB`. `seed.py` seeds workspace/trial-subscription/assistant(ASSISTANT_SPEAKS_FIRST)/ACTIVE-phone, committing
through `src.infrastructure.db.engine` directly so the rows survive the root conftest's rolled-back
`_override_db` session and are visible to the separate `app` process.

## Layer 3 — writes (`test_inbound_write.py`, `make e2e-write`)

The only e2e that reaches a **customer's external system**. `fake_vendor.py` is a retailCRM: it mints a
self-signed cert at container start, serves `POST /api/v5/orders/create` over **TLS on 443** under the compose
network alias `e2e.retailcrm.ru`, and exposes what it received on a plain-HTTP introspection port (9104) that
the test reads. Nothing in the client is faked or branched — `RetailcrmClient` pins
`https://<subdomain>.retailcrm.ru` and verifies the certificate, so the seam is the **network**: the alias is
that hostname here, and the `app` trusts the cert through `SSL_CERT_FILE` (public bundle **plus** this cert, so
no other https call loses its trust store).

One real inbound call drives `stack/write_tape.json` — the module fixture posts the same file to `fake-yandex`
per call and the test unpacks it, so the scripted `function_call`s and the expected effects cannot drift. Seven scripted
writes over one call cover: a declared write reaching the vendor with the caller's line injected server-side, an
identical repeat replayed from the ledger instead of rewritten, a value never read back aloud nudged **once**
and then let through, a write the vendor accepts and never answers settling as outcome-unknown and never being
retried, and `MAX_WRITES_PER_CALL` refusing the extra write while the call keeps talking. All five assert on
what the **vendor** received and what the caller was told — never on internal call counts.

## Layer 4 — live events (`test_live_events.py`, `make e2e-live`)

The only e2e that watches what the **dashboard** sees. A real inbound call runs while an authenticated client
sits on `/api/live/ws` — the same socket `LiveCallsStore` consumes — and the test asserts the frame sequence
(`active_calls` → `call_started` → `transcript_update` → `call_ended`), that the assistant's real greeting
arrives on it, and that every field path the store reads is still emitted. Before this layer the only live-WS
coverage was auth rejection, so a rename on the publisher side could have silently blanked Мониторинг.

The frames are also a typed contract: every `BaseLiveEvent` model (`src/schemas/live_events.py`, a `Literal`
`type`, wire fields required) is published as an OpenAPI component by `src/main.py:_openapi_with_live_events`
(`tests/test_main.py` fails when an event is missing or not discriminable), so
`frontend/src/lib/stores/websocket.svelte.ts:WebSocketEvent` is a union of generated types and a renamed or
removed field fails `make frontend-check` before any call runs.

It also owns `tapes/live_events.json`, recorded from a real call with `RECORD_LIVE_TAPE=1 make e2e-live` and
replayed against the real store by `frontend/tests/lib/stores/live-calls-tape.test.ts`. That tape is the wire
contract: the backend run compares its observed shape against it and fails on drift, and the frontend replays
it in the normal (Docker-free) suite. Hand-written frontend fixtures cannot keep the two sides honest on their
own — the tape immediately caught that `call_started` really carries `status: null`, a case no fixture had.

Note the **web leg emits no live events at all** (`WebCallHandler` never publishes them), so playground calls
are invisible to Мониторинг; this layer therefore runs on telephony, which is the production path anyway.

## Complementary: 2-DID prod canary (not in this dir)

Local e2e proves *our wiring*, not that Exolve routes the DID. `check_telephony_qa.py` codes the AI-to-AI form —
pass **two** owned DIDs (sidesteps the Exolve 400 on a single-DID self-call) and a deployed HTTPS API explicitly:

```shell
make manual M=check_telephony_qa ARGS="--base-url https://alloya.ru --caller-number +7... --destination-number +7... --scenarios happy_path"
```

Run it on demand against prod after a telephony change and alert on a non-zero exit — never on a schedule
(it dials a real DID and drives real models). The harness refuses localhost, identical DIDs, invalid scenario
verdicts and a failed restoration of the destination number's previous assistant.

## The live arm (`compose.e2e-live.yml`)

`e2e-kb-grounding` and `e2e-concurrency` answer QUALITY questions, so they swap the Yandex mock for the real
service: the override injects `YANDEX_API_KEY`/`YANDEX_FOLDER_ID` from the repo-root `./.env` (fails fast via
`:?` if missing — never commit values into the compose file) and points realtime/classifier/SpeechKit at the
real endpoints. Two landmines it also defuses, learned the hard way: `.env.test` pins `KNOWLEDGE_BACKEND=fake`
for BOTH `app` and `e2e-runner`, which hands the real model a `file_search` store id Yandex has never heard of
(both legs then honestly answer «нет такой информации» — a fixture miss that reads exactly like a KB defect),
so the override forces `vector_store` on both; and the app's `YANDEX_BASE_URL` must stay on `ai.api` (the
vector-store host), not `llm.api`. These two targets spend real money per run; everything else in this
directory stays on `fake-yandex`.
