from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import select

from src.ai.tool_definitions import END_CALL, SEARCH_KNOWLEDGE
from src.enums.billing import CostCategoryEnum
from src.enums.common import LanguageEnum
from src.handlers.chat_playground import ChatPlaygroundHandler
from src.models.cost_event import CostEvent
from src.schemas.playground import ChatMessage


def _make_text_response(content: str, prompt_tokens: int = 0, completion_tokens: int = 0):
    message = SimpleNamespace(content=content, tool_calls=None)
    choice = SimpleNamespace(message=message)
    usage = (
        SimpleNamespace(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens)
        if prompt_tokens or completion_tokens
        else None
    )
    return SimpleNamespace(choices=[choice], usage=usage)


def _make_tool_response(tool_calls_data: list[dict], content: str | None = None):
    tool_calls = []
    for tc in tool_calls_data:
        func = SimpleNamespace(name=tc["name"], arguments=tc.get("arguments", "{}"))
        tool_call = SimpleNamespace(id=tc["id"], type="function", function=func)
        tool_call.model_dump = MagicMock(
            return_value={
                "id": tc["id"],
                "type": "function",
                "function": {"name": tc["name"], "arguments": tc.get("arguments", "{}")},
            }
        )
        tool_calls.append(tool_call)
    message = SimpleNamespace(content=content, tool_calls=tool_calls)
    choice = SimpleNamespace(message=message)
    return SimpleNamespace(choices=[choice], usage=None)


async def _make_stream_chunks(texts: list[str], prompt_tokens: int = 0, completion_tokens: int = 0):
    for text in texts:
        delta = SimpleNamespace(content=text, tool_calls=None)
        choice = SimpleNamespace(delta=delta)
        yield SimpleNamespace(choices=[choice], usage=None)
    if prompt_tokens or completion_tokens:
        yield SimpleNamespace(
            choices=[], usage=SimpleNamespace(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens)
        )


def _sent_messages(mock_ws) -> list[dict]:
    return [call.args[0] for call in mock_ws.send_json.call_args_list]


def _messages_by_role(handler, role: str) -> list[ChatMessage]:
    return [m for m in handler.state.messages if m.role == role]


def _mock_client(handler, **create_kwargs) -> None:
    handler.client = AsyncMock()
    handler.client.chat.completions.create = AsyncMock(**create_kwargs)


async def test_build_tools_includes_end_call_always(playground_handler):
    tools = await playground_handler.dispatcher.build_tools("chat")
    tool_names = [t["function"]["name"] for t in tools]
    assert END_CALL.name in tool_names


async def test_build_tools_excludes_search_knowledge_when_no_documents(playground_handler):
    tools = await playground_handler.dispatcher.build_tools("chat")
    tool_names = [t["function"]["name"] for t in tools]
    assert SEARCH_KNOWLEDGE.name not in tool_names


async def test_build_tools_includes_search_knowledge_when_has_knowledge(playground_handler):
    playground_handler.dispatcher.has_knowledge = True
    playground_handler.dispatcher.knowledge_checked = True
    tools = await playground_handler.dispatcher.build_tools("chat")
    tool_names = [t["function"]["name"] for t in tools]
    assert SEARCH_KNOWLEDGE.name in tool_names


async def test_execute_tool_calls_end_call_stops_conversation(playground_handler, mock_websocket):
    tool_calls = [{"id": "call_1", "type": "function", "function": {"name": "end_call", "arguments": "{}"}}]
    should_stop = await playground_handler._execute_tool_calls(tool_calls)

    assert should_stop is True
    sent = _sent_messages(mock_websocket)
    assert any(m.get("type") == "tool_call" and m.get("name") == "end_call" for m in sent)
    assert len(_messages_by_role(playground_handler, "tool")) == 1


async def test_execute_tool_calls_search_knowledge(playground_handler):
    with patch.object(playground_handler.dispatcher, "search_knowledge", return_value=("Found: pricing is $99", None)):
        tool_calls = [
            {
                "id": "call_2",
                "type": "function",
                "function": {"name": "search_knowledge", "arguments": '{"query":"pricing"}'},
            }
        ]
        should_stop = await playground_handler._execute_tool_calls(tool_calls)

    assert should_stop is False
    tool_msgs = _messages_by_role(playground_handler, "tool")
    assert len(tool_msgs) == 1
    assert "pricing" in tool_msgs[0].content.lower() or "$99" in tool_msgs[0].content


async def test_execute_tool_calls_unknown_tool_returns_not_available(playground_handler):
    tool_calls = [{"id": "call_3", "type": "function", "function": {"name": "transfer_call", "arguments": "{}"}}]
    should_stop = await playground_handler._execute_tool_calls(tool_calls)

    assert should_stop is False
    tool_msgs = _messages_by_role(playground_handler, "tool")
    assert len(tool_msgs) == 1
    assert "not available" in tool_msgs[0].content


async def test_execute_tool_calls_handles_malformed_json_args(playground_handler):
    tool_calls = [
        {
            "id": "call_bad",
            "type": "function",
            "function": {"name": "transfer_call", "arguments": "{not valid json!!!"},
        }
    ]
    # Should not raise — falls back to empty dict for args.
    should_stop = await playground_handler._execute_tool_calls(tool_calls)

    assert should_stop is False
    assert len(_messages_by_role(playground_handler, "tool")) == 1


async def test_generate_response_pure_text(playground_handler, mock_websocket):
    playground_handler.state.messages.append(ChatMessage(role="user", content="Hello"))
    _mock_client(playground_handler, return_value=_make_text_response("Hi there!"))

    await playground_handler._generate_response()

    sent = _sent_messages(mock_websocket)
    assert any(m["type"] == "response.start" for m in sent)
    assert any(m["type"] == "response.delta" and m["content"] == "Hi there!" for m in sent)
    assert any(m["type"] == "response.done" and m["content"] == "Hi there!" for m in sent)
    assistant_msgs = _messages_by_role(playground_handler, "assistant")
    assert len(assistant_msgs) == 1
    assert assistant_msgs[0].content == "Hi there!"


async def test_generate_response_with_tool_call(playground_handler, mock_websocket):
    playground_handler.dispatcher.has_knowledge = True
    playground_handler.dispatcher.knowledge_checked = True
    playground_handler.state.messages.append(ChatMessage(role="user", content="What is the menu?"))

    tool_response = _make_tool_response([{"id": "call_1", "name": "search_knowledge", "arguments": '{"query":"menu"}'}])
    text_response = _make_text_response("The menu includes pasta.")
    call_count = 0

    async def mock_create(**kwargs):
        nonlocal call_count
        call_count += 1
        return tool_response if call_count == 1 else text_response

    _mock_client(playground_handler, side_effect=mock_create)

    with patch.object(playground_handler.dispatcher, "search_knowledge", return_value=("Found: pasta EUR 12", None)):
        await playground_handler._generate_response()

    assert call_count == 2
    sent = _sent_messages(mock_websocket)
    assert any(m["type"] == "tool_call" and m["name"] == "search_knowledge" for m in sent)
    assert any(m["type"] == "response.done" and m["content"] == "The menu includes pasta." for m in sent)


async def test_generate_response_end_call_stops_early(playground_handler, mock_websocket):
    playground_handler.state.messages.append(ChatMessage(role="user", content="Goodbye"))
    _mock_client(
        playground_handler,
        return_value=_make_tool_response([{"id": "call_1", "name": "end_call", "arguments": "{}"}]),
    )

    await playground_handler._generate_response()

    sent = _sent_messages(mock_websocket)
    assert any(m["type"] == "tool_call" and m["name"] == "end_call" for m in sent)
    assert any(m["type"] == "response.done" for m in sent)
    # Should NOT have made a second call.
    assert playground_handler.client.chat.completions.create.call_count == 1


async def test_generate_response_accumulates_token_usage(playground_handler):
    playground_handler.state.messages.append(ChatMessage(role="user", content="Hi"))
    _mock_client(playground_handler, return_value=_make_text_response("Hello!", prompt_tokens=25, completion_tokens=40))

    await playground_handler._generate_response()

    assert playground_handler.state.total_input_tokens == 25
    assert playground_handler.state.total_output_tokens == 40


async def test_generate_response_exhausts_max_tool_rounds_then_streams(playground_handler, mock_websocket):
    playground_handler.state.messages.append(ChatMessage(role="user", content="loop"))

    tool_resp = _make_tool_response([{"id": "call_loop", "name": "transfer_call", "arguments": "{}"}])
    call_count = 0

    async def mock_create(**kwargs):
        nonlocal call_count
        call_count += 1
        if kwargs.get("stream"):
            return _make_stream_chunks(["Final answer"])
        return tool_resp

    _mock_client(playground_handler, side_effect=mock_create)

    await playground_handler._generate_response()

    # 5 tool-round calls + 1 streaming fallback = 6 total.
    assert call_count == 6
    sent = _sent_messages(mock_websocket)
    assert any(m["type"] == "response.done" and m["content"] == "Final answer" for m in sent)


async def test_generate_response_sends_error_on_exception(playground_handler, mock_websocket):
    playground_handler.state.messages.append(ChatMessage(role="user", content="boom"))
    _mock_client(playground_handler, side_effect=RuntimeError("API down"))

    await playground_handler._generate_response()

    sent = _sent_messages(mock_websocket)
    assert any(m["type"] == "error" for m in sent)


async def test_handle_user_message_adds_message_and_triggers_response(playground_handler, mock_websocket):
    _mock_client(playground_handler, return_value=_make_text_response("Reply"))

    await playground_handler._handle_user_message("Здравствуй")

    user_msgs = _messages_by_role(playground_handler, "user")
    assert len(user_msgs) == 1
    assert user_msgs[0].content == "Здравствуй"
    sent = _sent_messages(mock_websocket)
    assert any(m["type"] == "message.received" and m["content"] == "Здравствуй" for m in sent)


async def test_handle_user_message_ignores_blank_input(playground_handler):
    _mock_client(playground_handler)

    await playground_handler._handle_user_message("   ")

    assert len(playground_handler.state.messages) == 1  # only system message
    playground_handler.client.chat.completions.create.assert_not_called()


async def test_send_assistant_message_streams_greeting(playground_handler, mock_websocket):
    await playground_handler._send_assistant_message("Welcome!")

    sent = _sent_messages(mock_websocket)
    assert sent[0]["type"] == "response.start"
    assert any(m["type"] == "response.delta" and m["content"] == "Welcome!" for m in sent)
    assert sent[-1]["type"] == "response.done"
    assert sent[-1]["content"] == "Welcome!"
    assistant_msgs = _messages_by_role(playground_handler, "assistant")
    assert len(assistant_msgs) == 1
    assert assistant_msgs[0].content == "Welcome!"


async def test_stream_from_openai_sends_deltas_and_accumulates(playground_handler, mock_websocket):
    stream = _make_stream_chunks(["Hello", " world"])
    await playground_handler._stream_from_openai(stream)

    sent = _sent_messages(mock_websocket)
    assert sent[0]["type"] == "response.start"
    deltas = [m["content"] for m in sent if m["type"] == "response.delta"]
    assert deltas == ["Hello", " world"]
    assert sent[-1]["type"] == "response.done"
    assert sent[-1]["content"] == "Hello world"
    assistant_msgs = _messages_by_role(playground_handler, "assistant")
    assert len(assistant_msgs) == 1
    assert assistant_msgs[0].content == "Hello world"


async def test_stream_from_openai_tracks_usage_on_final_chunk(playground_handler):
    stream = _make_stream_chunks(["Hi"], prompt_tokens=10, completion_tokens=5)
    await playground_handler._stream_from_openai(stream)

    assert playground_handler.state.total_input_tokens == 10
    assert playground_handler.state.total_output_tokens == 5


async def test_record_session_cost_zero_tokens_skips(playground_handler, db_session):
    playground_handler.state.total_input_tokens = 0
    playground_handler.state.total_output_tokens = 0

    await playground_handler._record_session_cost()

    result = await db_session.execute(select(CostEvent).where(CostEvent.category == CostCategoryEnum.PLAYGROUND))
    assert result.scalar_one_or_none() is None


async def test_record_session_cost_nonzero_tokens_records(playground_handler, db_session):
    playground_handler.state.total_input_tokens = 100
    playground_handler.state.total_output_tokens = 50

    await playground_handler._record_session_cost()

    result = await db_session.execute(select(CostEvent).where(CostEvent.category == CostCategoryEnum.PLAYGROUND))
    event = result.scalar_one_or_none()
    assert event is not None
    assert event.amount_minor > 0


async def test_send_to_browser_swallows_send_errors(playground_handler, mock_websocket):
    mock_websocket.send_json = AsyncMock(side_effect=RuntimeError("connection closed"))
    # Should not raise.
    await playground_handler.send_to_browser({"type": "test"})


@pytest.mark.parametrize(
    "system_prompt,expected_count,expected_content",
    [
        ("You are a helpful bot.", 1, "You are a helpful bot."),
        ("", 0, None),
    ],
    ids=["with_system_prompt", "empty_system_prompt"],
)
async def test_init_system_prompt(
    mock_websocket, assistant_config_factory, system_prompt, expected_count, expected_content
):
    config = assistant_config_factory(system_prompt=system_prompt, language=LanguageEnum.EN)
    handler = ChatPlaygroundHandler(
        websocket=mock_websocket,
        assistant_config=config,
        user_id=uuid4(),
        assistant_id=uuid4(),
    )
    system_msgs = _messages_by_role(handler, "system")
    assert len(system_msgs) == expected_count
    if expected_content is not None:
        assert system_msgs[0].content == expected_content
