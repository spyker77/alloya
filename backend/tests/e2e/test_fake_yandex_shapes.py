import orjson
import pytest
from httpx import ASGITransport, AsyncClient
from openai import AsyncOpenAI

from tests.e2e.fake_yandex import (
    ANSWER,
    DEFAULT_CALLER_SCRIPT,
    FakeYandex,
    SessionShape,
    build_app,
    chat_completion,
)

NATIVE_REQUEST = {
    "model": "fake",
    "messages": [{"role": "user", "content": DEFAULT_CALLER_SCRIPT}],
    "tools": [{"type": "function", "function": {"name": "conversation_turn", "parameters": {"type": "object"}}}],
}


def test_shape_rejects_obsolete_max_protocol_options_and_unbounded_input():
    assert SessionShape.parse({}) == SessionShape()
    assert SessionShape.parse({"fault": "empty_completion", "fault_count": "2"}).fault_count == 2
    for shape in (
        {"native_search": "narrated"},
        {"implicit_commit": True},
        {"cumulative": True},
        {"wordless": "reissue"},
        {"fault": "ws_drop"},
        {"audio_ms": 60001},
        {"fault_count": 0},
    ):
        with pytest.raises(ValueError):
            SessionShape.parse(shape)


async def test_the_native_chat_completion_is_readable_by_the_real_sdk():
    fake = FakeYandex()
    fake.transcripts.append({"caller": True, "text": DEFAULT_CALLER_SCRIPT, "item_id": "stt_caller"})
    async with (
        AsyncClient(transport=ASGITransport(app=build_app(fake)), base_url="http://fake") as http,
        AsyncOpenAI(api_key="fake", base_url="http://fake/v1", http_client=http) as client,
    ):
        completion = await client.chat.completions.create(**NATIVE_REQUEST)
    assert completion.choices[0].finish_reason == "tool_calls"
    call = completion.choices[0].message.tool_calls[0]
    assert call.function.name == "conversation_turn"
    assert orjson.loads(call.function.arguments)["sentences"] == [ANSWER]
    assert completion.usage.total_tokens == 20
    assert fake.requests == [NATIVE_REQUEST]


async def test_fault_counts_apply_to_caller_generation_and_reset_at_shape_teardown():
    fake = FakeYandex()
    fake.configure(SessionShape(fault="empty_completion", fault_count=2))
    greeting = await chat_completion(fake, NATIVE_REQUEST)
    assert greeting["choices"][0]["message"]["tool_calls"]
    fake.transcripts.append({"caller": True, "text": DEFAULT_CALLER_SCRIPT, "item_id": "stt_caller"})
    attempts = [await chat_completion(fake, NATIVE_REQUEST) for _ in range(3)]
    assert [bool(attempt["choices"][0]["message"]["tool_calls"]) for attempt in attempts] == [False, False, True]
    assert fake.faulted == 2
    async with AsyncClient(transport=ASGITransport(app=build_app(fake)), base_url="http://fake") as client:
        reset = await client.post("/shape", json={})
        assert reset.status_code == 200
        assert reset.json()["transcripts"] == []
        assert reset.json()["faulted"] == 0
        assert (await client.post("/shape", json={"native_search": "empty"})).status_code == 400


async def test_an_undeclared_scripted_tool_fails_at_the_generation_boundary():
    fake = FakeYandex()
    fake.configure(SessionShape(tool_calls='[{"name":"undeclared_write","arguments":{}}]'))
    fake.transcripts.append({"caller": True, "text": DEFAULT_CALLER_SCRIPT, "item_id": "stt_caller"})
    with pytest.raises(ValueError, match="absent from captured catalog"):
        fake.outcome(NATIVE_REQUEST)


def test_tool_chain_cannot_advance_on_unrelated_stale_or_duplicate_receipts():
    fake = FakeYandex()
    tape = [
        {"name": "lookup", "arguments": {"account": "north"}, "chain": True},
        {"name": "lookup", "arguments": {"account": "north"}, "chain": True},
        {"name": "write", "arguments": {"customer_id": 5150}},
    ]
    fake.configure(SessionShape(tool_calls=orjson.dumps(tape).decode()))
    fake.transcripts.append({"caller": True, "text": DEFAULT_CALLER_SCRIPT, "item_id": "stt_caller"})
    body = {
        **NATIVE_REQUEST,
        "messages": list(NATIVE_REQUEST["messages"]),
        "tools": [
            {"type": "function", "function": {"name": item["name"], "parameters": {"type": "object"}}} for item in tape
        ],
    }

    def request(identity, name, account):
        return {
            "role": "user",
            "content": orjson.dumps(
                {
                    "source": "Зафиксированное обращение к инструменту",
                    "call_id": identity,
                    "name": name,
                    "arguments": orjson.dumps({"account": account}).decode(),
                }
            ).decode(),
        }

    def receipt(identity):
        return {
            "role": "user",
            "content": orjson.dumps(
                {
                    "source": "Зафиксированный результат обращения к инструменту",
                    "call_id": identity,
                    "result": '{"customer_id":5150}',
                }
            ).decode(),
        }

    body["messages"].append(request("call_old", "lookup", "north"))
    assert fake.outcome(body)[0]["name"] == "lookup"
    for entries in (
        [receipt("call_old")],
        [receipt("call_unrelated")],
        [request("call_wrong_name", "different", "north"), receipt("call_wrong_name")],
        [request("call_wrong_account", "lookup", "south"), receipt("call_wrong_account")],
        [request("call_current", "lookup", "north")],
    ):
        body["messages"].extend(entries)
        assert fake.outcome(body)[0]["type"] == "message"
        assert fake.tool_idx == 1
    body["messages"].append(receipt("call_current"))
    assert fake.outcome(body)[0]["name"] == "lookup"
    assert fake.tool_idx == 2
    body["messages"].append(receipt("call_current"))
    assert fake.outcome(body)[0]["type"] == "message"
    assert fake.tool_idx == 2
    body["messages"].append(request("call_next", "lookup", "north"))
    assert fake.outcome(body)[0]["type"] == "message"
    assert fake.tool_idx == 2
    body["messages"].append(receipt("call_next"))
    assert fake.outcome(body)[0]["name"] == "write"
    assert fake.tool_idx == 3
