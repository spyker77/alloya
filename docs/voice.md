# Voice and conversation contracts

Read affected sections and cross-boundary contracts before changing their owners. Dated measurements explain decisions, not current release clearance. [Architecture index](architecture.md) · [Quality procedure](quality.md) · [Behavior matrix](../backend/tests/BEHAVIOUR_MATRIX.md).

- [Runtime authority and delivery](#runtime-authority-and-delivery)
- [Native conversation runtime](#native-conversation-runtime)
- [Transcription and history](#transcription-and-history)
- [Turn-taking and echo](#turn-taking-and-echo)
- [Teams and caller actions](#teams-and-caller-actions)
- [Speech and answer quality](#speech-and-answer-quality)
- [Natural conversation and model upgrades](#natural-conversation-and-model-upgrades)
- [Measurement](#measurement)

Tool execution and KB provenance live in [external actions](actions.md); session ownership and telephony topology in [platform](platform.md#call-transport-and-ownership).

## Runtime authority and delivery

`handlers/call.py` and `handlers/web_call.py` supply transport mechanics to `ControlPlaneMixin`. Both run in the media-serving FastAPI backend; taskiq originates outbound dials but never serves their media. Every dial has an owned active `CallSession`; only its media backend drains it. Shared caller-visible behavior belongs in the plane, not duplicated leg branches.

`response_lifecycle.py:ReplyRequestOrigin` binds a request to its assistant generation and caller turn. `response_output.py:ResponseOrigin` carries that identity through playback, tools, completion and history. Same-utterance ASR revisions advance the binding; a new caller turn, assistant replacement or teardown revokes delivery and new execution. Already-dispatched writes finish under captured authority. Received vendor usage and already-heard history survive retirement. Register a request before yielding its send; a fast response must not precede ownership.

Completion, generated text and audio receipt are not delivery. Held, stale or rejected audio cannot settle answer debt. A cancelled/failed reply keeps its verified spoken prefix but owes the remaining answer. `ResponsePurposeEnum` distinguishes answers from fillers, notices and announcements; those lines remain history without becoming specialist answer progress. `ControlPlaneMixin._cp_spoken_this_turn` reads only current-specialist, current-turn answer history.

`response_debt.py:ResponseDebt` owns bounded retry, continuation, reconnect and remedy decisions from clock-injected snapshots. The plane executes its intents; legs must not spend independent budgets. Request-attempt time is distinct from total caller wait. A live current `CascadeSession` owns its bounded reply deadline; the generic quiet watchdog cannot replace healthy recognition, retrieval or synthesis with a second generator.

Finalization revokes delivery, closes producers, joins admitted inference/tool work, then drains serialized history and cost writes before analysis snapshots. Billing duration ends at the transport boundary, not after this drain. Audio never waits for a cost-database flush. Buffered injected speech and native speech share playback authority, audible clock and interruption-history ownership.

## Native conversation runtime

The production path is Yandex streaming STT → `ai/models.py:VOICE_ANSWER_MODEL` (DeepSeek V4.1 Flash, reasoning disabled) → streaming LiveTTS. There is no application engine/model hot-swap setting or production STS adapter. STS implementation and rejected experiments remain reproducible from Git baseline `8e588595` and dated [provider facts](../backend/tests/manual/PROVIDER_FACTS.md); standalone QA callers/probes are not serving runtimes. Removing a runtime is not a claim of acoustic or outcome superiority.

`cascade.py:CascadeSession` consumes raw PCM and structured application commands and emits origin-bound lifecycle events through `realtime_provider.py:CascadeProvider`. The event vocabulary is local, not a fabricated Max websocket. Vendor seams are recognition, Chat Completions generation, retrieval and LiveTTS synthesis. Media legs must supply caller-voice events; missing capability fails closed instead of degrading to provider VAD.

One required function call selects either `conversation_turn.py:ConversationTurn` or an exactly offered external tool. Multiple calls, accompanying speech, refusals, incomplete output, reserved-name collisions and protocol markers fail before playback/dispatch. A validated speech outcome is synthesized only after the full decision is known; do not add speculative LLM prefixes to reduce latency. Solo calls use one conversational inference; teams first join the existing roster-bound `control.py:decide_route`. A failed/stale selection cannot release an answer, and generation cannot propose a competing specialist switch.

The opening instruction is reply-scoped, never a temporary standing session policy. An unheard opening remains owed through bounded recovery; a genuine accepted caller turn takes over without waiting for a stale greeting completion. Empty/echo input cannot make that transition. There is no first-audio provider-VAD or prompt toggle.

Recognition segments rotate within provider limits on sent audio or elapsed time. The existing continuation window closes an utterance; admitted resumed speech remains in the same acoustic context. Input queues and waits are bounded. Stalled, incomplete or ambiguous recognition cannot authorize an action. Each reply captures configuration, catalog and caller origin before waiting for recognition and rechecks admission before generation and delivery. The current 30-second reply deadline is a safety ceiling, not an acceptable-latency promise.

`conversation_context.py:ConversationContext` projects canonical heard history with captured participant identity and purpose, not a second transcript or memory store. Other specialists' answers and platform announcements are attributed user-channel data; only the current specialist's own heard answers retain assistant role. Request directives become developer items for that reply only; evidence remains fenced data. Standing whispers are scoped to their captured caller turn, while canonical supervisor rows retain chronology. `AnchoredItems` replaces action receipts/tool exchanges in place rather than appending duplicate outcomes. Reconnect rebuilds this projection and replays pending admitted PCM; it must not reopen an answered question.

Retrieval prefetch and handoff destination search are read-only and generation/turn/store scoped. Superseded work may finish for accounting but cannot supply a replacement's facts. There is no concurrent STS answer attempt, speculative SpeechKit KB answer, denial detector or first-sentence rescue. Failed/empty native turns use the same generator, catalog and response-debt budget.

`ControlPlaneMixin._cp_composed_evidence` distinguishes no lookup (no store/query or opening) from a current lookup without usable evidence. Empty/failed lookup remains a transient fenced tool result stating that information is unavailable; it cannot disappear into an invitation to search again. Generation rechecks reply authority after the lookup. This preserves retrieval outcome, not a semantic guarantee that every generated answer is truthful or complete.

Vendor stage costs are recorded once: STT charges the provider's 15-second blocks of sent audio, generation uses received token usage, synthesis uses submitted characters and actual completion. Missing terminal usage remains unknown, never zero. Historical model tariffs and retired voice decoding remain for old records; they do not enable serving the old engine.

Queued call profiles freeze customer instructions, roster, voice and allowlists. `services/call.py:CallService.prepare_assistant_config` reassembles platform instructions at media admission without replacing that customer snapshot. The winning `CallSession` claim persists the prepared configuration atomically. The first native-only production release requires the [coordinated cutover](../helm/README.md#conversation-engine-cutover), not mixed old/new application pods. This working tree does not authorize deployment or establish physical-PSTN clearance.

## Transcription and history

`messages.py:CallerTranscription` owns source scope, item identity and open speech boundaries. Same-item revisions amend the original row; new speech, answered turns and session replacement close the revision window. Consumed prefixes, punctuation/case and ё/е normalization do not authorize replaying actions. Bounded whole-utterance alignment is reserved for ambiguous cumulative baseline inputs; ties or unexplained resets ask for clarification. Native per-item recognition must not be treated as a cumulative Max transcript. Genuine repetition remains a new caller turn.

Raw ASR validity is checked separately from the unconsumed delta. A duplicate/revision cannot retire another specialist's response or become wordless input. `ControlPlaneMixin._cp_caller_question` joins adjacent canonical caller spans for retrieval, including corrections; it is not a persistent summary. Current request identity still follows the actual turn/revision, not a filler or announcement.

`caller_replay.py:CallerReplay` tracks pending committed speech duration independently of its bounded PCM buffer. Eviction must not discard a legitimate long explanation or fund a later transcript with idle silence. Native input IDs bind commits and settle only that input, including coalesced continuations. Expiry removes reconnect eligibility, not duration evidence for recognition still in flight. Reconnect compacts eligible PCM and rebinds it under the caller-turn lock. A late transcription preserves its valid history but cannot consume a newer input's frontier, clear its words hold or confirm/retract its turn; this also applies before newer speech commits. Plausibility bounds are conservative diagnostics, not recognition or speaker isolation.

`Message.kind` and `Message.interrupted` are independent of speaker and text. Empty interrupted speech is unknown, not ellipses or permission to restore an unheard suffix. LiveTTS has no word timings: the shared interruption owner recognizes only tracked delivered PCM in RU, under its bounded clip length, concurrency and deadline. Finalized recognition segments amend the original sequence-owned row immediately; a later timeout preserves that verified prefix and unknown usage. Later playback cutoffs trim recognized word intervals without another recognition request. Word-time estimates and overlapping chronology remain fallible.

Queued playback can outlive the generating session. Retired playback retains its history identity but cannot emit new frames or execute tools. Browser positions are cumulative audio time per item, excluding underrun gaps. The first bounded explicit stop reconciles the host estimate; later reports can only shorten it. Interruption recognition allows the existing audio-drain grace for that report, without delaying audio or admitting new actions. History writes serialize and drain before finalization snapshots. `schemas/call.py:AssistantConfigSnapshot` exposes historical customer instructions/applied learning, never the internally assembled platform prompt.

## Turn-taking and echo

`CallerTurnEngine` owns caller intake and semantic endpointing; `TurnEngine` owns assistant playback/holds. Both are pure, clock-injected and return intents. Every caller frame reaches intake once; only `ForwardCallerAudio` sends admitted PCM onward. Idle PCM stays in bounded lookback, not a second continuous provider append path. Missing EOU model fails boot. Endpoint thresholds remain `(0.97, 0.96, 0.77)`; this retirement does not tune them.

Playback completion is separate from interruption admission. Preserve unfinished caller speech when our line ends; do not interpret completion as a new interruption. The unchanged 320 ms onset lookback, 60 ms onset debounce and 300 ms interruption admission have separate purposes. Short genuine corrections remain an explicit evaluation boundary, not automatically noise.

Browser input is echo-free only through its capture capability. Carrier input is not: raw onset during our playout stays provisional and cannot stop injected speech. Transcript provenance and `is_self_echo` confirm/retract it; confirmation yields old playback while preserving any newer open caller utterance. A provisional timeout does not authorize a cut, but late non-echo words within the orphan window still owe an answer. The echo reference outlives playout for its bounded tail; a later caller repeating our words is a caller.

The bridge has no server-side AEC. Both the removed WebRTC canceller and the Speex candidate suppressed quiet caller corrections. Local SIP no-AEC evidence is narrower than physical PSTN or isolation clearance. Noise suppression and speech gate remain separate from endpointing and speaker selection. `SpeechGate` combines learned speech admission with suppressor voice activity; a missing gate model keeps the documented fallback, unlike the required endpoint model. Nearby speech can still pass: no general speaker extractor is promoted.

Words holds must not expire while current native recognition owns its deadline. Empty/incomplete input retracts only its own pending turn and cannot erase older reply debt. Unheard audio stays held until genuine carrier words resolve it. A failed onset can resume a cut buffered clip under its original origin, within the existing resume bounds; model speech is not resumable and uses bounded continuation instead. Never estimate a spoken suffix from text/byte proportions.

`ConversationClock` is the only silence/playback clock. All native, released, injected and transferred audio feeds it; discarded audio releases its hold. Neither transport send nor model completion is physical playout. `PcmResampler` maintains streaming resampling state per direction; whole-buffer resampling is for offline/complete clips only. Recordings remain stereo, caller left and our/operator speech right.

DTMF takes the floor only on confirmed multi-digit input or a nonempty `#` termination, through the shared playback owner. A first accidental touch/lone `#` is not a caller turn; monitor mode and teardown cannot inject it.

## Teams and caller actions

Selection uses the active specialist's scope and bounded server roster. Handoff retires outgoing authority, resolves provisional carrier input, prepares the destination's retrieval/tools and swaps under captured caller/session identity. Internal specialist switches are quiet; human transfer and END keep their separate audible confirmation/afterthought windows. No lexical routing table, generic workflow engine or outgoing-answer inheritance substitutes for this boundary. Failure returns a truthful notice and floor, not an invented price.

The pending destination reply retains its socket and `ReplyRequestOrigin`, including while acquiring the shared send lock. An acknowledgment received during the swap settles readiness; publication then requests the current reply immediately instead of waiting for the acknowledgment fallback. A delayed or missing acknowledgment keeps the existing bounded path. Superseded caller/session authority cannot be rebound to a replacement question merely because the destination is ready.

Built-in callback, opt-out, END and human-transfer owners execute validated conversational decisions. Actual capabilities/receipts outrank refusals or promises. Native intent distinguishes a question, hold and aside before speech. Holds stay quiet; an action notice cannot settle an independent question. Consequential actions retain eligibility, read-back, current-origin checks and deduplication.

Callback extraction uses numbered canonical speech under `CallLimits.CALLBACK_EXTRACT_BYTES`, not a recent-row tail. Oversized input or invalid caller citations fail closed. A visit/delivery time is not phone-callback authorization. Code resolves spoken/picked naive time in the explicit business timezone. Withdrawal of an open request is not cancellation of a nonexistent booking; absence alone cannot authorize cancellation.

`ControlPlaneMixin._cp_current_callback_readback` verifies the delivered canonical question, including interruption/revisions. A later caller row must confirm those retained terms; `_cp_confirmed_callback_readback` cannot reconstruct consent from a model date. Only an exact complete native read-back may be adopted; negations, changed timezone, extra promises or partial speech do not inherit its terms. `_cp_schedule_callback`, END and finalizers use this same boundary, with no classifier bypass.

`ControlPlaneMixin._cp_admit_callback` serializes/shields admitted writes and preserves receipts when subsequent speech becomes stale. Completed booking and heard confirmation are distinct. `CallbackResultNotice` can deliver an unspoken result later without another booking, stays quiet during HOLD/ASIDE and leaves compound questions owed. `control.py:ControlOutcome.answer_pending` preserves independent QUESTION and ROUTE obligations through notices, including booking during routing and destination-session recovery. A current unbooked read-back follows the synthetic handoff turn; a genuinely superseded ask is not revived. While platform confirmation is pending, ordinary native speech requires an independent QUESTION; OTHER acknowledgments stay empty. `CascadeSession.admit_turn` rechecks current receipt state after inference and before first audio admission, including receipts arriving during synthesis. An invalid decision retains the notice and question for bounded recovery; generated text alone cannot create answer debt. Changed terms require a new read-back; already-booked repeats silently dedupe. Moving a SCHEDULED child and cancelling it use the existing parent-call lock; a child already dispatched is never rewritten.

END/human transfer require a free resolved floor and caller afterthought grace. Caller activity or unresolved input cancels discretionary termination. `control.py:caller_finished` is a conditional contextual check, not a judge on every answer or a goodbye regex. A successful booking/cancellation does not grant permission to hang up. Explicit opt-out writes the existing do-not-call owner, excludes a conflicting new callback and does not cancel unrelated work.

The entry assistant owns call billing, report recipients and learning eligibility. The specialist that committed a callback owns its child. Team mutations/cloning retain existing service/lock conventions; NULL and empty capability allowlists remain different. Handed-off calls are not automatically learned from as one speaker's lesson.

## Speech and answer quality

`conversation_turn.py:ConversationTurn` validates a complete outcome before synthesis; that protects wire/action structure, not semantic truthfulness. Company policies and required qualification remain ahead of retrieved facts. Concise answer-first style must not drop price conditions, disclosures or read-back. Shared wording alone cannot invalidate a correct changed-quantity answer.

`response_output.py:ends_mid_sentence` is a conservative cut hint, not semantic completion; provider/native incomplete status is separate. A current truncated answer gets bounded continuation through the same generator, then escalation. No second speech/answer pipeline or lexical promise filter is added.

Buffered injected speech retries a complete utterance under one absolute deadline. Failed attempt bytes never reach playback; request cancellation never closes a sibling's shared gRPC channel. Native generated speech streams LiveTTS after decision validation; failure/cancellation keeps only verified delivered history and leaves answer debt. Application draining closes channels after calls.

`lines.py` owns platform wording and its total kind × direction × gender map. `SpokenLineCache` keys reachable short lines by text/voice/amplua/rate under a byte budget. Warmed but unused speech is still a paid request. Answers are never cached as control lines. Every call-length/check-in/farewell beat is shared across transports; each leg supplies only mechanics.

Six LiveTTS voices form the active catalog; Sofia/casual is the default. `VOICE_GENDERS` and `voice_gender` drive persona and platform grammar. Historical enums/tariffs decode finished calls, never silently broaden active validation. The earlier voice-data migration remains a separate rollback boundary.

## Natural conversation and model upgrades

The objective is less caller effort to a correct outcome, not human impersonation. Invest in corrected context, truthful actions, safe handoffs and measured complete-answer delay. Leave prosody, backchannels and phrasing model-led; no random hesitations, laughter, false reassurance or artificial-human layer. Use [natural-conversation acceptance](../backend/tests/BEHAVIOUR_MATRIX.md#natural-conversation-acceptance).

Keep acoustic and behavioral evaluation separate. Automated ratings must reject silence/damaged/wrong-context controls and demonstrate sensitivity before ranking voices. Existing prosody evaluation does not reliably rank naturalness; general noise isolation is also unqualified. These experiments do not become production filters during runtime retirement.

Future STS/full-duplex evaluation starts from a reproducible baseline and actual documented contracts. Stable application owners are origin, canonical history, actions, playback, cost and media; retired vendor capability toggles are not a permanent extensibility layer. Model upgrades require held-out full-handler outcomes and safety comparisons, not announcement-driven assumptions.

## Measurement

`state.py:TurnLatencyTracker` records confirmed speech-stop, first admitted audio/source and first answer separately. Missing audio remains null and contributes to unanswered counts. Fillers/control notices cannot win answer-latency statistics. Transport delivery is not physical-device playout or semantic task completion.

`turn_tape.py:TurnTape` is bounded per call and records VAD, scores, commits, requests, origin events, ASR reconciliation, stages and playback positions. `TurnTape.stages` is text-free cost telemetry; the detailed tape includes personal speech and follows call access/retention in RU. `persistence.py:persist_turn_tape` stores it outside public schemas. Existing replay feeds both handlers on a clock; retained failures are not retried into a green denominator.

Native fake-stack and simulation subjects are the real `CascadeSession`, with fakes only at STT/generation/retrieval/synthesis seams. Recognition must follow forwarded PCM provenance, not hand out the next planned script. Require actual caller-heard outcomes, chronological action receipts and independent model/live evidence. Local SIP, synthetic browser calls and physical PSTN are distinct. Gate results attach to a frozen source identity; historical green runs cannot clear this cleanup candidate.
