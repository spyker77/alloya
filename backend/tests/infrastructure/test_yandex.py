import httpx2
import orjson
import pytest
from openai import AsyncOpenAI
from pydantic_ai.providers.openai import OpenAIProvider

from src.ai.agents.control_agent import SideActionEnum, control_agent
from src.ai.control import decide_action
from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers.messages import MessageInput
from src.infrastructure import yandex


@pytest.mark.parametrize("malformed", [False, True], ids=["enum", "object-is-not-consent"])
async def test_yandex_wire_schema_retains_enum_constraints_and_strict_result_validation(monkeypatch, malformed):
    requests = []
    pending = {"action": "schedule_callback"} if malformed else "schedule_callback"

    def respond(request):
        requests.append(orjson.loads(request.content))
        return httpx2.Response(
            200,
            json={
                "id": "chatcmpl-control-schema",
                "object": "chat.completion",
                "created": 0,
                "model": "test-model",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call-control-schema",
                                    "type": "function",
                                    "function": {
                                        "name": "final_result",
                                        "arguments": orjson.dumps(
                                            {
                                                "action": "stay",
                                                "confidence": 1.0,
                                                "actions": [],
                                                "pending_actions": [pending],
                                            }
                                        ).decode(),
                                    },
                                }
                            ],
                        },
                    }
                ],
            },
        )

    monkeypatch.delenv("AGENT_PROVIDER_OVERRIDE", raising=False)
    async with AsyncOpenAI(
        api_key="test-key",
        base_url="https://stub.invalid/v1",
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(respond)),
    ) as client:
        monkeypatch.setattr(yandex, "get_yandex_provider", lambda: OpenAIProvider(openai_client=client))
        with control_agent.override(model=yandex.build_default_agent_model()):
            outcome = await decide_action(
                [MessageInput(speaker=SpeakerEnum.CALLER, content="Можно перезвонить завтра в три?")],
                [],
                "Ассистент",
                "информация об услугах",
                False,
                {},
            )

    assert outcome.failed is malformed
    assert outcome.actions == []
    assert outcome.pending_actions == ([] if malformed else [SideActionEnum.SCHEDULE_CALLBACK])
    assert len(requests) == (2 if malformed else 1)
    for request in requests:
        schema = request["tools"][0]["function"]["parameters"]
        assert b'"$ref"' not in orjson.dumps(schema)
        for name in ("actions", "pending_actions"):
            items = schema["properties"][name]["items"]
            assert items["type"] == "string"
            assert items["enum"] == [action.value for action in SideActionEnum]
        assert schema["properties"]["confidence"]["minimum"] == 0
        assert schema["properties"]["confidence"]["maximum"] == 1
