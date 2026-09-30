import asyncio
import base64
import json
import time
from dataclasses import replace
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import orjson
import pytest
from scripts.review_evaluation import extract_replay

from src.ai.agents.control_agent import CallerIntentEnum, ControlAction
from src.ai.control import ControlOutcome
from src.enums.telephony import EndCallReasonEnum, SpeakerEnum
from src.handlers.call_helpers import control_plane as control_plane_module
from src.handlers.call_helpers.caller_turn_engine import CallerTurnState, ScoreEndpoint
from src.handlers.call_helpers.constants import LIMITS, TIMEOUTS
from src.handlers.call_helpers.control_plane import CALLBACK_DONE_WHISPER, CALLBACK_NOT_TOLD_SUFFIX
from src.handlers.call_helpers.messages import MessageBuilder, MessageInput
from src.handlers.call_helpers.provider import WHISPER_PREFIX, is_recoverable_provider_error
from src.handlers.call_helpers.realtime_provider import OpenAIRealtimeProvider, YandexRealtimeProvider
from src.handlers.call_helpers.response_output import ResponsePurposeEnum
from src.handlers.call_helpers.state import HeardSourceEnum
from src.infrastructure.speechkit import SynthesizedSpeech
from src.integrations.base import IntegrationOutcome
from src.integrations.yclients.tools import BOOK_APPOINTMENT, FIND_AVAILABLE_SLOTS
from src.schemas.call import ActionOutcome, AssistantConfig, TeammateRef
from src.services.knowledge_backends import KbAnswer
from tests.handlers import _replay
from tests.handlers._replay import (
    _EMPTY_RESPONSE,
    _PCM24,
    _WEB_CHUNK,
    _audio,
    _caller_said,
    _delivery_leg,
    _drive_clock,
    _HangUpTape,
    _keep_session_open,
    _replay_config,
    _spoken,
    _Tape,
    _telephony_handler,
    _web_handler,
)
from tests.handlers._tool_catalog import offer_integrations
from tests.handlers._wire import context_before_directives, directed_requests

pytestmark = pytest.mark.usefixtures("replay_boundaries")


async def test_web_replay_forwards_bargein_resumes_and_answers_an_unoffered_tool_as_unknown():
    h = _web_handler(OpenAIRealtimeProvider())
    session_end = _keep_session_open(h)
    tool_result = asyncio.Event()
    follow_up = asyncio.Event()

    class ReplyTape(_Tape):
        async def send(self, message):
            await super().send(message)
            frame = orjson.loads(message)
            if frame.get("item", {}).get("call_id") == "c1":
                tool_result.set()
            if frame.get("type") == "response.create" and tool_result.is_set():
                follow_up.set()

        async def _iter(self):
            async for raw in super()._iter():
                if orjson.loads(raw).get("response", {}).get("id") == "response-C":
                    await asyncio.wait_for(follow_up.wait(), timeout=2)
                yield raw

    tape = ReplyTape(
        [
            {"type": "session.created"},
            {"type": "conversation.item.input_audio_transcription.completed", "transcript": "Здравствуйте"},
            {"type": "response.created", "response": {"id": "response-A"}},
            _audio("A", _WEB_CHUNK) | {"response_id": "response-A"},
            _audio("A", _WEB_CHUNK) | {"response_id": "response-A"},
            {"type": "input_audio_buffer.speech_started"},
            _audio("A", _WEB_CHUNK) | {"response_id": "response-A"},
            {"type": "input_audio_buffer.speech_stopped"},
            _audio("A", _WEB_CHUNK) | {"response_id": "response-A"},
            {"type": "response.created", "response": {"id": "response-B"}},
            _audio("B", _WEB_CHUNK) | {"response_id": "response-B"},
            {
                "type": "response.done",
                "response": {
                    "id": "response-B",
                    "output": [{"type": "function_call", "name": "end_call", "call_id": "c1", "arguments": "{}"}],
                },
            },
            {"type": "response.created", "response": {"id": "response-C"}},
            _audio("C", _WEB_CHUNK) | {"response_id": "response-C"},
        ]
    )
    h.provider_ws = tape

    await h.send_to_browser_from_openai()
    await h._cp_await_tail()
    await h.tool_runner.drain()

    audio = [c.args[0] for c in h.send_to_browser.call_args_list if c.args[0].get("type") == "audio"]
    assert [frame["item_id"] for frame in audio] == ["A", "A", "B", "C"]
    assert all(frame["audio"] == _WEB_CHUNK for frame in audio)

    assert tape.truncates() and tape.truncates()[0]["item_id"] == "A"
    assert not any(event["item_id"] == "C" for event in tape.truncates())
    assert any(c.args[0].get("type") == "transcript" for c in h.send_to_browser.call_args_list)
    assert h.state.finalized is False
    assert session_end.await_count == 1
    assert any(
        m.get("item", {}).get("call_id") == "c1" for m in tape.sent if m.get("type") == "conversation.item.create"
    )
    assert not any(c.args[0].get("type") == "call_ended" for c in h.send_to_browser.call_args_list)


async def test_web_replay_resumes_after_dropped_speech_stopped():
    h = _web_handler(OpenAIRealtimeProvider())
    tape = _Tape(
        [
            {"type": "session.created"},
            {"type": "response.created", "response": {"id": "response-A"}},
            _audio("A", _WEB_CHUNK) | {"response_id": "response-A"},
            {"type": "input_audio_buffer.speech_started"},
            _audio("A", _WEB_CHUNK) | {"response_id": "response-A"},
            {"type": "response.created", "response": {"id": "response-B"}},
            _audio("B", _WEB_CHUNK) | {"response_id": "response-B"},
        ]
    )
    h.provider_ws = tape

    await h.send_to_browser_from_openai()

    audio = [c.args[0]["audio"] for c in h.send_to_browser.call_args_list if c.args[0].get("type") == "audio"]
    assert len(audio) == 2
    assert h.turn.caller_speaking is False


COMMITTED_CAPTURES = ["yandex_capture_bargein.json"]


def _load_capture(name: str) -> list[dict]:
    path = Path(__file__).parent / "fixtures" / name
    if not path.exists():
        if name in COMMITTED_CAPTURES:
            pytest.fail(f"committed capture fixture missing: {name}")
        pytest.skip(f"capture fixture not recorded yet: {name} — run `check_realtime_conformance.py capture`")
    return orjson.loads(path.read_bytes())["events"]


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_replay_real_captured_yandex_session(tmp_path, leg, silent_line_synthesis):
    original = Path(__file__).parent / "fixtures" / "yandex_capture_bargein.json"
    events = _load_capture(original.name)
    capture = tmp_path / "replay.json"
    extract_replay(original, capture, 0, len(events), None)
    captured = orjson.loads(capture.read_bytes())["events"]
    assert captured == events
    h = _web_handler(YandexRealtimeProvider()) if leg == "web" else _telephony_handler()
    tape = _Tape(captured)
    h.provider_ws = tape
    if leg == "web":
        await h.send_to_browser_from_openai()
        sent = [c.args[0] for c in h.send_to_browser.call_args_list]
        assert any(m.get("type") == "audio" for m in sent)
        assert sum(1 for m in sent if m.get("type") == "transcript") >= 2
    else:
        await h.receive_from_provider()
        assert h.telephony.send_audio.await_count > 0
        assert _replay._telephony_spoken(h)
    assert tape.truncates()


async def test_telephony_replay_normalizes_forwards_and_discards_bargein_tail():
    h = _telephony_handler()
    tape = _HangUpTape(
        [
            {"type": "conversation.item.input_audio_transcription.completed", "transcript": "Здравствуйте"},
            {"type": "response.created", "response": {"id": "response-A"}},
            _audio("A", _PCM24) | {"response_id": "response-A"},
            {"type": "input_audio_buffer.speech_started"},
            _audio("A", _PCM24) | {"response_id": "response-A"},
            {"type": "response.created", "response": {"id": "response-B"}},
            _audio("B", _PCM24) | {"response_id": "response-B"},
        ],
        h.state,
    )
    h.provider_ws = tape

    await h.receive_from_provider()

    assert h.telephony.send_audio.await_count == 2
    assert tape.truncates() and tape.truncates()[0]["item_id"] == "A"
    h.telephony.send_clear.assert_awaited_once()
    forwarded = h.telephony.send_audio.await_args_list[0].args[1]
    assert forwarded != _PCM24
    h.finalize_call_once.assert_not_called()


_ERR_EMPTY_TEXT = {"type": "error", "error": {"code": "INVALID_ARGUMENT", "message": "Empty text"}}
_ERR_FATAL = {"type": "error", "error": {"code": "INTERNAL", "message": "boom"}}

PROVIDER_INTERNAL_ERROR = {
    "type": "error",
    "event_id": "78e3fcb9-168e-4249-897e-932bfe51b344",
    "error": {
        "message": "Internal error. (request id: 289b35bc-a094-4649-af78-f7467fa474bf)",
        "type": "server_error",
        "code": "internal_error",
        "event_id": "78e3fcb9-168e-4249-897e-932bfe51b344",
        "param": None,
    },
}


@pytest.mark.parametrize("drop", [True, False], ids=["dropped", "closed-cleanly"])
async def test_telephony_ends_the_call_after_its_audio_when_the_provider_session_goes(drop):
    for premature_finalization in (False, True):
        h = _telephony_handler()
        h.request_hangup = AsyncMock()
        if premature_finalization:
            h._cp_on_receive_fatal = h.finalize_call_once
        h.provider_ws = _Tape([_audio("A", _PCM24)], drop_at_end=drop)

        await h.receive_from_provider()

        assert h.telephony.send_audio.await_count == 1
        assert h.hangup_state.provider_error is not premature_finalization
        assert h.request_hangup.await_count == int(not premature_finalization)
        assert h.finalize_call_once.await_count == int(premature_finalization)


async def test_telephony_lets_a_goodbye_already_hanging_up_finish_when_the_provider_session_goes():
    h = _telephony_handler()
    h.request_hangup = AsyncMock()
    h.hangup_state.requested = True
    h.provider_ws = _Tape([_audio("A", _PCM24)], drop_at_end=True)

    await h.receive_from_provider()

    h.request_hangup.assert_not_awaited()
    h.finalize_call_once.assert_not_awaited()


async def test_telephony_recoverable_error_keeps_call_alive():
    h = _telephony_handler()
    h._maybe_recover_dead_turn = AsyncMock()
    h.request_hangup = AsyncMock()
    tape = _HangUpTape([_audio("A", _PCM24), _ERR_EMPTY_TEXT, _audio("B", _PCM24)], h.state)
    h.provider_ws = tape

    await h.receive_from_provider()

    assert h.telephony.send_audio.await_count == 2
    h.request_hangup.assert_not_called()
    h.finalize_call_once.assert_not_called()
    h._maybe_recover_dead_turn.assert_awaited()


async def test_telephony_fatal_error_ends_call():
    h = _telephony_handler()
    h.request_hangup = AsyncMock(side_effect=partial(setattr, h.hangup_state, "closing", True))
    tape = _Tape([_audio("A", _PCM24), _ERR_FATAL])
    h.provider_ws = tape

    await h.receive_from_provider()

    assert h.hangup_state.provider_error is True
    h.request_hangup.assert_awaited_once()


@pytest.mark.parametrize("drop", [True, False], ids=["dropped", "closed-cleanly"])
async def test_web_ends_the_call_after_its_audio_when_the_provider_session_goes(drop):
    h = _web_handler(OpenAIRealtimeProvider())
    h.provider_ws = _Tape([_audio("A", _WEB_CHUNK)], drop_at_end=drop)

    await h.send_to_browser_from_openai()

    frames = [c.args[0] for c in h.send_to_browser.call_args_list]
    assert [frame["type"] for frame in frames if frame["type"] in ("audio", "call_ended")] == ["audio", "call_ended"]
    assert [frame["reason"] for frame in frames if frame["type"] == "call_ended"] == ["provider_closed"]
    assert h.state.finalized is True


async def test_web_lets_an_end_already_under_way_finish_when_the_provider_session_goes():
    h = _web_handler(OpenAIRealtimeProvider())
    drained = asyncio.Event()

    async def goodbye_still_playing():
        await drained.wait()

    h._drain_assistant_audio = goodbye_still_playing
    goodbye = asyncio.create_task(h._end_browser_call("assistant_request"))
    await asyncio.sleep(0)
    h.provider_ws = _Tape([_audio("A", _WEB_CHUNK)], drop_at_end=True)
    pump = asyncio.create_task(h.send_to_browser_from_openai())
    for _ in range(20):
        await asyncio.sleep(0)

    assert not pump.done()
    drained.set()
    await asyncio.wait_for(asyncio.gather(goodbye, pump), 2)

    endings = [c.args[0]["reason"] for c in h.send_to_browser.call_args_list if c.args[0]["type"] == "call_ended"]
    assert endings == ["assistant_request"]
    assert h.state.finalized is True


async def test_web_teardown_stops_a_provider_closed_drain_once_the_caller_has_left(monkeypatch, caplog):
    monkeypatch.setattr(
        control_plane_module,
        "REALTIME_WS",
        replace(control_plane_module.REALTIME_WS, CLOSE_TIMEOUT=0.2),
    )
    h = _web_handler(OpenAIRealtimeProvider())
    tape = _Tape([_audio("A", base64.b64encode(b"\x01\x00" * 24000 * 10).decode())], drop_at_end=True)
    monkeypatch.setattr(control_plane_module, "connect_realtime_ws", AsyncMock(return_value=tape))
    draining = asyncio.Event()
    drain = h._drain_assistant_audio

    async def signalled_drain():
        draining.set()
        await drain()

    async def caller_leaves():
        await draining.wait()
        return orjson.dumps({"type": "end"}).decode()

    async def playing_until_cancelled(seconds):
        await asyncio.Event().wait()

    async def silence_monitor():
        await asyncio.Event().wait()

    async def max_duration(limit):
        await asyncio.Event().wait()

    h.clock.on_wait = playing_until_cancelled
    h._drain_assistant_audio = signalled_drain
    h.websocket.receive_text = AsyncMock(side_effect=caller_leaves)
    h.initialize_session = AsyncMock()
    h._silence_monitor_loop = silence_monitor
    h._max_duration_loop = max_duration
    h._record_session_cost = AsyncMock()

    await asyncio.wait_for(h.handle_session(), 3)

    assert draining.is_set()
    assert "provider drain timed out" not in caplog.text
    endings = [c.args[0]["reason"] for c in h.send_to_browser.call_args_list if c.args[0]["type"] == "call_ended"]
    assert endings == ["client_end"]


async def test_web_sends_exactly_one_call_ended_when_the_browser_ends_during_our_goodbye():
    h = _web_handler(OpenAIRealtimeProvider())
    drained = asyncio.Event()

    async def goodbye_still_playing():
        await drained.wait()

    h._drain_assistant_audio = goodbye_still_playing
    goodbye = asyncio.create_task(h._end_browser_call("assistant_request"))
    await asyncio.sleep(0)
    h.websocket.receive_text = AsyncMock(return_value=orjson.dumps({"type": "end"}).decode())

    await h.receive_from_browser()
    drained.set()
    await asyncio.wait_for(goodbye, 2)

    endings = [c.args[0]["reason"] for c in h.send_to_browser.call_args_list if c.args[0]["type"] == "call_ended"]
    assert endings == ["client_end"]


async def test_web_a_fatal_provider_error_drains_our_line_and_ends_the_call_once():
    h = _web_handler(OpenAIRealtimeProvider())
    drained = asyncio.Event()

    async def line_still_playing():
        await drained.wait()

    h._drain_assistant_audio = line_still_playing
    h.provider_ws = _Tape([_audio("A", _WEB_CHUNK), _ERR_FATAL])
    pump = asyncio.create_task(h.send_to_browser_from_openai())
    for _ in range(20):
        await asyncio.sleep(0)

    assert not pump.done() and not h.state.finalized
    drained.set()
    await asyncio.wait_for(pump, 2)

    frames = [c.args[0] for c in h.send_to_browser.call_args_list]
    assert [frame["type"] for frame in frames if frame["type"] in ("error", "call_ended")] == ["error", "call_ended"]
    assert [frame["reason"] for frame in frames if frame["type"] == "call_ended"] == ["provider_error"]
    assert h.state.finalized is True


async def test_web_recoverable_error_keeps_call_alive():
    h = _web_handler(OpenAIRealtimeProvider())
    session_end = _keep_session_open(h)
    h._maybe_recover_dead_turn = AsyncMock()
    tape = _Tape([_audio("A", _WEB_CHUNK), _ERR_EMPTY_TEXT, _audio("B", _WEB_CHUNK)])
    h.provider_ws = tape

    await h.send_to_browser_from_openai()

    assert h.state.finalized is False
    assert session_end.await_count == 1
    audio = [c.args[0] for c in h.send_to_browser.call_args_list if c.args[0].get("type") == "audio"]
    assert len(audio) == 2
    h._maybe_recover_dead_turn.assert_awaited()


async def test_web_fatal_error_finalizes():
    h = _web_handler(OpenAIRealtimeProvider())
    tape = _Tape([_audio("A", _WEB_CHUNK), _ERR_FATAL])
    h.provider_ws = tape

    await h.send_to_browser_from_openai()

    assert h.state.finalized is True
    assert any(c.args[0].get("type") == "error" for c in h.send_to_browser.call_args_list)


async def test_telephony_empty_text_loop_reconnects_and_resumes(monkeypatch):
    h = _telephony_handler()
    h._cp_play_reengagement = AsyncMock()
    h.assistant_config = _replay_config()
    h.realtime.connection_params = lambda _m: ("ws://fake", {})
    h.system_message = "BASE"
    h.state.messages = [MessageInput(speaker=SpeakerEnum.CALLER, content="расскажи о сервисе")]

    fresh = _HangUpTape([_audio("B", _PCM24)], h.state)
    h._cp_push_session_update = AsyncMock()
    monkeypatch.setattr("src.handlers.call_helpers.control_plane.connect_realtime_ws", AsyncMock(return_value=fresh))
    h.provider_ws = _Tape([_ERR_EMPTY_TEXT, _ERR_EMPTY_TEXT])

    await h.receive_from_provider()

    assert h.provider_ws is fresh
    assert h.debt.reconnects == 1
    assert h.telephony.send_audio.await_count == 1
    h.finalize_call_once.assert_not_called()


async def test_web_empty_text_loop_reconnects_and_resumes(monkeypatch):
    h = _web_handler(OpenAIRealtimeProvider())
    session_end = _keep_session_open(h)
    h._cp_play_reengagement = AsyncMock()
    h._cp_push_session_update = AsyncMock()
    h.assistant_config = _replay_config()
    h.realtime.connection_params = lambda _m: ("ws://fake", {})
    h.system_message = "BASE"
    h.state.messages = [MessageInput(speaker=SpeakerEnum.CALLER, content="расскажи о сервисе")]

    fresh = _Tape([_audio("B", _WEB_CHUNK)])
    h._cp_push_session_update = AsyncMock()
    monkeypatch.setattr("src.handlers.call_helpers.control_plane.connect_realtime_ws", AsyncMock(return_value=fresh))
    h.provider_ws = _Tape([_ERR_EMPTY_TEXT, _ERR_EMPTY_TEXT])

    await h.send_to_browser_from_openai()

    assert h.provider_ws is fresh and h.debt.reconnects == 1
    audio = [c.args[0] for c in h.send_to_browser.call_args_list if c.args[0].get("type") == "audio"]
    assert len(audio) == 1
    assert h.state.finalized is False
    assert session_end.await_count == 1


async def test_a_provider_state_complaint_does_not_kill_the_call():
    err = {"message": "Invalid request: illegal command FinalizeUserUtterance in state AGENT_PROCESSING"}
    assert is_recoverable_provider_error(err) is True


async def test_the_pump_keeps_reading_while_the_control_tail_runs():
    handler = _replay.make_web_handler()
    handler.send_to_browser = AsyncMock()
    queue: asyncio.Queue = asyncio.Queue()
    offered: dict[str, float] = {}
    processed: dict[str, float] = {}

    class QueueTape:
        state = SimpleNamespace(name="OPEN")

        async def send(self, message: str) -> None:
            pass

        def __aiter__(self):
            return self._iter()

        async def _iter(self):
            while True:
                item = await queue.get()
                if item is None:
                    return
                yield item

    async def producer() -> None:
        await queue.put(orjson.dumps({"type": "response.done", "response": {"output": []}}).decode())
        await asyncio.sleep(0.05)
        offered["speech_started"] = time.monotonic()
        await queue.put(orjson.dumps({"type": "input_audio_buffer.speech_started"}).decode())
        await asyncio.sleep(0.8)
        await queue.put(None)

    async def slow_tail(*args, **kwargs) -> None:
        await asyncio.sleep(0.5)

    original = handler._handle_openai_message

    async def timed(response: dict) -> None:
        if response.get("type") == "input_audio_buffer.speech_started":
            processed["speech_started"] = time.monotonic()
        await original(response)

    handler._cp_apply_control_tail = slow_tail
    handler._handle_openai_message = timed
    handler.provider_ws = QueueTape()

    await asyncio.gather(handler.send_to_browser_from_openai(), producer())

    delay = processed["speech_started"] - offered["speech_started"]
    assert delay < 0.1


async def test_every_turn_in_a_real_healthy_session_is_acked_so_the_ladder_stays_quiet():
    capture = json.loads((Path(__file__).parent / "fixtures" / "yandex_capture_bargein.json").read_text())
    events = capture if isinstance(capture, list) else capture.get("events", capture.get("frames", []))
    inbound = [
        e
        for e in events
        if isinstance(e, dict)
        and (e.get("type") or "").startswith(("response.", "input_audio_buffer.", "conversation."))
    ]
    turns = sum(1 for e in inbound if e.get("type") == "input_audio_buffer.speech_stopped")
    acks = sum(1 for e in inbound if e.get("type") == "response.created")
    assert turns and acks
    assert acks >= turns

    handler = _web_handler(OpenAIRealtimeProvider())
    handler._cp_play_reengagement = AsyncMock(return_value=True)
    handler._cp_enable_caller_vad = AsyncMock()
    tape = _Tape(inbound)
    handler.provider_ws = tape

    async for raw in tape:
        await handler._cp_dispatch_provider_event(raw)
        await handler._cp_tick_response_debt()

    await handler._cp_await_tail()
    assert not [m for m in tape.sent if m.get("type") == "response.create"]
    assert handler._reconnect_requested is False
    handler._cp_play_reengagement.assert_not_awaited()


async def test_a_spurious_empty_response_does_not_re_prompt_an_answered_turn():
    h = _web_handler(OpenAIRealtimeProvider())
    h._cp_play_reengagement = AsyncMock(return_value=True)
    tape = _Tape(
        [
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            {"type": "response.created"},
            _audio("A", _WEB_CHUNK),
            _spoken("Хорошо, записываю вас на маникюр. На какое время?"),
            _EMPTY_RESPONSE,
        ]
    )
    h.provider_ws = tape

    await h.send_to_browser_from_openai()
    await h._cp_await_tail()

    assert not [m for m in tape.sent if m.get("type") == "response.create"]


async def test_a_new_caller_turn_reopens_the_dead_turn_ladder():
    h = _web_handler(OpenAIRealtimeProvider())
    session_end = _keep_session_open(h)
    h._cp_play_reengagement = AsyncMock(return_value=True)
    tape = _Tape(
        [
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            _audio("A", _WEB_CHUNK),
            _spoken("Хорошо, записываю."),
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            _caller_said("а во сколько вы работаете?"),
            _EMPTY_RESPONSE,
        ]
    )
    h.provider_ws = tape

    await h.send_to_browser_from_openai()
    await h._cp_await_tail()

    assert [m for m in tape.sent if m.get("type") == "response.create"]
    assert session_end.await_count == 1


async def test_a_tool_only_response_does_not_count_as_answering_the_caller():
    h = _web_handler(OpenAIRealtimeProvider())
    h._cp_play_reengagement = AsyncMock(return_value=True)
    tape = _Tape(
        [
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            {
                "type": "response.done",
                "response": {
                    "output": [{"type": "function_call", "name": "end_call", "call_id": "c1", "arguments": "{}"}]
                },
            },
        ]
    )
    h.provider_ws = tape

    await h.send_to_browser_from_openai()
    await h._cp_await_tail()

    assert h.debt.answered_turn != h._cp_caller_turns


async def test_a_barged_in_answer_does_not_settle_the_turn_the_caller_moved_to():
    h = _web_handler(OpenAIRealtimeProvider())
    h.clock.advance(1)
    h._cp_play_reengagement = AsyncMock(return_value=True)
    tape = _Tape(
        [
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            {"type": "response.created"},
            _audio("A", _WEB_CHUNK),
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            _caller_said("нет, лучше на среду"),
            _spoken("…записываю вас на"),
            _EMPTY_RESPONSE,
        ]
    )
    h.provider_ws = tape

    async for raw in tape:
        await h._cp_dispatch_provider_event(raw)
        h.clock.advance(0.05)
    await h._cp_await_tail()
    assert h.debt.answered_turn != h._cp_caller_turns
    assert h.debt.owed_since > h.turn.last_audio_out_monotonic
    h.clock.advance(TIMEOUTS.PROVIDER_QUIET_DEADLINE + 1)
    await h._cp_tick_response_debt()

    assert [m for m in tape.sent if m.get("type") == "response.create"]


async def test_noise_over_an_answer_never_makes_the_assistant_repeat_itself():
    h = _web_handler(OpenAIRealtimeProvider())
    h._cp_play_reengagement = AsyncMock(return_value=True)
    tape = _Tape(
        [
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            _caller_said("а сколько это стоит"),
            {"type": "response.created"},
            _audio("A", _WEB_CHUNK),
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            _spoken("У нас три тарифа: «Росток» — 9 900 рублей в месяц."),
            _EMPTY_RESPONSE,
        ]
    )
    h.provider_ws = tape

    await h.send_to_browser_from_openai()
    await h._cp_await_tail()

    assert not [m for m in tape.sent if m.get("type") == "response.create"]
    spoken = [m.content for m in h.state.messages if m.speaker is SpeakerEnum.ASSISTANT]
    assert len(spoken) == 1
    assert spoken == [""]
    assert next(m for m in h.state.messages if m.speaker is SpeakerEnum.ASSISTANT).interrupted


async def _resolved(value: str) -> str:
    return value


def _attach_store(h, store_id: str | None) -> None:
    if hasattr(h, "dispatcher") and h.dispatcher is not None:
        h.dispatcher.vector_store_id = store_id
    else:
        h.tools_executor.dispatcher = SimpleNamespace(vector_store_id=store_id, read_tool_defs=[], generation=0)


def _delivery_tape(chunk: str, noise: bool, cut_in: bool, audible: bool, trailing_empty: bool) -> list[dict]:
    events: list[dict] = [
        {"type": "input_audio_buffer.speech_started"},
        {"type": "input_audio_buffer.speech_stopped"},
        _caller_said("а сколько это стоит"),
        {"type": "response.created"},
    ]
    if audible:
        events.append(_audio("A", chunk))
    if noise:
        events += [{"type": "input_audio_buffer.speech_started"}, {"type": "input_audio_buffer.speech_stopped"}]
    if cut_in:
        events += [
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            _caller_said("нет, лучше про сроки"),
        ]
    events.append(_spoken("У нас три тарифа: «Росток» — 9 900 рублей в месяц.") if audible else _EMPTY_RESPONSE)
    if trailing_empty:
        events.append(_EMPTY_RESPONSE)
    return events


@pytest.mark.parametrize("leg", ["web", "telephony"])
@pytest.mark.parametrize("noise", [False, True])
@pytest.mark.parametrize("cut_in", [False, True])
@pytest.mark.parametrize("audible", [False, True])
@pytest.mark.parametrize("trailing_empty", [False, True])
async def test_a_reprompt_is_owed_exactly_when_the_last_real_caller_turn_went_unanswered(
    leg: str,
    noise: bool,
    cut_in: bool,
    audible: bool,
    trailing_empty: bool,
):
    real_caller_turns = 2 if cut_in else 1
    answered_turn = 1 if audible else 0
    spoken_answers = 1 if audible else 0
    owed = answered_turn < real_caller_turns

    h, chunk, spoken_texts = _delivery_leg(leg)
    h._cp_play_reengagement = AsyncMock(return_value=True)
    clock = _drive_clock(h)
    tape = _Tape(_delivery_tape(chunk, noise, cut_in, audible, trailing_empty))
    h.provider_ws = tape

    response_turn = None
    async for raw in tape:
        await h._cp_dispatch_provider_event(raw)
        if orjson.loads(raw)["type"] == "response.created":
            response_turn = h._cp_response_turn
        clock.advance(0.05)
    await h._cp_await_tail()
    clock.advance(TIMEOUTS.PROVIDER_QUIET_DEADLINE + 1.0)
    await h._cp_tick_response_debt()

    assert response_turn is not None
    assert h.debt.answered_turn <= response_turn
    reprompts = [m for m in tape.sent if m.get("type") == "response.create"]
    assert bool(reprompts) is owed
    assert len(reprompts) <= 1
    spoken = spoken_texts(h)
    assert len(spoken) == spoken_answers


@pytest.mark.parametrize("leg", ["web", "telephony"])
@pytest.mark.parametrize(
    "error",
    [
        PROVIDER_INTERNAL_ERROR,
        {"type": "error", "error": {"message": "Runtime error: 503: null", "type": "server_error", "code": None}},
    ],
    ids=["structured-internal", "legacy-503"],
)
async def test_transient_provider_reconnect_preserves_context_and_write_receipts(
    leg,
    error,
    assistant_config_factory,
    monkeypatch,
):
    h, _chunk, texts = _delivery_leg(leg)
    session_end = _keep_session_open(h) if leg == "web" else None
    h.realtime = YandexRealtimeProvider()
    h.assistant_config = assistant_config_factory(enabled_integration_connection_ids=[uuid4()])
    h.system_message = "Отвечай только по подтверждённым данным филиала"
    dispatcher = h._cp_tool_dispatcher
    dispatcher.ctx = replace(dispatcher.ctx, assistant_config=h.assistant_config, test_mode=False)
    monkeypatch.setattr(dispatcher, "check_knowledge", AsyncMock(return_value=False))
    monkeypatch.setattr(dispatcher, "_integration_tool_definitions", AsyncMock(return_value=[BOOK_APPOINTMENT]))
    monkeypatch.setattr(dispatcher, "_mcp_tool_definitions", AsyncMock(return_value=[]))
    readback = "Анна, телефон 000 123 45 67, первое мая в 11:00. Всё верно?"
    h.state.messages.extend(
        [
            MessageInput(speaker=SpeakerEnum.CALLER, content="Я из компании Север, нужна запись для Анны"),
            MessageBuilder.assistant_message(readback),
            MessageInput(speaker=SpeakerEnum.CALLER, content="Да, и подскажите адрес филиала"),
        ]
    )
    h._cp_on_accepted_caller_turn()
    h._cp_play_reengagement = AsyncMock(return_value=True)
    old = _Tape([error])
    h.provider_ws = old
    await h._cp_push_active_config()
    arguments = {"service_id": 42, "datetime": "2027-05-01T11:00:00", "phone": "+70001234567", "fullname": "Анна"}
    bookings = []
    outcome = IntegrationOutcome.written("Запись сохранена", "appointment-73")

    async def book(**kwargs):
        bookings.append((kwargs["workspace_id"], kwargs["enabled_connection_ids"], kwargs["arguments"]))
        return outcome

    monkeypatch.setattr("src.handlers.call_helpers.tool_dispatch.dispatch_integration_tool", book)
    assert (
        await dispatcher.execute_integration_tool(
            BOOK_APPOINTMENT.name,
            arguments,
            dispatcher.generation,
            lambda: h.provider_ws is old,
        )
        == outcome
    )
    history = [message.content for message in h.state.messages]
    ledger = dispatcher.ledger
    answer = "Наш филиал находится на Садовой улице, дом десять."
    fresh = _recovery_tape(_PCM24, answer)
    connect = AsyncMock(return_value=fresh)
    monkeypatch.setattr(control_plane_module, "connect_realtime_ws", connect)

    await h._cp_pump_provider()
    await h._cp_await_tail()
    await h._cp_drain_history()

    connect.assert_awaited_once()
    assert h.provider_ws is fresh and old.state.name == "CLOSED"
    assert not h.state.finalized and not h._reconnect_requested
    assert session_end is None or session_end.await_count == 1
    config = next(event["session"] for event in fresh.sent if event["type"] == "session.update")
    assert h.system_message in config["instructions"]
    restored = [
        event["item"]["content"][0]["text"] for event in fresh.sent if event["type"] == "conversation.item.create"
    ]
    restored_history = "\n".join(restored)
    positions = [restored_history.index(message) for message in history]
    assert positions == sorted(positions)
    assert sum(event["type"] == "response.create" for event in fresh.sent) == 1
    assert texts(h) == [readback, answer]
    assert _delivered_audio_count(leg, h) == 1
    dispatcher = h._cp_tool_dispatcher
    assert dispatcher.ledger is ledger
    assert (
        await dispatcher.execute_integration_tool(
            BOOK_APPOINTMENT.name,
            arguments,
            dispatcher.generation,
            lambda: h.provider_ws is fresh,
        )
        == outcome
    )
    assert bookings == [
        (
            h.assistant_config.workspace_id,
            h.assistant_config.enabled_integration_connection_ids,
            arguments,
        )
    ]
    assert ledger.writes == 1 and not ledger.pending


@pytest.mark.parametrize("leg", ["web", "telephony"])
@pytest.mark.parametrize("failure", ["budget", "connect", "configure"])
async def test_transient_provider_recovery_ends_when_unavailable(leg, failure, monkeypatch):
    h, _chunk, _texts = _delivery_leg(leg)
    h.realtime = YandexRealtimeProvider()
    h._cp_play_reengagement = AsyncMock(return_value=True)
    h.provider_ws = _Tape([PROVIDER_INTERNAL_ERROR])
    fresh = _Tape([])
    connect = AsyncMock(return_value=fresh)
    monkeypatch.setattr(control_plane_module, "connect_realtime_ws", connect)
    if failure == "budget":
        connect.side_effect = [_Tape([PROVIDER_INTERNAL_ERROR]) for _ in range(LIMITS.MAX_CONSECUTIVE_RECONNECTS)]
    elif failure == "connect":
        connect.side_effect = OSError("provider unavailable")
    else:
        monkeypatch.setattr(fresh, "send", AsyncMock(side_effect=ConnectionError("config rejected")))

    await h._cp_pump_provider()

    attempts = LIMITS.MAX_CONSECUTIVE_RECONNECTS if failure == "budget" else 1
    assert connect.await_count == attempts
    assert h.debt.reconnects == attempts
    assert not h._reconnect_requested
    assert _delivered_audio_count(leg, h) == 0
    if failure != "budget":
        assert h.provider_ws is None
    if failure == "configure":
        assert fresh.state.name == "CLOSED"
    if leg == "web":
        assert h.state.finalized
        frames = [call.args[0] for call in h.send_to_browser.await_args_list]
        assert sum(frame["type"] == ("error" if failure == "budget" else "call_ended") for frame in frames) == 1
        if failure != "budget":
            assert next(frame for frame in frames if frame["type"] == "call_ended")["reason"] == "reconnect_failed"
    elif failure == "budget":
        assert h.hangup_state.provider_error and h.hangup_state.requested
    else:
        h.finalize_call_once.assert_awaited_once()
    if leg == "telephony":
        assert h._determine_end_call_reason() == EndCallReasonEnum.ERROR


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_the_debt_ladder_never_gives_up_on_a_session_the_reconnect_is_replacing(leg, monkeypatch):
    h, _chunk, _texts = _delivery_leg(leg)
    h.realtime = YandexRealtimeProvider()
    h._cp_caller_turns = 1
    replaced = _Tape([PROVIDER_INTERNAL_ERROR])
    h.provider_ws = replaced
    h._cp_contaminated_ws = replaced
    h._cp_apply_end = AsyncMock()
    h._cp_play_prepared_reengagement = AsyncMock(return_value=True)
    monkeypatch.setattr(
        control_plane_module,
        "synthesize_timed_line",
        AsyncMock(return_value=SynthesizedSpeech(b"\x00\x00", ())),
    )

    async def bridge_while_the_ladder_ticks(text, source, purpose):
        await h._cp_tick_response_debt()
        return True

    h._cp_play_reengagement = AsyncMock(side_effect=bridge_while_the_ladder_ticks)
    fresh = _Tape([])
    connect = AsyncMock(return_value=fresh)
    monkeypatch.setattr(control_plane_module, "connect_realtime_ws", connect)

    await h._cp_pump_provider()

    h._cp_play_reengagement.assert_awaited_once()
    h._cp_play_prepared_reengagement.assert_not_awaited()
    h._cp_apply_end.assert_not_awaited()
    connect.assert_awaited_once()
    assert h.provider_ws is fresh and replaced.state.name == "CLOSED"


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_a_reconnect_replays_an_untold_callback_fact_as_the_whisper_it_was(leg, monkeypatch):
    h, _chunk, _texts = _delivery_leg(leg)
    h.realtime = YandexRealtimeProvider()
    h._cp_play_reengagement = AsyncMock(return_value=False)
    h.provider_ws = _Tape([])
    booked = CALLBACK_DONE_WHISPER.format(when="26.09 в 15:00")
    await h._cp_callback_notice("Перезвоню вам завтра в 15:00.", booked)
    h.provider_ws = _Tape([PROVIDER_INTERNAL_ERROR])
    fresh = _Tape([])
    monkeypatch.setattr(control_plane_module, "connect_realtime_ws", AsyncMock(return_value=fresh))

    await h._cp_pump_provider()

    assert h.provider_ws is fresh
    restored = [
        event["item"]["content"][0]["text"] for event in fresh.sent if event["type"] == "conversation.item.create"
    ]
    assert restored == [f"{WHISPER_PREFIX} {booked}{CALLBACK_NOT_TOLD_SUFFIX}"]


async def test_a_reconnect_replays_a_supervisor_hint_where_it_was_given(monkeypatch):
    h = _telephony_handler()
    h._cp_play_reengagement = AsyncMock(return_value=True)
    hint = "Предложи клиенту запись на субботу со скидкой."
    h.state.messages = [
        MessageInput(speaker=SpeakerEnum.CALLER, content="Хочу записаться на стрижку"),
        MessageBuilder.whisper_message(hint),
        MessageBuilder.assistant_message("Конечно! На какой день вас записать?"),
        MessageInput(speaker=SpeakerEnum.CALLER, content="На субботу"),
    ]
    h._cp_caller_turns = 2
    h._cp_mark_turn_answered(1)
    h.provider_ws = _Tape([PROVIDER_INTERNAL_ERROR])
    fresh = _Tape([])
    monkeypatch.setattr(control_plane_module, "connect_realtime_ws", AsyncMock(return_value=fresh))

    await h._cp_pump_provider()

    restored = [
        event["item"]["content"][0]["text"] for event in fresh.sent if event["type"] == "conversation.item.create"
    ]
    assert restored == [
        "Хочу записаться на стрижку",
        f"{WHISPER_PREFIX} {hint}",
        "Конечно! На какой день вас записать?",
        "На субботу",
    ]


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_the_fresh_session_connects_while_the_reconnect_bridge_plays(leg, monkeypatch):
    h, _chunk, _texts = _delivery_leg(leg)
    h.realtime = YandexRealtimeProvider()
    h._cp_caller_turns = 1
    h.provider_ws = _Tape([PROVIDER_INTERNAL_ERROR])
    fresh = _Tape([])
    connect = AsyncMock(return_value=fresh)
    monkeypatch.setattr(control_plane_module, "connect_realtime_ws", connect)
    connects_seen_by_the_bridge = []

    async def bridge(text, source, purpose):
        await asyncio.sleep(0)
        connects_seen_by_the_bridge.append(connect.await_count)
        return True

    h._cp_play_reengagement = AsyncMock(side_effect=bridge)

    await h._cp_pump_provider()

    assert connects_seen_by_the_bridge == [1]
    assert h.provider_ws is fresh


async def test_a_goodbye_that_starts_during_the_reconnect_bridge_is_not_cut_by_the_replaced_session(monkeypatch):
    h = _telephony_handler()
    h._cp_caller_turns = 1
    replaced = _Tape([PROVIDER_INTERNAL_ERROR])
    h.provider_ws = replaced

    async def bridge_while_the_call_winds_down(text, source, purpose):
        await asyncio.sleep(0)
        h.hangup_state.requested = True
        return True

    h._cp_play_reengagement = AsyncMock(side_effect=bridge_while_the_call_winds_down)
    abandoned = _Tape([])
    monkeypatch.setattr(control_plane_module, "connect_realtime_ws", AsyncMock(return_value=abandoned))

    await h._cp_pump_provider()

    h._cp_play_reengagement.assert_awaited_once()
    h.finalize_call_once.assert_not_awaited()
    assert h.provider_ws is None and replaced.state.name == "CLOSED"
    assert abandoned.state.name == "CLOSED" and abandoned.sent == []


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_the_host_tells_the_engine_how_long_the_caller_is_still_listening(leg: str):
    h, _chunk, _texts = _delivery_leg(leg)
    clock = _drive_clock(h)
    h.turn.last_assistant_item = "A"
    h.turn.response_start_monotonic = clock.now()
    h.turn.response_audio_bytes = int(h._cp_bytes_per_ms * 1000)

    h._cp_hold_through_playback()

    assert h.turn.still_reaching_the_caller()
    h.turn.on_response_done()
    clock.advance(0.4)
    assert h.turn.on_speech_started()


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_an_empty_text_flake_is_never_mistaken_for_a_5xx_and_never_spends_the_reconnect(leg: str):
    h, _chunk, _texts = _delivery_leg(leg)
    h._cp_play_reengagement = AsyncMock(return_value=True)
    tape = _Tape(
        [
            {
                "type": "error",
                "error": {
                    "message": "INVALID_ARGUMENT: Empty text, internal_id=a06cfe9a&request_id=ai-rt-1a53503f",
                    "type": "server_error",
                },
            }
        ]
    )
    h.provider_ws = tape

    async for raw in tape:
        await h._cp_dispatch_provider_event(raw)

    assert h._reconnect_requested is False
    assert h.state.finalized is False


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_a_denial_is_caught_in_the_text_stream_before_its_audio_reaches_the_caller(leg: str):
    h, _chunk, _texts = _delivery_leg(leg)
    _attach_store(h, "vs-1")
    h._cp_kb_prefetch = asyncio.create_task(_resolved("Стрижка — 2 500 ₽"))
    await asyncio.sleep(0.01)
    for delta in ["Точно ", "не подскажу. ", "Могу помочь с чем-то ещё?"]:
        h._cp_on_text_delta(delta, frozenset({"end_call"}))

    assert h.turn.denial_suppressed is True
    assert h.turn.is_audio_dropped("A") is True


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_a_real_answer_is_never_suppressed(leg: str):
    h, _chunk, _texts = _delivery_leg(leg)
    _attach_store(h, "vs-1")
    for delta in ["У нас три тарифа: ", "«Росток» — 9 900 рублей в месяц."]:
        h._cp_on_text_delta(delta, frozenset({"end_call"}))

    assert h.turn.denial_suppressed is False
    assert h.turn.is_audio_dropped("A") is False


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_an_assistant_without_a_knowledge_base_never_suppresses_a_denial(leg: str):
    h, _chunk, _texts = _delivery_leg(leg)
    _attach_store(h, None)
    for delta in ["Точно ", "не подскажу."]:
        h._cp_on_text_delta(delta, frozenset({"end_call"}))

    assert h.turn.denial_suppressed is False


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_an_empty_prefetch_is_reconciled_after_the_denial_is_safely_suppressed(leg: str):
    h, _chunk, _texts = _delivery_leg(leg)
    _attach_store(h, "vs-1")
    h._cp_kb_prefetch = asyncio.create_task(_resolved(""))
    await asyncio.sleep(0.01)
    for delta in ["Точно ", "не подскажу."]:
        h._cp_on_text_delta(delta, frozenset({"end_call"}))

    assert h.turn.denial_suppressed is True
    assert h.turn.is_audio_dropped("A") is True


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_a_denial_over_a_store_that_answers_is_suppressed(leg: str):
    h, _chunk, _texts = _delivery_leg(leg)
    _attach_store(h, "vs-1")
    h._cp_kb_prefetch = asyncio.create_task(_resolved("Стрижка — 2 500 ₽"))
    await asyncio.sleep(0.01)
    for delta in ["Точно ", "не подскажу."]:
        h._cp_on_text_delta(delta, frozenset({"end_call"}))

    assert h.turn.denial_suppressed is True


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_an_in_flight_prefetch_cannot_let_a_possible_wrong_denial_escape(leg: str):
    h, _chunk, _texts = _delivery_leg(leg)
    _attach_store(h, "vs-1")
    h._cp_kb_prefetch = asyncio.create_task(asyncio.sleep(5, result="Стрижка — 2 500 ₽"))
    for delta in ["Точно ", "не подскажу."]:
        h._cp_on_text_delta(delta, frozenset({"end_call"}))
    h._cp_kb_prefetch.cancel()

    assert h.turn.denial_suppressed is True
    assert h.turn.is_audio_dropped("A") is True


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_the_caller_can_barge_in_over_an_off_band_answer(leg: str):
    h, _chunk, _texts = _delivery_leg(leg)
    _attach_store(h, "vs-1")
    h._cp_self_speech = "Стрижка стоит 1500 рублей."

    h._cp_on_caller_turn()

    assert h._cp_self_speech_aborted is True
    assert h._cp_playback_stopped is True


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_a_new_caller_turn_drops_stale_kb_evidence_before_the_next_denial(leg: str):
    h, _chunk, _texts = _delivery_leg(leg)
    _attach_store(h, "vs-1")
    h._cp_kb_prefetch = asyncio.create_task(_resolved("Стрижка — 1500 ₽"))
    await asyncio.sleep(0.01)

    h._cp_launch_kb_prefetch("а сколько стоит окрашивание")

    assert h._cp_kb_has_an_answer() is False
    h._cp_kb_prefetch.cancel()


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_one_caller_turn_gets_exactly_one_answer_even_when_the_provider_offers_two(leg: str):
    h, chunk, spoken_texts = _delivery_leg(leg)
    h._cp_play_reengagement = AsyncMock(return_value=True)
    clock = _drive_clock(h)
    tape = _Tape(
        [
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            _caller_said("расскажите про тарифы"),
            {"type": "response.created"},
            _audio("A", chunk),
            _spoken("У нас три тарифа: «Росток» — 9 900 рублей в месяц."),
            {"type": "response.created"},
            _audio("B", chunk),
            _spoken("Первый тариф — «Росток» за 9 900 рублей в месяц."),
        ]
    )
    h.provider_ws = tape

    async for raw in tape:
        await h._cp_dispatch_provider_event(raw)
        clock.advance(0.05)
    await h._cp_await_tail()

    assert len(spoken_texts(h)) == 1
    assert tape.truncates()


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_a_stream_that_dies_mid_answer_is_rescued_with_a_continue_re_drive(leg: str):
    h, chunk, _spoken = _delivery_leg(leg)
    h._cp_play_reengagement = AsyncMock(return_value=True)
    clock = _drive_clock(h)
    tape = _Tape(
        [
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            _caller_said("Расскажите про тарифы?"),
            {"type": "response.created"},
            _audio("A", chunk),
        ]
    )
    h.provider_ws = tape

    async for raw in tape:
        await h._cp_dispatch_provider_event(raw)
        clock.advance(0.05)
    clock.advance(TIMEOUTS.MIDSTREAM_STALL_DEADLINE + 1.0)
    await h._cp_tick_response_debt()

    redrives = directed_requests(tape.sent)
    assert len(redrives) == 1
    assert "оборвался" in redrives[0]
    assert h.turn.response_in_flight is False
    assert h.debt.owed_since > 0


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_a_healthy_streaming_response_is_never_mistaken_for_a_stall(leg: str):
    h, chunk, _spoken = _delivery_leg(leg)
    clock = _drive_clock(h)
    tape = _Tape(
        [
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            _caller_said("Расскажите про тарифы?"),
            {"type": "response.created"},
            _audio("A", chunk),
        ]
    )
    h.provider_ws = tape

    async for raw in tape:
        await h._cp_dispatch_provider_event(raw)
        clock.advance(0.05)
    clock.advance(TIMEOUTS.MIDSTREAM_STALL_DEADLINE - 2.0)
    await h._cp_tick_response_debt()

    assert [m for m in tape.sent if m.get("type") == "response.create"] == []
    assert h.turn.response_in_flight is True


def _recovery_tape(chunk, answer):
    done = _spoken(answer)
    done["response"]["id"] = "resp_replacement"
    return _Tape(
        [
            {"type": "response.created", "response": {"id": "resp_replacement"}},
            {"type": "response.output_text.delta", "response_id": "resp_replacement", "delta": answer},
            _audio("item_replacement", chunk) | {"response_id": "resp_replacement"},
            done,
        ]
    )


def _delivered_audio_count(leg, handler):
    if leg == "web":
        return sum(call.args[0].get("type") == "audio" for call in handler.send_to_browser.call_args_list)
    return handler.telephony.send_audio.await_count


@pytest.mark.parametrize("leg", ["web", "telephony"])
@pytest.mark.parametrize("delivered", [False, True])
@pytest.mark.parametrize("compliant", [False, True])
async def test_a_reconnected_failed_route_preserves_the_terminal_reply_contract(
    leg,
    delivered,
    compliant,
    assistant_config_factory,
    monkeypatch,
):
    h, chunk, texts = _delivery_leg(leg)
    h.assistant_config = assistant_config_factory()
    dispatcher = h._cp_tool_dispatcher
    dispatcher.ctx = replace(dispatcher.ctx, assistant_config=h.assistant_config)
    if leg == "telephony":
        h.call.called_number = "+74951234567"
        h.call.outgoing_number = "+79991234567"
    h._cp_on_accepted_caller_turn()
    h.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content="Сколько стоят тринадцать лицензий?"))
    h._cp_route_repaired_turn = h._cp_caller_turns
    failure = control_plane_module.ROUTE_UNAVAILABLE_LINE
    if delivered:
        h.state.messages.append(MessageBuilder.assistant_message(failure))
        h._cp_mark_turn_answered(h._cp_caller_turns)
    old = _Tape([])
    h.provider_ws = h._cp_contaminated_ws = old
    h._cp_play_reengagement = AsyncMock(return_value=True)
    fresh = _recovery_tape(chunk, failure if compliant else "Лицензия стоит 4500 рублей. Передам вопрос менеджеру.")
    monkeypatch.setattr(control_plane_module, "connect_realtime_ws", AsyncMock(return_value=fresh))

    await h._cp_reconnect_session()

    assert h.provider_ws is fresh
    assert not h.state.finalized
    requests = [event for event in fresh.sent if event["type"] == "response.create"]
    if delivered:
        assert requests == []
        h._cp_play_reengagement.assert_not_awaited()
    else:
        assert requests == [{"type": "response.create", "response": {"tool_choice": "none"}}]
        assert failure in directed_requests(fresh.sent)[0]
    async for raw in fresh:
        await h._cp_dispatch_provider_event(raw)
        h.clock.advance(0.4)
    await h._cp_await_tail()
    await h._cp_drain_history()

    assert texts(h) == ([failure] if delivered or compliant else [])
    assert _delivered_audio_count(leg, h) == int(not delivered and compliant)
    assert (h.debt.answered_turn == h._cp_caller_turns) is (delivered or compliant)
    assert "4500" not in h._build_conversation_transcript()
    assert not h._reconnect_requested


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_a_fabricated_tool_result_without_evidence_answers_only_from_fresh_context(
    leg,
    assistant_config_factory,
    monkeypatch,
):
    h, chunk, texts = _delivery_leg(leg)
    if leg == "telephony":
        h.call.called_number = "+74951234567"
        h.call.outgoing_number = "+79991234567"
    h.assistant_config = assistant_config_factory()
    h._cp_tool_dispatcher.ctx = replace(h._cp_tool_dispatcher.ctx, assistant_config=h.assistant_config)
    h._cp_play_reengagement = AsyncMock(return_value=True)
    clock = _drive_clock(h)
    prefix = "Сейчас проверю доступные окна."
    fabricated = ' <tool_result>{"slots":["10:00"]}</tool_result> Свободно в 10:00.'
    question = "Есть завтра свободное время на стрижку?"
    done = _spoken(prefix + fabricated)
    done["response"]["id"] = "resp_fabricated"
    tape = _Tape(
        [
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            _caller_said(question),
            {"type": "response.created", "response": {"id": "resp_fabricated"}},
            {"type": "response.output_text.delta", "response_id": "resp_fabricated", "delta": prefix},
            _audio("item_fabricated", chunk) | {"response_id": "resp_fabricated"},
            {"type": "response.output_text.delta", "response_id": "resp_fabricated", "delta": fabricated},
            _audio("item_fabricated", chunk) | {"response_id": "resp_fabricated"},
            done,
        ]
    )
    h.provider_ws = tape

    async for raw in tape:
        await h._cp_dispatch_provider_event(raw)
        clock.advance(0.4)
    await h._cp_await_tail()

    assert not any(event["type"] == "response.create" for event in tape.sent)
    assert h._reconnect_requested and tape.state.name == "CLOSED"
    assert h.debt.answered_turn != h._cp_caller_turns
    assert texts(h) == [prefix]
    assert _delivered_audio_count(leg, h) == 1
    answer = "Расписание сейчас недоступно. Подтвердить свободное время не могу."
    replacement = _recovery_tape(chunk, answer)
    monkeypatch.setattr(control_plane_module, "connect_realtime_ws", AsyncMock(return_value=replacement))

    await h._cp_reconnect_session()

    assert h.provider_ws is replacement and not h.state.finalized
    redrives = [event for event in replacement.sent if event["type"] == "response.create"]
    assert len(redrives) == 1
    restored = [
        event["item"]["content"][0]["text"] for event in replacement.sent if event["type"] == "conversation.item.create"
    ]
    assert restored == [question]
    assert "придумал результат" not in orjson.dumps(redrives).decode()
    async for raw in replacement:
        await h._cp_dispatch_provider_event(raw)
        clock.advance(0.4)
    await h._cp_await_tail()

    assert texts(h) == [prefix, answer]
    assert _delivered_audio_count(leg, h) == 2
    assert h.debt.answered_turn == h._cp_caller_turns
    assert not h._reconnect_requested


def _park_the_patience_release(h) -> None:
    drive = h.clock.wait

    async def wait(seconds: float) -> None:
        if asyncio.current_task() is h._patience_task:
            await asyncio.Event().wait()
        await drive(seconds)

    h.clock.wait = wait


async def _done_task(value):
    return value


@pytest.mark.parametrize("leg", ["web", "telephony"])
@pytest.mark.parametrize("arrival", ["before-taint", "during-reconnect"])
async def test_a_real_prefetched_read_survives_taint_and_reconnect_exactly_once(
    leg,
    arrival,
    assistant_config_factory,
    monkeypatch,
):
    h, chunk, texts = _delivery_leg(leg)
    if leg == "telephony":
        h.call.called_number = "+74951234567"
        h.call.outgoing_number = "+79991234567"
    h.assistant_config = assistant_config_factory()
    dispatcher = h._cp_tool_dispatcher
    dispatcher.ctx = replace(dispatcher.ctx, assistant_config=h.assistant_config)
    await offer_integrations(dispatcher, [FIND_AVAILABLE_SLOTS])
    arguments = {"service_id": 42, "date": "2026-09-11"}
    result_text = "Свободные слоты на 2026-09-11: 14:00, 16:30"
    run = SimpleNamespace(usage=None, output=SimpleNamespace(tool_name=FIND_AVAILABLE_SLOTS.name, arguments=arguments))
    selection = AsyncMock(return_value=run)
    monkeypatch.setattr(control_plane_module.tool_intent_agent, "run", selection)
    dispatched, release, connected = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def read(**kwargs):
        assert kwargs["tool_name"] == FIND_AVAILABLE_SLOTS.name
        assert kwargs["arguments"] == arguments
        assert kwargs["is_current"]()
        dispatched.set()
        await release.wait()
        assert kwargs["is_current"]()
        return IntegrationOutcome.read(result_text)

    vendor = AsyncMock(side_effect=read)
    monkeypatch.setattr("src.handlers.call_helpers.tool_dispatch.dispatch_integration_tool", vendor)
    h._cp_play_reengagement = AsyncMock(return_value=True)
    clock = _drive_clock(h)
    prefix = "Сейчас проверю доступные окна."
    fabricated = ' <tool_result>{"slots":["10:00"]}</tool_result> Свободно в 10:00.'
    done = _spoken(prefix + fabricated)
    done["response"]["id"] = "resp_prefetch"
    tape = _Tape(
        [
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            _caller_said("Есть свободное время на услугу сорок два, одиннадцатого сентября?"),
            {"type": "response.created", "response": {"id": "resp_prefetch"}},
            {"type": "response.output_text.delta", "response_id": "resp_prefetch", "delta": prefix},
            _audio("item_prefetch", chunk) | {"response_id": "resp_prefetch"},
            {"type": "response.output_text.delta", "response_id": "resp_prefetch", "delta": fabricated},
            _audio("item_prefetch", chunk) | {"response_id": "resp_prefetch"},
            done,
        ]
    )
    h.provider_ws = tape

    reconnect = None
    try:
        async with asyncio.timeout(3):
            async for raw in tape:
                await h._cp_dispatch_provider_event(raw)
                clock.advance(0.4)
                if orjson.loads(raw)["type"] == "response.created":
                    await dispatched.wait()
                    assert h._cp_tool_prefetch is not None
                    if arrival == "before-taint":
                        release.set()
                        await h._cp_tool_prefetch
            await h._cp_await_tail()
            await h._cp_tick_response_debt()
            assert h._reconnect_requested and tape.state.name == "CLOSED"
            assert not any(event["type"] == "response.create" for event in tape.sent)
            assert h.debt.answered_turn != h._cp_caller_turns
            assert texts(h) == [prefix]
            assert _delivered_audio_count(leg, h) == 1
            answer = "Свободное время — 14:00 и 16:30. Какое вам подходит?"
            replacement = _recovery_tape(chunk, answer)

            async def connect(url, headers):
                connected.set()
                return replacement

            monkeypatch.setattr(control_plane_module, "connect_realtime_ws", connect)
            reconnect = asyncio.create_task(h._cp_reconnect_session())
            await connected.wait()
            if arrival == "during-reconnect":
                assert not h._cp_tool_prefetch.done()
                assert not reconnect.done()
                assert not any(event["type"] == "response.create" for event in replacement.sent)
                release.set()
            await reconnect
            assert h.provider_ws is replacement and not h.state.finalized
            redrives = directed_requests(replacement.sent)
            assert len(redrives) == 1
            assert result_text not in redrives[0]
            assert result_text in (context_before_directives(replacement.sent)[0] or "")
            assert "10:00" not in orjson.dumps(replacement.sent).decode()
            async for raw in replacement:
                await h._cp_dispatch_provider_event(raw)
                clock.advance(0.4)
            await h._cp_await_tail()
    finally:
        release.set()
        if reconnect is not None:
            await asyncio.gather(reconnect, return_exceptions=True)
        if h._cp_tool_prefetch is not None:
            await asyncio.gather(h._cp_tool_prefetch, return_exceptions=True)

    vendor.assert_awaited_once()
    selection.assert_awaited_once()
    calls = [message for message in h.state.messages if message.speaker == SpeakerEnum.TOOL_CALL]
    results = [
        message
        for message in h.state.messages
        if message.content == MessageBuilder.tool_result_message(FIND_AVAILABLE_SLOTS.name, result_text).content
    ]
    actions = [message for message in h.state.messages if message.action_outcome is not None]
    assert len(calls) == len(results) == len(actions) == 1
    assert (
        calls[0].content
        == MessageBuilder.tool_call_message(FIND_AVAILABLE_SLOTS.name, orjson.dumps(arguments).decode()).content
    )
    assert ActionOutcome.model_validate(actions[0].action_outcome).tool_name == FIND_AVAILABLE_SLOTS.name
    assert texts(h) == [prefix, answer]
    assert _delivered_audio_count(leg, h) == 2
    assert h.debt.answered_turn == h._cp_caller_turns
    assert not h._reconnect_requested


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_a_dead_turn_with_a_prefetched_tool_result_answers_from_it(leg: str):
    h, _chunk, _texts = _delivery_leg(leg)
    h._cp_play_reengagement = AsyncMock(return_value=True)
    clock = _drive_clock(h)
    tape = _Tape(
        [
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            _caller_said("Есть завтра свободное время на стрижку?"),
            {"type": "response.created"},
            _EMPTY_RESPONSE,
        ]
    )
    h.provider_ws = tape

    async for raw in tape:
        await h._cp_dispatch_provider_event(raw)
        clock.advance(0.4)
        if "response.created" in raw:
            h._cp_tool_prefetch = asyncio.create_task(
                _done_task(("yclients_find_available_slots", "На 2026-08-23 свободных слотов нет."))
            )
            await asyncio.sleep(0)
    await h._cp_await_tail()

    redrives = directed_requests(tape.sent)
    assert len(redrives) == 1
    assert "свободных слотов нет" not in redrives[0]
    assert "свободных слотов нет" in (context_before_directives(tape.sent)[0] or "")


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_tool_selection_refuses_names_the_session_never_offered(leg: str):
    h, _chunk, _texts = _delivery_leg(leg)
    defs = [{"name": "yclients_search_services", "description": "услуги", "parameters": {}}]
    intent = SimpleNamespace(tool_name="yclients_book_appointment", arguments={})
    run_result = SimpleNamespace(usage=None, output=intent)
    executed: list[str] = []

    async def _dispatch(name, args):
        executed.append(name)
        return None

    h._cp_dispatch_off_band_tool = _dispatch
    with patch("src.handlers.call_helpers.control_plane.tool_intent_agent") as agent:
        agent.run = AsyncMock(return_value=run_result)
        assert await h._cp_select_and_run_read_tool(defs) is None

    assert executed == []


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_tool_selection_discards_blocked_and_readback_outcomes(leg: str):
    h, _chunk, _texts = _delivery_leg(leg)
    defs = [{"name": "yclients_search_services", "description": "услуги", "parameters": {}}]
    intent = SimpleNamespace(tool_name="yclients_search_services", arguments={"query": "стрижка"})
    run_result = SimpleNamespace(usage=None, output=intent)

    async def _blocked(name, args, generation, is_current):
        assert is_current()
        return IntegrationOutcome.blocked("нельзя")

    h._cp_dispatch_off_band_tool = _blocked
    with patch("src.handlers.call_helpers.control_plane.tool_intent_agent") as agent:
        agent.run = AsyncMock(return_value=run_result)
        assert await h._cp_select_and_run_read_tool(defs) is None

    async def _failed(name, args, generation, is_current):
        assert is_current()
        return IntegrationOutcome.declined("токен не настроен")

    h._cp_dispatch_off_band_tool = _failed
    with patch("src.handlers.call_helpers.control_plane.tool_intent_agent") as agent:
        agent.run = AsyncMock(return_value=run_result)
        assert await h._cp_select_and_run_read_tool(defs) is None

    async def _readback(name, args, generation, is_current):
        assert is_current()
        return IntegrationOutcome.readback_required("Подтвердите данные", ("phone",))

    h._cp_dispatch_off_band_tool = _readback
    with patch("src.handlers.call_helpers.control_plane.tool_intent_agent") as agent:
        agent.run = AsyncMock(return_value=run_result)
        assert await h._cp_select_and_run_read_tool(defs) is None


@pytest.mark.parametrize("leg", ["web", "telephony"])
@pytest.mark.parametrize("failed", [False, True])
@pytest.mark.parametrize(
    "fragments,suppressed,repair",
    [
        (["Секунду, соединю вас с Ириной из бухгалтерии."], True, True),
        (["Сейчас проверю возможность перевода"], False, True),
        (["Уточню у коллег, можно ли вас соединить"], True, True),
        (["Сейчас проверю возможность перевода", " средств"], False, False),
    ],
)
@pytest.mark.parametrize("audible_prefix", ["", "Хорошо. "])
async def test_a_handoff_is_repaired_without_confusing_money_transfers(
    leg,
    failed,
    fragments,
    suppressed,
    repair,
    audible_prefix,
):
    h, chunk, spoken_texts = _delivery_leg(leg)
    clock = _drive_clock(h)
    h.assistant_config = AssistantConfig(
        **(
            vars(h.assistant_config)
            | {
                "workspace_id": uuid4(),
                "system_prompt": "Помогай по доступным фактам",
                "raw_system_prompt": "Помогай по доступным фактам",
                "team_id": uuid4(),
                "teammates": [TeammateRef(assistant_id=uuid4(), name="Продажи", specialty="цены")],
            }
        )
    )
    h._run_control = AsyncMock(
        side_effect=[
            ControlOutcome(action=ControlAction.STAY, target=None, usage=None),
            ControlOutcome(action=ControlAction.STAY, target=None, usage=None, failed=failed),
        ]
    )
    h._cp_synthesize_line = AsyncMock(return_value=SynthesizedSpeech(b"\x01\x00" * (h._cp_audio_rate // 5), ()))
    promise = audible_prefix + "".join(fragments)
    tape = _Tape(
        [
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            _caller_said("Соедините с Ириной из бухгалтерии."),
            {"type": "response.created"},
            *(
                [{"type": "response.output_text.delta", "delta": audible_prefix}, _audio("A", chunk)]
                if audible_prefix
                else []
            ),
            {"type": "response.output_text.delta", "delta": fragments[0]},
            _audio("A", chunk),
            *[{"type": "response.output_text.delta", "delta": text} for text in fragments[1:]],
            _spoken(promise),
        ]
    )
    h.provider_ws = tape
    async for raw in tape:
        await h._cp_dispatch_provider_event(raw)
        if orjson.loads(raw)["type"] == "conversation.item.input_audio_transcription.completed":
            await h._cp_await_tail()
            assert not h.turn.routing_pending
        if orjson.loads(raw)["type"] == "response.output_audio.delta" and suppressed:
            if leg == "web":
                assert sum(c.args[0].get("type") == "audio" for c in h.send_to_browser.call_args_list) == bool(
                    audible_prefix
                )
            else:
                assert h.telephony.send_audio.await_count == bool(audible_prefix)
        clock.advance(0.4)
    await h._cp_await_tail()

    spoken = spoken_texts(h)
    assert any(text.removesuffix("…") == promise for text in spoken) is not suppressed
    assert not any("Ирин" in text for text in spoken)
    assert ("Переключить сейчас не получится. Могу помочь с другим вопросом?" in spoken) is repair
    assert h.transfer_count == 0
    if leg == "web":
        assert any(c.args[0].get("type") == "audio" for c in h.send_to_browser.call_args_list)
    else:
        assert h.telephony.send_audio.await_count > 0


@pytest.mark.parametrize("leg", ["web", "telephony"])
@pytest.mark.parametrize("transcript_first", [False, True], ids=["late-transcript", "transcript-first"])
@pytest.mark.parametrize("previous_answered", [False, True], ids=["first-question", "previously-answered"])
async def test_a_manual_reply_survives_its_own_late_transcript(leg, transcript_first, previous_answered, monkeypatch):
    h, chunk, spoken_texts = _delivery_leg(leg)
    clock = _drive_clock(h)
    clock.advance(1)
    h._cp_provider_vad_forced = False
    h._cp_init_caller_turns()
    h.assistant_config = AssistantConfig(
        workspace_id=uuid4(),
        name="Координатор",
        system_prompt="Адрес офиса — Лесная, восемь.",
        raw_system_prompt="Адрес офиса — Лесная, восемь.",
        voice="sofia",
    )
    h._cp_record_response_usage = AsyncMock()
    monkeypatch.setattr(
        control_plane_module,
        "decide_action",
        AsyncMock(return_value=ControlOutcome(action=ControlAction.STAY, target=None, usage=None)),
    )
    tape = _Tape([])
    h.provider_ws = tape
    if previous_answered:
        h._cp_mark_turn_answered(h._cp_caller_turns)

    assert h._cp_owns_caller_turns
    await h._cp_run_caller_intents(h.caller_turn.voice_started())
    clock.advance(0.8)
    for intent in h.caller_turn.voice_ended():
        if isinstance(intent, ScoreEndpoint):
            await h._cp_run_caller_intents(h.caller_turn.endpoint_scored(intent.score_id, True, 0.99))
        else:
            await h._cp_run_caller_intent(intent)

    assert h.caller_turn.state is CallerTurnState.AWAITING_REPLY
    assert [event["type"] for event in tape.sent] == ["input_audio_buffer.commit", "response.create"]
    committed_at = h.caller_turn.committed_at
    question = "Какой адрес офиса?"
    answer = "Адрес офиса — Лесная, восемь."
    transcript = {
        "type": "conversation.item.input_audio_transcription.completed",
        "item_id": "caller-item",
        "content_index": 0,
        "transcript": question,
    }
    started = {"type": "response.created", "response": {"id": "native-reply"}}
    events = [
        {"type": "input_audio_buffer.committed", "item_id": "caller-item", "previous_item_id": None},
        *([transcript, started] if transcript_first else [started, transcript]),
        {"type": "response.output_text.delta", "response_id": "native-reply", "delta": answer},
        {
            "type": "response.output_audio.delta",
            "response_id": "native-reply",
            "item_id": "answer-item",
            "delta": chunk,
        },
        {
            "type": "response.done",
            "response": {
                "id": "native-reply",
                "status": "completed",
                "output": [{"type": "message", "content": [{"type": "output_text", "text": answer}]}],
            },
        },
    ]
    try:
        for event in events:
            await h._cp_dispatch_provider_event(orjson.dumps(event).decode())
            clock.advance(0.05)
        await h._cp_await_tail()

        assert [m.content for m in h.state.messages if m.speaker is SpeakerEnum.CALLER] == [question]
        assert h.caller_turn.committed_at == committed_at
        assert spoken_texts(h) == [answer]
        if leg == "web":
            assert len([c for c in h.send_to_browser.call_args_list if c.args[0].get("type") == "audio"]) == 1
        else:
            h.telephony.send_audio.assert_awaited_once()
        assert h.debt.answered_turn == h._cp_caller_turns
        assert h.debt.owed_since == 0
        assert not h.turn.response_in_flight
        assert h.caller_turn.state is CallerTurnState.LISTENING
        assert len([event for event in tape.sent if event["type"] == "response.create"]) == 1
    finally:
        h._cancel_pending_control()
        h._cancel_control_tail()


@pytest.mark.parametrize("leg", ["web", "telephony"])
@pytest.mark.parametrize("new_started_first", [False, True])
async def test_a_new_response_is_audible_after_a_superseded_suppressed_response(leg, new_started_first):
    h, chunk, _texts = _delivery_leg(leg)
    h.provider_ws = _Tape([])
    h._cp_record_response_usage = AsyncMock()

    async def emit(event):
        await h._cp_dispatch_provider_event(orjson.dumps(event).decode())

    await emit({"type": "response.created", "response": {"id": "old"}})
    h.turn.suppress_audio()
    h._cp_on_caller_turn()
    if new_started_first:
        await emit({"type": "response.created", "response": {"id": "new"}})
    await emit({"type": "response.done", "response": {"id": "old", "output": []}})
    if not new_started_first:
        await emit({"type": "response.created", "response": {"id": "new"}})
    await emit({"type": "response.output_text.delta", "response_id": "old", "delta": "Старая реплика"})
    await emit({"type": "response.output_audio.delta", "response_id": "old", "item_id": "old-item", "delta": chunk})
    await emit({"type": "response.output_text.delta", "response_id": "new", "delta": "Новый ответ"})
    await emit({"type": "response.output_audio.delta", "response_id": "new", "item_id": "new-item", "delta": chunk})

    assert h.turn.streamed_text() == "Новый ответ"
    if leg == "web":
        assert len([c for c in h.send_to_browser.call_args_list if c.args[0].get("type") == "audio"]) == 1
    else:
        h.telephony.send_audio.assert_awaited_once()


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_new_speech_cannot_rebind_the_previous_reply_to_its_transcript(leg):
    h, chunk, spoken_texts = _delivery_leg(leg)
    _drive_clock(h).advance(1)
    h._cp_provider_vad_forced = True
    h.provider_ws = _Tape([])
    h._cp_record_response_usage = AsyncMock()
    h._launch_control_decision = Mock()
    h._cp_spawn_control_tail = Mock()
    h._cp_on_caller_turn()

    async def emit(event):
        await h._cp_dispatch_provider_event(orjson.dumps(event).decode())

    await emit({"type": "response.created", "response": {"id": "old"}})
    await h._cp_leg_speech_started()
    await h._cp_leg_speech_stopped()
    await h._cp_ingest_caller_transcript({"transcript": "Нет, расскажите про сроки доставки"})
    await emit({"type": "response.output_text.delta", "response_id": "old", "delta": "Старый ответ"})
    await emit({"type": "response.output_audio.delta", "response_id": "old", "item_id": "old-item", "delta": chunk})
    await emit({"type": "response.done", "response": {"id": "old", "output": []}})

    assert spoken_texts(h) == []
    h._cp_spawn_control_tail.assert_not_called()
    assert h.debt.answered_turn != h._cp_caller_turns
    await emit({"type": "response.created", "response": {"id": "new"}})
    await emit({"type": "response.output_text.delta", "response_id": "new", "delta": "Новый ответ"})
    await emit({"type": "response.output_audio.delta", "response_id": "new", "item_id": "new-item", "delta": chunk})

    assert h.turn.streamed_text() == "Новый ответ"
    if leg == "web":
        assert len([c for c in h.send_to_browser.call_args_list if c.args[0].get("type") == "audio"]) == 1
    else:
        h.telephony.send_audio.assert_awaited_once()


@pytest.mark.parametrize("leg", ["web", "telephony"])
@pytest.mark.parametrize("intent", [CallerIntentEnum.QUESTION, CallerIntentEnum.ASIDE])
async def test_an_announced_handoff_is_rechecked_before_routing(leg: str, intent: CallerIntentEnum):
    h, chunk, _texts = _delivery_leg(leg)
    h._cp_play_reengagement = AsyncMock(return_value=True)
    clock = _drive_clock(h)
    teammate = TeammateRef(assistant_id=uuid4(), name="QA Продажи", specialty="цены и тарифы")
    h.assistant_config.teammates = [teammate]
    stay = ControlOutcome(action=ControlAction.STAY, target=None, usage=None)
    route = ControlOutcome(action=ControlAction.ROUTE, target=teammate, usage=None, confidence=1.0)
    recheck = route if intent is CallerIntentEnum.QUESTION else replace(stay, intent=intent)
    h._run_control = AsyncMock(side_effect=[stay, recheck])
    h._apply_control_decision = AsyncMock()
    tape = _Tape(
        [
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            _caller_said("Хочу узнать про тарифы и цены."),
            {"type": "response.created"},
            _audio("A", chunk),
            _spoken("Секунду, передаю вас Ирине, она занимается тарифами — не кладите трубку."),
        ]
    )
    h.provider_ws = tape

    async for raw in tape:
        await h._cp_dispatch_provider_event(raw)
        clock.advance(0.4)
    await h._cp_await_tail()

    assert h._run_control.await_count == 2
    applied = [c.args[0] for c in h._apply_control_decision.await_args_list]
    if intent is CallerIntentEnum.QUESTION:
        assert applied[-1] is route
    else:
        assert all(decision.action is ControlAction.STAY for decision in applied)
        h._cp_play_reengagement.assert_not_awaited()


@pytest.mark.parametrize("leg", ["web", "telephony"])
@pytest.mark.parametrize("rechecked", [ControlAction.STAY, ControlAction.ROUTE])
async def test_a_recheck_cannot_steer_a_session_replaced_while_it_ran(leg: str, rechecked: ControlAction):
    h, chunk, _texts = _delivery_leg(leg)
    h._cp_play_reengagement = AsyncMock(return_value=True)
    clock = _drive_clock(h)
    teammate = TeammateRef(assistant_id=uuid4(), name="QA Продажи", specialty="цены и тарифы")
    h.assistant_config.teammates = [teammate]
    stay = ControlOutcome(action=ControlAction.STAY, target=None, usage=None)
    recheck = ControlOutcome(
        action=rechecked,
        target=teammate if rechecked is ControlAction.ROUTE else None,
        usage=None,
        confidence=1.0,
    )
    replacement = AsyncMock()
    replacement.state = SimpleNamespace(name="OPEN")

    async def control(messages, announced_handoff, context):
        if not announced_handoff:
            return stay
        h.provider_ws = replacement
        return recheck

    h._run_control = AsyncMock(side_effect=control)
    h._apply_control_decision = AsyncMock()
    h._cp_keep_current_assistant = AsyncMock()
    tape = _Tape(
        [
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            _caller_said("Хочу узнать про тарифы и цены."),
            {"type": "response.created"},
            _audio("A", chunk),
            _spoken("Секунду, передаю вас Ирине, она занимается тарифами — не кладите трубку."),
        ]
    )
    h.provider_ws = tape

    async for raw in tape:
        await h._cp_dispatch_provider_event(raw)
        clock.advance(0.4)
    await h._cp_await_tail()

    assert h._run_control.await_count == 2
    assert recheck not in [c.args[0] for c in h._apply_control_decision.await_args_list]
    h._cp_keep_current_assistant.assert_not_awaited()
    replacement.send.assert_not_awaited()


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_a_reply_without_a_handoff_announce_never_triggers_a_recheck(leg: str):
    h, chunk, _texts = _delivery_leg(leg)
    clock = _drive_clock(h)
    h.assistant_config.teammates = [TeammateRef(assistant_id=uuid4(), name="QA Продажи", specialty="цены")]
    h._run_control = AsyncMock(return_value=ControlOutcome(action=ControlAction.STAY, target=None, usage=None))
    tape = _Tape(
        [
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            _caller_said("Хочу узнать про тарифы и цены."),
            {"type": "response.created"},
            _audio("A", chunk),
            _spoken("У нас три тарифа, расскажу подробнее."),
        ]
    )
    h.provider_ws = tape

    async for raw in tape:
        await h._cp_dispatch_provider_event(raw)
        clock.advance(0.4)
    await h._cp_await_tail()

    assert h._run_control.await_count == 1


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_the_greeting_plants_a_single_no_regreet_whisper(leg: str):
    h, chunk, _texts = _delivery_leg(leg)
    clock = _drive_clock(h)
    h.state.waiting_for_initial_greeting = True
    h._cp_arm_greeting_vad = AsyncMock()
    injected: list[str] = []

    async def _capture(ws, text):
        injected.append(text)

    h._cp_inject_context = _capture
    tape = _Tape(
        [
            {"type": "response.created"},
            _audio("A", chunk),
            _spoken("Здравствуйте! Я аллоя, чем могу помочь?"),
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            _caller_said("Привет, расскажи, чем можешь помочь?"),
            {"type": "response.created"},
            _audio("B", chunk),
            _spoken("Я могу принимать звонки и записывать клиентов."),
        ]
    )
    h.provider_ws = tape

    async for raw in tape:
        await h._cp_dispatch_provider_event(raw)
        clock.advance(0.4)
    await h._cp_await_tail()

    whispers = [text for text in injected if "НЕ здоровайся" in text]
    assert len(whispers) == 1


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_a_cleanly_done_but_truncated_answer_is_continued_not_abandoned(leg: str):
    h, chunk, spoken_texts = _delivery_leg(leg)
    h._cp_play_reengagement = AsyncMock(return_value=True)
    clock = _drive_clock(h)
    tape = _Tape(
        [
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            _caller_said("хорошо расскажи сколько это стоит"),
            {"type": "response.created"},
            _audio("A", chunk),
            _spoken("Первый — «Росток» за 9 900 рублей. Третий — «Оазис» за"),
        ]
    )
    continuation = _Tape(
        [
            {"type": "response.created"},
            _audio("B", chunk),
            _spoken("«Оазис» стоит 99 000 рублей в месяц, включено 10 000 минут."),
        ]
    )
    h.provider_ws = tape

    async for raw in tape:
        await h._cp_dispatch_provider_event(raw)
        clock.advance(0.4)
    await h._cp_await_tail()

    redrives = directed_requests(tape.sent)
    assert len(redrives) == 1
    assert "оборвался" in redrives[0]

    async for raw in continuation:
        await h._cp_dispatch_provider_event(raw)
        clock.advance(0.4)
    await h._cp_await_tail()

    spoken = spoken_texts(h)
    assert len(spoken) == 2
    assert spoken[1].startswith("«Оазис» стоит 99 000")


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_an_empty_done_racing_a_live_answer_never_cuts_it(leg: str):
    h, chunk, spoken_texts = _delivery_leg(leg)
    h._cp_play_reengagement = AsyncMock(return_value=True)
    clock = _drive_clock(h)
    tape = _Tape(
        [
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            _caller_said("хорошо а сколько это стоит"),
            _EMPTY_RESPONSE,
            {"type": "response.created"},
            _audio("B", chunk),
        ]
    )
    h.provider_ws = tape

    async for raw in tape:
        await h._cp_dispatch_provider_event(raw)
        clock.advance(0.4)
    await h._cp_await_tail()

    assert [m for m in tape.sent if m.get("type") == "response.create"] == []
    assert tape.truncates() == []

    await h._cp_dispatch_provider_event(
        orjson.dumps(_spoken("У нас три тарифа: «Росток», «Дерево» и «Оазис».")).decode()
    )
    await h._cp_await_tail()

    assert spoken_texts(h) == ["У нас три тарифа: «Росток», «Дерево» и «Оазис»."]


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_a_stalled_then_truncated_response_gets_exactly_one_continuation(leg: str):
    h, chunk, _texts = _delivery_leg(leg)
    h._cp_play_reengagement = AsyncMock(return_value=True)
    clock = _drive_clock(h)
    tape = _Tape(
        [
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            _caller_said("Расскажите про тарифы?"),
            {"type": "response.created"},
            _audio("A", chunk),
            _spoken("Первый — «Росток» за 9 900 рублей. Третий — «Оазис» за"),
        ]
    )
    h.provider_ws = tape

    iterator = tape.__aiter__()
    for _ in range(5):
        await h._cp_dispatch_provider_event(await anext(iterator))
        clock.advance(0.3)
    clock.advance(TIMEOUTS.MIDSTREAM_STALL_DEADLINE + 1.0)
    await h._cp_tick_response_debt()
    await h._cp_dispatch_provider_event(await anext(iterator))
    await h._cp_await_tail()

    continues = [directive for directive in directed_requests(tape.sent) if directive and "оборвался" in directive]
    assert len(continues) == 1


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_a_suppressed_denial_settles_the_turn_without_a_second_remedy(leg: str):
    h, chunk, _texts = _delivery_leg(leg)
    h._cp_play_reengagement = AsyncMock(return_value=True)
    h._cp_synthesize_reengagement = AsyncMock(return_value=SynthesizedSpeech(b"\x00\x00", ()))
    h._cp_play_prepared_reengagement = AsyncMock(return_value=True)
    clock = _drive_clock(h)
    _attach_store(h, "vs-1")
    h._cp_kb_has_an_answer = lambda: True
    question = ControlOutcome(ControlAction.STAY, None, None, intent=CallerIntentEnum.QUESTION, confidence=0.95)
    with (
        patch("src.handlers.call_helpers.control_plane.get_knowledge_backend") as backend,
        patch("src.handlers.call_helpers.control_plane.CostService.record_chat_completion", new_callable=AsyncMock),
        patch("src.handlers.call_helpers.control_plane.decide_action", AsyncMock(return_value=question)),
    ):
        backend.return_value.answer = AsyncMock(return_value=KbAnswer("Парковка бесплатная, на 20 мест.", 10, 5))
        backend.return_value.search = AsyncMock(return_value="Парковка бесплатная, на 20 мест.")
        tape = _Tape(
            [
                {"type": "input_audio_buffer.speech_started"},
                {"type": "input_audio_buffer.speech_stopped"},
                _caller_said("А у вас есть парковка?"),
                {"type": "response.created"},
                _audio("A", chunk),
                _spoken("У меня нет такой информации в базе знаний."),
            ]
        )
        h.provider_ws = tape

        iterator = tape.__aiter__()
        for _ in range(5):
            await h._cp_dispatch_provider_event(await anext(iterator))
            clock.advance(0.3)
        h._cp_on_text_delta("У меня нет такой информации в базе знаний.", frozenset())
        await h._cp_dispatch_provider_event(await anext(iterator))
        await h._cp_await_tail()
        if h._cp_kb_prefetch is not None:
            await asyncio.gather(h._cp_kb_prefetch, return_exceptions=True)

    compensations = dict(h._cp_compensations or {})
    assert compensations.get("kb_denial_suppressed") == 1
    assert "dead_turn_reprompt" not in compensations
    assert [m for m in tape.sent if m.get("type") == "response.create"] == []
    assert "Парковка бесплатная, на 20 мест." in [
        call.args[0] for call in h._cp_play_prepared_reengagement.await_args_list
    ]


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_a_rechecked_route_wins_over_a_truncated_continuation(leg: str):
    h, chunk, _texts = _delivery_leg(leg)
    h._cp_play_reengagement = AsyncMock(return_value=True)
    clock = _drive_clock(h)
    teammate = TeammateRef(assistant_id=uuid4(), name="QA Продажи", specialty="цены и тарифы")
    h.assistant_config.teammates = [teammate]
    stay = ControlOutcome(action=ControlAction.STAY, target=None, usage=None)
    route = ControlOutcome(action=ControlAction.ROUTE, target=teammate, usage=None, confidence=1.0)
    h._run_control = AsyncMock(side_effect=[stay, route])
    h._apply_control_decision = AsyncMock()
    tape = _Tape(
        [
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            _caller_said("Хочу узнать про тарифы и цены."),
            {"type": "response.created"},
            _audio("A", chunk),
            _spoken("Секунду, передаю вас Ирине, она расскажет про"),
        ]
    )
    h.provider_ws = tape

    async for raw in tape:
        await h._cp_dispatch_provider_event(raw)
        clock.advance(0.3)
    await h._cp_await_tail()

    applied = [c.args[0] for c in h._apply_control_decision.await_args_list]
    assert applied and applied[-1] is route
    continues = [directive for directive in directed_requests(tape.sent) if directive and "оборвался" in directive]
    assert continues == []


async def test_machinery_in_a_committed_turn_trips_the_invariant_counter():
    h, _, _ = _delivery_leg("web")
    h._cp_observe_commit('хорошо, записываю. {"services": [{"id": 101}]}')
    assert dict(h._cp_compensations) == {"invariant_machinery_committed": 1}

    clean, _, _ = _delivery_leg("web")
    clean._cp_observe_commit("Записала вас на четырнадцать часов, ждём вас.")
    assert clean._cp_compensations is None


async def test_a_redrive_on_an_answered_turn_trips_the_invariant_counter():
    h, _, _ = _delivery_leg("web")
    tape = _Tape([])
    h.provider_ws = tape
    h._cp_caller_turns = 1
    h.debt.answered_turn = 1
    await h._cp_redrive_answer(tape, {"type": "response.create"}, None)
    assert dict(h._cp_compensations) == {"invariant_remedy_on_answered": 1}

    h.debt.continuation_expected = True
    await h._cp_redrive_answer(tape, {"type": "response.create"}, None)
    assert dict(h._cp_compensations) == {"invariant_remedy_on_answered": 1}


async def test_an_overlapping_injected_line_trips_the_invariant_counter():
    h, _, _ = _delivery_leg("web")
    h._cp_speech_in_flight = 1
    with patch(
        "src.handlers.call_helpers.control_plane.synthesize_timed_line",
        side_effect=RuntimeError("synth down"),
    ):
        assert (
            await h._cp_play_reengagement("Секунду, уточняю.", HeardSourceEnum.NOTICE, ResponsePurposeEnum.CONTROL)
            is False
        )
    assert dict(h._cp_compensations) == {"invariant_overlapping_injection": 1}

    clean, _, _ = _delivery_leg("web")
    with patch(
        "src.handlers.call_helpers.control_plane.synthesize_timed_line",
        side_effect=RuntimeError("synth down"),
    ):
        assert (
            await clean._cp_play_reengagement("Секунду, уточняю.", HeardSourceEnum.NOTICE, ResponsePurposeEnum.CONTROL)
            is False
        )
    assert clean._cp_compensations is None


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_a_patience_held_reply_never_marks_the_turn_answered(leg: str):
    h, chunk, _texts = _delivery_leg(leg)
    h._cp_play_reengagement = AsyncMock(return_value=True)
    clock = _drive_clock(h)
    _park_the_patience_release(h)
    tape = _Tape(
        [
            {"type": "input_audio_buffer.speech_stopped"},
            _caller_said("я хотел спросить про"),
            {"type": "response.created"},
            _audio("A", chunk),
            _EMPTY_RESPONSE,
        ]
    )
    h.provider_ws = tape

    async for raw in tape:
        await h._cp_dispatch_provider_event(raw)
        clock.advance(0.1)
    await h._cp_await_tail()

    assert h.turn.held_deltas
    assert not h.turn.audio_forwarded
    assert h.debt.answered_turn == -1

    clock.advance(TIMEOUTS.MIDSTREAM_STALL_DEADLINE + 2.0)
    await h._cp_tick_response_debt()
    await h._cp_await_tail()

    compensations = dict(h._cp_compensations or {})
    assert not any(k.startswith("invariant_") for k in compensations)
    if h._patience_task is not None and not h._patience_task.done():
        h._patience_task.cancel()


@pytest.mark.parametrize("leg", ["web", "telephony"])
@pytest.mark.parametrize("text", ["да", "Работаем до 21:00", "У нас три тарифа: «Росток», «Дерево» и «Оазис»."])
async def test_a_completed_answer_pays_the_debt_before_a_late_continuation_stalls(leg: str, text: str):
    h, chunk, _texts = _delivery_leg(leg)
    h._cp_play_reengagement = AsyncMock(return_value=True)
    clock = _drive_clock(h)
    tape = _Tape(
        [
            {"type": "response.created", "response": {"id": "ae456aeb-914f-4ada-9949-c67478a65ef2"}},
            _audio("A", chunk) | {"response_id": "ae456aeb-914f-4ada-9949-c67478a65ef2"},
            {
                "type": "response.done",
                "response": {
                    **_spoken(text)["response"],
                    "id": "ae456aeb-914f-4ada-9949-c67478a65ef2",
                    "status": "completed",
                },
            },
            {"type": "response.created", "response": {"id": "74592013-0001-4c9a-a64a-fa1a07454903"}},
        ]
    )
    h.provider_ws = tape

    iterator = tape.__aiter__()
    await h._cp_dispatch_provider_event(await anext(iterator))
    await h._cp_dispatch_provider_event(await anext(iterator))
    clock.advance(TIMEOUTS.MIDSTREAM_STALL_DEADLINE + 1.0)
    await h._cp_tick_response_debt()
    await h._cp_dispatch_provider_event(await anext(iterator))
    await h._cp_await_tail()
    assert _texts(h) == [text]
    await h._cp_dispatch_provider_event(await anext(iterator))
    clock.advance(TIMEOUTS.MIDSTREAM_STALL_DEADLINE + 2.0)
    await h._cp_tick_response_debt()
    await h._cp_await_tail()

    compensations = dict(h._cp_compensations or {})
    assert not any(k.startswith("invariant_") for k in compensations)
    assert h.debt.owed_since == 0.0
    if h._patience_task is not None and not h._patience_task.done():
        h._patience_task.cancel()
