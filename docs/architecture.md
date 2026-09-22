# Architecture reference

The compact working guide is [AGENTS.md](../AGENTS.md). Start with the affected topic below, then read the complete relevant sections and any cross-boundary contracts. Do not preload every reference or the checkpoint archive.

## Architecture you must not break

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
