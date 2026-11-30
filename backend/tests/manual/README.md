# Manual voice checks

## Run a first voice check

From the repository root with Make and Docker Compose available:

```sh
make e2e-handoff
```

A synthetic caller asks for a specialist and then goes quiet. The test observes the specialist’s name in the saved conversation, checks the instructions sent to the generator and waits for the specialist’s check-in. Look for `e2e-handoff PASSED`. On failure Make prints the retained log path. The first build downloads dependencies and models. The target creates and tears down its own local stack. You can leave the dashboard closed and the root `.env` absent. [Test assertions](../e2e/test_inbound_handoff.py) · [Docker suites](../e2e/README.md)

## Choose the next check

| Question | Run from the repository root | What you can conclude |
| --- | --- | --- |
| Can I reproduce turn ordering without running services? | [Run the seeded simulator](#reproduce-a-simulated-failure). | The same caller seed exercises both native handlers with simulated I/O and a virtual clock. |
| Which behavior could my change break? | Find the ID in the [scenario catalogue](../BEHAVIOUR_MATRIX.md#scenario-catalogue), then follow its tests and [cross-boundary journeys](../BEHAVIOUR_MATRIX.md#cross-boundary-journeys). | Each row names the expected outcome, a credible failure and the existing check or coverage gap. |
| Does a caller hear the right answer with live providers? | Set up the isolated development environment and credentials, then use [Vitals](HARNESSES.md#vitals) or a [scenario-specific harness](HARNESSES.md#harnesses). | These checks spend provider credits. Use synthetic callers and inspect received audio and action receipts. Carrier delivery needs a separate controlled line. |
| Can I study an earlier failure? | [Replay a retained run](HARNESSES.md#reviewing-retained-evidence-offline) if you have its artifacts. | Checked-in tests work from a fresh checkout. Private runs under `backend/output/` require the original files. |

The [voice architecture](../../../docs/architecture.md#using-the-voice-core) identifies the turn engines, production handlers and dependencies. Use the [quality procedure](../../../docs/quality.md#diagnosis-before-live-qualification) to choose release checks. [Past harness experiments](../../../docs/history/voice-harness-experiments.md) retain rejected scorers, budgets and provider-specific observations.

## Reproduce a simulated failure

From the repository root with [uv](https://docs.astral.sh/uv/) installed, replay seed 17 on both legs. On macOS the native audio dependency also needs Xcode Command Line Tools.

```sh
make simulate ARGS="--seeds 1 --start 17 --legs web,telephony --workers 1"
```

Expect two simulated calls and `every invariant held`. When a larger run fails, use the leg and seed printed on its `VIOLATION` line. For example, for `telephony:42` run:

```sh
make simulate ARGS="--seeds 1 --start 42 --legs telephony --workers 1"
```

Each run prints its own directory under `backend/output/simulation/`. A failing call writes its event tape there. [Simulator and invariants](HARNESSES.md#seeded-simulation)

## Harnesses

To list team conversations without starting the stack or calling providers, run from the repository root with uv installed:

```sh
python3 backend/scripts/init_local_env.py
make manual M=check_conversations ARGS="--set team --list"
```

For live runs, use an isolated [seeded dashboard](../../../README.md#development-dashboard), [enable the live providers](../../../README.md#talk-to-an-assistant) and configure any additional credentials required by the [harness you choose](HARNESSES.md#harnesses).

| What you are changing | Where to look |
| --- | --- |
| Endpointing, interruption or playback | [Caller and playback instrumentation](HARNESSES.md#caller-and-playback-instrumentation) · [Noise bank](noise_bank/README.md) |
| Answering from documents, prices or corrections | [Native handler checks](HARNESSES.md#speechkit-and-native-handler-checks) · [Demo knowledge](HARNESSES.md#demo-knowledge-qa) |
| Specialist routing, permissions or bookings | [Team conversations](HARNESSES.md#existing-conversation-bank) · [External action outcomes](HARNESSES.md#flat-tool-outcomes-qa-only) · [Callback Vitals](HARNESSES.md#vitals) |
| Independent caller or scoring behavior | [Gemini caller](HARNESSES.md#gemini-caller-observations) · [Russian listening comparisons](HARNESSES.md#native-russian-listening-comparisons) |

Ordinary pytest collects the harness self-tests with fake providers and uses the isolated backend test services. Live checks run explicitly outside CI. Keep new measurements in the run’s output directory. Update the [behavior matrix](../BEHAVIOUR_MATRIX.md#navigation) when the contract or its coverage changes.
