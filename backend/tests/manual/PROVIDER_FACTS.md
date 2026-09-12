# Provider evidence: live probes and primary contracts

Rows prefixed `contract-` are dated checks of linked primary documentation, not live observations.
Other rows were produced by `check_realtime_conformance.py`; re-derive them with
`make manual M=check_realtime_conformance ARGS="gaps <probe>"`.

**A row is evidence, not doctrine.** It records what the provider did on the date shown. Yandex ships
changes we are not told about, so an answer older than a couple of months is a hypothesis again — re-run
the probe before building on it. Never state provider behaviour in a comment or doc without a row here to
point at: the belief that empty-text was "a benign server-side hiccup" survived a month as an uncited
comment and cost a full day of misdirected debugging.

<!-- probe-verdicts:start -->
| probe | question | answer | measured |
|---|---|---|---|
| `contract-gpt-live-caller` | Is GPT-Live a Realtime model-name substitution? | No: [WebSocket contract](https://developers.openai.com/api/docs/guides/voice-websockets?api=live) uses `/v1/live/sessions`, `session.start`, continuous audio and no utterance-done event. [Session lifecycle](https://developers.openai.com/api/docs/guides/live-conversations) requires retaining transcript fragments and final cumulative `usage.seconds` from `session.closed`; [pricing](https://developers.openai.com/api/docs/models/gpt-live-1) is $0.05/min, per second, backend work extra. Local synthetic startup accepted PCM24 and `cedar`; this is not a Russian/PSTN quality certification | 2026-09-12 (contract + startup probe) |
| `contract-postbox-email` | How is transactional mail submitted and delivery verified? | [SendEmail](https://yandex.cloud/ru/docs/postbox/aws-compatible-api/api-ref/send-email) uses SESv2 with static-key signing or IAM; the service account selects the identity's folder. A successful response carries `MessageId`, not proof of inbox delivery. [Notifications](https://yandex.cloud/ru/docs/postbox/concepts/notification) distinguish delivery, bounce and complaint. [Easy DKIM](https://yandex.cloud/ru/docs/postbox/concepts/dns-records) requires both generated CNAMEs for rotation. Local signed-wire coverage: `tests/infrastructure/test_email.py`; live acceptance probe: `make manual M=check_email ARGS="--to <owned-mailbox>"`. No live delivery result is implied by this contract row | 2026-09-10 (contract) |
| `contract-response-overrides` | Do per-response instructions preserve the full session policy automatically? | [Yandex response.create](https://aistudio.yandex.ru/en/docs/ai-studio/clientEvents/realtimeResponseCreate) defines per-response configuration as overrides; omitting it uses session defaults. Normal read/confirmed tool follow-ups therefore retain bare response.create and carry the typed status in the tool-result envelope. This is a protocol contract, not proof of model compliance | 2026-09-13 (contract) |
| `contract-tochka-incoming-payment` | Which fields identify a received bank transfer and its recipient? | [Official incomingPayment contract and JWT example](https://developers.tochka.com/docs/tochka-api/opisanie-metodov/vebhuki/incomingPayment): `paymentId` identifies the physical bank payment, not our invoice; `SideRecipient.amount/currency/account/bankCode` describe the credited side, and `customerCode` identifies the bank customer. Our order correlation remains the invoice reference in `purpose`. Nested fields only; no primary evidence for a flat amount fallback. Verified with exact-decimal and same-key/wrong-recipient tests in `test_tochka_business_provider.py`, not a live payment | 2026-09-06 (contract) |
| `dead-turn-shape` | Does the dead-turn recovery payload (response.create WITH instructions) actually produce a reply? | response.create WITH instructions 4/4; response.create BARE 4/4 | 2026-08-07 |
| `eou-classifier` | Is SpeechKit STT v3's eou_classifier a semantic endpointer? | ⚠ NO — a timer: fires on 100% of complete AND 100% of mid-phrase clips; floor ~1.1s, slower than our 900ms window | 2026-08-30 |
| `kb-empty-text` | Does a KB-backed turn with file_search draw an empty response? | 0/8 produced no audio | 2026-08-07 |
| `manual-append-wedge` | Does an append while OUR manual response is in flight wedge that response? | ⚠ YES — permanently, 3/3; no audio, no response.done, no error. Hence the mic gate | 2026-08-28 |
| `manual-commit-ack` | Does awaiting input_audio_buffer.committed before response.create cost anything? | ⚠ YES — the ack is lazy (~2.2s); awaiting it costs +1469ms. The create is what flushes | 2026-08-28 |
| `manual-commit` | Under turn_detection:null, is input_audio_buffer.commit honoured? | YES — median commit→first audio 341ms vs 1268ms for a server_vad control, no overlap | 2026-08-28 |
| `manual-stall` | Do manual turns stall? | ⚠ YES — response.created then nothing; 9% over 3-turn arms, 42% over a 24-turn soak. One re-ask rescues | 2026-08-28 |
| `manual-transcript-identity` | Can two outstanding manual commits be correlated with their transcripts by acknowledged item IDs? | Observed two commits per round: [{'before_reply': 0, 'ack_ids': [None], 'transcripts': 1, 'matched': 0}, {'before_reply': 0, 'ack_ids': [None], 'transcripts': 1, 'matched': 0}] | 2026-09-05 |
| `manual-transcript-spans` | Do distinct transcription item IDs imply independent text across successive manual replies? | Five turns: 4/4 successors retain the earlier raw prefix; 5 distinct transcript IDs; 0/5 non-null commit IDs. Repeated-question delta: «есть ли тариф с меньшим количеством минут»; farewell delta: «на этом все спасибо пока». Synthetic Russian audio, direct provider socket; not full-handler or PSTN certification | 2026-09-13 |
| `nokb-empty-text` | Does a KB-backed turn without file_search draw an empty response? | 0/8 produced no audio | 2026-08-07 |
| `pause-content` | Does the committed transcript keep the trailing preposition of an unfinished fragment? | YES — «мне нужно записаться на» | 2026-08-12 |
| `pause-filler` | Does the committed transcript keep a trailing hesitation filler? | YES — «я хотел бы записаться ээ» | 2026-08-12 |
| `pause-order` | After a silence commit, does the caller transcript arrive before the first response audio delta? | YES — transcript leads the first delta by 453ms | 2026-08-12 |
| `response-cancel` | Is response.cancel safe to send? | ⚠ NO — server-side Java NPE, then the socket closes. 3/3. Never send it | 2026-08-28 |
| `truncate-zero` | Does truncate(audio_end_ms=0) before playback + a continued utterance yield a coherent full-context reply? | YES — reply: « Здравствуйте! Пожалуйста, сообщите, в какой день выходных вам удобно, и мы подберём для вас время.» | 2026-08-12 |
| `vad-arm-midflight` | Does arming turn_detection (null→server_vad) MID-RESPONSE wedge the session? | NO — session survives and the caller is heard; the greeting path relies on this | 2026-08-07 |
| `vad-at-open` | With VAD live, is the caller heard DURING a driven opening line? | YES — speech_started fires and the turn transcribes | 2026-08-07 |
| `vad-at-pickup-guarded` | Does Yandex honour `create_response: false`? | ⚠ NO — IGNORED, it answers anyway | 2026-08-07 |
| `vad-at-pickup` | Does a pickup utterance BEFORE we drive the opening get auto-answered? | YES — 2 unprompted response(s), the opening is preempted | 2026-08-07 |
| `vad-rearm-value` | Does CHANGING an existing turn_detection value mid-call (value→value) wedge the VAD? | ⚠ YES — permanent, at every lead tested incl. between turns on an idle line | 2026-07-18 |
<!-- probe-verdicts:end -->
