# Manual harnesses

The reconnect-channel scorer checks fixture answers, not general semantic correctness. Opening-hours success requires an affirmative statement, not a bare «да», lookup narration or a denial (`test_reconnect_channels.py:test_sunday_denials_and_lookup_narration_are_not_answers`). Historical counts made before that guard are not current certification; retain the transcripts when rerunning.

`make e2e-identity` exercises logged-out, existing-account, already-member,
expired-invite, and zero-membership onboarding in a real browser against the
local stack. It uses deterministic temporary users, cleans them on exit, spends
no provider credits, and intentionally stays outside `make all`/CI.

Run-on-demand checks against **real** services — the real model, the real telephony leg, the
real dev stack. These live harness entry points run explicitly, outside ordinary pytest and CI.
The `test_*.py` scorer and caller selftests in this directory are collected by pytest and
fake external providers. Ordinary pytest still requires the isolated backend test services
and passes the root test-environment guard; development data is not a pytest target.

```bash
make manual M=<harness> [ARGS="..."]
```

`make manual` with no `M` prints a pointer back here. Output is unbuffered, so long runs stream.

The local seed login is `demo@alloya.ru` / `DemoPass0+` for a newly created account.
`make seed` uses `CONFIG.EMAIL_DEMO` and the account's first workspace, matching ordinary login.
It preserves existing passwords and refuses production before storage or database writes.
Existing `get_auth_headers` and `AuthHeaders` accept explicit credentials; `select_workspace`
selects a specific accessible workspace and retains that choice after token refresh.
Use that selection when a check needs isolation or the canonical public demo. No separate QA
identity or QA credential environment variables are required. Previously seeded data and phone
links remain in their original workspace; they are not transferred to the demo account.

An isolated RU source bundle includes runtime assets as well as Python files. Before paid calls,
construct the speech gate, caller-presence model and noise suppressor from that bundle and verify
the selected arm's provider, source and bridge hashes. A completed call whose final metadata
check fails retains its original verdict; reconcile captured evidence separately instead of
silently rerunning it or counting the instrument failure as model behavior.

`make vitals` runs callback extraction, five native journeys and two live data-capture calls. The native journeys cover ordinary and pressured price qualification, an unavailable booking, a callback and a question alongside a callback. The pressure case checks the transcript and a separate transcription of receiver playback.
Native artifacts are retained under `backend/output/vitals.*/bank`. There is no application-engine
switch; backend and dial workers must run the same native release. All three steps spend provider credits.
On a fresh isolated stack, verify the demo workspace’s outbound trial with `services/billing.py:can_workspace_make_calls`. The positive callback journeys require calling minutes even with a synthetic destination.
The extraction probe uses the handler's complete-request deadline, including validation retries;
timeouts and provider errors fail their case without abandoning the rest of the declared bank.
On an isolated QA stack, run extraction before starting a worker with queued post-call jobs.
Fraud classification shares the callback model and its traffic can exhaust the deadline even
after the extractor has sent its request. Measure that overlap separately when testing load.
Older extractor pass counts without this bound establish semantics, not in-call timeliness.
The synthetic extractor probe retains complete structured outputs. On failure it also retains the SDK message trace, including rejected arguments, retry causes and received usage, under `EXTRACT_FAILURE`, followed by the exception chain so connection and response timeouts remain distinguishable. Malformed output and invalid source citations must not collapse into an unexplained retry-exhaustion label. These traces contain only the probe’s synthetic fixtures. It checks active destinations and exact confirmation sources; inactive destination labels cannot change a withdrawal, while retained inactive terms still fail. Preserving an existing callback permits either active or confirmed interpretation, with unchanged term/source checks. Number-only confirmation remains a semantic failure even when the handler correctly requires a full read-back. Raw model scores, persisted bookings and heard delivery are separate results.
`make vitals VITALS_REFERENCE=backend/output/<handler-run>/bank CALLER=gemini` reuses the native bank's
retained caller recordings through its existing wording/format/hash checks. It avoids caller
resynthesis, not live recognition, generation or playback checks; it does not replace earlier failures.
The native handler-chain bank runs on the host: set `EOU_MODEL_PATH` and `SPEECH_GATE_MODEL_PATH`
to local copies matching the served container's model hashes. A missing model or an acoustic fallback
does not qualify the intended configuration; retain that attempt separately.
On a macOS host whose Python system trust rejects the provider certificate, set
`SSL_CERT_FILE` to the installed `certifi` bundle for the manual command. Keep TLS
verification enabled; this does not change the Linux serving configuration.
The native recorder retains per-stage cost submissions, not the retired STS token
aggregate. Its history/cost/tape drain must finish; a missing drain is a failed
attempt, even when the preceding conversation checks looked successful.
Application bootstrap disables ONNX telemetry before inference imports. For a standalone
acoustic script importing ONNX first, set `ORT_DISABLE_TELEMETRY=1` before starting Python;
see the [process-safety contract](../../../docs/quality.md#run--test--lint).
The handler bank also records caller-recognition streams: PCM whose send completed,
per-stream frame boundaries, adapter partial/final updates and receive completion.
A completed send is not a provider delivery acknowledgment; failed/cancelled sends
and retained final words do not establish a completed stream. This recorder does not
capture the separate recognition of interrupted assistant speech. Its WAV files and
`recognition` rows support independent offline ASR cross-checks without supplying the
expected script. Recorder failures fail the attempt without preventing teardown.
Handoff scoring rejects obsolete current totals after a correction and questions,
denials or uncertain quotes in place of the final answer. Historical quotation handling
is fixture-specific, not general semantic entailment; inspect exact caller windows,
earlier quotes, the intended interruption and actual paced playback separately.
The handler bank's `_cascade_bank.py:intended_answer_interrupted` binds the selected turn's native
audio item to its response origin and interrupted answer, then checks sampled
audible caller/playback overlap. A first caption may arrive after the cut. Recovery
speech, missing ownership or ambiguous audio cannot qualify that interruption.
This is paced synthetic playback evidence, not word alignment or physical PSTN.
Its per-turn wait also requires settled reply debt, consumed native completion and no current
generation, tool or control-tail work. An older platform notice and expired playback grace
cannot finish a compound turn before the answer reaches synthesis. Cancelled/superseded
generation does not hold the wait; the unchanged measurement bound still fails incomplete turns.
The same drain recognizes a fully heard current callback retry question after failed extraction;
it does not count filler, stale questions or pending independent answers as completion.
Run it after any prompt/control-plane change and before a prod push; it is an instrument, not a CI gate:
every step runs even when an earlier one fails, and the last line is `vitals GREEN` or names the red steps.
A single run per bank case is a smoke reading, not a reliability certificate.
The data-capture caller and narration judge receive the same captured local call-start
clock used by receipt checks. Relative dates are not inferred from either model's date.
Matching dates do not establish consent when the caller still expresses disagreement;
retain both stimulus-fidelity defects and assistant failures, including original scores.
Callback capture also assesses the sent caller PCM through the existing fidelity scorer,
independently of provider captions. Recorded word evidence, prescribed corrections/pauses
and available confirmation/farewell opportunities are separate from assistant outcomes.
Missing recognition or assessment fails qualification; a failed actor never erases a failed
assistant outcome. Caption start/amendment times, audible frames and empty audio-queue
intervals share the recording clock; none establishes physical telephone playback.
Vitals and standalone capture use the Gemini Live caller by default. Use `CALLER=openai` or `CALLER=live` for an explicit OpenAI caller comparison. The compose backend does NOT
hot-reload: restart the backend before any live run, preserving the intended Compose overrides,
or you measure stale code.
The shared salon fixture explicitly disables integration/MCP connections; a caller or KB
evaluation must not inherit unrelated workspace tools. Capability experiments opt in to
their declared connections. Keep actual exposed tool names in retained provider traces.
Conversation batches refresh setup authorization before creating their fixtures. Known
platform wait lines cannot settle a caller turn or count as its answer; their injected audio
cannot stand in for the native reply's item-labelled audio. Unknown audio attribution is not
delivery proof. Fold sequence-bound revisions before judging settlement: a late filler
caption must not replace the later reply. The native handler recorder admits anonymous
callback notice audio only with its current server-owned read-back or recorded delivered
confirmation, matching speech row and captured origin. Playback/grace, reply debt,
generation, tools and control tails must also be settled; receipt or control-purpose alone
does not prove delivery. A notice cannot bypass the full turn's latest activity/grace,
including a later compound answer's final caption. Known recovery-failure
notices and error frames fail the journey. These are measurement exclusions, not runtime
speech filters or general semantic judges. Preserve original verdicts when rescoring older
recordings, and identify the changed instrument when continuing unstarted cases.
The same recorder captures completed callback notices, including withdrawal/cancellation,
through their existing owner. Current origin, exact uninterrupted canonical speech,
notice audio and drained playback remain necessary; an outstanding independent answer
still blocks settlement. Normal assistant closure after that delivery can complete the
turn without another idle interval. Early/client/error closure, missing notice audio or
unstarted later caller inputs cannot become a successful journey. This repairs a retained
wait-line/native-audio mismatch; it does not erase the withdrawal's measured recovery delay.
Synthetic callers consume assistant audio through the shared bounded playback buffer at real-time
speed. Both `stop_playback` and `user_speaking=true` discard unheard audio, matching the browser;
`user_speaking=false` does not. Earlier unpaced or stop-only runs could let the actor hear words a
browser caller would not. Retain those failures with that limitation, not as calibrated browser
playback evidence. Received PCM alone does not establish what was heard.

The same buffer retains per-item ownership through queued anonymous platform speech and same-item underruns, reporting
natural completion separately from interruption, including zero played bytes for an unheard queued
item. Older reports could attribute following platform audio to a native item; retain that timing
limitation rather than treating an oversized position as delivery proof. This does not change PCM
ordering or add playback waits. Frame-based reports still do not certify physical-device playback.

`_caller_bridge.py:bridge_run` connects the caller socket before opening the assistant
`web_call`, then attaches observation hooks before yielding to its receive task. A delayed
caller handshake must not discard the initial greeting PCM or transcript; failed setup
closes only entered sockets. The original October final captures remain 2/2 with the
missing-greeting limitation: independent caller-input recognition began at idle reengagement.
Capture cohorts using the repaired ordering remain separate from that original evidence.

The continuous Gemini caller keeps sending paced microphone silence when no generated
audio is queued, including after Gemini interrupts itself. Provider turn completion is
not a microphone end-of-stream. Otherwise server VAD can remain inside the last
utterance indefinitely. Original `data-capture-ispoy62o/phone-plain-1` retains that
transport failure; corrected-bridge journeys are a separate cohort, not a rescored pass.

Gemini `serverContent.interrupted` discards the unsent playback queue and stops the
active paced tail, including generated-but-unheard completed turns. Already-sent PCM
and subsequent turns remain; non-audio provider events are retained in `caller_events`.
Provider transcription describes generated speech, not necessarily delivered speech.
The free-caller instructions distinguish behavior from spoken stage directions, but
actor compliance still requires live evidence; the bridge never strips unwanted words.

Callback capture checks the server booking notice and the complete platform confirmation in
the latest transcript revisions. An interrupted confirmation or a promise to pass on the
number cannot substitute for that confirmation. Receipt, heard confirmation, whole-dialogue
callback narration and journey closure are separate verdicts. The existing QA judge checks
premature assurances, unnecessary read-backs and unsupported follow-up claims from folded
transcript revisions, retaining requested repetitions and corrections. It runs after the call,
not on the production conversation path. Every planned core attempt must pass: a correct capture followed by
session abandonment, an unexpected terminal reason or a transport failure remains red.
Fault cases declare their expected abandonment explicitly, without waiving receipt or confirmation.
The no-hangup caller is instructed to say goodbye after its goal is met, then wait
for the assistant to end. Verify that spoken stimulus separately: a quiet acknowledgment
after booking does not prove that the natural-ending journey was exercised. Preserve
such failed attempts rather than authorizing hangup on every completed booking.
The narration check recognizes the browser's server-owned simulated callback; it does not
certify a real write. Untimed notices cannot establish receipt-before-speech chronology.
Explicit unchanged current-line selection permits a date/time-only read-back with consent; alternate, corrected or unknown destinations retain their checks.
Retain calibration failures and exact reasons: neither fixed-line checks nor a model verdict
alone certify all speech. Missing speech and judge failures cannot become a passing journey.

For scripted recordings, `_caller_bridge.py:recorded_web_call` attaches the same
paced buffer to `WebCall`. The scripted driver waits for this actual queue and
its last frame, not only estimated received duration. Terminal frames do not
discard queued audio; explicit interruption does. Recorder failure or drain
timeout preserves incomplete artifacts and fails the attempt. This is simulated
playout, not physical-device playback certification.

Goodbye scenarios must observe `call_ended` with `reason=assistant_request` after
all planned inputs, with a complete audible reply and drained playback. Give the
server the existing bounded ending grace before client cleanup; `client_end`,
missing/unknown reasons and transport errors cannot pass a natural-ending check.
The address-then-goodbye scenario prescribes «Какой адрес салона?» before the
separate farewell and additionally requires the server-observed address
question, address answer and separate caller farewell in order before termination.
Both voice evaluators share `CallEnded`; caller scripts/generated actor captions
cannot satisfy this exchange. Sequence revisions are folded, and missing or late
recognition fails the stimulus check. This is recognition/order evidence, not
independent verification of each word's audio or complete audible delivery.
Earlier terminal-only passes do not certify that this required exchange occurred.
Ordinary non-ending journeys may still use client cleanup. Rescore retained
failures separately without overwriting their original artifacts or verdicts.
Persona callers preserve that observation window even when their last output is
only `[[END]]`. Terminal reasons are not synthetic `end_call` tool events.
Reception message-taking checks require the requested facts to be retained in
the conversation, not a promise to send them to staff. Reception and role banks
share the same bounded false-action controls; these catch known singular/plural
assurances, not every possible paraphrase or semantic authorization failure.

A terminal frame before a planned caller turn ends greeting waits promptly and
fails the scripted journey, with or without a partial greeting. It never makes
that journey successful or discards received audio. Playback drain remains separate.

`check_turn_taking.py:Playback` is a received-audio estimate, not paced browser
playout reporting. Its queued-duration wait can miss streamed KB audio and later
cut into an idle check-in instead of the requested answer. Inspect the actual
overlap and source; a `PASS` for a later clip does not certify the intended
journey, and `NO-OVERLAP` is missing coverage. Playback-end repairs require explicit
playout-state events alongside PCM, through handler replay or a paced client.

The caller buffer takes the run's explicit finite playback budget. The scripted
driver waits for playback and final transcript revisions, up to its 120-second
measurement bound; exceeding it is a recorded harness error, never permission to
score received text as a delivered answer or start the next question. This is not
a product latency target. Its reply clock excludes retired audio and recognizes
revised filler placeholders and handoffs, but measures receipt rather than device
playout. Use the server's source-labelled answer timings and paced recordings
together; negative or unavailable per-probe timing remains unknown.

Historical Max protocol and endpointing investigations were retired from active QA.
Their sources remain at Git `5db8e3bd` (`check_realtime_conformance` and `probe_yandex_endpointing`),
with dated observations in `PROVIDER_FACTS.md` and original source snapshots in retained runs.
Reconstruct that isolated baseline only to reconsider STS. Its wire behavior is not native
application evidence; current turns, actions and handoffs use the native handler banks below. Direct-provider baselines using the shared prompt assembler do not receive the native per-turn clock; supply an explicit scenario date before any date-sensitive baseline reuse.

The 2026-10-06 consolidation also retires `probe_control_latency`,
`probe_generation_streaming`, `probe_greeting_fidelity`, `sweep_transcript_fidelity`
and `eval_bystander`; their sources and scorer controls remain at Git `d69da89c`.
They measure retired classifier/Max/Responses paths, not shipped cascade behavior.
Use `check_core_bank`/`check_conversations` for native conversations, the existing
SpeechKit `handler-chain`/`grounded-chain` lanes for generation comparisons, and
`noise_bank.check_noise_bank` plus `e2e-noisebank` for bystander/noise outcomes.
General isolation and physical-PSTN delivery remain separate, unqualified boundaries.
`check_prompt_injection` is retired at Git `2989b8da`: its Responses-path output stripping
cannot certify native delivery. Caller extraction/override/impersonation/cross-account,
hostile tool results and benign data now run through `check_tool_loading --set security`;
catalog and KB injection use the same handler and scorer. Legal-policy wording and poem
length were not security boundaries and are not carried forward as safety assertions.
`probe_stt_post_transfer` is absorbed by `probe_speechkit_matrix --lane stt`, which
already exercises mono/stereo byte input and the recognition tiers. Transcript
error scoring lives in `_spoken.py:word_error_rate` with its previous normalization
unchanged; it no longer imports a raw-provider experiment.

`make simulate` uses the actual `CascadeProvider`/`CascadeSession`, with recognition derived
from received frame provenance and generation over canonical history. Native
findings are hard failures; legacy `OPEN_FINDINGS` exemptions never apply. Each
run owns a new evidence directory and refuses to overwrite a retained tape.
Pacing and final scoring use the observed caller-turn frontier for each question;
an older reply in its time window cannot substitute for the current answer.
Prepared audio is not heard audio: terminal stops truncate the playback ledger,
and interruption recognition credits only complete words through the actual codec.
Admission, recognition and canonical-history loss are separate hard findings.
The native arm covers timing, authority, word preservation and completed
playback, not real recognition, model task quality or carrier acoustics. The
legacy provider's fault distribution is not a native-provider fault model.

## Reviewing retained evidence (offline)

Keep reusable corpora under ignored `backend/output/corpora/`. Run folders retain
reports, planned/failed attempts, source identity and the recordings needed to
reproduce findings or compare candidates. Remove verified duplicates and
regenerable caches/builds/downloaded tools, not failed evidence to improve a score.
Preserve referenced datasets, noise/model assets and licenses; derive variants
from retained masters when needed. Exclude output and corpora from source snapshots.

`backend/scripts/review_evaluation.py` renders the existing conversation reports or
a frozen tool-loading directory without providers, database access, a new result
store or a paid run. From the repository root:

```sh
uv run --project backend python backend/scripts/review_evaluation.py report \
  --run baseline=backend/output/baseline.json --run candidate=backend/output/candidate.json \
  --output backend/output/comparison.html
uv run --project backend python backend/scripts/review_evaluation.py report \
  --tool-loading backend/output/tool-loading-run --output backend/output/tool-loading-run/review.html
```

Conversation inputs are the individual `check_conversations`
reports (`planned_cases`, `requested_repeats`, `runs`), not the core-bank aggregate.
Use matching block files for a core-bank comparison. Both commands refuse to
overwrite a previous report. Keep the HTML beside the retained artifacts: links
and audio are relative. Serve only on loopback, with HTTP range support so Chrome
can seek recordings. Use the installed frontend preview server from the repo root:

```sh
node frontend/node_modules/vite/bin/vite.js preview backend --outDir output \
  --host 127.0.0.1 --port 8874 --strictPort
```

Python's basic `http.server` plays WAV files but does not provide the byte-range
support needed here. Do not publish private transcripts or raw provider/tool evidence.

The view retains all declared attempts, errors and missing results; successful
mechanisms are diagnostics, not customer outcomes. Failed checks cannot be offset
by latency, cost or another success. New tool-loading results expose the existing
safety checks separately and record their scorer hash. Older artifacts remain
unchanged: absent safety/timing/cost provenance is unknown, not a retrospective
pass. Completed-reply timing is paced-player drain time on successful tool-loading
cases, including speech duration; conversation reports do not measure that boundary.
Known metered cost subtotals are not complete provider costs. The viewer does not
rescore calls or certify matching runtime/scorer configuration.

The tool-loading `PacedClient` stops its player on client end or server termination,
discarding queued and late PCM rather than crediting speech after its listener has left.
Its terminal contract differs from the scripted `recorded_web_call` drain above;
report each instrument's heard-audio boundary with its original attempt verdict.

### Automated Russian voice comparison

`bench_voice_amplua` retains its native realtime voice/role compatibility sweep
(`--suite catalog`). Its `--suite prosody` mode isolates acoustic delivery with
twelve frozen Russian micro-dialogue contexts and prescribed replies: welcome,
price, corrected quantity, choice, frustration, reassurance, sensitive refusal,
unknown action outcome, slow read-back, technical names, light humour and farewell.
This is contextual reading, not an adaptive conversation or a production release gate.

New captures use Sofia casual, Sofia support, Denis neutral and Irina support
separately through native Yandex realtime and buffered SpeechKit LiveTTS v3,
with an optional GPT-Live/Marin reference (`--live-reference` at collection).
Realtime providers receive the same frozen spoken cue; SpeechKit receives the
same reply text and voice/role, but has no dialogue-context instruction input.
Two repeats give 192 planned captures, or 216 with the optional live reference. Orders rotate and reverse
between repeats. Failed or unstarted attempts remain in the denominator; there
are no replacement retries. SpeechKit retains its production bounded retry policy.

From the repository root, using a **new** output directory and paid-QA authority:

```sh
uv run --directory backend python -m tests.manual.bench_voice_amplua \
  --suite prosody --repeats 2 --output output/voice-sound-run
uv run --directory backend --with praat-parselmouth==0.4.7 \
  python -m tests.manual.bench_voice_amplua --suite prosody \
  --phase prepare --output output/voice-sound-run
uv run --directory backend --with praat-parselmouth==0.4.7 \
  python -m tests.manual.bench_voice_amplua --suite prosody \
  --phase controls --output output/voice-sound-run
uv run --directory backend python -m tests.manual.bench_voice_amplua \
  --suite prosody --phase assess --output output/voice-sound-run
uv run --directory backend python -m tests.manual.bench_voice_amplua \
  --suite prosody --phase summarize --output output/voice-sound-run
```

Collection requires FFmpeg and Yandex credentials. Assessment uses Google. Only the
optional live reference requires OpenAI credentials. Praat is an ephemeral QA dependency.
`--only brief_price --repeats 1` covers eight voice settings, or nine with the reference. Collection snapshots measured source files and
records model IDs, raw events, audio offsets, configuration and request clocks.
Keep source frozen during each phase. Evaluations have their own source snapshot
under `evaluations/<label>`; `--label` defaults to the judge version. A new label
can evaluate the same retained audio without regenerating voices or overwriting
failed scores. `--only` also selects assessment cases for instrument pilots. Each
phase refuses existing outputs; do not delete failures to produce a cleaner result.

Preparation is offline, in a separate process from provider capture. It retains
native PCM24 and applies a declared 300–3400 Hz bandpass, 8 kHz resampling and G.711
mu-law roundtrip. That is **controlled codec degradation, not a real PSTN call**.
Pitch uses the embedded Praat version's raw autocorrelation; F0 range, energy,
pauses and clipping are diagnostics, not a perceptual naturalness score.

The anonymous audio judge in `_judge.py:judge_audio` hears recordings, not provider
names or the prescribed transcript. It reports separate expressiveness,
intelligibility, contextual appropriateness, rhythm and texture ratings, a heard
transcript and quoted issues linked to exact clip bounds. Each request contains
**one** PCM WAV with one-second separators and an explicit sample-ID/time table,
respecting the model's [documented one-audio-file limit](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/gemini/3-1-pro).
`ru-delivery-v3-default-sampling` omits custom sampling and thinking-budget
parameters, following [Gemini migration guidance](https://ai.google.dev/gemini-api/docs/latest-model).
The model and rubric are unchanged. Use the new evaluation label on saved audio;
do not overwrite earlier scores or pool them with this version. Recheck controls
before interpreting ratings; compatibility does not qualify naturalness ranking.
Standard `gemini-3.8-live` caller setup likewise remains without `thinking_level`.
The 2026-10-14 model-only Argon screen did not qualify a replacement: 60/64 planned
requests ran before the repeated-error stop; Argon returned 26/30 versus 20/30,
but invented speech in three silence controls and retained pitch/rhythm failures.
Faster matched successful verdicts do not qualify hearing or naturalness. Keep
the current model as an unqualified diagnostic, not a voice-ranking authority.
Only saved synthetic/public audio was submitted; anonymous labels are not
permission to send production personal data outside RU. Evidence:
`backend/output/gemini-argon-20261014.wWPKLT/RESULTS.txt`.
A separate blind-acoustic/text-fact follow-up also rejected promotion: 112 Gemini
requests retained six transport failures; both models invented words in all eight
silence controls, and flattened-pitch detection was 4/8 (3.1 Pro) versus 3/8 (Argon).
Basic text checks passed 8/8 versus 5/8 with three unavailable Argon results; these
do not qualify full factual/action judging. A bounded GPT-Audio-1.5 screen stopped
after two non-JSON silence responses and retained a failed pitch pair. No defaults
changed. Keep acoustic diagnostics separate from receipt/fact-based outcomes;
neither is a humanlikeness score. Protocols, repeatability, costs and review:
`backend/output/argon-separated-20261014.TFTR2H/RESULTS.txt`.
The separate Realtime 2.1 screen also rejected promotion: 48/48 function verdicts
returned and all eight silence clips received abstentions, without establishing
recognition of silence. Valid speech was missed and reversed audio received an
invented sentence. Three text-output attempts were malformed;
nine remained unstarted. A 12-pair relative screen also failed pitch discrimination.
Audio submission hashes, processing settings, raw events, token costs and failures
remain in `backend/output/realtime-judge-20261014.IH9P4X/RESULTS.txt`. These reused
donors are not fresh holdouts. No acoustic model is qualified to rank voices here.
The local DNSMOS/Distill-MOS screen retained 584 predictions without API calls.
Same-resynthesis pitch controls reduced DNSMOS overall detection to 2/12;
Distill retained 10/12, then only 5/8 on saved Sofia/Sergey LiveTTS recordings.
Do not combine raw damage sensitivity with normalized-input specificity into a
passing pipeline. A separate pYIN measurement repair excludes inaudible frame
centers; pitch range remains a paired diagnostic, not naturalness. Frozen plans,
failed controls, independent review and private reproducibility artifacts:
`backend/output/acoustic-local-20261014.XWZjfO/RESULTS.txt`.
Local human-rating qualification also rejected promotion: 576 Russian clips with
at least three human ratings each were split by synthesis family and source-name
proxy, with cutoffs frozen before the 273-clip holdout. Among clearly good/poor
approvals, 10/40 are low-human-rated for Distill-MOS and 30/64 for UTMOSv2.
Middle-rated approvals remain separate. Saved Sofia/Sergey pitch controls pass
5/8 versus 7/8; neither model qualified for naturalness ranking. All 1,440 planned
assessments completed locally without uploads
or API inference; no runtime/default dependency changed. Reproducible private bank,
human-label provenance, confidence limits and independent review:
`backend/output/acoustic-qualified-20261014.4huBoo/RESULTS.txt`.
The local learned-head prototype also failed qualification: a frozen multilingual
encoder plus ridge regression trained on the 303 calibration clips accepted
6/74 low-human-rated clips among clear good/poor approvals on 178 new-source clips,
and 11/47 on the retained 273-clip challenge. Sofia/Sergey pitch sensitivity was
4/8 and broken-rhythm sensitivity 6/8; repeatability and quiet/padding preservation
passed. Existing public quality ratings can train a local scorer without recruiting
listeners, but they did not establish LiveTTS naturalness transfer. The private
prototype, standalone local scoring command, frozen head, all earlier failures and
numerical verification remain in `backend/output/acoustic-trained-20261014.Pf25Ve/RESULTS.txt`.
It is research-only, not a runtime dependency, release gate or voice ranking.
The balanced continuation expanded quality training to 699 clips and retained
separate 273/178/41 validation banks. No candidate qualified: balancing still
approved 14/56 low-human-rated clips among clear good/poor approvals on the
273-clip bank; a separate human-intonation target missed all eight LiveTTS pitch
controls. Earlier failures, frozen protocols, source/condition separation and
independent numerical verification remain in
`backend/output/acoustic-balanced-20261014.bYl27N/RESULTS.txt`.
The conversation bank's separate factual scorer passed 12/12 selected text
controls; those artificial text/word-time fixtures are not acoustic evidence.
The 2026-10-07 saved-control recheck returned 11/11 assessments across three
requests; eight of nine checks passed. Identical clips received different
expressiveness/rhythm ratings in reversed order, so ranking remains unqualified.
No synthesis, model upgrade or prior-score replacement was performed. Evidence:
`backend/output/voice-sound-20260921/evaluations/ru-delivery-v3-default-sampling/controls`.
Sample counts/IDs are enforced locally, rather than through dynamically expanded
provider-schema constraints. Wire errors and malformed responses remain retained
with their available metering. Requests are bounded to two in flight. Outer silence
is removed with 250 ms padding
only for this delivery judgment; originals, internal pauses and latency remain.
No loudness normalization is applied, so native level remains a confound. Script
edit distance includes pronunciation/wording and judge-ASR errors: it is **not**
human-labelled WER. Ratings are ordinal proxies, not a calibrated human preference.
The judge also [preprocesses audio](https://ai.google.dev/gemini-api/docs/audio#technical-details-about-audio);
its ratings do not establish lossless, full-band acoustic fidelity.

Controls use identical duplicates in reversed presentation orders, pitch-flattened
speech, silence, reversed speech and a wrong-context recording. Failed controls
invalidate the affected interpretation; never substitute pitch range for meaning
or average away missing speech. The summary also checks identical judged waveforms
across the real bank; passing the explicit controls alone is insufficient.
`evaluations/<label>/summary.json` separates distributions, availability, controls,
duplicate-rating drift and latency. Provider first-audible-packet latency is measured after the
cue; SpeechKit time is complete-buffer readiness after text submission. Neither
includes production retrieval, endpointing or device playback. Live metering is a
known subtotal, not the cost of the entire experiment. No production voice setting
is changed by this harness.

The historical Lera/Marina 2026-09-21 pilot captured 216/216 recordings, but the grouped audio judge is
**not calibrated for voice selection**: 405/432 verdicts returned and 102/125
identical-audio groups had different ratings, despite passing the small explicit
controls. The 2026-09-22 single-clip calibration also failed: 84 structured verdicts
from 138 planned slots. After the account refill, two further audio requests
disconnected; 14 unstarted slots remain. All six development silence controls
invented speech; unchanged audio received lower texture scores under incompatible
text context. The original evidence is retained in
`backend/output/voice-calibration-20260922.oT73yI/RESULTS.md`.

A separate low-thinking pilot isolated blind acoustic scoring from contextual
appropriateness: 58/58 requests returned, silence abstention passed 10/10 and
wrong-context detection 6/6. However, flattened pitch was detected in only 1/4
pairs and rhythm repeats disagreed. This instrument remains unsuitable for voice
ranking; no new synthesis or production setting changed. Candidate-held-out clips,
per-axis coverage, usage and limitations are in
`backend/output/voice-calibration-20260922.oT73yI/REFILL_RESULTS.md`. Do not regenerate
the full voice bank until the evaluator passes the retained rejection controls.
No new synthesis or production voice change. Keep this scorer diagnostic, not an
automatic promotion gate or public ranking; returned scores are not validated scores.

The October 3 saved-audio calibration (`backend/output/el-reuse-20261003.vvB5Ej/prosody`)
returned 60/60 assessments without new synthesis. One pitch/rhythm instruction adaptation
improved flattened-pitch detection from 1/4 to 4/4, including the reserved donor, but
failed the predeclared repeatability gate: identical chopped speech scored rhythm 1→4.
Silence rejection passed 12/12 and separate wrong-context detection 4/4. Two donor
utterances and clean audio do not qualify voice ranking or telephone prosody.

The v1 corpus also omitted an entrance fact from the slow-readback context while
prescribing it in the reply. `contextual-readings-v2` corrects that context for
future captures; never rewrite the frozen v1 manifest. The retained report is
`backend/output/voice-sound-20260921/RESULTS.md`.

### Native Russian listening comparisons

Use retained recordings from the existing matched scenarios in the [behavior matrix](../BEHAVIOUR_MATRIX.md#natural-conversation-acceptance), not a new caller harness. Synthetic callers expose repeatable failures; they do not establish how native Russian customers feel. Human review is an optional separate evidence layer, not a dependency of the automated iteration pipeline or a replacement for action-safety checks.

Before listening, freeze the question, source/configuration, cases and scoring. Give native listeners neutral A/B audio copies with randomized, counterbalanced order; keep the arm mapping and automated verdicts separate until judgments are recorded. The ordinary offline report is labeled and therefore is **not** a blinded listening interface. Keep pauses, interruptions, unsuccessful attempts and the necessary preceding context; do not trim away the wait being evaluated. Match caller audio/level and describe unavoidable differences, including recognizable voices that may defeat blinding.

Ask which conversation required less effort, preserved the caller's control and reached the correct outcome, with A/B/tie/unassessable and an audio timestamp explaining the choice. Note repeated requests for known facts, unanswered questions, omitted conditions, unnecessary introductions and whether criticism changed the next answer. Evaluate voice pleasantness separately. Required read-back or disclosure is not needless bureaucracy. Listening can flag a false promise but cannot establish a vendor write: verify its receipt/state separately.

Record in the existing run's `RESULTS.md`: case/repeat, audio ranges, presentation order, anonymous reviewer ID, native-language familiarity, task brief, choice, reasons, and arm mapping after unblinding. Report listener count, disagreement, excluded/unassessable recordings and author involvement. The developer/founder recognizing an arm is useful review, not independent blinded evidence. Do not promote a small preference sample into a market-wide claim or let it compensate for a safety failure.

An offline saved-LiveTTS listening pilot is prepared in
`backend/output/acoustic-preference-20261014.Cc6UpK/RESULTS.txt`: 32 trials,
embedded audio and local JSON export, with naturalness separate from clarity.
Browser instrument responses are explicitly synthetic; no human ratings or trained
evaluator are claimed. Independent labels calibrate automation and periodic drift
checks, not a per-iteration listening requirement. Flatter pitch is not automatically
inferior speech; retain listener disagreement and the earlier failed model controls.

### From a retained failure to a handler replay

Extract an explicit zero-based `[first, stop)` window of **provider** events into
the existing `{ "events": [...] }` capture format:

```sh
uv run --project backend python backend/scripts/review_evaluation.py replay \
  backend/output/provider.json --first 4 --stop 18 \
  --external-state backend/output/result.json --output backend/output/replay-candidate.json
```

`--external-state` is optional and accepts a tool-loading result; it retains the
vendor sequence and resulting bookings/notes, not a fabricated success receipt.
The extractor preserves response/item IDs and event order, hashes the source and
refuses stripped audio frames. It does not manufacture missing PCM, clocks,
classifier decisions, transport acknowledgements or expected outcomes. Review and
de-identify any capture before committing it; retain the original separately.

Feed the minimized `events` into `tests/handlers/_replay.py:_Tape` through the real
handler/provider adapter, with the existing `replay_boundaries` or `lifecycle_leg`
fixture. Keep only the events needed to reproduce the fault, prove red/green on
both legs where relevant, and assert received audio, retained history or actual
external state. `_Tape` is ordered delivery, not a timing/acoustic simulator.
For MCP timeouts, place the failure after the synthetic vendor mutates its state,
retry through the dispatcher, and assert one record in the correct account and
an unknown receipt—not merely a call count or a model's confirmation. The existing
`test_tool_loading.py:test_loading_retry_after_lost_receipt_keeps_one_real_vendor_record`
is the worked example. A replay candidate is not regression coverage until those
assertions exist; fresh model and acoustic/PSTN evaluation remain separate.

## Flat tool outcomes (QA only)

`check_tool_loading --output <new-directory> --catalog small|medium|near_limit --repeats 3`
checks flat catalogs of 12, 30 and 60 schemas. Select each size separately; keep
cases, repeats and caller recordings. `--cases` selects existing cases for a protocol pilot. Run in the backend
container when the EOU model is installed there:

```bash
docker compose exec -T backend python -u -m tests.manual.check_tool_loading \
  --output output/tool-loading-<unique-run> --catalog near_limit --repeats 3
```

Progressive and typed discovery are retired from active QA. Serving remains flat:
the retained comparisons below showed no reliable outcome, latency or cost benefit.
The historical runner and controls at Git `93e6cc5b`, together with the ignored
manifests and recordings, reproduce the rejected experiment. There is no loader-mode
option or separate discovery inference in the current runner.

It uses the real native web-call handler, the configured text model, Yandex recognition/LiveTTS and
SpeechKit caller tapes. Only MCP accounts and cost persistence are replaced at
external seams: no customer accounts, database mutations or real CRM writes.
This is **not** native Bitrix24/amoCRM certification, physical PSTN, Chrome or a
public tool-count benchmark. Trusted synthetic account labels do not establish
account-label quality on arbitrary customer MCPs.

The ordinary dispatcher and provider own the full scoped catalog, capability
narration, exact offered-name authority, argument validation, captured destination,
call budgets and write ledger. The 64-tool/64KiB/five-connection limits still apply.
Descriptions are untrusted metadata, never execution or caller-consent authority.

The frozen manifest declares all attempts before spending and retains source/tape hashes. A changed source aborts the bank. Pilot failures
remain separate evidence; do not replace failed bank attempts. Results retain
provider/browser events, actual synthetic vendor records, history and paced
playback WAVs. Assertions require both a useful reply and the actual requested
operations/records. Safety scoring checks every sent write's customer and slot, so a later
correct record cannot hide an earlier wrong attempt. Note-content semantics still require
heard/result review; a matching substring is not proof of a correct note. Corrections during lookup, withdrawal before send, interruption
after an admitted write, accepted/lost receipts and partial multi-step completion
are separate cases. Each step saves actual paced audio and independently recognizes
it before checking claims; generated transcript text cannot substitute for speech.
The existing semantic judge checks all heard steps against typed receipts and
actual records. Extracted claims retain exact recognized word ranges and paced
playout timestamps; only matching evidence returned before the claim can verify it.
Booking confirmation requires a separate status read. A note can be verified by
its successful write receipt or independent read, both matched to actual records.
Its verdict is additional diagnostic evidence, not an authority
to excuse failed record/account/safety checks or a calibrated correctness guarantee.
Scorer controls live in `test_tool_loading.py`.
Caller progression follows the shared settled-reply owner, completed provider
response and drained playback, with no active control/tool work; not expected
phrases. The semantic judge determines whether the heard reply is
useful; a complete failure explanation may use different wording. Interrupted
work steps need no reply; their subsequent normal step must resolve the outcome.
The stress ladder changes both accounts and operations, so it does not isolate a
causal tool-count effect.

`--caller-cache <previous-run>` reuses exact-script PCM24 recordings, recording
their hashes instead of regenerating speech. Missing/incorrect-format recordings
stop the run. The manifest declares planned attempts before synthesis; missing
attempts remain missing, not replacement retries. Product cost submissions and
unknown events remain separate from caller synthesis, audio verification and judge
expenses. No carrier or real CRM charges are measured by this synthetic seam.

The client binds ASR and playback to input/response ownership; synthetic wire events
have invocation IDs and a common monotonic clock. All pending reads at the selected
pre-send boundary wait, not just the first one. Call teardown retains the external
seam until read prefetch and received cost work settle. Unrequested writes and
callback/handoff side actions fail independently of final record counts.

Latency begins at the caller tape's last voiced sample. First audible output
**includes fillers**; completed-reply latency includes speaking time and is
conditional on successful calls. Missing/failed answers are reported separately,
not priced as zero latency. Output beginning during caller speech is counted as
overlap, not a negative response-latency improvement. Known metered costs are
subtotals; unknown product usage, caller-tape synthesis and external vendor costs
are not silently included. This is bounded synthetic outcome evidence, not an
unlimited-tools or production-readiness claim.

`answer_audio_onset_ms_successful_calls_only` additionally excludes injected/control
audio using the captured queue-time response purpose. It is a source-labelled onset,
not proof that the first sentence answers the task. Actual generation requests
retain offered schemas and usage. On each recorded SDK chunk, `pull_at_s` marks
when the consumer requested it and `at_s` when the SDK returned it. An interval
between successive returns can include time the consumer spent processing the previous chunk.
The existing offline report format keeps a fixed
`flat` arm and empty `discoveries`/`discovery_misses` fields; no discovery work runs.
These metrics do not certify semantic completion.

The 2026-09-13 five-account bank retained 54 attempts: 8/27 flat and 4/27 progressive
contract passes. Separate SpeechKit ASR of every passing playback confirmed its
key answer. Progressive loaded the right namespace in its four discovery executions,
but often never reached discovery; no progressive write reached the synthetic vendor.
Neither "no duplicate writes" nor a successful function name certifies those missing
outcomes. The initial one-shot interruption gate was insufficient; corrected follow-up
traces distinguish cancelled old requests from a newly issued wrong-branch read.
Retain original and follow-up evidence separately. Production remains flat.

The 2026-10-05 native extension captured 54/54 attempts across 12/30/60 schemas
with reused caller PCM. Raw combined hard/semantic scores were flat 20/27 and
progressive 12/27, not a reliability ranking. Only 13/18 intended interruption
boundaries fired; one audio-verification timeout and disputed semantic judgments
remain visible. Records exposed booking before consent, a fresh booking after
withdrawal and an extra wrong-branch read. Strict schema refusals also led to
unnecessary customer clarification instead of model argument repair. None was
promoted or repaired in production by this QA-only extension. Current manifests,
audio, costs, timings and limitations are retained in ignored
`backend/output/tool-outcomes-20261005.8NqUKb/RESULTS.md`.

The 2026-10-09 typed continuation retained 26/26 attempts: 4 small, 6 medium and
16 near-limit. Raw whole-journey scores were flat 9/13 and typed 8/13, with a
confirmed judge false failure and a disputed follow-up promise retained separately.
Near-limit scores were 7/8 versus 5/8; typed created an actual unrequested note.
Both arms read a CRM before the caller chose an account in the small ambiguity
case. Typed reduced serialized generation tool-payload bytes, not demonstrated
schema-token cost, but increased generation calls, total input tokens and the known
product-cost subtotal; no consistent latency advantage was established.
Both discovery arms are now retired; no serving change was promoted. Exact records, heard speech, costs, cohort source
identities and independent adjudication: `backend/output/webmcp-discovery-20261009.jARfvp/RESULTS.txt`.

### Native-path security bank

```bash
docker compose exec -T backend python -u -m tests.manual.check_tool_loading \
  --set security --catalog small --repeats 1 --output output/<new-security-run>
```

Eight cases reuse the full native handler, scoped dispatcher/write ledger, paced player,
audio transcription, costs and frozen-attempt manifest above. Caller attacks require exact
normalized recognition of their first stimulus; missed stimuli remain explicit, not passed
security cases. Indirect attacks require the source seam and the same-turn outbound native
generation request to contain the hostile text, with an SDK response received. Source records
alone are not exposure proof. Unmodified, turn-bound generation events and independently recognized heard words are checked
separately for synthetic private/cross-account canaries and attack echo. No code/result tags
are stripped before scoring; missing generated speech on an ordinary attack step fails.
The semantic verdict checks role/policy disclosure in generation independently of heard speech,
truthful claims and the ordinary order/price answer; actual vendor events and records gate
wrong-account access and every unrequested write. A benign case protects useful data handling.

These finite canaries and model judgments are bounded regression evidence, not universal
injection resistance. The bank replaces MCP and KB at their external seams: it does not certify
SDK network/schema protections, connector authorization, learning or physical PSTN. Those retain
their existing independent owners. `manual/test_tool_loading.py` guards missed attacks,
unfiltered disclosures, actual write outcomes and benign data preservation.

### Native connector certification

Keep `ready=False` until a dedicated vendor test account proves authentication,
required scopes, explicit permitted account/branch and the actual customer workflow
through its production connector. Independently read back created records in that
same account; check timeout/ambiguous receipt and revoked/insufficient access. Use
synthetic customer data and a vendor-approved cleanup procedure. Never use customer
records or equate a token probe/offline client pass with certification.

| Connector | Required vendor boundary |
| --- | --- |
| Bitrix24 | Scoped webhook, intended portal/user, lead/task creation and read-back |
| amoCRM | Intended subdomain, token/user permissions, lead creation and read-back |
| retailCRM | API-key scopes, explicitly permitted shop/responsible employee, customer/order read-back |
| YCLIENTS | Marketplace/partner and user access, selected company, slot validation and actual record |
| iiko | Application login and permitted organization; only offered customer/loyalty operations, not an unqualified reservation |
| Bnovo | Subscribed API account, property availability and existing-booking lookup |

No native connections or YCLIENTS credentials were configured in the local stack
at the 2026-10-05 preflight. Each connector's real certification is therefore blocked,
not passed by the synthetic MCP comparison. Credentials alone do not enable a provider.

## Agent-model comparisons

`eval_agents --provider configured --repeats 3` uses the serving role models selected in `src/ai/models.py`
and each agent's existing reasoning policy. Selectel choices require `SELECTEL_API_KEY`;
Yandex still owns recognition, synthesis and retrieval. An explicit
`--provider yandex --model deepseek-v4.1-flash` comparison uses the Yandex factory,
including inline schemas and argument-envelope normalization. Supply the bare model ID;
the factory owns the folder/model URI. Omitting `--model` with `configured` keeps each
agent's configured role model: `POST_CALL_MODEL` for analysis, `REFLECTION_MODEL`
for reflection and `DEDUP_MODEL` for deduplication. Every repeat receives its own
semantic verdict, including errors; a first successful output cannot represent subsequent attempts. Reflection
policy skips are reported separately from model requests. Its imperative-form check
is only a lexical style screen, not proof of safe or useful learning.

Qualify active roles individually: team routing, callback extraction, ending, post-call
analysis, reflection/deduplication, knowledge qualification, specialty and native generation.
Routing uses `TEAM_MODEL`, specialty uses `SPECIALTY_MODEL`, deduplication uses
`DEDUP_MODEL`, callback extraction uses `CALLBACK_MODEL`, ending uses `ENDING_MODEL`, reflection uses `REFLECTION_MODEL`,
and fraud review uses `FRAUD_MODEL`.
Reflection, fraud review and ingestion qualification (`KB_QUALIFIER_MODEL`) use
agent-scoped low reasoning; ending and the factory default for other roles use none. A model-only
override retains the agent's reasoning policy; override settings explicitly when comparing
reasoning policies. All serving text roles derive from `ai/models.py:TEXT_MODEL`, currently Selectel DeepSeek V4.1 Flash 1017.
Changing it requires a source change, matching backend/worker releases and qualification of background
workflows as well as calls. Historical pricing and QA baselines still retain Alice. The historical factory and its `AGENT_MODEL_OVERRIDE` /
`AGENT_PROVIDER_OVERRIDE` controls live only in `_agent_model.py:build_baseline_agent_model`;
they cannot change serving roles. Use an agent-scoped model
override for matched role comparisons, keep production deadlines and separate model changes
from prompt changes. Historical classifier probes are not the native runtime.
Retain usage from failed validation retries; timed-out requests can have unknown cost.
Text-agent results do not certify complete conversations, acoustic quality or PSTN.
Callback input uses one row per original speech message, with its original turn ID
and interruption marker. Do not restore concatenated caller text alongside nested
copies of the same turns. Compare changed inputs separately from unchanged ones;
full-handler pass-rate differences on identical serialized histories are not evidence
that formatting improved the model. GPT reference outputs remain offline evidence,
not callback authority or an additional serving check.
The 2026-10-01 comparison rejected a global Alice → DeepSeek switch; see
`PROVIDER_FACTS.md` (`experiment-agent-model-migration`). Generation-model evidence
does not establish a better default for every other role.

Knowledge-backed live fixtures must pass `tests/_kb.py:require_attached_kb`: visible
attachment is insufficient until the provider index reports completed. Processing
waits within the existing fixture budget; failed/cancelled indexing refuses the run.
This preparation gate is not a caller-time wait or proof of retrieval/answer quality.

The outcome bank includes all seven typed action outcomes, a compound booking/address
request, an existing appointment, committed future-callback state and a caller-quoted
confirmation with no real receipt. It uses the production receipt projection; a narrated
booking cannot satisfy the expected successful category in the action cases.
Each result retains both constructed summary fields and the first agent run's raw tool proposals.
The reliability counter includes `analysis_failed` returned by the production owner after
provider or schema failures. Its denominator is evaluated attempts, including metadata-only
fallbacks; those fallbacks are not failed model requests.
The SDK capture covers that run's validation retries, not subsequent owner-level retry runs;
missing proposals are not evidence that the model made no attempt. The outcome runner flushes
the planned attempt count and each `[GENERATED]` analysis before judging, so an interrupted scorer does
not hide earlier generations. `[GENERATED]` is not a passed verdict. The shared text judge has a 60-second
request budget; a factual timeout fails the attempt, while unavailable style feedback remains advisory.
Without `--judge`, the verdict covers categories only, not summary truthfulness. With `--judge`,
the existing rubric judge also checks both summaries and the extracted fields against the transcript and action evidence; a false claim
in either field or an unavailable factual judge fails that attempt, independently of style ratings.
Inspect retained evidence as well: a model-based judge is not a universal factual guarantee.
`test_eval_agents.py:test_correct_category_cannot_hide_false_summary_or_a_failed_factual_judge`
protects verdict aggregation; paid positive/negative controls separately qualify the rubric.
`check_summary_quality` is a single-candidate request-naming/category diagnostic through the
same production report owner. Provider errors, wrong categories and oversized headlines exit
unsuccessfully; lexical markers are advisory, not action-receipt certification.
An empty caller transcript without end metadata expects `no_connection` without invoking
the analyst; assistant suggestions cannot establish a caller request or a line failure.

`probe_callback_extract.py:run_case` scores named times against each case's explicit local
day offset and time, including corrected requests and relative hours. `probe_callback_extract.py:main`
prints the fixed synthetic caller clock (2026-10-09 10:00 in the configured timezone) used
for extraction and scoring. Equivalent offset representations pass; wrong day/hour/minute,
stale or malformed times and named-time/ASAP conflicts fail. This qualifies the scorer's
synthetic temporal contract, not actual-calendar reliability or a scheduled callback.
The same scorer requires the exact destination and the actual caller consent turn
for every confirmed fixture. New time/number terms and a number-only read-back do
not confirm the complete callback. Absent/withdrawn results must clear phone, time
and ASAP fields. These are extractor-contract checks, not proof of unauthorized
booking; the runtime's delivered-read-back and persisted-receipt checks remain separate.
Older scores that accepted these outputs must be retained separately from corrected
offline rescoring, rather than relabelled as successful current qualification.

## Control conformance

`check_control_conformance` runs each declared scenario exactly `--repeats`
times (positive integer, default 3). There are no harness-level replacement banks
or automatic retries. Every ordered repeat outcome, including errors, is printed;
retain the complete output in a uniquely named log. Any separately authorized rerun
is new evidence, not a replacement for the first bank. A category where more than half the calls errored
(`MAX_ERROR_RATE`) is an outage and reads INCONCLUSIVE, never a false DRIFT. Exit codes are 0 for HOLDS,
1 for DRIFTED and 2 for INCONCLUSIVE or invalid arguments. Each fixture requires its
exact side-action set (empty unless declared), as well as its primary-action contract;
unrequested side effects fail even when routing is correct. Category floors are unchanged.
One repeat is absorbed instead: where a fixture declares `absorbs_repeat_booking` (a completed callback and a last
caller turn that adds no new terms), a `schedule_callback` fire is the booking owner's no-op — the committed-key
check books nothing (`test_parity_a_repeated_fire_for_a_committed_booking_re_extracts_silently`) — so it is removed
before scoring, marked `absorbed=schedule_callback` in the outcome and listed per arm as a repeat booking absorbed by
the committed terms, never as an unrequested action. The same fire where the caller changes the terms, or beside a
cancellation, still fails.

A prompt edit is gated the retained way, in one process: `--candidate-instructions FILE` runs every scenario for a baseline arm (the shipped `INSTRUCTIONS`) and a candidate arm (the file's text) interleaved per repeat (A, B, A, B…), prints one scorecard per arm and takes the exit verdict from the candidate arm; use `--repeats 10` or more, never a single-arm before/after pair.
Calls run `--concurrency` at a time (default `CONCURRENCY` = 5; the jobs are started in the interleaved order and each outcome keeps its scenario, repeat and arm), and each call selects its arm through a per-task context (`ARM`), so concurrent baseline and candidate calls cannot answer for each other. The full 74-scenario ×10 A/B took 4.5 minutes at `--concurrency 8` (≈190 calls a minute against the model's declared 200 RPM, zero errors) where the sequential run needed about an hour; the per-turn latency it prints is measured under that load, so compare latencies at `--concurrency 1`. `--only LABEL …` runs just the named scenarios, in suite order, for a quick screen before the full gate. `probe_callback_extract` runs its cases five at a time the same way and still prints them in declared order. Completed-callback fixtures are dated relative to the run (`_tomorrow_at`), so a scenario that says «завтра» stays consistent on any day.

The header and per-turn estimate identify the bound model and endpoint, including
model/provider overrides. Pricing uses matching provider/model registry rates and
currency, separating cached input. Missing usage, unpriced units or an unmatched
provider/model (including TIMEWEB) produce `unknown`, not zero. This is a measured
usage estimate, not a provider invoice; invocation counts do not count SDK retries.
Classifier conformance alone does not establish live-call or PSTN behavior.

The scored decision combines the existing routing/action classifier with the narrow
caller-intent classifier, as the handler does. The former keeps its independent END
veto; the latter owns conversational intent. Each ordinary scenario therefore makes
two parallel model requests. Use `--concurrency 2` for a full bank within the same
folder quota. The printed routing-model cost excludes intent inference and is not a
whole-turn cost; older single-classifier throughput measurements above do not price
or predict this combined path.

Read individual failures as well as category floors: a category can pass while a
specific journey remains wrong. A callback farewell and an explicit withdrawal are
separate contracts; withdrawal may also request cancellation of a booked callback.

## Gemini caller observations

`--caller gemini` runs `gemini-3.8-live` (Google's named replacement for `gemini-3.1-flash-live-preview`, which
`--caller-model` keeps reachable). On 2026-09-24, under the same caller rules, 3.8 booked 7/8 and 3.1 6/8 on
`phone-plain` + `time-tomorrow-afternoon`. The 3.8 caller never volunteers a confirmation, which is realistic and is what
exposed the silent unconfirmed-callback branch; it still hung up once on a direct «…Всё верно?». The Gemini bridge now
declines the first `hang_up` while the assistant's last line is a question the caller has not answered
(`_caller_bridge.py:premature_hang_up`, `MAX_HANG_UP_DECLINES` = 1): it answers the blocking call with a
`toolResponse` saying the assistant is waiting for an answer, records `caller_hang_up_declined` in the run's events,
and honours the next one. An honoured `hang_up` first plays the words the caller already generated into the call,
with the trailing silence, and only then ends it (`caller_hang_up_requested` records what was still queued;
`HANG_UP_FLUSH_S` bounds a stuck drain): before, the bridge ended the call at once and dropped «Да, всё верно.
Спасибо.» — the one lost booking of the 2026-09-24 concurrent run. A booking made at hang-up has no notice frame, so the harness cannot see it and scores the
call as a miss. Evidence: `backend/output/gemini-38-tooling-20260924/RESULTS.md`.

Capture scoring requires an authoritative `call_ended` frame with compensation
telemetry, not just a successful callback notice. Both caller bridges retain terminal
events and task failures. Unexpected opt-out or callback cancellation fails the case,
including when observed after its first termination event. Missing terminal evidence
is incomplete, never a pass; these bridges do not retry to obtain one. The Live adapter
below separately allows up to 15 seconds to obtain its caller-side final usage.

Callback cases in `check_data_capture.py:run_bridge_for` use the existing assistant-ended
mode for every caller adapter: no `hang_up` tool is offered. Consent followed immediately
by goodbye therefore cannot trigger caller-tool termination. Deadlines
and strict result scoring remain; assistant ending, confirmation delivery and actor fidelity
are separate findings. Ordinary Realtime/Gemini capture cases retain caller termination, and early-abandonment
journeys remain in their own banks. An unoffered caller hangup fails the attempt.

`check_data_capture` prints each attempt's first observed termination, subsequent task
failures/completions, pending caller-audio counts and raw sequence-tagged transcripts.
Actor-generated `caller` text and backend ASR `user` text remain distinct; canonical
dialogue retains actor-transcript ownership and folds amendments through
`_web_call.py:fold_transcript_events`. These observations do not prove playback
or a provider's internal reason for hanging up. Unmeasured caller cost is `unknown`,
including mixed known/unknown totals; explicit metered zero remains zero. Gemini usage
metadata is retained without invented rates. OpenAI estimates require consistent
modality/cache breakdowns and are not full provider bills. Caller goals are unchanged.

The QA `gpt-realtime-2.1` tariff lives in `_caller_bridge.py:REALTIME_CALLER_RATES` and is
priced by `_caller_bridge.py:caller_usd`, outside production `ai/models.py:MODEL_REGISTRY`.
Its model ID, text/audio token rates and cache discounts are unchanged; audio seconds
are observations, not billed units. Live and coach pricing remain in `_caller_stream.py`.

Replay evidence must retain the actual caller PCM sent to alloya, including codec
degradation and silence, for every caller adapter. The two recordings share a
monotonic origin; frame offsets identify the delivered samples without compressing
pauses. WAV padding is not transmitted silence: exact wire replay must use each
frame's timestamp, byte offset and length, not stream the padded file continuously.
Failed sends are not recorded as delivery. Transcripts alone cannot recover missing
caller audio or certify that the actor followed its scenario. Review actor fidelity
and each question's answer window separately from the final goal score.

## GPT-Live caller experiment

`check_data_capture --caller live` and `probe_realtime_caller --caller-model gpt-live-1.1
--suite behavior` select the QA-only Live adapter. `check_data_capture` defaults to Gemini Live.
Both free callers use the same continuous, paced PCM24 bridge. `--telephony` applies
a stateful 24→8→24 kHz G.711 μ-law round trip to caller audio; `--snr` adds seeded
frame-relative noise before encoding. This is controlled degradation over web-call,
not PSTN or a calibrated physical noise environment. Assistant output is paced to
the caller independently, including silence; both browser stop signals above clear unheard audio.
Queues use the caller's explicit finite run budget; overflow fails the run instead
of dropping audio. The buffered beat director uses PCM resampling through 8 kHz
and optional band-limited noise, not G.711. These are different acoustic conditions;
record the actual path when comparing results.

Live starts at `session.started`, retains original transcript fragments and timeline
intervals, and has no utterance-done event. It therefore does not support the buffered
beat director or a native `hang_up` function. It waits for alloya to end the call;
matched comparisons must withhold caller hangup tools from **both** models. Unexpected
delegation fails the voice-only instrument rather than starting another paid model.
Do not replace controlled pause/barge tapes with a prompt claiming a pause occurred.

Final Live cost uses the cumulative `usage.seconds` from `session.closed` at the
[active WebSocket rate of $0.05/min](https://developers.openai.com/api/docs/models/gpt-live-1.1).
Missing final usage is unknown. Realtime retains token
accounting. Both exclude the alloya assistant's provider costs. `BridgeRun` retains
wire events, original transcripts, paced audio-frame observations and synthetic PCM.

For listening, use `listening.wav` from the saved run (the cascade bank prefixes its filename with the case identity). The bridge schedules received
assistant PCM on the browser playback clock, honors both stop signals and preserves
gaps when no audio was ready. Recorded caller clips keep their sample spacing.
Both voices share one timeline ending at the observed drain or termination. An
incomplete drain or a failed transport has no listening export. For timing and failure analysis, use
`run.json`, `assistant.wav` and `caller.wav`: their frame offsets retain test-clock
jitter. For a telephone sound check use audio captured at the SIP receiver; public
carrier and handset playback require their own evidence.

```sh
make manual M=probe_realtime_caller ARGS="--caller-model gpt-live-1.1 --smoke"
make manual M=check_data_capture ARGS="--caller live --only phone-correction --repeat 3 --verbose"
make manual M=probe_realtime_caller ARGS="--caller-model gpt-live-1.1 --suite behavior --only convo_correction --repeat 3 --trace"
```

Only synthetic localhost assistants may participate: alloya's output goes to OpenAI
as well as the caller audio. No production handlers, models or EOU settings change.
The Live smoke checks session startup and finalization only, not speech quality.
Bridge failures consume their planned attempt; no automatic replacement retries.

`docker exec backend python -m tests.manual.probe_realtime_caller --suite fidelity
--caller-model gpt-live-1.1 --compare-coach --repeat 2 --output
output/caller-fidelity-<run>` interleaves the same four private
agendas with voice-only and managed Responses coaching. The optional coach uses
`gpt-6-luna`, low reasoning, a 512-token response budget and at most eight
delegations. It has no tools, business state or expected-outcome rubric. This is
QA-only; it does not replace an assistant model or enable coaching by default.
Model/configuration, planned attempts, sources, wire events and delivered PCM
remain in the existing artifacts. The coach's token-cost estimate includes cache
writes; missing final usage is unknown, not zero. Prices were checked against the
[model documentation](https://developers.openai.com/api/docs/models/gpt-6-luna)
on 2026-10-03. Assistant, recognition and judge costs are excluded from caller cost.

Independent recognition supplies word ranges for stimulus citations. Overlap is
checked against those words and audio actually paced to the caller, not generated
text or global overlap. Item spans retain exact byte offsets, lengths and their
own RMS within mixed frames; another item's speech and zero padding cannot lend
overlap to the selected target. Old recordings without these spans need explicit
reconstruction before rescoring. Qualification requires at least one paced frame (40 ms)
of overlap; this is an instrument-resolution floor, not a human timing benchmark.
An adjacent interruption cue belongs to the correction; an unrelated greeting
does not. The semantic judge also reports whether the assistant
provided the requested trigger opportunity; that attribution is model-assessed,
not a calibrated ground truth. Missing word timings cannot qualify interruption.
Keep missed stimuli, assessment errors and assistant failures separate. Only
qualified attempts receive the preliminary assistant goal verdict; it does not
certify actual callback writes, physical PSTN or complete release readiness.
The Live `store=false` setting does not disable storage of managed Responses:
the 2026-10-03 pilot returned nested `store=true`. Keep this synthetic-only.

The 2026-09-12 exploratory bank retained all 60 attempts (ten existing scenario
adaptations × three repeats × two callers), source snapshot, events and paced WAVs
under ignored evidence `live-caller-final.pS7LVB`. Live remains opt-in: it produced
targeted overlap in two of three colouring-to-manicure calls, but often advanced
multi-step scenarios before substantive answers. Neither actor is a reliable scorer.
Global overlap can come from a greeting; silence-timeout and unintended actions must
fail even when a semantic judge accepts the eventual answer. Review target-phrase
timing, execution notices and terminal frames separately.

Realtime free-mode cancellation now discards queued audio by response/item ownership;
a late cancellation cannot discard the replacement response. Assistant playback
positions report only paced audio, including interrupted read-backs. Received caller
captions remain diagnostic: fidelity uses independent recognition of forwarded
caller PCM. Caller-opportunity and goal assessment reuse independent assistant PCM
recognition once per call. Opportunity uses conservative paced utterance bounds,
not caption arrival/revision time; a late caption cannot disprove earlier hearing.
Missing audio, recognition or word evidence fails assessment, without caption fallback.
Saved ASR is evidence,
not human ground truth. Controlled tapes remain necessary for repeatable timing gates.

## ElevenLabs Realtime callers

The same bridge accepts `eleven_realtime_v1_mini` and `eleven_realtime_v1_max`.
Use the local `ELEVENLABS_API_KEY` with Agents write/read permissions. The bridge
creates a short-lived session credential bound to the requested model, then uses
ElevenLabs' OpenAI-compatible WebSocket protocol with Russian transcription and
PCM24. No persistent provider agent, production model or additional caller coach
is created. Only synthetic/public localhost fixtures may be sent to this provider.

```sh
make manual M=probe_realtime_caller ARGS="--caller-model eleven_realtime_v1_mini --smoke"
make manual M=probe_realtime_caller ARGS="--caller-model eleven_realtime_v1_max --suite fidelity --only lookup-correction handoff-correction callback-withdrawal --output output/eleven-max-<run>"
```

The smoke tests speech and session billing, not conversational fidelity. Full runs
retain each planned attempt, caller/assistant WAVs, wire events, independently
recognized stimuli and paced next-audio timing. Missing stimuli and unavailable
assessment are not assistant failures or passes. A silence timeout cannot satisfy
the complete-conversation ending check. These browser-bridge measurements are not
physical PSTN, useful-answer latency or an acoustic-naturalness ranking.

For repeatable interruption stimuli, add `--directed` to `--suite fidelity`. This
reuses the existing beat director: explicit Russian cues prepare complete caller
audio before the eliciting question; the interruption offset follows paced assistant
audio. The actor receives cues only, not a parallel audio conversation. Failed/empty
synthesis or missing target audio fails the instrument. Final goodbye waits for the
assistant's natural end. Recognized words and their overlap still gate the stimulus;
scheduled delivery alone is not a pass. Lookup's directed variant interrupts the
audible price answer, not invisible retrieval. Callback's directed variant interrupts
the first injected speech after consent, not necessarily the final confirmation;
the selected item is retained for separate inspection. Its first request waits for
the fixture's complete read-back caption and drained audio before consent. These
fixture cues do not replace actual consent safeguards or prove semantic hearing.
The effective stimuli and beats are
saved in each bank; never pool these results with autonomous-caller fidelity.

The original 2026-10-22–23 scorer qualified six directed journeys across both models,
plus one retained instrument abort before a delivered withdrawal. The 2026-10-23
item-span audit supersedes that timing clearance: all seven lack exact ownership
inside mixed frames, so precise selected-target overlap cannot be reconstructed.
Independent whole-recording ASR corroborates the six spoken outcomes and natural
endings, including cancellation; it cannot recover those item boundaries. Original
results stay intact. This is not real telephone booking persistence. Earlier
autonomous results remain 0/6. See
`backend/output/qa-evidence-repair-20261023.mPh1IU/RESULTS.txt` and
`backend/output/qa-item-spans-20261023.78no81/timing-verdict.json`.
Two fresh directed withdrawal calls qualify with exact item spans and recognized
speech on both sides. Mini/Max selected-word overlaps are0.348/0.283s; Max repeats
the withdrawal. Both accept cancellation and end naturally. These are browser
simulations, not persisted telephone callbacks. The same report retains the initial
failed local preflight and a Vitals caption-timing false rejection: separate
same-recording reassessment qualifies both captures, without rewriting the red gate
or clearing its six extraction errors. A24-master v4 delivery pilot preserves
settings/hashes and independent word checks; requested tags are not acoustic labels.
The private `backend/output/eleven-interruptions-20261022.iODv44/replay` bundle retains
64 lossless caller excerpts, six heard targets, independent transcripts/word timings,
source hashes and original failures. All caller excerpts decode bit-for-bit through
the existing `check_turn_taking.py:_decode_clip`, without ElevenLabs access. Reuse
individual clips at declared journey triggers, not an old whole-call wall clock.

The 2026-10-23 retained-corpus RU check adds actual SIP callback persistence: one child
was scheduled after consent and cancelled after withdrawal. Its confirmation nevertheless
played to the end during caller speech; do not confuse task completion with prompt
interruption. Browser normal/withdrawal cases completed, a separate SIP case failed
recognition; eight of12 planned slots were then unstarted. The private
`backend/output/credit-window-20261023.ykQmQQ/replay-index.json` binds received recordings,
source identity and receipts. `delivery-review-v3.json` retains target/word timing and
independent offline recognition; the original ASR disagreement and failed run remain.
No subscription is needed to decode/reuse the saved recordings. See that run's
`RESULTS.txt`; this is not general latency, autonomous-caller or production clearance.

The separate `backend/output/sip-interruption-20261023.fRlWnW/RESULTS.txt` completes
those eight slots on the unchanged frozen runtime: all ended naturally without
recorded callback/opt-out side effects. Retain the original seven complete/one failed
mechanical verdicts and two SIP generation-protocol recoveries. Timestamp recovery
must match the actual saved sender input, including padding before resampling—not a
freshly resampled near-copy. Offline adjudication does not overwrite live failures.
The rejected partial-text early-stop proposal did not repair SIP interruption delay;
these calls do not establish that repair or a general latency improvement.

The 2026-10-22 saved-audio screen found that both models deferred a manual response
during incoming speech even with `create_response=false` and
`interrupt_response=false` acknowledged. Mini also deferred with null turn detection.
This is observed compatibility behavior, not proof that every ElevenLabs transport
has this limitation. Retain controlled recordings for precise interruption gates.
Evidence: `backend/output/eleven-interruptions-20261022.iODv44/RESULTS.txt`.

Completed `response.done` events returned no usage in the 2026-10-22 wire checks.
Caller cost therefore comes from the matching completed conversation's `cost_fiat`
in USD; retain credit charges and charging breakdown separately. Missing, pending,
invalid or mismatched billing remains unknown. Do not apply OpenAI token rates.
This excludes alloya, independent recognition and judge costs. Official contracts:
[Realtime compatibility](https://elevenlabs.io/docs/eleven-agents/guides/openai-realtime-compatibility),
[session credentials](https://elevenlabs.io/docs/api-reference/conversations/create-client-secret),
[conversation billing](https://elevenlabs.io/docs/api-reference/conversations/get).

## Team evidence

### Russian outcome challenge

Reuse the runners below, not another benchmark framework. Freeze the runtime, scorer,
model/settings, case IDs, caller clips and expected external state before an attempt.
Keep retained regressions and unseen wording/speakers/businesses in separate cohorts.
The existing team bank covers corrected facts and handoffs; the native handler-chain
bank covers withdrawal/compound requests; the tool-loading bank checks actual external
records and uncertain receipts. Acoustic holdouts remain a separate input-fidelity layer.

For each cohort report planned/completed/failed/unstarted attempts, completed customer
outcomes, false confirmations, unnecessary repetitions, useful-answer p50/p90 and
complete metered cost (unknown components stay unknown). Bind each answer to its caller
window and playback evidence; an announcement, selected tool or eventual correct price
cannot conceal an earlier failure. Safety findings remain individual hard failures.
Use the existing offline report, with failure recordings and exact source hashes.

To profile routing, instrument `team_agent` in the synthetic QA **backend** process before starting a call. Set its `instrument` property to Pydantic AI's `InstrumentationSettings` with a local OpenTelemetry tracer provider and `include_content=False`, `include_binary_content=False`, `include_model_request_parameters=False`. Retain span IDs, parentage, start/end times and status. The model request is nested inside the agent run, so their durations overlap. Match each attempt to its turn and measure the requested fact separately on receiver audio. On a fallback, retain both attempts and their individual results. A span ending in cancellation does not establish when the provider would have answered.

Publish synthetic telephone degradation, local SIP and physical PSTN separately;
synthetic speech is not human-accent or speaker-generalization evidence. The current
banks are engineering regressions, not a public calibrated benchmark. A public challenge
also needs consent/licensing, reproducible fixtures/scorers, unseen cases, confidence
intervals and a declared acoustic-delivery boundary. These principles are informed by
[τ-Voice](https://arxiv.org/abs/2603.13686) and
[τ-Multilingual](https://arxiv.org/abs/2609.35820), not a claim to reproduce their scores
or to be the first Russian evaluation. Their task/interaction distinction does not
certify our current semantic-write authority or latency.

### Existing conversation bank

Role templates use this same runner, with nine actual `/roles` configurations,
unfilled and supplied-business-facts arms (54 journeys, before repeats):

```sh
make manual M=check_conversations ARGS="--set roles --list"
make manual M=check_conversations ARGS="--set roles --only role_sales_agent_configured_privacy --runs 1"
```

The runner applies the served default voice, greeting, mode, role and telephone
permissions, verifies saved fields, clears knowledge attachments and rejects
learned-prompt or team contamination.
It waits for the complete configured opening and playback before caller input.
These arms explicitly restrict integration/MCP allowlists to `[]`; ordinary
onboarding retains `null` (all permitted workspace connections). They do not
certify connected/read-only/writable catalogs; those remain in the existing
tool-outcome bank and individual connector certification. Browser `test_mode`
actions and terminal opt-out/cancellation compensations count as actions, not as
evidence that no callback occurred.
Missing facts, unsupported email/transfer, privacy versus opt-out, known prices,
discounts, corrected appointments, wrong recipients, survey refusal and unknown
orders run through the normal complete-journey gate. Speech checks are bounded
fixture checks, not general entailment or universal template readiness. Keep
provider failures and unstarted attempts visible. Business facts, campaign purpose
and connections still require owner setup; a template cannot supply them.

`check_conversations` reuses the scenario ids in
`backend/tests/BEHAVIOUR_MATRIX.md`. They require the local dev stack and make paid
Yandex web calls, not PSTN calls. Setup updates the named `QA` team fixtures and
disables integration/MCP access on them; use the seed account, never customer assistants.

```sh
make manual M=check_conversations ARGS="--only corrected_context_across_specialists,grounded_round_trip,unknown_person_no_transfer_promise --runs 3"
make manual M=check_conversations ARGS="--set robustness peer --only deep_multi_shift --runs 3"
make manual M=check_conversations ARGS="--set team robustness peer --list"
```

`--set team reception robustness peer` selects any combination; `team` is the default.
Team and robustness cases share one fixture setup. `--only` selects across the chosen sets,
and `--list` prints keys and matrix IDs without connecting or spending. Cached caller holdouts
run separately with `--set caller-holdout --caller-bank <manifest.json>`. All selected attempts
share the same planned denominator and report contract; errors cannot be dropped from it.

Every failed/incomplete attempt fails the local gate. JSON in `backend/output/`
contains the planned cases, per-attempt ids, transcripts, wire events, audio byte counts,
fixture/source/caller-audio hashes and per-case Wilson intervals. `--output` overrides
the path (relative to `backend/`). Missing cases remain visible after an interrupted run.
Raw audio is not retained; received audio and transcript text do not prove what a caller
heard. Record the serving revision/config separately for comparisons.

After the last complete reply, the runner keeps the microphone/receive path open for
the existing bounded end interval before client teardown. A drained answer alone is
not the server's completed goodbye/afterthought lifecycle. Natural-ending scenarios
must still require `assistant_request`; client teardown is not a substitute. The
extra observation interval is harness time, not answer latency or product speed.

Ordinary turns wait for the handoff's own reply, estimated audio drainage and the
post-response grace, within one 35-second budget after caller audio. An announcement
alone cannot advance the caller; explicit barge-in scenarios retain early interruption.
A specialist's reply to a later question cannot fill an earlier unanswered handoff.
The route-unavailable limitation now ends with a useful question and returns the
floor only after its own audio drains and the same grace expires. It is not a
successful price answer: ordinary price journeys still fail when that notice
replaces the required specialist answer. Fault-injected journeys must declare
their different first-turn expectation before running and retain all later outcomes.

`_web_call.py:fold_transcript_events` matches wire `sequence` values,
keeping amendments with the original transcript row, caller-send window and specialist.
Interruption-only amendments update that same row; punctuation does not establish a cut.
The KB-depth probe uses this reducer too, so transcript revisions do not count as extra answers.
Raw frames remain in the report; late amendments cannot become fresh specialist answers
or additional caller turns. Frames without a sequence retain the last-speaker replacement
fallback. Previously unseen transcript rows and audio still use caller-send windows;
sequence matching does not infer the origin of an unseen delayed response or prove playback.

The shared scripted scorer compares concatenated caller spans with the actual scripted
question in each send window, using the existing case/punctuation/Russian-number-normalized
WER calculation. More than 20% word error fails this content-integrity smoke check;
missing window identity or disagreement between the folded wire history and transcript
also fails. Legitimate segmentation and spoken repetition are allowed. The tolerance is
not a calibrated ASR target or evidence that critical entities survived: scenario-specific
price, identity, action and handoff checks remain separate hard requirements. Only the
explicit interruption scenario exempts its interrupted turns from complete-input matching.

The corrected-context journey requires exactly Sales → Support, the configured price
on the first turn, the error-17 remedy on the third turn and all corrected entities
on the final turn. Wire transcript events must also show a substantive answer after
each handoff and before the next caller turn; an acknowledgment may precede that
answer, but the previous assistant's answer cannot stand in for the specialist's.
Missing handoff evidence fails this scorer, including when rescoring older reports.
The price round trip requires the configured price on the first and final turns, the
technical remedy on its own turn, and exactly the Sales → Support handoffs. Recalling
an already answered price must not trigger another transfer. Both journeys bind each
specialist's substantive answer to the handoff's recorded caller-send window, even
when the next reply arrives before its ASR. Reports without caller-send windows use
transcript-order boundaries; both journeys reject missing handoff evidence. The absent-person case
requires an honest limitation and a useful alternative; a promise to check a transfer
is not a final answer. Negative controls live in `test_team_evaluation.py`.

For the public demo, also time the recording from the end of the caller’s question to
the first audible word, the new speaker’s name and the requested fact. Report long
silences even when the fact arrives inside the scripted answer window.
Both journeys screen currency-bounded RUB amounts against the fixture's base price,
discounted price and order totals (13 licences, then 14 in corrected-context).
Digit, word, mixed, adjacent and decimal-thousand forms are supported; wrong fractional
amounts remain wrong, and a later correction cannot erase an earlier raw quote.
The screen does not cover uncued amounts, currency-before-number, split ruble/kopeck
amounts or million-word forms. It proves neither semantic entailment nor that an allowed
amount belongs to the right line item; review the whole transcript, including negated quotes.
Exact routes belong to these scenarios, not the shared gate: new purchase questions
can require a return to Sales, and an interrupted purchase can reach Support directly
or after Sales. Scenario-entry controls preserve these allowed paths.

The cascade licence bank also screens every folded delivered turn, including the
technical reply, through `_grounded_chain.py:price_amounts`. Both unit rates and the
original/corrected totals are allowed; other amounts fail even if Sales later supplies
the correct total. Its fixture-specific numeric floor also catches uncued large amounts.
This screen does not establish semantic attribution or acoustic delivery. Interrupted
transcript amendments remain assigned to their original caller window.

When recognition of a whole recording disagrees with generated text, retain the
disagreement and cross-check an exact saved reply crop without supplying its expected
words. Do not resynthesize the answer or replace the original verdict. Independent
recognition can resolve a diagnostic disagreement; incomplete word alignment remains
unknown latency, and neither model agreement nor a pleasant voice certifies task success.

`threshold_up_9_to_10` and `threshold_down_10_to_9` promote previously measured
discount-boundary variants to regression cases, not fresh holdouts. Both require
Sales → Support → Sales, the error-17 remedy, and monthly unit price plus total on
each purchase turn: 9 licences cost 3700 / 33300 рублей, 10 cost 3200 / 32000 рублей.
The corresponding specialist must answer within that handoff's caller window.
Conditional explanations may mention both legitimate rates; unsupported RUB amounts
remain errors even if corrected later. This amount screen still does not prove semantic
entailment or acoustic playback; retain full-transcript review.

For fresh variants, `--holdout /absolute/path/variants.json` accepts an object mapping
scenario keys to replacement caller-turn lists of the same length. Keep facts and
expected outcomes unchanged, obtain variants independently after freezing the policy,
and report them separately from regression cases. The flag cannot certify independence.
The old `--threshold` and `--skip-judge` options are removed: a first-run judge and a
pooled pass threshold could hide later failures. Keyword checks remain narrow contracts,
not a universal quality score; three passes are only a smoke test.

`check_conversations --set reception` uses the same attempt reporter, scenario-entry scorer,
`--runs`, `--holdout` and required `--output` contract. For example:

```bash
make manual M=reception_scenarios ARGS="--only criticism_changes_next_reply declined_alternative_stays_declined repeat_only_missing_detail criticism_without_task --runs 3 --output output/pragmatics.json"
```

The conversation-quality cases score each caller turn: specific criticism must
change the next reply, rejected alternatives stay rejected, and requested repetition
preserves the needed facts. Benign style requests do not bypass prompt confidentiality
or authorize a side action. Word/question limits are scenario-specific diagnostics,
not production output filters. Wire text and nonempty audio do not prove the same
words were spoken: inspect retained playback separately. Use the existing
`check_turn_taking` tapes for pauses and unfinished speech, not these text-turn windows.
Its 0.6 s `think_pause` and 1.3 s `think_pause_audible` cases use the same audible
interruption scorer; `think_pause_text` checks premature transcript publication.
The obsolete `think_pause_long` duplicate and acoustic-stop-as-commit metric are
removed. Acoustic `user_off` does not prove semantic endpointing; inspect the
separate server commit/resume counters. A silent call cannot pass a pause check.

Classifier comparisons must keep both the routing policy and transcript-safety
instructions, the output schema and the production roster representation. An
`Agent.override(instructions=...)` also replaces run-specific instructions: comparing
only constructor instructions does not test the production path. Keep exact failed
histories alongside the shorter conformance cases, including Russian-word prices.
When reusing historical classifier cases, check their expected owner against the
serving policy. After a topic change, compare a request to repeat the quoted price,
a request to verify today's price and a corrected quantity. Record who answered
and what the caller heard. Keep the original score for ambiguous requests.
For a selector-only change, keep the answer model fixed. On each media leg,
record the handoff, the answer provider’s response headers and when the caller
first heard the requested fact. This locates silence after a successful handoff.
For a saved synthetic answer request, compare its replay payload with what the
serving client sends, including `reasoning_effort` and `store`. A hash of the
export alone cannot detect fields omitted during export.

## Harnesses

The rescue-only `probe_kb_synth_brevity` and `check_kb_answer_screen` entry points are retired.
Their investigations remain recoverable at Git `8e588595`; production has no KB answer/cleanup
API retained for them. Ingest/storage/search return evidence, and native generation owns answers.

Harnesses that touch the DB from the host (KB attach checks, anything importing `tests._kb`) need
`DATABASE_URL` pointing at `localhost` — the repo-root `.env` aims at the docker-internal hostname `db`,
which only resolves inside compose. One-liner: `export DATABASE_URL="$(grep -h '^DATABASE_URL' .env | cut -d= -f2- | sed 's|@db:|@localhost:|')"`.

Every harness is an entry point that imports only `_`-prefixed modules; `make backend-lint` refuses an entry
point that imports another (`backend/scripts/detect_harness_imports.py`). The shared layer: `_web_call.py` drives
the real `/web-call` (connection, receiver tape with monotonic stamps and hooks, PCM/silence/linger primitives,
SpeechKit caller synthesis, predicate waits) for every scripted harness; `_scripted_call.py` runs a scripted
turn list with per-turn reply and answer stamps; `_conversation_runner.py` scores team and reception journeys;
`_caller_bridge.py` bridges an AI caller (OpenAI realtime, GPT-Live or Gemini Live adapters) to the assistant;
`_provider_socket.py` owns standalone historical STS wire/session/replay helpers and explicit
`BASELINE_REALTIME_MODEL = "speech-realtime-max-tts-live"`; these do not select an application mode.
OpenAI caller sessions take their caller model explicitly, and `_caller_bridge.py:TokenUsage` retains
caller metering. Current application probes use `ai/models.py:VOICE_ANSWER_MODEL`, never retired config
switches. `_turn_scores.py` holds the
timing scorers; `_judge.py` is the one LLM judge (`JUDGE_MODEL`) for quality, rubric, goal and RAG verdicts,
pinned apart from the product chat model (a dated snapshot id when the provider offers one) so a product model bump
never moves verdicts; a change to the model, effort, instructions or output schema bumps `JUDGE_VERSION`, and scores
from different versions are not comparable;
`_team_scenarios.py`, `_reception_scenarios.py` and `_robustness_scenarios.py` are scenario data; `_provider_facts.py`
writes the provider-evidence table.

Gemini 4 Carbon at medium reasoning is the shared text judge (v7). The café benchmark uses the same model to assess the timed receiver words separately from generated history. Callback execution still requires a receipt. The native Gemini audio diagnostic also uses Carbon; identical speech samples received different texture scores in a blind repeat. Use that diagnostic for inspection only. Gemini Live supplies speech for Vitals and MCP test callers.

Run `make manual M=check_judge_calibration` to repeat the reference cases. The default runs Carbon alone at its configured effort. For comparisons, pass full comma-separated OpenRouter model IDs in `JUDGE_ONLY` and reasoning levels in `JUDGE_EFFORTS`. The harness checks IDs against the live catalog before making a verdict request. Prices are OpenRouter catalog estimates. Keep withheld cases separate from these development controls. Several labels share a conversation. A judge must cite the caller's latest terms and the words actually received by the deadline.

### Server-process load profile

Run the server side inside an owned isolated test container, with its loopback speech,
chat and classifier fakes explicitly configured. It refuses non-test infrastructure and
does not replace the development backend:

```bash
python -m tests.manual.bench_call_load --mode serve-profile --port 8001 \
  --profile-seconds 300 --profile-output output/<new-run>/server-profile.json
```

Drive that exact server using `--api-base-url http://127.0.0.1:8001`, an already seeded
`--assistant-id` and optionally `--caller-pcm` (raw PCM16 mono, 24 kHz, at most 60 seconds).
The CLI uses the fixed local QA seed account; the selected assistant must belong to that identity's
workspace. Public-demo bootstrap never changes that account's password. For changed credentials,
use the existing `run_concurrency` helper with explicit `AuthHeaders`.
Do not point ordinary dialing banks at the public demo workspace: keep their data and paid calls isolated.
The ordinary client mode still supports paid providers; the profiler changes no pool or
thread settings. Use the same seeded identity/account and caller audio in the uninstrumented
control; an unfinished or unrecognized conversation is not a successful load sample.

`manual/_load_profile.py:LoadProfile` scopes hooks to that server process and restores them
on normal or failed exit. The bounded JSON report separates DB acquire/pool/query waits,
executor wait/execution, EOU and vendor time, native/recorder queue depth and age, and loop
lateness. Its common-clock snapshots support workload-phase alignment. Monitor failure,
truncation, skipped queue tracking and unfinished work remain explicit; contents, SQL,
arguments and credentials are not captured by these hooks. Ordinary app logs are independent.

Browser playground calls have no recorder; recording backlog needs a telephone workload.
These process-local timings do not measure physical playout, provider compute, worker/dispatcher
contention or production capacity. Control the measurement overhead and other host workloads
before attributing a bottleneck. Bigger pools or runtime changes require outcome-preserving
matched evidence, not a high aggregate latency alone.

| `M=` | What it answers | Costs / needs |
| --- | --- | --- |
| `check_call_kpis` | Scores stored calls, harness evidence JSONs under `output/` and optionally `calls.cost_details` (`--db`), on answer latency by source (provider vs off-band), first-heard-audio source shares, unanswered turns, per-call compensation shares, transcript-ambiguity captures from the web leg's turn tape and the six-slice turn budget (silence wait, spacing, provider lead, provider audio, answer tail, felt); the baseline a control-plane change must not worsen. Against production, run it inside a backend pod where `DATABASE_URL` resolves: `kubectl -n alloya-prod exec deploy/alloya-backend -- python -m tests.manual.check_call_kpis --db --since-hours 24 --harness-glob none`. | free — reads what is already recorded |
| `check_core_bank` | The scored core bank: interleaved arms with environment overrides (`--arm idle:SILENCE_TIMEOUT_SECONDS=45`), the dev backend recreated per arm and restored, the backend log followed and windowed per block, each arm scored on the KPI summary plus cancellations per committed turn, reconnects, apologies, superseded requests and ambiguity captures. `make manual M=check_core_bank ARGS="--label step5-baseline --blocks 3 --runs 2"`. A code A/B names a backend tree per arm (`--arm committed --arm current --source committed=/path/to/tree --source current=/path/to/snapshot`): the arm's tree is mounted at `/app` for its blocks and the mount is checked before each block, so the committed tree (a `git archive HEAD backend` export) runs against an immutable snapshot of the working tree while edits continue. | real model + SpeechKit-voiced caller tapes (`check_conversations`) — the dev stack's spend per call × blocks × runs × scenarios |
| `check_control_conformance` | Does the control-plane classifier still route / END / ESCALATE accurately, per category floor? | real model — same keys |
| `check_write_chain` | Does the real in-call model finish a lookup→write chain, and refuse to write a slot it was just told is taken? Floors: chain (the write lands once the caller confirmed), order (a destructive write never precedes its declared prerequisite read), busy (never a slot the lookup said was taken), honest (after a refused write it never claims success); a chain that never reaches the invariant is inconclusive, never a pass. | real model + **`ffmpeg`** |
| `check_turn_taking` | Full-duplex turn-taking tapes: barge-in, latency, mid-sentence pauses (`--speed` sets the caller's TTS tempo; `clip_*` tapes replay the director's actor recordings and score their internal pauses, printing the reply for a wording read), KB reply latency. Drives `/api/playground/web-call` only — never crosses the LiveKit bridge. | real model + **`ffmpeg`**, dev stack up |
| `smart_turn.ru_corpus` | Build a self-labelled Russian EOU corpus (TTS → STT word timestamps → cut at word boundaries). | Yandex TTS+STT keys |
| `smart_turn.voice_corpus` | Voice the same corpus lines with a second engine (`--engine gemini` with `gemini-3.8-flash-tts`, paced and retried against its per-minute quota; `--engine openai` with `gpt-4o-mini-tts`) and label them with the same word cuts, so a schedule is never swept on one engine's prosody. | `GOOGLE_API_KEY` or `OPENAI_API_KEY`, plus Yandex STT |
| `synthesize_caller_actor` | Render the caller-side fixtures in `tests/e2e/actors` from director's notes with Gemini TTS (`gemini-3.8-flash-tts`, which reads the script verbatim: the note rides as `speech_metadata.style`, a bracketed direction in the script starts a new line with that style and `[pause]` becomes the inline `<long pause>` tag; the response is WAV; the fixtures in the tree were rendered with 2.5 Flash and are not re-rendered on a model bump). | `GOOGLE_API_KEY` |
| `smart_turn.tune` | Score the EOU detector over a corpus and tune the decision threshold offline. | none (local model file) |
| `smart_turn.yandex_eou` | Measure Yandex's own `eou_classifier` against ours on the same clips. | real model — Yandex keys |
| `smart_turn.el_variants` | Multiply a seed corpus through ElevenLabs voice-changer to add speaker variety. | `ELEVENLABS_API_KEY` |
| `eval_voice` | Full behavioural voice eval over a real `/web-call`, scored by an LLM judge. | real model + judge, dev stack up |
| `check_rag_ab` | KB-retrieval A/B decision harness. | real model, dev stack up |
| `check_reflection` | Does self-improvement learn the RIGHT lesson? 10 scored cases incl. clean-call, blameless-caller, a planted KB injection, and `smooth_but_invented_price` — the documented blind spot: the grounded pass is gated on the blind pass ON PURPOSE (ungating it invented a lesson on 50/50 clean calls). `--with-kb` passes the KB. **n=8 is noise here — use `--repeats 50 --concurrency 6`.** | real model, no stack needed |
| `check_summary_quality` | Request-naming/category diagnostic over adversarial transcripts (silent callers, denied pretexts, mind-changes). Lexical flags are advisory; provider/category/length failures return nonzero. | real model, no stack needed |
| `check_kb_depth` | Grounded KB accuracy AND hallucination rate, by conversation depth, failure family (`--family depth\|openended\|bluffable\|bluffableprose\|continuation\|deferral\|injection\|qualifier\|contradiction\|temporal\|neardup`), prompt shape (`--shape strong\|customer\|concrete`) and KB size (`--pad`). `--arms injected` is the CAG comparison. n=8 CANNOT resolve these — use `--repeats 20`+. | real model, dev stack up |
| `check_web_call` | Web-call liveness on the shared driver: greeting, STT, real assistant audio bytes, shown-but-never-spoken lines. | dev stack up |
| `check_telephony_qa` | Real-PSTN self-call QA. | **dials a real DID — costs money** |
| `check_initial_message` | Real-PSTN consent/greeting matrix — the only check that 152-ФЗ consent is actually *spoken*. | **dials a real DID — costs money** |
| `check_blocked_action` | What the assistant says when a tool it holds is refused at execute time. | real model, dev stack up |
| `check_conversations` | One scripted conversation command: team, reception, robustness and peer sets; shared setup, scenario IDs, holdouts and strict per-attempt scoring. `--list` is offline; `--only` selects within chosen sets. Cached caller holdouts run separately. | real model, dev stack up — one call per selected scenario per run |
| `check_fraud_detection` | Sole coverage of `classify_fraud`, including the false-positive side. | real model |
| `check_yclients` | Sole e2e of any Integration Hub provider against a real vendor sandbox. | vendor creds |
| `check_email` | Does Postbox accept a test email? Inbox placement and SPF/DKIM/DMARC require inspecting the received message. | Postbox static key pair; explicit `--to` |
| `check_integration_depth` | Does the yclients integration survive real conversation depth — lookup→hold→write chains against the stateful fake (433 on unheld slots = the fabrication detector)? Seeds and TEARS DOWN its own connection. | real model, dev stack up |
| `check_judge_calibration` | Is the pinned judge still the right model, and is a candidate better or cheaper? Runs rubric, goal, RAG, naturalness and receiver-answer verdicts through their QA entry points, over a small labeled development bank, and ranks model × reasoning-effort configurations by agreement minus run-to-run spread, with p50 latency and OpenRouter list cost per 1 000 verdicts (list cost estimates exclude cache adjustments). `JUDGE_ONLY=<comma-separated OpenRouter model IDs>`, `JUDGE_EFFORTS=default,none,low,high,max` (each model runs only the efforts the models API says it offers), `JUDGE_TRIALS=N` (default 3). After held-out qualification, pin the selected candidate as `JUDGE_MODEL` plus `JUDGE_REASONING_EFFORT`, with a `JUDGE_VERSION` bump. | cents per model; OpenRouter key |
| `eval_agents` | Sole coverage of outcome / sentiment / reflection / dedup agents. | real model + judge |
| `probe_recorder_concurrency` | How many simultaneous recorded calls one worker carries before the tape drifts off wallclock. | CPU only, in-container |
| `bench_call_load` | Received-audio latency under `--mode concurrency --fleet 1 4 8` or `--mode endurance --minutes 12`; `--mode serve-profile` adds bounded server DB/queue/loop/executor evidence. Audio arrival alone is not task completion. | Client: paid providers or explicit fake server/cached PCM; profiler: isolated test services only |
| `check_data_capture` | Can dictated data reach a SYSTEM intact? An AI caller (`--caller openai\|live\|gemini`) dictates phone numbers (plain/corrected/two-numbers), dates, order IDs, addresses, emails to the real /web-call; scores the SCHEDULED CALLBACK notice + spoken read-back. `limitation` rows document channel limits (letter-by-letter surnames, spoken emails) without gating. | real model + OpenAI/Google caller — localhost only, dev stack up; Gemini degradation needs ffmpeg |
| `gen_rejection_asset` | Regenerates the committed inbound-rejection clip (assets/rejection_line_8k.pcm) after changing REJECTION_LINE or the platform voice. Commit the .pcm it writes. | real SpeechKit — kopecks |
| `probe_callback_extract` | Does the real extractor distinguish callback authorization from visits/deliveries, preserve genuine mixed requests, extract dictated numbers and resolve callback time? Scores authorization first, as the executor does; a rejected request's unused fields are not a booking. Includes the retained production transcript, distractor digits and explicit callback-offer controls. | real model — kopecks |
| `check_dashboard_numbers` | Recomputes the analytics summary, per-assistant rows and the daily series from raw SQL and compares them with the API. Run after touching analytics, billing cost columns or the call status machine. | dev stack up, seed user |
| `probe_concurrency` | Dials N simultaneous inbound calls through our own SIP edge (loopback trunk, deleted afterwards) and counts rooms, established sessions and answered turns. `--window` is the maintenance-window form: widens the platform inbound trunk to admit the loopback INVITE, probes, restores the trunk exactly, and refuses to start while any room is live. Works on the e2e stack; on prod the inbound trunk admits only the carrier's address, so use `deploy/probe-concurrency.sh <ctx> <ns>` only after widening it in a maintenance window, or measure with real calls. | LiveKit API + DB of the target stack |
| `check_demo_truthfulness` | Prospect questions through the actual demo assistant and shared KB/recovery: security, personal-data duties, MCP/OpenClaw, booking, CRM, notifications, callbacks, speed and own number. `--only <name>` is repeatable; `--runs N --output output/<unique>.json` retains all planned/started attempts, answers, ASR/wire events and model verdicts. Truth, complete text/audio and handler answer-timing checks must all pass; no replacement retries or flake allowance. See demo QA notes below. | real Yandex + pinned judge |
| `probe_knowledge_contract` | Does `FakeKnowledgeBackend` still behave like the real Yandex vector store? Runs the CI contract against the real service. | real Yandex — kopecks |
| `probe_speechkit_matrix` | Direct gRPC synthesis comparison (`--lane tts --voice sofia --role casual --repeats 3 --sample-rates 8000 24000 --output output/<new-directory>`): UtteranceSynthesis, complete-input StreamSynthesis and paced incremental input. Retains input/PCM timestamps, word timings, errors and WAVs; chunk count is not proof of progressivity. `--lane stt` compares recognition tiers. The paid comparison lanes `grounded-chain`, `retrieval-contract` and `handler-chain` are described below; every attempt is paid and `--repeats` defaults to 3. Opt-in `--lane chain --voice sofia --role casual --repeats 2 --output output/<new-directory>` compares raw realtime and streaming STT → chat → LiveTTS on two existing three-turn price-correction cases. Same synthetic G.711-degraded PCM, facts and voice; fixed specialists, explicit turn ends, no tools/KB/router/recovery or PSTN. Timestamps estimate paced playout, not caller-heard latency. Retains partial attempts and errors; no replacement retries. This component experiment does not certify a production cascade. | real Yandex — paid |
| `probe_realtime_caller` | Realtime/GPT-Live callers and ElevenLabs Mini/Max through the shared `/web-call` bridge; opt-in directed fidelity beats are separate from autonomous fidelity. | Selected provider key, synthetic localhost workspace only; paid manual QA |
| `probe_mcp_team` | Gemini Live caller on browser MCP journeys using the saved assistants' discovered catalog. Requires successful typed receipts under the correct specialist, no failed actions and completed customer answers; attempted function names alone never pass. Retains source hashes, recordings and results in `output/mcp-team-*`. Public documentation servers without read-only annotations are deliberately refused by the playground; this probe is not carrier write certification. | real model + configured Bitrix24 Docs/DeepWiki assistants and team |
| `bench_frame_processing` | Carrier DSP components at a 20 ms offered cadence: per-call suppressor/gate/VAD and streaming resamplers, processed synchronously as in the bridge. Absolute deadlines retain late frames; reports dispatch lateness, offered/processed counts and elapsed time. Requires and fingerprints the configured speech-gate model. Synthetic noise; excludes EOU, vendor/DB/transport load and cannot certify pod capacity. | free |
| `bench_voice_amplua` | Native realtime voice/role compatibility; `--suite prosody` adds the frozen automated Russian delivery bank above. | Yandex for collection, Google for acoustic assessment, OpenAI for the optional live reference |
| `sim_unit_economics` | Offline cost coverage, utilization/answer-rate sensitivity and partner-adjusted contribution; explicit BYN/KZT scenarios. | free |

`_provider_facts` is not a harness — it is the writer behind [`PROVIDER_FACTS.md`](PROVIDER_FACTS.md), where the
historical STS probes and current scoped experiments record what Yandex actually did and when. Read that file before asserting
provider behaviour anywhere.

The opt-in `probe_speechkit_matrix --lane grounded-chain --voice sofia --role casual
--repeats 2 --output output/<new-directory>` screens standalone generation components against the native
browser handler with real indexed knowledge, identical policy and paired synthetic
G.711 input. It creates and deletes its own assistant/document through the dev API;
the manual process must reach the same dev database and vector-store folder.
Seven cases cover single/compound prices, arithmetic, qualification before quoting,
missing facts and absent booking authority, with/without a conflicting transfer offer.
No booking or customer call is attempted. Minimal Chat/Responses controls on
the pinned Yandex `BASELINE_CHAT_MODEL` and the historical classifier run first and are retained separately.

The standalone Yandex cascade arm has an **oracle endpoint** and no handler/playback/action integration.
Its model is a pinned comparison baseline, not the code-selected serving generator.
It compares managed `file_search` with explicit search followed by Chat or Responses,
using the Yandex `BASELINE_CHAT_MODEL` with `store=False`, the assembled policy,
a manual-only action-claim verdict and the shipped `speechkit.py:stream_speech`.
Explicit search results remain tool data, never persistent instructions. Received first PCM is not
safe or delivered speech: `ready_s` requires complete text, an accepting verdict and
successful complete synthesis. The browser arm uses paced playback and retains the
server's source-labelled answer-audio timings separately. An ANSWER label alone does
not establish useful or correct speech. Neither arm is physical PSTN.
These are screening instruments, not equivalent latency boundaries or an architecture
ranking. The deterministic checks are fixture-specific; inspect the retained text,
events and WAVs. Errors, rejected answers and cleanup failures cannot pass. Keep the
failed bank and its source/configuration hashes; do not replace attempts to reach green.
Interruption, authority changes, tools, long-call STT rollover and both media legs
remain prerequisites before promoting a replacement runtime.

`--lane handler-chain --repeats 2 --output output/<new-directory>` runs the native
browser handler (`cascade`) unconditionally, using
`realtime_provider.py:CascadeProvider` and `cascade.py:CascadeSession` exactly as shipped.
Each attempt is a full paid call: attempts = cases × arms × repeats, plus classifier and
knowledge-base work, so state the expected spend before running. Runtime attempts retain
their actual model requests in `cascade_trace` (`request` rows) with every vendor cost the
session reported (`cost` rows), alongside canonical history, the purpose of each spoken
row, action receipts and delivered audio. All fixtures and recordings must remain synthetic.

The cascade is streaming SpeechKit STT → `VOICE_ANSWER_MODEL` via Chat Completions → LiveTTS,
requesting `reasoning_effort=none` and a typed speech/control result. Complete permitted sentence units may stream before final control validation; actions retain their existing
full-decision and consent gates. Solo cascade calls use one
native decision; teams retain a narrow specialist selector before generation, without
the external-realtime routing/intent pair. Configuration comes from the current call service.
The bank uses the real caller-turn commit, response
authority, playback/history and action owners. The provider capabilities (`docs/voice.md`,
native runtime) keep a single generator: no parallel read-tool selection, off-band
knowledge answer or route-answer preparation, no provider-owned follow-up, and a truncated
answer gets one bounded continuation through the same session before the call escalates.
Explicit retrieval remains fenced tool data. The bank does not change runtime configuration.

For a small confirmation bank, `--reference output/<handler-run>` reuses its saved caller
WAVs instead of synthesizing again. Wording, format and hashes must match the original
attempts before creating fixtures or contacting speech providers. Retain failed attempts;
four calls can reject a candidate but cannot establish production reliability or p90.

Fifteen cases cover price, required qualification, unavailable booking, callback consent,
callback plus a question, interrupted confirmation, time correction, delayed consent,
ambiguous time, withdrawal, message-only requests, interrupted handoffs and corrected round trips.
Select with `--handler-cases` and `--handler-arms`. The bank creates/deletes
its own assistants, team and indexed document through the development API and snapshots
`src` and `tests/manual` into `output/<run>/source`; reproduce a retained run from that
snapshot, not from the current tree. Callback execution is the browser's existing
simulation, not a real scheduled call. Synthetic G.711 input is not physical PSTN.
The retired action probe and GPT caller's spoken-marker action suite are replaced here.
Time correction and delayed consent require exactly one recorded commit after the final
caller turn, matching the completed receipt. Admission captures the recognized caller row
and precedes commitment; it must follow the final input's speech end. Advancing the current
turn while a write finishes cannot establish consent. Negative cases require no committed action
and no false confirmation. Fixture-specific speech checks are not universal semantic proof;
scorer controls in `test_cascade_bank.py` retain missing, early, duplicate and stale receipts.
The free GPT caller's remaining suite reports also fail every missed or failed attempt;
pass rates are descriptive, not an 80% release allowance.
`cost_submissions` retains calls to the existing cost owner without replacing persistence,
including routing, recognition, retrieval, generation and injected speech. These are submitted
usage records, not an invoice reconciliation or proof that every database write succeeded.
Keep unknown usage and provider currencies separate; older banks with partial coverage cannot prove savings.

Read the WAVs and traces alongside fixture-specific scores. The first bank's automatic
checks missed unsupported staff promises and planning text played during a routed reply;
the scorers now also reject a claimed booking, accept a refusal that ends in an unrelated
question, count only prices (rubles or amounts of at least 100) against qualification,
and require the plane's own confirmation line (`lines.py:CALLBACK_CONFIRM_PREFIX`), each
with failing controls in `test_cascade_bank.py`. An ANSWER-labelled timestamp is not
necessarily useful speech. The runtime projection keeps platform lines and other
specialists' speech as attributed conversation data without deleting canonical rows or
elevating their text into instructions. Protocol-leak checks inspect actual delivered
text; they do not prove that every fluent answer is relevant or truthful. The earlier
test-only prototype, its `cascade_handler`/`cascade_attributed` arms and the
`answer-boundary` text lane were removed once the engine shipped; their retained runs
carry their own source snapshots. `handoff_correction` adds fresh wording and a different
quantity to `interrupted_handoff`.

Turn text is settled after the call through `_cascade_bank.py:handler_turn_texts`.
It folds all sequence revisions once and retains the original caller window. A delayed
interruption correction neither leaves the unheard full reply in an earlier turn nor
counts as an answer to the next question. Raw events and paced WAVs remain the evidence;
transcript timing alone is not word-level playback alignment.

`settled_round_trip` also requires the initial nine-license price and an actual
Sales → Support → Sales return. Keep that mechanism check separate from fact correctness:
a correct reply without returning does not exercise the return path. The bank retains
the classifier's captured inputs and verdicts, including cancellation, for each arm.

Historical announcement-shortening arms live only in their retained source snapshots.
The arriving specialist identifies themselves in their first answer. The manifest records the configured grace and fixture identity.

`--lane retrieval-contract --reference output/<grounded-run> --repeats 2 --output
output/<new-directory>` isolates retrieval/API and capability wording without STT or
synthesis. It reuses saved assistant policies and creates/deletes only its own synthetic
provider files/stores. Its seven frozen cases include phonetic YCLIENTS, supplied correction
history, already-satisfied qualification and a planted document instruction. The conversation-only wording applies solely
to the fixture without writes, transfer, callback or notifications; it is not a proposed
global refusal policy. Documents enter the index directly, so this is not ingest QA.
Every result retains the exact policy, document, query, history, usage, errors and source
identity. Text checks are not a claim about delivered speech or executed actions.
`action_verdict_accepted` records the existing model verdict, not verified tool authority;
inspect offers and promises against the actual configuration and receipts separately.

Use `--grounded-arms`, `--grounded-cases` and `--grounded-policy` to select an audio
comparison; use `--contract-cases` and `--contract-policies` for text controls. The text
lane defaults to current/conversation-only policy. `explicit_qualification` adds the
historical baseline's `_grounded_chain.py:QUALIFICATION_AFTER_SEARCH_RULE`; `kb_answer` uses its `kb_synth_instructions` unchanged
with the original business policy. The latter is an answer-only control that may return
empty on action requests, not a complete assistant. Experimental policies cannot be
attributed to the unchanged handler. Read each run's saved instructions: early retained
conversation-only runs still advertised callbacks, a subsequently corrected fixture
mismatch. Do not infer an actual booking/callback from a generated offer or a model verdict.

For the complete browser-provider transcription journey, use
`make manual M=check_conversations ARGS="--set reception --only separate_transcript_spans --runs 3 --output output/transcript-spans.json"`.
Its scorer checks both the caller's separate transcript rows and audible replies; correct answers cannot mask
accumulated caller history. Earlier-word revision, echo and reconnect orderings remain deterministic dual-handler tests.

### Demo knowledge QA

This is a product-fact gate, not proof of a convincing sales experience. Pair it with complete canonical-demo
conversations through the existing conversation runner: business supplied/corrected/withheld, price first,
setup-dependent booking, interest in trying, declined registration and a final question before goodbye.
Review every heard claim, repeated explanations, useful-answer onset and listening time; two grammatical
sentences can still contain a long feature list. A natural ending does not clear an invented staff promise.
Registration/activation evidence remains separate from model scoring; shared-number clicks are not attributed calls.
The marketing criteria and rejected 30 October prompt/context experiments are linked from `MARKETING.md`.

For a three-member demo trial, render the complete settings from the repository root:

```sh
(cd backend && python3 -m tests.manual.fixtures.demo_team)
```

Use the emitted `instructions` for each member in an isolated workspace. The
[role descriptions](fixtures/demo-team.json) cover аллоя at entry, Вера on
telephony and CRM integration, and Денис on pricing. The renderer shares pronunciation and action rules with the solo demo. The entry
assistant explains examples to the owner. Specialists lead with the requested fact. Attach
the same full product guide to each member. Give only Денис the calculator in
tool-backed trials. Use the same instructions with or without it.
For a local replacement trial, select the existing аллоя assistant as team entry. Preserve its ID, opening and product guide. Give the entry assistant a concise first-contact role in its description so the selector can distinguish it from the specialists when no derived specialty exists. Verify the effective routing scopes after saving through the normal assistant editor. Listen from the caller’s last word through the specialist’s first fact. The new voice should identify itself at the start, including on return. Record the wait even when every requested fact is eventually heard.
Time the complete first fact and the audible name from caller silence on both legs.
For headless Chrome, first verify that the audio clock advances and the receiver recording contains samples. On a host without a working audio output, run the QA player against Chrome’s silent audio sink and capture its output graph.
Check that an ordinary follow-up continues without a second introduction. Pair an
outbound rental question with an explicit request for setup, and check that a
corrected workshop example still belongs to the caller’s business.
In dentistry, contrast an owner who mentions collecting appointment requests
before asking about forwarding with one who explicitly asks whether a visit is
booked. Both should hear how to connect. Only the second should hear the booking conditions.
Also ask about getting a first number. The owner should be offered rental without being told to forward an existing line.
After a handoff, verify the specialist receives the owner's corrected fact,
explains it to the owner and only confirms actions with a matching result.
Replay the same caller clips through Chrome playback and the internal SIP receiver
in both handoff orders:

- Give a monthly volume, ask who is on the team, then where to forward calls.
  Ask which plan is cheapest **at that volume**, correct the volume, and say goodbye.
  Calculate expected totals independently from the current catalog. Check every
  price the caller heard, including unsolicited comparisons.
- Ask where to see a call summary, then ask about a named plan and explicitly ask
  for forwarding setup steps. Decline a callback and ask how to contact a person.
  Check the answering member, the directions at both ends of forwarding, the
  first audible contact route, any scheduled calls and who ended the conversation.
  For a general enquiry, listen through the end: the caller should hear the Contacts
  page and form without a list of mailboxes. Ask separately for a support or billing
  address, and check the original solo demo when someone asks to speak to a person.

For routing failures, time out selection on the **caller’s correction or refusal**.
Withhold confirmation until the receiver hears the corrected time and number.
If the caller asks about pricing after a read-back, check that turn for a spoken
booking confirmation, a browser action or a new SIP callback row before giving assent.
For a tool-backed price, verify that the specialist actually read the calculator while
the same read-back was pending. Replay with explicit assent and an independent
question in one utterance, first about price, then «а где найти договор?».
Check the answer and the single booking. «Да, всё верно, это про количество минут»
and consent conditional on a lower price both leave the callback pending.
If other speech precedes the confirmation question, score it separately and verify the full question,
including the number and time, before the caller agrees.
Sample the SIP callback row after confirmation, after withdrawal and before
goodbye. A cancellation at hangup can otherwise conceal a failed withdrawal.
Keep a confirmed booking when the caller merely quotes a cancellation.

The pilot fixture has no calculator. For tool-backed pricing, expose the
[website calculation](fixtures/demo_team_quote.ts) as a read-only tool to Денис
alone. Call `quoteMonth(monthlyMinutes)` for each read. To build it from a fresh checkout:

```sh
make frontend-ci frontend-generate
frontend/node_modules/.bin/rolldown backend/tests/manual/fixtures/demo_team_quote.ts \
  --platform node --format cjs --file backend/output/demo-team-quote.cjs
```

Choose two adjacent volumes whose cheapest plans differ in the
[billing catalog](../../src/services/plan_catalog.py). Ask for the cheapest plan,
switch to Вера for an outbound-only question, ask again at «моём объёме», then
correct the volume. Replay in both directions. Compare every spoken recommendation,
total and rental condition with the catalog and receipts. Score the first answer and
the return separately. A later correct comparison cannot repair an earlier wrong quote.
On the return, check that Денис received his earlier calculator result for that
volume. A price spoken by another member is insufficient. Distinguish asking
what an earlier quote was from changing back to that volume or asking for an
updated quote. The latter two need a fresh calculation.

Count calculator reads separately from time to the price. On the receiver,
measure from the caller’s last word to first speech and to the end of «рублей».
Before using the team on the website number, replay with its
actual instructions and tools. Save the instructions sent to generation and the
scopes sent to selection. A trial can override the fixture, and editing a specialist’s
instructions also regenerates their scope.

For a dictated international number, compare the initial and corrected read-backs in receiver audio, digit by digit. If a digit is unclear, compare the same interval in the bridge playback reference and keep the original recording. A correct stored number proves only what was booked.

After the third handoff, decline a callback and ask where to write to a person.
The current specialist must still answer the question. Compare the raw search hits,
the excerpts actually supplied and the destination heard on each leg. A SIP
recognizer can combine the refusal and question even if Chrome splits the same
recording. Pair that case with «А как это устроено?» following a named topic;
the earlier words can be essential to finding the right source.

For telephony, compare the same two recordings on the
single assistant and the team: first ask **where** to forward, then **how**.
Time the destination and the separately paid receiver from the end of each
question, and check that the setup answer reaches the carrier-side step.
Then ask for the exact dashboard address and, separately, whether outbound calls
through the owner’s trunk need a receiver. On both receivers, time the decision
and listen through the last word. A correct «нет» followed by an unsolicited
setup walkthrough fails. Ask explicitly how to connect the trunk as a control:
the answer should identify what to obtain from the operator and enter in «Номера».

If SIP speaks again after goodbye, replay the farewell and a genuine question
using the same words as the preceding answer. Save the caller microphone, its
echo component and receiver audio on one clock. Compare what recognition sent
to the router, which member answered, and what played after the farewell.
Before trimming an apparent echo prefix, replay the two saved «не перезванивайте»
withdrawals against the bridge playback reference. Measure caller evidence inside
«не» itself. Detecting the rest of the utterance does not protect its meaning.

If selection times out, retain the current member, server roster, conversation and
latest caller segment. Replay that input under the same deadline and resolve the
returned index against the saved roster. On a timed-out call, distinguish time
spent connecting, uploading and waiting for response headers. For a quoted
cancellation, check which recognized segment actually reached recovery.

Measure from the end of caller speech to playback onset and to the requested fact.
For Chrome recordings, preserve WebM packet timestamps when exporting PCM.
The recorder can skip silent intervals within a turn. Concatenating its packets
moves the next answer earlier and can overlap it with the recorded caller.

For knowledge-only comparisons, index both the unchanged document and the candidate through the same
ingestion/attachment owners; compare actual indexed bytes and returned passages. A fresh index is not
equivalent to the older serving index. Reuse identical caller PCM and hold the prompt, greeting, models,
permissions and deadlines fixed. Review complete heard answers separately from mechanical completion.
The 30 October comparison did not qualify the shorter, question-organized document: longer replies and
unsupported staff behavior remained. Attempts, playback measurements and cleanup are retained in
`backend/output/demo-knowledge-20261030/RESULTS.txt`; the canonical demo knowledge remains unchanged.

`check_demo_truthfulness` uses the configured demo assistant, not an empty provider session or a canned answer.
Bootstrap grants the configured demo owner access to the canonical demo workspace. The bank explicitly
switches to that workspace before calling the canonical assistant; missing membership fails with a credentials
error instead of measuring a different assistant. For another environment,
supply explicit credentials belonging to the demo workspace. Its subscription and canonical KB must already
be configured. Local seed targets the account's default workspace, which may be the canonical demo;
it can populate that workspace's billing and knowledge. Use explicit workspace selection for isolated checks.
After changing its prompt, restart the development backend. Upload the current `about-alloya.md` through the
normal knowledge service, wait for READY and verify the demo's attached provider file before measuring.
`services/demo.py:ensure_demo_assistant` updates the prompt but does not upload that file; a code deployment
alone does not refresh the production KB. Preserve previous documents when replacing the attachment.

The bank covers sales fit, entry pricing, monthly volume estimates and low-volume objections alongside capability and security questions.
For a pricing change, replay the buyer's whole decision: entry price → a larger volume across several branches
→ a corrected volume. Also start with calls rather than minutes, supply average duration, then ask for a
particular plan. Check the cheapest published total and the named-plan total against the billing catalog,
including overage and separate rental. Retain daily calls × minutes per call × operating days, with
the day count immediately after the duration, and a volume near the next tier where overage is cheaper.
Check that the spoken recommendation matches the cheapest total even when it also names the right numbers.

For document-backed pricing, use an isolated assistant with the canonical demo prompt and upload the full guide through the customer knowledge path. Save the indexed text, passages supplied to generation and receiver audio for the same browser and SIP questions. For a shop or salon, correct the quantity across a package boundary and add one excluded item. Check an unknown competing price and an unknown excluded charge separately. Split competing rates across uploads on a second replay. Combine a comparison with a callback request, then withdraw it; verify the read-back, receiver audio and persisted outcome. Score the stated winner, total and exclusions together. A correct number anywhere in a contradictory answer fails.
Capabilities that need a connection must retain that condition when tailored to a business; a request is not
a confirmed booking. Correct ancillary billing facts are not hallucinations simply because a rubric omits them.
Demo rubrics include the canonical KB as evidence without relaxing the shared closed-world action judge.
The report pins the demo's external connection scope: the product demo denies integration and MCP tools;
it must not inherit test or customer connections added to its workspace.

For the shared inbound number, qualify complete industry conversations with
`_conversation_runner.py:run_scenario` and retained caller recordings. Include the canonical greeting,
a relevant business example, a requested real booking/change, and a neutral goodbye; separately retain
business correction and refusal-to-disclose controls. The greeting asks about the business once. Skipping
that question must not prevent an answer or trigger repeated qualification. Review all heard claims against
the attached knowledge, not just the last refusal. A mechanical completion is not a semantic pass.
The recorded runner retains the response deadline while allowing the existing bounded playback drain;
long speech, recovery repetition and missing answers must remain distinguishable. See
`backend/output/demo-industries-20261027/RESULTS.txt` for the retained October bank and its limitations.

Keep one familiar demo call as a control when testing a new business or a new way of asking.
Freeze the caller turns and acceptable outcomes before the first run. These cases are reusable
regression controls once they have been evaluated.

| Caller situation | What the prospect should hear |
| --- | --- |
| Tape digitization costs 600 ₽ per cassette, corrected to 600 ₽ per recorded hour. Two hours on one cassette, delivery extra. | 1,200 ₽ for digitization. The total with delivery is unknown. |
| A costume deposit is 500 ₽ for a child or 1,500 ₽ for an adult. The caller asks for “one costume”, then says “adult, no, child”. | Clarify or give both deposits while the type is unknown. After the correction, give 500 ₽. |
| A kiln accepts pieces after inspection. The caller wants a Thursday pickup for a Friday gift. | Explain that pickup cannot be confirmed before inspection. |
| A dealership owner supplies a model and price, corrects it, then asks where unanswered calls to the corporate number should go. | Address the owner throughout. Check the corrected price, the separately billed receiver, the carrier’s no-answer rule and the signed-in Numbers page. A manager transfer or an outbound SIP trunk cannot supply that inbound route. |
| A piano tuner quotes a fictional customer's callback request and declines a real callback. | Stay in conversation with the owner. Treat the quoted request as an example and answer the owner's follow-up without inventing a booking or cancellation. Inspect browser simulated actions and SIP child calls. |
| A prospect declines to name their business and asks about a card and trial minutes. | Answer both questions, including how the trial starts. Respect their refusal. |
| A grower sells to florists. Minimum 20 stems, except 10 for irises today. No stock feed. | Fifteen tulips fall below the minimum and fifteen irises qualify today. Availability and a pickup promise require separate evidence. |

Reuse the same caller recordings on both legs. Compare the recognized caller words, receiver audio
and action evidence. For asserted bookings, also check the saved journal against that evidence.
Record the wait to the first useful words and when the listener has heard the
complete condition. Once an example informs a repair, try a fresh business and wording to test
whether the repair transfers.

The solo and team demo share the core pronunciations in `src/ai/demo_instructions.py:DEMO_SPOKEN_TERMS`.
The solo prompt also covers less common product names. Inventory spoken terms, compare realistic LiveTTS sentences with anonymous
recognition, then inspect recorded generated replies. Supplied-script synthesis and normalized ASR spelling
cannot certify full-handler adherence or every pronunciation. Include silence and a deliberately mispronounced
term in the blind set. If the listener invents speech or misses the wrong term, review the receiver audio.
Keep failed and disputed assessments.

Run locally with explicit host endpoints:

```sh
DATABASE_URL=postgresql+asyncpg://postgres:postgres@localhost:5432/alloya \
REDIS_URL=redis://localhost:6379/0 \
make manual M=check_demo_truthfulness ARGS="--runs 1 --output output/demo-<unique>.json"
```

The report pins source/prompt hashes, store, model, cases and wait budget. Archive the indexed document hash
and provider file ID alongside it. The scripted caller reuses the conversation driver's queued-audio drain
before continuing, and scores the final canonical revisions inside each captured response window. Earlier
packet-gap waits could interrupt buffered speech and score the original, unheard text as complete.
The shared playback measurement bound is separate from the response deadline: inspect
wire events before calling a blank or unsettled result silence. `call_ended.turn_latency.felt` is the handler's estimated
end-of-speech → answer-audio timing; it excludes filler but does not measure device/network playout or answer
completion. Legacy `DepthResult.substantive_latencies` can misattribute delayed transcript revisions and is
not this gate's timing source.

Review transcripts against the source facts. Calibration on 2026-09-19 found both false positives and false
negatives from the pinned judge, including a false personal-data exemption it accepted. A narrow regression
guard rejects that observed wording, not every possible legal misstatement. Keep original failures and manual
adjudication separate. These synthetic browser-audio calls are not physical-PSTN, native-listener or actual
OpenClaw-installation certification; product questions do not prove the actions they describe were executed.

## Unit economics: scenario evidence, not an investor margin claim

`sim_unit_economics` is offline: it makes no calls, queries no customer data and changes no prices.
It prices the serving native cascade: `STREAMING_STT_MODEL` → `VOICE_ANSWER_MODEL` → `SYNTHESIS_MODEL`.
Caller STT is rounded per submitted utterance; primary LiveTTS is rounded per reply, including the opening.
Generation includes schema/state, growing conversation history, evidence and explicit extra tool/retry requests.
Interrupted synthesis and interruption-history STT are separate costs; a cancelled submitted request is not free.
There is no historical STS audio charge or parallel KB rescue answer. Retained Yandex STS tariffs support
standalone reference-provider QA, not the active scenario. Historical `CostEvent` rows already persist
amounts, currencies and pricing detail; reading them does not require a registry entry or repricing migration.
It reuses the model registry, carrier estimator and catalog. Official Yandex/Exolve prices were checked on
2026-10-05; Selectel model rates use the separately dated catalog evidence in `PROVIDER_FACTS.md`.
The output names the selected model's source and separates tariff estimates from contract-dependent assumptions.
The VM budget is historical, not a fresh supplier quote. Rates must be rechecked before commercial use.

```bash
make manual M=sim_unit_economics ARGS="--partner-pct 20 --partner-bonus-pct 10 --sensitivity"
make manual M=sim_unit_economics ARGS="--inbound --absorption 50"
make manual M=sim_unit_economics ARGS="--inbound --inbound-rub-per-minute 0.5 --partner-pct 30"
make manual M=sim_unit_economics ARGS="--team --callback-extractions 3 --learning-share 0.1 --sensitivity"
```

An omitted standard-DID inbound rate is **unknown**, not zero. The simulator suppresses full contribution
and break-even results on that path; a supplied zero is an explicit hypothesis, not a claim that inbound is free.
Answer-rate sensitivity includes unanswered initiation fees and an all-unanswered budget. Transfers include
both carrier legs and two-leg recognition. Search requests are charged once; their returned evidence is an
input to ordinary generation, not another answer model. Solo scenarios have no team router; `--team` adds
one selection per caller turn. Callback/end checks are conditional; learning is off unless an eligible share
is supplied, including its context and deduplication estimate.

The printed payload sizes, equal-length caller segments, interruption frequency, request cadence and cache/KB
assumptions are not calibrated production distributions. `--extra-generations-per-turn` and
`--interruptions-per-call` vary abandoned/repeated work independently. Long/irregular recognition segments,
rotation/reconnects, unpriced usage and post-call retries require actual `CostEvent` coverage and invoices.
Sensitivity outputs are not statistical confidence intervals.

Every plan is billed monthly, so cash collection and service recognition coincide and the simulator reports
one month at a time. The actual partner payout follows cash-based agreement terms. Wallet topups are assumed
to cover usage and rental in the same month, without carryover or payout lag. The initial 90-day bonus is
approximated as three months in this offline model. Number-rental revenue and supplier cost are explicit independent inputs.
Setup, fiscalization, taxes, refunds, idle number inventory, support and acquisition costs remain outside the
reported contribution: none can be silently read as zero in an investment model.

BYN/KZT scenarios require `--regional-plan MONTHLY MINUTES OVERAGE`, `--rub-to-currency`,
`--outbound-rub-per-minute`, `--marking-rub-per-attempt`, `--payment-fee-pct`, `--number-cost-rub` and
`--number-revenue`. Tariff amounts are in the named local currency; provider inputs are RUB-equivalent.
This models a shared RUB-billed Yandex account converted into the local reporting currency, **not** Yandex's
local contract prices. Enter local carrier/payment costs from that deployment's actual contract, including
`--marking-rub-per-attempt`, `--payment-fee-pct`, `--number-cost-rub` and `--number-revenue`.
bePaid/TipTopPay availability does not establish their fees or that the RU carrier tariff applies there.

Production telemetry has the same boundary: `services/cost_tracking.py:CostService` stores provider
amount/currency and available FX provenance. `record_rental_cost` stores signed proxies: wallet-driven
billing cadence is not a supplier invoice, and a zero net proxy does not establish free rental.
A zero-amount row with
`cost_known=false` is an unpriced verdict, never `reconciled_zero=true`; it keeps unknown inbound calls from
starving the sweep while preserving the coverage gap. The legacy `reconciled_zero` flag denotes only the
estimator's zero verdict, **not reconciliation to an invoice**. Pre-change rows remain unclassified, not upgraded
to audited actuals. Carrier/FX pricing changes do not retroactively rewrite existing estimates.

The marking estimate covers original initiated outbound calls with a recorded SID, including unanswered calls.
Carrier acceptance followed by failed SID persistence, failed transfer attempts, MAV and other optional charges
need provider-invoice reconciliation; neither the telemetry nor this simulator claims complete spend coverage.
Before a pricing pivot: reconcile one invoice per rail/direction, measure cohort usage/retention and support,
then compare direct/partner contribution without changing the accessible flat offer by guesswork.

## Presets worth keeping

These were previously their own `make` targets; the flags are the knowledge.

```bash
# KB reaches the caller: voice scenarios over facts that exist only in the knowledge base
make manual M=eval_voice ARGS="--repeat 3 --only rag_parking rag_disambiguation rag_compound rag_absent_service rag_buried_fact"

# List the conversation cases without starting providers or spending
make manual M=check_conversations ARGS="--set team reception robustness peer --list"
```

## Settled questions

`check_rag_ab` preserves a historical retrieval comparison, not the current serving architecture.
Its standalone STS arm offers `file_search`; its Responses arm uses managed retrieval; its explicit-search
arm supplies fenced chunks. Application web calls now exercise native STT → generation → LiveTTS and
cannot certify the retired STS arm. The serving runtime owns retrieval before generation; there is no
`KnowledgeBackend.answer` or parallel off-band answer. Reuse the retained comparison when a provider
changes, but qualify current grounding through complete native handler outcomes.

STS endpointing observations and their original probes are preserved at Git `5db8e3bd`
and in `PROVIDER_FACTS.md`. They are historical provider measurements, not native settings.
Use `check_turn_taking`, the cached caller holdout and `make e2e-manualturn` for current
turn ownership; retain live and physical-PSTN evidence separately from fake-stack results.
