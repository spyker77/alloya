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

The recorded caller reports playback to the backend the way the widget does (`playback` active/inactive and `playback_position` per utterance, `_caller_stream.py:AudioBuffer`), so the engine sees our own playout and applies the 300 ms barge window to model audio; banks before 2026-09-24 02:30 (baseline, candidates 1–3b) were recorded without those frames, so their `no_false_barges` and `answer_intact` rows over model audio overstate cuts.

Baseline on the shipped code: `backend/output/noise-bank-baseline-20260923.*/RESULTS.md`. Unit tests for the mixer,
the line and the scorer live next to the harness (`test_mixer.py`, `test_noise_bank.py`); they need no data.

## The same bank on the telephony leg

`make e2e-noisebank` runs `backend/tests/e2e/test_noise_bank_telephony.py` on the live e2e stack (real Yandex creds from `./.env`):
the cases and conditions above are composed at 24 kHz, downsampled with the shipped `PcmResampler` to 8 kHz and published by a
LiveKit participant into the loopback SIP trunk (Opus → PCMU → Opus,
suppressor, 8 kHz Silero gate). Replies are scored from the caller-side heard audio (`tests/e2e/turn_tape.py` runs merged across
gaps < 0.8 s), transcripts from the DB, `cost_details` and the app's own `recording.mp3` are kept per attempt under
`backend/output/noise-bank-telephony-<date>.<rand>/`. Cases add `talkover` (the caller starts 0.3 s into the greeting; a measurement of the provisional-turn path, not a gate). Rows: terminal, probes, no_inventions, turn_ended, no_false_barges
(answer shorter than its persisted text at 25 chars/s), no_leaked_audio (heard runs after the greeting minus persisted assistant
messages), no_bystander_replies; the commit/onset counts are informational. Results and the reading of them:
`RESULTS.md` in each run directory.
Price attribution shares `_kb_probe.py:hits`: spoken number forms count, numeric substrings do not.
The short-answer and excess-run checks are duration/run-count proxies, not word-aligned playout or
causally proven background responses. In the retained 42-call pilot, literal matching misclassified
spoken price answers and bypassed cut checks. Keep that run's original rows/report unchanged when
using the repaired instrument; independent transcript adjudication does not replace its denominator.

## The turn-taking benchmark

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

After the main agent freezes source and qualifies the recording repair and benchmark instrument, the exact paid pilot command is:

```bash
caffeinate -is make e2e-benchmark BENCHMARK_ARMS=alloya BENCHMARK_SUITE=v1 BENCHMARK_REPEATS=6 BENCHMARK_SHARDS=2 BENCHMARK_CASES=
```

The callable `tests/e2e/conftest.py:seeded_knowledge_workspace` owns provider resources before attachment starts.
Preflight validation precedes its invocation. It drains owned media sessions and deletes its assistant, provider store and
documents on success or failure. A failed release gate remains a failure even when this diagnostic pilot is completed.

For each repeat `0`–`5`, IDs are `<repeat>-question-clean`, `<repeat>-question-street_10`, `<repeat>-question-street_0`,
`<repeat>-question-metro_5`, `<repeat>-talkover-clean`, `<repeat>-cafe_question-cafe_5`,
`<repeat>-bystander_only-cafe_loud`. Odd repeats reverse each case's condition order, retaining the original deterministic
noise-offset key. Shard 0 owns repeats 0–2 and shard 1 owns 3–5, 21 calls each; shards do not each repeat all six.
This is 36 question calls and six bystander-only calls. No resampling policy, facts or caller voice changes.

`Makefile:e2e-benchmark` calls `benchmark_report.py:write_v1_plan` before any Docker build/start. The root `manifest.json`
declares all 42 identities, their two shard assignments, 36 planned questions, native model/source identity and acoustic
model paths. Root planning repeats cache preflight before the build and never synthesizes. The shared cell registry is
`tests/e2e/_benchmark_bank.py:V1_CASE_CONDITIONS`; no independent report registry is used. General v1 benchmark inputs remain
known native arms, positive repeats divisible by a positive shard count and no case filter; this invocation alone is the
authorized 42-dial pilot. Planning refuses an existing output directory. Build/pytest startup failure leaves those identities
unstarted, even if an entire shard never writes a file; the report merges actual rows into the root plan and rejects duplicate,
unplanned or wrong-shard observations. A failed build or shard still produces the report and a nonzero Make exit.

`test_noise_bank_telephony.py:test_the_noise_conditions_through_the_sip_leg` also writes its 21 shard rows as `unstarted` before
seeding; admission becomes `running`, then `completed` or `failed`. It verifies root identities, declared model paths and cached
source hashes before seeding/dialing. Unexpected runner exceptions stop the shard;
later attempts stay unstarted. No failed attempt is replaced, and each identity permits one dial with zero runner retries.
The v1 capture bound is 90 s per attempt, followed by a separate 90 s finalization wait. Greeting/reply-audio waits are 12 s;
playback has its own subsequent 12 s settle wait. The first-audio diagnostic threshold is 6 s, not the reply wait or a useful-answer
deadline. A late reply or handoff can exceed 6 s and still be captured while failing the on-time diagnostic. Native runtime recovery
can make several paid requests inside that single dial.
Evaluation adds at most one bounded `transcribe_clip` request per question attempt (36 overall, 18 per shard), zero retries,
under its existing 5 s recognition deadline. Failed recognition never buys another call. These bound calls/time, not rubles:
no monetary ceiling is implemented. KB ingest/qualification, cached-source construction,
infrastructure and carrier invoices are outside per-call cost snapshots. Do not infer a spending cap from 42 calls.

`benchmark_report.py:preflight_v1` is callable before Docker and needs no service configuration, credentials or network. Before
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
observed first-audio percentiles exclude missing audio, whose absence stays visible in the turn-budget rate. The pilot headline
is receiver-audio grounding: `test_noise_bank_telephony.py:recognize_received` runs the existing `transcribe_clip` seam on actual
post-question receiver PCM after capture settles. `test_noise_bank_telephony.py:score` requires the expected price, no inventions
and `v1_fact_probe` in both recognized audio and persisted history: only a bare women's-cut price statement is verified.
Earlier wrong prices/services, negation and unsupported extra wording fail even if a later sentence contains 1500. Missing,
empty, incomplete or failed recognition stays unknown and fails heard-grounding; no replacement call or recognition retry.
This conservative fixture scorer can reject valid paraphrases, greetings, extra sentences or offers; it is not general semantic certification. The six
bystander-only attempts retain suppression/audio metrics separately. Historical/v2 rows without receiver recognition are unverified.

First audio is receiver energy after caller speech end and may be a filler, control notice or the tail of a talk-over greeting.
It is not a useful answer. Grounded useful-answer onset and completion are explicitly unavailable: neither persisted timestamps
nor recognized final text establishes word onset in caller audio. Duration-based cut and stray-audio checks remain heuristics.
Retain `caller.wav`, actual receiver `assistant.wav`, post-question `heard_answer.wav`, recognized text/PCM hash and evaluation
usage in `evaluation.json`, application `recording.mp3` when available and `turn_tape.json`. Inspect disputed facts in these
artifacts, never promote a keyword score to heard-answer success.

Each attempt retains call identity, captured assistant configuration and raw `CostEvent` rows with amount, currency, source,
detail and snapshot time, including post-call analysis if present. Reported known subtotals exclude customer charges and keep
currencies separate; raw provider amounts preserve precision below rounded minor units. Unknown events, empty/missing snapshots
and analysis absent at capture are not free work or proof of complete costs. This short synthetic local SIP pilot is not
physical PSTN, long-call, real-customer or naturalness qualification. Rates use 95 % Wilson intervals; six repeats are a pilot,
not a reliability certificate.

Evaluation recognition retains submitted/sent bytes and terminal completion even on partial failure. Its separate provider
estimate uses the current streaming-STT tariff and block rounding only after completed usage; incomplete usage stays unknown.
It is not inserted into serving CostEvents and cannot be described as product delivery cost. The report shows serving and
evaluation subtotals separately. The one-arm pilot measures absolute native performance; no EOU-versus-provider contrast follows.

`BENCHMARK_SUITE` picks the suite (`v2` by default; `make e2e-noisebank` stays on `v1`). **v1** is the bank above:
one recorded question in one voice, seven case/conditions. **v2** (`tests/e2e/_benchmark_bank.py`) attaches its richer
salon price list through the same owned knowledge-workspace fixture. It rotates 16 knowledge-base questions over
12 caller variants (six SpeechKit voices at speeds 1.0 and 1.15; bystander and assistant voices excluded), so every
question meets every voice. Clips are normalized to v1's caller speech level: SNR has the same meaning in both suites.

The 17 v2 cells cover clean, street, metro and café questions at 10, 5 and 0 dB; echo at −15 dB after 180 ms;
talk-over; café bystanders; bystander-only; and follow-up, correction and hold (`SCENARIOS`). Pattern probes check
expected text between caller lines, not semantic or heard grounding. Goodbye must end from our side
(`ended_by_assistant`); hold must remain quiet after acknowledgment until the caller returns (`hold_respected`).
Reports also break down question calls by question and caller voice. `BENCHMARK_CASES` (for example `echo,hold`)
selects cases; `question/clean` selects one cell. Each attempt keeps `audio/<attempt>/turn_tape.json`.

For speech-preservation failures, retain raw SIP input, noise-suppression output and audio actually submitted to recognition separately. An experimental AEC arm also retains its exact far-end reference and output. The current bridge has no server-side AEC; older banks include the retired processor. Compare recognition and waveform evidence at each boundary before changing endpoint policy. Qualify quiet genuine speech from the first assistant playback burst, not only loud synthetic double-talk. Echo-only rejection remains a separate required control. Local SIP, a paced handler seam and physical PSTN are distinct evidence; retained setup failures are not completed calls.
