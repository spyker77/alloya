import asyncio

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
    "requested_operations": [],
    "conclusions": [
        {
            "kind": "information",
            "caller_turn": 0,
            "caller_excerpt": "Сколько стоит педикюр?",
            "answer_turn": 1,
            "request_summary": "Клиент уточнил стоимость педикюра",
            "answer_summary": "Ассистент назвал цену — 2500 рублей",
        }
    ],
    "extracted_data": {},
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

    async with AsyncOpenAI(
        api_key="test-key",
        base_url="https://stub.invalid/v1",
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(respond)),
    ) as client:
        monkeypatch.setattr(yandex, "get_yandex_provider", lambda: OpenAIProvider(openai_client=client))
        with control_agent.override(model=yandex.build_yandex_agent_model(model)):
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


@pytest.mark.parametrize("peer_closed", [False, True], ids=["reuse", "peer-closed"])
async def test_retrieval_and_agents_reuse_idle_connections_and_reopen_closed_peers(monkeypatch, peer_closed):
    connections = []
    requests = []
    handlers = []

    async def respond(reader, writer):
        handlers.append(asyncio.current_task())
        connections.append(writer)
        try:
            while True:
                headers = await reader.readuntil(b"\r\n\r\n")
                length = next(
                    int(line.split(b":", 1)[1])
                    for line in headers.split(b"\r\n")
                    if line.lower().startswith(b"content-length:")
                )
                body = orjson.loads(await reader.readexactly(length))
                query = body.get("query") or body["messages"][-1]["content"]
                requests.append((query, body.get("model")))
                payload = orjson.dumps(
                    {
                        "object": "vector_store.search_results.page",
                        "data": [],
                        "has_more": False,
                        "search_query": [query],
                    }
                    if "query" in body
                    else tool_call_completion('{"finished":true}', None)
                )
                writer.write(
                    f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {len(payload)}\r\nConnection: keep-alive\r\n\r\n".encode()
                    + payload
                )
                await writer.drain()
                if peer_closed:
                    return
        except asyncio.IncompleteReadError:
            pass
        finally:
            writer.close()
            await writer.wait_closed()

    async with await asyncio.start_server(respond, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        monkeypatch.setattr(CONFIG, "YANDEX_BASE_URL", f"http://127.0.0.1:{port}/v1")
        try:
            async with yandex.get_yandex_vector_store_client.__wrapped__() as client:
                monkeypatch.setattr(yandex, "get_yandex_vector_store_client", lambda: client)
                assert client.max_retries == 0
                assert client.timeout == httpx2.Timeout(connect=5, read=30, write=30, pool=5)
                assert client.default_headers["x-data-logging-enabled"] == "false"
                result = await client.vector_stores.search(vector_store_id="vs-test", query="Сколько стоит?")
                assert result.search_query == ["Сколько стоит?"]
                await asyncio.sleep(6)
                async with yandex.get_yandex_provider.__wrapped__().client as agent_client:
                    assert agent_client.max_retries == 0
                    assert agent_client.timeout == client.timeout
                    assert agent_client.default_headers["x-data-logging-enabled"] == "false"
                    assert agent_client.default_headers["OpenAI-Project"] == CONFIG.YANDEX_FOLDER_ID
                    result = await agent_client.chat.completions.create(
                        model=yandex.yandex_model_uri("deepseek-v4.1-flash"),
                        messages=[{"role": "user", "content": "Спасибо, до свидания"}],
                    )
                    assert result.choices[0].message.tool_calls[0].function.arguments == '{"finished":true}'
            assert requests == [
                ("Сколько стоит?", None),
                ("Спасибо, до свидания", f"gpt://{CONFIG.YANDEX_FOLDER_ID}/deepseek-v4.1-flash"),
            ]
            assert len(connections) == (2 if peer_closed else 1)
        finally:
            await asyncio.gather(*handlers)


@pytest.mark.parametrize(
    ("usage", "output_tokens"),
    [
        ({"prompt_tokens": 1181, "completion_tokens": None, "total_tokens": 1238}, 57),
        ({"prompt_tokens": 1181, "completion_tokens": None, "total_tokens": None}, 0),
        ({"prompt_tokens": 1181, "completion_tokens": 57, "total_tokens": None}, 57),
    ],
    ids=["output-derivable", "unmeasured", "total-derivable"],
)
async def test_a_completion_whose_usage_omits_output_tokens_still_returns_its_decision(
    monkeypatch,
    usage,
    output_tokens,
):
    def respond(request):
        assert orjson.loads(request.content)["model"] == f"gpt://{CONFIG.YANDEX_FOLDER_ID}/deepseek-v4.1-flash"
        arguments = {"action": "end", "confidence": 0.95, "actions": [], "pending_actions": []}
        return httpx2.Response(200, json=tool_call_completion(orjson.dumps(arguments).decode(), usage))

    async with AsyncOpenAI(
        api_key="test-key",
        base_url="https://stub.invalid/v1",
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(respond)),
    ) as client:
        monkeypatch.setattr(yandex, "get_yandex_provider", lambda: OpenAIProvider(openai_client=client))
        with control_agent.override(model=yandex.build_yandex_agent_model("deepseek-v4.1-flash")):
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
    if output_tokens == 0:
        assert outcome.usage.unmeasured_requests == 1
    else:
        assert outcome.usage.unmeasured_requests == 0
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

    async with AsyncOpenAI(
        api_key="test-key",
        base_url="https://stub.invalid/v1",
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(respond)),
    ) as client:
        monkeypatch.setattr(yandex, "get_yandex_provider", lambda: OpenAIProvider(openai_client=client))
        with post_call_agent.override(model=yandex.build_yandex_agent_model("deepseek-v4.1-flash")):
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
        "Клиент уточнил стоимость педикюра. Ассистент назвал цену — 2500 рублей",
        SentimentEnum.NEUTRAL,
        CallOutcomeEnum.RESOLVED,
        "Клиент уточнил стоимость педикюра. Ассистент назвал цену — 2500 рублей",
    )
    assert len(requests) == 1
    assert orjson.loads(requests[0].content)["model"] == f"gpt://{CONFIG.YANDEX_FOLDER_ID}/deepseek-v4.1-flash"
    assert [point.model_dump() for point in result.mood_curve] == [{"caller_turn_index": 0, "score": 0.0}]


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
