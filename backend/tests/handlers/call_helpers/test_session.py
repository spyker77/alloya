from types import SimpleNamespace
from unittest.mock import AsyncMock

import orjson
import pytest

from src.ai.prompt_assembler import NO_EXTERNAL_WRITES_RULE
from src.enums.assistant import FirstMessageModeEnum
from src.handlers.call_helpers.provider import provider_event
from src.handlers.call_helpers.realtime_provider import CascadeProvider, YandexRealtimeProvider
from src.handlers.call_helpers.session import (
    BROWSER_AUDIO_FORMAT,
    TELEPHONY_AUDIO_FORMAT,
    build_openai_session_update,
    build_opening_line,
    build_yandex_session_update,
)
from src.handlers.call_helpers.state import CallState
from src.handlers.call_helpers.tool_classification import classify_tools
from src.handlers.call_helpers.tool_dispatch import file_search_realtime
from tests.handlers._factories import make_call_handler, make_call_row, make_web_handler


def _real_handler(
    recording_enabled: bool = False,
    recording_consent_message: str | None = None,
    first_message: str | None = None,
    first_message_mode: FirstMessageModeEnum = FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST,
):
    handler = make_call_handler()
    handler.call_id = "bringup"
    handler.state = CallState()
    handler.system_message = "BASE PROMPT"
    handler.assistant_config = SimpleNamespace(
        recording_enabled=recording_enabled,
        recording_consent_message=recording_consent_message,
        first_message=first_message,
        first_message_mode=first_message_mode,
    )
    handler.call = make_call_row(called_number=None, outgoing_number=None)
    handler._cp_push_session_update = AsyncMock()
    handler._cp_await_session_ack = AsyncMock()
    return handler


def _config(
    recording_enabled: bool = False,
    recording_consent_message: str | None = None,
    first_message: str | None = None,
    first_message_mode: FirstMessageModeEnum = FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST,
    name: str = "аллоя",
):
    return SimpleNamespace(
        recording_enabled=recording_enabled,
        recording_consent_message=recording_consent_message,
        first_message=first_message,
        first_message_mode=first_message_mode,
        name=name,
    )


def test_initial_message_no_recording_no_greeting_returns_none():
    variables = None
    config = _config(first_message_mode=FirstMessageModeEnum.USER_SPEAKS_FIRST)
    assert build_opening_line(config, variables, False) is None


def test_initial_message_greeting_only():
    variables = None
    config = _config(first_message="Hello!")
    result = build_opening_line(config, variables, False)
    assert result == "Hello!"


def test_initial_message_consent_only_caller_speaks_first():
    variables = {"name": "Иван"}
    variables = None
    config = _config(
        recording_enabled=True,
        recording_consent_message="This call is recorded.",
        first_message_mode=FirstMessageModeEnum.USER_SPEAKS_FIRST,
    )
    result = build_opening_line(config, variables, False)
    assert result == "This call is recorded."


def test_initial_message_consent_plus_greeting_merged():
    variables = None
    config = _config(
        recording_enabled=True,
        recording_consent_message="This call is recorded.",
        first_message="Hello, how can I help?",
    )
    result = build_opening_line(config, variables, False)
    assert result == "This call is recorded. Hello, how can I help?"


def test_initial_message_consent_plus_greeting_caller_speaks_first():
    variables = None
    config = _config(
        recording_enabled=True,
        recording_consent_message="This call is recorded.",
        first_message="Hello, how can I help?",
        first_message_mode=FirstMessageModeEnum.USER_SPEAKS_FIRST,
    )
    result = build_opening_line(config, variables, False)
    assert result == "This call is recorded."


def test_initial_message_recording_disabled_ignores_consent():
    variables = None
    config = _config(
        recording_enabled=False,
        recording_consent_message="This call is recorded.",
        first_message="Hello!",
    )
    result = build_opening_line(config, variables, False)
    assert result == "Hello!"


def test_initial_message_recording_enabled_no_consent_text():
    variables = None
    config = _config(
        recording_enabled=True,
        recording_consent_message=None,
        first_message="Здравствуйте!",
    )
    result = build_opening_line(config, variables, False)
    assert result == "Здравствуйте!"


def test_initial_message_variable_substitution():
    variables = {"name": "Иван"}
    config = _config(first_message="Здравствуйте, {{name}}!")
    result = build_opening_line(config, variables, False)
    assert result == "Здравствуйте, Иван!"


def test_initial_message_variable_substitution_with_consent():
    variables = {"name": "Сергей"}
    config = _config(
        recording_enabled=True,
        recording_consent_message="Этот звонок записывается.",
        first_message="Здравствуйте, {{name}}!",
    )
    result = build_opening_line(config, variables, False)
    assert result == "Этот звонок записывается. Здравствуйте, Сергей!"


def test_initial_message_no_greeting_no_consent_caller_speaks_first():
    variables = None
    config = _config(
        first_message_mode=FirstMessageModeEnum.USER_SPEAKS_FIRST,
        first_message=None,
    )
    assert build_opening_line(config, variables, False) is None


@pytest.mark.parametrize("first_message", [None, ""], ids=["none", "empty"])
def test_initial_message_assistant_speaks_first_but_no_message(first_message):
    variables = None
    config = _config(
        first_message=first_message,
        first_message_mode=FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST,
    )
    assert build_opening_line(config, variables, False) is None


def test_yandex_session_includes_role():
    update = build_yandex_session_update(
        voice="sofia",
        amplua="neutral",
        system_message="x",
        tools=[],
        turn_detection=None,
        arm_turn_detection=True,
    )
    output = update["session"]["audio"]["output"]
    assert output["voice"] == "sofia"
    assert output["role"] == "neutral"


@pytest.mark.parametrize(
    "audio_format",
    [TELEPHONY_AUDIO_FORMAT, BROWSER_AUDIO_FORMAT],
    ids=["telephony", "browser"],
)
def test_openai_session_applies_audio_format(audio_format):
    update = build_openai_session_update(
        model="gpt-realtime",
        voice="alloy",
        system_message="x",
        tools=[],
        turn_detection=None,
        arm_turn_detection=True,
        audio_format=audio_format,
    )
    audio = update["session"]["audio"]
    assert audio["input"]["format"] == audio_format
    assert audio["output"]["format"] == audio_format
    assert audio["output"]["voice"] == "alloy"


def test_every_provider_session_carries_the_effective_catalog_policy():
    policy = "Помогай по доступным фактам"
    for tools, can_write in (
        ([], False),
        ([file_search_realtime("vs-read-only")], False),
        ([{"name": "crm_search", "writes_external": False}], False),
        ([{"name": "crm_book", "writes_external": True}], True),
        ([{"name": "mcp_unclassified"}], True),
        ([], False),
    ):
        common = {
            "system_message": policy,
            "tools": tools,
            "turn_detection": None,
            "arm_turn_detection": False,
        }
        expected = policy if can_write else f"{policy}\n\n{NO_EXTERNAL_WRITES_RULE}"
        updates = (
            build_yandex_session_update(voice="sofia", amplua="neutral", **common),
            build_openai_session_update(
                model="gpt-realtime", voice="alloy", audio_format=BROWSER_AUDIO_FORMAT, **common
            ),
        )
        for update in updates:
            assert update["session"]["instructions"] == expected
            assert update["session"]["tools"] == [
                {k: v for k, v in tool.items() if k != "writes_external"} for tool in tools
            ]


@pytest.mark.parametrize("factory", [make_web_handler, make_call_handler], ids=["web", "telephony"])
@pytest.mark.parametrize("provider", [YandexRealtimeProvider, CascadeProvider], ids=["realtime", "cascade"])
async def test_knowledge_only_handlers_keep_the_no_external_action_policy(monkeypatch, factory, provider):
    handler = factory()
    handler.realtime = provider()
    dispatcher = handler._cp_tool_dispatcher
    dispatcher.has_knowledge = dispatcher.knowledge_checked = True
    dispatcher.vector_store_id = "vs-read-only"
    monkeypatch.setattr(dispatcher, "_integration_tool_definitions", AsyncMock(return_value=[]))
    monkeypatch.setattr(dispatcher, "_mcp_tool_definitions", AsyncMock(return_value=[]))
    connection = AsyncMock()
    await handler._cp_push_session_update(connection, None, "Помоги по базе", True)
    session = provider_event(connection.send.await_args.args[0])["session"]
    assert NO_EXTERNAL_WRITES_RULE in session["instructions"]
    assert session["tools"] == [
        {"type": "function", "name": "file_search", "description": "vs-read-only", "parameters": {}}
    ]
    assert handler._cp_tools.writes == frozenset()


async def test_initialize_session_folds_opening_line_into_first_push_only():
    handler = _real_handler(
        recording_enabled=True,
        recording_consent_message="Звонок записывается.",
        first_message="Здравствуйте!",
    )
    ws = handler.provider_ws

    await handler._cp_open_session(ws)

    pushes = [{"instructions": c.args[2]} for c in handler._cp_push_session_update.await_args_list]
    sent = [orjson.loads(c.args[0]) for c in ws.send.await_args_list]
    assert handler._cp_push_session_update.await_args_list[0].args[1] is None
    assert "BASE PROMPT" in pushes[0]["instructions"]
    assert "## Первая реплика" in pushes[0]["instructions"]
    assert "Звонок записывается. Здравствуйте!" in pushes[0]["instructions"]
    triggers = [m for m in sent if m.get("type") == "response.create"]
    assert triggers == [{"type": "response.create"}]
    assert handler.system_message == "BASE PROMPT"


async def test_initialize_session_user_speaks_first_no_greeting_no_trigger():
    handler = _real_handler(first_message_mode=FirstMessageModeEnum.USER_SPEAKS_FIRST)
    ws = handler.provider_ws

    await handler._cp_open_session(ws)

    pushed = [c.args[2] for c in handler._cp_push_session_update.await_args_list]
    sent = [orjson.loads(c.args[0]) for c in ws.send.await_args_list]
    assert handler._cp_push_session_update.await_args_list[0].args[1] == handler._cp_turn_detection()
    assert not any("Первая реплика" in p for p in pushed)
    assert not any(m.get("type") == "response.create" for m in sent)


def test_a_callback_call_opens_as_a_return_call_not_a_cold_greeting():
    config = _config(first_message="Салон «Золотой локон», здравствуйте!", name="аллоя")

    result = build_opening_line(config, None, True)

    assert (
        result
        == "Здравствуйте! Это аллоя, ИИ-ассистент — вы просили перезвонить, звоню, как договаривались. Удобно говорить?"
    )


def test_a_callback_call_keeps_the_recording_consent_prefix():
    config = _config(
        first_message="Привет!",
        recording_enabled=True,
        recording_consent_message="Разговор записывается.",
        name="аллоя",
    )

    result = build_opening_line(config, None, True)

    assert result.startswith("Разговор записывается.")
    assert "вы просили перезвонить" in result


@pytest.mark.parametrize("build", [build_yandex_session_update, build_openai_session_update], ids=["yandex", "openai"])
def test_session_tools_carry_no_internal_annotation(build):
    tools = [
        {
            "type": "function",
            "name": "crm_book",
            "description": "Записать",
            "parameters": {"type": "object"},
            "writes_external": True,
        },
        {"type": "file_search", "vector_store_ids": ["vs_1"]},
    ]
    common = {"system_message": "policy", "tools": tools, "turn_detection": None, "arm_turn_detection": False}
    update = (
        build(voice="sofia", amplua="neutral", **common)
        if build is build_yandex_session_update
        else build(model="gpt-realtime-2.1", voice="alloy", audio_format=BROWSER_AUDIO_FORMAT, **common)
    )

    wire = update["session"]["tools"]

    assert all("writes_external" not in tool for tool in wire)
    assert wire[0] == {
        "type": "function",
        "name": "crm_book",
        "description": "Записать",
        "parameters": {"type": "object"},
    }
    assert wire[1] == tools[1]
    assert classify_tools(tools).writes == frozenset({"crm_book"})
    assert NO_EXTERNAL_WRITES_RULE not in update["session"]["instructions"]
