# Alloya

аллоя is a Russian-language voice AI platform for inbound and outbound business calls. A workshop can forward calls from its usual number to assistants who quote repairs, check orders and arrange callbacks. Staff can listen live and give the assistant a private hint.

I’m [Evgeni Sautin](https://www.linkedin.com/in/evgeni-sautin/), co-founder and CTO. I designed and built the voice engine, telephony, dashboard and billing. We bootstrapped the business, and I ran the service in production on Russian infrastructure.

## Hear a workshop call

[Live call in Russian (2:12)](docs/audio/workshop-call.mp3?raw=true) · [English dub (2:16)](docs/audio/workshop-team-english-dub.mp3?raw=true)

In this browser test, three assistants speak to a simulated caller. At 0:28 Denis takes over pricing. At 0:46 he revises the quote from 2,400 ₽ to 3,600 ₽ when the caller adds a third car. The Russian recording preserves the pauses. ElevenLabs voiced the English translation afterward. [Solo comparison, transcripts and action receipts](docs/audio/workshop-call.md)

[Quick start](#quick-start) · [Design decisions](#design-decisions) · [Connect a phone number](#connect-a-phone-number) · [Voice QA](#voice-qa) · [Production releases](#production-releases)

## Inside a call

For order 45821, the assistant says delivery is expected on Friday. The journal keeps that date alongside the transcript and a turn-by-turn estimate of the caller’s mood. Staff can also see the call’s median response time and billed amount. The screenshots use seeded data and the player uses sample audio.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/seeded-call-conversation-dark.webp">
  <img src="docs/images/seeded-call-conversation-light.webp" width="370" alt="Russian transcript. The caller gives order number 45821 and the assistant says delivery is expected Friday.">
</picture>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/seeded-call-review-dark.webp">
  <img src="docs/images/seeded-call-review-light.webp" width="370" alt="The same call’s journal summary retains Friday as the expected delivery date. Below it are the caller mood curve and recording controls.">
</picture>

## Design decisions

### Why use a cascade for calls that can take action?

Our early speech-to-speech integration sometimes read document search arguments aloud. With a cascade, the application chooses which words reach synthesis and which tool requests can run. In 24 matched browser and internal SIP calls, our archived Yandex Realtime Max integration delivered the full price sooner (median advantage of 0.54 s and 0.79 s respectively). When the caller corrected a callback time and confirmed it, the cascade passed all four booking checks. Max passed none. [Measurements and booking evidence](docs/architecture.md#why-a-voice-cascade)

### How does the phone assistant avoid interrupting itself?

On a phone line, the assistant can hear its own voice coming back. We trained a small model that compares incoming audio with outgoing playback. Used alone, it mistook continuous noise for a caller. Pairing it with a speech detector raised complete, grounded answers from 7 to 17 on the same 18 questions. The speech detector alone also reached 17/18, but brought back echo loops in SIP calls. [Training and validation](backend/tests/manual/caller_presence/README.md) · [Playback evidence](docs/voice.md#turn-taking-and-echo)

### Why ship the dashboard and API together?

An outbound SIP trunk used to have an inbound assistant field. Removing it changed the FastAPI request, the Svelte form that sent it, the OpenAPI schema and the tests in one commit. CI catches a stale schema before release. One tag pins both application images to the reviewed revision. The SIP server has its own rollout on a public VM because our Kubernetes load balancer cannot accept carrier UDP traffic. [The cross-stack change](https://github.com/spyker77/alloya/commit/efe470cff329571c5be4b6675e2ccce9dd155154) · [Media deployment](deploy/livekit/README.md)

## Connect a phone number

- **Answer calls to an existing number.** Rent a receiving number in аллоя and assign it to an assistant. At your carrier, forward unanswered calls or all incoming calls to that number. Customers keep dialing your published number.
- **Call customers from your business number.** Connect your carrier’s outbound SIP trunk using a caller ID it authorizes. You can place individual calls, return requested callbacks or run a scheduled campaign. This works independently of inbound forwarding.
- **Start with a new number.** Rent an Exolve number through аллоя for both incoming and outgoing calls.

Incoming calls to rented numbers and forwarding receivers share one Exolve trunk. The self-hosted LiveKit SIP server opens a room for each call. The backend uses the destination number to select the workspace and assistant. [Carrier setup](deploy/livekit/README.md#connecting-customer-carriers) · [Inbound call handling](backend/src/api/webhook.py)

## What the platform does

- **Knowledge.** A business uploads price lists and policies for its assistants to consult during calls. [How a price and its conditions reach the caller](docs/architecture.md#how-a-price-list-becomes-a-spoken-answer)
- **Teams and tools.** Each specialist has a voice, instructions and access to selected connections. In the workshop recording, Vera looks up order 42 through the test CRM before telling the caller it is ready. Businesses can connect their own MCP servers. Built-in CRM connectors are still in development. [Tool permissions and receipts](docs/actions.md#execution-authority-and-outcomes)
- **Review and self-learning.** The journal records whether the caller’s request was resolved. With learning enabled, post-call review can revise an assistant’s instructions. The owner can inspect and undo each revision. Webhooks deliver call events to connected systems. [Learning and evidence](docs/actions.md#learning-and-evidence)

External agents use a workspace key at `/mcp`. A viewer key can read the journal. Placing a call requires at least the member role. In the dashboard, experimental WebMCP tools let a browser agent edit the new-assistant draft before the user saves it. [Hosted MCP](frontend/README.md#hosted-mcp-workflows) · [WebMCP setup](frontend/README.md#browser-assisted-setup)

## Tech stack

One backend instance handles a conversation from pickup to hangup. Both the browser and telephone paths use the same turn-taking and playback code. [Run the playback engine with Python 3.14](docs/architecture.md#using-the-voice-core)

```mermaid
---
config:
  flowchart:
    nodeSpacing: 24
    rankSpacing: 30
    padding: 10
---
flowchart TD
    accTitle: Where an аллоя call runs
    accDescr: Browser and telephone audio reach the same backend. The backend calls speech and model providers, saves the call journal in PostgreSQL and queues background work through Valkey.
    phone["Phone call<br/>via LiveKit SIP"] <-->|Private bridge| app["FastAPI backend"]
    browser["Browser call"] <-->|WebSocket| app
    app <--> providers["Speech and<br/>model APIs"]
    app -->|Call journal| db["PostgreSQL"]
    app -->|Valkey queue| worker["Taskiq workers"]
    worker -->|Learning updates| db
```

| System | Implementation |
| --- | --- |
| [Dashboard and website](frontend/src/routes) | SvelteKit prerenders the marketing site and runs the dashboard in the browser. Both share Svelte components and Tailwind CSS. FastAPI’s OpenAPI schema supplies the TypeScript client. |
| [Voice engine](backend/src/handlers/call_helpers/cascade.py) | SpeechKit recognition, DeepSeek generation and LiveTTS synthesis. On SIP, a local ONNX classifier compares incoming sound with playback. |
| [Application and data](backend/src/services) | PostgreSQL and async SQLAlchemy for calls, workspaces and [billing](docs/architecture.md#why-calls-and-billing-share-a-database). Taskiq and Valkey for jobs, S3-compatible storage for recordings and uploads, Yandex AI Studio vector stores for document search. |
| [Actions](backend/src/handlers/call_helpers/tool_dispatch.py) and [analysis](backend/src/ai/agents) | Scoped MCP tools during calls. PydanticAI for structured post-call review. |

## Voice QA

- **Reproduce a timing failure.** A trace records speech detection, provider events and playback on one clock. A redacted trace becomes a regression fixture only if it reproduces the same decisions and the failure. One checked-in browser replay matches all three caller-turn decisions within one 20 ms frame each. [Fixture builder](backend/tests/manual/tape_to_fixture.py) · [Executable replay](backend/tests/handlers/call_helpers/test_turn_tape_replay.py)
- **Verify what reached the caller.** We followed “parts cost extra” from a workshop’s uploaded price list into the audio received on browser and internal SIP calls. For callbacks we check the simulated receipt in the browser or the booking in the SIP test database. Other live journeys use an interactive Gemini Live caller. Carrier delivery needs its own test. [Price-list replay](docs/architecture.md#how-a-price-list-becomes-a-spoken-answer) · [Benchmark results and limits](docs/architecture.md#call-measurements) · [Live caller harness](backend/tests/manual/HARNESSES.md#gemini-caller-observations)

## Quick start

With Make and Docker running, check `docker compose version` and run this from the repository root. The first build downloads images, Python packages and pinned speech models.

```sh
make e2e-handoff
```

The test dials through a local LiveKit SIP loopback. A simulated caller asks for technical support and goes quiet after the handoff. The test checks the specialist’s instructions and saved check-in. Look for `e2e-handoff PASSED`. The speech and model providers are simulated, so you can run it without an account, provider keys or a phone number. [Handoff test](backend/tests/e2e/test_inbound_handoff.py)

## Development dashboard

From the repository root, run the following with Python 3, Make and Docker Compose. The [development stack](compose.yml) needs local ports `80`, `5432`, `6379`, `8000`, `9000` and `9001`.

```sh
python3 backend/scripts/init_local_env.py
docker compose up -d --build --wait
make seed
```

The first command creates a private `.env` with fresh app keys from the [local template](.env.example). Repeat runs keep your existing configuration. Browsing the seeded dashboard needs no provider account.

Sign in to the [local dashboard](http://localhost/dashboard) with `demo@alloya.ru` / `DemoPass0+`. Under **Звонки**, search for `45821` to open the delivery conversation shown above. Select the assistant’s name to inspect the profile used for that call. The seeded recordings use a sample audio loop. **Команды** shows how specialists are grouped, and **Знания** contains four example documents.

Seeding preserves an existing password. The bootstrap password is public. Rotate it before exposing a hosted installation. Sign in to the [local storage console](http://localhost:9001) with `STORAGE_ACCESS_KEY` and `STORAGE_SECRET_KEY` from your local `.env`.

To follow backend logs while using the dashboard, run this in a second terminal. Ctrl-C stops the log view.

```sh
make logs
```

When finished, stop the stack and keep the seeded data for next time.

```sh
make down
```

For a page preview on a phone on trusted Wi-Fi, set `LOCAL_WEB_BIND` in `.env` to your computer’s LAN IPv4 address, run `docker compose up -d caddy` and open that address on the phone over HTTP. The default is loopback. Microphone and push testing on another device require trusted HTTPS.

### Talk to an assistant

For a live browser call with document search, remove `SELECTEL_BASE_URL` and `KNOWLEDGE_BACKEND` from your local `.env`, supply your own `SELECTEL_API_KEY`, `YANDEX_API_KEY` and `YANDEX_FOLDER_ID`, and run `make up-d` to apply them. Open an assistant under **Ассистенты**, choose **Поговорить**, then **Браузер** in the **Пробный разговор** card. Start the conversation and allow microphone access. To answer from your own documents, upload them in **Знания** and attach them to the assistant.

A browser call streams microphone audio over an authenticated WebSocket and incurs provider usage. Callbacks are simulated and destructive tool writes are blocked, but permitted creates can make real records in connected systems. **Телефон** places a real outbound call. The public website’s **Позвонить ИИ** opens the visitor’s dialer for an inbound demo. [Public phone demo](frontend/README.md#public-phone-demo)

## Production releases

Code changes run backend and frontend tests, OpenAPI checks, Helm lint and Trivy scans in GitHub Actions. Changes to caller behavior also get risk-based voice replays with real providers. [CI workflow](.github/workflows/ci.yml) · [Release checks](docs/quality.md#definition-of-done--the-qa-procedure)

To deploy a CI-passed commit from `main`, replace `v1.2.3` in both places with the next release tag.

```bash
git tag v1.2.3 && git push origin v1.2.3
```

The tag builds both images and deploys them with Helm to Timeweb Managed Kubernetes. Terminating backends drain active calls. CI checks readiness and public health. The LiveKit media VM has its own upgrade procedure. [Release and rollback](helm/README.md#rolling-back) · [Media edge](deploy/livekit/README.md) · [Observability](observability/README.md)

## For contributors

- **Run the checks.** `make all` covers the local code gates. With [uv](https://docs.astral.sh/uv/) installed, `make simulate ARGS="--seeds 10 --legs web,telephony"` exercises the turn engine offline after dependencies are installed. On macOS the native audio dependency requires Xcode Command Line Tools. [Contributing](CONTRIBUTING.md) · [Call tests and their boundaries](backend/tests/e2e/README.md)
- **Explore the interfaces.** [Local OpenAPI reference](http://localhost/docs) · [Backend guide](backend/README.md) · [Dashboard journeys](frontend/README.md#adaptive-layout-qa) · [Workspace identity and roles](docs/platform.md#identity-and-consent)
- **Handle customer data.** The Russian deployment keeps production caller audio and personal data in Russia. The compliance guide covers access, retention and erasure. [Data handling](COMPLIANCE.md)

Issues are closed and pull requests are limited to collaborators. Report vulnerabilities privately through the [security policy](SECURITY.md).

## License

Copyright 2026 Evgeni Sautin. The original аллоя source code and technical documentation are available under the [Apache License 2.0](LICENSE.md). This grant covers those original works in the published Git history. Third-party components retain their own licenses. Model weights, recordings, brand artwork and commercial presentations are outside this grant.
