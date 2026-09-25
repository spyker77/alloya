A production call left a replayable turn tape that shows an engine defect. The redacted tape is the fixture
`{fixture}`. The suite's `test_a_recorded_anomaly_reproduces_until_it_is_marked_fixed_and_never_returns` replays it
and currently finds: {anomalies}.

Draft the fix the way this repository requires. Read AGENTS.md first.

1. Reproduce: `make backend-test-warm PYTEST_ARGS="tests/handlers/call_helpers/test_turn_tape_replay.py::test_a_recorded_anomaly_reproduces_until_it_is_marked_fixed_and_never_returns[{name}]"`.
   `src/handlers/call_helpers/turn_tape.py:tape_anomalies` defines each anomaly; read the fixture's tape around the
   flagged moments.
2. Find the root cause in the engine (`src/handlers/call_helpers/`). Check docs/voice.md and docs/quality.md for a
   recorded decision first. If the behaviour is a documented design choice awaiting the founder, stop and write the
   report instead of changing it.
3. Write a focused test that fails on the current code for the right reason, then the smallest fix at the right depth.
   Prove the simulator agrees: `make simulate ARGS="--seeds 2000"` must not report the anomaly's kind as a violation.
4. Set the fixture's "status" to "fixed" so the suite guards against the anomaly returning. The replay is open-loop: the
   provider side is the recording, so a fix that changes what we send the provider (a new request, a different command)
   can never show on this tape. For such a fix, prove it closed-loop with the simulator seed or an e2e stack, delete the
   fixture, and say so in the report.
5. Run `make backend-fix`, `make backend-lint`, `make backend-test` and `make e2e-matrix`; iterate until all pass.
6. Do not commit or push. Write AUTOPILOT_REPORT.md at the repository root: the anomaly, the root cause with
   file:line references, the fix, the tests that prove it, and what you could not verify.

House rules: no code comments, public constants, no assert messages, no keyword-only `*` parameters.
