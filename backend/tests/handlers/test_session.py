import base64
import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import orjson
import pytest
from tests.handlers._factories import make_call_handler

from src.enums.assistant import FirstMessageModeEnum
from src.handlers.call_helpers.constants import TIMEOUTS
from src.handlers.call_helpers.session import (
    BROWSER_AUDIO_FORMAT,
    TELEPHONY_AUDIO_FORMAT,
    build_openai_session_update,
    build_opening_line,
    build_yandex_session_update,
)
from src.handlers.call_helpers.state import CallState
from src.handlers.call_helpers.turn_engine import TurnEngine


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
    handler.call = SimpleNamespace(call_variables=None)
    handler._cp_push_session_update = AsyncMock()
    handler._cp_inject_call_facts = AsyncMock()
    handler._cp_await_session_ack = AsyncMock()
    return handler


def _config(
    recording_enabled: bool = False,
    recording_consent_message: str | None = None,
    first_message: str | None = None,
    first_message_mode: FirstMessageModeEnum = FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST,
):
    return SimpleNamespace(
        recording_enabled=recording_enabled,
        recording_consent_message=recording_consent_message,
        first_message=first_message,
        first_message_mode=first_message_mode,
    )


def test_initial_message_no_recording_no_greeting_returns_none():
    variables = None
    config = _config(first_message_mode=FirstMessageModeEnum.USER_SPEAKS_FIRST)
    assert build_opening_line(config, variables) is None


def test_initial_message_greeting_only():
    variables = None
    config = _config(first_message="Hello!")
    result = build_opening_line(config, variables)
    assert result == "Hello!"


def test_initial_message_consent_only_caller_speaks_first():
    variables = {"name": "Иван"}
    variables = None
    config = _config(
        recording_enabled=True,
        recording_consent_message="This call is recorded.",
        first_message_mode=FirstMessageModeEnum.USER_SPEAKS_FIRST,
    )
    result = build_opening_line(config, variables)
    assert result == "This call is recorded."


def test_initial_message_consent_plus_greeting_merged():
    variables = None
    config = _config(
        recording_enabled=True,
        recording_consent_message="This call is recorded.",
        first_message="Hello, how can I help?",
    )
    result = build_opening_line(config, variables)
    assert result == "This call is recorded. Hello, how can I help?"


def test_initial_message_consent_plus_greeting_caller_speaks_first():
    variables = None
    config = _config(
        recording_enabled=True,
        recording_consent_message="This call is recorded.",
        first_message="Hello, how can I help?",
        first_message_mode=FirstMessageModeEnum.USER_SPEAKS_FIRST,
    )
    result = build_opening_line(config, variables)
    assert result == "This call is recorded."


def test_initial_message_recording_disabled_ignores_consent():
    variables = None
    config = _config(
        recording_enabled=False,
        recording_consent_message="This call is recorded.",
        first_message="Hello!",
    )
    result = build_opening_line(config, variables)
    assert result == "Hello!"


def test_initial_message_recording_enabled_no_consent_text():
    variables = None
    config = _config(
        recording_enabled=True,
        recording_consent_message=None,
        first_message="Здравствуйте!",
    )
    result = build_opening_line(config, variables)
    assert result == "Здравствуйте!"


def test_initial_message_variable_substitution():
    variables = {"name": "Иван"}
    config = _config(first_message="Здравствуйте, {{name}}!")
    result = build_opening_line(config, variables)
    assert result == "Здравствуйте, Иван!"


def test_initial_message_variable_substitution_with_consent():
    variables = {"name": "Сергей"}
    config = _config(
        recording_enabled=True,
        recording_consent_message="Этот звонок записывается.",
        first_message="Здравствуйте, {{name}}!",
    )
    result = build_opening_line(config, variables)
    assert result == "Этот звонок записывается. Здравствуйте, Сергей!"


def test_initial_message_no_greeting_no_consent_caller_speaks_first():
    variables = None
    config = _config(
        first_message_mode=FirstMessageModeEnum.USER_SPEAKS_FIRST,
        first_message=None,
    )
    assert build_opening_line(config, variables) is None


@pytest.mark.parametrize("first_message", [None, ""], ids=["none", "empty"])
def test_initial_message_assistant_speaks_first_but_no_message(first_message):
    variables = None
    config = _config(
        first_message=first_message,
        first_message_mode=FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST,
    )
    assert build_opening_line(config, variables) is None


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
    handler = _real_handler(
        recording_enabled=True,
        recording_consent_message="Звонок записывается.",
        first_message="Здравствуйте!",
    )
    ws = AsyncMock()

    await handler._cp_open_session(ws)

    pushes = [{"instructions": c.args[2]} for c in handler._cp_push_session_update.await_args_list]
    sent = [orjson.loads(c.args[0]) for c in ws.send.await_args_list]
    # The opening push carries BASE PROMPT + the opening directive + the exact consent+greeting line.
    assert "BASE PROMPT" in pushes[0]["instructions"]
    assert "## Первая реплика" in pushes[0]["instructions"]
    assert "Звонок записывается. Здравствуйте!" in pushes[0]["instructions"]
    # A BARE response.create triggers the turn — no per-response instruction (the model would ignore it).
    triggers = [m for m in sent if m.get("type") == "response.create"]
    assert triggers == [{"type": "response.create"}]
    # The STORED prompt is never mutated — VAD enable / swap / reconnect must reuse the clean one.
    assert handler.system_message == "BASE PROMPT"


async def test_initialize_session_user_speaks_first_no_greeting_no_trigger():
    handler = _real_handler(first_message_mode=FirstMessageModeEnum.USER_SPEAKS_FIRST)
    ws = AsyncMock()

    await handler._cp_open_session(ws)

    pushed = [c.args[2] for c in handler._cp_push_session_update.await_args_list]
    sent = [orjson.loads(c.args[0]) for c in ws.send.await_args_list]
    # No opening line → no directive, no response.create trigger; the assistant waits for the caller.
    assert not any("Первая реплика" in p for p in pushed)
    assert not any(m.get("type") == "response.create" for m in sent)


async def test_a_long_greeting_is_never_cut_short_while_the_carrier_is_still_playing(monkeypatch):
    monkeypatch.setattr(
        "src.handlers.call.TIMEOUTS",
        replace(TIMEOUTS, PLAYBACK_DRAIN_SLACK=0.2, MARK_QUEUE_POLL_INTERVAL=0.01, GREETING_FINAL_GRACE=0.0),
    )
    handler = make_call_handler()
    handler.call_id = "greeting-long"
    handler.state = CallState()
    handler.provider_ws = AsyncMock()
    handler.turn = TurnEngine()
    # 0.5s of real mulaw greeting audio through the REAL accounting path — no hand-set playback fields.
    handler.turn.account_audio_out("greeting-item", base64.b64encode(b"\xff" * 4000).decode())
    handler.state.marks_pending = 20  # the carrier is still playing: it echoes nothing until fully drained
    handler._cp_enable_caller_vad = AsyncMock()

    started = time.monotonic()
    await handler._wait_for_greeting_playback_then_enable_vad()
    waited = time.monotonic() - started

    assert waited >= 0.5, f"VAD armed {waited:.2f}s in, over 0.5s of still-playing greeting"
    handler._cp_enable_caller_vad.assert_awaited_once()


async def test_a_stuck_mark_queue_does_not_hang_the_greeting_forever(monkeypatch):
    monkeypatch.setattr(
        "src.handlers.call.TIMEOUTS",
        replace(TIMEOUTS, PLAYBACK_DRAIN_SLACK=0.15, MARK_QUEUE_POLL_INTERVAL=0.01, GREETING_FINAL_GRACE=0.0),
    )
    handler = make_call_handler()
    handler.call_id = "greeting-stuck"
    handler.state = CallState()
    handler.turn = TurnEngine()
    handler.state.marks_pending = 5  # and nothing will ever acknowledge them
    handler.provider_ws = AsyncMock()
    handler._cp_enable_caller_vad = AsyncMock()

    await handler._wait_for_greeting_playback_then_enable_vad()

    (
        handler._cp_enable_caller_vad.assert_awaited_once(),
        (
            "no mark arrived for the whole stall window, so the queue is stuck rather than the greeting long — "
            "waiting forever would leave the caller unable to speak"
        ),
    )
