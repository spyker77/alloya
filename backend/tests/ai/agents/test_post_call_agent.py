import pytest
from pydantic import ValidationError

from src.ai.agents.post_call_agent import PostCallAnalysis
from src.enums.telephony import CallOutcomeEnum

JUDGED = {
    "summary": "Собеседник спросил цену педикюра, ассистент назвал её.",
    "sentiment": "neutral",
    "sentiment_score": 0.0,
    "outcome": "resolved",
    "outcome_summary": "Спрашивал про педикюр — получил цену",
    "confidence": 0.9,
}


def test_the_model_is_never_offered_the_outcome_that_reports_a_failed_analysis():
    offered = PostCallAnalysis.model_json_schema()["properties"]["outcome"]["enum"]

    assert set(offered) == {outcome.value for outcome in CallOutcomeEnum} - {CallOutcomeEnum.ANALYSIS_FAILED.value}
    with pytest.raises(ValidationError):
        PostCallAnalysis.model_validate({**JUDGED, "outcome": CallOutcomeEnum.ANALYSIS_FAILED.value})
