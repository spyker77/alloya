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

## The turn-taking benchmark

`make e2e-benchmark` runs the same telephony bank once per arm and compares them (`BENCHMARK_ARMS`, default `alloya
provider_turns`; `BENCHMARK_REPEATS`, default 20 calls per case and condition; `BENCHMARK_SHARDS`, default 2 concurrent stacks
per arm). `alloya` is the shipped product. `provider_turns` is the same stack with the bridge announcing no caller-voice source
(`tests/e2e/benchmark_arms.py`), so the app takes its production fallback to Yandex's own turn detection while the audio
pipeline stays ours; `provider_raw` also passes the caller's audio through unprocessed. An arm swaps the bridge through
`BENCHMARK_DISPATCHER_<arm>` and the app through `BENCHMARK_BACKEND_<arm>`: `alice_answers` serves the app from
`tests/e2e/benchmark_backends.py`, where Alice AI LLM Flash writes the off-band knowledge answers instead of the shipped answer
model, so `BENCHMARK_ARMS="alloya alice_answers"` measures the answer model on the full handler. The noise bed of repeat k is
identical in every arm, so the arms hear the same calls. `tests/manual/noise_bank/benchmark_report.py` writes
`backend/output/benchmark-<id>/REPORT.md` and `report.json`: question answered, replied and then went quiet within the QA budget,
first reply within the turn budget, reply time p50/p90, answers cut by noise, stray audio, and bystanders ignored and replied to
in every call a bystander spoke in (the café question as well as bystander-only), per condition and overall, rates with 95 %
Wilson intervals. A call that kept talking past the QA budget is a result, not an error: it counts in every rate and fails «went
quiet»; only a call whose record never arrived is left out. The first run (`benchmark-20260925-154351`) dropped 7 such baseline
calls as errors until this was fixed. Real spend: case/conditions × repeats × arms calls.

`BENCHMARK_SUITE` picks the suite (`v2` by default; `make e2e-noisebank` stays on `v1`). **v1** is the bank above: one recorded question in one voice, 7 case/conditions. **v2** (`tests/e2e/_benchmark_bank.py`) seeds a richer salon price list (`seed_benchmark_assistant`) and rotates 16 knowledge-base questions over 12 caller variants (6 SpeechKit voices at speeds 1.0 and 1.15; the bystanders' voice and the assistant's own are left out), so every question meets every voice; each clip is normalised to the v1 caller's speech level, so a condition's SNR means the same in both suites. Its 17 cells: the question in clean, street, metro and café beds at 10, 5 and 0 dB; the question with our own audio echoed back at −15 dB after 180 ms (`echo`); talk-over; the café question with bystander lines; bystander-only; and three scripted multi-turn scenarios, a follow-up that ends with a goodbye, a correction and a hold (`SCENARIOS`). A call is answered when every scripted question got a reply carrying its own facts between its end and the next line; the goodbye must end the call from our side (`ended_by_assistant`) and the hold must stay quiet after its acknowledgement until the caller is back (`hold_respected`). The report adds the question calls broken down by question and by caller voice. `BENCHMARK_CASES` (for example `echo,hold`) narrows a v2 run to the named cases; a `case/condition` entry (`question/clean`) narrows it to that one cell. Every attempt keeps the call's turn tape as `audio/<attempt>/turn_tape.json`.

For speech-preservation failures, retain raw SIP input, noise-suppression output and audio actually submitted to recognition separately. An experimental AEC arm also retains its exact far-end reference and output. The current bridge has no server-side AEC; older banks include the retired processor. Compare recognition and waveform evidence at each boundary before changing endpoint policy. Qualify quiet genuine speech from the first assistant playback burst, not only loud synthetic double-talk. Echo-only rejection remains a separate required control. Local SIP, a paced handler seam and physical PSTN are distinct evidence; retained setup failures are not completed calls.
