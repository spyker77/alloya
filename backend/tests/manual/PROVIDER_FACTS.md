# Measured Yandex realtime behaviour

Every row was produced by a probe in `check_realtime_conformance.py` and written here by that probe.
Re-derive any row with `make manual M=check_realtime_conformance ARGS="gaps <probe>"`.

**A row is evidence, not doctrine.** It records what the provider did on the date shown. Yandex ships
changes we are not told about, so an answer older than a couple of months is a hypothesis again — re-run
the probe before building on it. Never state provider behaviour in a comment or doc without a row here to
point at: the belief that empty-text was "a benign server-side hiccup" survived a month as an uncited
comment and cost a full day of misdirected debugging.

<!-- probe-verdicts:start -->
| probe | question | answer | measured |
| --- | --- | --- | --- |
| `dead-turn-shape` | Does the dead-turn recovery payload (response.create WITH instructions) actually produce a reply? | response.create WITH instructions 4/4; response.create BARE 4/4 | 2026-08-07 |
| `kb-empty-text` | Does a KB-backed turn with file_search draw an empty response? | 0/8 produced no audio | 2026-08-07 |
| `nokb-empty-text` | Does a KB-backed turn without file_search draw an empty response? | 0/8 produced no audio | 2026-08-07 |
| `vad-arm-midflight` | Does arming turn_detection (null→server_vad) MID-RESPONSE wedge the session? | NO — session survives and the caller is heard | 2026-08-07 |
| `vad-at-open` | With VAD live, is the caller heard DURING a driven opening line? | YES — speech_started fires and the turn transcribes | 2026-08-07 |
| `vad-at-pickup-guarded` | Does Yandex honour `create_response: false`? | ⚠ NO — IGNORED, it answers anyway | 2026-08-07 |
| `vad-at-pickup` | Does a pickup utterance BEFORE we drive the opening get auto-answered? | YES — 2 unprompted response(s), the opening is preempted | 2026-08-07 |
<!-- probe-verdicts:end -->

# Measured SpeechKit behaviour

Rows here come from `probe_speechkit_matrix.py`. Re-derive with
`make manual M=probe_speechkit_matrix ARGS="--lane <tts|stt|roles>"`.

| probe | question | answer | measured |
| --- | --- | --- | --- |
| `roles` | Does a role the voice does not support get ignored? | ⚠ NO — REJECTED outright (`role neutral is not supported for voice filipp`; alena+whisper also rejected). `role=None` is dropped by the SDK hint builder and accepted | 2026-08-09 |
| `tts` | Does `utteranceSynthesis` stream progressively over gRPC? | NO — `run()` and `run_stream()` both return ONE chunk (15.5s of audio in one piece, ~0.25s). Only `create_bistream()` is progressive (first byte ~0.17s) | 2026-08-09 |
| `tts` | How long does a one-shot synthesis take, warm? | ~0.25s for 206 chars / 15.5s of 8kHz audio (~60x realtime); 250-char preview ≤2.4s | 2026-08-09 |
| `stt` | Is `deferred-general` worse than async standard? | NO — identical 0.0% WER on clean 8kHz TTS audio, 10.9s vs 11.3s on ~10s stereo, ~4x cheaper. Not yet measured on noisy real telephony | 2026-08-09 |
| `stt` | Are streaming partials prefix-monotonic (safe for the growing-prefix collapse helper)? | ⚠ MOSTLY — 17/18 extend, but the recognizer REVISES on self-correction (`на день` → `на девять утра`), breaking `content.startswith(last)`. Drive supersession from the partial/final event type, never from string shape | 2026-08-09 |
| `stt` | How fast is the streaming recognizer after end of speech? | final ~0.17s after last byte; first partial ~0.16s into the stream | 2026-08-09 |
