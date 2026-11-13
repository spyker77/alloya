import httpx2

from tests.manual import _judge
from tests.manual import check_judge_calibration as calibration


async def test_calibration_uses_catalog_rates_for_each_selected_model(monkeypatch):
    candidate = "other/model"
    reference = _judge.JUDGE_MODEL

    def respond(request):
        assert request.url.path == "/api/v1/models"
        return httpx2.Response(
            200,
            json={
                "data": [
                    {
                        "id": model,
                        "pricing": {"prompt": price, "completion": "0.00001"},
                        "reasoning": {"supported_efforts": ["medium"]},
                    }
                    for model, price in [(reference, "0.000002"), (candidate, "0.000001")]
                ]
            },
        )

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
    monkeypatch.setattr(calibration.httpx2, "AsyncClient", lambda **kwargs: client)

    facts = await calibration.list_model_facts({reference, candidate})
    assert facts[reference].price == (2, 10)
    assert facts[reference].supported_efforts == ("medium",)
    assert facts[candidate].price == (1, 10)


async def test_explicit_comparison_restores_the_shared_judge(monkeypatch):
    monkeypatch.delenv("JUDGE_ONLY", raising=False)
    monkeypatch.delenv("JUDGE_EFFORTS", raising=False)
    assert calibration.selected_models() == [_judge.JUDGE_MODEL]
    monkeypatch.setenv("JUDGE_ONLY", "other/model, google/gemini-4-carbon, other/model")
    assert calibration.selected_models() == ["other/model", _judge.JUDGE_MODEL]
    assert calibration.requested_efforts() == ["medium"]
    observed = []

    async def run_case(case):
        observed.append((_judge.JUDGE_MODEL, _judge.JUDGE_REASONING_EFFORT))
        return []

    monkeypatch.setattr(calibration, "CASES", calibration.CASES[:1])
    monkeypatch.setattr(calibration, "run_case", run_case)
    await calibration.run_trial("other/model", "low")
    assert observed == [("other/model", "low")]
    assert _judge.JUDGE_MODEL == "google/gemini-4-carbon"
    assert _judge.JUDGE_REASONING_EFFORT == "medium"


async def test_receiver_calibration_rejects_wrong_verdicts_and_missing_usage(monkeypatch):
    async def assess_answer(question, knowledge, evaluation, history):
        complete = len(evaluation["words"]) == 5
        return {
            "status": calibration.AssessmentStatusEnum.ASSESSED,
            "verdict": {
                "heard_complete": complete,
                "heard_faithful": complete,
                "history_faithful": True,
                "start_word": 1 if complete else None,
                "end_word": 4 if complete else None,
            },
            "usage_known": False,
        }

    monkeypatch.setattr(calibration, "assess_answer", assess_answer)
    monkeypatch.setattr(calibration, "CASES", calibration.RECEIVER_CASES)
    trial = await calibration.run_trial(_judge.JUDGE_MODEL, "medium")
    assert trial.errors == 0
    assert trial.total == 2
    assert trial.matched == 0
    assert calibration.verdict_cost_usd(trial, (2, 10)) is None
