import orjson
import pytest
from httpx import ASGITransport, AsyncClient
from tests.e2e.fake_classifier import ClassifierShape, build_app

OUTPUT_TOOL_CALL = {
    "tools": [
        {
            "type": "function",
            "function": {
                "name": "final_result",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {"type": "string"},
                        "target_index": {"type": "integer"},
                        "confidence": {"type": "number"},
                        "reason": {"type": "string"},
                    },
                },
            },
        }
    ]
}


def test_shape_parsing_merges_env_defaults_and_rejects_unknown_fields(monkeypatch):
    monkeypatch.setenv("FAKE_CLASSIFIER_ACTION", "stay")
    shape = ClassifierShape.parse({"action": "escalate", "target_sequence": ["1", 0]})
    assert shape.action == "escalate"
    assert shape.target_sequence == (1, 0)
    assert shape.confidence == pytest.approx(0.95)
    with pytest.raises(ValueError):
        ClassifierShape.parse({"mood": "sunny"})


async def _decide(client: AsyncClient) -> dict:
    resp = await client.post("/v1/chat/completions", json=OUTPUT_TOOL_CALL)
    assert resp.status_code == 200
    return orjson.loads(resp.json()["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"])


async def test_the_control_endpoint_reshapes_decisions_and_resets_the_sequence(monkeypatch):
    monkeypatch.delenv("FAKE_CLASSIFIER_TARGET_SEQUENCE", raising=False)
    transport = ASGITransport(app=build_app(action="route", target_sequence=[1, 0]))
    async with AsyncClient(transport=transport, base_url="http://fake") as client:
        assert (await _decide(client))["target_index"] == 1
        assert (await _decide(client))["target_index"] == 0
        applied = await client.post("/shape", json={"action": "escalate", "target_sequence": [2, 3]})
        assert applied.status_code == 200
        assert applied.json() == {
            "shape": {
                "action": "escalate",
                "target_index": 0,
                "confidence": 0.95,
                "actions": [],
                "pending_actions": [],
                "target_sequence": [2, 3],
            },
            "consumed": 0,
        }
        decision = await _decide(client)
        assert (decision["action"], decision["target_index"]) == ("escalate", 2)
        rejected = await client.post("/shape", json={"weather": "rain"})
        assert rejected.status_code == 400
        assert (await client.get("/shape")).json()["consumed"] == 1
