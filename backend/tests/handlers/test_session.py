from unittest.mock import MagicMock

import pytest

from src.enums.assistant import FirstMessageModeEnum
from src.handlers.call_helpers.session import CallSessionManager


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
