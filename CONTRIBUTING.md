# Contributing

You’re welcome to use, fork and adapt the published source under the [Apache License 2.0](LICENSE.md). This repository has issues disabled and accepts pull requests from repository collaborators only. For security reports, use the [private reporting channel](SECURITY.md).

Start with [AGENTS.md](AGENTS.md) for working rules and [architecture](docs/architecture.md) for the affected domain. Preserve other contributors' staged and unstaged work.

## Development setup

Run `make e2e-handoff` for an isolated team handoff on LiveKit with synthetic providers. For the interactive dashboard, follow the [dashboard setup](README.md#development-dashboard) to explore seeded calls locally. Live browser conversations need your own voice-provider credentials.

Run `make` at the repository root to list tasks. For a backend-only or frontend-only change, follow the [backend](backend/README.md#development) or [frontend](frontend/README.md#development) guide.

## Making and verifying changes

Use the [quality procedure](docs/quality.md#run--test--lint) as the single gate/cleanup reference. It covers root-based formatting, isolated tests, clean-checkout generation, retained failure evidence and risk-based live/UI checks.

For the full local code checks on a fresh checkout, have Docker running and install Make, uv and the Node version in `frontend/.nvmrc`. If you use nvm, run `nvm install "$(cat frontend/.nvmrc)"` from the root. Then install the frontend dependencies and run the gates:

```sh
make frontend-ci && make all
```

GitHub also checks the Helm manifests and runs security scans. Documentation-only changes skip CI. For those, follow the [documentation checks](docs/quality.md#run--test--lint). Slow E2E and paid model evaluations run locally when the affected behavior warrants them.

Use synthetic callers, documents and tool accounts for reproducible examples. Some developer notes cite private recordings and run logs under `backend/output/`. A fresh checkout includes the tests and checked-in fixtures. Keep customer transcripts, real numbers and provider credentials out of published examples.

Update the relevant scenario/obligation matrix before extending behavior tests. Keep contracts with their existing owners and cite code by symbol. Historical checkpoints explain earlier decisions; they do not clear the current tree.

## Pull requests from collaborators

For a review, include the following.

- What changed and why.
- Source identity, verification results and remaining limitations.
- Migration or deployment steps, if applicable.

Deployment and destructive provider operations require explicit authorization.
