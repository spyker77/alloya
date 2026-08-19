import asyncio
import base64
import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import orjson
import pytest
import websockets
from tests.handlers._factories import DrivenClock, make_call_handler, make_web_handler

from src.enums.telephony import SpeakerEnum
from src.handlers.call import CallWebSocketHandler
from src.handlers.call_helpers.constants import TIMEOUTS
from src.handlers.call_helpers.events import OpenAIEventDispatcher
from src.handlers.call_helpers.messages import MessageInput
from src.handlers.call_helpers.provider import is_recoverable_provider_error
from src.handlers.call_helpers.realtime_provider import OpenAIRealtimeProvider, YandexRealtimeProvider
from src.handlers.call_helpers.state import CallState, HangupState, TokenUsage
from src.handlers.call_helpers.turn_engine import TurnEngine
from src.handlers.web_call import WebCallHandler, WebCallState


class _Tape:
    # A recorded provider session played back: async-iterates a FIXED event list and records the handler's
    # .send()s. Unlike a fake, it does NOT react (no WAITING_FOR_TOOL_RESULT / auto-VAD) — so it can't drift from
    # Yandex; check_realtime_conformance.py is what keeps these event shapes honest against the live provider.
    def __init__(self, events: list[dict], drop_at_end: bool = False) -> None:
        self._raw = [orjson.dumps(e).decode() for e in events]
        self.sent: list[dict] = []
        self.state = SimpleNamespace(name="OPEN")
        self._drop_at_end = drop_at_end  # after the events, raise as if the provider socket died mid-session

    async def send(self, message: str) -> None:
        self.sent.append(orjson.loads(message))

    def __aiter__(self):
        return self._iter()

    async def _iter(self):
        for raw in self._raw:
            yield raw
        if self._drop_at_end:
            raise websockets.ConnectionClosedError(None, None)

    def truncates(self) -> list[dict]:
        return [m for m in self.sent if m.get("type") == "conversation.item.truncate"]


_WEB_CHUNK = base64.b64encode(b"hi").decode()  # opaque audio (OPENAI provider forwards it verbatim)
_PCM24 = base64.b64encode(b"\x00\x01" * 240).decode()  # 480 B PCM16 @ 24kHz — valid input for the μ-law normalize


def _replay_config() -> SimpleNamespace:
    return SimpleNamespace(teammates=[], workspace_id=None, name="Replay", description=None, specialty=None)


def _audio(item_id: str, delta: str) -> dict:
    return {"type": "response.output_audio.delta", "item_id": item_id, "delta": delta}


def _web_handler(realtime) -> WebCallHandler:
    h = make_web_handler()
    h.session_id = "replay-web"
    h.state = WebCallState(session_id="replay-web")
    h.state.waiting_for_initial_greeting = False  # skip the VAD-enable task
    h.tool_names = frozenset({"end_call"})
    h.realtime = realtime  # explicit per test: the adapter IS the thing under test (meters_audio_seconds/speaks_pcm)
    h._control_task = None
    h._last_control_caller_msg = None
    h._routed_this_utterance = False
    h.assistant_config = _replay_config()
    h.send_to_browser = AsyncMock()
    return h


async def test_web_replay_forwards_bargein_resumes_and_closes():
    h = _web_handler(OpenAIRealtimeProvider())
    tape = _Tape(
        [
            {"type": "session.created"},
            {"type": "conversation.item.input_audio_transcription.completed", "transcript": "Здравствуйте"},
            _audio("A", _WEB_CHUNK),  # forwarded
            _audio("A", _WEB_CHUNK),  # forwarded
            {"type": "input_audio_buffer.speech_started"},  # barge-in → truncate + discard A
            _audio("A", _WEB_CHUNK),  # tail while caller speaks → dropped
            {"type": "input_audio_buffer.speech_stopped"},
            _audio("A", _WEB_CHUNK),  # tail after caller stops → still dropped (discard gate)
            _audio("B", _WEB_CHUNK),  # genuinely new response → resumes
            {
                "type": "response.done",
                "response": {
                    "output": [{"type": "function_call", "name": "end_call", "call_id": "c1", "arguments": "{}"}]
                },
            },  # → finalized
            _audio("C", _WEB_CHUNK),  # AFTER finalize → loop must break before this
        ]
    )
    h.provider_ws = tape

    await h.send_to_browser_from_openai()
    await h._cp_await_tail()

    audio = [c.args[0]["audio"] for c in h.send_to_browser.call_args_list if c.args[0].get("type") == "audio"]
    assert len(audio) == 3

    assert tape.truncates() and tape.truncates()[0]["item_id"] == "A"  # barge-in truncated the active item
    assert any(c.args[0].get("type") == "transcript" for c in h.send_to_browser.call_args_list)
    assert h.state.finalized is True  # end_call closed the session
    assert any(c.args[0].get("type") == "call_ended" for c in h.send_to_browser.call_args_list)


async def test_web_replay_resumes_after_dropped_speech_stopped():
    h = _web_handler(OpenAIRealtimeProvider())
    tape = _Tape(
        [
            {"type": "session.created"},
            _audio("A", _WEB_CHUNK),  # forwarded; last_assistant_item = A
            {"type": "input_audio_buffer.speech_started"},  # barge-in → caller_speaking=True, discard A
            _audio("A", _WEB_CHUNK),  # A tail → dropped
            # NO speech_stopped — provider dropped it; caller_speaking stays stuck True
            _audio("B", _WEB_CHUNK),  # genuinely new item → must clear the latch + resume
        ]
    )
    h.provider_ws = tape

    await h.send_to_browser_from_openai()

    audio = [c.args[0]["audio"] for c in h.send_to_browser.call_args_list if c.args[0].get("type") == "audio"]
    assert len(audio) == 2
    assert h.turn.caller_speaking is False  # recovered despite the missing speech_stopped


COMMITTED_CAPTURES = ["yandex_capture_bargein.json"]


def _load_capture(name: str) -> list[dict]:
    path = Path(__file__).parent / "fixtures" / name
    if not path.exists():
        if name in COMMITTED_CAPTURES:
            pytest.fail(f"committed capture fixture missing: {name}")
        pytest.skip(f"capture fixture not recorded yet: {name} — run `check_realtime_conformance.py capture`")
    return orjson.loads(path.read_bytes())["events"]


async def test_web_replay_real_captured_yandex_session():
    events = _load_capture("yandex_capture_bargein.json")
    h = _web_handler(YandexRealtimeProvider())  # real Yandex frames MUST replay through the Yandex adapter
    tape = _Tape(events)
    h.provider_ws = tape

    await h.send_to_browser_from_openai()

    sent = [c.args[0] for c in h.send_to_browser.call_args_list]
    assert any(m.get("type") == "audio" for m in sent)
    assert sum(1 for m in sent if m.get("type") == "transcript") >= 2
    assert tape.truncates()


def _telephony_handler() -> CallWebSocketHandler:
    h = make_call_handler()
    h.call_id = "replay-tel"
    h.state = CallState()
    h.state.latest_media_timestamp = 1000  # carrier media clock (set by the media stream in production)
    h.hangup_state = HangupState()
    h.tokens = TokenUsage()
    h.realtime = YandexRealtimeProvider()
    h.recorder = None
    h.live_manager = None
    h.call = SimpleNamespace(id="call-1", workspace_id=None)
    h.assistant_config = _replay_config()
    h._control_task = None
    h._last_control_caller_msg = None
    h._routed_this_utterance = False
    h.websocket = AsyncMock()
    h.telephony = SimpleNamespace(
        stream_id="MZ_test",
        send_audio=AsyncMock(return_value=True),
        send_clear=AsyncMock(),
        send_mark=AsyncMock(return_value=True),
    )
    h.update_call_messages = AsyncMock()
    h.finalize_call_once = AsyncMock()
    h.openai_dispatcher = OpenAIEventDispatcher()
    h._setup_event_handlers()
    return h


async def test_telephony_replay_normalizes_forwards_and_discards_bargein_tail():
    h = _telephony_handler()
    tape = _Tape(
        [
            {"type": "conversation.item.input_audio_transcription.completed", "transcript": "Здравствуйте"},
            _audio("A", _PCM24),  # → normalize → send_audio (forwarded)
            {"type": "input_audio_buffer.speech_started"},  # barge-in → truncate + send_clear + discard A
            _audio("A", _PCM24),  # tail past truncate → dropped by item_id
            _audio("B", _PCM24),  # new response → resumes
        ]
    )
    h.provider_ws = tape

    await h.receive_from_provider()

    assert h.telephony.send_audio.await_count == 2
    assert tape.truncates() and tape.truncates()[0]["item_id"] == "A"
    h.telephony.send_clear.assert_awaited_once()  # carrier buffer flushed on barge-in
    forwarded = h.telephony.send_audio.await_args_list[0].args[1]
    assert forwarded != _PCM24
    h.finalize_call_once.assert_not_called()  # no exception fell through the loop


_ERR_EMPTY_TEXT = {"type": "error", "error": {"code": "INVALID_ARGUMENT", "message": "Empty text"}}  # benign flake
_ERR_FATAL = {"type": "error", "error": {"code": "INTERNAL", "message": "boom"}}  # unrecognised → must end the call


async def test_telephony_survives_provider_drop_mid_stream():
    h = _telephony_handler()
    tape = _Tape([_audio("A", _PCM24)], drop_at_end=True)
    h.provider_ws = tape

    await h.receive_from_provider()  # must NOT raise

    assert h.telephony.send_audio.await_count == 1  # pre-drop audio still reached the carrier
    h.finalize_call_once.assert_awaited_once()  # dropped socket → one clean finalize, no crash


async def test_telephony_recoverable_error_keeps_call_alive():
    h = _telephony_handler()
    h._maybe_recover_dead_turn = AsyncMock()
    h.request_hangup = AsyncMock()
    tape = _Tape([_audio("A", _PCM24), _ERR_EMPTY_TEXT, _audio("B", _PCM24)])
    h.provider_ws = tape

    await h.receive_from_provider()

    assert h.telephony.send_audio.await_count == 2
    h.request_hangup.assert_not_called()
    h.finalize_call_once.assert_not_called()
    h._maybe_recover_dead_turn.assert_awaited()  # the real classifier recognised the flake and recovered


async def test_telephony_fatal_error_ends_call():
    h = _telephony_handler()
    h.request_hangup = AsyncMock()
    tape = _Tape([_audio("A", _PCM24), _ERR_FATAL])
    h.provider_ws = tape

    await h.receive_from_provider()

    assert h.hangup_state.provider_error is True
    h.request_hangup.assert_awaited_once()


async def test_web_survives_provider_drop_mid_stream():
    h = _web_handler(OpenAIRealtimeProvider())
    tape = _Tape([_audio("A", _WEB_CHUNK)], drop_at_end=True)
    h.provider_ws = tape

    await h.send_to_browser_from_openai()  # must NOT raise

    audio = [c.args[0] for c in h.send_to_browser.call_args_list if c.args[0].get("type") == "audio"]
    assert len(audio) == 1  # pre-drop audio forwarded
    assert h.state.finalized is False  # a provider drop alone does not end a web call


async def test_web_recoverable_error_keeps_call_alive():
    h = _web_handler(OpenAIRealtimeProvider())
    h._maybe_recover_dead_turn = AsyncMock()
    tape = _Tape([_audio("A", _WEB_CHUNK), _ERR_EMPTY_TEXT, _audio("B", _WEB_CHUNK)])
    h.provider_ws = tape

    await h.send_to_browser_from_openai()

    assert h.state.finalized is False
    audio = [c.args[0] for c in h.send_to_browser.call_args_list if c.args[0].get("type") == "audio"]
    assert len(audio) == 2  # kept streaming across the benign error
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
    h._cp_play_reengagement = AsyncMock()  # bridge audio covered by dedicated tests; focus is the outer-while resume
    h.assistant_config = _replay_config()
    h.realtime.connection_params = lambda _m: ("ws://fake", {})
    h.system_message = "BASE"
    h.state.messages = [MessageInput(speaker=SpeakerEnum.CALLER, content="расскажи о сервисе")]

    fresh = _Tape([_audio("B", _PCM24)])  # the reconnected session streams a real answer
    h._cp_push_session_update = AsyncMock()
    monkeypatch.setattr("src.handlers.call_helpers.control_plane.connect_realtime_ws", AsyncMock(return_value=fresh))
    h.provider_ws = _Tape([_ERR_EMPTY_TEXT, _ERR_EMPTY_TEXT])  # streak reaches 2 → reconnect requested

    await h.receive_from_provider()

    assert h.provider_ws is fresh  # the loop rebound to the reconnected socket and resumed on it
    assert h._reconnect_count == 1
    assert h.telephony.send_audio.await_count == 1  # audio from the FRESH session was forwarded
    h.finalize_call_once.assert_not_called()  # clean resume, no error finalize


async def test_web_empty_text_loop_reconnects_and_resumes(monkeypatch):
    h = _web_handler(OpenAIRealtimeProvider())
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

    assert h.provider_ws is fresh and h._reconnect_count == 1
    audio = [c.args[0] for c in h.send_to_browser.call_args_list if c.args[0].get("type") == "audio"]
    assert len(audio) == 1  # audio from the reconnected session forwarded (resumed)
    assert h.state.finalized is False  # clean resume, not ended


async def test_a_provider_state_complaint_does_not_kill_the_call():
    err = {"message": "Invalid request: illegal command FinalizeUserUtterance in state AGENT_PROCESSING"}
    assert is_recoverable_provider_error(err) is True


async def test_the_pump_keeps_reading_while_the_control_tail_runs():
    handler = make_web_handler()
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

    assert not [m for m in tape.sent if m.get("type") == "response.create"]
    assert handler._reconnect_requested is False
    handler._cp_play_reengagement.assert_not_awaited()


def _spoken(text: str) -> dict:
    return {
        "type": "response.done",
        "response": {"output": [{"type": "message", "content": [{"type": "output_audio", "transcript": text}]}]},
    }


_EMPTY_RESPONSE = {"type": "response.done", "response": {"output": []}}


async def test_a_spurious_empty_response_does_not_re_prompt_an_answered_turn():
    h = _web_handler(OpenAIRealtimeProvider())
    h._cp_play_reengagement = AsyncMock(return_value=True)
    tape = _Tape(
        [
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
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
    h._cp_play_reengagement = AsyncMock(return_value=True)
    tape = _Tape(
        [
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            _audio("A", _WEB_CHUNK),
            _spoken("Хорошо, записываю."),
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            _caller_said("а во сколько вы работаете?"),  # a new turn is a new QUESTION, not just a sound
            _EMPTY_RESPONSE,
        ]
    )
    h.provider_ws = tape

    await h.send_to_browser_from_openai()
    await h._cp_await_tail()

    assert [m for m in tape.sent if m.get("type") == "response.create"]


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

    assert h._cp_answered_turn != h._cp_caller_turns


async def test_a_barged_in_answer_does_not_settle_the_turn_the_caller_moved_to():
    h = _web_handler(OpenAIRealtimeProvider())
    h._cp_play_reengagement = AsyncMock(return_value=True)
    tape = _Tape(
        [
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            _audio("A", _WEB_CHUNK),
            {"type": "input_audio_buffer.speech_started"},  # caller cuts in — this is now a NEW turn
            {"type": "input_audio_buffer.speech_stopped"},
            _caller_said("нет, лучше на среду"),  # a REAL cut-in leaves a transcript; noise does not
            _spoken("…записываю вас на"),
            _EMPTY_RESPONSE,
        ]
    )
    h.provider_ws = tape

    await h.send_to_browser_from_openai()
    await h._cp_await_tail()

    assert [m for m in tape.sent if m.get("type") == "response.create"]


def _caller_said(text: str) -> dict:
    return {"type": "conversation.item.input_audio_transcription.completed", "transcript": text}


async def test_noise_over_an_answer_never_makes_the_assistant_repeat_itself():
    h = _web_handler(OpenAIRealtimeProvider())
    h._cp_play_reengagement = AsyncMock(return_value=True)
    tape = _Tape(
        [
            {"type": "input_audio_buffer.speech_started"},
            {"type": "input_audio_buffer.speech_stopped"},
            _caller_said("а сколько это стоит"),
            {"type": "response.created"},  # the provider announces every response before it streams
            _audio("A", _WEB_CHUNK),
            {"type": "input_audio_buffer.speech_started"},  # echo/noise, and NO transcript follows it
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
    assert spoken[0].startswith("У нас три тарифа: «Росток» — 9 900 рублей в месяц.")


def _drive_clock(h) -> DrivenClock:
    h.clock = DrivenClock()
    h.turn = TurnEngine(h.clock.now)  # a turn may never age on a different clock than its handler
    return h.clock


def _web_spoken(h) -> list[str]:
    return [m.content for m in h.state.messages if m.speaker is SpeakerEnum.ASSISTANT]


def _telephony_spoken(h) -> list[str]:
    return [
        call.args[0].content
        for call in h.update_call_messages.await_args_list
        if call.args and call.args[0].speaker is SpeakerEnum.ASSISTANT
    ]


def _delivery_leg(leg: str) -> tuple[object, str, object]:
    if leg == "web":
        return _web_handler(OpenAIRealtimeProvider()), _WEB_CHUNK, _web_spoken
    return _telephony_handler(), _PCM24, _telephony_spoken  # same control plane, different transport


def _delivery_tape(chunk: str, noise: bool, cut_in: bool, audible: bool, trailing_empty: bool) -> list[dict]:
    events: list[dict] = [
        {"type": "input_audio_buffer.speech_started"},
        {"type": "input_audio_buffer.speech_stopped"},
        _caller_said("а сколько это стоит"),
        {"type": "response.created"},
    ]
    if audible:
        events.append(_audio("A", chunk))  # a silent turn streams no audio either — that IS the empty-text shape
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
    # Every expectation this case asserts, derived once and named — an assert should compare, never decide.
    real_caller_turns = 2 if cut_in else 1
    answered_turn = 1 if audible else 0  # which caller turn got an answer; 0 = none did
    spoken_answers = 1 if audible else 0  # how many audible answers the tape commits
    owed = answered_turn < real_caller_turns

    h, chunk, spoken_texts = _delivery_leg(leg)
    h._cp_play_reengagement = AsyncMock(return_value=True)
    clock = _drive_clock(h)
    tape = _Tape(_delivery_tape(chunk, noise, cut_in, audible, trailing_empty))
    h.provider_ws = tape

    async for raw in tape:
        await h._cp_dispatch_provider_event(raw)
        clock.advance(0.05)  # events arrive spread over time; a simultaneous tape hides every deadline
    await h._cp_await_tail()
    clock.advance(TIMEOUTS.PROVIDER_QUIET_DEADLINE + 1.0)
    await h._cp_tick_response_debt()

    assert h._cp_answered_turn <= 1  # a response answers the turn it STARTED in, never one the caller moved to
    reprompts = [m for m in tape.sent if m.get("type") == "response.create"]
    assert bool(reprompts) is owed
    assert len(reprompts) <= 1
    spoken = spoken_texts(h)
    assert len(spoken) == spoken_answers


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_a_provider_5xx_costs_a_reconnect_not_the_callers_call(leg: str):
    h, _chunk, _spoken = _delivery_leg(leg)
    tape = _Tape(
        [
            {
                "type": "error",
                "error": {"message": "Runtime error: 503: null", "type": "server_error", "code": None},
            }
        ]
    )
    h.provider_ws = tape

    async for raw in tape:
        await h._cp_dispatch_provider_event(raw)

    assert h._reconnect_requested is True
    assert h.state.finalized is False  # the caller is still on the line


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_the_host_tells_the_engine_how_long_the_caller_is_still_listening(leg: str):
    h, _chunk, _spoken = _delivery_leg(leg)
    clock = _drive_clock(h)
    h.turn.last_assistant_item = "A"
    h.turn.response_start_monotonic = clock.now()
    h.turn.response_audio_bytes = int(h._cp_bytes_per_ms * 1000)  # one second of audio for this transport

    h._cp_hold_through_playback()

    assert h.turn.still_reaching_the_caller()
    h.turn.on_response_done()
    clock.advance(0.4)  # the caller is 0.4s into hearing a 1s answer and cuts in
    assert h.turn.on_speech_started()


@pytest.mark.parametrize("leg", ["web", "telephony"])
async def test_an_empty_text_flake_is_never_mistaken_for_a_5xx_and_never_spends_the_reconnect(leg: str):
    h, _chunk, _spoken = _delivery_leg(leg)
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
