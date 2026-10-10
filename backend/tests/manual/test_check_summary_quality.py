from unittest.mock import AsyncMock

from src.ai.agents.post_call_agent import post_call_agent
from tests.manual import check_summary_quality as diagnostic


async def test_summary_diagnostic_cannot_report_success_after_an_error_or_wrong_category(monkeypatch):
    case = diagnostic.SUMMARY_CASES[0]
    monkeypatch.setattr(diagnostic, "SUMMARY_CASES", [case])
    for outputs, expected in (
        ([RuntimeError("provider unavailable"), ("Результат", "analysis_failed")], 1),
        ([("Результат", case.expected_outcome)] * 2, 0),
    ):
        analyze = AsyncMock(side_effect=outputs)
        monkeypatch.setattr(diagnostic, "analyze_case", analyze)
        assert await diagnostic.main_async(2, [], 1) == expected
        assert analyze.await_count == 2


async def test_empty_caller_fixture_matches_production_metadata_fallback(monkeypatch, capsys):
    case = next(case for case in diagnostic.SUMMARY_CASES if case.name == "empty_transcript_assistant_offers_slots")
    agent_run = AsyncMock(side_effect=AssertionError("Empty caller speech must not invoke the analyst"))
    monkeypatch.setattr(post_call_agent, "run", agent_run)

    result = await diagnostic.main_async(1, [case.name], 1)

    agent_run.assert_not_awaited()
    report = capsys.readouterr().out
    assert "no_connection" in report
    assert result == 0
