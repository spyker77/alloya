from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.ai.prompt_assembler import (
    DTMF_CAPTURE_HINT,
    EXTERNAL_WRITE_CONFIRMATION_RULE,
    NO_EXTERNAL_WRITES_RULE,
    assemble_system_prompt,
)
from src.enums.assistant import FirstMessageModeEnum
from src.handlers.call import call_system_message
from src.handlers.call_helpers.provider import provider_event
from src.handlers.call_helpers.realtime_provider import CascadeProvider
from src.handlers.call_helpers.session import build_opening_line
from src.handlers.call_helpers.state import CallState
from src.handlers.call_helpers.tool_classification import classify_tools
from src.handlers.call_helpers.tool_dispatch import file_search_realtime
from src.utils.time_utils import utcnow
from tests.handlers._factories import make_assistant_config, make_call_handler, make_call_row, make_web_handler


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
    handler.assistant_config = make_assistant_config(
        recording_enabled=recording_enabled,
        recording_consent_message=recording_consent_message,
        first_message=first_message,
        first_message_mode=first_message_mode,
    )
    handler.call = make_call_row(called_number=None, outgoing_number=None)
    handler._cp_push_session_update = AsyncMock()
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


def test_native_session_keeps_voice_and_persona():
    config = make_assistant_config(voice="sofia", amplua="neutral", name="Приёмная", specialty="Запись")
    update = CascadeProvider().build_session_update(
        config=config,
        system_message="x",
        tools=[],
    )
    session = update["session"]
    assert session["voice"] == "sofia"
    assert session["amplua"] == "neutral"
    assert session["assistant"] == {"name": "Приёмная", "scope": "Запись"}
    assert set(session) == {"voice", "amplua", "instructions", "tools", "assistant"}


def test_native_session_carries_the_effective_catalog_policy():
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
        }
        rule = EXTERNAL_WRITE_CONFIRMATION_RULE if can_write else NO_EXTERNAL_WRITES_RULE
        expected = f"{policy}\n\n{rule}"
        update = CascadeProvider().build_session_update(config=make_assistant_config(), **common)
        assert update["session"]["instructions"] == expected
        assert update["session"]["tools"] == tools


@pytest.mark.parametrize("factory", [make_web_handler, make_call_handler], ids=["web", "telephony"])
async def test_knowledge_only_handlers_keep_the_no_external_action_policy(monkeypatch, factory):
    handler = factory()
    dispatcher = handler._cp_tool_dispatcher
    dispatcher.has_knowledge = dispatcher.knowledge_checked = True
    dispatcher.vector_store_id = "vs-read-only"
    monkeypatch.setattr(dispatcher, "_integration_tool_definitions", AsyncMock(return_value=[]))
    monkeypatch.setattr(dispatcher, "_mcp_tool_definitions", AsyncMock(return_value=[]))
    connection = AsyncMock()
    await handler._cp_push_session_update(connection, "Помоги по базе")
    session = provider_event(connection.send.await_args.args[0])["session"]
    assert NO_EXTERNAL_WRITES_RULE in session["instructions"]
    assert session["tools"] == [
        {
            "type": "function",
            "name": "file_search",
            "description": "vs-read-only",
            "parameters": {},
            "writes_external": False,
        }
    ]
    assert handler._cp_tools.writes == frozenset()


@pytest.mark.parametrize("telephone", [False, True], ids=["web", "telephone"])
async def test_session_only_offers_keypad_input_on_the_telephone_leg(telephone, monkeypatch):
    policy = "Не назначай перезвон в этой консультации. По просьбе объясни все условия подробно."
    config = make_assistant_config(
        system_prompt=assemble_system_prompt(policy, False, False, True, "sofia", utcnow()),
        raw_system_prompt=policy,
    )
    if telephone:
        handler = make_call_handler(assistant_config=config)
        handler.system_message = call_system_message(config, handler.call)
    else:
        handler = make_web_handler(assistant_config=config, system_message=config.system_prompt)
    monkeypatch.setattr(handler._cp_tool_dispatcher, "_integration_tool_definitions", AsyncMock(return_value=[]))
    monkeypatch.setattr(handler._cp_tool_dispatcher, "_mcp_tool_definitions", AsyncMock(return_value=[]))
    connection = AsyncMock()
    await handler._cp_push_session_update(connection, handler.system_message)
    instruction = provider_event(connection.send.await_args.args[0])["session"]["instructions"]
    assert (DTMF_CAPTURE_HINT in instruction) is telephone
    assert ("нажать решётку" in instruction) is telephone
    assert policy in instruction
    assert "предписывает не вызывать инструмент" not in instruction
    assert "Компания вправе ограничить использование доступного инструмента" in instruction
    assert "По прямой просьбе перечисли или объясни подробнее" in instruction
    assert "одно-три предложения, не больше" not in instruction


async def test_initialize_session_scopes_the_opening_line_to_its_reply():
    handler = _real_handler(
        recording_enabled=True,
        recording_consent_message="Звонок записывается.",
        first_message="Здравствуйте!",
    )
    ws = handler.provider_ws

    await handler._cp_open_session(ws)

    pushes = [{"instructions": c.args[1]} for c in handler._cp_push_session_update.await_args_list]
    sent = [provider_event(c.args[0]) for c in ws.send.await_args_list]
    assert pushes == [{"instructions": "BASE PROMPT"}]
    triggers = [m for m in sent if m.get("type") == "response.create"]
    assert len(triggers) == 1
    assert triggers[0]["response"] == {"opening_line": "Звонок записывается. Здравствуйте!"}
    assert handler._cp_sent_reply[1].caller_turn == 0
    assert handler.system_message == "BASE PROMPT"


async def test_initialize_session_user_speaks_first_no_greeting_no_trigger():
    handler = _real_handler(first_message_mode=FirstMessageModeEnum.USER_SPEAKS_FIRST)
    ws = handler.provider_ws

    await handler._cp_open_session(ws)

    pushed = [c.args[1] for c in handler._cp_push_session_update.await_args_list]
    sent = [provider_event(c.args[0]) for c in ws.send.await_args_list]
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


def test_native_session_retains_authority_annotations_until_the_vendor_boundary():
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
    common = {"system_message": "policy", "tools": tools}
    update = CascadeProvider().build_session_update(config=make_assistant_config(), **common)

    captured = update["session"]["tools"]

    assert captured == tools
    assert classify_tools(captured).writes == frozenset({"crm_book"})
    assert NO_EXTERNAL_WRITES_RULE not in update["session"]["instructions"]
