from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tests.manual import probe_mcp_team as probe
from tests.manual._caller_bridge import BridgeRun


@pytest.mark.parametrize("outcome", [None, "read", "accepted", "declined", "unknown", "blocked"])
@pytest.mark.parametrize("same_owner", [True, False])
async def test_mcp_probe_requires_a_successful_scoped_receipt(monkeypatch, tmp_path, outcome, same_owner):
    run = BridgeRun(termination={"type": "server_end"})
    run.conv.tools = ["mcp_server_search"]
    run.conv.dialogue = "assistant: Метод crm.deal.add создаёт сделку"
    if outcome is not None:
        run.events.append(
            {
                "type": "tool_call",
                "action_outcome": {
                    "tool_name": "mcp_server_search",
                    "assistant_id": "specialist" if same_owner else "coordinator",
                    "outcome": outcome,
                },
            }
        )
    monkeypatch.setattr(probe, "_call", AsyncMock(return_value=run))
    judge = AsyncMock(return_value=SimpleNamespace(passed=True))
    monkeypatch.setattr(probe, "judge_goal", judge)
    monkeypatch.setattr(probe, "sources_unchanged", lambda sources: True)

    checks = await probe._probe_single(
        {},
        "specialist",
        "mcp_server_search",
        "Спроси про создание сделки",
        probe.BITRIX_GOAL,
        "case",
        tmp_path,
        {},
    )

    successful = same_owner and outcome in {"read", "accepted"}
    assert all(checks.values()) is successful
    assert judge.await_count == int(successful)
    if successful:
        judge.assert_awaited_once_with(probe.BITRIX_GOAL, run.conv.dialogue)
    assert (tmp_path / "case" / "run.json").exists()
