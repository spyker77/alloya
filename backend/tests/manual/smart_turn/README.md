# Smart Turn v3 — offline semantic-VAD tuning harness

De-risks adding a semantic end-of-turn (EOU) model **before** touching the realtime hot path. It validates the
detector on real data, tunes the decision threshold offline, and provides a streaming simulator for timing tuning.
The output is a **validated threshold config** to wire into production later (the prod wiring is intentionally NOT
done yet — see "Wiring into prod" below).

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

**Honest gap:** no real-human **Russian** turn data exists publicly (Smart Turn's RU eval is 100% Chirp-3 TTS), so
the RU number is TTS. The last mile is ~50 real-human RU mid-turn clips from prod recordings.

## Contents

- `detector.py` — `SmartTurnDetector` (in-process, numpy+onnxruntime). **The verified preprocessing** (LAST 8 s,
  FRONT-pad short clips, `do_normalize`). Lifts almost verbatim into the prod service.
- `whisper_features.py` — pipecat's BSD-2 numpy-only Whisper log-mel extractor (vendored, no torch/librosa).
- `audio.py` — ffmpeg decode / 8k-telephony / noise helpers.
- `tune.py` — the threshold-tuning harness: sweeps P(complete) threshold on real clips across telephony
  conditions, prints the false-cutoff↔missed-endpoint tradeoff, and recommends an operating point per
  false-cutoff budget.

## Setup (opt-in — onnxruntime is NOT a backend dep yet)

```bash
uv venv /tmp/stvenv --python 3.12 && uv pip install --python /tmp/stvenv/bin/python numpy onnxruntime pyarrow
# model (BSD-2 weights):
curl -L -o /tmp/smart-turn-v3.2-cpu.onnx \
  https://huggingface.co/pipecat-ai/smart-turn-v3/resolve/main/smart-turn-v3.2-cpu.onnx
# eval data (ungated; ~480MB/shard, a few shards is plenty — RU/human are spread across all):
mkdir -p /tmp/stdata && for i in 0 1 2 3; do n=$(printf %05d $i); curl -L -o /tmp/stdata/train-$n-of-00010.parquet \
  https://huggingface.co/datasets/pipecat-ai/smart-turn-data-v3.2-test/resolve/main/data/train-$n-of-00010.parquet; done
```

## Run

```bash
cd backend && PYTHONPATH=. /tmp/stvenv/bin/python -m tests.manual.smart_turn.tune \
  --data-dir /tmp/stdata --model /tmp/smart-turn-v3.2-cpu.onnx --lang eng            # real-human English
cd backend && PYTHONPATH=. /tmp/stvenv/bin/python -m tests.manual.smart_turn.tune \
  --data-dir /tmp/stdata --model /tmp/smart-turn-v3.2-cpu.onnx --lang rus --synthetic  # Russian (TTS)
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

## Wiring into prod — BLOCKED on Yandex (disproven 2026-07-16, do not build the controller)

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

**Net: there is no adaptive turn-taking on Yandex by any mechanism we can reach — not the commit event, not the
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
