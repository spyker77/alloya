from unittest.mock import AsyncMock, MagicMock

import orjson
import pytest

from src.enums.assistant import FirstMessageModeEnum
from src.handlers.call_helpers.session import (
    BROWSER_AUDIO_FORMAT,
    TELEPHONY_AUDIO_FORMAT,
    CallSessionManager,
    build_openai_session_update,
    build_yandex_session_update,
)


def _make_session_manager(
    recording_enabled: bool = False,
    recording_consent_message: str | None = None,
    first_message: str | None = None,
    first_message_mode: FirstMessageModeEnum = FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST,
    call_variables: dict | None = None,
) -> CallSessionManager:
    config = MagicMock()
    config.recording_enabled = recording_enabled
    config.recording_consent_message = recording_consent_message
    config.first_message = first_message
    config.first_message_mode = first_message_mode

    handler = MagicMock()
    handler.assistant_config = config
    handler.call.call_variables = call_variables

    return CallSessionManager(handler)


def test_initial_message_no_recording_no_greeting_returns_none():
    manager = _make_session_manager(first_message_mode=FirstMessageModeEnum.USER_SPEAKS_FIRST)
    assert manager._build_initial_message(manager.handler.assistant_config) is None


def test_initial_message_greeting_only():
    manager = _make_session_manager(first_message="Hello!")
    result = manager._build_initial_message(manager.handler.assistant_config)
    assert result == "Hello!"


def test_initial_message_consent_only_caller_speaks_first():
    manager = _make_session_manager(
        recording_enabled=True,
        recording_consent_message="This call is recorded.",
        first_message_mode=FirstMessageModeEnum.USER_SPEAKS_FIRST,
    )
    result = manager._build_initial_message(manager.handler.assistant_config)
    assert result == "This call is recorded."


def test_initial_message_consent_plus_greeting_merged():
    manager = _make_session_manager(
        recording_enabled=True,
        recording_consent_message="This call is recorded.",
        first_message="Hello, how can I help?",
    )
    result = manager._build_initial_message(manager.handler.assistant_config)
    assert result == "This call is recorded. Hello, how can I help?"


def test_initial_message_consent_plus_greeting_caller_speaks_first():
    manager = _make_session_manager(
        recording_enabled=True,
        recording_consent_message="This call is recorded.",
        first_message="Hello, how can I help?",
        first_message_mode=FirstMessageModeEnum.USER_SPEAKS_FIRST,
    )
    result = manager._build_initial_message(manager.handler.assistant_config)
    assert result == "This call is recorded."


def test_initial_message_recording_disabled_ignores_consent():
    manager = _make_session_manager(
        recording_enabled=False,
        recording_consent_message="This call is recorded.",
        first_message="Hello!",
    )
    result = manager._build_initial_message(manager.handler.assistant_config)
    assert result == "Hello!"


def test_initial_message_recording_enabled_no_consent_text():
    manager = _make_session_manager(
        recording_enabled=True,
        recording_consent_message=None,
        first_message="Здравствуйте!",
    )
    result = manager._build_initial_message(manager.handler.assistant_config)
    assert result == "Здравствуйте!"


def test_initial_message_variable_substitution():
    manager = _make_session_manager(
        first_message="Здравствуйте, {{name}}!",
        call_variables={"name": "Иван"},
    )
    result = manager._build_initial_message(manager.handler.assistant_config)
    assert result == "Здравствуйте, Иван!"


def test_initial_message_variable_substitution_with_consent():
    manager = _make_session_manager(
        recording_enabled=True,
        recording_consent_message="Этот звонок записывается.",
        first_message="Здравствуйте, {{name}}!",
        call_variables={"name": "Сергей"},
    )
    result = manager._build_initial_message(manager.handler.assistant_config)
    assert result == "Этот звонок записывается. Здравствуйте, Сергей!"


def test_initial_message_no_greeting_no_consent_caller_speaks_first():
    manager = _make_session_manager(
        first_message_mode=FirstMessageModeEnum.USER_SPEAKS_FIRST,
        first_message=None,
    )
    assert manager._build_initial_message(manager.handler.assistant_config) is None


@pytest.mark.parametrize("first_message", [None, ""], ids=["none", "empty"])
def test_initial_message_assistant_speaks_first_but_no_message(first_message):
    manager = _make_session_manager(
        first_message=first_message,
        first_message_mode=FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST,
    )
    assert manager._build_initial_message(manager.handler.assistant_config) is None


def test_yandex_session_includes_role():
    update = build_yandex_session_update(
        voice="marina",
        amplua="neutral",
        system_message="x",
        tools=[],
        turn_detection=None,
    )
    output = update["session"]["audio"]["output"]
    assert output["voice"] == "marina"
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
        audio_format=audio_format,
    )
    audio = update["session"]["audio"]
    assert audio["input"]["format"] == audio_format
    assert audio["output"]["format"] == audio_format
    assert audio["output"]["voice"] == "alloy"


async def test_initialize_session_folds_opening_line_into_first_push_only():
    manager = _make_session_manager(
        recording_enabled=True,
        recording_consent_message="Звонок записывается.",
        first_message="Здравствуйте!",
    )
    manager.handler.system_message = "BASE PROMPT"
    manager.handler.tools_executor.build_tools_list = AsyncMock(return_value=[])
    manager.handler.realtime.build_session_update = MagicMock(
        side_effect=lambda **kw: {"instructions": kw["system_message"]}
    )
    manager.handler._cp_inject_call_facts = AsyncMock()
    ws = AsyncMock()

    await manager.initialize_session(ws)

    sent = [orjson.loads(c.args[0]) for c in ws.send.await_args_list]
    pushes = [m for m in sent if "instructions" in m]
    # The opening push carries BASE PROMPT + the opening directive + the exact consent+greeting line.
    assert "BASE PROMPT" in pushes[0]["instructions"]
    assert "## Первая реплика" in pushes[0]["instructions"]
    assert "Звонок записывается. Здравствуйте!" in pushes[0]["instructions"]
    # A BARE response.create triggers the turn — no per-response instruction (the model would ignore it).
    triggers = [m for m in sent if m.get("type") == "response.create"]
    assert triggers == [{"type": "response.create"}]
    # The STORED prompt is never mutated — enable_turn_detection / swap / reconnect must reuse the clean one.
    assert manager.handler.system_message == "BASE PROMPT"


async def test_initialize_session_user_speaks_first_no_greeting_no_trigger():

    manager = _make_session_manager(first_message_mode=FirstMessageModeEnum.USER_SPEAKS_FIRST)
    manager.handler.system_message = "BASE PROMPT"
    manager.handler.tools_executor.build_tools_list = AsyncMock(return_value=[])
    manager.handler.realtime.build_session_update = MagicMock(
        side_effect=lambda **kw: {"instructions": kw["system_message"]}
    )
    manager.handler._cp_inject_call_facts = AsyncMock()
    ws = AsyncMock()

    await manager.initialize_session(ws)

    sent = [orjson.loads(c.args[0]) for c in ws.send.await_args_list]
    # No opening line → no directive, no response.create trigger; the assistant waits for the caller.
    assert not any("Первая реплика" in m.get("instructions", "") for m in sent)
    assert not any(m.get("type") == "response.create" for m in sent)
