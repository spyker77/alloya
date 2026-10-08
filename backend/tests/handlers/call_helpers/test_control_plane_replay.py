import asyncio
import base64
import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import orjson
import pytest

from src.ai.control import ControlOutcome
from src.enums.assistant import EndpointReasonEnum
from src.enums.integration import IntegrationOutcomeStatusEnum
from src.enums.telephony import ControlAction, EndCallReasonEnum, SpeakerEnum, TurnPlacementEnum
from src.handlers.call_helpers import cascade as cascade_module
from src.handlers.call_helpers import control_plane as control_plane_module
from src.handlers.call_helpers.caller_turn_engine import (
    CommitCallerTurn,
    ForwardCallerAudio,
    NotifyCallerSpeaking,
    ReplyKindEnum,
    RequestReply,
)
from src.handlers.call_helpers.cascade import CallerInput
from src.handlers.call_helpers.constants import LIMITS, TIMEOUTS
from src.handlers.call_helpers.control_plane import CALLBACK_DONE_WHISPER, CALLBACK_NOT_TOLD_SUFFIX
from src.handlers.call_helpers.messages import MessageBuilder, MessageInput, speech_text
from src.handlers.call_helpers.provider import provider_event
from src.handlers.call_helpers.realtime_provider import CascadeProvider
from src.handlers.call_helpers.response_debt import MAX_CANCELLED_REDRIVES
from src.handlers.call_helpers.response_lifecycle import CompletionFailureReasonEnum
from src.handlers.call_helpers.response_output import route_recovery_command
from src.infrastructure.speechkit import SpeechWord, SynthesizedSpeech
from src.infrastructure.transcription import TranscriptUpdate
from src.integrations.base import IntegrationOutcome
from src.integrations.yclients.tools import BOOK_APPOINTMENT, FIND_AVAILABLE_SLOTS
from src.schemas.call import ActionOutcome, TeammateRef
from tests._transcript import line_synthesizer
from tests.handlers import _replay
from tests.handlers._factories import native_response_created, run_native_turn
from tests.handlers._replay import (
    _EMPTY_RESPONSE,
    _PCM24,
    _audio,
    _caller_said,
    _delivery_leg,
    _drive_clock,
    _keep_session_open,
    _spoken,
    _telephony_handler,
    _web_handler,
)
from tests.handlers._replay import _Tape as _ReplayTape
from tests.handlers._tool_catalog import capture_integrations, offer_integrations
from tests.handlers._wire import directed_requests

pytestmark = pytest.mark.usefixtures("replay_boundaries")


def _canonical_content(host) -> list[str]:
    return [item["content"] for item in host._cp_composed_context(host._cp_tool_generation(), []) if "content" in item]


class _Tape(_ReplayTape):
    def __init__(self, host, events: list[dict], drop_at_end: bool = False) -> None:
        super().__init__(events, drop_at_end)
        self._host = host
        self.reply = None
        self._origin = host._cp_reply_request_origin()
        self._origins = {}
        self._response_id = None
        self._sequence = 0
        self._identity = uuid4().hex

    async def send(self, message: dict) -> None:
        if message.get("type") == "response.create":
            self._origin = self._host._cp_reply_request_origin()
        await super().send(message)

    async def _iter(self):
        async for original in super()._iter():
            event = dict(original)
            kind = event["type"]
            if kind == "input_audio_buffer.speech_started":
                await self._host._cp_leg_speech_started()
                self._origin = self._host._cp_reply_request_origin()
            elif kind == "input_audio_buffer.speech_stopped":
                await self._host._cp_leg_speech_stopped()
            elif kind == "response.created":
                self._sequence += 1
                response = dict(event.get("response") or {})
                response_id = response.get("id") or f"resp_replay_{self._identity}_{self._sequence}"
                origin = self._origins.setdefault(response_id, self._origin)
                response.setdefault("origin", {"generation": origin.generation, "caller_turn": origin.caller_turn})
                response["id"] = response_id
                event["response"] = response
                self._response_id = response_id
            elif kind.startswith("response."):
                if kind == "response.done":
                    response = dict(event["response"])
                    response.setdefault("status", "completed")
                    if response.get("output"):
                        response.setdefault("id", self._response_id)
                    event["response"] = response
                else:
                    event.setdefault("response_id", self._response_id)
            yield event
            if kind == "conversation.item.input_audio_transcription.completed":
                self._origin = self._host._cp_reply_request_origin()


class _HangUpTape(_Tape):
    def __init__(self, host, events: list[dict], state: object) -> None:
        super().__init__(host, events)
        self._state = state

    async def _iter(self):
        async for event in super()._iter():
            yield event
        self._state.finalized = True


async def test_web_replay_forwards_bargein_resumes_and_answers_an_unoffered_tool_as_unknown():
    h = _web_handler(CascadeProvider())
    session_end = _keep_session_open(h)
    tool_result = asyncio.Event()
    follow_up = asyncio.Event()

    class ReplyTape(_Tape):
        async def send(self, message):
            await super().send(message)
            frame = provider_event(message)
            if frame.get("item", {}).get("call_id") == "c1":
                tool_result.set()
            if frame.get("type") == "response.create" and tool_result.is_set():
                follow_up.set()

        async def _iter(self):
            async for raw in super()._iter():
                if provider_event(raw).get("response", {}).get("id") == "response-C":
                    await asyncio.wait_for(follow_up.wait(), timeout=2)
                yield raw

    tape = ReplyTape(
        h,
        [
            {"type": "session.created"},
            {"type": "conversation.item.input_audio_transcription.completed", "transcript": "Здравствуйте"},
            {"type": "response.created", "response": {"id": "response-A"}},
            _audio("A", _PCM24) | {"response_id": "response-A"},
            _audio("A", _PCM24) | {"response_id": "response-A"},
            {"type": "input_audio_buffer.speech_started"},
            _audio("A", _PCM24) | {"response_id": "response-A"},
            {"type": "input_audio_buffer.speech_stopped"},
            _audio("A", _PCM24) | {"response_id": "response-A"},
            {"type": "response.created", "response": {"id": "response-B"}},
            _audio("B", _PCM24) | {"response_id": "response-B"},
            {
                "type": "response.done",
                "response": {
                    "id": "response-B",
                    "output": [{"type": "function_call", "name": "end_call", "call_id": "c1", "arguments": "{}"}],
                },
            },
            {"type": "response.created", "response": {"id": "response-C"}},
            _audio("C", _PCM24) | {"response_id": "response-C"},
        ],
    )
    h.provider_ws = tape

    await h.send_to_browser_from_provider()
    await h._cp_await_tail()
    await h.tool_runner.drain()

    audio = [c.args[0] for c in h.send_to_browser.call_args_list if c.args[0].get("type") == "audio"]
    assert [frame["item_id"] for frame in audio] == ["A", "A", "B", "C"]
    assert all(frame["audio"] == _PCM24 for frame in audio)

    assert tape.truncates() and tape.truncates()[0]["item_id"] == "A"
    assert not any(event["item_id"] == "C" for event in tape.truncates())
    assert any(c.args[0].get("type") == "transcript" for c in h.send_to_browser.call_args_list)
    assert h.state.finalized is False
    assert session_end.await_count == 1
    assert any(
        m.get("item", {}).get("call_id") == "c1" for m in tape.sent if m.get("type") == "conversation.item.create"
    )
    assert not any(c.args[0].get("type") == "call_ended" for c in h.send_to_browser.call_args_list)


async def test_telephony_replay_normalizes_forwards_and_discards_bargein_tail():
    h = _telephony_handler()
    tape = _HangUpTape(
        h,
        [
            {"type": "conversation.item.input_audio_transcription.completed", "transcript": "Здравствуйте"},
            {"type": "response.created", "response": {"id": "response-A"}},
            _audio("A", _PCM24) | {"response_id": "response-A"},
            {"type": "input_audio_buffer.speech_started"},
            _audio("A", _PCM24) | {"response_id": "response-A"},
            {"type": "input_audio_buffer.speech_stopped"},
            _caller_said("Нет, расскажите про доставку"),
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


async def _reconnect_closed_session(host):
    await host._request_reconnect()
    await host.provider_ws.close()
    await host._cp_pump_provider()


@pytest.mark.parametrize("drop", [True, False], ids=["dropped", "closed-cleanly"])
async def test_telephony_ends_the_call_after_its_audio_when_the_provider_session_goes(drop):
    for premature_finalization in (False, True):
        h = _telephony_handler()
        h.request_hangup = AsyncMock()
        if premature_finalization:
            h._cp_on_receive_fatal = h.finalize_call_once
        h.provider_ws = _Tape(h, [_audio("A", _PCM24)], drop_at_end=drop)

        await h.receive_from_provider()

        assert h.telephony.send_audio.await_count == 1
        assert h.hangup_state.provider_error is not premature_finalization
        assert h.request_hangup.await_count == int(not premature_finalization)
        assert h.finalize_call_once.await_count == int(premature_finalization)


async def test_telephony_lets_a_goodbye_already_hanging_up_finish_when_the_provider_session_goes():
    h = _telephony_handler()
    h.request_hangup = AsyncMock()
    h.hangup_state.requested = True
    h.provider_ws = _Tape(h, [_audio("A", _PCM24)], drop_at_end=True)

    await h.receive_from_provider()

    h.request_hangup.assert_not_awaited()
    h.finalize_call_once.assert_not_awaited()


@pytest.mark.parametrize("drop", [True, False], ids=["dropped", "closed-cleanly"])
async def test_web_ends_the_call_after_its_audio_when_the_provider_session_goes(drop):
    h = _web_handler(CascadeProvider())
    h.provider_ws = _Tape(h, [_audio("A", _PCM24)], drop_at_end=drop)

    await h.send_to_browser_from_provider()

    frames = [c.args[0] for c in h.send_to_browser.call_args_list]
    assert [frame["type"] for frame in frames if frame["type"] in ("audio", "call_ended")] == ["audio", "call_ended"]
    assert [frame["reason"] for frame in frames if frame["type"] == "call_ended"] == ["provider_closed"]
    assert h.state.finalized is True


async def test_web_lets_an_end_already_under_way_finish_when_the_provider_session_goes():
    h = _web_handler(CascadeProvider())
    drained = asyncio.Event()

    async def goodbye_still_playing():
        await drained.wait()

    h._drain_assistant_audio = goodbye_still_playing
    goodbye = asyncio.create_task(h._end_browser_call("assistant_request"))
    await asyncio.sleep(0)
    h.provider_ws = _Tape(h, [_audio("A", _PCM24)], drop_at_end=True)
    pump = asyncio.create_task(h.send_to_browser_from_provider())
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
        "TIMEOUTS",
        replace(TIMEOUTS, PROVIDER_DRAIN_TIMEOUT=0.2),
    )
    h = _web_handler(CascadeProvider())
    tape = _Tape(h, [_audio("A", base64.b64encode(b"\x01\x00" * 24000 * 10).decode())], drop_at_end=True)
    monkeypatch.setattr(CascadeProvider, "open_session", AsyncMock(return_value=tape))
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
    h = _web_handler(CascadeProvider())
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


async def test_web_a_native_receive_failure_drains_our_line_and_ends_the_call_once():
    h = _web_handler(CascadeProvider())
    drained = asyncio.Event()

    async def line_still_playing():
        await drained.wait()

    h._drain_assistant_audio = line_still_playing
    h.provider_ws = _Tape(h, [_audio("A", _PCM24)], drop_at_end=True)
    pump = asyncio.create_task(h.send_to_browser_from_provider())
    for _ in range(20):
        await asyncio.sleep(0)

    assert not pump.done() and not h.state.finalized
    drained.set()
    await asyncio.wait_for(pump, 2)

    frames = [c.args[0] for c in h.send_to_browser.call_args_list]
    assert [frame["type"] for frame in frames if frame["type"] in ("error", "call_ended")] == ["call_ended"]
    assert [frame["reason"] for frame in frames if frame["type"] == "call_ended"] == ["provider_closed"]
    assert h.state.finalized is True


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

    original = handler._handle_provider_message

    async def timed(response: dict) -> None:
        if response.get("type") == "input_audio_buffer.speech_started":
            processed["speech_started"] = time.monotonic()
        await original(response)

    handler._cp_apply_control_tail = slow_tail
    handler._handle_provider_message = timed
    handler.provider_ws = QueueTape()

    await asyncio.gather(handler.send_to_browser_from_provider(), producer())

    delay = processed["speech_started"] - offered["speech_started"]
    assert delay < 0.1


async def test_a_spurious_empty_response_does_not_re_prompt_an_answered_turn():
    h = _web_handler(CascadeProvider())
    h._cp_play_reengagement = AsyncMock(return_value=True)
    tape = _Tape(
        h,
        [
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            {"type": "response.created"},
            _audio("A", _PCM24),
            _spoken("Хорошо, записываю вас на маникюр. На какое время?"),
            _EMPTY_RESPONSE,
        ],
    )
    h.provider_ws = tape

    await h.send_to_browser_from_provider()
    await h._cp_await_tail()

    assert not [m for m in tape.sent if m.get("type") == "response.create"]


async def test_a_new_caller_turn_reopens_the_dead_turn_ladder():
    h = _web_handler(CascadeProvider())
    session_end = _keep_session_open(h)
    h._cp_play_reengagement = AsyncMock(return_value=True)
    tape = _Tape(
        h,
        [
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            _audio("A", _PCM24),
            _spoken("Хорошо, записываю."),
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            _caller_said("а во сколько вы работаете?"),
            _EMPTY_RESPONSE,
        ],
    )
    h.provider_ws = tape

    await h.send_to_browser_from_provider()
    await h._cp_await_tail()

    assert [m for m in tape.sent if m.get("type") == "response.create"]
    assert session_end.await_count == 1


async def test_a_tool_only_response_does_not_count_as_answering_the_caller():
    h = _web_handler(CascadeProvider())
    h._cp_play_reengagement = AsyncMock(return_value=True)
    tape = _Tape(
        h,
        [
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            {
                "type": "response.done",
                "response": {
                    "output": [{"type": "function_call", "name": "end_call", "call_id": "c1", "arguments": "{}"}]
                },
            },
        ],
    )
    h.provider_ws = tape

    await h.send_to_browser_from_provider()
    await h._cp_await_tail()

    assert h.debt.answered_turn != h._cp_caller_turns


async def test_a_barged_in_answer_does_not_settle_the_turn_the_caller_moved_to():
    h = _web_handler(CascadeProvider())
    h.clock.advance(1)
    h._cp_play_reengagement = AsyncMock(return_value=True)
    tape = _Tape(
        h,
        [
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            {"type": "response.created"},
            _audio("A", _PCM24),
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            _caller_said("нет, лучше на среду"),
            _spoken("…записываю вас на"),
            _EMPTY_RESPONSE,
        ],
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


async def test_wordless_input_after_a_completed_answer_does_not_reopen_it():
    h = _web_handler(CascadeProvider())
    h._cp_play_reengagement = AsyncMock(return_value=True)
    answer = "У нас три тарифа: «Росток» — 9 900 рублей в месяц."
    tape = _Tape(
        h,
        [
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            _caller_said("а сколько это стоит"),
            {"type": "response.created"},
            _audio("A", _PCM24),
            _spoken(answer),
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            {**_caller_said(""), "item_id": CallerInput(None).identity, "content_index": 0},
        ],
    )
    h.provider_ws = tape

    async for event in tape:
        await h._cp_dispatch_provider_event(event)
        h.clock.advance(0.4)
    await h._cp_await_tail()

    assert not [m for m in tape.sent if m.get("type") == "response.create"]
    spoken = [m.content for m in h.state.messages if m.speaker is SpeakerEnum.ASSISTANT]
    assert spoken == [answer]
    assert not next(m for m in h.state.messages if m.speaker is SpeakerEnum.ASSISTANT).interrupted
    assert not h.debt.owed
    assert h.debt.answered_turn < h._cp_caller_turns


async def _resolved(value: str) -> str:
    return value


def _attach_store(h, store_id: str | None) -> None:
    if hasattr(h, "dispatcher") and h.dispatcher is not None:
        h.dispatcher.vector_store_id = store_id
    else:
        h.tools_executor.dispatcher = SimpleNamespace(vector_store_id=store_id, generation=0)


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
    tape = _Tape(h, _delivery_tape(chunk, noise, cut_in, audible, trailing_empty))
    h.provider_ws = tape

    response_turn = None
    async for raw in tape:
        await h._cp_dispatch_provider_event(raw)
        if provider_event(raw)["type"] == "response.created":
            response_turn = h._cp_response_origins[h._cp_active_response_id].caller_turn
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
async def test_native_generation_failure_reconnects_without_repeating_a_confirmed_write(
    leg,
    assistant_config_factory,
    native_vendor_seams,
    monkeypatch,
):
    h, _chunk, texts = _delivery_leg(leg)
    h.state.waiting_for_initial_greeting = False
    session_end = _keep_session_open(h) if leg == "web" else None
    h.realtime = CascadeProvider()
    h.assistant_config = assistant_config_factory(enabled_integration_connection_ids=[uuid4()])
    h.system_message = "Отвечай только по подтверждённым данным филиала"
    dispatcher = h._cp_tool_dispatcher
    dispatcher.ctx = replace(dispatcher.ctx, assistant_config=h.assistant_config, test_mode=False)
    monkeypatch.setattr(dispatcher, "check_knowledge", AsyncMock(return_value=False))
    monkeypatch.setattr(
        dispatcher,
        "_integration_tool_definitions",
        AsyncMock(side_effect=lambda: capture_integrations(dispatcher, [BOOK_APPOINTMENT], monkeypatch)),
    )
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
    open_session = h.realtime.open_session
    old = await open_session(h)
    h.provider_ws = old
    await h._cp_push_active_config()
    arguments = {"service_id": 42, "datetime": "2027-05-01T11:00:00", "phone": "+70001234567", "fullname": "Анна"}
    bookings = []
    outcome = IntegrationOutcome.written("Запись сохранена", "appointment-73")

    async def book(**kwargs):
        bookings.append((kwargs["context"].workspace_id, [kwargs["context"].connection_id], kwargs["arguments"]))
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
    history = [
        message.content
        for message in h.state.messages
        if message.speaker in (SpeakerEnum.CALLER, SpeakerEnum.ASSISTANT, SpeakerEnum.SYSTEM)
        and message.action_outcome is None
    ]
    ledger = dispatcher.ledger
    answer = "Наш филиал находится на Садовой улице, дом десять."
    native_vendor_seams.reply["speech"] = answer
    generate = cascade_module.get_yandex_vector_store_client().chat.completions.create
    attempts, completions = [], []
    answered = asyncio.Event()
    failed_attempts = MAX_CANCELLED_REDRIVES + 2

    async def fail_then_answer(**kwargs):
        attempts.append(kwargs)
        if len(attempts) <= failed_attempts:
            raise ConnectionError("Generation unavailable")
        return await generate(**kwargs)

    monkeypatch.setattr(
        cascade_module,
        "get_yandex_vector_store_client",
        lambda: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=fail_then_answer))),
    )
    dispatch = h._cp_dispatch_provider_event

    async def observe_completion(raw):
        await dispatch(raw)
        event = provider_event(raw)
        if event["type"] == "response.done":
            completions.append(event["response"])
            if event["response"]["status"] == "completed":
                answered.set()

    monkeypatch.setattr(h, "_cp_dispatch_provider_event", observe_completion)
    connect = AsyncMock(side_effect=open_session)
    monkeypatch.setattr(CascadeProvider, "open_session", connect)
    pump = asyncio.create_task(h._cp_pump_provider())
    try:
        await h._cp_send_provider(old, {"type": "response.create"})
        await asyncio.wait_for(answered.wait(), 3)
        await h._cp_await_tail()
        await h._cp_drain_history()
        connect.assert_awaited_once()
        fresh = h.provider_ws
        assert fresh is not old and old.state.name == "CLOSED"
        assert not h.state.finalized and not h._reconnect_requested
        assert session_end is None or session_end.await_count == 0
        assert [completion["status"] for completion in completions] == ["failed"] * failed_attempts + ["completed"]
        assert len(attempts) == failed_attempts + 1
        assert h.system_message in fresh.configuration["instructions"]
        restored = _canonical_content(h)
        restored_history = "\n".join(restored)
        positions = [restored_history.index(message) for message in history]
        assert positions == sorted(positions)
        assert len(native_vendor_seams.requests) == 1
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
    finally:
        pump.cancel()
        await asyncio.gather(pump, return_exceptions=True)
        await old.close()
        if h.provider_ws is not None:
            await h.provider_ws.close()
        await h._cp_drain_history()
        await h._cp_drain_costs()


def _native_deadline_completion(response_id):
    return {
        "type": "response.done",
        "response": {
            "id": response_id,
            "status": "failed",
            "status_details": {
                "reason": CompletionFailureReasonEnum.NATIVE_REPLY_DEADLINE_EXHAUSTED,
                "error": "Conversation reply deadline exhausted",
            },
            "output": [],
            "usage": {},
        },
    }


@pytest.mark.parametrize("leg", ["web", "telephony"])
@pytest.mark.parametrize(
    "failure",
    [
        "budget",
        "connect",
        "configure",
        "deadline",
        "deadline-notice-unavailable",
        "deadline-route",
        "deadline-confirmed",
        "deadline-accepted",
        "deadline-unknown",
        "deadline-confirmed-then-declined",
        "deadline-accepted-then-declined",
        "deadline-unknown-then-declined",
        "deadline-pending",
        "deadline-pending-settles",
    ],
)
async def test_native_recovery_ends_when_unavailable(leg, failure, monkeypatch, caplog):
    h, _chunk, texts = _delivery_leg(leg)
    h.realtime = CascadeProvider()
    h._cp_play_reengagement = AsyncMock(return_value=True)
    old = _Tape(h, [])
    h.provider_ws = old
    fresh = _Tape(h, [])
    connect = AsyncMock(return_value=fresh)
    monkeypatch.setattr(CascadeProvider, "open_session", connect)
    deadline = failure.startswith("deadline")
    notice = control_plane_module.PROVIDER_STALLED_LINE
    receipt_case = failure.removesuffix("-then-declined")
    outcome = {
        "deadline-confirmed": IntegrationOutcome.written("untrusted vendor details"),
        "deadline-accepted": IntegrationOutcome.accepted("untrusted vendor details"),
        "deadline-unknown": IntegrationOutcome.unknown("untrusted vendor details"),
    }.get(receipt_case)
    if outcome is not None or failure.startswith("deadline-pending"):
        ledger = h._cp_tool_dispatcher.ledger
        ledger.reserve("test-write", True)
        if outcome is not None:
            ledger.settle("test-write", outcome)
        if failure.endswith("-then-declined"):
            ledger.reserve("declined-write", True)
            ledger.settle("declined-write", IntegrationOutcome.declined("untrusted vendor details"))
        notice = (
            control_plane_module.PROVIDER_STALLED_CONFIRMED_LINE
            if receipt_case == "deadline-confirmed"
            else control_plane_module.PROVIDER_STALLED_ACCEPTED_LINE
            if receipt_case == "deadline-accepted"
            else control_plane_module.PROVIDER_STALLED_UNKNOWN_LINE
        )
    if failure == "budget":
        connect.side_effect = [_Tape(h, []) for _ in range(LIMITS.MAX_CONSECUTIVE_RECONNECTS)]
        h._cp_synthesize_reengagement = AsyncMock(return_value=None)
    elif failure == "connect":
        connect.side_effect = OSError("provider unavailable")
    elif deadline:
        h._cp_on_accepted_caller_turn()
        h.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content="Сколько стоит?"))
        if leg == "telephony":
            h.call.call_sid = "CA" + uuid4().hex
            h.telephony_control.terminate_call.return_value = True
        h._cp_synthesize_reengagement = AsyncMock(
            return_value=SynthesizedSpeech(b"\x01\x00" * h._cp_audio_rate, (SpeechWord(notice, 0, 900),))
            if failure != "deadline-notice-unavailable"
            else None
        )
    else:
        monkeypatch.setattr(fresh, "send", AsyncMock(side_effect=ConnectionError("config rejected")))

    if failure == "budget":
        for _ in range(LIMITS.MAX_CONSECUTIVE_RECONNECTS):
            await h._cp_reconnect_session()
        await h._cp_escalate_unresponsive_session()
    elif deadline:
        response_id = "resp_native_deadline_1"
        await h._cp_dispatch_provider_event(native_response_created(h, response_id))
        if failure == "deadline-route":
            h._cp_route_notice_origin = h._cp_response_origins[response_id]
            h._cp_route_repaired_turn = h._cp_caller_turns
        if failure == "deadline-pending-settles":
            speech = h._cp_synthesize_reengagement.return_value

            async def prepare_after_settlement(text):
                ledger.settle("test-write", IntegrationOutcome.written("untrusted vendor details"))
                assert not await h._cp_send_provider(old, {"type": "response.create"})
                return speech

            h._cp_synthesize_reengagement.side_effect = prepare_after_settlement
        await h._cp_dispatch_provider_event(_native_deadline_completion(response_id))
        await h._cp_await_tail()
        await h._cp_drain_history()
        available = failure != "deadline-notice-unavailable"
        assert texts(h) == ([notice] if available else [])
        assert (_delivered_audio_count(leg, h) > 0) is available
        assert all("untrusted vendor details" not in text for text in texts(h))
        assert not [frame for frame in old.sent + fresh.sent if frame.get("type") == "response.create"]
        assert not h.debt.owed and not h.debt.remedy_attempted and h.debt.cancelled_redrives == 0
        h._cp_play_reengagement.assert_not_awaited()
        h._cp_synthesize_reengagement.assert_awaited_once_with(notice)
        assert not h._cp_speech_in_flight
        if outcome is not None:
            assert ledger.replay_of("test-write") is outcome
        if failure.endswith("-then-declined"):
            assert ledger.replay_of("declined-write") is None
            assert ledger.in_flight("declined-write") is None
            assert ledger.writes == 1
        if failure.startswith("deadline-pending"):
            if failure == "deadline-pending-settles":
                assert ledger.replay_of("test-write").status is IntegrationOutcomeStatusEnum.CONFIRMED
            else:
                assert ledger.in_flight("test-write") is not None
                ledger.settle("test-write", IntegrationOutcome.unknown("final receipt unavailable"))
    else:
        await _reconnect_closed_session(h)

    attempts = 0 if deadline else LIMITS.MAX_CONSECUTIVE_RECONNECTS if failure == "budget" else 1
    assert connect.await_count == attempts
    assert h.debt.reconnects == attempts
    assert not h._reconnect_requested
    if not deadline:
        assert _delivered_audio_count(leg, h) == 0
    if failure != "budget" and not deadline:
        assert h.provider_ws is None
    if failure == "configure":
        assert fresh.state.name == "CLOSED"
    if leg == "web":
        assert h.state.finalized
        frames = [call.args[0] for call in h.send_to_browser.await_args_list]
        assert sum(frame["type"] == "call_ended" for frame in frames) == 1
        assert next(frame for frame in frames if frame["type"] == "call_ended")["reason"] == (
            "assistant_request" if failure == "budget" or deadline else "reconnect_failed"
        )
    elif failure == "budget" or deadline:
        assert h.hangup_state.requested
        if deadline:
            await h.tasks.hangup_playback
            h.telephony_control.terminate_call.assert_awaited_once_with(h.call.call_sid)
            assert h.provider_ws is None and old.state.name == "CLOSED"
    else:
        h.finalize_call_once.assert_awaited_once()
    if failure == "budget" or deadline:
        assert sum("COMPENSATION session_abandoned" in record.message for record in caplog.records) == 1
    elif leg == "telephony":
        assert h._determine_end_call_reason() == EndCallReasonEnum.ERROR


@pytest.mark.parametrize("leg", ["web", "telephony"])
@pytest.mark.parametrize("replacement", ["caller", "assistant"])
@pytest.mark.parametrize("ordering", ["before-completion", "during-notice-preparation"])
async def test_native_deadline_exhaustion_cannot_end_a_replacement_turn(leg, replacement, ordering, monkeypatch):
    h, _chunk, texts = _delivery_leg(leg)
    h._cp_on_accepted_caller_turn()
    old = _Tape(h, [])
    h.provider_ws = old
    connect = AsyncMock()
    monkeypatch.setattr(CascadeProvider, "open_session", connect)
    entered, release = asyncio.Event(), asyncio.Event()
    notice = control_plane_module.PROVIDER_STALLED_LINE

    async def prepare(text):
        entered.set()
        await release.wait()
        return SynthesizedSpeech(b"\x01\x00" * h._cp_audio_rate, (SpeechWord(notice, 0, 900),))

    h._cp_synthesize_reengagement = AsyncMock(side_effect=prepare)

    def supersede():
        if replacement == "caller":
            h._cp_on_accepted_caller_turn()
        else:
            h._cp_tool_dispatcher.generation += 1

    response_id = "resp_native_deadline_1"
    await h._cp_dispatch_provider_event(native_response_created(h, response_id))
    try:
        if ordering == "before-completion":
            supersede()
        await h._cp_dispatch_provider_event(_native_deadline_completion(response_id))
        if ordering == "during-notice-preparation":
            async with asyncio.timeout(1):
                await entered.wait()
            supersede()
            release.set()
        await h._cp_await_tail()
        await h._cp_drain_history()
        assert not texts(h) and not _delivered_audio_count(leg, h)
        assert not h.state.finalized and not h._cp_ending
        assert h.provider_ws is old and old.state.name == "OPEN"
        assert not [frame for frame in old.sent if frame.get("type") == "response.create"]
        assert not h._reconnect_requested and h.debt.reconnects == h.debt.cancelled_redrives == 0
        connect.assert_not_awaited()
        if ordering == "before-completion":
            h._cp_synthesize_reengagement.assert_not_awaited()
        if leg == "web":
            assert not [call for call in h.send_to_browser.await_args_list if call.args[0]["type"] == "call_ended"]
        else:
            assert not h.hangup_state.requested
            h.telephony_control.terminate_call.assert_not_awaited()
    finally:
        release.set()
        await h._cp_await_tail()


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_the_debt_ladder_never_gives_up_on_a_session_the_reconnect_is_replacing(leg, monkeypatch):
    h, _chunk, _texts = _delivery_leg(leg)
    h.realtime = CascadeProvider()
    h._cp_caller_turns = 1
    replaced = _Tape(h, [])
    h.provider_ws = replaced
    h._cp_contaminated_ws = replaced
    h._cp_apply_end = AsyncMock()
    h._cp_play_prepared_reengagement = AsyncMock(return_value=True)
    monkeypatch.setattr(
        control_plane_module,
        "synthesize_timed_line",
        line_synthesizer(SynthesizedSpeech(b"\x00\x00", ())),
    )

    async def bridge_while_the_ladder_ticks(text, source, purpose):
        await h._cp_tick_response_debt()
        return True

    h._cp_play_reengagement = AsyncMock(side_effect=bridge_while_the_ladder_ticks)
    fresh = _Tape(h, [])
    connect = AsyncMock(return_value=fresh)
    monkeypatch.setattr(CascadeProvider, "open_session", connect)

    await _reconnect_closed_session(h)

    h._cp_play_reengagement.assert_awaited_once()
    h._cp_play_prepared_reengagement.assert_not_awaited()
    h._cp_apply_end.assert_not_awaited()
    connect.assert_awaited_once()
    assert h.provider_ws is fresh and replaced.state.name == "CLOSED"


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_a_reconnect_replays_an_untold_callback_fact_as_the_whisper_it_was(leg, monkeypatch):
    h, _chunk, _texts = _delivery_leg(leg)
    h.realtime = CascadeProvider()
    h._cp_play_reengagement = AsyncMock(return_value=False)
    h.provider_ws = _Tape(h, [])
    booked = CALLBACK_DONE_WHISPER.format(when="26.09 в 15:00")
    await h._cp_callback_notice("Перезвоню вам завтра в 15:00.", booked, False)
    h.provider_ws = _Tape(h, [])
    fresh = _Tape(h, [])
    monkeypatch.setattr(CascadeProvider, "open_session", AsyncMock(return_value=fresh))

    await _reconnect_closed_session(h)

    assert h.provider_ws is fresh
    restored = _canonical_content(h)
    assert restored == [f"{booked}{CALLBACK_NOT_TOLD_SUFFIX}"]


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
    h.provider_ws = _Tape(h, [])
    fresh = _Tape(h, [])
    monkeypatch.setattr(CascadeProvider, "open_session", AsyncMock(return_value=fresh))

    await _reconnect_closed_session(h)

    restored = _canonical_content(h)
    assert restored == [
        "Хочу записаться на стрижку",
        hint,
        "Конечно! На какой день вас записать?",
        "На субботу",
    ]


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_the_fresh_session_connects_while_the_reconnect_bridge_plays(leg, monkeypatch):
    h, _chunk, _texts = _delivery_leg(leg)
    h.realtime = CascadeProvider()
    h._cp_caller_turns = 1
    h.provider_ws = _Tape(h, [])
    fresh = _Tape(h, [])
    connect = AsyncMock(return_value=fresh)
    monkeypatch.setattr(CascadeProvider, "open_session", connect)
    connects_seen_by_the_bridge = []

    async def bridge(text, source, purpose):
        await asyncio.sleep(0)
        connects_seen_by_the_bridge.append(connect.await_count)
        return True

    h._cp_play_reengagement = AsyncMock(side_effect=bridge)

    await _reconnect_closed_session(h)

    assert connects_seen_by_the_bridge == [1]
    assert h.provider_ws is fresh


async def test_a_goodbye_that_starts_during_the_reconnect_bridge_is_not_cut_by_the_replaced_session(monkeypatch):
    h = _telephony_handler()
    h._cp_caller_turns = 1
    replaced = _Tape(h, [])
    h.provider_ws = replaced

    async def bridge_while_the_call_winds_down(text, source, purpose):
        await asyncio.sleep(0)
        h.hangup_state.requested = True
        return True

    h._cp_play_reengagement = AsyncMock(side_effect=bridge_while_the_call_winds_down)
    abandoned = _Tape(h, [])
    monkeypatch.setattr(CascadeProvider, "open_session", AsyncMock(return_value=abandoned))

    await _reconnect_closed_session(h)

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
async def test_a_real_answer_is_never_suppressed(leg: str):
    h, _chunk, _texts = _delivery_leg(leg)
    _attach_store(h, "vs-1")
    for delta in ["У нас три тарифа: ", "«Росток» — 9 900 рублей в месяц."]:
        h._cp_on_text_delta(delta, frozenset({"end_call"}))

    assert h.turn.is_audio_dropped("A") is False
    assert h.turn.is_audio_dropped("A") is False


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_an_assistant_without_a_knowledge_base_never_suppresses_a_denial(leg: str):
    h, _chunk, _texts = _delivery_leg(leg)
    _attach_store(h, None)
    for delta in ["Точно ", "не подскажу."]:
        h._cp_on_text_delta(delta, frozenset({"end_call"}))

    assert h.turn.is_audio_dropped("A") is False


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_the_caller_can_barge_in_over_an_off_band_answer(leg: str):
    h, _chunk, _texts = _delivery_leg(leg)
    _attach_store(h, "vs-1")
    h._cp_self_speech = "Стрижка стоит 1500 рублей."

    h._cp_on_caller_turn()

    assert h._cp_self_speech_aborted is True
    assert h._cp_playback_stopped is True


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_a_new_caller_turn_uses_only_its_own_kb_evidence(leg: str, monkeypatch):
    h, _chunk, _texts = _delivery_leg(leg)
    _attach_store(h, "vs-1")
    previous_query = "сколько стоит стрижка"
    query = "а сколько стоит окрашивание"
    backend = SimpleNamespace(search=AsyncMock(side_effect=["Стрижка — 1500 ₽", "Окрашивание — 3000 ₽"]))
    monkeypatch.setattr(control_plane_module, "get_knowledge_backend", lambda: backend)
    h._cp_launch_kb_prefetch(previous_query)
    previous_task = h._cp_kb_prefetch
    previous_turn = h._cp_caller_turns
    assert await h._cp_kb_snippets_lookup(previous_query) == "Стрижка — 1500 ₽"

    h._cp_on_caller_turn()
    h._cp_launch_kb_prefetch(query)

    assert h._cp_kb_prefetch is not previous_task
    assert h._cp_kb_prefetch.origin.caller_turn == h._cp_caller_turns != previous_turn
    assert h._cp_kb_prefetch.query == query
    assert await h._cp_kb_snippets_lookup(query) == "Окрашивание — 3000 ₽"
    assert [call.args for call in backend.search.await_args_list] == [("vs-1", previous_query), ("vs-1", query)]
    await h._cp_drain_costs()


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_one_caller_turn_gets_exactly_one_answer_even_when_the_provider_offers_two(leg: str):
    h, chunk, spoken_texts = _delivery_leg(leg)
    h._cp_play_reengagement = AsyncMock(return_value=True)
    clock = _drive_clock(h)
    tape = _Tape(
        h,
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
        ],
    )
    h.provider_ws = tape

    async for raw in tape:
        await h._cp_dispatch_provider_event(raw)
        clock.advance(0.05)
    await h._cp_await_tail()

    assert len(spoken_texts(h)) == 1
    assert tape.truncates()


def _recovery_tape(h, chunk, answer):
    done = _spoken(answer)
    done["response"]["id"] = "resp_replacement"
    return _Tape(
        h,
        [
            {"type": "response.created", "response": {"id": "resp_replacement"}},
            {"type": "response.output_text.delta", "response_id": "resp_replacement", "delta": answer},
            _audio("item_replacement", chunk) | {"response_id": "resp_replacement"},
            done,
        ],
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
    old = _Tape(h, [])
    h.provider_ws = h._cp_contaminated_ws = old
    h._cp_play_reengagement = AsyncMock(return_value=True)
    fresh = _recovery_tape(h, chunk, failure if compliant else "Лицензия стоит 4500 рублей. Передам вопрос менеджеру.")
    monkeypatch.setattr(CascadeProvider, "open_session", AsyncMock(return_value=fresh))

    await h._cp_reconnect_session()

    assert h.provider_ws is fresh
    assert not h.state.finalized
    requests = [event for event in fresh.sent if event["type"] == "response.create"]
    if delivered:
        assert requests == []
        h._cp_play_reengagement.assert_not_awaited()
    else:
        assert requests == [route_recovery_command()]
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
        h,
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
        ],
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
    replacement = _recovery_tape(h, chunk, answer)
    monkeypatch.setattr(CascadeProvider, "open_session", AsyncMock(return_value=replacement))

    await h._cp_reconnect_session()

    assert h.provider_ws is replacement and not h.state.finalized
    redrives = [event for event in replacement.sent if event["type"] == "response.create"]
    assert len(redrives) == 1
    restored = _canonical_content(h)
    assert restored == [question, speech_text(prefix, True)]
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


@pytest.mark.parametrize("leg", ["web", "telephony"])
@pytest.mark.parametrize("arrival", ["before-reconnect", "during-reconnect"])
async def test_a_native_read_receipt_survives_reconnect_exactly_once(
    leg,
    arrival,
    assistant_config_factory,
    monkeypatch,
    native_vendor_seams,
):
    h, _chunk, texts = _delivery_leg(leg)
    h.assistant_config = assistant_config_factory()
    dispatcher = h._cp_tool_dispatcher
    dispatcher.ctx = replace(dispatcher.ctx, assistant_config=h.assistant_config)
    await offer_integrations(dispatcher, [FIND_AVAILABLE_SLOTS], monkeypatch)
    arguments = {"service_id": 42, "date": "2026-09-11"}
    question = "Есть свободное время на услугу сорок два, одиннадцатого сентября?"
    result_text = "Свободные слоты на 2026-09-11: 14:00, 16:30"
    dispatched, release = asyncio.Event(), asyncio.Event()

    async def read(**kwargs):
        assert kwargs["tool_name"] == FIND_AVAILABLE_SLOTS.name
        assert kwargs["arguments"] == arguments
        assert kwargs["is_current"]()
        dispatched.set()
        await release.wait()
        return IntegrationOutcome.read(result_text)

    vendor = AsyncMock(side_effect=read)
    monkeypatch.setattr("src.handlers.call_helpers.tool_dispatch.dispatch_integration_tool", vendor)
    h._cp_play_reengagement = AsyncMock(return_value=True)
    h.provider_ws = _Tape(h, [])
    h._cp_on_accepted_caller_turn()
    await h._cp_commit_caller_turn(question, TurnPlacementEnum.NEW_TURN)
    read_task = asyncio.create_task(
        h._cp_dispatch_off_band_tool(
            FIND_AVAILABLE_SLOTS.name,
            arguments,
            dispatcher.generation,
            h._cp_capture_tool_authority(),
        )
    )
    await asyncio.wait_for(dispatched.wait(), 3)
    native_open_session = CascadeProvider.open_session
    replacement = _Tape(h, [])
    monkeypatch.setattr(CascadeProvider, "open_session", AsyncMock(return_value=replacement))
    try:
        if arrival == "before-reconnect":
            release.set()
            assert await read_task == IntegrationOutcome.read(result_text)
        await h._cp_reconnect_session()
        assert h.provider_ws is replacement and not h.state.finalized
        if arrival == "during-reconnect":
            assert not read_task.done()
            release.set()
            assert await read_task == IntegrationOutcome.read(result_text)
        await h._cp_drain_history()
        context = h._cp_composed_context(h._cp_tool_generation(), [])
        receipts = [item for item in context if item.get("type") == "tool_receipt"]
        assert len(receipts) == 1
        evidence = receipts[0]
        receipt = ActionOutcome.model_validate(evidence["receipt"])
        assert receipt.tool_name == FIND_AVAILABLE_SLOTS.name
        assert receipt.outcome == IntegrationOutcome.read(result_text).status
        assert receipt.summary == "Данные получены"
        assert result_text in evidence["result"]
        assert any(item.get("role") == "user" and item["content"] == question for item in context)
        answer = "Свободное время — 14:00 и 16:30. Какое вам подходит?"
        native_vendor_seams.reply["speech"] = answer
        native_vendor_seams.prime_prepared_lines(h)
        monkeypatch.setattr(CascadeProvider, "open_session", native_open_session)
        await run_native_turn(h, b"", [])
        assert len(native_vendor_seams.requests) == 1
        generation = orjson.dumps(native_vendor_seams.requests[0]["messages"]).decode()
        assert result_text in generation and question in generation
        assert texts(h) == [answer]
        assert _delivered_audio_count(leg, h) > 0
        assert h.debt.answered_turn == h._cp_caller_turns
    finally:
        release.set()
        await asyncio.gather(read_task, return_exceptions=True)
    vendor.assert_awaited_once()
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
    assert dispatcher.ledger.writes == 0


@pytest.mark.parametrize("leg", ["web", "telephony"])
@pytest.mark.parametrize("new_started_first", [False, True])
async def test_a_new_response_is_audible_after_a_superseded_suppressed_response(leg, new_started_first):
    h, chunk, _texts = _delivery_leg(leg)
    h.provider_ws = _Tape(h, [])
    h._cp_record_response_usage = AsyncMock()

    async def emit(event):
        if event["type"] == "response.created":
            event = native_response_created(h, event["response"]["id"])
        await h._cp_dispatch_provider_event(event)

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
    h.provider_ws = _Tape(h, [])
    h._cp_record_response_usage = AsyncMock()
    h._launch_control_decision = Mock()
    h._cp_spawn_control_tail = Mock()
    h._cp_on_caller_turn()

    async def emit(event):
        if event["type"] == "response.created":
            event = native_response_created(h, event["response"]["id"])
        await h._cp_dispatch_provider_event(event)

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
@pytest.mark.parametrize("selected", [ControlAction.STAY, ControlAction.ROUTE])
async def test_a_native_route_cannot_steer_a_session_replaced_while_it_ran(leg: str, selected: ControlAction):
    h, _chunk, _texts = _delivery_leg(leg)
    teammate = TeammateRef(assistant_id=uuid4(), name="QA Продажи", specialty="цены и тарифы")
    h.assistant_config.teammates = [teammate]
    outcome = ControlOutcome(selected, teammate if selected is ControlAction.ROUTE else None, None)
    replacement = AsyncMock()
    replacement.state.name = "OPEN"
    h.provider_ws = _Tape(h, [])
    h._cp_on_caller_turn()
    response_id = "resp_native_selection"
    await h._cp_dispatch_provider_event(native_response_created(h, response_id))

    async def classify(messages):
        assert messages[0].content == "Хочу узнать про тарифы и цены."
        await h._cp_close_provider()
        h.provider_ws = replacement
        return outcome

    h._cp_classify = AsyncMock(side_effect=classify)
    h._apply_control_decision = AsyncMock()
    h._control_task = h._start_control([MessageBuilder.caller_message("Хочу узнать про тарифы и цены.")])
    h._cp_control_turn = h._cp_caller_turns

    assert await h._cp_composed_route(response_id) is None
    h._cp_classify.assert_awaited_once()
    h._apply_control_decision.assert_not_awaited()
    assert h.transfer_count == 0
    replacement.send.assert_not_awaited()


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_the_greeting_plants_a_single_no_regreet_whisper(leg: str):
    h, chunk, _texts = _delivery_leg(leg)
    clock = _drive_clock(h)
    h.state.waiting_for_initial_greeting = True
    tape = _Tape(
        h,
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
        ],
    )
    h.provider_ws = tape

    async for raw in tape:
        await h._cp_dispatch_provider_event(raw)
        clock.advance(0.4)
    await h._cp_await_tail()

    whispers = [whisper for whisper in h._cp_standing_whispers or [] if "НЕ здоровайся" in whisper.text]
    assert len(whispers) == 1
    assert whispers[0].caller_turn < h._cp_caller_turns
    assert not any(
        "НЕ здоровайся" in item.get("content", "") for item in h._cp_composed_context(h._cp_tool_generation(), [])
    )


@pytest.mark.parametrize("leg", ["web", "telephony"])
@pytest.mark.parametrize(
    "continuation_fails,wordless_interruption",
    [(False, False), (True, False), (False, True)],
    ids=["complete", "failed-before-audio", "wordless-onset"],
)
async def test_a_native_truncated_answer_continues_once_from_canonical_history(
    leg,
    monkeypatch,
    native_vendor_seams,
    continuation_fails,
    wordless_interruption,
):
    h, _chunk, spoken_texts = _delivery_leg(leg)
    clock = _drive_clock(h)
    clock.advance(1)
    question = "Расскажите, сколько это стоит"
    h._cp_on_accepted_caller_turn()
    await h._cp_commit_caller_turn(question, TurnPlacementEnum.NEW_TURN)
    partial = "Первый — «Росток» за 9 900 рублей. Третий — «Оазис» за"
    answer = "«Оазис» стоит 99 000 рублей в месяц, включено 10 000 минут."
    native_vendor_seams.reply["speech"] = partial
    native_vendor_seams.prime_prepared_lines(h)
    client = cascade_module.get_yandex_vector_store_client()
    generate = client.chat.completions.create
    attempts = 0
    continuation_started = asyncio.Event()
    received = bytearray()

    class EmptyRecognizer:
        def __init__(self):
            self.finished = asyncio.Event()

        async def send(self, pcm):
            received.extend(pcm)

        async def finish(self):
            self.finished.set()

        async def __aiter__(self):
            await self.finished.wait()
            yield TranscriptUpdate("", True)

    if wordless_interruption:
        monkeypatch.setattr(
            cascade_module,
            "get_speech_transcriber",
            lambda: SimpleNamespace(open=lambda *args: EmptyRecognizer()),
        )

    async def complete(**request):
        nonlocal attempts
        attempts += 1
        result = await generate(**request)
        if wordless_interruption and attempts == 2:
            continuation_started.set()
            await asyncio.Event().wait()
        if continuation_fails and attempts == 2:
            raise RuntimeError("Generation unavailable before continuation audio")
        native_vendor_seams.reply["speech"] = answer
        return result

    client.chat.completions.create = complete
    monkeypatch.setattr(cascade_module, "get_yandex_vector_store_client", lambda: client)

    async def interrupt_continuation():
        await continuation_started.wait()
        await h._cp_await_tail()
        assert spoken_texts(h) == [partial]
        assert h.debt.truncation_remedied
        continuation_id = h.provider_ws.reply.identity
        clock.advance(0.1)
        await h._cp_own_playout(False)
        await h._cp_run_caller_intent(NotifyCallerSpeaking(True))
        await h._cp_run_caller_intent(NotifyCallerSpeaking(False))
        rate = h._cp_audio_rate
        frames = (b"\x10\x27" * (rate // 50),) * 100
        await h._cp_run_caller_intent(ForwardCallerAudio(frames, rate, len(frames)))
        input_id = h.provider_ws.input.identity
        await h._cp_run_caller_intent(CommitCallerTurn(EndpointReasonEnum.MODEL, 0.99, clock.now(), 0, False))
        await h._cp_run_caller_intent(RequestReply(ReplyKindEnum.TURN, False))
        return continuation_id, input_id

    interruption = asyncio.create_task(interrupt_continuation()) if wordless_interruption else None
    try:
        _session, events = await run_native_turn(h, b"", [])
        interrupted = await interruption if interruption is not None else None
    finally:
        if interruption is not None:
            interruption.cancel()
            await asyncio.gather(interruption, return_exceptions=True)

    expected_attempts = 3 if continuation_fails or wordless_interruption else 2
    assert len(native_vendor_seams.requests) == expected_attempts
    assert native_vendor_seams.synthesized == [partial, answer]
    assert len([event for event in events if event["type"] == "response.created"]) == expected_attempts + int(
        wordless_interruption
    )
    assert sum(event["type"] == "response.done" and event["response"]["status"] == "failed" for event in events) == int(
        continuation_fails
    )
    assert len(spoken_texts(h)) == 2 and spoken_texts(h)[-1] == answer
    assert h.debt.answered_turn == h._cp_caller_turns
    if interrupted is not None:
        continuation_id, input_id = interrupted
        assert received
        assert not any(
            event["type"] == "response.output_audio.delta" and event["response_id"] == continuation_id
            for event in events
        )
        assert any(
            event["type"] == "response.done"
            and event["response"]["id"] == continuation_id
            and event["response"]["status"] == "cancelled"
            for event in events
        )
        transcription = next(
            event for event in events if event["type"] == "conversation.item.input_audio_transcription.completed"
        )
        assert transcription["item_id"] == input_id
        assert transcription["transcript"] == "" and not transcription["incomplete"]
        assert [m.content for m in h.state.messages if m.speaker is SpeakerEnum.CALLER] == [question]
        assert (h._cp_compensations or {}).get("wordless_turn_retracted") == 1
        assert (h._cp_compensations or {}).get("owed_reply_redriven") == 1
    follow_up = native_vendor_seams.requests[-1]["messages"]
    assert sum(item.get("role") == "user" and item.get("content") == question for item in follow_up) == 1
    assert partial in str(follow_up)


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_an_empty_done_racing_a_live_answer_never_cuts_it(leg: str):
    h, chunk, spoken_texts = _delivery_leg(leg)
    h._cp_play_reengagement = AsyncMock(return_value=True)
    clock = _drive_clock(h)
    tape = _Tape(
        h,
        [
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            _caller_said("хорошо а сколько это стоит"),
            _EMPTY_RESPONSE,
            {"type": "response.created"},
            _audio("B", chunk),
        ],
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
async def test_a_delayed_truncated_response_gets_exactly_one_continuation(leg: str):
    h, chunk, _texts = _delivery_leg(leg)
    h._cp_play_reengagement = AsyncMock(return_value=True)
    clock = _drive_clock(h)
    tape = _Tape(
        h,
        [
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            _caller_said("Расскажите про тарифы?"),
            {"type": "response.created"},
            _audio("A", chunk),
            _spoken("Первый — «Росток» за 9 900 рублей. Третий — «Оазис» за"),
        ],
    )
    h.provider_ws = tape

    iterator = tape.__aiter__()
    for _ in range(5):
        await h._cp_dispatch_provider_event(await anext(iterator))
        clock.advance(0.3)
    clock.advance(TIMEOUTS.PROVIDER_QUIET_DEADLINE * 3)
    await h._cp_tick_response_debt()
    assert directed_requests(tape.sent) == []
    await h._cp_dispatch_provider_event(await anext(iterator))
    await h._cp_await_tail()

    continues = [directive for directive in directed_requests(tape.sent) if directive and "оборвался" in directive]
    assert len(continues) == 1


async def test_machinery_in_a_committed_turn_trips_the_invariant_counter():
    h, _, _ = _delivery_leg("web")
    h._cp_observe_commit('хорошо, записываю. {"services": [{"id": 101}]}')
    assert dict(h._cp_compensations) == {"invariant_machinery_committed": 1}

    clean, _, _ = _delivery_leg("web")
    clean._cp_observe_commit("Записала вас на четырнадцать часов, ждём вас.")
    assert clean._cp_compensations is None


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_a_redrive_cannot_reopen_an_answered_turn_without_an_owed_continuation(leg):
    h, _, _ = _delivery_leg(leg)
    tape = _Tape(h, [])
    h.provider_ws = tape
    h._cp_caller_turns = 1
    h.debt.answered_turn = 1
    await h._cp_redrive_answer(tape, {"type": "response.create"})
    assert dict(h._cp_compensations) == {"invariant_remedy_on_answered": 1}
    assert directed_requests(tape.sent) == []

    h.debt.continuation_expected = True
    await h._cp_redrive_answer(tape, {"type": "response.create"})
    assert dict(h._cp_compensations) == {"invariant_remedy_on_answered": 1}
    assert len(directed_requests(tape.sent)) == 1

    h.debt.continuation_expected = False
    h._cp_caller_turns += 1
    await h._cp_redrive_answer(tape, {"type": "response.create"})
    assert len(directed_requests(tape.sent)) == 2


@pytest.mark.parametrize("leg", ["web", "telephony"])
@pytest.mark.parametrize("delivered", [False, True])
async def test_a_patience_held_reply_never_marks_the_turn_answered(leg: str, delivered: bool):
    h, chunk, _texts = _delivery_leg(leg)
    h._cp_play_reengagement = AsyncMock(return_value=True)
    clock = _drive_clock(h)
    _park_the_patience_release(h)
    h.debt.reconnects = LIMITS.MAX_CONSECUTIVE_RECONNECTS
    tape = _Tape(
        h,
        [
            {"type": "input_audio_buffer.speech_stopped"},
            _caller_said("я хотел спросить про"),
            {"type": "response.created"},
            _audio("A", chunk),
            _EMPTY_RESPONSE,
        ],
    )
    h.provider_ws = tape

    async for raw in tape:
        await h._cp_dispatch_provider_event(raw)
        clock.advance(0.1)
    await h._cp_await_tail()

    assert h.turn.held_deltas
    assert not h.turn.audio_forwarded
    assert h.debt.answered_turn == -1
    assert h.debt.reconnects == LIMITS.MAX_CONSECUTIVE_RECONNECTS

    clock.advance(TIMEOUTS.PROVIDER_QUIET_DEADLINE * 3)
    await h._cp_tick_response_debt()
    await h._cp_await_tail()

    compensations = dict(h._cp_compensations or {})
    assert not any(k.startswith("invariant_") for k in compensations)
    if h._patience_task is not None and not h._patience_task.done():
        h._patience_task.cancel()
        await asyncio.gather(h._patience_task, return_exceptions=True)
    if not delivered:
        h._cp_send_response_audio = AsyncMock(return_value=False)
    assert await h._cp_release_patience_now() is delivered
    assert _delivered_audio_count(leg, h) == int(delivered)
    assert h.debt.reconnects == (0 if delivered else LIMITS.MAX_CONSECUTIVE_RECONNECTS)
    assert h.debt.answered_turn == (h._cp_caller_turns if delivered else -1)


@pytest.mark.parametrize("leg", ["web", "telephony"])
@pytest.mark.parametrize("text", ["да", "Работаем до 21:00", "У нас три тарифа: «Росток», «Дерево» и «Оазис»."])
async def test_a_completed_answer_pays_the_debt_before_a_late_continuation_stalls(leg: str, text: str):
    h, chunk, _texts = _delivery_leg(leg)
    h._cp_play_reengagement = AsyncMock(return_value=True)
    clock = _drive_clock(h)
    tape = _Tape(
        h,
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
        ],
    )
    h.provider_ws = tape

    iterator = tape.__aiter__()
    await h._cp_dispatch_provider_event(await anext(iterator))
    await h._cp_dispatch_provider_event(await anext(iterator))
    clock.advance(TIMEOUTS.PROVIDER_QUIET_DEADLINE * 3)
    await h._cp_tick_response_debt()
    await h._cp_dispatch_provider_event(await anext(iterator))
    await h._cp_await_tail()
    assert _texts(h) == [text]
    await h._cp_dispatch_provider_event(await anext(iterator))
    clock.advance(TIMEOUTS.PROVIDER_QUIET_DEADLINE * 3)
    await h._cp_tick_response_debt()
    await h._cp_await_tail()

    compensations = dict(h._cp_compensations or {})
    assert not any(k.startswith("invariant_") for k in compensations)
    assert h.debt.owed_since == 0.0
    if h._patience_task is not None and not h._patience_task.done():
        h._patience_task.cancel()
