import asyncio
import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call

import orjson
from sqlalchemy import select

from src.ai.agents.control_agent import ControlAction
from src.ai.control import ControlOutcome
from src.ai.models import price_usage
from src.ai.tool_definitions import END_CALL
from src.enums.assistant import ModelProviderEnum
from src.enums.billing import CostCategoryEnum
from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers.constants import TIMEOUTS
from src.handlers.call_helpers.control_plane import IDLE_FAREWELL_LINE, IDLE_REENGAGE_LINE
from src.handlers.call_helpers.realtime_provider import OpenAIRealtimeProvider
from src.handlers.call_helpers.turn_engine import TurnEngine
from src.handlers.web_call import WebCallHandler, WebCallState
from src.models.cost_event import CostEvent

# Mirrors TEST_USD_TO_RUB seeded into Redis by the autouse _seed_fx_rate fixture in conftest.
USD_TO_RUB = 77.0

_YANDEX_MODEL = "speech-realtime-260528"
_YANDEX_FIRST_TURN = {
    "input_token_details": {"cached_tokens_details": {"text_tokens": 0}, "text_tokens": 1185},
    "output_token_details": {"audio_tokens": 3, "text_tokens": 7},
}

_AUDIO_CHUNK = base64.b64encode(b"\x00\x01" * 240).decode()  # 480 B PCM16 @ 24kHz ≈ 10 ms


def _make_handler() -> WebCallHandler:
    handler = object.__new__(WebCallHandler)
    handler.session_id = "leak-web"
    handler.state = WebCallState(session_id="leak-web")
    handler.tool_names = frozenset({"transfer_to_assistant", "end_call"})
    handler.provider = ModelProviderEnum.OPENAI  # skip Yandex per-second audio billing branch
    handler.realtime = OpenAIRealtimeProvider()
    handler._control_task = None
    handler._last_control_caller_msg = None
    handler._routed_this_utterance = False
    handler._dead_turn_recovered = False
    handler.turn = TurnEngine()
    handler.assistant_config = SimpleNamespace(teammates=[])  # not a supervisor team
    handler.provider_ws = AsyncMock()
    handler.send_to_browser = AsyncMock()
    handler._handle_tool_call = AsyncMock()
    return handler


async def _run_response_done(handler, output: list[dict]) -> None:
    await handler._handle_response_done({"response": {"output": output}})


async def test_dead_turn_reprompts_for_direct_answer():
    handler = _make_handler()
    await _run_response_done(handler, [])

    handler.provider_ws.send.assert_awaited_once()
    sent = orjson.loads(handler.provider_ws.send.await_args.args[0])
    assert sent["type"] == "response.create"
    assert sent["response"]["tool_choice"] == "none"
    assert handler._dead_turn_recovered is True


async def test_dead_turn_recovers_at_most_once_per_caller_turn():
    handler = _make_handler()
    handler._dead_turn_recovered = True  # already recovered this caller turn
    await _run_response_done(handler, [])
    handler.provider_ws.send.assert_not_awaited()


async def test_idle_reengage_nudges_within_window_web():
    handler = _make_handler()
    handler._cp_play_reengagement = AsyncMock()

    await handler._maybe_idle_reengage(elapsed_silence=20, silence_timeout=30)  # >= the check-in at timeout-LEAD (20)

    handler._cp_play_reengagement.assert_awaited_once_with(IDLE_REENGAGE_LINE)
    assert handler._idle_reengaged is True


async def test_idle_reengage_spares_speaking_caller_web():
    handler = _make_handler()
    handler.turn.caller_speaking = True
    handler._cp_play_reengagement = AsyncMock()

    await handler._maybe_idle_reengage(22, 30)

    handler._cp_play_reengagement.assert_not_awaited()


async def test_idle_reengage_skipped_when_timeout_too_short_web():
    handler = _make_handler()
    handler._cp_play_reengagement = AsyncMock()

    await handler._maybe_idle_reengage(11, 12)  # 12-10=2 < IDLE_REENGAGE_MIN_SILENCE (8)

    handler._cp_play_reengagement.assert_not_awaited()


async def test_web_injected_audio_is_marked(monkeypatch):
    handler = _make_handler()
    monkeypatch.setattr("asyncio.sleep", AsyncMock())  # skip the echo-tail wait

    await handler._cp_play_pcm(b"\x00\x00" * 240, 24000)

    audio = [
        c.args[0]
        for c in handler.send_to_browser.call_args_list
        if isinstance(c.args[0], dict) and c.args[0].get("type") == "audio"
    ]
    # The browser must play injected lines (nudge/goodbye) past a stale barge-in flag → they carry injected=True.
    assert audio and all(m.get("injected") is True for m in audio)


async def test_web_drops_own_nudge_echo_during_playback():
    handler = _make_handler()
    handler.state.last_activity_monotonic = 100.0
    handler.state.messages = []
    handler._idle_reengaged = True
    handler._idle_nudge_in_flight = True
    handler.send_to_browser = AsyncMock()

    await handler._handle_openai_message({"type": "input_audio_buffer.speech_started"})
    await handler._handle_openai_message(
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "transcript": "вы всё ещё на связи",
        }
    )

    assert handler.state.last_activity_monotonic == 100.0  # clock not reset → hangup still progresses
    assert handler._idle_reengaged is True  # check-in not re-armed by the echo
    assert handler.state.messages == []  # echo not committed as a caller turn
    assert handler.turn.caller_speaking is False


async def test_web_cp_play_pcm_sends_whole_clip_and_holds_guard(monkeypatch):
    handler = _make_handler()
    handler.send_to_browser = AsyncMock()
    flags: list[tuple[float, bool]] = []

    async def rec_sleep(seconds):
        flags.append((seconds, handler._idle_nudge_in_flight))

    monkeypatch.setattr("asyncio.sleep", rec_sleep)

    await handler._cp_play_pcm(b"\x00\x00" * 200, 24000)

    handler.send_to_browser.assert_awaited_once()  # whole clip in one send, not metered frames
    assert len(flags) == 1 and flags[0][1] is True  # guard up across the single playback+tail sleep
    assert flags[0][0] >= TIMEOUTS.IDLE_ECHO_TAIL  # covers the clip duration plus the echo tail
    assert handler._idle_nudge_in_flight is False


async def test_web_silence_monitor_nudges_then_ends_if_unanswered(monkeypatch):
    handler = _make_handler()
    handler.assistant_config = SimpleNamespace(silence_timeout_seconds=30, teammates=[])
    handler._cp_play_reengagement = AsyncMock()
    handler._force_end = AsyncMock()
    clock = [0.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])
    steps = iter([13.0, 21.0, 31.0])  # before the check-in (20), past the check-in, then past the hangup (30)

    async def fake_sleep(_seconds):
        clock[0] = next(steps, clock[0] + 100)

    monkeypatch.setattr("asyncio.sleep", fake_sleep)

    await handler._silence_monitor_loop()

    assert handler._cp_play_reengagement.await_args_list == [
        call(IDLE_REENGAGE_LINE),
        call(IDLE_FAREWELL_LINE),
    ]
    handler._force_end.assert_awaited_once_with("silence_timeout")


async def test_narrated_file_search_only_turn_is_dead_and_recovers():
    handler = _make_handler()
    handler.tool_names = frozenset({"file_search"})
    await _run_response_done(handler, [{"content": [{"type": "output_text", "text": '{"query":"цены"}'}]}])

    handler.provider_ws.send.assert_awaited_once()
    handler._handle_tool_call.assert_not_awaited()  # server-side tool never dispatched


async def test_real_tool_turn_does_not_reprompt():
    handler = _make_handler()
    await _run_response_done(
        handler,
        [
            {
                "type": "function_call",
                "name": "end_call",
                "call_id": "c",
                "arguments": "{}",
            },
        ],
    )
    handler.provider_ws.send.assert_not_awaited()  # a real tool ran → not dead


async def test_spoken_turn_does_not_reprompt():
    handler = _make_handler()
    handler.turn.audio_forwarded = True  # a real spoken turn delivered audio to the caller
    await _run_response_done(handler, [{"content": [{"type": "output_audio", "transcript": "Чем помочь?"}]}])
    handler.provider_ws.send.assert_not_awaited()  # the caller heard a reply
    handler.send_to_browser.assert_any_call({"type": "transcript", "speaker": "assistant", "text": "Чем помочь?"})
    assert len(handler.state.messages) == 1


async def test_narrated_file_search_reprompts_for_real_answer():
    handler = _make_handler()
    handler.tool_names = frozenset({"file_search"})
    await _run_response_done(
        handler,
        [
            {
                "content": [
                    {"type": "output_text", "text": 'Секунду, уточню.\n\n<file_search>{"query":"цены"}</file_search>'}
                ]
            }
        ],
    )
    handler.provider_ws.send.assert_awaited_once()
    sent = orjson.loads(handler.provider_ws.send.await_args.args[0])
    assert sent["type"] == "response.create"
    assert sent["response"]["tool_choice"] == "none"

    # The un-spoken filler must NOT reach the transcript — only recovery's real answer will.
    assert not any(
        c.args[0].get("type") == "transcript" and c.args[0].get("speaker") == "assistant"
        for c in handler.send_to_browser.call_args_list
    )
    assert handler.state.messages == []


async def test_narrated_filler_committed_when_actually_spoken():
    handler = _make_handler()
    handler.tool_names = frozenset({"file_search"})
    await handler._handle_openai_message(
        {"type": "response.output_audio.delta", "delta": _AUDIO_CHUNK, "item_id": "r1"}
    )
    assert handler.turn.audio_forwarded is True
    await _run_response_done(
        handler,
        [
            {
                "content": [
                    {"type": "output_text", "text": 'Минутку, уточню.\n\n<file_search>{"query":"x"}</file_search>'}
                ]
            }
        ],
    )
    handler.send_to_browser.assert_any_call({"type": "transcript", "speaker": "assistant", "text": "Минутку, уточню."})
    handler.provider_ws.send.assert_awaited_once()  # dead-turn recovery still fires for the real answer


async def test_narrated_query_tag_under_invented_name_is_dead_turn():
    handler = _make_handler()
    handler.tool_names = frozenset({"file_search"})  # KB attached → the invented-name query tag is a narrated search
    await _run_response_done(
        handler,
        [{"content": [{"type": "output_text", "text": 'минутку <tool_search query="возможности сервиса">'}]}],
    )
    handler.provider_ws.send.assert_awaited_once()  # dead-turn recovery re-prompts for a real answer
    assert handler.state.messages == []
    assert not any(
        c.args[0].get("type") == "transcript" and c.args[0].get("speaker") == "assistant"
        for c in handler.send_to_browser.call_args_list
    )


async def test_greeting_dead_turn_is_exempt():
    handler = _make_handler()
    handler.state.waiting_for_initial_greeting = True
    handler._delayed_enable_turn_detection = AsyncMock()
    await _run_response_done(handler, [])
    handler.provider_ws.send.assert_not_awaited()  # greeting turn is never re-prompted


async def test_empty_text_error_reprompts_for_direct_answer():
    handler = _make_handler()
    await handler._handle_openai_message(
        {
            "type": "error",
            "error": {"message": "INVALID_ARGUMENT: Empty text, internal_id=x&client_request_id=undefined"},
        }
    )
    handler.provider_ws.send.assert_awaited_once()
    sent = orjson.loads(handler.provider_ws.send.await_args.args[0])
    assert sent["type"] == "response.create"
    assert sent["response"]["tool_choice"] == "none"


async def test_other_recoverable_error_does_not_reprompt():
    handler = _make_handler()
    await handler._handle_openai_message(
        {
            "type": "error",
            "error": {"message": "Model called unexpected tool file_search"},
        }
    )
    handler.provider_ws.send.assert_not_awaited()


async def test_dead_turn_yields_to_control_route():
    handler = _make_handler()
    handler._resolve_pending_control = AsyncMock(
        return_value=ControlOutcome(action=ControlAction.ROUTE, target=SimpleNamespace(name="Продажи"), usage=None)
    )
    handler._apply_control_decision = AsyncMock()  # stand in for the real swap + post-swap response.create
    await _run_response_done(handler, [])  # silent hand-off turn

    handler._apply_control_decision.assert_awaited_once()
    handler.provider_ws.send.assert_not_awaited()  # no colliding recovery re-prompt
    assert handler._dead_turn_recovered is False


async def test_text_leak_gates_audio():
    handler = _make_handler()
    for delta in ["Соединяю вас", " со специалистом.", "\n\n", '{"name":', ' "end_call"}']:
        await handler._handle_openai_message({"type": "response.output_text.delta", "delta": delta})
    assert handler.turn.leak_guard.suppress_audio is True

    await handler._handle_openai_message({"type": "response.audio.delta", "delta": "base64audio"})
    handler.send_to_browser.assert_not_called()  # leaked-turn audio must never reach the browser


async def test_clean_text_does_not_gate_audio():
    handler = _make_handler()
    await handler._handle_openai_message({"type": "response.output_text.delta", "delta": "Здравствуйте! Чем помочь?"})
    assert handler.turn.leak_guard.suppress_audio is False

    await handler._handle_openai_message({"type": "response.audio.delta", "delta": "base64audio"})
    handler.send_to_browser.assert_called_once_with({"type": "audio", "audio": "base64audio"})


async def test_barge_in_truncates_response_and_stops_audio():
    handler = _make_handler()
    handler.provider_ws = AsyncMock()

    # Assistant is mid-response — audio reaches the browser.
    await handler._handle_openai_message(
        {
            "type": "response.output_audio.delta",
            "delta": _AUDIO_CHUNK,
            "item_id": "resp_1",
        }
    )
    handler.send_to_browser.assert_awaited_with({"type": "audio", "audio": _AUDIO_CHUNK})

    # Caller barges in: must truncate the active item on the provider (Yandex ignores response.cancel).
    await handler._handle_openai_message({"type": "input_audio_buffer.speech_started"})
    sent = [orjson.loads(c.args[0]) for c in handler.provider_ws.send.call_args_list]
    truncate = next((m for m in sent if m.get("type") == "conversation.item.truncate"), None)
    assert truncate is not None, "barge-in must truncate the active response on the provider"
    assert truncate["item_id"] == "resp_1"

    # Audio that keeps arriving while the caller speaks must NOT be forwarded — don't talk over them.
    handler.send_to_browser.reset_mock()
    await handler._handle_openai_message(
        {"type": "response.output_audio.delta", "delta": _AUDIO_CHUNK, "item_id": "resp_1"}
    )
    audio_after = [c for c in handler.send_to_browser.call_args_list if c.args[0].get("type") == "audio"]
    assert audio_after == [], "barge-in must stop forwarding the assistant's audio"


async def test_barge_in_discards_interrupted_response_until_next(monkeypatch):
    handler = _make_handler()
    handler.provider_ws = AsyncMock()

    # Assistant mid-response (item_1) → audio flows.
    await handler._handle_openai_message(
        {"type": "response.output_audio.delta", "delta": _AUDIO_CHUNK, "item_id": "item_1"}
    )
    # Caller barges in, then stops talking.
    await handler._handle_openai_message({"type": "input_audio_buffer.speech_started"})
    await handler._handle_openai_message({"type": "input_audio_buffer.speech_stopped"})

    handler.send_to_browser.reset_mock()
    # item_1 KEEPS streaming after the caller stopped (Yandex ignores truncate) — must stay dropped.
    await handler._handle_openai_message(
        {"type": "response.output_audio.delta", "delta": _AUDIO_CHUNK, "item_id": "item_1"}
    )
    assert not any(c.args[0].get("type") == "audio" for c in handler.send_to_browser.call_args_list), (
        "interrupted response's tail must stay dropped"
    )

    # A genuinely NEW response (item_2) → forwarding resumes.
    await handler._handle_openai_message(
        {"type": "response.output_audio.delta", "delta": _AUDIO_CHUNK, "item_id": "item_2"}
    )
    assert any(c.args[0] == {"type": "audio", "audio": _AUDIO_CHUNK} for c in handler.send_to_browser.call_args_list), (
        "a new response must resume audio"
    )


async def test_new_response_recovers_stuck_caller_speaking():
    handler = _make_handler()
    handler.provider_ws = AsyncMock()

    await handler._handle_openai_message({"type": "response.output_audio.delta", "delta": _AUDIO_CHUNK, "item_id": "A"})
    await handler._handle_openai_message({"type": "input_audio_buffer.speech_started"})  # no speech_stopped follows
    assert handler.turn.caller_speaking is True

    handler.send_to_browser.reset_mock()
    await handler._handle_openai_message({"type": "response.output_audio.delta", "delta": _AUDIO_CHUNK, "item_id": "B"})
    assert handler.turn.caller_speaking is False  # new response cleared the stuck flag
    assert any(c.args[0] == {"type": "audio", "audio": _AUDIO_CHUNK} for c in handler.send_to_browser.call_args_list), (
        "audio must resume on the new response despite the missing speech_stopped"
    )


async def test_barge_in_truncates_at_playback_time_not_bytes_queued(monkeypatch):
    handler = _make_handler()
    handler.provider_ws = AsyncMock()

    # Control the clock: response audio starts at t=100.0, caller barges in at t=100.5 → 500 ms actually heard.
    now = [100.0]
    monkeypatch.setattr("time.monotonic", lambda: now[0])

    # Forward ~5 s of audio (many bytes) — all queued ahead of playback within the same instant.
    big_chunk = base64.b64encode(b"\x00\x01" * 24000).decode()  # ~1 s of PCM16 @ 24kHz
    for _ in range(5):
        await handler._handle_openai_message(
            {"type": "response.output_audio.delta", "delta": big_chunk, "item_id": "resp_1"}
        )

    now[0] = 100.5  # 500 ms of wall-clock playback elapsed before the barge-in
    await handler._handle_openai_message({"type": "input_audio_buffer.speech_started"})

    sent = [orjson.loads(c.args[0]) for c in handler.provider_ws.send.call_args_list]
    truncate = next(m for m in sent if m.get("type") == "conversation.item.truncate")
    assert truncate["audio_end_ms"] == 500  # what was HEARD (~500 ms), not the ~5000 ms queued ahead


async def test_idle_silence_timeout_ends_session(monkeypatch):
    handler = _make_handler()
    handler.assistant_config = SimpleNamespace(teammates=[], silence_timeout_seconds=10)

    clock = [0.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])

    async def fake_sleep(_seconds):
        clock[0] += 100  # jump well past the 10s timeout on the first silence check

    monkeypatch.setattr("asyncio.sleep", fake_sleep)

    await handler._silence_monitor_loop()

    assert handler.state.finalized is True
    assert any(
        c.args[0] == {"type": "call_ended", "reason": "silence_timeout"} for c in handler.send_to_browser.call_args_list
    )


async def test_silence_monitor_spares_speaking_caller(monkeypatch):
    handler = _make_handler()
    handler.assistant_config = SimpleNamespace(teammates=[], silence_timeout_seconds=10)
    handler.turn.on_speech_started()  # caller mid-utterance
    clock = [0.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])
    ticks = [0]

    async def fake_sleep(_seconds):
        clock[0] += 100  # every check is way past the timeout — only the speaking guard can spare the call
        ticks[0] += 1
        if ticks[0] >= 3:
            handler.state.finalized = True

    monkeypatch.setattr("asyncio.sleep", fake_sleep)

    await handler._silence_monitor_loop()

    assert not any(c.args[0].get("type") == "call_ended" for c in handler.send_to_browser.call_args_list)


async def test_junk_transcript_not_committed():
    handler = _make_handler()
    handler._launch_control_decision = MagicMock()

    await handler._handle_openai_message(
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "transcript": "м",
        }
    )

    assert handler.state.messages == []
    handler.send_to_browser.assert_not_called()
    handler._launch_control_decision.assert_not_called()


async def test_recoverable_provider_error_does_not_finalize():
    handler = _make_handler()

    await handler._handle_openai_message(
        {
            "type": "error",
            "error": {"message": "Model called unexpected tool file_search"},
        }
    )

    assert handler.state.finalized is False
    handler.send_to_browser.assert_not_called()


async def test_unknown_provider_error_still_finalizes():
    handler = _make_handler()

    await handler._handle_openai_message({"type": "error", "error": {"message": "internal server error"}})

    assert handler.state.finalized is True


async def test_assistant_audio_refreshes_silence_activity():
    handler = _make_handler()
    handler.state.last_activity_monotonic = 0.0

    await handler._handle_openai_message({"type": "response.audio.delta", "delta": _AUDIO_CHUNK})

    assert handler.state.last_activity_monotonic > 0.0


async def test_suppressed_audio_does_not_refresh_silence_activity():
    handler = _make_handler()
    handler.state.last_activity_monotonic = 0.0
    handler.turn.discarded_item_id = "item_1"  # a prior barge-in marked this response for dropping

    await handler._handle_openai_message({"type": "response.audio.delta", "delta": _AUDIO_CHUNK, "item_id": "item_1"})

    assert handler.state.last_activity_monotonic == 0.0


async def test_max_duration_ends_session(monkeypatch):
    handler = _make_handler()
    monkeypatch.setattr("asyncio.sleep", AsyncMock())  # don't actually wait out the cap

    await handler._max_duration_loop(300)

    assert handler.state.finalized is True
    assert any(
        c.args[0] == {"type": "call_ended", "reason": "max_duration"} for c in handler.send_to_browser.call_args_list
    )


async def test_response_done_handles_function_call_with_null_content():
    handler = _make_handler()
    response = {
        "response": {
            "output": [
                {
                    "type": "function_call",
                    "name": "end_call",
                    "call_id": "end_call",
                    "arguments": "{}",
                    "content": None,
                }
            ]
        }
    }
    await handler._handle_response_done(response)  # must not raise
    handler._handle_tool_call.assert_awaited_once()


async def test_supervisor_debounce_cancels_in_flight_decision(monkeypatch):
    handler = _make_handler()

    async def _slow(_messages):
        await asyncio.sleep(5)
        return None

    monkeypatch.setattr(handler, "_run_control", _slow)
    transcription = "conversation.item.input_audio_transcription.completed"

    await handler._handle_openai_message({"type": transcription, "transcript": "первый запрос"})
    first = handler._control_task
    assert first is not None and not first.done()

    await handler._handle_openai_message({"type": transcription, "transcript": "второй запрос"})
    assert handler._control_task is not first  # replaced by the newer decision
    await asyncio.sleep(0)  # let the cancellation propagate
    assert first.cancelled()  # the superseded decision was debounced

    handler._control_task.cancel()  # cleanup


async def test_web_call_records_session_cost(test_user, db_session):
    handler = object.__new__(WebCallHandler)
    handler.assistant_config = SimpleNamespace(workspace_id=test_user.workspace_id, llm_model=_YANDEX_MODEL)
    handler.state = WebCallState(session_id="sess-test")
    handler.state.tokens.update_from_openai(_YANDEX_FIRST_TURN, cached_inclusive=False)
    handler.state.tokens.add_output_audio(44100 * 2 * 5, 44100)  # 5s out

    expected_usd = price_usage(_YANDEX_MODEL, handler.state.tokens.to_units())
    await handler._record_session_cost()

    result = await db_session.execute(
        select(CostEvent).where(
            CostEvent.workspace_id == test_user.workspace_id,
            CostEvent.category == CostCategoryEnum.PLAYGROUND,
        )
    )
    event = result.scalar_one()
    assert event.call_id is None  # playground sessions aren't tied to a call record
    assert event.detail["session_type"] == "web_call_playground"
    assert event.amount_minor == round(expected_usd * USD_TO_RUB * 100)
    assert event.detail["usage"]["input_text_token"] == 1185


async def test_web_transcription_collapses_growing_prefix():
    handler = _make_handler()
    handler._launch_control_decision = lambda _msgs: None  # isolate the message collapse from the control plane
    for t in ["привет", "привет я не знаю", "привет я не знаю о чём ты можешь помочь"]:
        await handler._handle_openai_message(
            {"type": "conversation.item.input_audio_transcription.completed", "transcript": t}
        )
    caller = [m for m in handler.state.messages if m.speaker == SpeakerEnum.CALLER]
    assert len(caller) == 1, f"growing-prefix partials should collapse to one caller message, got {len(caller)}"
    assert caller[0].content == "привет я не знаю о чём ты можешь помочь"


async def test_web_transcription_keeps_distinct_utterances():
    handler = _make_handler()
    handler._launch_control_decision = lambda _msgs: None
    for t in ["привет", "привет я не знаю", "спасибо, всё"]:  # the last is a new utterance, not a prefix
        await handler._handle_openai_message(
            {"type": "conversation.item.input_audio_transcription.completed", "transcript": t}
        )
    caller = [m.content for m in handler.state.messages if m.speaker == SpeakerEnum.CALLER]
    assert caller == ["привет я не знаю", "спасибо, всё"]


async def test_web_transcription_dedups_exact_duplicate():
    handler = _make_handler()
    handler._launch_control_decision = MagicMock()
    for _ in range(2):
        await handler._handle_openai_message(
            {"type": "conversation.item.input_audio_transcription.completed", "transcript": "хочу записаться"}
        )
    caller = [m for m in handler.state.messages if m.speaker == SpeakerEnum.CALLER]
    assert len(caller) == 1 and caller[0].content == "хочу записаться"
    handler.send_to_browser.assert_awaited_once()  # not echoed to the browser twice
    handler._launch_control_decision.assert_called_once()  # not re-decided on the duplicate


async def test_response_audio_bytes_tracks_current_response():
    handler = _make_handler()
    handler.provider_ws = AsyncMock()
    chunk_bytes = len(base64.b64decode(_AUDIO_CHUNK))  # 480 B forwarded per delta

    for _ in range(2):  # response A streams two audio chunks
        await handler._handle_openai_message(
            {"type": "response.output_audio.delta", "delta": _AUDIO_CHUNK, "item_id": "A"}
        )
    assert handler.turn.response_audio_bytes == 2 * chunk_bytes

    # A genuinely new response resets the tally so the drain times only the latest response.
    await handler._handle_openai_message({"type": "response.output_audio.delta", "delta": _AUDIO_CHUNK, "item_id": "B"})
    assert handler.turn.response_audio_bytes == chunk_bytes


async def test_end_drains_goodbye_audio_before_call_ended(monkeypatch):
    handler = _make_handler()
    clock = [100.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])
    slept: list[float] = []

    async def fake_sleep(seconds):
        # call_ended must NOT be sent until the queued goodbye audio has drained.
        assert not any(c.args[0].get("type") == "call_ended" for c in handler.send_to_browser.call_args_list)
        slept.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr("asyncio.sleep", fake_sleep)

    # 2.0s goodbye (PCM16 @ 24kHz) whose audio started arriving 0.5s ago → ~1.5s still queued in the browser.
    handler.turn.response_start_monotonic = 99.5
    handler.turn.response_audio_bytes = int(2.0 * 24000 * 2)

    await handler._cp_apply_end()

    assert slept and slept[0] >= 1.5  # waited out the remaining playback before ending
    assert any(
        c.args[0] == {"type": "call_ended", "reason": "assistant_request"}
        for c in handler.send_to_browser.call_args_list
    )
    assert handler.state.finalized is True


async def test_end_call_tool_also_drains_goodbye_before_call_ended(monkeypatch):
    handler = _make_handler()
    clock = [100.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])
    slept: list[float] = []

    async def fake_sleep(seconds):
        assert not any(c.args[0].get("type") == "call_ended" for c in handler.send_to_browser.call_args_list)
        slept.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr("asyncio.sleep", fake_sleep)
    handler.turn.response_start_monotonic = 99.5
    handler.turn.response_audio_bytes = int(2.0 * 24000 * 2)

    # _make_handler stubs _handle_tool_call with a mock; call the real method to exercise the END_CALL path.
    await WebCallHandler._handle_tool_call(handler, {"name": END_CALL.name, "call_id": "c1", "arguments": "{}"})

    assert slept and slept[0] >= 1.5  # drained before ending
    assert handler.state.finalized is True


async def test_end_does_not_wait_when_goodbye_already_played(monkeypatch):
    handler = _make_handler()
    monkeypatch.setattr("time.monotonic", lambda: 100.0)
    slept: list[float] = []

    async def fake_sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr("asyncio.sleep", fake_sleep)

    handler.turn.response_start_monotonic = 90.0  # response started 10s ago
    handler.turn.response_audio_bytes = int(1.0 * 24000 * 2)  # only 1s of audio — long since played

    await handler._cp_apply_end()

    assert slept == []  # nothing left to play → no drain wait
    assert handler.state.finalized is True
