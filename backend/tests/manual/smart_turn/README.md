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

## Wiring into prod — REOPENED 2026-08-28 (see the correction at the end before reading this section)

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


## The shipping recipe, and why the obvious fix is wrong (measured 2026-08-28)

`input_audio_buffer.committed` is acked **lazily**, at ~2.2s. What forces the server to flush the buffer
is the `response.create` that follows the commit — send it immediately and `committed` acks in ~95ms
instead. That is also the stall: a create that lands before the flush is sometimes silently dropped,
which is why ~10% of manual turns produced `response.created` and then nothing at all.

So the tempting fix — wait for `committed`, then ask for the response (`--await-commit`) — is a trap.
It does eliminate the stalls, 0/15, but every turn then pays the lazy path: 2273–2471ms, median 2390ms
against a 921ms control, i.e. **+1469ms**, strictly worse than the VAD window we were trying to remove.

**Ship fire-and-forget commit + create, with a re-ask when nothing has come back.** At a 700ms re-ask
threshold, over 5 sessions x 3 turns:

| | server_vad @900ms | manual + 700ms re-ask |
|---|---|---|
| mean first audio | 950ms | **492ms** |
| median | 928ms | **416ms** |
| range | 568–1490ms | 249–1202ms |
| turns answered | 15/15 | 15/15 |
| needed a re-ask | — | 2/15 |

Quote the **mean**, not the median: the median hides the re-asked turns completely. Untested tuning
lever — re-ask on `input_audio_buffer.committed` (~95ms) rather than on a 700ms timer would make the
mitigation nearly free. Stall position is run-specific (turn 2 in one run, turn 3 in the next); do not
build anything on the clustering.
