# Architecture reference

Browser audio reaches the FastAPI backend over an authenticated WebSocket. Telephone audio arrives through the LiveKit SIP bridge. One backend instance owns each active conversation. Taskiq workers originate queued calls and handle background work such as document indexing and post-call reflection. PostgreSQL holds workspace and call state. Object storage holds recordings and original uploads. [Deployment topology](../deploy/README.md) · [Why the application is a modular monolith](../README.md#modular-monolith-not-microservices--and-why)

## Why a voice cascade

Suppose a caller interrupts “Shall I call you at three?” with “Four instead.” The assistant should yield the floor, read back the revised time and wait for consent before booking. In аллоя, the media connection stays open in both directions throughout. The application decides when a caller turn is ready, which reply may speak and which action may run.

```mermaid
flowchart TD
    media["Browser or SIP caller"] --> turn["Streaming recognition and turn control"]
    turn -->|Solo| reply["DeepSeek turn decision"]
    turn -->|Team| roster["Select the answering specialist"]
    roster -->|Confirmed speaker| reply
    turn -.->|Prefetch| kb["Knowledge search"]
    kb -->|Matching evidence| reply
    reply -->|Admitted speech| playback["LiveTTS and playback"]
    playback -->|Audio| media
    reply -->|Validated proposal| action["Callback service or tool dispatcher"]
```

**Where time is saved.** A document search can start while caller input is being settled. Its result is reusable only for the matching question, assistant and store. For an eligible answer, synthesis can start on the first validated sentence while generation continues. A correction can retire the old reply. On SIP, a small local classifier compares incoming audio with the assistant’s playback. Together with a speech detector it helps the bridge tell a caller’s interruption from its own echo. [Acoustic model and training recipe](../backend/tests/manual/caller_presence/README.md) · [Generation and retrieval](voice.md#native-conversation-runtime) · [Turn-taking and echo](voice.md#turn-taking-and-echo)

**Why separate speech from actions?** In a September probe of Yandex `speech-realtime-260528`, both forced-search variants produced audio whose transcript narrated `file_search` JSON. A team-call trace also caught a narrated search cut off halfway through its arguments. The old handler suppressed suspect audio and refused narrated writes. With the cascade, the application sends admitted answer text to synthesis and dispatches tool requests separately. [Retired output handler](https://github.com/spyker77/alloya/blob/8e588595b930ae4ff13b6a5b4ae9fcb47144ceba/backend/src/handlers/call_helpers/response_output.py#L308-L367) · [Recorded provider behavior](../backend/tests/manual/PROVIDER_FACTS.md)

A separate failure involved Yandex Speech Realtime Max TTS Live. In 26 recorded search exchanges, the caller heard a promise to look something up. Our integration counted that speech as the answer and discarded the follow-up containing the result. On 23 November 2026 we compared that archived integration (`8e588595`) with the cascade (`eaf515a1`) on price and callback tasks.

| Matched Russian calls | Cascade | Yandex Max integration |
| --- | --- | --- |
| End of question to hearing the full price, median | Browser 4.69 s · SIP 5.59 s | Browser 4.15 s · SIP 4.80 s |
| Corrected callback at 16:00 after consent | 4/4 | 0/4 |
| Callbacks booked after withdrawal | 0/4 | 0/4 |

The comparison covered 24 calls across three scenarios, with two repetitions per system and leg. Two extra attempts were retained outside the comparison. The price was fixed in the instructions. We measured the end of the currency word on the receiver audio, checked simulated receipts on the browser leg and inspected bookings in the internal SIP test database.

**What still costs time.** Recognition, the first useful generated sentence and synthesis can each delay the answer. On the 10 November RU SIP benchmark, useful speech began a median **2.68 s** after the question and the required phrase finished at **5.27 s**. Timing covers 398 of 440 question opportunities, restricted to complete, grounded answers. Across all 380 calls, 323 passed the strict scoring criteria. Loud café speech remained a failure case. [Benchmark data](../frontend/src/lib/data/turn-taking-benchmark.ts) · [How delivery is measured](voice.md#measurement)

**Teams add a decision before the answer.** On an ordinary team turn, generation waits for the roster selector even when the current specialist keeps the call. Solo skips that step. On one local dentistry call the elapsed time from caller-turn commit to the recorded handoff was 2.92 s for Вера and 2.98 s for Денис. This includes the work between commit and handoff. In a separate synthetic Chrome comparison, faster hosting for both selection and generation brought the first voice on the price question from 6.94–7.41 s to 5.24–5.54 s across two calls per configuration. The faster route required a QA stream adapter. These browser observations leave RU SIP performance open. [Team routing and authority](voice.md#teams-and-caller-actions)

**What simultaneous listening buys.** A caller saying «угу» over a price may want the assistant to continue. «Нет, в четыре» changes the request. GPT-Live-1.1 receives the caller’s voice and timing while it speaks. In аллоя the turn controller monitors playback and incoming speech, and the answering model receives the accepted transcript. In a direct synthetic GPT-Live test, the first session promised a transfer without requesting one. A second issued a delegation and the harness opened the specialist’s voice session. Neither run exercised our media handlers or callback service. [OpenAI model description](https://developers.openai.com/api/docs/models/gpt-live-1.1) · [Turn-taking and echo](voice.md#turn-taking-and-echo)

In two internal SIP replays with read-back echo, SpeechKit recognized «не перезванивайте» as «перезвоните». The first reversal appeared in recognition. The assistant asked for confirmation again and neither call created a callback. The browser replay preserved the withdrawal.

## How a price list becomes a spoken answer

A repair shop lists a labor price in one paragraph and says “parts cost extra” in another. Retrieving only the price can give the caller a misleading quote even when the number is right.

At upload, аллоя preserves the original file. For plain text and successfully extracted Word and Excel documents, it can copy a qualifying line beside the fact it modifies in the indexed copy. PDFs go to the provider as uploaded. Documents become searchable for an assistant after indexing and attachment to its store. [Upload and indexing](../backend/src/services/knowledge.py) · [Qualifier rules and tests](../backend/tests/ai/agents/test_kb_qualifier_agent.py)

During a call the backend searches that assistant’s Yandex store with the caller’s question. Yandex documents a hybrid default combining exact terms such as part numbers with semantic matches such as paraphrases. аллоя packs the ranked excerpts for this reply, sharing identical paragraphs when space is tight. A complete matching section can accompany the excerpts if it fits. The model receives these passages as evidence. For a current appointment slot, the assistant needs an authorized read from the scheduling system. Confirming a new booking requires a successful write. [Yandex search behavior](https://aistudio.yandex.ru/ru/docs/ai-studio/concepts/search/vectorstore) · [Evidence selection](../backend/src/services/knowledge_backends.py) · [Action permissions and outcomes](actions.md#execution-authority-and-outcomes)

In a November 2026 replay, a workshop uploaded a price list quoting 5,000 ₽ for labor with parts charged separately. The parts condition survived indexing, search and generation on both calls. From the end of the question, the browser caller heard the end of «запчасти оплачиваются отдельно» at 4.34 s and the internal SIP caller at 4.60 s. Following a condition into received audio shows both whether it survived and when the caller learned it. [Knowledge grounding](actions.md#knowledge-grounding) · [Browser and SIP grounding test](../backend/tests/e2e/test_inbound_kb_grounding.py)

## Architecture you must not break

The compact working guide is [AGENTS.md](../AGENTS.md). Follow the relevant owners below when changing behavior.

| Change | Contract owner |
| --- | --- |
| Response authority, playback, interruptions, ASR, endpointing, teams | [Voice and conversation](voice.md) |
| Tool permissions, outcomes, MCP, connectors, KB, learning | [External actions and evidence](actions.md) |
| Identity, financial mutations, dialing, sockets, storage, jobs | [Platform and state ownership](platform.md) |
| Code/copy conventions, UI primitives, timezones | [Conventions](conventions.md) |
| Fixtures, verification, gates and quality claims | [Quality procedure](quality.md) |

Financial work also starts with [BILLING.md](../backend/BILLING.md) and the [money matrix](../backend/tests/MONEY_MATRIX.md). Caller behavior uses the [behavior matrix](../backend/tests/BEHAVIOUR_MATRIX.md). A guarded scenario is still a contract; do not delete it because its original defect is closed.

## Decisions and evidence

- [Settled decisions](decisions.md) retain rejected alternatives and measured tradeoffs.
- [Provider facts](../backend/tests/manual/PROVIDER_FACTS.md) distinguish primary contracts from dated experiments.
- [QA checkpoint archive](history/quality-2026-09-19.md#checkpoint-log) preserves prior runs and their limitations. It is not a release verdict for the current tree.

Keep a contract in its owning reference and link to it elsewhere. Update the relevant matrix for coverage/status; keep new raw run reports in ignored output artifacts. Promote only a durable finding, changed contract or decision into maintained documentation.
