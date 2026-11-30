# Smart Turn v3 — offline semantic-VAD tuning harness

De-risked adding a semantic end-of-turn (EOU) model **before** it touched the realtime hot path, and it stays the
place the model is re-measured. It validates the detector on real data, tunes the decision threshold offline, and
provides a streaming simulator for timing tuning.

Manual endpointing is shipped through `CallerTurnEngine`, with the model at `EOU_MODEL_PATH`.
Native cascade owns recognition, generation and synthesis. Older server-VAD/STS measurements below
are historical evidence, not current complete-conversation latency.

The 2026-10-26 recalibration retained `(0.97, 0.96, 0.77)`. Six policies were screened on 5,496
engine traces using verified cached Russian speech and telephone/noise derivatives. The selected
`(0.95, 0.94, 0.77)` candidate reduced modeled held-out mean endpoint delay by 77 ms, but six
matched browser conversations did not establish a consistent live advantage and both surname and digit corrections
split into two caller rows. Correct final wording does not erase those regressions. These reused
engineering cases are not a pristine holdout. Café/bystander replays separately exposed false
interruptions and lost-answer recovery; endpoint scores do not establish speaker isolation.
Inputs, attempts and verdicts are retained in `output/eou-cafe-20261026.s3f182vd/RESULTS.txt`.

The 2026-11-06 streaming-replacement headroom audit paired 65 endpoint windows with 26 caller turns
from eight retained RU calls. On the six ordinary factual turns, removing the final score's compute
projects 169 ms median savings; a previous run of the same inputs projects 186 ms. A perfect first
verdict at existing VAD closure projects 172/189 ms. These are timing bounds, not achieved gains or
independent-question validation, and do not meet the declared 500 ms ordinary-answer target.
No replacement model was trained or promoted. Faster positive-score arrival also creates two early
commits in retained pause-ordering replays; the existing continuation and consent owners cannot be
removed on that evidence. Keep recognition/query availability and overlapping retrieval explicit when
assessing a future model. Source hashes, optimistic oracles, callback tails, failures and replay limits:
`output/streaming-eou-headroom-20261106/RESULTS.txt`.

## Re-run the ladder sweep locally

Run each block from the repository root with uv and the [local environment](../../../../README.md#development-dashboard) configured. Scoring a retained corpus uses the local model and clips. Creating a corpus can call paid speech providers.

Copy the pinned model from the running development backend:

```sh
mkdir -p backend/output && docker compose cp backend:/usr/local/share/alloya/smart-turn-v3.2.onnx backend/output/smart-turn-v3.2.onnx
```

To score the retained Russian clips over simulated 8 kHz audio, place their manifest and associated sample files in `backend/output/ru-corpus/`. The first command checks for that manifest. Without it the harness would start building a corpus.

```sh
test -f backend/output/ru-corpus/manifest.json && \
  uv run --directory backend python -m tests.manual.smart_turn.tune --model output/smart-turn-v3.2.onnx \
  --ru-cache-dir output/ru-corpus --policy-sweep --condition via-8k --holdout 0.5 \
  --partial-rung-survival 1.0 0.10 0.03 --candidate 0.99,0.96,0.77 --candidate 0.97,0.96,0.77
```

For the same clips with the telephony preprocessing applied, change `--condition via-8k` to `--condition via-leg`. Use `via-leg-none` for the resampling control. Neither measures a complete telephone call.

**Generating new Russian clips costs provider credits.** These commands synthesize and label the fluent and disfluent corpora using Yandex credentials. For extra speakers, Gemini or OpenAI supplies the voice and Yandex labels the audio. Choose the sources needed for your comparison.

```sh
make manual M=smart_turn.ru_corpus ARGS="--cache-dir output/ru-corpus"
make manual M=smart_turn.ru_corpus ARGS="--cache-dir output/ru-corpus-disfluent --disfluent"
```

For Gemini (requires `GOOGLE_API_KEY`):

```sh
uv run --directory backend --with google-genai python -m tests.manual.smart_turn.voice_corpus --engine gemini --root output
```

For OpenAI (requires `OPENAI_API_KEY`):

```sh
make manual M=smart_turn.voice_corpus ARGS="--engine openai --root output"
```

To reproduce the public English comparison, download the four evaluation shards (about 480 MB each) and score them with PyArrow:

```sh
mkdir -p backend/output/stdata && (
  cd backend/output/stdata || exit 1
  for i in 0 1 2 3; do
    shard=$(printf 'train-%05d-of-00010.parquet' "$i")
    curl -fL -o "$shard" "https://huggingface.co/datasets/pipecat-ai/smart-turn-data-v3.2-test/resolve/main/data/$shard" || exit 1
  done
) && uv run --directory backend --with pyarrow python -m tests.manual.smart_turn.tune --model output/smart-turn-v3.2.onnx \
  --data-dir output/stdata --lang eng --policy-sweep --condition via-8k \
  --partial-rung-survival 1.0 0.10 0.03 --candidate 0.99,0.96,0.77 --candidate 0.97,0.96,0.77
```

The `shipping` control row reads the current `EOU_RUNG_THRESHOLDS` default from `config.py`, so the table always
compares candidates against what runs; `--candidate a,b[,c]` adds any schedule as a named row. `--holdout 0.5`
splits by recording and needs a `--ru-cache-dir` manifest (the pipecat split is already held out; run it without).
`--partial-rung-survival` is the recorded pause histogram (a mid-phrase pause that reached the first rung survives
to the second with probability 0.10 and to the third with 0.03); the cap column counts turns the model never
closed, which the engine commits at 1.8 s when the last verdict was below the last rung.

## The three-rung schedule — measured 2026-09-17

`EOU_RUNG_THRESHOLDS = (0.97, 0.96, 0.77)`, decided with the recipe above on ten corpora and confirmed on two
banks; the full tables and the two banks are in the [September endpointing measurements](../../../../docs/history/quality-2026-09-19.md#the-endpoint-schedule-a-real-first-rung-and-a-third-rung-decided-offline-on-ten-corpora--2026-09-17). The
short form, holdout mean delay / cap rate / realistic false cuts, shipping `(0.99, 0.96)` → `(0.97, 0.96, 0.77)`:
SpeechKit fluent 922 → 616 ms / 37.5 → 20.8% / 0.1 → 1.0%; OpenAI fluent 897 → 534 / 33.3 → 8.3 / 0.1 → 0.5;
Gemini 3.1 fluent 390 → 240 / 4.2 → 4.2 / 1.0 → 5.8; real human English 573 → 291 / 13.5 → 6.1 / 0.3 → 2.1.
The first rung is free on SpeechKit and OpenAI prosody and costs 2–5 pp of mid-phrase pauses on Gemini and human
prosody; the third rung costs ≤ 1 pp everywhere. Live, on 16 calls per arm: felt mean 1 373 → 1 022 ms, p50
977 → 695, rung-0 rejoins 8 → 12 in 44 turns, all absorbed by the resume window. `tune.py` keeps the previous
default as the `superseded-99-96` control row.

## The carrier leg offline — measured 2026-09-17

`--condition via-leg` pushes each clip through the production telephony chain before scoring. Over the ten
corpora the shipped schedule's realistic false-cut rate moves by at most 0.6 pp (SpeechKit fluent 1.0 → 1.6%,
human English 2.1 → 2.0%, several corpora lower) and cap rates by a few points either way, so the leg is not a
population shift and no per-leg schedule or pre-suppression scoring followed. The 2026-09-15 open-verb clip is
real but singular: the level-2 suppressor alone lifts «Мы занимаемся…» from 0.716 to 0.980 at the 360 ms lead
(canceller alone 0.650, plain 8 kHz 0.755, μ-law hop −0.014). The [carrier-leg tables](../../../../docs/history/quality-2026-09-19.md#the-carrier-leg-replicated-offline--2026-09-17) record the full comparison. Real PSTN audio (codec tails, line noise, surviving echo) is the part this cannot
produce.

## Why (what was proven)

Semantic VAD (pipecat-ai **Smart Turn v3.2**, 8M-param Whisper-Tiny encoder, ~12 ms CPU/turn, BSD-2) tells a real
mid-turn pause from a real end-of-turn — which fixed-silence `server_vad` fundamentally cannot. Validated on the
real pipecat eval set (`smart-turn-data-v3.2-test`), with 95% bootstrap CIs:

| | acc [95% CI] | F1 | false-cutoff (FPR) | AUC |
| --- | --- | --- | --- | --- |
| **real-human English** (native labels) | **95.7% [94.7, 96.7]** | 0.96 | 5.7% | 0.993 |
| real-human English via **8k telephony** | 93.2% [91.0, 95.4] | 0.93 | 10.0% | — |
| 8k + 5 dB noise | 89.6% [86.8, 92.2] | 0.90 | 16.8% | — |
| **Russian (TTS)** | 94.3% [92.3, 96.2] | 0.95 | 8.8% | — |

vs a fixed-VAD baseline, which at matched (fast) latency cuts 100% of mid-turn pauses; and semantic VAD commits at
a median ~40 ms of trailing pause vs the fixed 500–900 ms window (≈0.5–0.9 s faster/turn).

**Honest gap (partly closed 2026-08-30, and the RU row above turned out to be optimistic — see
"Measured on our own Russian" below).** The RU number here is Chirp-3 TTS with the dataset's native labels.
`ru_corpus.py` now builds Russian clips whose labels nobody has to write, and on those the same detector
scores materially worse than this table implies.

## Contents

- `_audio.py` — ffmpeg decode / 8k-telephony / noise helpers.
- `ru_corpus.py` (the builder CLI; the corpus functions live in `_corpus.py`) — the **self-labelling Russian corpus**: TTS a full line, get word timestamps from STT, cut
  at boundaries whose label is not in doubt. No human, no VAD and no judge touches a label.
- `yandex_eou.py` — scores SpeechKit's OWN `eou_classifier` on the same clips.
- `el_variants.py` — validates that an ElevenLabs voice change preserves what the EOU model reads: measured
  AUC 1.000 on both sides, 0.5% duration drift, STT transcripts identical word-for-word INCLUDING fillers.
  This is the multiplier for scarce real-human RU clips (N clips → N×M speakers), offline-only.
- ~~`detector.py` / `whisper_features.py`~~ — **deleted 2026-08-30.** `onnxruntime` is a real backend dep now
  and the model ships in the image, so the harness scores `src.ai.eou.detector` — the code prod runs. The
  vendored copies had already drifted from it by a comment; a threshold tuned on a private copy is a
  threshold for a detector nobody runs.
- `tune.py` — the threshold-tuning harness: sweeps P(complete) threshold on real clips across telephony
  conditions, prints the false-cutoff↔missed-endpoint tradeoff, and recommends an operating point per
  false-cutoff budget.

## Frozen ElevenLabs v4 caller extension

**Use qualification pending (2026-10-06).** ElevenLabs' [Prohibited Use Policy](https://elevenlabs.io/use-policy),
section 9(l), restricts output datasets used to develop, test or improve AI; the
[API terms](https://elevenlabs.io/elevenapi-terms) retain that policy. No applicable exception has been
established for this corpus. Preserve captures and metadata, but do not generate further corpus audio,
run recognition/evaluation over it or redistribute it until explicit permission or applicable negotiated
terms resolve this boundary. Construction checks are not contractual permission. Commands below describe
the retained instrument, not authorization to use the recordings for QA.

`voice_corpus --engine elevenlabs --phase freeze|generate|diagnose|settle` extends this corpus owner with
fresh Russian caller texts. Freeze into an empty `mktemp -d backend/output/el-v4-holdout.XXXXXX` directory
before generation. Each text has an intended complete/unfinished label and optional explicit unfinished
prefixes; these are distinct from `_corpus.py:UTTERANCES` and `DISFLUENT_UTTERANCES`. All texts, labels,
request settings/seeds, stock-voice metadata, model rates, source hashes and planned attempts are frozen.
This is an author-written holdout against old calibration, not independently authored human evidence.

| Existing matrix contract | Extension | Protected instrument boundary |
| --- | --- | --- |
| CA-01, CA-02 | Unfinished phrases and explicit prefix boundaries | A synthesized unfinished source must never inherit the old builder's complete label; a recognition mismatch cannot certify alignment |
| CA-05, CA-15 | Fillers, hesitations and self-repair | Retain actual recognized words; TTS punctuation does not prove natural pauses |
| CA-04, CA-53 | Unusual names, numbers and quiet corrections | Preserve recognition substitutions and deliberately reduced caller level |
| CA-07 | Topic changes and return | Fresh wording only; offline endpoint scores cannot certify conversational context retention |
| All extension rows | Failed/unstarted synthesis, quota lag, deterministic codec/noise reuse | One dispatch per attempt, no replacement retry; reserve credits before I/O, retain charge headers and reconcile delayed quota |

The dedicated controls in `test_el_holdout.py` protect paid dispatch/persistence, frozen labels and noise
replay. Existing detector/engine tests remain the policy owners. No production test seam is introduced.

```sh
PYTHONPATH=backend uv run --project backend python -m tests.manual.smart_turn.voice_corpus \
  --engine elevenlabs --root backend/output/<new-run> --phase freeze \
  --eou-model backend/output/<retained-fp32-model>.onnx
PYTHONPATH=backend uv run --project backend python -m tests.manual.smart_turn.voice_corpus \
  --engine elevenlabs --root backend/output/<new-run> --phase generate
PYTHONPATH=backend uv run --project backend python -m tests.manual.smart_turn.voice_corpus \
  --engine elevenlabs --root backend/output/<new-run> --phase diagnose
PYTHONPATH=backend uv run --project backend python -m tests.manual.smart_turn.voice_corpus \
  --engine elevenlabs --root backend/output/<new-run> --phase settle
```

ElevenLabs credentials are read without changing environment files. Missing credentials, unavailable v4/Russian,
non-stock voices, enabled/unknown overage or insufficient included quota abort before spending. The fixed hard
limits are 96 source attempts and 4,000 credits; the default 24 texts × three stock voices reserve 125% of
the undiscounted, live-model character rate. No synthesis request is retried, including 429s or unknown network outcomes.
An existing attempt record prevents resynthesis. Interrupted requests retain their reservation and uncertain
charge. Charge headers, raw response bytes, clean PCM and every unstarted attempt remain under the run directory.
Only `audio/pcm` and `audio/x-pcm` responses can become cached PCM; a compressed response retains its bytes
and charge, fails the attempt and stops subsequent dispatch.
`settle` is read-only and records bounded delayed quota samples; unchanged immediate quota is never zero spend.
Concurrent account usage or a reset prevents exact run attribution. No overage is enabled.

Diagnostics reuse `_corpus.py:transcribe_words`/`cut_at` and `noise_bank/_mixer.py` for G.711 and hashed DEMAND
offsets. Clean recognition is separate from intended script labels. Only exact normalized recognition with
usable timestamps certifies word cuts; mismatches and recognition errors remain in the denominator and carry
unverified labels. Conditions reuse cached synthesis: clean 16 kHz, 8 kHz G.711, and street/café noise changing
from 20 to 5 to 15 dB SNR. Quiet corrections have an explicit −12 dB gain, not a claimed TTS whisper.
All conditions retain audio hashes, clipping counts, background offsets and seeds. Noise continues through
the appended scoring pause; no new noise realization is drawn for a rung. Scores use the shipped detector
and current default ladder only. Policy delays use the existing 86 ms offline inference assumption and
900/1,800 ms caps; they are diagnostics, not measured live timing or acoustic-VAD admission.

Live diagnosis requires the strict source freeze and a new diagnostic directory. After interruption,
`_holdout_diagnostics.py:diagnose` can rebuild from retained recognition without any provider requests:

```sh
PYTHONPATH=backend uv run --project backend python -m tests.manual.smart_turn.voice_corpus \
  --engine elevenlabs --root backend/output/<retained-run> --phase diagnose --diagnostic-mode cache-only
```

Cache-only recovery writes a separate `diagnostics-recovery-*` directory and labels the result derivative
analysis. It retains the original manifest/cache, checks source snapshots, audio/model/noise hashes and
recognition input identity, rejects incompatible sample-rate or diagnostic configuration, and records
original/current analysis source hashes, changed files and recognition-cache hashes. Completed and failed
recognition is reused; uncertain and unstarted recognition stays explicit and is never dispatched. The new
instrument does not claim the original measurement implementation is unchanged or byte-identical.

Stock voices may have non-Russian language/accent labels; retain them explicitly. Neither model agreement nor
synthetic codec/noise establishes human speech, natural hesitation, native-Russian preference, real PSTN,
full-conversation success or release clearance. No tuning, training, filter promotion or default/VAD change.
Retain post-run analysis separately from raw capture; fixes to analysis never replace failed attempts.

## Cached audio through the caller engine and complete conversations

### Durable Russian caller bank

`fixtures/russian-caller-bank.json` extends the same builder with 150 distinct texts,
four existing stock voices and 30 matched v4 Turbo texts. It freezes 90 calibration
and 60 validation texts before inspection. The 20-text pilot contains both splits;
inspected pilot validation is no longer unseen. Keep the remaining validation
recordings uninspected until a policy/candidate is frozen. Stock voice labels are
English, not evidence of native-Russian accent or human speech.

Use `voice_corpus --engine elevenlabs --phase freeze --plan <bank.json> --stage pilot
--eou-model <retained-model> --root <empty-durable-directory>`, then `--phase generate`
and `--phase verify` on that root. The 120 pilot slots include 80 v4 and 40 Turbo
sources. Verification independently recognizes critical phrases and word-end times;
it exits unsuccessfully on the predeclared construction gate (all recognition/timing
available, at least 90% critical-phrase agreement overall and per voice). That gate
is not a production accuracy target. Exact transcript/timing agreement is required
for automatic cut labels; forced alignment alone cannot certify supplied words.

Only a passing pilot of the same plan, source and EOU configuration permits
`--phase freeze --stage expansion --pilot <pilot-root>`, followed by generation
and verification. The remaining 600 slots include 520 v4 and 80 Turbo sources.
The combined conservative reservation cannot exceed 75,000 credits; actual charge
headers and account settlement remain authoritative. Overage must be disabled.
Quota reads are refreshed at most once per minute during generation, after a fresh
remaining-budget preflight. Failed/uncertain synthesis is never retried.

`--phase reuse --cache <earlier-root>` adopts only hash-checked successful masters
with identical frozen requests/cases/voices. It retains origin and historical
charges; reused charges do not become current account spend. A code repair requires
a new frozen instrument, not rewriting the earlier run or replacing its failures.

The wire master is lossless mono PCM16 at 24 kHz in `response.bin`; `source.pcm`
is its explicitly resampled 16-kHz analysis projection. Verification saves actual
recognition, word-end times, hashes and clean/G.711/quiet/street/café recipes, not
five duplicate audio banks. Materialize a hash-checked WAV with `--phase variant
--attempt <id> --condition <name> --output <new.wav>` and feed it to the existing
conversation/EOU runners. Recipe creation is not an acoustic or conversation pass.
Exact recipe hashes bind the processing platform as well as the locked libraries;
the macOS/Linux restore probe found small codec/noise PCM differences with identical
versions. Keep the mismatch guard. For cross-platform comparisons, materialize only
the selected WAVs on the capture platform and reuse their fixed, hash-checked bytes
in both arms. A re-derived waveform needs its own instrument and input identity.

Keep reusable corpora in ignored `backend/output/corpora/`, with masters, settings,
hashes, verification and source identity together. The retained Russian caller bank
is `russian-caller-20261006/`; its frozen results and admission failures remain
unchanged. Preserve referenced noise/model assets and generate derivatives on demand.
Do not treat all of `output/` as disposable or copy it into source snapshots.

Ordinary backups are optional; no separate archive hierarchy or machine-specific
configuration is required. If an external archive is useful, `--phase archive
--backup <outside-repository.tar.gz>` verifies its members and records its hash.
Variant rendering prefers bundled dependencies after restoration. No production
audio or customer data belongs in this externally synthesized bank.

Retain source attribution with backups and derived mixtures. The [DEMAND source
description](https://doi.org/10.5281/zenodo.1227121) names Thiemann, Ito and Vincent
and CC BY-SA 3.0; hashes alone do not preserve redistribution obligations.

`voice_corpus --engine elevenlabs --phase screen` extends the existing diagnostic owner with a bounded
`CallerTurnEngine` comparison. It verifies the frozen source/recognition, labels, clip/variant hashes and
cached score configuration before using them. Twelve unverified full clips remain in the retained trace
count, outside label aggregates; unavailable prefixes are not guessed. The cached classifier table and
the actual engine traces are separate artifacts, with distinct denominators.

```sh
PYTHONPATH=backend uv run --project backend python -m tests.manual.smart_turn.voice_corpus \
  --engine elevenlabs --phase screen --root backend/output/<corpus> \
  --diagnostics backend/output/<corpus>/<completed-diagnostics> \
  --candidate .97,.96,.90 --output backend/output/<new-screen-directory>
```

The screen feeds real retained PCM in 20 ms frames through `caller_vad.py:CallerVad` and
`caller_turn_engine.py:CallerTurnEngine`, driven by a local clock. Activity intervals are scripted from
verified cuts: this does not exercise APM/Silero acoustic admission. Scores use the shipped local model
on the engine's actual PCM snapshots, cached by input hash within the run. `--score-cache <prior-screen>`
reuses those threshold-independent local probabilities on identical PCM and model identity; the new
run retains its own source snapshots. No provider, database or Docker access is needed.

All eight verified prefixes get their same-recording remainder after 80/120/800/1100/1900 ms gaps.
Both `echo_free_input` capabilities run; quiet corrections additionally run through four seconds of
injected-speech ownership. The screen records speculative-score invalidation, commits, ordinary/extended
caps, resume intents, provisional commits and forwarded-PCM coverage. Inference return assumes 86 ms;
frame quantization and PCM conversion can change a score relative to the original classifier table.
These are synthetic timing probes, not measured audible cuts. Provisional commits are left unconfirmed;
there is no provider ASR, patience hold, text rejoin, reply spacing or answer playback in this lane.

Prefix and full-remainder variants retain their original independently fitted noise beds. The join is
synthetic and may have a background discontinuity. The 1900 ms pause adds 100 ms of zeros beyond the
retained 1800 ms bed; terminal draining adds 400 ms of zeros. No recording is replaced.

`--phase prepare-conversations --screen <completed-screen>`, with the same root/diagnostics and a new
`--output`, writes a six-case bank and hash-checked 24 kHz WAVs, without synthesis. The selected account
prefix covers G.711 pauses of 800/1100/1900 ms and a café 1100 ms control; quiet surname correction and
digit correction add clean/G.711 continuations. Each case then asks for a receipt and how to collect the
existing order, using cached recordings from the same voice. The fixture supplies the facts and exposes
no integration/MCP/built-in writes.

The prepared bank runs through the existing complete-conversation owner, not a second live driver:

```sh
make manual M=check_conversations ARGS="--set caller-holdout \
  --caller-bank output/<prepared-bank>/bank.json --runs 1 --output output/<new-live-result>.json"
```

This command is paid and belongs to the coordinated live-run owner. Six cases mean six calls per arm and
repeat, in addition to any fixture/control work. State the bounded spend authority before running. The
client never sets endpoint thresholds: main must record the served backend's effective configuration,
models, hashes and arm identity, restart its controlled development backend when changing an arm, and
keep production defaults unchanged. `--only` selects a smaller matched comparison.

`_conversation_runner.py:recorded_clips` rejects changed PCM before opening a call. Its recorded branch
uses `_caller_bridge.py:recorded_web_call` for paced playback and WAV/event capture, waits for queue drain,
and retains failures. `_holdout_diagnostics.py:conversation_check` rejects assistant audio during the
inserted pause/continuation, fragmented canonical caller rows, stale correction-only answers, missing
receipt/pickup facts and the bounded denial/cancellation controls. These deterministic checks are
fixture-specific; inspect the retained speech, latest transcript revisions and turn tape. PCM-frame
timing is not word-level alignment or physical-device playout.

Existing CA-01/CA-05/CA-07/CA-53 instrument rows cover this extension. The new keepers in
`test_el_holdout.py` protect the screen's resumed-PCM/score trace and the conversation scorer's failing
controls. `test_team_evaluation.py:test_cached_caller_recordings_reject_changed_pcm_before_opening_a_call`
protects the new recorded transport entry. Production engine tests still own endpoint policy; no
production seam is added. Docker/pytest coordination and independent review remain with main.

The full-conversation lane is browser transport, even for G.711/noise WAVs. It does not qualify carrier
echo handling, physical PSTN, native Russian naturalness or a new threshold. Those require their own
matched evidence. No model/default change follows from either offline lane.

October 3 continuation (`backend/output/el-reuse-20261003.vvB5Ej`) reused the same six
cached journeys: browser API 6/6; telephone handler/live providers at memory-persistence
and paced-carrier seams 5/6. Both additional telephone barge-in cases lost correction
content; browser counterparts passed. Whole-clip recognition retained the critical
phrases before and after current preprocessing, so the turn/admission boundary remains
open. This telephone diagnostic is not the SIP bridge, billing lifecycle or PSTN.

Forced alignment uses supplied text and cannot establish that it was spoken. Keep
independent recognition alongside raw timings; wrong-script and silence controls
returned timestamps and were rejected locally. The separate offline isolation reference
completed 12/12 silence-padded clips after retaining the original short-input rejection.
Recognition matched raw on 11/12, with the two-speaker overlap worse; no streaming
filter, target-speaker selection or threshold was promoted. Failed instrument runs
remain separate, and post-VAD delivered-reply duration is not word-level task completion.

## Measured on our own Russian, self-labelled (2026-08-30)

`ru_corpus.py` synthesizes each of 24 caller lines in 4 voices, asks SpeechKit for word timestamps, and cuts
the audio at word boundaries: the whole line is COMPLETE, and a prefix ending on a preposition/conjunction
(«…записаться на», «…потому что») is INCOMPLETE. Both classes are cut at a word boundary so neither class is
marked by trailing silence. Ambiguous boundaries — a prefix that is itself a well-formed request — are
thrown away rather than guessed at, which makes the false-cutoff numbers below a **floor**. 392 clips, no
human in the loop; `--audio-dir` runs the identical rule over real caller-only recordings.

| condition | AUC | @ historical thr 0.81 | thr @ ≤5% cutoff |
| --- | --- | --- | --- |
| clean-16k | 0.900 | — | 0.83 (35% missed) |
| via-8k, int8 `-cpu` (SUPERSEDED, never reached prod) | 0.875 | 15% false-cutoff / 30% missed | 0.95 (47% missed) |
| ★ **via-8k, fp32 `-gpu` @100ms lead — what prod runs** | **0.960** | 1.7% cutoff / 30% missed | **0.40 (19.8% missed)** |
| 8k+10 dB noise | 0.831 | 32% false-cutoff / 20% missed | 0.97 (59% missed) |

**Disfluency does not break it — it makes it SLOWER (measured 2026-08-30, `--disfluent`).** The obvious
objection to a TTS corpus is that it has no hesitations, and hesitations are the whole point. A second
corpus of the same 24 lines carrying «э-э», «ну», «как бы» and self-repairs scores via-8k **AUC 0.862** vs
0.875 fluent — essentially unchanged. What moves is the operating point: mean P(complete) falls on BOTH
classes (complete 0.78 → 0.70, incomplete 0.27 → 0.19), so the filled pauses are easy to call unfinished,
but finished utterances also stop looking finished. Missed endpoints at the historical threshold rise 30% →
43%. On messy speech the detector therefore falls back to the fixed window MORE often: the failure mode is
slowness, not wrongness. Expected latency lands at ~730ms either way, so **~950 → ~750ms is robust and not
an artifact of clean synthetic speech.**

Read the telephony row, because that is the only one prod ever sees. At the historical 0.81 the detector would
**cut off 15% of genuine mid-phrase pauses** — actively worse than today — while missing 30% of real
endpoints. Buying the false-cutoff rate down to ~5% costs 47% missed endpoints, so the speed-up would land
on about half of turns. Against the measured manual-turn numbers (~490ms vs 950ms), half the turns improving
is roughly **950 → 750ms**. That is a real win and it is not the 900 → 350 the earlier notes implied.

## ★★★ The model we shipped was the wrong file (measured 2026-08-30)

Upstream publishes two exports of the same weights: `smart-turn-v3.2-cpu.onnx` (8.7MB, **int8-quantized**)
and `smart-turn-v3.2-gpu.onnx` (32MB, fp32 — the suffix is deployment-intent naming, it runs on
`CPUExecutionProvider` unchanged). We shipped the int8 one. On Russian telephony it is much worse:

| condition | int8 (`-cpu`) | fp32 (`-gpu`) |
| --- | --- | --- |
| clean-16k | 0.900 | **0.947** |
| via-8k | 0.875 | **0.922** |
| 8k+10dB noise | 0.831 | **0.890** |
| via-8k @100ms lead | 0.909 (6.8% false-cutoff) | **0.960 (0.7%)** |
| via-8k @400ms lead | 0.800 (33.1%) | **0.914 (8.8%)** |
| disfluent @100ms lead | 0.884 (5.4%) | **0.927 (0.3%)** |

**AUC is threshold-independent, so this is lost DISCRIMINATION, not a calibration shift a re-tuned threshold
could absorb.** Quantizing an 8M-param model to int8 is where it goes. Both exports have an identical IO
signature (`input_features [s6,80,800] -> logits`) and share our preprocessing, so this is apples-to-apples.

Two consequences worth stating plainly: "quantize the model to int8" is a **spent** lever, not an available
one — it was already done to us, at a cost. And the then-shipped flat `0.81` looked right for fp32 at a
≤2% false-cutoff budget **on the n=392 TTS corpus — superseded below**: on real RU audio that operating
point costs 13.8% at the first rung alone, and the knob is now per-rung (`EOU_RUNG_THRESHOLDS`). ★Timing is UNRESOLVED: fp32 measured slower here, but only inside an emulated x86 container where
int8 and fp32 kernels are not comparable. Measure on native amd64 before claiming either direction; at once
per turn even ~11ms is irrelevant.

## ★ Matched-channel retrain — measured 2026-08-30, verdict: DO NOT SWAP

Retrained Smart Turn v3.2 from scratch-weights on the full 270k-sample public set with p=0.5 telephony
augmentation (16k→8k→mu-law-256→16k), 4 epochs, 88min on an M4 Max (MPS). Head-to-head on the held-out
PUBLIC test split through OUR ffmpeg chain, plus the RU corpus:

| set | condition | shipped fp32 | telephony retrain |
| --- | --- | --- | --- |
| eng-HUMAN n=600 | via-8k | 0.991 | 0.993 |
| eng-HUMAN n=600 | 8k+10dB | 0.983 | 0.983 |
| rus-TTS n=600 | via-8k | 0.978 | 0.981 |
| rus-TTS n=600 | 8k+10dB | 0.971 | 0.973 |
| RU corpus @100ms | via-8k | 0.960 | 0.956 |

Deltas of +0.002-0.003 at n=600 are noise. The finding is real and useful: **the channel-mismatch component
this retrain targeted was already recovered by the int8→fp32 swap** — the original 0.875→0.89 projection was
made against the int8 baseline. What remains between fp32 and 1.0 is not channel mismatch, so augmentation
cannot buy it. The shipped model stays.

What survives: the full local training pipeline (`train_telephony.py` in the scratch rig — torch 2.9 needs
`dynamo=False` for ONNX export; torchcodec needs an ffmpeg@7 keg on macOS) is proven end-to-end for the
intervention that CAN still pay: fine-tuning on REAL human Russian data once the seed set exists.

## ★ Waiting longer makes it WORSE — the decision point is ~100ms (measured 2026-08-30, `--silence-sweep`)

How much trailing silence the detector gets before it must decide is the whole ballgame, because manual
turn-taking only pays if we commit EARLIER than an acoustic timer would. Measured via-8k on the RU corpus:

| trailing silence | AUC | false-cutoff @0.90 | missed @0.90 | meanP on mid-phrase |
| --- | --- | --- | --- | --- |
| 0ms | 0.875 | 9.1% | 40.6% | 0.27 |
| 50ms | 0.882 | 9.1% | 41.7% | 0.29 |
| **100ms** | **0.909** | **6.8%** | **38.5%** | **0.23** |
| 200ms | 0.892 | 12.2% | 29.2% | 0.33 |
| 400ms (the old constant) | **0.800** | **33.1%** | 21.9% | **0.56** |

The detector peaks at ~100ms and DEGRADES with more silence: mean P(complete) on genuinely mid-phrase
clips climbs 0.23 → 0.56 by 400ms, because silence is itself evidence of completion and it swamps the
prosodic signal. So the old 400ms setting was the worst operating point on this curve — the
optimum is also the fastest, which is not the tradeoff anyone expected. **`MANUAL_ENDPOINT_SILENCE_MS` is
100 as of 2026-08-30** — it buys accuracy AND latency at once.

The shape REPLICATES on the disfluent corpus — peak AUC 0.884 at 100ms, its lowest false-cutoff (5.4%) also
at 100ms, and the same collapse to 0.794 / 21.9% at 400ms — so this is a property of the detector, not of
one corpus.

★Caveat before trusting it on a live line: the appended silence here is digital zeros, band-limited by the
8k degradation. A real telephony pause carries comfort noise and line hiss, which may read differently to
the model. Re-run this sweep against real caller pauses before setting the constant.

## The other engine: SpeechKit's own EOU classifier is a TIMER, not a classifier (2026-08-30)

The design below is parked on "this revives if Yandex ships native semantic endpointing". The API now
exposes one — `eou_classifier=EndOfUtteranceClassifier(sensitivity, max_pause_between_words_hint_ms)`, with
`eou_update_ms` on the stream — so it was scored on the same clips (`yandex_eou.py`). It does not
discriminate at any setting:

| setting | fires on COMPLETE | fires on mid-phrase | when |
| --- | --- | --- | --- |
| default | 100% | 100% | ~2140ms after the last word |
| HIGH | 100% (10/10) | 100% (10/10) | ~1550ms / ~1686ms |
| HIGH + 800ms pause hint | 100% | 100% | ~1190ms / ~1086ms |

A 100%/100% fire rate is a silence timer. It also fires *later on complete utterances than on mid-phrase
ones* at the fastest setting, which is the wrong sign. `max_pause_between_words_hint_ms` below ~800ms is
rejected with `INVALID_ARGUMENT`, so the floor is ~1.1s after the last word — **slower than the 900ms
`server_vad` window already in production**, and it would cost a second STT stream per call. It cannot
deliver the latency cut. Do not build on it; re-measure if Yandex documents a semantic mode.

## Setup (the RU path needs neither — it runs in the backend image)

```bash
uv venv /tmp/stvenv --python 3.12 && uv pip install --python /tmp/stvenv/bin/python numpy onnxruntime pyarrow
# model (BSD-2 weights):
# the fp32 export — the int8 "-cpu" one measured far worse on RU telephony (see above):
curl -L -o /tmp/smart-turn-v3.2.onnx \
  https://huggingface.co/pipecat-ai/smart-turn-v3/resolve/f766f81d3cfdf7737ac64aad813d91bbfd56bf93/smart-turn-v3.2-gpu.onnx
# eval data (ungated; ~480MB/shard, a few shards is plenty — RU/human are spread across all):
mkdir -p /tmp/stdata && for i in 0 1 2 3; do n=$(printf %05d $i); curl -L -o /tmp/stdata/train-$n-of-00010.parquet \
  https://huggingface.co/datasets/pipecat-ai/smart-turn-data-v3.2-test/resolve/main/data/train-$n-of-00010.parquet; done
```

## Run

```bash
# The self-labelling RU corpus (real Yandex TTS+STT spend, ~2 min, cached after the first build):
docker compose exec backend python -m tests.manual.smart_turn.ru_corpus --cache-dir /tmp/ru_eou
docker compose exec backend python -m tests.manual.smart_turn.tune \
  --model /usr/local/share/alloya/smart-turn-v3.2.onnx --ru-cache-dir /tmp/ru_eou
docker compose exec backend python -m tests.manual.smart_turn.ru_corpus --cache-dir /tmp/ru_dis --disfluent
docker compose exec backend python -m tests.manual.smart_turn.yandex_eou --cache-dir /tmp/ru_eou --high
```

```bash
cd backend && PYTHONPATH=. /tmp/stvenv/bin/python -m tests.manual.smart_turn.tune \
  --data-dir /tmp/stdata --model /tmp/smart-turn-v3.2.onnx --lang eng            # real-human English
cd backend && PYTHONPATH=. /tmp/stvenv/bin/python -m tests.manual.smart_turn.tune \
  --data-dir /tmp/stdata --model /tmp/smart-turn-v3.2.onnx --lang rus --synthetic  # Russian (TTS)
```

## Tuning results (this harness, real eval data)

Operating point = the threshold whose false-cutoff stays within a budget, and the missed-endpoint cost you pay for
it (missed endpoints fall back to the fixed max-window latency, they are not lost):

| condition | AUC | thr @ ≤2% cutoff (missed) | thr @ ≤5% cutoff (missed) |
| --- | --- | --- | --- |
| eng-human clean-16k | 0.99 | 0.95 (14% missed) | 0.60 (**4% missed**) |
| eng-human via-8k | 0.99 | 0.97 (17%) | 0.81 (6%) |
| eng-human 8k+10 dB noise | 0.97 | 0.96 (34%) | 0.91 (21%) |
| rus-TTS clean-16k | 0.98 | 0.97 (30%) | 0.92 (14%) |
| rus-TTS via-8k | 0.98 | 0.97 (24%) | 0.96 (12%) |

Read: on clean/8k a ~0.90–0.95 threshold buys a ~2–5% false-cutoff budget cheaply; **noise and RU tighten the
tradeoff** (more missed endpoints for the same safety). The final RU operating point must be set on real-human RU
call audio — the RU rows here are TTS.

## Wiring into prod — HISTORY (shipped 2026-08-30; kept for the measurements, not the plan)

The STS endpointing scripts and commands below are historical, preserved at Git `5db8e3bd`,
not active native QA. Reconstruct that isolated baseline only when reconsidering STS;
current endpointing uses the turn engine, cached caller holdout and native E2E journeys above.

**The app-controlled `SMART_TURN` engine cannot work on Yandex.** It needed one thing: a way to commit an in-flight
caller turn early. There isn't one. Measured against the real API by `tests/manual/probe_yandex_endpointing.py`:

- **A** — `input_audio_buffer.commit` is ignored; `server_vad` owns the turn.
- **B3** — dropping `silence_duration_ms` *during a live trailing silence* (exactly what the controller would do)
  **voids that turn and corrupts the VAD**: 900→200 wedged the session permanently (no `speech_stopped` again,
  ever), 900→500 left it firing at 16 ms (instant mid-word cutoff on every later turn). Acked, no error, silent.
  Controls: same-value update mid-silence is harmless; an update landing mid-*speech* is harmless; omitting
  `turn_detection` preserves it. So the trigger is a **value change inside the endpoint window** — which is also a
  live prod landmine for any dynamic VAD change, of the `input_audio_buffer.clear` family.

Earlier revisions of this file claimed B1/B2 proved the adaptive-window mechanism. They did not: B1 only showed a
mid-call `session.update` is *accepted* (sent while idle), B2 only showed the knob works across *separate sessions*.
Neither is the operation the controller performs.

**Closed out 2026-07-18 — every remaining avenue measured, all dead.** The B3 verdict above was narrower than the
conclusion drawn from it, so the three untested escapes were run:

- **B4 — PRE-SILENCE RE-ARM (`make manual M=probe_yandex_endpointing ARGS="--b4 ..."`): DEAD at every lead.** 500/300/200/100/50/0/−100 ms all wedge the
  VAD for the rest of the session. The update does take effect for the turn in flight (715 ms @500 ms lead), then
  no `speech_stopped` ever fires again. ★And the tier-2 control — re-arming **between** turns on an idle line —
  **also wedges**. So it is not "a value change inside the endpoint window" that poisons the session, as B3
  implied: it is **ANY mid-call `turn_detection` update, at any moment**. B1's "accepted" only ever meant the ack
  came back, not that the VAD survived.
- **B5 — WITHHOLD THE PAUSE (`--b56`): no such lever; the VAD is WALL-CLOCK.** Appending *nothing at all* after
  speech still endpoints on schedule (fired ~900 ms after the last audio with an empty socket, 0/3 held open). A
  proxy withholding the caller's silence cannot keep a turn open, because Yandex is not counting appended samples.
- **B6 — BURST THE SILENCE UNPACED (`--b56`): same wall-clock wall.** Feeding window+300 ms of silence as fast as
  the socket accepts it yields 772/762/805 ms against a ~900 ms control — ~100 ms of pipeline noise, not an early
  commit.

**Net (superseded — see below): there is no adaptive turn-taking on Yandex by any mechanism we can reach — not the commit event, not the
window (at any moment), and not the audio stream (it is wall-clock).** The static `CALL_VAD_SILENCE_MS` constant is
the only knob that exists, and `make manual M=probe_yandex_endpointing ARGS="--sweep ..."` is how to price it. This also means the 100% `think_pause` barge
measured by the OpenAI caller harness cannot be fixed by endpointing at all — only by retuning that one constant,
or downstream of the VAD.

So Smart Turn stays offline. The detector work below still stands on its own (it validates the *model*); what is
blocked is applying its verdict to a Yandex turn. This revives only if Yandex ships native semantic endpointing —
at which point we'd use *their* endpointing, and the design below collapses to one enum value plus a mapping.

The design, kept for that day:

1. `VadEngineEnum { SERVER_VAD (default), SMART_TURN, OPENAI_SEMANTIC }` — the *engine*. Stored as VARCHAR → no
   migration. Note the old per-assistant `VadModeEnum` (LOW/MED/HIGH) is **gone**: turn-taking is one server
   constant now (`CALL_VAD_SILENCE_MS` in `call_helpers/constants.py`), because no customer can pick it on evidence.
2. `CONFIG.VAD_ENGINE` switch.
3. `build_turn_detection(engine)` replaces `build_vad_config()` at the session seam (note: ~7 call sites across
   `session.py` / `call.py` / `web_call.py`, not the "single seam" earlier revisions of this file claimed).
4. `SmartTurnDetector` promoted to an in-process service (`onnxruntime` + the model added to the backend image —
   verified cheap: onnxruntime 1.27 installs on the repo's Python 3.14, 17.6 MB runtime + 8.7 MB model, 8.4 ms/turn).
5. ~~SMART_TURN controller: tee caller audio → rolling 8 s buffer → local pause trigger → detector → adaptive
   `session.update` on `silence_duration_ms`~~ — **disproven above; the streaming simulator that modelled it
   (`turn_sim.py`) was deleted with it.** A server-side engine needs no app controller at all.

**Two engine kinds — and why this is future-proof for a Yandex-native semantic VAD.** Engines split into
*server-side* (`SERVER_VAD`, `OPENAI_SEMANTIC`, and a future `YANDEX_SEMANTIC`) — pure `turn_detection` config,
the provider does the endpointing, **no app-side controller** — and *app-controlled* (`SMART_TURN`) — our EOU
model + adaptive `session.update` loop, now disproven on Yandex (see above). `build_turn_detection` returns the
config for the former and marks whether the app controller runs. So **when Yandex ships native semantic
endpointing** (today it's silence-only `server_vad`, consistent with a cascaded ASR→LLM→TTS pipeline where the
endpoint is decided by the ASR front-end before the LLM sees the text), adding it is: one `YANDEX_SEMANTIC` enum
value + one config mapping + flip `CONFIG.VAD_ENGINE`. The Smart Turn controller is simply not invoked; if the
native feature is strictly better, delete the `SMART_TURN` case + the controller and nothing else changes. Same
insurance posture as the `RealtimeProvider` port.

## Correction, 2026-08-28: every probe above kept a server_vad, and that was the shared assumption

A/B3/B4/B5/B6 differ in *when* they touch `turn_detection`, but all of them ran a session that had one
configured. Probe A's "commit is ignored" was measured with `_open(3000)` — a `server_vad` owning the turn.
The one configuration nobody ran is `turn_detection: null` from `session.update` onward, so that nothing on
the server owns the endpoint at all. `make manual M=probe_yandex_endpointing ARGS="--manual"` runs it.

**The commit is honoured and the window disappears.** `input_audio_buffer.committed` acks in ~95 ms,
`response.created` follows immediately, and median commit-to-first-audio is **341 ms (n=16)** against
**1268 ms (n=8)** for a `server_vad` @900 ms control in the same run — with **no overlap** between the two
distributions (manual max 500 ms < control min 856 ms). The gap is the VAD window itself; inference is
~330 ms in both arms, so the wait does not reappear after the commit and B5's wall-clock finding does not
bite here. The B4 wedge does not appear either: `turn_detection` is never updated, only set once.

Two new constraints replace the old blocker, and neither is solved:

- **The mic has to be gated for a reply we still want.** Any `input_audio_buffer.append` while a manual
  response is in flight wedges that response permanently — no audio, no `response.done`, no error, socket
  still open. 3/3 dead with appends vs 3/3 alive without, for digital silence and for dither noise alike,
  so it is not a zero-energy artefact. `server_vad` sessions do not do this because the server segments the
  stream itself. **This only costs us on a reply we wanted to keep** — see barge-in below, where wedging the
  reply is the point.
- **~9% of manual turns stall.** 2 of 23 emitted `response.created` and then nothing at all within 15 s, on
  a healthy socket, with `incomplete` never set. Under manual turns there is no server VAD left to rescue
  the turn, so a stall detector plus re-issue is a prerequisite rather than a refinement.

So the controller is no longer blocked on "there is no early commit". It is blocked on mic gating, a
barge-in story, and stall recovery — and on an EOU model that fires *earlier* than 900 ms of silence, since
a local timer that waits the same 900 ms wins nothing.

## Barge-in under manual turns — measured 2026-08-28, it SURVIVES (`--cancel`, `--bargein`)

The obvious instrument is the wrong one. **`response.cancel` crashes the Yandex session**: on a healthy
in-flight reply it returns

```
{"type":"error","error":{"type":"server_error","message":
 "Runtime error: Cannot invoke \"...OpenAiResponseState$ResponseState.responseId()\"
  because the return value of \"java.util.Map.get(Object)\" is null"}}
```

— a server-side NPE — and then closes the socket with 1000. 3/3, reproducible, no recovery: the
conversation is over. Worth reporting to Yandex; a protocol they do not implement should return a
protocol error, not drop the connection. Do not send this event from production code.

**The gesture this codebase already performs works fine.** Prod does not cancel; it stops playing the
assistant locally and sends `conversation.item.truncate` so the model's context matches what the caller
actually heard (`turn_engine.truncate_command`). Run under `turn_detection: null` — let the reply start,
talk over it, then stream the interrupting utterance, commit and ask for a new response — the interrupted
turn recovers **6/6 with no socket deaths and no errors**, next-turn first audio 264–539ms. A control
without the truncate recovers too (3/3), so truncate is not what keeps the session alive; it is still
required for context correctness, which this probe cannot see because it has no playback.

The reason this works is the wedge above, inverted: the appends that carry the caller's interruption wedge
the reply we were abandoning anyway. The mic gate therefore does not need to win a race — it only needs to
hold audio back during a reply we still intend to deliver, and let it through the moment the caller
interrupts. **Open question, not measured:** a wedged response never emits `response.done`, so a long call
with many barge-ins leaves orphaned in-progress responses server-side; nothing yet says whether that
accumulates into a problem.

## Historical STS shipping recipe (measured 2026-08-28)

These measurements describe the retired Yandex Realtime STS protocol, not native cascade.
The caller-engine re-ask timer is retired; current request and recovery ownership is documented
in [voice contracts](../../../../docs/voice.md#runtime-authority-and-delivery). The measurements
below remain historical evidence, not instructions to restore the timer.

`input_audio_buffer.committed` is acked **lazily**, at ~2.2s. What forces the server to flush the buffer
is the `response.create` that follows the commit — send it immediately and `committed` acks in ~95ms
instead. That is also the stall: a create that lands before the flush is sometimes silently dropped,
which is why ~10% of manual turns produced `response.created` and then nothing at all.

So the tempting fix — wait for `committed`, then ask for the response (`--await-commit`) — is a trap.
It does eliminate the stalls, 0/15, but every turn then pays the lazy path: 2273–2471ms, median 2390ms
against a 921ms control, i.e. **+1469ms**, strictly worse than the VAD window we were trying to remove.

**The STS recommendation was fire-and-forget commit + create, with a re-ask when nothing came back.** At a 700ms re-ask
threshold, over 5 sessions x 3 turns:

| | server_vad @900ms | manual + 700ms re-ask |
| --- | --- | --- |
| mean first audio | 950ms | **492ms** |
| median | 928ms | **416ms** |
| range | 568–1490ms | 249–1202ms |
| turns answered | 15/15 | 15/15 |
| needed a re-ask | — | 2/15 |

Quote the **mean**, not the median: the median hides the re-asked turns completely.

★**The historical STS re-ask threshold was 400ms, not 700** — re-measured over a 24-turn soak WITH barge-ins,
where the stall rate is 42%, three times the 13% the 3-turn arms saw. At that rate the threshold sets the
MEAN, not a tail: 1500ms => 961ms mean (the whole win eaten), 400ms => 524ms mean, max 907ms. An untested STS
idea was to re-ask on `input_audio_buffer.committed` (~95ms) rather than on a 700ms timer;
its proposed latency benefit was not established. Stall position is run-specific (turn 2 in one run, turn 3 in the next); do not
build anything on the clustering.

## Current cap simulation — 2026-09-15

`tune.py` now prices ordinary confirmed-input turns using the engine's current cap: 900ms from
silence onset, extended to 1800ms when the last probability is below the final configured threshold.
Both scalar reports and the vectorized policy sweep use that rule. The false-split estimate still
prices model commits under the stated pause-survival prior; it does not estimate cap-induced cuts
or reproduce carrier echo/APM. Provisional carrier speech keeps the ordinary cap. The historical
September 1 table below used a fixed 900ms cap and is not a current latency guarantee. Read the
effective configuration before evaluating an operating point; this change did not tune thresholds.

## ★★★ Ladder audit and the two-rung operating point — history (measured 2026-09-01)

The first policy report understated both ends of the latency distribution. It priced a score at its start
rather than when inference returned, and treated the cap as 900ms after the 100ms acoustic close even though
production did exactly that and therefore closed near 1000ms from silence onset. The corrected model starts
scores at **60/360/660ms**, models their commits at **146/446/746ms** using the measured 86ms inference cost,
and anchors the hard cap at **900ms from silence onset**. Event-loop quantization still exists: 16 synthetic
cap turns in the real LiveKit path landed at 919–951ms, so 900ms is the policy deadline, not a wall-clock SLA.
The policy tuple may contain one to three thresholds and is exhaustive: omitted rungs do not run and the last
threshold is never repeated. A resumed-speech edge now needs the same 60ms onset debounce as initial speech,
so one noisy 10ms frame cannot invalidate a useful speculative score.

Fresh paid RU corpora contain 392 fluent clips (96 complete / 296 partial) and 393 disfluent clips (96 / 297),
four voices each. A 400-clip English-human sample from the official Smart Turn corpus measured 12,353 internal
pauses over 65.4 minutes: among pauses that reach the 100ms acoustic close, 20.6% remain silent at rung 1 and
5.0% at rung 2. `tune.py --policy-sweep --partial-rung-survival 1 .206 .05` uses that survival curve when
pricing false splits. These are expected rates under an English-human timing prior, not observed Russian
production rates. Percentiles use a conservative observed bucket, never a fabricated interpolation between
the 146/446/746/900ms modes; p90 is 900ms for every row below.

| via-8k corpus | policy | expected false split | closes by rung | cap | mean EOU | p50 |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| fluent | old `(0.81, .99, .99)` | 2.42% | 64.6% / 0% / 0% | 35.4% | 413ms | 146ms |
| fluent | one rung `(0.94,)` | 0.68% | 55.2% | 44.8% | 484ms | 146ms |
| fluent | rejected `(0.97, .99, .99)` | 0.39% | 50.0% / 0% / 0% | 50.0% | 523ms | 900ms |
| fluent | superseded `(0.97, .97)` | 0.83% | 50.0% / 9.4% | 40.6% | 480ms | 446ms |
| fluent | superseded `(0.99, .96)` | 0.8% | 15.6% / 44.8% | 39.6% | 579ms | 446ms |
| fluent | **shipping `(0.995, .96)`** | **0.8%** | **0% / 60.4%** | **39.6%** | **626ms** | **446ms** |
| disfluent | old `(0.81, .99, .99)` | 1.70% | 59.4% / 0% / 0% | 40.6% | 452ms | 146ms |
| disfluent | one rung `(0.94,)` | 0.00% | 45.8% | 54.2% | 554ms | 900ms |
| disfluent | rejected `(0.97, .99, .99)` | 0.09% | 41.7% / 0% / 0% | 58.3% | 586ms | 900ms |
| disfluent | superseded `(0.97, .97)` | 0.56% | 41.7% / 10.4% | 47.9% | 539ms | 446ms |
| disfluent | superseded `(0.99, .96)` | 0.7% | 9.4% / 42.7% | 47.9% | 635ms | 446ms |
| disfluent | **shipping `(0.995, .96)`** | **0.7%** | **0% / 52.1%** | **47.9%** | **664ms** | **446ms** |

The offline corpus initially favored `(0.97, .97)`, but the production-mode truthfulness harness supplied the
counterexample the corpus lacked: «у меня YCLIENTS, вы с ним интегрируетесь?» committed at rung 0 with
`p=.989`, then the caller resumed 275ms after the commit. The provider therefore heard two questions and answered
the first fragment with a clarification. This was an ordinary phrase-boundary pause, not a KB failure. At 0.99
that snapshot cannot commit; resumed speech invalidates the rung-1 inference before its ~446ms result arrives.

Rung 1 is 0.96 rather than 0.97 because the stricter late value moves disfluent p50 back to the 900ms cap.
The first 0.99 revision blocked the observed `p=.989` cut, but a later local 8k-bandlimited full-handler A/B found
the next boundary: the same transfer question committed at rung 0 with `p=.991` and resumed after 80–85ms in 2/2
runs. At 0.995 it committed once at rung 1 with `p=.991` and produced zero resumes in 5/5 runs. This is controlled
carrier degradation, not a claim about real PSTN traffic.

`(0.995, .96)` keeps p50, expected false-split rate and cap rate unchanged versus `(0.99, .96)`. Moving the
high-confidence synthetic closes from rung 0 to rung 1 costs 47ms fluent / 29ms disfluent mean EOU. The combined
Flash-rescue + `(0.995, .96)` arm then passed the complete eight-fact full-handler sweep with exactly eight commits
and zero resumes. A third rung still buys too little before the cap for its extra split exposure and inference work.

Five earlier `e2e-manualturn` runs produced 35 commits, but 30 were repeated synthetic harmonic soak turns;
the five human-speech observations were repeated transports of one checked-in clip, not five independent
Russian speakers. They still proved a real weakness: four rung-0 scores were only 0.972–0.982 and one run
capped. On the revised arm, a full SIP/WebRTC run closed the checked-in real clip at rung 1 with `p=.986` / 468ms
and its six-turn soak preserved every caller turn exactly once. Five consecutive production-mode YCLIENTS probes
then stayed one caller turn and passed at 2.41–5.59s; one native-search miss produced exactly one off-band answer,
with no overlapping injection. The complete eight-fact full-handler sweep passed 8/8 at 1.25–6.00s.

The default is therefore `EOU_RUNG_THRESHOLDS = (0.995, 0.96)`. Every call persists the arm, score counts,
commit rung and ≤500ms resumes; OpenTelemetry score histograms carry `rung` and `threshold`. The patience gate
still prevents a hidden false commit from becoming audible, but it does not erase wasted generation or
fragmented provider context. Production RU-human resume and commit rates by recorded arm remain the decider.
