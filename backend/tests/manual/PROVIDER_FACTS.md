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
|---|---|---|---|
| `dead-turn-shape` | Does the dead-turn recovery payload (response.create WITH instructions) actually produce a reply? | response.create WITH instructions 4/4; response.create BARE 4/4 | 2026-08-07 |
| `kb-empty-text` | Does a KB-backed turn with file_search draw an empty response? | 0/8 produced no audio | 2026-08-07 |
| `nokb-empty-text` | Does a KB-backed turn without file_search draw an empty response? | 0/8 produced no audio | 2026-08-07 |
| `pause-content` | Does the committed transcript keep the trailing preposition of an unfinished fragment? | YES — «мне нужно записаться на» | 2026-08-12 |
| `pause-filler` | Does the committed transcript keep a trailing hesitation filler? | YES — «я хотел бы записаться ээ» | 2026-08-12 |
| `pause-order` | After a silence commit, does the caller transcript arrive before the first response audio delta? | YES — transcript leads the first delta by 453ms | 2026-08-12 |
| `truncate-zero` | Does truncate(audio_end_ms=0) before playback + a continued utterance yield a coherent full-context reply? | YES — reply: « Здравствуйте! Пожалуйста, сообщите, в какой день выходных вам удобно, и мы подберём для вас время.» | 2026-08-12 |
| `vad-arm-midflight` | Does arming turn_detection (null→server_vad) MID-RESPONSE wedge the session? | NO — session survives and the caller is heard | 2026-08-07 |
| `vad-at-open` | With VAD live, is the caller heard DURING a driven opening line? | YES — speech_started fires and the turn transcribes | 2026-08-07 |
| `vad-at-pickup-guarded` | Does Yandex honour `create_response: false`? | ⚠ NO — IGNORED, it answers anyway | 2026-08-07 |
| `vad-at-pickup` | Does a pickup utterance BEFORE we drive the opening get auto-answered? | YES — 2 unprompted response(s), the opening is preempted | 2026-08-07 |
<!-- probe-verdicts:end -->
