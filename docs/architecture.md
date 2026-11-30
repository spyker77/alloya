# Architecture reference

## Where a call runs

Browser audio enters through an authenticated WebSocket. Telephone audio reaches the same backend through a LiveKit SIP server on a public VM and a private bridge into Kubernetes. One backend instance owns the live conversation. Workers handle document indexing, outbound dialing and optional learning from completed calls. [System diagram](../README.md#tech-stack) · [Call handler](../backend/src/handlers/call.py) · [Media deployment](../deploy/livekit/README.md)

A caller can give a name, phone number or address in any turn. We keep production speech recognition, text generation and synthesis in Russia so that even a provider outage keeps the conversation on the same domestic route. That choice costs more per token than using DeepSeek’s direct API. Russian law restricts database operations when collecting personal data and separately regulates transfers abroad. Keeping inference domestic is how we chose to handle those constraints. [Production data flows](../COMPLIANCE.md#обработчики-персональных-данных-поручение-обработки) · [Configured provider rates](../backend/src/ai/models.py) · [DeepSeek direct pricing](https://api-docs.deepseek.com/quick_start/pricing/)

## Why a voice cascade

A caller can change “three o’clock” to “four” while the assistant is speaking. The turn controller listens during playback and can stop the old reply. DeepSeek receives the accepted transcript, so any distinction between a quiet acknowledgment and a correction has to survive recognition. The assistant reads back the revised time and waits for consent before scheduling. [Turn-taking and echo](voice.md#turn-taking-and-echo)

```mermaid
---
config:
  flowchart:
    nodeSpacing: 20
    rankSpacing: 28
    padding: 10
---
flowchart TD
    accTitle: How a caller’s turn becomes speech or an action
    accDescr: SpeechKit recognizes the caller. A solo assistant answers directly. A team first selects a specialist. The backend streams validated answer text to LiveTTS and checks permissions and any required consent before running an action.
    turn["Speech recognition<br/>and end-of-turn detection"]
    turn -->|Solo| reply["DeepSeek generates<br/>a reply"]
    turn -->|Team| route["Select a specialist"]
    route --> reply
    reply -->|Validated text| speech["LiveTTS speaks<br/>to the caller"]
    reply -->|Action request| action["Run the action<br/>if authorized"]
```

To reduce the wait for an answer, document search can start before the caller’s turn ends. Results are reusable only for the same question, assistant and store. Eligible answers can start synthesis after the first validated sentence. The dispatcher checks a specialist’s permissions before calling an external tool. The callback service handles scheduling separately. [Generation and retrieval](voice.md#native-conversation-runtime) · [Tool execution](actions.md#execution-authority-and-outcomes)

In two forced-search variants, our early Yandex speech-to-speech integration spoke the arguments to `file_search`. In a separate set of 26 search exchanges with Yandex Speech Realtime Max TTS Live, our handler counted a spoken promise to search as the answer and discarded the actual result. In the cascade, only admitted answer text goes to synthesis, and retrieved passages return to the assistant as evidence for its reply. [Retired output handler](https://github.com/spyker77/alloya/blob/8e588595b930ae4ff13b6a5b4ae9fcb47144ceba/backend/src/handlers/call_helpers/response_output.py#L308-L367) · [Provider evidence](../backend/tests/manual/PROVIDER_FACTS.md)

On 23 November 2026 we replayed price, correction and withdrawal scenarios against the archived Max integration (`8e588595`) and the cascade (`eaf515a1`).

| Matched Russian calls | Cascade | Yandex Max integration |
| --- | --- | --- |
| End of question to hearing the full price, median | Browser 4.69 s · SIP 5.59 s | Browser 4.15 s · SIP 4.80 s |
| Corrected callback at 16:00 after consent | 4/4 | 0/4 |
| Callbacks booked after withdrawal | 0/4 | 0/4 |

Two repetitions per scenario, system and transport gave 24 matched calls. Two extra attempts were outside the comparison. The instructions supplied the price. We timed the last word of the price on receiver audio and checked the simulated browser receipt or the booking in the internal SIP test database.

### Call measurements

On 10 November 2026, 323 of 380 internal SIP calls in the Russian QA environment passed strict scoring. The timing sample covered 398 of 440 question opportunities. For complete, grounded answers, median time from the end of the question to useful speech was **2.68 s** and to the end of the required phrase **5.27 s**. In the loud café condition the caller stayed silent, yet the assistant answered a bystander in 14 of 20 calls. [Benchmark data and denominators](../frontend/src/lib/data/turn-taking-benchmark.ts) · [Measurement method](voice.md#measurement)

### Why Python owns the media loop

Python schedules 20 ms audio frames. WebRTC processes noise, ONNX Runtime runs the speech gate and libsoxr resamples audio. Across three synthetic runs on one Linux arm64 Docker CPU, all 22,500 frames at 50 concurrent streams started within one frame period. At 100 streams, 104–115 of 15,000 frames per run started more than 20 ms late. That gives us a workload to profile before moving more code into a native extension. Transport, end-of-turn inference and provider waits were outside this measurement. [Frame benchmark](../backend/tests/manual/bench_frame_processing.py)

Run from the backend directory with its Python dependencies and configured speech-gate model installed.

```sh
python -m tests.manual.bench_frame_processing --iters 1000 --seconds 3 --levels 50 100
```

### What makes a team answer faster?

A handoff changes the voice and tool permissions together. In the workshop call, Denis can quote a price and Vera can check the order. The app binds each reply to the specialist and caller turn that started it. If the caller corrects the request before a handoff completes, the old reply loses permission to speak or start a tool call. [Workshop recording and receipts](audio/workshop-call.md) · [Handoff tests on both transports](../backend/tests/handlers/call_helpers/test_control_plane_team_parity.py)

**Why keep a separate specialist selector?** Letting the current specialist answer directly saved 1.98 s on the first correction replayed over SIP in the Russian QA environment. With run order reversed, generation started 1.47 s earlier, yet the caller heard the complete corrected price at 8.44 s versus 8.49 s. The saving at the receiver was too inconsistent to change the routing design. Separate controls also exposed a consent failure under both designs when a bystander agreed to a callback. [Routing comparison](../backend/tests/manual/PROVIDER_FACTS.md) · [Serving contract](voice.md#teams-and-caller-actions)

**What would justify a different runtime?** In a Gemini Live prototype, a new session initially treated its predecessor’s words as its own and omitted Denis’s introduction on both transports. Attributing earlier replies to the previous specialist restored the introduction. In four further matched browser/internal SIP pairs with distinct specialist voices, Gemini delivered the corrected 3,600 ₽ **0.80–1.92 s earlier** than the cascade in every pair. These trials ran on one workstation, with permissions and callback consent still enforced by the application. [Distinct-voice and delegation experiments](../backend/tests/manual/PROVIDER_FACTS.md)

<details>
<summary>Receiver timings from the continuous-voice and distinct-voice pilots</summary>

On 26 November 2026 we timed the last numeral on receiver audio after the caller asked for two diagnostics and then corrected the quantity to three. Each cell is one browser and one internal SIP observation on the same workstation. The cascade switched voices. The three prototypes kept one voice across roles and used different delegation mechanisms.

| System | First quote, 2,400 ₽ (browser / SIP) | Correction, 3,600 ₽ (browser / SIP) |
| --- | --- | --- |
| аллоя cascade | 7.12 / 8.14 s | 10.20 / 9.02 s |
| GPT-Live-1.1, managed delegation at low reasoning effort | 8.64 / 7.92 s | 7.52 / 6.14 s |
| Gemini 3.8 Live, direct tool selection | 3.26 / 5.19 s | 2.44 / 3.58 s |
| Eleven Realtime v1 Mini, direct tool selection | 4.46 / 4.60 s | 4.16 / 4.18 s |

In the 28 November pilot with distinct voices, each cell again represents one browser and one internal SIP observation. The name column measures the end of Denis’s introduction.

| System and history supplied | Name (browser / SIP) | 2,400 ₽ (browser / SIP) | 3,600 ₽ (browser / SIP) |
| --- | --- | --- | --- |
| Cascade | 3.91 / 6.28 s | 7.14 / 9.40 s | 5.72 / 7.98 s |
| Gemini, previous replies attributed to itself | Omitted on both | 5.76 / 5.48 s | 4.44 / 4.90 s |
| Gemini, previous replies attributed to the other specialist | 3.15 / 3.40 s | 6.64 / 6.35 s | 3.50 / 4.30 s |

</details>

## How a price list becomes a spoken answer

A shop can list labor in one paragraph and charge separately for parts in another. Early probes on raw Word and Excel files missed the price condition in all ten attempts for each format. We preserved the original uploads and changed the indexed copies. Word and Excel extraction produces Markdown, where a qualifying line can be placed beside the price. PDFs go to the provider as uploaded so scanned pages retain its OCR path. [Format comparison](decisions.md) · [Indexing](../backend/src/services/knowledge.py) · [Qualifier tests](../backend/tests/ai/agents/test_kb_qualifier_agent.py)

At question time the backend searches the assistant’s own store, removes duplicate paragraphs when space is tight and includes a complete matching section when it fits. In a November replay with a 5,000 ₽ labor quote, callers heard the complete phrase «запчасти оплачиваются отдельно» (“parts cost extra”) at 4.34 s on browser and 4.60 s on internal SIP, measured from the end of the question. [Evidence selection](../backend/src/services/knowledge_backends.py) · [Grounding checks on both transports](../backend/tests/e2e/test_inbound_kb_grounding.py)

## Why calls and billing share a database

A call can begin on one tariff and finish after the next billing period starts. Under the workspace and subscription locks, the backend records the billable start, tariff and usage cycle together. At settlement, one transaction records the charge and consumes the original cycle’s remaining allowance. A delayed retry therefore cannot price the call at the new rate or spend the new month’s minutes. Tests exercise late settlement across a cycle boundary and two concurrent attempts to settle one call. [Billing implementation](../backend/src/services/billing.py) · [Settlement tests](../backend/tests/services/test_billing.py) · [Billing contract](../backend/BILLING.md#calls-cycles-and-the-spend-cap)

What a customer pays and what a call costs to serve are tracked separately. We price recognition, generation and synthesis from usage and estimate carrier charges for the phone legs. Missing model token counts stay visible as unknown costs. [Cost accounting](../backend/BILLING.md#regions-taxes-and-economic-evidence) · [Unit economics model](../backend/tests/manual/sim_unit_economics.py)

## Using the voice core

**Turn-taking in another Python process.** `TurnEngine` takes a clock and returns playback decisions. A host forwards the approved audio or stops an interrupted reply. From the repository root, this small interruption check runs with Python 3.14 and its standard library:

```sh
cd backend
python3 - <<'PY'
from time import monotonic
from src.handlers.call_helpers.turn_engine import ForwardAudio, TruncateResponse, TurnEngine

playback = TurnEngine(monotonic)
assert playback.on_audio_delta("reply", "AAA=") == [ForwardAudio("AAA=")]
cut, = playback.on_speech_started()
assert isinstance(cut, TruncateResponse) and cut.item_id == "reply"
assert playback.on_audio_delta("reply", "AAA=") == []
print("Interrupted reply suppressed")
PY
```

`CallerTurnEngine` handles incoming speech and endpoint scores. Both turn engines accept a clock so a simulator can replay their decisions on browser and telephone handlers. [Seeded simulator](../backend/tests/manual/README.md#choose-the-next-check) · [Playback policy](../backend/src/handlers/call_helpers/turn_engine.py) · [Caller policy](../backend/src/handlers/call_helpers/caller_turn_engine.py)

For a live conversation from another client, use the authenticated browser WebSocket. It loads the workspace’s assistant and checks billing eligibility before opening the session. Embedding the whole cascade in another application would require implementing its internal `CascadeHost` contract, including conversation history, current speaker, tool authority and usage accounting. [WebSocket entry point](../backend/src/api/playground.py) · [Python QA client](../backend/tests/manual/_web_call.py) · [Session and host protocol](../backend/src/handlers/call_helpers/cascade.py)

## Changing the system

| When changing | Start with |
| --- | --- |
| Speech, playback or team handoffs | [Voice contracts](voice.md) · [Behavior matrix](../backend/tests/BEHAVIOUR_MATRIX.md) |
| Tools, uploaded knowledge or learning | [Actions and evidence](actions.md) |
| Identity, data ownership or jobs | [Platform contracts](platform.md) |
| Billing, phone numbers or payments | [Billing rules](../backend/BILLING.md) · [Money matrix](../backend/tests/MONEY_MATRIX.md) |
| Dashboard components or copy | [UI conventions](conventions.md) |
| Tests or provider choices | [QA procedure](quality.md) · [Provider observations](../backend/tests/manual/PROVIDER_FACTS.md) · [Prior decisions](decisions.md) |
