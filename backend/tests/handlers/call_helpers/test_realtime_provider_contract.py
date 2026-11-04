import base64
from unittest.mock import AsyncMock

import orjson
import pytest

from src.ai.prompt_assembler import DTMF_CAPTURE_HINT, assemble_system_prompt
from src.handlers.call_helpers.cascade import CascadeSession
from src.handlers.call_helpers.messages import MessageBuilder
from src.handlers.call_helpers.response_lifecycle import ReplyRequestOrigin
from src.handlers.call_helpers.tool_classification import classify_tools
from src.services.cost_tracking import CostService
from tests.handlers._factories import make_call_handler, make_web_handler, run_native_turn


@pytest.mark.parametrize("factory", [make_web_handler, make_call_handler], ids=["web", "telephony"])
@pytest.mark.parametrize("tool", [False, True], ids=["speech", "read-tool"])
async def test_native_stream_preserves_input_response_identity_and_terminal_output(
    monkeypatch,
    native_vendor_seams,
    quiet_handler,
    factory,
    tool,
):
    handler = quiet_handler(factory())
    handler._cp_caller_turns = 1
    handler.state.waiting_for_initial_greeting = False
    handler.state.messages.append(MessageBuilder.caller_message("Сколько стоит?"))
    handler._cp_spawn_tool_call = AsyncMock()
    monkeypatch.setattr(CostService, "record_cost", AsyncMock())
    tools = [{"type": "function", "name": "lookup_price", "parameters": {"type": "object"}, "writes_external": False}]
    if tool:
        native_vendor_seams.reply["tool"] = {
            "id": "call_lookup_price_1",
            "type": "function",
            "function": {"name": "lookup_price", "arguments": '{"service":"стрижка"}'},
        }
    if factory is make_web_handler:
        handler.tools = classify_tools(tools)
    else:
        handler.tools_executor.tools = classify_tools(tools)
    pcm = b"\x01\x00" * 24000

    session, events = await run_native_turn(handler, pcm, tools)

    assert isinstance(session, CascadeSession)
    assert bytes(native_vendor_seams.streams[0].audio) == pcm
    assert events[0] == {"type": "session.updated", "session": session.configuration}
    caller = next(event for event in events if event["type"] == "conversation.item.input_audio_transcription.completed")
    assert caller["transcript"] == "Сколько стоит?" and not caller["incomplete"]
    created = next(event for event in events if event["type"] == "response.created")
    start = handler.realtime.start(created)
    assert start.origin == ReplyRequestOrigin(0, 1)
    done = events[-1]
    completion = handler.realtime.completion(done)
    assert done["type"] == "response.done" and completion.status == "completed"
    assert completion.response_id == start.response_id == session.reply.identity
    for event in events:
        if event["type"] in ("response.output_text.delta", "response.audio.delta"):
            assert event["response_id"] == start.response_id
            assert event["item_id"] == session.reply.item_id
            assert "delta" in event
    if tool:
        identity = done["response"]["output"][0]["call_id"]
        assert identity != native_vendor_seams.reply["tool"]["id"]
        assert session.calls[identity] == done["response"]["output"][0]
        assert session.reply.output == [
            {
                "type": "function_call",
                "call_id": identity,
                "name": "lookup_price",
                "arguments": '{"service":"стрижка"}',
            }
        ]
        assert orjson.loads(session.reply.output[0]["arguments"]) == {"service": "стрижка"}
        assert not native_vendor_seams.synthesized
        assert not any(event["type"] == "response.audio.delta" for event in events)
    else:
        audio = [base64.b64decode(event["delta"]) for event in events if event["type"] == "response.audio.delta"]
        assert audio and all(pcm and len(pcm) % 2 == 0 for pcm in audio)
        assert done["response"]["output"][0]["content"] == [{"type": "output_audio", "transcript": "Цена 1500 рублей."}]
    assert native_vendor_seams.requests[0]["store"] is False
    assert len(native_vendor_seams.requests) == 1


@pytest.mark.parametrize("factory", [make_web_handler, make_call_handler], ids=["web", "telephony"])
@pytest.mark.parametrize(
    ("catalog", "write_readback"),
    [
        pytest.param([], False, id="callback-only"),
        pytest.param([{"writes_external": False}], False, id="read-only"),
        pytest.param([{"writes_external": True}], True, id="callback-and-write"),
        pytest.param([{}], True, id="unknown-mcp"),
    ],
)
async def test_native_generation_scopes_write_readback_to_the_offered_catalog(
    monkeypatch,
    native_vendor_seams,
    quiet_handler,
    factory,
    catalog,
    write_readback,
):
    handler = quiet_handler(factory())
    handler._cp_caller_turns = 1
    handler.state.waiting_for_initial_greeting = False
    handler.state.messages.append(MessageBuilder.caller_message("Сколько стоит?"))
    handler.system_message = assemble_system_prompt("Цена 1500 рублей.", False, False, True, "sofia")
    if factory is make_call_handler:
        handler.system_message += DTMF_CAPTURE_HINT
    tools = [
        {"type": "function", "name": "customer_record", "parameters": {"type": "object"}, **classification}
        for classification in catalog
    ]
    monkeypatch.setattr(CostService, "record_cost", AsyncMock())

    _, events = await run_native_turn(handler, b"", tools)

    assert len(native_vendor_seams.requests) == 1
    prompt = native_vendor_seams.requests[0]["messages"][0]["content"]
    assert ("Перед НЕОБРАТИМЫМ" in prompt) is write_readback
    assert "Перед действием во внешней системе повтори их" not in prompt
    assert "schedule_callback" in prompt
    assert any(event["type"] == "response.audio.delta" for event in events)
