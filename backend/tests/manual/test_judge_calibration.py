import httpx2

from tests.manual import _judge
from tests.manual import check_judge_calibration as calibration


async def test_calibration_prices_the_pinned_endpoint_without_discounting_other_models(monkeypatch):
    pinned = calibration.PINNED_MODEL
    candidate = "anthropic/claude-opus-5.5"
    seen = []

    def respond(request):
        seen.append(request.url.path)
        if request.url.path.endswith("/endpoints"):
            assert request.url.path == f"/api/v1/models/{pinned}/endpoints"
            return httpx2.Response(
                200,
                json={
                    "data": {
                        "endpoints": [
                            {"tag": "openai/flex", "pricing": {"prompt": "0.000001", "completion": "0.000005"}}
                        ]
                    }
                },
            )
        return httpx2.Response(
            200,
            json={
                "data": [
                    {
                        "id": model,
                        "pricing": {"prompt": "0.000002", "completion": "0.00001"},
                        "reasoning": {"supported_efforts": ["medium"]},
                    }
                    for model in (pinned, candidate)
                ]
            },
        )

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
    monkeypatch.setattr(calibration.httpx2, "AsyncClient", lambda **kwargs: client)
    monkeypatch.setattr(calibration, "PINNED_PROVIDER", "openai/flex")

    facts = await calibration.list_model_facts({pinned, candidate})

    assert facts[pinned].price == (1, 5)
    assert facts[pinned].supported_efforts == ("medium",)
    assert facts[candidate].price == (2, 10)
    assert seen == ["/api/v1/models", f"/api/v1/models/{pinned}/endpoints"]


async def test_calibration_does_not_send_candidate_models_to_the_pinned_provider(monkeypatch):
    observed = []

    async def run_case(case):
        observed.append((_judge.JUDGE_MODEL, _judge.JUDGE_PROVIDER))
        return []

    monkeypatch.setattr(calibration, "CASES", calibration.CASES[:1])
    monkeypatch.setattr(calibration, "run_case", run_case)
    monkeypatch.setattr(calibration, "PINNED_PROVIDER", "openai/flex")
    monkeypatch.setattr(_judge, "JUDGE_PROVIDER", "openai/flex")
    monkeypatch.setattr(_judge, "JUDGE_MODEL", _judge.JUDGE_MODEL)
    monkeypatch.setattr(_judge, "JUDGE_REASONING_EFFORT", _judge.JUDGE_REASONING_EFFORT)

    await calibration.run_trial("anthropic/claude-opus-5.5", "medium")
    await calibration.run_trial(calibration.PINNED_MODEL, "medium")

    assert observed == [("anthropic/claude-opus-5.5", None), (calibration.PINNED_MODEL, "openai/flex")]
