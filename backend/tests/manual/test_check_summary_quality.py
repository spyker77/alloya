from unittest.mock import AsyncMock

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
