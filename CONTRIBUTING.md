# Contributing

Start with [AGENTS.md](AGENTS.md) for working rules and [architecture](docs/architecture.md) for the affected domain. Preserve other contributors' staged and unstaged work.

## Development setup

Run `make e2e-telephony` to exercise an isolated telephone call with fake providers and the tracked test configuration. For the interactive dashboard, follow the [development quick start](README.md#quick-start) to configure provider credentials, start the stack and seed local data.

Run `make` for available commands. Follow the [backend](backend/README.md) and [frontend](frontend/README.md) setup guides for their prerequisites.

## Making and verifying changes

Use the [quality procedure](docs/quality.md#run--test--lint) as the single gate/cleanup reference. It covers root-based formatting, isolated tests, clean-checkout generation, retained failure evidence and risk-based live/UI checks.

`make all` runs the local lint, test and frontend-build gates. GitHub also checks Helm/security; it is not exact CI parity or a fixed-duration promise. Slow E2E and paid/model evaluations remain local and risk-based, not CI gates.

Update the relevant scenario/obligation matrix before extending behavior tests. Keep contracts with their existing owners and cite code by symbol. Historical checkpoints explain earlier decisions; they do not clear the current tree.

## Submitting changes

Include:

- What changed and why.
- Source identity, verification results and remaining limitations.
- Migration or deployment steps, if applicable.

Deployment and destructive provider operations require explicit authorization.
