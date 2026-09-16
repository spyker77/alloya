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

## Browser KB latency bank — 2026-09-15

Three sequential frozen banks reused the same synthesized Russian caller PCM: capabilities,
cheapest tariff and YCLIENTS, two attempts each. All 18 browser-provider attempts are retained under
ignored `voice-readiness.90IEce` with source hashes, wire events, received-audio WAVs and the driving
`latency_bank.py`. Realtime was `speech-realtime-260528`, managed rescue `aliceai-llm-flash`, voice
`lera`, configured EOU `(0.99, 0.96)`. These are not carrier-PSTN measurements.

The preparation-reuse repair stopped reproduced duplicate work but did not establish a sub-3s
common-case useful answer. One native 1.38s first-audio result began with «не удалось найти
информацию о подключении Эклайнс»; a generic denial is not a fast grounded answer. Overlapping
managed generation without early snippets with prefetch gave 3.01–4.05s first audio in six attempts,
with no useful speedup demonstrated; that experiment was removed. Keep early evidence and the
managed forced search. Sequential small samples cannot isolate provider-load effects or establish
a quality rate. See the matching checkpoint in `docs/quality.md` for instrumentation limitations.

## Full-handler ASR observation — 2026-09-13

The synthetic `corrected_context_across_specialists` journey reissued an open
caller transcription under another item ID while changing the final word from
«попросила» to «попросил», without a new caller onset. This occurred in 2/3 calls
in each of two retained banks, before the whole-open-utterance alignment repair.
The original ingress was traced without replacing its behavior; raw IDs and
canonical rows are retained under ignored evidence identifier `voice-closure.lM9Dka`.
The first scorer checked answers but missed the extra caller row; rescoring retained
results rejects it. Re-run the journey with
`make manual M=check_team_collaboration ARGS="--only corrected_context_across_specialists --runs 3 --output <new-report>"`;
capture ingress IDs alongside canonical sequences when investigating identity.
Provider item IDs alone are not an utterance boundary. This is browser-handler
evidence with synthetic SpeechKit audio, not a guarantee for every ASR revision
or physical PSTN.

After the whole-open-utterance repair, the same corrected-context journey passed
3/3 strict transcript checks; the third call again reissued the final-word
substitution and retained one canonical caller row. Four additional factual
repetition calls in the matched guard experiment passed with separate questions.
Recorded playback recognition corroborated the target answers. These are retained
small-sample browser-provider observations, not universal transcription accuracy.

The interruption-history bank subsequently exposed a larger open-utterance rewrite:
«мой номер» became «маникюр» without new caller speech. Both-handler SQL guards
reproduced the duplicate row. An observed speech boundary now owns those reissued
items; text similarity is only a fallback when no onset was observed.

## Interrupted speech evidence — 2026-09-13

Six synthetic browser-provider calls retained an interrupted prefix: three native
answers through bounded SpeechKit recognition and three injected nudges through
synthesis word timings. All six received terminal acknowledgment. The original
blank-prefix failures and subsequent runs remain under ignored evidence identifier
`interrupted-history.l2BVKy`; this is not physical PSTN or microphone playback QA.

SpeechKit recognition word intervals are estimates and can overlap: observed
833–1333 ms followed by 1260–1800 ms. The shared boundary accepts chronological
overlap and trims late browser cutoffs without re-recognizing audio. Controlled
recognition probes also omitted or added a short word: recovered text is evidence,
not an exact forced alignment or proof of every word physically heard.

A 36-request paired synthesis probe compared the previous SDK path with the
timing-preserving gRPC path at 8 and 24 kHz: no errors in either arm; median
223→242 ms and empirical p90 272→551 ms, with 18 samples per arm. These small-sample
values expose overhead, not a calibrated provider latency ranking.

## TTS channel handshake — 2026-09-14

From the dev backend container against `tts.api.cloud.yandex.net:443`, `grpc.aio.secure_channel(...).channel_ready()` on a fresh
channel took 361 / 275 / 328 ms across three attempts; a reused channel reported ready in 0 ms. The gRPC synthesis path
opened a fresh channel per call between 2026-09-13 and 2026-09-14, so every injected line paid that handshake; `speechkit.py:tts_channel`
now reuses an event-loop-bound channel. A network-transit measurement from one machine, not a provider latency ranking.

The initial request-error eviction was rejected in the 2026-09-14 review: a real local gRPC server reproduced
one request's timeout or UNAVAILABLE cancelling a concurrent healthy request. Request deadlines do not own
the channel lifetime. Reconnection belongs to [gRPC](https://grpc.github.io/grpc/core/md_doc_connectivity-semantics-and-api.html);
`speechkit.py:synthesize` includes readiness in its existing deadline, and application shutdown closes the
cache after call draining. `tests/infrastructure/test_speechkit.py` covers concurrent failure/cancellation,
server restart and lifecycle cleanup. These local transport controls are not Yandex availability measurements.

## Empty realtime responses — 2026-09-15

On the dev stack against `aliceai` realtime over `/api/playground/web-call`, 10 of 26 committed caller
turns in one day produced an empty `response.done` about one second after our `response.create`
(`COMPENSATION dead_turn_reprompt … turn_empty`), across the Gemini caller journeys and the synthesized
turn-taking tapes alike. The remedy ladder then costs the caller 8.6–9.5 s to first audio: re-prompt,
`PROVIDER_QUIET_DEADLINE` 2.5 s, reconnect with the bridge line, reply. A measurement of one day on one
stack, not a provider rate; the ladder timing is ours.
Follow-up 2026-09-16: the same tape gave 0/3 empties the next day; every empty completion is now logged
by the tail with its status and output item types (`empty response:`), and the ladder escalates to the
reconnect on the second empty completion instead of waiting the quiet deadline.
2026-09-16, observed shape: `response.done` with `status: "cancelled"`, `status_details:
{"type": "cancelled", "reason": "turn_detected"}` and no output, ~1 s after `response.create`, while
the session runs manual turns (`turn_detection` unset) and our engine registered no caller turn —
the provider reports its own turn detection cancelling the in-progress response. Two such
cancellations in a row killed a call under the old ladder. Corrected the same day: 23 of 33 team calls
whose caller streams digital silence while waiting carried the same cancellation (43 in all, up to four
per call), and on the OpenAI-actor probe it recurred about 0.5 s after every re-driven `response.create`
(8 in 2 calls), so caller speech is not the trigger and a count-based re-drive does not survive the
cascade. Open: the trigger (its detection over the committed audio, or the audio we append after our
commit) and whether a session option disables it; the docs page could not be located.
