# End-to-end call tests

Run `make e2e-handoff` for a single team conversation or `make e2e-telephony` for the inbound telephony suite. Both start an isolated local stack with the application and LiveKit, synthetic callers and fake external providers. The handoff test checks what the specialist was configured to do and what the backend recorded. A carrier call and audio heard on a handset require separate verification.

The full-stack suites in `backend/tests/e2e/` are excluded from the default `make backend-test` by the
`pytest.mark.e2e` marker (`-m=not e2e` in `pyproject.toml`) — not by location. The heavy stack is the `e2e`
profile in the root `compose.test.yml`: real `app` (`uvicorn src.main:app`) + real `dispatcher` (the helm
command `uvicorn ...livekit_dispatcher:create_app`) + `livekit-server` + `livekit-sip` + `e2e-migrate` +
`e2e-runner`, on a Docker **bridge** net (stack configs in `stack/`, `use_external_ip: false`). The subject is
the production `realtime_provider.py:CascadeProvider` and `cascade.py:CascadeSession`, with manual endpointing
on both legs. `fake-yandex` serves the selected model’s native Chat Completions through
`YANDEX_BASE_URL` and `SELECTEL_BASE_URL`, and forwards classifier requests to
`fake-classifier`. The test stack supplies placeholder credentials; model selection
stays identical to the application source. The paid overlay restores real endpoints
and credentials for both providers. `fake-speechkit` implements streaming STT, LiveTTS `StreamSynthesis` and
injected `UtteranceSynthesis`; `fake-vendor` owns the external write seam. No fake session emits application
lifecycle events: the native session owns them. Every fake starts in its code-level baseline shape (silent
60 ms native audio, a classifier that stays, three-frame injected synthesis, an empty order book), and each
test shapes what it needs through the control
endpoints — `provider_shape`, `classifier_shape`, `speechkit_shape` (reset at teardown) and
`forget_vendor_orders` — so the stack carries no per-suite environment and one stack runs every suite. `seed.py:attach_price_list`
temporarily overrides the KB qualifier model with a schema-valid local result when
the KB backend is fake, preserving real normalization and ingest without a provider
request from the runner. The override restores on exit and is not applied to the paid
vector-store arm. The seed runs the actual ingestion task and verifies attachment; full-stack
`e2e` tests keep committed task sessions visible to the separate backend. Ordinary tests
retain rollback isolation. Backend and dispatcher share the explicit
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
There is no `VOICE_ENGINE`, `REALTIME_MODEL`, STS websocket endpoint or server-VAD arm. Each stack is its own compose project with no published
host ports, and everything a stack writes through the `./backend` bind mount — the spoken ledger, the fake
knowledge store, the fake vendor's TLS certificate — lives under `backend/output/e2e/<project>/` (`E2E_STACK`),
because a fake that resets or re-mints a shared file would reach into a neighbouring stack. The matrix builds the
image once, prints one verdict line per stack and keeps a failed stack's log. Caller-driven tapes publish real
audio; there is no second server-VAD matrix pass.

Keep the host awake throughout media gates. Host suspension invalidates audio timing
and can leave LiveKit without an available routing node. On macOS,
`caffeinate -i -s make e2e-matrix` prevents idle/system sleep only while the command runs;
it does not alter persistent power settings. Retain interrupted runs as evidence, not
as a clean gate.

`conftest.py:finalized_call` waits for the completed call and its ended media session,
then applies the caller's selection predicate. A completed status alone precedes
recording, accounting and analysis; it is not the final outcome boundary. Timeout
fails the wait rather than returning another call or an unsettled result.

For a missed SIP playback deadline, keep the receiver audio through the original cutoff.
Before tearing down the isolated stack, export the finalized call with
`python -m scripts.scan_turn_tapes --call <call-id>` inside its app container and keep the timestamped app log alongside it.
The tape places recognition, retrieval and first released audio on one clock. Attributing a gap to a provider also needs request and response timing from that attempt.

Carrier echo journeys also wait for the warm-up answer's observed audio and its end
before measuring the idle check-in. `turn_tape.py:line_settled` requires audio
inside that caller-send window; an earlier greeting, transcript persistence or silence
alone cannot establish it. Missing answer audio fails setup rather than relabelling
a late answer as the check-in.

`speaking_participant.py:CallerLine.pace` uses the native source's one-frame queue
for backpressure, without a second sleep clock. Relative scheduling overshoot stretched
quiet PCM and accumulated echo delay. The keeper retains exact caller/echo samples,
source-owned cadence across stalls and drain after the final capture completes.
Submission and native output remain distinct from remote or physical playout.
Historical captures keep their original latency/failure verdicts rather than receiving
a blanket timing subtraction.
Overdue echo frames likewise retain their order, one per outgoing frame: a stall
must not compress an utterance into the sum of its samples. Queueing may lengthen
the observed echo delay; capture that delay instead of claiming a fixed physical path.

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
The noise-bank scorer retains that matcher for pattern/background diagnostics.
Grounded answers instead require whole-claim semantic assessment of independently
recognized receiver audio and persisted history. Its exact answer-clause references map
ASR word times to retained receiver frame clocks for separate useful onset/completion.
These are frame-quantized receiver estimates, not physical playout or perfect alignment.
Missing recognition, assessment or frame provenance cannot become a latency sample.
A completed call or `ASSISTANT_REQUEST` termination does not establish a successful
conversation: the scorer separately rejects `session_abandoned`, while preserving
successful recovery. Its existing runner keeper checks saved verdicts and cohort
failure with the real scorer; factual answers cannot conceal a failure apology.
Duration and run-count checks remain proxies, not word-aligned proof of complete speech
or causally identified background replies. Observation cannot settle before the existing
response window ends merely because a filler stopped. See the noise-bank guide for bounds,
versioned scorer calibration, unknown-cost treatment and historical result separation.
Its plan/scorer/fake-recognition controls run in the ordinary isolated backend
suite; only the real SIP journey carries the `e2e` marker and spends credits.
`_kb_probe.py:heard_answer` waits for post-question receiver audio to settle and recognizes
that PCM: persisted text or the presence of some audio cannot establish a heard price.
Cleanup waits for owned media sessions to finish before removing their assistant and KB;
an unowned CONNECTING row from failed media admission cannot write late call history.
Retired stores and orphaned uploaded files are included through their owned pending-deletion
handles. A failed deletion fails cleanup with retained resource references, rather than
letting stack removal hide it. Unexpected noise-bank capture exceptions stop further
dials and preserve the remaining planned attempts as unstarted. Pattern probes in v2
reports are diagnostics, not substitutes for whole-fact or heard-answer validation.

## Every suite, and what it is for

Each single-suite target boots its own stack and selects one suite by marker — a suite is a marker, not a
file: the carrier journeys (`echo`, `echotalk`, `monologue`, `replyecho`) live in `test_carrier_leg.py` and the
provider shapes (`stall`, `webstall`, `shapes`) in `test_provider_shapes.py`. None of them run under
`make backend-test`. Regenerate this table from the Makefile's `##` help text when targets change.

Handoff and silent-inbound keepers now also check the assertions formerly spread over
three duplicate calls: timely routing, changed specialist configuration and call-scoped
persisted greeting. Separate recording, write safety, recovery, carrier echo and transport
journeys remain distinct. Fewer dial attempts do not weaken their deadlines or justify
combining unrelated failure boundaries into one long conversation.

The silent-inbound call also owns signalling: a fresh correctly prefixed dispatch room
must appear within ten seconds after dialing, before its separate bridge wait. The
signalling-only call and its unused fixtures are removed. Browser scenarios share
`caller.py:send_web_audio` and `caller.py:send_web_silence`: exact 24 kHz PCM, 20 ms
pacing and an explicit stopping event, without sharing scenario state or scorers.
Provider-shape recovery requires every expected transcript line; published transcripts
alone do not establish acoustic intelligibility or device playback.
The startup-isolation control targets this keeper too and requires its file and
conftest import; pytest aborting against a retired path cannot satisfy the guard.

| Target | What it proves |
| --- | --- |
| `make e2e-monologue` | Monologue e2e: a caller hesitates through a 21 s request on the echoing carrier leg; the hesitations must not split the turn, the answer must arrive once, and nothing of ours may play while they hold the floor. |
| `make e2e-replyecho` | Reply-echo e2e: native LiveTTS replies on the echoing carrier leg; a silent caller must yield no caller turn and one utterance exactly one — the assistant never answers its own echo. |
| `make e2e-barge` | Recorded caller PCM interrupts a streaming native answer after receiver audio starts; persisted history records the interruption before the caller's turn, without claiming the full answer was heard |
| `make e2e-chain` | Tool-chain e2e: one caller turn, lookup -> our follow-up turn -> the write lands at the vendor |
| `make e2e-concurrency` | Load probe: `CALL_CONCURRENCY` simultaneous inbound calls; requires distinct calls with recognized input and the grounded price recognized from each receiver's post-question audio. Repeated messages cannot cover missing calls. LiveKit uses one private multiplexed RTC UDP port. The carrier-facing SIP RTP pool has 201 ports, matching the media VM. Real Yandex on a local SIP rig, not physical PSTN or production-capacity certification |
| `make e2e-echo` | Carrier-echo e2e: the caller's line mirrors our check-in back at 6 dB loss and the provider hears our own words; the clip must play through and we must never answer ourselves. |
| `make e2e-echotalk` | Carrier talk-over e2e: a caller speaks over our check-in on the echoing line; the clip keeps playing on sound alone, is cut only once their turn is confirmed, and what they said is answered. |
| `make e2e-escalate` | Real inbound call escalated to a human: nothing hangs up, the operator leg is recorded |
| `make e2e-handoff` | One team call proves manual speech admission, routing within 20 seconds, changed specialist instructions and the new specialist's idle check-in |
| `make e2e-kb-grounding` | KB answer quality on the TELEPHONY leg against REAL Yandex (real spend): paired telephony-vs-web, same assistant, same window. The only check that the web-leg KB numbers transfer to a real SIP call |
| `make e2e-kbrace` | Native retrieval reaches the Chat Completions request and the caller receives its KB answer within the retained two-second budget after transcription |
| `make e2e-live` | Live-event conformance: a REAL inbound call watched on the dashboard socket — proves Мониторинг is fed |
| `make e2e-manualturn` | Manual-turn e2e: real caller audio into the room -> bridge APM -> our endpointer -> commit -> answer. |
| `make e2e-all` | Every fake-provider suite on ONE stack, sequentially |
| `make e2e-matrix` | The pre-release gate: `e2e-core`, `e2e-faults`, `e2e-journeys`, `e2e-carrier-echo` and `e2e-carrier-monologue`, concurrently, one stack each |
| `make e2e-core` | Telephony, media loss, transfer, write, chain and recording journeys on one stack |
| `make e2e-medialoss` | Media-loss e2e: the bridge is torn out from under a live caller; the call must record MEDIA_LOST, and a real hangup must NOT |
| `make e2e-playback` | Playback-clock e2e: a LONG answer must not trip the idle check-in while the carrier is still playing it |
| `make e2e-recording` | Recording e2e on its OWN stack: full ~31s call → mp3 → S3 → billed duration |
| `make e2e-reroute` | Two-turn caller tape: routes once, then a waiting caller must NOT be routed again |
| `make e2e-stall` | Stalled-provider e2e: caller speaks, model answers nothing → watchdog re-drives, reconnects, then ends |
| `make e2e-telephony` | A synthetic carrier receives a queued customer-trunk call and checks the calling number and assistant audio. Inbound calls exercise rented, forwarding and existing dedicated routes on isolated lines. |
| `make e2e-benchmark` | Turn-taking benchmark against real Yandex: the telephony noise bank per native arm, 20 calls per condition on concurrent stacks, one comparison report (`tests/manual/noise_bank/README.md`) |
| `make e2e-transfer` | Probe LiveKit teardown on a transferred SIP leg: does delete_room drop the bridged call? |
| `make e2e-webstall` | Web-leg stall e2e: drives the real /web-call socket against a provider that answers nothing |
| `make e2e-webbarge` | Web-leg barge-in over an INJECTED clip on the manual engine: the caller's voice must stop our check-in within a second |
| `make e2e-webturns` | Web-leg conversation on real decoded caller audio: a wordless commit during our answer earns no second answer |
| `make e2e-write` | Write-safety e2e: real writes hit a real (fake) vendor over TLS — dedupe, cap, read-back, unknown outcome |

## Shared-stack rules

Recognition closes after the native continuation window; generation waits for its recognition and platform
admission. `fake_yandex.py:chat_completion` returns the actual streamed JSON sentence or non-streaming tool-call
and usage contract used by `cascade.py:CascadeSession.generate`; no Responses migration is assumed.
Scripted tools must be offered in the captured catalog. A chain advances only when its actual tool receipt returns; it cannot manufacture the vendor result. Native generation,
recognition and synthesis retain their individual costs rather than realtime aggregate tokens. Stalled
journeys derive their outer wait from `cascade.py:CASCADE_REPLY_TIMEOUT` and the shared reconnect budget;
the caller-visible recovery assertions remain required.
Each session can spend the initial request, `response_debt.py:MAX_CANCELLED_REDRIVES`
and one completion remedy. The outer wait covers every permitted session, without
extending the production deadline. The former ACK-then-silent case is retired:
native non-streaming generation has no acknowledgement seam, and it duplicated
the silent carrier journey exactly.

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

What the fake STT hears: `fake_speechkit.py:FakeRecognizer.RecognizeStreaming` collects bounded 24 kHz PCM,
then sends it to `fake_yandex.py:FakeYandex.recognize`. Energy outside the fake voices' tones (120 Hz base;
700 Hz injected speech or 1100 Hz native reply) above a floor consumes the next scripted caller line.
Silence never consumes a line. Identifiable voiced echo uses the spoken ledger; recorded caller speech wins
over mixed echo. Native final segments are per input, without Max's cumulative transcripts, implicit
commits or transcription-on-response behavior. Interrupted native speech is recognized from the delivered
synthetic prefix, with bounded word timings; generated text alone is not heard history. The existing
8 kHz post-transfer recognizer retains its partial/final protocol. This deterministic stand-in is not a
real-STT accuracy measurement.

Short transport probes also need plausible script lengths. `fake_yandex.py:DEFAULT_CALLER_SCRIPT` fits the 1.2-second caller clip without borrowing trailing silence; `test_fake_yandex.py:test_the_original_single_utterance_marker_still_works` checks that bound. Longer semantic scenarios supply their own speech. Do not relax production transcript plausibility to accommodate an impossible fake utterance.

`caller.py:caller_speech_pcm` decodes the frozen `caller-phrase.mp3` at the transport's rate. Recorded with SpeechKit v1, `filipp`, speed 1.0 on 2026-09-22: «Подскажите стоимость установки системы видеонаблюдения» (4.1055 s after decoding; recognition verified through SpeechKit at 8 kHz). Short transport probes use its opening; carrier talk-over uses the complete phrase. The local dashboard loops this clip for seeded recordings. The browser-call harness and storage tests use the same file. The longer hesitation/echo tapes retain their dedicated recordings. `audio.py:speech_like_pcm` belongs to fake assistant voices, not the caller. Default-suite controls check the caller recording against the fake ASR discriminator at 8 kHz and 24 kHz, including mixed assistant echo.

The quick-start recording uses the standard SpeechKit voice and a scripted question. Yandex describes permitted uses of generated audio in [the SpeechKit FAQ](https://aistudio.yandex.ru/ru/docs/speechkit/qa/general) and [section 5 of the service terms](https://yandex.ru/legal/cloud_terms_speechkit/ru/).

Carrier talk-over compares the heard check-in end with the fake provider's emitted non-echo transcript timestamp, not the duration of the caller clip. A legitimate confirmed segment can interrupt before the complete question ends. The same test requires every emitted caller segment in ordered persisted history, matching confirmed-turn accounting, and the configured answer audio after caller speech; a later notice cannot substitute for the answer. `speaking_participant.py:CallerLine` retains received PCM and `turn_tape.py:tone_levels` separates the two fake voices even when the answer immediately follows the check-in without silence. Codec and scenario-entry controls protect that measurement. The fake's existing shape introspection exposes transcription evidence on the shared container monotonic clock. `test_turn_tape.py:test_carrier_talkover_checks_confirmation_and_the_complete_heard_journey` rejects raw-onset cuts, missing audio, notice substitution, talking over the continuation and lost caller rows. These are transport/control checks, not real-provider ASR or physical-PSTN certification.

## Runs in the default suite (no telephony E2E stack)

These checks use fake providers and do not start the telephony E2E stack. Ordinary pytest
still loads the root service-dependent fixtures and test-environment guard, so run them
with the isolated backend test services through `make backend-test`.

- **`test_fake_yandex.py:test_native_session_runs_streaming_recognition_generation_and_synthesis`** — real
  native provider/session against local HTTP and gRPC servers; recognized caller text reaches Chat Completions,
  streamed LiveTTS produces the configured audible PCM, and stage usage remains known.
- **`test_native_tool_chain_consumes_the_actual_result_before_proposing_the_write`** — the native session's
  tool result reaches the next generation; the write follows the lookup without another caller input.
- **`test_native_cancellation_keeps_only_delivered_audio_and_drains_the_session`** and
  **`test_native_teardown_closes_uncommitted_recognition`** — interrupted synthesis and open recognition drain.
- **`test_fake_yandex_shapes.py:test_the_native_chat_completion_is_readable_by_the_real_sdk`** — the real SDK
  validates tool-call arguments and usage. Shape controls reject obsolete STS knobs and
  undeclared tools. Acoustic controls retain caller-versus-echo discrimination at 8/24 kHz, transcript
  plausibility, distinct follow-up answers and silence that cannot consume the script.
- **`test_caller.py`** — exact browser wire bytes, final partial frames, 20 ms pacing,
  event cancellation and bounded silence driving, without a browser or provider call.
- **`test_kb_probe.py:test_concurrency_outcomes_cannot_count_duplicates_or_the_wrong_speaker`** —
  unique call identity and speaker-scoped grounding. This cheap scorer control is no
  longer skipped behind the paid concurrency marker; the actual load probe stays paid.

Removed Max-only contracts have no native counterpart: websocket handshakes/drops, assistant item content
types/deletion acknowledgements, request coalescing, implicit commits, cumulative ASR reissues, unsolicited
second search passes and vendor-origin spontaneous cancellation. Their baseline remains in Git. Outcome
keepers are `test_carrier_leg.py` (echo, talk-over, monologue), `test_web_conversation.py` (wordless input),
`test_inbound_barge.py` (real interruption/history), `test_provider_shapes.py` (bounded recovery),
`test_web_kb_race.py` (native retrieval/delivery), `test_inbound_chain.py` and `test_inbound_write.py`
(receipt order, dedupe, read-back, unknown outcome and cap). Signalling, recording, media loss, human
transfer, live-event and handoff journeys remain full-stack guards. `test_inbound_recording.py` also checks
persisted known generation/synthesis `CostEvent` sources and absence of the removed realtime aggregate
`cost_details.usage`.

The native seam port does not certify unrun stack journeys. Integration must reconcile behavior-matrix citations,
and remove `provider_turns`/`provider_raw` benchmark arms from the Makefile. Those arms disabled caller voice
events and have no native equivalent. `benchmark_backends.py:answering_with` changes the existing native
generator's model constant for the retained answer-model comparison; it introduces no production setting.

The scoped simulation port uses `tests.handlers._simulation:simulate` with the actual native session on
both legs and fake external recognition, Chat Completions and streaming synthesis. The suite still sweeps
200 seeds per leg; the CLI keeps its default 1000 seeds per leg and exits nonzero for every finding. Neither
`OPEN_FINDINGS` nor a legacy-engine/cancellation flag remains. `Scenario.seed_draws` and
`KnowledgeTiming.seed_draw` retain the old sampler slots only to preserve caller/timing trajectories; they
do not inject the retired Max fault distribution. Admission, recognition, canonical history, captured
origin, complete codec words, interrupted history and actually drained audio remain separate hard gates.
The seven named native trajectories, delayed/overlapping-word and carrier-continuation seeds, replay-cursor,
dropped-intake, failed-synthesis, terminal-disconnect and current-question controls remain in
`test_control_plane_simulation.py`. Mechanism-only STS controls for cumulative reissues, unsolicited search
passes, vendor item deletion, websocket-drop accounting and coalesced requests are retired with their
runtime; original caller seeds remain native outcome checks, not proof that Max wire faults were replayed.

## Layers 1–2 — signalling and transcript (`test_inbound_transcript.py`)

The silent inbound test checks platform dispatch, the greeting, the idle check-in and the final call journal.
`test_sip_carrier.py` exercises the authenticated SIP enrollment and dial endpoints with a Taskiq worker.
The separate carrier refuses an incorrect password, then accepts a fresh dial after rotation and checks the received calling number and two-way audio. Compare both journal records with answered-call analytics and the refused call’s billing fields.
For inbound delivery, the harness seeds already-assigned rented and forwarding receiver DIDs and an existing
dedicated customer binding. It checks two-way audio, the assigned assistant and rejection on the wrong trunk.

The full answer chain: `INVITE → dispatch room → room_started webhook → real dispatcher → bridge →
/api/webhook/call/attach → real process_inbound_call → media-stream WS → native generation and synthesis → Message row in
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
per call and the test unpacks it, so the scripted `function_call`s and the expected effects cannot drift. Eight scripted
writes over one call cover: a declared write reaching the vendor with the caller's line injected server-side, an
identical repeat replayed from the ledger instead of rewritten, two attempts with an unread value both
refused without vendor access, a write the vendor accepts and never answers settling as outcome-unknown and never being
retried, then a third admitted write and `MAX_WRITES_PER_CALL` refusing the extra write while the call keeps talking. All five assert on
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

The local suite covers the media path inside LiveKit. To verify a new rental at Exolve, read back its route with
`number/v1/GetAttributes`, then run `check_telephony_qa.py` against the deployed HTTPS API. Use the configured
platform caller ID and a **different, company-owned test DID** in the QA workspace as the destination. Exolve has
rejected a same-number call with SIP 400. A call between two numbers on the same trunk still needs carrier verification.

```shell
make manual M=check_telephony_qa ARGS="--base-url https://alloya.ru --caller-number +7... --destination-number +7... --scenarios happy_path"
```

The harness temporarily assigns the destination to a test assistant, matches the inbound call by both numbers and
checks the conversation. Use a dedicated destination so the public demo keeps its own assistant.
Run it on demand against prod after a telephony change and alert on a non-zero exit — never on a schedule
(it dials a real DID and drives real models). The harness refuses localhost, identical DIDs, invalid scenario
verdicts and a failed restoration of the destination number's previous assistant.

## The live arm (`compose.e2e-live.yml`)

Four targets use billable provider services by default: `make e2e-kb-grounding`, `make e2e-concurrency`, `make e2e-noisebank` and `make e2e-benchmark`. The [Makefile](../../../Makefile) lists them in `E2E_SPEND_SUITES`. Leave `E2E_LIVE` unset to run the ordinary telephony suite with fake services. Any nonempty value selects the live overlay.

The live overlay requires `YANDEX_API_KEY`, `YANDEX_FOLDER_ID` and `SELECTEL_API_KEY` from the environment or the repository-root `.env`. It sets `KNOWLEDGE_BACKEND=vector_store` for the app and runner so the fixture is indexed and searched by the same backend. Yandex vector search uses `https://ai.api.cloud.yandex.net/v1`. Check the chosen benchmark arm and its judge credentials before a paid run.
