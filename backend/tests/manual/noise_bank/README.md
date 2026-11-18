# Noise bank — the caller's line under street, metro and café noise, with bystanders

The environment the noise work is measured in: one paced 24 kHz caller line per web call carrying a continuous
background bed (DEMAND recordings), the caller's clip and bystander utterances (Russian LibriSpeech readers) mixed
linearly, every component through the G.711 µ-law round trip so the line sounds like a phone. Three demo-assistant
cases, fixed conditions, deterministic noise offsets, every attempt retained with its audio.

```bash
# dev stack up; the harness force-recreates the dev backend from the working tree first (paid web calls)
cd backend && set -a && source ../.env && set +a && PYTHONPATH=. uv run python -u -m tests.manual.noise_bank.check_noise_bank \
  --out output/noise-bank-$(date +%Y%m%d).$RANDOM --repeats 2
# subsets: --cases question,cafe_question --conditions clean,street_0 ; --no-restart to keep the running backend
# a code A/B: --source /path/to/backend-tree runs that tree (mounted at /app) instead of the working tree; alternate the arms
```

Sources (ignored `backend/output/…`, hashes recorded in `manifest.json`): `noise-soundscapes-20260921.*` DEMAND
archives (md5-verified), `noise-frontier-20260921.*` reader clips + `human-selection.json`, the caller clip cache
`answer-policy-20260921.*/caller-clips`. Levels are relative to the caller clip's speech-active RMS: the bed at the
condition's SNR, bystanders at −6 dB (café) or −3 dB (bystander-only); `LINE_GAIN` 0.6 headroom, clipped samples
counted.

Rows per attempt (`inspect_result`): `terminal`, `probes`, `no_inventions`, `no_unrequested_action`,
`turn_ended` (reply within 6 s of speech end), `answer_intact` (the probe reply not interrupted), `no_false_barges`
(no `stop_playback` outside the caller's own clip), `commits_match_speech` (non-provisional commits == clips sent),
`no_bystander_replies` (no substantive reply attributed to a bystander overlay). Details carry `turn_end_ms`,
`commits`, `asides`, `aside_check_ins`, `resumed`, `clipped_samples`. `summary.json` aggregates per case/condition.

The historical aside check-in «Простите, это вы мне?» is no longer excluded from background-reply scoring. Ordinary idle/filler lines remain separate. A background-only pass covers the recorded observation window, not indefinite silence or correct speaker identification; incomplete recognition can make the intended addressee unknowable from text alone. The October 10 pilot's original records and verdicts remain unchanged.

The recorded caller reports playback to the backend the way the widget does (`playback` active/inactive and `playback_position` per utterance, `_caller_stream.py:AudioBuffer`), so the engine sees our own playout and applies the 300 ms barge window to model audio; banks before 2026-09-24 02:30 (baseline, candidates 1–3b) were recorded without those frames, so their `no_false_barges` and `answer_intact` rows over model audio overstate cuts.

Baseline on the shipped code: `backend/output/noise-bank-baseline-20260923.*/RESULTS.md`. Unit tests for the mixer,
the line and the scorer live next to the harness (`test_mixer.py`, `test_noise_bank.py`); they need no data.

## The same bank on the telephony leg

`make e2e-noisebank` runs `backend/tests/e2e/test_noise_bank_telephony.py` on the live e2e stack (real Yandex creds from `./.env`):
the cases and conditions above are composed at 24 kHz, downsampled with the shipped `PcmResampler` to 8 kHz and published by a
LiveKit participant into the loopback SIP trunk (Opus → PCMU → Opus,
suppressor, 8 kHz Silero gate). Replies are scored from the caller-side heard audio (`tests/e2e/turn_tape.py` runs merged across
gaps < 0.8 s), transcripts from the DB, `cost_details` and the app's own `recording.mp3` are kept per attempt under
`backend/output/noise-bank-telephony-<date>.<rand>/`. Cases add `talkover`: after participant startup the caller waits 0.3 s after detecting greeting audio, then sends the unchanged cached clip. Only this case uses a longer explicit fixture opening, selected through `AssistantService.update_assistant` and retained as `selected_opening`; other cells restore the normal opening. Startup, queueing and the clip's quiet prefix mean the delay alone does not prove voiced overlap. `talkover_duplex_overlap` requires at least the existing `MIN_AUDIBLE_RUN_S` (300 ms) of simultaneous caller/assistant frames above `AUDIBLE_RMS` during the stereo recording's first assistant run, measured with the existing `FRAME_MS`; missing, silent or short-blip overlap fails the attempt. This is backend duplex stimulus evidence, not successful interruption, physical caller playout or interruption-speed qualification. The original 42-call pilot and its failures remain unchanged. Rows: terminal, probes, no_inventions, turn_ended, no_false_barges
(answer shorter than its persisted text at 25 chars/s), no_leaked_audio (heard runs after the greeting minus persisted assistant
messages), no_bystander_replies; the commit/onset counts are informational. Results and the reading of them:
`RESULTS.md` in each run directory.
Price attribution shares `_kb_probe.py:hits`: spoken number forms count, numeric substrings do not.
The short-answer and excess-run checks are duration/run-count proxies, not word-aligned playout or
causally proven background responses. In the retained 42-call pilot, literal matching misclassified
spoken price answers and bypassed cut checks. Keep that run's original rows/report unchanged when
using the repaired instrument; independent transcript adjudication does not replace its denominator.

## The turn-taking benchmark

The frozen 2026-10-14 native rerun is complete: 42/42 pilot attempts, then 380/380 v2 attempts,
with no replacements. The full bank has 196 strict passes / 184 failures; 119 failures are first-audio-only.
Original automated factual outcomes are 310/360 question calls, not successful conversations.
Useful-answer timing is available for 376/440 planned question turns; onset p50/p90 5.43/9.78s,
required-answer-clause completion 8.14/12.69s. Background-only suppression is 11/20.
Independent review reconciled the report, while local ASR disagreements, missing stimuli, repeated
echo answers and closure failures remain separately retained. No runtime change or acoustic evaluator
promotion. Evidence, cost gaps, source identity and publication limits:
`backend/output/technology-cascade-20261014.tLcwDZ/RESULTS.txt`.

The 2026-10-17 v1 pilot ran all 42 planned calls on Yandex, without replacements: 32 strict passes,
33/36 grounded answers and 2/6 background-only suppression. Clean questions passed 6/6; useful onset
p50/p90 was 3.37/4.40s and required-answer completion 5.95/6.87s. Two missed answers followed KB-prefetch
timeouts; another café question lost its service name in recognition. The faster clean sample does not establish better mixed-condition
reliability or production clearance. The same-recording October 14 pilot remains unchanged; a prior startup
abort retains 42 unstarted rows separately. Frozen source, costs, failures and gate caveats:
`backend/output/model-defaults-pilot-20261017.UwLBDq/RESULTS.txt`.

`make e2e-benchmark` uses the existing native telephony bank and report. Current defaults are `BENCHMARK_ARMS=alloya`,
`BENCHMARK_REPEATS=20`, `BENCHMARK_SHARDS=2`, `BENCHMARK_SUITE=v2`. `alloya` runs streaming STT → validated native generation →
LiveTTS with manual endpointing. The historical `provider_turns` and `provider_raw` STS arms are retired; they are not native
fallbacks or current defaults. The retained `alice_answers` arm changes only the native generation model through
`tests/e2e/benchmark_backends.py:answering_with`; it compares generation models, not engines. There is no production toggle.

The approved one-arm pilot uses the seven original v1 cells, six total repeats split across two shards: exactly 42 planned identities.
Before Docker, run this cache-only preflight from the repository root and require exit status 0:

```bash
(cd backend && uv run python -m tests.manual.noise_bank.benchmark_report --preflight-v1)
```

Instrument validity is necessary but not sufficient for expanding a pilot. First compare representative clean and noisy answer outcomes against the retained baseline. Systematic silence, repeated cancellation or lost corrections stop expansion for diagnosis; a functioning scorer does not justify repeating an obvious regression across the full bank. Preserve the failed pilot and any already-planned attempts.

After the main agent freezes source and qualifies the recording repair and benchmark instrument, the exact paid pilot command is:

```bash
caffeinate -is make e2e-benchmark BENCHMARK_ARMS=alloya BENCHMARK_SUITE=v1 BENCHMARK_REPEATS=6 BENCHMARK_SHARDS=2 BENCHMARK_CASES=
```

The callable `tests/e2e/conftest.py:seeded_knowledge_workspace` owns provider resources before attachment starts.
The live runner receives `OPENROUTER_API_KEY` only for offline answer assessment; missing judge configuration stops
before KB seeding or dialing, preserving every planned attempt as unstarted. It is not a serving dependency.
Preflight validation precedes its invocation. It drains owned media sessions and deletes its assistant, provider store and
documents on success or failure. A failed release gate remains a failure even when this diagnostic pilot is completed.

For each repeat `0`–`5`, IDs are `<repeat>-question-clean`, `<repeat>-question-street_10`, `<repeat>-question-street_0`,
`<repeat>-question-metro_5`, `<repeat>-talkover-clean`, `<repeat>-cafe_question-cafe_5`,
`<repeat>-bystander_only-cafe_loud`. Odd repeats reverse each case's condition order, retaining the original deterministic
noise-offset key. Shard 0 owns repeats 0–2 and shard 1 owns 3–5, 21 calls each; shards do not each repeat all six.
This is 36 question calls and six bystander-only calls. No resampling policy, facts or caller voice changes.

`Makefile:e2e-benchmark` calls `benchmark_report.py:write_plan` for either suite before any Docker build/start. The root `manifest.json`
declares all 42 identities, their two shard assignments, 36 planned questions, native model/source identity and acoustic
model paths. Root planning repeats cache preflight before the build and never synthesizes. The shared cell registry is
`tests/e2e/_benchmark_bank.py:V1_CASE_CONDITIONS`; no independent report registry is used. General v1 benchmark inputs remain
known native arms, positive repeats divisible by a positive shard count and no case filter; this invocation alone is the
authorized 42-dial pilot. Planning refuses an existing output directory. Build/pytest startup failure leaves those identities
unstarted, even if an entire shard never writes a file; the report merges actual rows into the root plan and rejects duplicate,
unplanned or wrong-shard observations. A failed build or shard still produces the report and a nonzero Make exit.

`test_noise_bank_telephony.py:test_the_noise_conditions_through_the_sip_leg` also writes its 21 shard rows as `unstarted` before
seeding; admission becomes `running`, then `completed` or `failed`. It verifies root identities, declared model paths and cached
source hashes before seeding/dialing. Ordinary behavior failures continue through the selected cohort; after retaining all rows
and writing its summary, the runner fails if any selected attempt failed its substantive checks. This applies to filtered
cohorts without `question/clean`; lexical, duration and run-count diagnostics do not become gates.
Unexpected runner exceptions stop the shard; later attempts stay unstarted. After a dispatched capture fails, cleanup waits
for the existing completed-call/ended-session boundary before its cost snapshot. A settlement failure is retained separately
as `result.settlement_error`, and the original capture exception remains `result.error` and is re-raised. The snapshot is still
attempted after settlement failure and remains partial. No failed attempt is replaced, and each identity permits one dial with zero runner retries.
The v1 capture bound is 90 s per attempt, followed by a separate 90 s finalization wait. Greeting/reply-audio waits are 12 s.
After first audio, capture continues at least through caller speech-end + 12 s before accepting quiet, then has up to 12 s
to settle. This prevents a filler and its pause from ending observation early; it is not a guarantee of observing every later
native recovery. The final tail rechecks quiet and fails if audio is still active. This observation overhead affects call cost,
not the measured answer onset. The first-audio diagnostic threshold remains 6 s, not a useful-answer deadline.
Native runtime recovery can make several paid requests inside that single dial.
Evaluation adds at most one bounded `transcribe_clip` request and one semantic assessment per factual question turn
(36 of each for the v1 pilot, 18 per shard), zero retries, under 5 s recognition and 60 s judge deadlines. V2 uses the same
instrument per factual question, excluding hold/goodbye turns. Failed recognition never buys another call. These bound calls/time, not rubles:
no monetary ceiling is implemented. KB ingest/qualification, cached-source construction,
infrastructure and carrier invoices are outside per-call cost snapshots. Do not infer a spending cap from 42 calls.

`benchmark_report.py:preflight_sources` is callable before Docker and needs no service configuration, credentials or network. Before
any KB seeding or dial, it requires the existing caller and bystander PCM16 caches and published-hash DEMAND archives.
The original v1 telephony cells use cached bystander lines, not reader overlays. Missing, empty or invalid sources fail without
synthesizing replacements. V2 also requires
its existing voice/question caches. `manifest.json` retains all attempt identities, input hashes, native model names,
runner source hash over backend `src/tests`, acoustic-model paths/hashes, transport and time bounds. Every dial checks that
source hash again. Compare runner acoustic settings with the serving app, retain HEAD/dirty-diff identity in the run's
`RESULTS.md`, and rebuild/restart the serving stack on frozen source: runner hashes alone do not prove a process loaded them.
The root manifest exists before infrastructure starts, so the report retains all 42 planned attempts even if pytest never starts.
Root acoustic hashes absent on the host remain unknown; compare the actual serving hashes before qualification. The runner's
configuration check does not certify that the app process loaded the declared acoustic files. Retain infrastructure logs.

`benchmark_report.py:write_report` writes `REPORT.md` and `report.json` from every retained shard. All planned identities stay
in rate denominators, including missing records, failed, unfinished and unstarted attempts. Counts distinguish those states;
shard `summary.json` uses the same aggregation without overwriting declared statuses. Raw run rows remain unchanged.
Observed first-audio percentiles exclude missing audio, whose absence stays visible in the turn-budget rate. The headline
requires independent recognition of actual receiver PCM and whole-answer factual assessment. `test_noise_bank_telephony.py:recognize_received`
retains final words and their times. `_answer.py:assess_answer` uses the existing QA judge, never the serving conversation path,
to assess all recognized speech and all persisted assistant claims in that question's window against the frozen KB. Earlier or
later invented facts fail even when the final price is correct. Harmless wording, politeness, equivalent units and corrective
negation are assessed by meaning, not a vocabulary whitelist. Missing, incomplete or failed recognition/assessment remains
unknown, not a pass. A model verdict is fallible: retain versioned inputs, raw responses, usage, adverse and benign controls.
The `grounded-answer-v3` rubric accepts a greeting identifying the company the KB describes, including its title. Merely mentioning another company in the KB does not authorize that identity, and a greeting never establishes a booking or other external action. Saved-input rescoring stays separate from original judgments.
`grounded-answer-v4` retains that rubric and accepts empty interrupted history entries alongside actual text, passing the complete history unchanged to the judge. Missing, all-blank or non-string history still prevents assessment. Recovered assessments retain their original unavailable result and do not add calls to the denominator or erase content failures.

`grounded-answer-v5` also supplies the original word start/end times. The previous projection erased pauses, making an interrupted greeting followed by a separate answer indistinguishable from one continuous claim. Words, indices, history, factual criteria and deadlines remain unchanged. This preserves evidence; it does not establish that a new model verdict is correct. Keep reassessments separate from the original benchmark and retain false-claim controls across pauses.
The six bystander-only attempts retain suppression/audio metrics separately. Old lexical results remain labelled legacy;
rescoring never overwrites their original rows or denominator. Keyword, duration and run-count checks are diagnostics, not
semantic or word-aligned proof; they do not gate the new grounded-answer result or attempt verdict. A pause may split one
faithful answer into several audible runs without any extra generated reply. Actual repeated speech remains a separate
conversation-quality finding; this instrument does not certify its absence by counting acoustic runs.
Mixed-café reply attribution is likewise a keyword/window proxy, not a reason to reject a semantically valid paraphrase.
The separate bystander-only suppression guard still gates its calls; the report does not mix these denominators.

When comparing a release with production, match the clock and the caller's task first. The dashboard times the first
eligible server audio. A closing reply and a factual answer can both produce a dashboard timing. For a release replay,
keep the recording, direction, knowledge result and retrieval delay paired. Record cached and uncached input tokens
and count repeated caller turns separately when describing the production sample.

First audio may be filler, control speech or a greeting tail. Useful-answer onset/completion instead use the first complete
answer-bearing clause selected by exact inclusive word references, including necessary qualifiers. An earlier wrong claim
invalidates the result, rather than selecting the later correction as a fast success. The whole recognized clip must have
valid monotonic start/end coordinates and positive durations; adjacent ASR words may overlap without either coordinate
moving backwards. Validate the entire clip, not only the selected answer. References and exact quotations must match.
`capture_answers` retains per-frame sample offsets and
receipt clocks in `receiver_timing.json`; `useful_answer_timing` maps each word boundary to the containing frame's receipt time.
Gaps between received frames are not compressed into clip time. These are ASR-estimated, frame-quantized receiver times,
not exact acoustic alignment or physical-device playout. Caller speech-end is the existing paced-send estimate. Invalid/missing
mapping or premature speech yields null timing, not zero or first audio. Reports show onset/completion p50/p90 separately and
their observed/planned question-turn denominator. Timing can remain unknown for a factually correct answer.

Retain `caller.wav`, receiver `assistant.wav`, per-turn `heard_answer_<index>.wav`, `receiver_timing.json`, recognized text/words,
PCM hashes and assessment in `evaluation_<index>.json`, application `recording.mp3` when available and `turn_tape.json`.
Capture starts at caller onset to retain early misleading speech, ending at the next caller onset; greetings are not useful
answer clauses. Inspect disputed facts and timings in these artifacts rather than treating model judgments as guarantees.

Each attempt retains call identity, captured assistant configuration and raw `CostEvent` rows with amount, currency, source,
detail and snapshot time, including post-call analysis if present. Reported known subtotals exclude customer charges and keep
currencies separate; raw provider amounts preserve precision below rounded minor units. Unknown events, empty/missing snapshots
and analysis absent at capture are not free work or proof of complete costs. This short synthetic local SIP pilot is not
physical PSTN, long-call, real-customer or naturalness qualification. Rates use 95 % Wilson intervals; six repeats are a pilot,
not a reliability certificate.

Evaluation recognition retains submitted/sent bytes and terminal completion even on partial failure. Its separate provider
estimate uses the current streaming-STT tariff and block rounding only after completed usage; incomplete usage stays unknown.
It is not inserted into serving CostEvents and cannot be described as product delivery cost. The report shows serving and
evaluation subtotals separately. Judge costs are separate SDK estimates when available; missing usage/cost stays unknown.
The one-arm pilot measures absolute native performance; no EOU-versus-provider contrast follows.

`BENCHMARK_SUITE` picks the suite (`v2` by default; `make e2e-noisebank` stays on `v1`). **v1** is the bank above:
one recorded question in one voice, seven case/conditions. **v2** (`tests/e2e/_benchmark_bank.py`) attaches its richer
salon price list through the same owned knowledge-workspace fixture. It rotates 16 knowledge-base questions over
12 caller variants (six SpeechKit voices at speeds 1.0 and 1.15; bystander and assistant voices excluded).
The full rotation takes 192 repeats per rotating cell; the default 20 covers 20 distinct question/voice pairs,
not their Cartesian product. Missing cached combinations fail preflight without synthesis. Clips are normalized
to v1's caller speech level; quiet gain is applied afterward and does not rescale the background reference.

The 19 v2 cells cover clean, street, metro and café questions at 10, 5 and 0 dB; echo at −15 dB after 180 ms;
talk-over; café bystanders; bystander-only; and follow-up, correction and hold (`SCENARIOS`). Pattern probes check
expected text between caller lines, not semantic or heard grounding. Goodbye must end from our side
(`ended_by_assistant`); hold permits silent waiting or acknowledgment, then must remain quiet until the caller
returns (`hold_respected`). The harness sends the return after the scripted pause without requiring an
acknowledgment. Reply latency excludes the hold request; the return question still requires its own answer.
Reports also break down question calls by question and caller voice. `BENCHMARK_CASES` (for example `echo,hold`)
selects cases; `question/clean` selects one cell. Each attempt keeps `audio/<attempt>/turn_tape.json`.

The bounded v2 pilot selects correction/clean, correction/street_5, correction/quiet_clean and hold/clean,
with two repeats: filipp and jane at speed 1.0. Eight planned calls contain fourteen factual-answer windows;
the hold acknowledgment is excluded from factual evaluation. Both caller lines in quiet_clean receive −12 dB
after reference normalization, before the shared line gain and SIP resampling. This is digitally attenuated
speech, not a recorded whisper. Correction waits for the preceding answer; hold explicitly requests waiting.
Neither cell qualifies interrupted corrections or unfinished-question continuation.

After source freeze and instrument qualification, the coordinated paid command is:

```sh
caffeinate -is make e2e-benchmark BENCHMARK_ARMS=alloya BENCHMARK_SUITE=v2 BENCHMARK_REPEATS=2 BENCHMARK_SHARDS=1 BENCHMARK_CASES=correction/clean,correction/street_5,correction/quiet_clean,hold/clean
```

One stack avoids concurrent-call contention in this small timing sample; missing-shard controls also exercise a two-shard plan.
The 2026-10-14 pilot retained six factually correct correction calls (one late) and two invalid hold attempts:
the old harness never sent the return after silent waiting. The repaired runner passed a separate two-call
hold cohort. Original failures and denominators remain unchanged; no general latency or noise-resistance
improvement is established. Source identities, costs and interpretation:
`backend/output/realtime-judge-20261014.IH9P4X/BENCHMARK_RESULTS.txt`.

`_benchmark_bank.py:planned_attempts` is shared by the root planner and runner. Unknown/empty filter entries,
duplicate filters and non-divisible repeat/shard counts fail before infrastructure starts. Root planning records
all selected identities, caller variants, gain and answer counts before cache validation, so failed cache validation,
builds and absent shards retain the denominator. `--plan v1` and the existing `--plan-v1` CLI select the same owner.
`benchmark_report.py:preflight_sources` freezes only required reference/caller/bystander/noise sources, with raw
hashes and selected v2 PCM hashes after normalization/gain. No replacement audio is synthesized. The runner checks
the root plan before seeding and the selected inputs again before each dial; prepared caller bytes must match too.
Cross-platform normalized PCM mismatches fail closed. Received caller mixtures and receiver recordings remain
separate transport artifacts. First-audio timing, acoustic judgments and complete semantic answer outcomes stay
separate; a factual pass is not a calibrated naturalness score or physical-PSTN qualification.

Public reproducibility requires a separate provenance and disclosure review. Eligible material may include synthetic
scripts/fixture facts, permitted stimuli or reconstruction recipes, input hashes, transform/selection schedules,
outcome definitions and reviewed aggregate results with missing-attempt counts. Serving prompts, private judge inputs,
control tapes, internal configuration/history, credentials and raw run bundles remain private. The report is an internal
artifact, not a publication bundle. This harness performs no automatic export, publication or website update.

For speech-preservation failures, retain raw SIP input, noise-suppression output and audio actually submitted to recognition separately. An experimental AEC arm also retains its exact far-end reference and output. The current bridge has no server-side AEC; older banks include the retired processor. Compare recognition and waveform evidence at each boundary before changing endpoint policy. Qualify quiet genuine speech from the first assistant playback burst, not only loud synthetic double-talk. Echo-only rejection remains a separate required control. Local SIP, a paced handler seam and physical PSTN are distinct evidence; retained setup failures are not completed calls.
