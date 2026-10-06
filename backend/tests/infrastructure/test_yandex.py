import httpx2
import orjson
import pytest
from openai import AsyncOpenAI
from pydantic_ai.providers.openai import OpenAIProvider

from src.ai.agents.post_call_agent import post_call_agent
from src.ai.call_analyst import analyze_post_call
from src.config import CONFIG
from src.enums.telephony import (
    CallOutcomeEnum,
    ControlAction,
    EndCallReasonEnum,
    SentimentEnum,
    SideActionEnum,
    SpeakerEnum,
)
from src.handlers.call_helpers.messages import MessageInput
from src.infrastructure import yandex
from tests.manual._control_baseline import control_agent, decide_action

ANALYSIS = {
    "conclusions": [
        {
            "kind": "information",
            "caller_turn": 0,
            "caller_excerpt": "Сколько стоит педикюр?",
            "answer_turn": 1,
        }
    ],
    "extracted_data": None,
    "mood_curve": [{"caller_turn_index": 0, "score": 0.0}],
    "outcome": "resolved",
    "sentiment": "neutral",
    "sentiment_score": 0.0,
}


def tool_call_completion(arguments: str, usage: dict | None) -> dict:
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "created": 0,
        "model": "test-model",
        "usage": usage,
        "choices": [
            {
                "index": 0,
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call-test",
                            "type": "function",
                            "function": {"name": "final_result", "arguments": arguments},
                        }
                    ],
                },
            }
        ],
    }


@pytest.mark.parametrize("malformed", [False, True], ids=["enum", "object-is-not-consent"])
@pytest.mark.parametrize("model", ["aliceai-llm-flash", "deepseek-v4.1-flash"])
async def test_yandex_wire_schema_retains_enum_constraints_and_strict_result_validation(monkeypatch, malformed, model):
    requests = []
    expected_uri = f"gpt://{CONFIG.YANDEX_FOLDER_ID}/{model}"
    pending = {"action": "schedule_callback"} if malformed else "schedule_callback"

    def respond(request):
        requests.append(orjson.loads(request.content))
        if requests[-1]["model"] != expected_uri:
            return httpx2.Response(404, json={"error": {"code": "model_not_found", "message": "Resource not found"}})
        arguments = {"action": "stay", "confidence": 1.0, "actions": [], "pending_actions": [pending]}
        return httpx2.Response(200, json=tool_call_completion(orjson.dumps(arguments).decode(), None))

    monkeypatch.delenv("AGENT_PROVIDER_OVERRIDE", raising=False)
    monkeypatch.setenv("AGENT_MODEL_OVERRIDE", model)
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
                False,
            )

    assert outcome.failed is malformed
    assert outcome.actions == []
    assert outcome.pending_actions == ([] if malformed else [SideActionEnum.SCHEDULE_CALLBACK])
    assert len(requests) == (2 if malformed else 1)
    for request in requests:
        assert request["model"] == expected_uri
        assert request["reasoning_effort"] == "none"
        schema = request["tools"][0]["function"]["parameters"]
        assert b'"$ref"' not in orjson.dumps(schema)
        for name in ("actions", "pending_actions"):
            items = schema["properties"][name]["items"]
            assert items["type"] == "string"
            assert items["enum"] == [action.value for action in SideActionEnum]
        assert schema["properties"]["confidence"]["minimum"] == 0
        assert schema["properties"]["confidence"]["maximum"] == 1


def test_every_yandex_model_client_asks_yandex_not_to_log_requests():
    clients = [yandex.get_yandex_provider().client, yandex.get_yandex_vector_store_client()]

    assert [client.default_headers.get("x-data-logging-enabled") for client in clients] == ["false", "false"]


@pytest.mark.parametrize(
    ("usage", "output_tokens"),
    [
        ({"prompt_tokens": 1181, "completion_tokens": None, "total_tokens": 1238}, 57),
        ({"prompt_tokens": 1181, "completion_tokens": None, "total_tokens": None}, 0),
    ],
    ids=["total-known", "total-missing"],
)
async def test_a_completion_whose_usage_omits_output_tokens_still_returns_its_decision(
    monkeypatch,
    usage,
    output_tokens,
):
    def respond(request):
        arguments = {"action": "end", "confidence": 0.95, "actions": [], "pending_actions": []}
        return httpx2.Response(200, json=tool_call_completion(orjson.dumps(arguments).decode(), usage))

    monkeypatch.delenv("AGENT_PROVIDER_OVERRIDE", raising=False)
    async with AsyncOpenAI(
        api_key="test-key",
        base_url="https://stub.invalid/v1",
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(respond)),
    ) as client:
        monkeypatch.setattr(yandex, "get_yandex_provider", lambda: OpenAIProvider(openai_client=client))
        with control_agent.override(model=yandex.build_default_agent_model()):
            outcome = await decide_action(
                [MessageInput(speaker=SpeakerEnum.CALLER, content="Спасибо, до свидания!")],
                [],
                "Ассистент",
                "информация об услугах",
                False,
                {},
                False,
            )

    assert outcome.failed is False
    assert outcome.action is ControlAction.END
    assert (outcome.usage.input_tokens, outcome.usage.output_tokens) == (1181, output_tokens)


@pytest.mark.parametrize("envelope", ["properties", "parameters", "arguments"])
async def test_a_post_call_analysis_the_provider_wraps_in_a_schema_envelope_still_reaches_the_call(
    monkeypatch,
    envelope,
):
    requests = []

    def respond(request):
        requests.append(request)
        return httpx2.Response(200, json=tool_call_completion(orjson.dumps({envelope: ANALYSIS}).decode(), None))

    monkeypatch.delenv("AGENT_PROVIDER_OVERRIDE", raising=False)
    async with AsyncOpenAI(
        api_key="test-key",
        base_url="https://stub.invalid/v1",
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(respond)),
    ) as client:
        monkeypatch.setattr(yandex, "get_yandex_provider", lambda: OpenAIProvider(openai_client=client))
        with post_call_agent.override(model=yandex.build_default_agent_model()):
            result = await analyze_post_call(
                [
                    MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Здравствуйте!"),
                    MessageInput(speaker=SpeakerEnum.CALLER, content="Сколько стоит педикюр?"),
                    MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Педикюр стоит 2500 рублей."),
                ],
                EndCallReasonEnum.USER_HANGUP,
                "",
                {},
            )

    assert (result.summary, result.sentiment, result.outcome, result.outcome_summary) == (
        'Собеседник: "Сколько стоит педикюр?". Ассистент ответил: "Педикюр стоит 2500 рублей."',
        SentimentEnum.NEUTRAL,
        CallOutcomeEnum.RESOLVED,
        'Собеседник: "Сколько стоит педикюр?". Ассистент ответил: "Педикюр стоит 2500 рублей."',
    )
    assert len(requests) == 1


ENVELOPE_SCHEMA = {
    "type": "object",
    "properties": {"parameters": {"type": "object"}, "summary": {"type": "string"}, "confidence": {"type": "number"}},
}


@pytest.mark.parametrize(
    ("arguments", "schema", "expected"),
    [
        ('{"properties": {"summary": "итог", "confidence": 1}}', ENVELOPE_SCHEMA, '{"summary":"итог","confidence":1}'),
        ('{"parameters": {"summary": "итог"}}', ENVELOPE_SCHEMA, '{"parameters": {"summary": "итог"}}'),
        (
            '{"properties": {"summary": "итог", "mood": 1}}',
            ENVELOPE_SCHEMA,
            '{"properties": {"summary": "итог", "mood": 1}}',
        ),
        (
            '{"properties": {"summary": "итог"}, "confidence": 1}',
            ENVELOPE_SCHEMA,
            '{"properties": {"summary": "итог"}, "confidence": 1}',
        ),
        ('{"properties": "итог"}', ENVELOPE_SCHEMA, '{"properties": "итог"}'),
        ('[{"summary": "итог"}]', ENVELOPE_SCHEMA, '[{"summary": "итог"}]'),
        ('{"properties": {"summary"', ENVELOPE_SCHEMA, '{"properties": {"summary"'),
        ('{"config": {"summary": "итог"}}', {"type": "object"}, '{"config": {"summary": "итог"}}'),
    ],
    ids=[
        "envelope-around-own-arguments",
        "declared-key",
        "foreign-key-inside",
        "several-keys",
        "not-an-object-inside",
        "not-an-object",
        "not-json",
        "free-form-schema",
    ],
)
def test_only_a_lone_undeclared_key_wrapping_the_tools_own_arguments_is_unwrapped(arguments, schema, expected):
    assert yandex.unwrapped_arguments(arguments, schema) == expected
