import asyncio
import base64
import itertools
from time import monotonic
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call
from uuid import uuid4

import orjson
import pytest
from sqlalchemy import select

from src.ai.control import ControlOutcome
from src.ai.models import (
    STREAMING_STT_MODEL,
    SYNTHESIS_MODEL,
    VOICE_ANSWER_MODEL,
    Unit,
    price_usage,
)
from src.enums.assistant import FirstMessageModeEnum, YandexAmpluaEnum, YandexVoiceEnum
from src.enums.billing import CostCategoryEnum
from src.enums.telephony import ControlAction, SpeakerEnum
from src.handlers.call_helpers import clock as clock_module
from src.handlers.call_helpers.caller_turn_engine import CallerTurnState
from src.handlers.call_helpers.clock import ConversationClock
from src.handlers.call_helpers.constants import LIMITS, TIMEOUTS
from src.handlers.call_helpers.control_plane import NO_REGREET_WHISPER
from src.handlers.call_helpers.lines import (
    ESCALATE_UNAVAILABLE_LINE,
    IDLE_FAREWELL_LINE,
    IDLE_REENGAGE_LINE,
    PROVIDER_STALLED_LINE,
    RECONNECT_BRIDGE_LINE,
    TOOL_FILLER_LINES,
)
from src.handlers.call_helpers.messages import MessageBuilder, MessageInput
from src.handlers.call_helpers.provider import provider_event
from src.handlers.call_helpers.response_output import (
    ResponseOrigin,
    ResponsePurposeEnum,
)
from src.handlers.call_helpers.session import BROWSER_BYTES_PER_MS
from src.handlers.call_helpers.speech_playback import SpeechPlayback
from src.handlers.call_helpers.state import HeardSourceEnum
from src.handlers.call_helpers.tool_classification import NO_TOOLS, ToolClassification
from src.handlers.call_helpers.tool_runner import ToolCallRunner
from src.infrastructure.speechkit import StreamingSynthesisUsage, SynthesizedSpeech
from src.models.cost_event import CostEvent
from src.schemas.call import TeammateRef
from tests._transcript import line_synthesizer
from tests.handlers._factories import (
    DrivenClock,
    make_assistant_config,
    make_openai_web_handler,
    make_web_handler,
    native_response_created,
    run_native_turn,
)
from tests.handlers._wire import conversation_turns, directed_requests, wire_frames

KB_SEEDED_FACT = "Бесплатно 60 минут на пробу."


async def test_hangup_drains_retired_session_audio_after_the_turn_engine_was_replaced():
    clock = DrivenClock()
    handler = make_web_handler(clock=clock)
    playback = SpeechPlayback(24000)
    playback.sent(b"\x00\x20" * 24000 * 3, clock.now())
    handler._cp_response_origins = {
        "resp_before_reconnect": ResponseOrigin(
            0,
            0,
            NO_TOOLS,
            ResponsePurposeEnum.ANSWER,
            retired=True,
            playback=playback,
        )
    }

    await handler._drain_assistant_audio()

    assert clock.now() >= playback.queued_until


_AUDIO_CHUNK = base64.b64encode(b"\x00\x01" * 240).decode()


def _open_ws():
    ws = AsyncMock()
    ws.recognized = None
    ws.state.name = "OPEN"
    return ws


async def _run_response_done(handler, output: list[dict]) -> None:
    await handler._handle_response_done({"response": {"output": output}})
    await handler._cp_await_tail()


async def test_web_leg_cannot_escalate_so_it_says_so_instead_of_promising_a_transfer():
    handler = make_openai_web_handler()
    handler._cp_apply_escalate = AsyncMock()
    handler._cp_play_reengagement = AsyncMock()

    assert handler._cp_can_escalate is False

    await handler._apply_escalate_decision()
    handler._cp_apply_escalate.assert_not_awaited()
    handler._cp_play_reengagement.assert_awaited_once_with(
        ESCALATE_UNAVAILABLE_LINE,
        HeardSourceEnum.NOTICE,
        ResponsePurposeEnum.CONTROL,
    )


async def test_dead_turn_reprompts_for_direct_answer():
    handler = make_openai_web_handler()
    await _run_response_done(handler, [])
    frames = wire_frames(handler.provider_ws)
    assert directed_requests(frames) == [None]
    assert frames[-1] == {"type": "response.create"}
    assert handler.debt.remedy_attempted is True


CANCELLED_BY_PROVIDER = {
    "response": {
        "status": "cancelled",
        "status_details": {"type": "cancelled", "reason": "turn_detected"},
        "output": [],
    }
}


async def test_a_cancelled_completion_releases_input_without_discarding_new_speech(
    monkeypatch,
    native_vendor_seams,
):
    monkeypatch.setattr("src.handlers.call_helpers.control_plane.CostService.record_cost", AsyncMock())
    for resumed in (False, True):
        handler = make_openai_web_handler()
        session = await handler.realtime.open_session(handler)
        handler.provider_ws = session
        monkeypatch.setattr(session, "send", AsyncMock(wraps=session.send))
        monkeypatch.setattr(session, "append", AsyncMock(wraps=session.append))
        try:
            handler._cp_owe_the_caller()
            response_id = "resp_01K5ZQ7TKY16KYGXX44CAH61Z7"
            await handler._cp_on_response_created(native_response_created(handler, response_id))
            assert handler.caller_turn.state is CallerTurnState.AWAITING_REPLY
            if resumed:
                await handler._cp_run_caller_intents(handler.caller_turn.voice_started())
            await handler._handle_response_done({"response": {**CANCELLED_BY_PROVIDER["response"], "id": response_id}})
            await handler._cp_await_tail()
            sent = [provider_event(c.args[0]) for c in session.send.await_args_list]
            assert sent == ([] if resumed else [{"type": "response.create"}])
            assert handler.caller_turn.state is (CallerTurnState.SPEAKING if resumed else CallerTurnState.LISTENING)
            session.send.reset_mock()
            pcm = b"\\x01\\x00" * 480
            await handler._cp_caller_turns_frame(pcm, 24000)
            assert session.append.await_count == int(resumed)
            await handler._cp_run_caller_intents(handler.caller_turn.voice_started())
            await handler._cp_caller_turns_frame(pcm, 24000)
            assert b"".join(c.args[0] for c in session.append.await_args_list) == pcm * 2
            assert not any(
                provider_event(c.args[0])["type"] == "input_audio_buffer.append" for c in session.send.await_args_list
            )
        finally:
            await session.close()
            await handler._cp_drain_costs()


async def test_a_cancellation_while_the_caller_really_speaks_is_left_to_their_new_turn():
    handler = make_openai_web_handler()
    handler._cp_owe_the_caller()
    handler.turn.caller_speaking = True

    await handler._handle_response_done(CANCELLED_BY_PROVIDER)
    await handler._cp_await_tail()

    handler.provider_ws.send.assert_not_awaited()
    assert "provider_cancelled_response" not in handler._cp_drain_compensations()


async def test_a_second_empty_completion_escalates_instead_of_re_prompting():
    handler = make_openai_web_handler()
    handler._cp_owe_the_caller()
    handler.debt.remedy_attempted = True
    handler._cp_escalate_unresponsive_session = AsyncMock()

    await _run_response_done(handler, [])

    sent = [provider_event(c.args[0])["type"] for c in handler.provider_ws.send.await_args_list]
    assert "response.create" not in sent
    handler._cp_escalate_unresponsive_session.assert_awaited_once()
    assert handler._cp_drain_compensations()["dead_turn_escalated"] == 1
    assert handler.debt.owed_since == 0.0


async def test_a_second_empty_completion_waits_while_a_newer_response_streams():
    handler = make_openai_web_handler()
    handler._cp_owe_the_caller()
    handler.debt.remedy_attempted = True
    handler._cp_escalate_unresponsive_session = AsyncMock()

    await handler._handle_response_done({"response": {"output": []}})
    handler.turn.response_in_flight = True
    await handler._cp_await_tail()

    handler._cp_escalate_unresponsive_session.assert_not_awaited()
    handler.provider_ws.send.assert_not_awaited()


TRUNCATED_OUTPUT = [{"content": [{"type": "output_audio", "transcript": "У нас три тарифа. Первый — «Росток» за"}]}]


async def test_a_truncated_answer_continues_even_after_an_earlier_remedy():
    handler = make_openai_web_handler()
    handler.turn.audio_forwarded = True
    handler.debt.remedy_attempted = True

    await _run_response_done(handler, TRUNCATED_OUTPUT)

    directives = directed_requests(wire_frames(handler.provider_ws))
    assert len(directives) == 1 and "оборвался на полуслове" in directives[0]
    assert handler.debt.truncation_remedied is True


async def test_a_second_truncation_escalates_without_redelivering_the_answer():
    handler = make_openai_web_handler()
    handler.turn.audio_forwarded = True
    handler.debt.truncation_remedied = True
    handler._cp_play_reengagement = AsyncMock(return_value=True)
    handler._cp_escalate_unresponsive_session = AsyncMock()

    await _run_response_done(handler, TRUNCATED_OUTPUT)

    handler._cp_play_reengagement.assert_not_awaited()
    handler._cp_escalate_unresponsive_session.assert_awaited_once()
    handler.provider_ws.send.assert_not_awaited()


async def test_an_empty_done_never_reprompts_while_a_newer_response_streams():
    handler = make_openai_web_handler()
    handler._cp_owe_the_caller()

    await handler._handle_response_done({"response": {"output": []}})
    handler.turn.response_in_flight = True
    await handler._cp_await_tail()

    handler.provider_ws.send.assert_not_awaited()
    assert handler.debt.remedy_attempted is False


async def test_idle_reengage_nudges_within_window_web():
    handler = make_openai_web_handler()
    handler._cp_play_reengagement = AsyncMock()

    await handler._maybe_idle_reengage(elapsed_silence=20, silence_timeout=30)

    handler._cp_play_reengagement.assert_awaited_once_with(
        IDLE_REENGAGE_LINE,
        HeardSourceEnum.CHECK_IN,
        ResponsePurposeEnum.CONTROL,
    )
    assert handler._idle_reengaged is True


async def test_idle_reengage_spares_speaking_caller_web():
    handler = make_openai_web_handler()
    handler.turn.caller_speaking = True
    handler._cp_play_reengagement = AsyncMock()

    await handler._maybe_idle_reengage(22, 30)
    handler._cp_play_reengagement.assert_not_awaited()


async def test_idle_reengage_skipped_when_timeout_too_short_web():
    handler = make_openai_web_handler()
    handler._cp_play_reengagement = AsyncMock()

    await handler._maybe_idle_reengage(11, 12)
    handler._cp_play_reengagement.assert_not_awaited()


async def test_a_silence_that_is_ours_to_break_gets_a_filler_not_a_check_in():
    handler = make_openai_web_handler()
    handler._cp_play_reengagement = AsyncMock(return_value=True)
    handler._cp_caller_turns = 4
    handler.debt.answered_turn = 3

    await handler._maybe_idle_reengage(elapsed_silence=20, silence_timeout=30)

    handler._cp_play_reengagement.assert_awaited_once()
    assert handler._cp_play_reengagement.await_args.args[0] in TOOL_FILLER_LINES
    assert handler.debt.owed_since


async def test_a_caller_who_went_quiet_after_our_answer_still_gets_the_check_in():
    handler = make_openai_web_handler()
    handler._cp_play_reengagement = AsyncMock(return_value=True)
    handler._cp_caller_turns = 4
    handler.debt.answered_turn = 4

    await handler._maybe_idle_reengage(elapsed_silence=20, silence_timeout=30)

    handler._cp_play_reengagement.assert_awaited_once_with(
        IDLE_REENGAGE_LINE,
        HeardSourceEnum.CHECK_IN,
        ResponsePurposeEnum.CONTROL,
    )


async def test_a_filler_is_never_stacked_on_speech_already_in_flight():
    handler = make_openai_web_handler()
    handler._cp_play_reengagement = AsyncMock(return_value=True)
    handler._cp_speech_in_flight = 1

    assert await handler._cp_play_filler(RECONNECT_BRIDGE_LINE) is False
    handler._cp_play_reengagement.assert_not_awaited()


async def test_a_filler_plays_when_the_line_is_quiet():
    handler = make_openai_web_handler()
    handler._cp_play_reengagement = AsyncMock(return_value=True)

    assert await handler._cp_play_filler(RECONNECT_BRIDGE_LINE) is True
    handler._cp_play_reengagement.assert_awaited_once_with(
        RECONNECT_BRIDGE_LINE,
        HeardSourceEnum.FILLER,
        ResponsePurposeEnum.CONTROL,
    )


async def test_a_line_that_must_be_heard_reaches_playback_even_with_speech_in_flight():
    handler = make_openai_web_handler()
    handler._cp_synthesize_line = AsyncMock(return_value=SynthesizedSpeech(b"\x00\x00" * 240, ()))
    handler._cp_play_pcm = AsyncMock(return_value=True)
    handler._cp_speech_in_flight = 1

    assert (
        await handler._cp_play_reengagement(PROVIDER_STALLED_LINE, HeardSourceEnum.NOTICE, ResponsePurposeEnum.CONTROL)
        is True
    )
    assert handler._cp_play_pcm.await_args.args[2] == PROVIDER_STALLED_LINE


async def test_web_injected_filler_is_heard_first_and_the_off_band_answer_closes_the_turn(monkeypatch):
    handler = make_openai_web_handler()
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    handler.state.turn_latency.mark_speech_stopped(handler.clock.now())

    await handler._cp_play_pcm(
        SynthesizedSpeech(b"\x00\x00" * 240, ()), 24000, TOOL_FILLER_LINES[0], None, HeardSourceEnum.FILLER
    )
    (turn,) = handler.state.turn_latency.turns
    assert turn.first_audio_source is HeardSourceEnum.FILLER
    assert turn.answer_source is None

    await handler._cp_play_pcm(
        SynthesizedSpeech(b"\x00\x00" * 240, ()), 24000, "Стоимость 4500 рублей.", None, HeardSourceEnum.OFF_BAND_ANSWER
    )
    assert turn.answer_source is HeardSourceEnum.OFF_BAND_ANSWER
    assert turn.inference_ms >= turn.first_audio_ms


async def test_web_injected_audio_is_marked(monkeypatch):
    handler = make_openai_web_handler()
    monkeypatch.setattr("asyncio.sleep", AsyncMock())

    await handler._cp_play_pcm(
        SynthesizedSpeech(b"\x00\x00" * 240, ()), 24000, IDLE_REENGAGE_LINE, None, HeardSourceEnum.CHECK_IN
    )

    audio = [
        c.args[0]
        for c in handler.send_to_browser.call_args_list
        if isinstance(c.args[0], dict) and c.args[0].get("type") == "audio"
    ]
    assert audio and all(m.get("injected") is True for m in audio)


async def test_web_keeps_a_genuine_caller_turn_spoken_over_the_nudge():
    handler = make_openai_web_handler()
    handler.state.messages = []
    handler._cp_self_speech = IDLE_REENGAGE_LINE
    handler._launch_control_decision = MagicMock()

    await handler._handle_provider_message(
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "transcript": "да, запишите меня на завтра",
        }
    )

    assert [m.content for m in handler.state.messages] == ["да, запишите меня на завтра"]


async def test_web_drops_own_nudge_echo_during_playback():
    handler = make_openai_web_handler()
    handler.clock.idle_for(100.0)
    handler.state.messages = []
    handler._idle_reengaged = True
    handler._cp_self_speech = IDLE_REENGAGE_LINE
    handler.send_to_browser = AsyncMock(return_value=True)

    await handler._handle_provider_message(
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "transcript": IDLE_REENGAGE_LINE.rstrip(".").lower(),
        }
    )

    assert handler.clock.elapsed_silence() >= 100.0
    assert handler._idle_reengaged is True
    assert handler.state.messages == []
    assert handler.turn.caller_speaking is False


async def test_two_clips_never_share_the_wire_or_the_echo_guard():
    handler = make_openai_web_handler()
    handler.send_to_browser = AsyncMock(return_value=True)
    guard_during_send: list[str | None] = []

    async def record_guard(piece, rate):
        guard_during_send.append(handler._cp_self_speech)
        return True

    handler._cp_send_audio_chunk = record_guard
    rate = 24000
    nudge = bytes(2) * int(rate * 1.0)
    goodbye = bytes(2) * int(rate * 3.0)

    async def preempt():
        await asyncio.sleep(0.05)
        await handler._cp_play_pcm(
            SynthesizedSpeech(goodbye, ()), rate, IDLE_FAREWELL_LINE, None, HeardSourceEnum.NOTICE
        )

    await asyncio.gather(
        handler._cp_play_pcm(SynthesizedSpeech(nudge, ()), rate, IDLE_REENGAGE_LINE, None, HeardSourceEnum.CHECK_IN),
        preempt(),
    )

    assert guard_during_send
    assert None not in guard_during_send
    assert guard_during_send[-1] == IDLE_FAREWELL_LINE
    transitions = sum(a != b for a, b in itertools.pairwise(guard_during_send))
    assert transitions <= 1
    assert handler._cp_self_speech is None


async def test_web_cp_play_pcm_paces_the_clip_and_holds_the_guard():
    clock = DrivenClock()
    handler = make_openai_web_handler(clock=clock)
    handler.send_to_browser = AsyncMock(return_value=True)
    flags: list[tuple[float, bool]] = []

    async def record(seconds):
        flags.append((seconds, handler._idle_nudge_in_flight))

    clock.on_wait = record
    rate, seconds = 24000, 2.0
    pcm = bytes(range(256)) * (int(rate * 2 * seconds) // 256)

    await handler._cp_play_pcm(SynthesizedSpeech(pcm, ()), rate, IDLE_REENGAGE_LINE, None, HeardSourceEnum.CHECK_IN)

    sent = [base64.b64decode(c.args[0]["audio"]) for c in handler.send_to_browser.await_args_list]
    assert len(sent) > 1
    assert b"".join(sent) == pcm
    assert all(guard for _, guard in flags)
    assert flags[-1][0] == pytest.approx(TIMEOUTS.IDLE_ECHO_TAIL)
    assert flags[-2][0] == pytest.approx(TIMEOUTS.INJECTED_PLAYBACK_LEAD)
    assert sum(s for s, _ in flags[:-2]) == pytest.approx(seconds - TIMEOUTS.INJECTED_PLAYBACK_LEAD, abs=0.01)
    assert handler._idle_nudge_in_flight is False


async def test_web_injected_clip_stops_when_the_caller_talks_over_it(monkeypatch):
    handler = make_openai_web_handler()
    handler.send_to_browser = AsyncMock(return_value=True)
    rate, seconds = 24000, 60.0
    pcm = b"\x00\x00" * int(rate * seconds)

    async def abort_after_two_chunks(seconds_):
        if handler.send_to_browser.await_count == 2:
            handler._cp_on_caller_turn()

    monkeypatch.setattr("asyncio.sleep", abort_after_two_chunks)

    await handler._cp_play_pcm(
        SynthesizedSpeech(pcm, ()), rate, "длинный ответ из базы знаний", None, HeardSourceEnum.OFF_BAND_ANSWER
    )

    full_clip_chunks = seconds / TIMEOUTS.INJECTED_CHUNK_SECONDS
    assert handler.send_to_browser.await_count < full_clip_chunks / 10
    assert handler._cp_self_speech_aborted is True
    assert handler._cp_elapsed_silence() >= 0


async def test_web_injected_clip_stops_when_the_call_finalizes(monkeypatch):
    handler = make_openai_web_handler()
    handler.send_to_browser = AsyncMock(return_value=True)
    rate = 24000
    pcm = b"\x00\x00" * int(rate * 60.0)

    async def finalize_after_two_chunks(seconds_):
        if handler.send_to_browser.await_count == 2:
            handler.state.finalized = True

    monkeypatch.setattr("asyncio.sleep", finalize_after_two_chunks)
    await handler._cp_play_pcm(
        SynthesizedSpeech(pcm, ()), rate, "длинный ответ из базы знаний", None, HeardSourceEnum.OFF_BAND_ANSWER
    )

    assert handler.send_to_browser.await_count < 10


async def test_web_injected_clip_stops_once_the_leg_is_hanging_up(monkeypatch):
    handler = make_openai_web_handler()
    handler.send_to_browser = AsyncMock(return_value=True)
    rate = 24000
    pcm = b"\x00\x00" * int(rate * 60.0)

    async def end_after_two_chunks(seconds_):
        if handler.send_to_browser.await_count == 2:
            handler.state.ending = True

    monkeypatch.setattr("asyncio.sleep", end_after_two_chunks)
    await handler._cp_play_pcm(
        SynthesizedSpeech(pcm, ()), rate, "длинный ответ из базы знаний", None, HeardSourceEnum.OFF_BAND_ANSWER
    )

    assert handler._cp_ending is True
    assert handler.send_to_browser.await_count < 10


async def test_web_a_real_caller_transcript_aborts_the_clip(monkeypatch):
    handler = make_openai_web_handler()
    handler.send_to_browser = AsyncMock(return_value=True)
    handler.state.messages = []
    handler._launch_control_decision = MagicMock()
    rate = 24000
    pcm = b"\x00\x00" * int(rate * 60.0)

    async def caller_speaks_after_two_chunks(seconds_):
        if handler.send_to_browser.await_count == 2:
            await handler._handle_provider_message(
                {
                    "type": "conversation.item.input_audio_transcription.completed",
                    "transcript": "стоп, а сколько стоит маникюр",
                }
            )

    monkeypatch.setattr("asyncio.sleep", caller_speaks_after_two_chunks)
    await handler._cp_play_pcm(SynthesizedSpeech(pcm, ()), rate, IDLE_REENGAGE_LINE, None, HeardSourceEnum.CHECK_IN)

    assert handler._cp_self_speech_aborted is True
    assert handler.send_to_browser.await_count < 10
    assert [msg.content for msg in handler.state.messages] == ["стоп, а сколько стоит маникюр"]


async def test_web_our_own_echo_does_not_abort_the_clip(monkeypatch):
    handler = make_openai_web_handler()
    handler.send_to_browser = AsyncMock(return_value=True)
    handler.state.messages = []
    rate = 24000
    pcm = b"\x00\x00" * int(rate * 4.0)

    async def echo_after_two_chunks(seconds_):
        if handler.send_to_browser.await_count == 2:
            await handler._handle_provider_message(
                {
                    "type": "conversation.item.input_audio_transcription.completed",
                    "transcript": IDLE_REENGAGE_LINE.split("?")[0],
                }
            )

    monkeypatch.setattr("asyncio.sleep", echo_after_two_chunks)
    await handler._cp_play_pcm(SynthesizedSpeech(pcm, ()), rate, IDLE_REENGAGE_LINE, None, HeardSourceEnum.CHECK_IN)

    assert handler._cp_self_speech_aborted is False
    assert handler.state.messages == []


async def test_a_caller_who_speaks_during_synthesis_is_not_talked_over(monkeypatch, platform_speech_costs):
    handler = make_openai_web_handler()
    handler.send_to_browser = AsyncMock(return_value=True)
    handler._cp_commit_assistant_turn = AsyncMock()

    async def slow_synth(text, voice, amplua, sample_rate, timeout, usage):
        usage.attempts.append(StreamingSynthesisUsage(len(text), 24000 * 2, True))
        handler._cp_on_caller_turn()
        return SynthesizedSpeech(b"\x00\x00" * 24000, ())

    monkeypatch.setattr("src.handlers.call_helpers.control_plane.synthesize_timed_line", slow_synth)
    handler.assistant_config = make_assistant_config(
        teammates=[],
        voice=YandexVoiceEnum.SOFIA,
        amplua=YandexAmpluaEnum.NEUTRAL,
    )

    spoke = await handler._cp_play_reengagement(
        IDLE_REENGAGE_LINE,
        HeardSourceEnum.CHECK_IN,
        ResponsePurposeEnum.CONTROL,
    )

    assert spoke is False
    await handler._cp_drain_costs()
    handler.send_to_browser.assert_not_awaited()
    handler._cp_commit_assistant_turn.assert_not_awaited()


async def test_web_silence_countdown_starts_when_the_assistant_stops_speaking(monkeypatch):
    handler = make_openai_web_handler()
    handler._cp_play_reengagement = AsyncMock()
    handler._force_end = AsyncMock()
    clock = [0.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])

    handler.clock.hold_audible_until(90.0)

    steps = iter([30.0, 60.0, 90.0, 95.0])

    async def fake_sleep(_seconds):
        clock[0] = next(steps, clock[0] + 100)
        if clock[0] > 95.0:
            handler.state.finalized = True

    monkeypatch.setattr("asyncio.sleep", fake_sleep)

    await handler._silence_monitor_loop()
    handler._force_end.assert_not_awaited()
    assert IDLE_FAREWELL_LINE not in [c.args[0] for c in handler._cp_play_reengagement.await_args_list]


async def test_web_silence_monitor_nudges_then_ends_if_unanswered(monkeypatch):
    handler = make_openai_web_handler()
    handler.assistant_config = make_assistant_config(teammates=[], voice="sofia")
    handler._cp_play_reengagement = AsyncMock()
    handler._force_end = AsyncMock()
    clock = [0.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])
    steps = iter([13.0, 21.0, 31.0])

    async def fake_sleep(_seconds):
        clock[0] = next(steps, clock[0] + 100)

    monkeypatch.setattr("asyncio.sleep", fake_sleep)

    await handler._silence_monitor_loop()

    assert handler._cp_play_reengagement.await_args_list == [
        call(IDLE_REENGAGE_LINE, HeardSourceEnum.CHECK_IN, ResponsePurposeEnum.CONTROL),
        call(IDLE_FAREWELL_LINE, HeardSourceEnum.NOTICE, ResponsePurposeEnum.CONTROL),
    ]
    handler._force_end.assert_awaited_once_with("silence_timeout")


async def test_narrated_file_search_only_turn_is_dead_and_recovers():
    handler = make_openai_web_handler()
    handler.tools = ToolClassification(frozenset({"file_search"}), frozenset(), frozenset())
    await _run_response_done(handler, [{"content": [{"type": "output_text", "text": '{"query":"цены"}'}]}])
    assert len(directed_requests(wire_frames(handler.provider_ws))) == 1
    handler._handle_tool_call.assert_not_awaited()


async def test_real_tool_turn_does_not_reprompt():
    handler = make_openai_web_handler()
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
    handler.provider_ws.send.assert_not_awaited()


async def test_spoken_turn_does_not_reprompt():
    handler = make_openai_web_handler()
    handler.turn.audio_forwarded = True
    await _run_response_done(handler, [{"content": [{"type": "output_audio", "transcript": "Чем помочь?"}]}])
    handler.provider_ws.send.assert_not_awaited()
    handler.send_to_browser.assert_any_call(
        {
            "type": "transcript",
            "speaker": "assistant",
            "text": "Чем помочь?",
            "interrupted": False,
            "sequence": 0,
            "replaces_open_turn": False,
        }
    )
    assert len(handler.state.messages) == 1


async def test_narrated_file_search_reprompts_for_real_answer():
    handler = make_openai_web_handler()
    handler.tools = ToolClassification(frozenset({"file_search"}), frozenset(), frozenset())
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
    frames = wire_frames(handler.provider_ws)
    assert len(directed_requests(frames)) == 1
    assert frames[-1] == {"type": "response.create"}

    assert not any(
        c.args[0].get("type") == "transcript" and c.args[0].get("speaker") == "assistant"
        for c in handler.send_to_browser.call_args_list
    )
    assert handler.state.messages == []


async def test_narrated_filler_committed_when_actually_spoken():
    handler = make_openai_web_handler()
    handler.tools = ToolClassification(frozenset({"file_search"}), frozenset(), frozenset())
    await handler._handle_provider_message(
        {
            "type": "response.output_audio.delta",
            "delta": _AUDIO_CHUNK,
            "item_id": "r1",
        }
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
    handler.send_to_browser.assert_any_call(
        {
            "type": "transcript",
            "speaker": "assistant",
            "text": "Минутку, уточню.",
            "interrupted": False,
            "sequence": 0,
            "replaces_open_turn": False,
        }
    )
    assert len(directed_requests(wire_frames(handler.provider_ws))) == 1


async def test_narrated_query_tag_under_invented_name_is_dead_turn():
    handler = make_openai_web_handler()
    handler.tools = ToolClassification(frozenset({"file_search"}), frozenset(), frozenset())
    await _run_response_done(
        handler,
        [{"content": [{"type": "output_text", "text": 'минутку <tool_search query="возможности сервиса">'}]}],
    )
    assert len(directed_requests(wire_frames(handler.provider_ws))) == 1
    assert handler.state.messages == []
    assert not any(
        c.args[0].get("type") == "transcript" and c.args[0].get("speaker") == "assistant"
        for c in handler.send_to_browser.call_args_list
    )


async def test_dead_turn_yields_to_control_route():
    handler = make_openai_web_handler()
    handler._resolve_pending_control = AsyncMock(
        return_value=ControlOutcome(
            action=ControlAction.ROUTE,
            target=SimpleNamespace(name="Продажи"),
            usage=None,
        )
    )
    handler._apply_control_decision = AsyncMock()
    await _run_response_done(handler, [])
    handler._apply_control_decision.assert_awaited_once()
    handler.provider_ws.send.assert_not_awaited()
    assert handler.debt.remedy_attempted is False


async def test_text_leak_gates_audio():
    handler = make_openai_web_handler()
    for delta in ["Соединяю вас", " со специалистом.", "\n\n", '{"name":', ' "end_call"}']:
        await handler._handle_provider_message({"type": "response.output_text.delta", "delta": delta})
    assert handler.turn.leak_guard.suppress_audio is True

    await handler._handle_provider_message({"type": "response.audio.delta", "delta": "AAAAAA=="})
    handler.send_to_browser.assert_not_called()


async def test_clean_text_does_not_gate_audio():
    handler = make_openai_web_handler()
    await handler._handle_provider_message({"type": "response.output_text.delta", "delta": "Здравствуйте! Чем помочь?"})
    assert handler.turn.leak_guard.suppress_audio is False

    await handler._handle_provider_message({"type": "response.audio.delta", "delta": "AAAAAA=="})
    handler.send_to_browser.assert_called_once_with({"type": "audio", "audio": "AAAAAA==", "item_id": None})


async def test_barge_in_truncates_response_and_stops_audio():
    handler = make_openai_web_handler()
    handler.provider_ws = AsyncMock()

    await handler._handle_provider_message(
        {
            "type": "response.output_audio.delta",
            "delta": _AUDIO_CHUNK,
            "item_id": "resp_1",
        }
    )
    handler.send_to_browser.assert_awaited_with({"type": "audio", "audio": _AUDIO_CHUNK, "item_id": "resp_1"})

    await handler._cp_run_caller_intents(handler.caller_turn.voice_started())
    sent = [provider_event(c.args[0]) for c in handler.provider_ws.send.call_args_list]
    truncate = next((m for m in sent if m.get("type") == "conversation.item.truncate"), None)
    assert truncate is not None
    assert truncate["item_id"] == "resp_1"

    handler.send_to_browser.reset_mock()
    await handler._handle_provider_message(
        {
            "type": "response.output_audio.delta",
            "delta": _AUDIO_CHUNK,
            "item_id": "resp_1",
        }
    )
    audio_after = [c for c in handler.send_to_browser.call_args_list if c.args[0].get("type") == "audio"]
    assert audio_after == []


async def test_barge_in_discards_interrupted_response_until_next(monkeypatch):
    handler = make_openai_web_handler()
    handler.provider_ws = AsyncMock()

    await handler._handle_provider_message(native_response_created(handler, "resp_1"))
    await handler._handle_provider_message(
        {
            "type": "response.output_audio.delta",
            "delta": _AUDIO_CHUNK,
            "item_id": "item_1",
            "response_id": "resp_1",
        }
    )
    await handler._cp_leg_speech_started()
    await handler._cp_leg_speech_stopped()

    handler.send_to_browser.reset_mock()
    await handler._handle_provider_message(
        {
            "type": "response.output_audio.delta",
            "delta": _AUDIO_CHUNK,
            "item_id": "item_1",
            "response_id": "resp_1",
        }
    )
    assert not any(c.args[0].get("type") == "audio" for c in handler.send_to_browser.call_args_list)
    await handler._handle_provider_message(
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "item_id": "caller_new_question",
            "transcript": "А адрес какой?",
        }
    )
    await handler._handle_provider_message(native_response_created(handler, "resp_2"))
    await handler._handle_provider_message(
        {
            "type": "response.output_audio.delta",
            "delta": _AUDIO_CHUNK,
            "item_id": "item_2",
            "response_id": "resp_2",
        }
    )
    assert any(c.args[0].get("audio") == _AUDIO_CHUNK for c in handler.send_to_browser.call_args_list if c.args)


async def test_barge_in_truncates_at_playback_time_not_bytes_queued(monkeypatch):
    handler = make_openai_web_handler()
    handler.provider_ws = AsyncMock()

    now = [100.0]
    monkeypatch.setattr("time.monotonic", lambda: now[0])

    big_chunk = base64.b64encode(b"\x00\x01" * 24000).decode()
    for _ in range(5):
        await handler._handle_provider_message(
            {
                "type": "response.output_audio.delta",
                "delta": big_chunk,
                "item_id": "resp_1",
            }
        )

    now[0] = 100.5
    await handler._cp_run_caller_intents(handler.caller_turn.voice_started())

    sent = [provider_event(c.args[0]) for c in handler.provider_ws.send.call_args_list]
    truncate = next(m for m in sent if m.get("type") == "conversation.item.truncate")
    assert truncate["audio_end_ms"] == 500


async def test_idle_silence_timeout_ends_session(monkeypatch, silent_line_synthesis, platform_speech_costs):
    handler = make_openai_web_handler()
    handler.assistant_config = make_assistant_config(teammates=[], voice="sofia")

    clock = [0.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])

    async def fake_sleep(_seconds):
        clock[0] += 100

    monkeypatch.setattr("asyncio.sleep", fake_sleep)

    await handler._silence_monitor_loop()

    assert handler.state.finalized is True
    ended = [c.args[0] for c in handler.send_to_browser.call_args_list if c.args[0].get("type") == "call_ended"]
    assert [m["reason"] for m in ended] == ["silence_timeout"]
    assert "compensations" in ended[0]


async def test_silence_monitor_spares_a_caller_still_HEARING_the_answer(monkeypatch):
    handler = make_openai_web_handler()
    handler.assistant_config = make_assistant_config(teammates=[], voice="sofia")
    handler._cp_play_reengagement = AsyncMock()
    clock = [0.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])

    for _ in range(3600):
        await handler._handle_provider_message(
            {
                "type": "response.output_audio.delta",
                "item_id": "A",
                "delta": _AUDIO_CHUNK,
            }
        )
    assert handler.turn.remaining_playback_ms(BROWSER_BYTES_PER_MS) == pytest.approx(36_000, abs=100)

    async def fake_sleep(_seconds):
        clock[0] += 5.0
        if clock[0] >= 35.0:
            handler.state.finalized = True

    monkeypatch.setattr("asyncio.sleep", fake_sleep)

    await handler._silence_monitor_loop()

    assert not any(c.args[0].get("type") == "call_ended" for c in handler.send_to_browser.call_args_list)
    handler._cp_play_reengagement.assert_not_awaited()


async def test_barge_in_releases_the_claimed_playback_so_the_ladder_restarts(monkeypatch):
    handler = make_openai_web_handler()
    clock = [0.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])
    handler.clock = ConversationClock()

    for _ in range(3600):
        await handler._handle_provider_message(
            {"type": "response.output_audio.delta", "item_id": "A", "delta": _AUDIO_CHUNK}
        )
    clock[0] = 2.0
    assert handler.clock.elapsed_silence() == pytest.approx(-34.0)

    await handler._cp_run_caller_intents(handler.caller_turn.voice_started())

    clock[0] = 25.0
    assert handler.clock.elapsed_silence() == pytest.approx(23.0)


async def test_model_audio_during_a_nudge_still_holds_the_clock(monkeypatch):
    handler = make_openai_web_handler()
    handler._cp_self_speech = IDLE_REENGAGE_LINE
    clock = [0.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])
    handler.clock = ConversationClock()

    for _ in range(500):
        await handler._handle_provider_message(
            {"type": "response.output_audio.delta", "item_id": "A", "delta": _AUDIO_CHUNK}
        )

    assert handler.send_to_browser.await_count == 500
    clock[0] = 1.0
    assert handler.clock.elapsed_silence() == pytest.approx(-4.0)


async def test_silence_monitor_spares_speaking_caller(monkeypatch):
    handler = make_openai_web_handler()
    handler.assistant_config = make_assistant_config(teammates=[], voice="sofia")
    handler.turn.on_speech_started()
    clock = [0.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])
    ticks = [0]

    async def fake_sleep(_seconds):
        clock[0] += 100
        ticks[0] += 1
        if ticks[0] >= 3:
            handler.state.finalized = True

    monkeypatch.setattr("asyncio.sleep", fake_sleep)

    await handler._silence_monitor_loop()

    assert not any(c.args[0].get("type") == "call_ended" for c in handler.send_to_browser.call_args_list)


async def test_junk_transcript_not_committed():
    handler = make_openai_web_handler()
    handler._launch_control_decision = MagicMock()

    await handler._handle_provider_message(
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "transcript": "…",
        }
    )

    assert handler.state.messages == []
    assert not any(
        sent.args[0].get("type") in {"transcript", "audio"} for sent in handler.send_to_browser.call_args_list
    )
    handler._launch_control_decision.assert_not_called()


async def test_assistant_audio_refreshes_silence_activity():
    handler = make_openai_web_handler()
    handler.clock.idle_for(600.0)

    await handler._handle_provider_message({"type": "response.audio.delta", "delta": _AUDIO_CHUNK})

    assert handler.clock.elapsed_silence() < 1.0


async def test_suppressed_audio_does_not_refresh_silence_activity():
    handler = make_openai_web_handler()
    handler.clock.idle_for(600.0)
    handler.turn.discarded_item_id = "item_1"

    await handler._handle_provider_message({"type": "response.audio.delta", "delta": _AUDIO_CHUNK, "item_id": "item_1"})

    assert handler.clock.elapsed_silence() >= 600.0


async def test_max_duration_ends_session(monkeypatch):
    handler = make_openai_web_handler()
    handler._cp_synthesize_line = AsyncMock(return_value=SynthesizedSpeech(b"\x00\x00" * 240, ()))
    monkeypatch.setattr("asyncio.sleep", AsyncMock())

    await handler._max_duration_loop(300)

    assert handler.state.finalized is True
    ended = [c.args[0] for c in handler.send_to_browser.call_args_list if c.args[0].get("type") == "call_ended"]
    assert [m["reason"] for m in ended] == ["max_duration"]
    assert "compensations" in ended[0]


async def test_response_done_handles_function_call_with_null_content():
    handler = make_openai_web_handler()
    response_id = str(uuid4())
    await handler._cp_dispatch_provider_event(orjson.dumps(native_response_created(handler, response_id)).decode())
    response = {
        "response": {
            "id": response_id,
            "output": [
                {
                    "type": "function_call",
                    "name": "end_call",
                    "call_id": "end_call",
                    "arguments": "{}",
                    "content": None,
                }
            ],
        }
    }
    await handler._handle_response_done(response)
    await handler._cp_await_tail()
    await handler.tool_runner.drain()
    handler._handle_tool_call.assert_awaited_once()


async def test_supervisor_debounce_cancels_in_flight_decision(monkeypatch):
    handler = make_openai_web_handler()

    handler.assistant_config.teammates = [TeammateRef(assistant_id=uuid4(), name="Tech", description="Support")]

    async def _slow(_messages):
        await asyncio.sleep(5)
        return None

    monkeypatch.setattr(handler, "_cp_classify", _slow)
    transcription = "conversation.item.input_audio_transcription.completed"

    await handler._handle_provider_message({"type": transcription, "transcript": "первый запрос"})
    first = handler._control_task
    assert first is not None and not first.done()

    await handler._handle_provider_message({"type": transcription, "transcript": "второй запрос"})
    assert handler._control_task is not first
    await asyncio.sleep(0)
    assert first.cancelled()

    handler._control_task.cancel()
    await asyncio.gather(handler._control_task, return_exceptions=True)


async def test_web_call_records_native_stage_costs_without_a_telephone_call(
    test_user,
    native_stage_database,
    native_vendor_seams,
    quiet_handler,
):
    db_session = native_stage_database
    handler = quiet_handler(make_web_handler())
    handler.assistant_config.workspace_id = test_user.workspace_id
    handler._cp_caller_turns = 1
    handler.state.waiting_for_initial_greeting = False
    handler.state.messages.append(MessageBuilder.caller_message("Сколько стоит?"))
    native_vendor_seams.prime_prepared_lines(handler)

    session, events = await run_native_turn(handler, b"\x01\x00" * 24000, [])

    rows = (
        await db_session.scalars(
            select(CostEvent).where(
                CostEvent.workspace_id == test_user.workspace_id,
            )
        )
    ).all()
    assert len(rows) == 3
    stages = {row.source: row for row in rows}
    assert set(stages) == {STREAMING_STT_MODEL, VOICE_ANSWER_MODEL, SYNTHESIS_MODEL}
    generation = stages[VOICE_ANSWER_MODEL]
    assert generation.call_id is None
    assert generation.category == CostCategoryEnum.PLAYGROUND
    assert generation.detail["response_id"] == session.reply.identity
    units = {Unit.INPUT_TEXT_TOKEN: 17, Unit.CACHED_INPUT_TEXT_TOKEN: 1168, Unit.OUTPUT_TEXT_TOKEN: 7}
    assert generation.detail["usage"] == {unit.value: value for unit, value in units.items()}
    assert generation.amount_minor == round(price_usage(VOICE_ANSWER_MODEL, units) * 100)
    assert stages[STREAMING_STT_MODEL].category == CostCategoryEnum.SPEECH_RECOGNITION
    assert stages[STREAMING_STT_MODEL].detail["usage"] == {"input_audio_second": 15}
    assert stages[SYNTHESIS_MODEL].category == CostCategoryEnum.SPEECH_SYNTHESIS
    assert stages[SYNTHESIS_MODEL].detail["usage"] == {"synthesis_request": 1}
    assert all(row.call_id is None and row.amount_minor > 0 for row in rows)
    assert events[-1]["response"]["output"][0]["content"][0]["transcript"] == "Цена 1500 рублей."


async def test_web_transcription_collapses_growing_prefix():
    handler = make_openai_web_handler()
    handler._launch_control_decision = MagicMock()
    for t in ["привет", "привет я не знаю", "привет я не знаю о чём ты можешь помочь"]:
        await handler._handle_provider_message(
            {"type": "conversation.item.input_audio_transcription.completed", "transcript": t, "item_id": "item_prefix"}
        )
    caller = [m for m in handler.state.messages if m.speaker == SpeakerEnum.CALLER]
    assert len(caller) == 1
    assert caller[0].content == "привет я не знаю о чём ты можешь помочь"


async def test_web_transcript_event_carries_the_placement_decision():
    handler = make_openai_web_handler()
    handler._launch_control_decision = MagicMock()
    for t in ["привет", "привет я не знаю", "спасибо, всё"]:
        await handler._handle_provider_message(
            {
                "type": "conversation.item.input_audio_transcription.completed",
                "transcript": t,
                "item_id": "item_greeting" if t != "спасибо, всё" else "item_farewell",
            }
        )

    flags = [
        c.args[0]["replaces_open_turn"]
        for c in handler.send_to_browser.await_args_list
        if c.args[0].get("type") == "transcript" and c.args[0].get("speaker") == "user"
    ]
    assert flags == [False, True, False]


async def test_web_transcription_keeps_distinct_utterances():
    handler = make_openai_web_handler()
    handler._launch_control_decision = MagicMock()
    for t in ["привет", "привет я не знаю", "спасибо, всё"]:
        await handler._handle_provider_message(
            {
                "type": "conversation.item.input_audio_transcription.completed",
                "transcript": t,
                "item_id": "item_greeting" if t != "спасибо, всё" else "item_farewell",
            }
        )
    caller = [m.content for m in handler.state.messages if m.speaker == SpeakerEnum.CALLER]
    assert caller == ["привет я не знаю", "спасибо, всё"]


async def test_web_transcription_dedups_exact_duplicate():
    handler = make_openai_web_handler()
    handler._launch_control_decision = MagicMock()
    for _ in range(2):
        await handler._handle_provider_message(
            {
                "type": "conversation.item.input_audio_transcription.completed",
                "transcript": "хочу записаться",
                "item_id": "item_request",
            }
        )
    caller = [m for m in handler.state.messages if m.speaker == SpeakerEnum.CALLER]
    assert len(caller) == 1 and caller[0].content == "хочу записаться"
    handler.send_to_browser.assert_awaited_once()
    handler._launch_control_decision.assert_called_once()


async def test_response_audio_bytes_tracks_current_response():
    handler = make_openai_web_handler()
    handler.provider_ws = AsyncMock()
    chunk_bytes = len(base64.b64decode(_AUDIO_CHUNK))

    for _ in range(2):
        await handler._handle_provider_message(
            {
                "type": "response.output_audio.delta",
                "delta": _AUDIO_CHUNK,
                "item_id": "A",
            }
        )
    assert handler.turn.response_audio_bytes == 2 * chunk_bytes

    await handler._handle_provider_message(
        {"type": "response.output_audio.delta", "delta": _AUDIO_CHUNK, "item_id": "B"}
    )
    assert handler.turn.response_audio_bytes == chunk_bytes


@pytest.mark.parametrize("ending", ["assistant_request", "silence_timeout"])
async def test_the_call_ended_frame_follows_every_queued_transcript_frame(ending):
    handler = make_web_handler()
    origin = ResponseOrigin(0, 0, NO_TOOLS, ResponsePurposeEnum.CONTROL)
    earlier = asyncio.get_running_loop().create_future()
    origin.history_task = earlier
    handler._cp_queue_audio_history(MessageBuilder.assistant_message("Извините, связь прерывается."), origin)
    asyncio.get_running_loop().call_soon(earlier.set_result, None)

    if ending == "assistant_request":
        await handler._end_browser_call(ending)
    else:
        await handler._force_end(ending)

    assert [c.args[0]["type"] for c in handler.send_to_browser.call_args_list] == ["transcript", "call_ended"]


async def test_a_forced_end_delivers_its_last_transcript_and_call_ended_while_the_browser_keeps_streaming(monkeypatch):
    handler = make_openai_web_handler()
    closed = asyncio.Event()
    provider = AsyncMock()
    provider.state.name = "OPEN"
    provider.close = AsyncMock(side_effect=closed.set)
    monkeypatch.setattr(handler.realtime, "open_session", AsyncMock(return_value=provider))
    monkeypatch.setattr(handler, "initialize_session", AsyncMock())

    async def provider_until_closed():
        await closed.wait()

    async def microphone_frame():
        await asyncio.sleep(0)
        return orjson.dumps({"type": "microphone_level"}).decode()

    monkeypatch.setattr(handler, "send_to_browser_from_provider", provider_until_closed)
    handler.websocket.receive_text = microphone_frame
    released = asyncio.Event()
    earlier_write = asyncio.create_task(released.wait())
    farewell = MessageBuilder.assistant_message("Всего доброго!")

    async def silence_ends_the_call():
        origin = ResponseOrigin(0, 0, NO_TOOLS, ResponsePurposeEnum.CONTROL)
        origin.history_task = earlier_write
        handler._cp_queue_audio_history(farewell, origin)
        await handler._force_end("silence_timeout")

    monkeypatch.setattr(handler, "_silence_monitor_loop", silence_ends_the_call)

    session = asyncio.create_task(handler.handle_session())
    while not (handler.state.ending or handler.state.finalized):
        await asyncio.sleep(0)
    for _ in range(20):
        await asyncio.sleep(0)
    released.set()
    await asyncio.wait_for(session, timeout=5)

    frames = [c.args[0] for c in handler.send_to_browser.call_args_list]
    assert [(frame["type"], frame.get("text")) for frame in frames[-2:]] == [
        ("transcript", farewell.content),
        ("call_ended", None),
    ]
    assert frames[-1]["reason"] == "silence_timeout"


async def test_end_drains_goodbye_audio_before_call_ended(monkeypatch):
    handler = make_openai_web_handler()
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

    await handler._cp_apply_end()

    assert sum(slept) >= 1.5
    ended = [c.args[0] for c in handler.send_to_browser.call_args_list if c.args[0].get("type") == "call_ended"]
    assert [(m["reason"], sorted(m)) for m in ended] == [
        (
            "assistant_request",
            [
                "caller_eou_scores",
                "caller_resumed_after_commit",
                "caller_turn_rungs",
                "caller_turns",
                "compensations",
                "eou_rung_thresholds",
                "reason",
                "stages",
                "tools",
                "turn_latency",
                "turn_tape",
                "type",
            ],
        )
    ]
    assert handler.state.finalized is True


async def test_end_does_not_wait_when_goodbye_already_played(monkeypatch):
    handler = make_openai_web_handler()
    monkeypatch.setattr("time.monotonic", lambda: 100.0)
    slept: list[float] = []

    async def fake_sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr("asyncio.sleep", fake_sleep)

    handler.turn.response_start_monotonic = 90.0
    handler.turn.response_audio_bytes = int(1.0 * 24000 * 2)

    await handler._cp_apply_end()

    assert slept == []
    assert handler.state.finalized is True


async def test_a_session_that_answers_again_earns_back_its_reconnect_budget():
    handler = make_openai_web_handler()
    handler.debt.reconnects = LIMITS.MAX_CONSECUTIVE_RECONNECTS
    delta = base64.b64encode(b"\x00" * 960).decode()
    await handler._handle_provider_message({"type": "response.output_audio.delta", "item_id": "A", "delta": delta})

    await _run_response_done(handler, [{"type": "message", "content": [{"type": "audio", "transcript": "Готово."}]}])

    assert handler.debt.reconnects == 0


async def test_a_narrated_search_turn_does_not_earn_back_the_reconnect_budget():
    handler = make_openai_web_handler()
    handler.debt.reconnects = LIMITS.MAX_CONSECUTIVE_RECONNECTS
    handler.turn.leak_guard.file_search_narrated = True

    await _run_response_done(handler, [])

    assert handler.debt.reconnects == LIMITS.MAX_CONSECUTIVE_RECONNECTS


def test_the_conversation_transcript_keeps_the_context_and_the_pending_turn():
    handler = make_openai_web_handler()
    handler.state.messages = [
        MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Здравствуйте!"),
        MessageInput(speaker=SpeakerEnum.CALLER, content="привет"),
        MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Чем могу помочь?"),
        MessageInput(speaker=SpeakerEnum.CALLER, content="расскажи о сервисе"),
    ]

    transcript = handler._build_conversation_transcript()
    assert "Ассистент: Чем могу помочь?" in transcript
    assert "Клиент: расскажи о сервисе" in transcript

    assert handler._cp_pending_caller_text() == "расскажи о сервисе"


def test_pending_caller_none_when_assistant_answered_last():
    handler = make_openai_web_handler()
    handler.state.messages = [
        MessageInput(speaker=SpeakerEnum.CALLER, content="привет"),
        MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Здравствуйте!"),
    ]
    handler._cp_mark_turn_answered(handler._cp_caller_turns)
    assert handler._cp_pending_caller_text() is None


async def test_a_reconnect_bridge_is_not_stacked_on_a_line_already_in_flight(monkeypatch):
    handler = make_openai_web_handler()
    handler.assistant_config = make_assistant_config(teammates=[], voice="sofia")
    handler.system_message = "BASE PROMPT"
    handler.state.messages = [
        MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Здравствуйте!"),
        MessageInput(speaker=SpeakerEnum.CALLER, content="расскажи о сервисе"),
    ]
    handler._cp_play_reengagement = AsyncMock()
    handler._cp_push_session_update = AsyncMock()
    new_ws = AsyncMock()
    new_ws.state.name = "OPEN"
    monkeypatch.setattr(handler.realtime, "open_session", AsyncMock(return_value=new_ws))
    handler._cp_speech_in_flight = 1

    await handler._cp_reconnect_session()

    handler._cp_play_reengagement.assert_not_awaited()
    assert handler.provider_ws is new_ws


async def test_a_retired_native_completion_preserves_only_its_already_heard_history():
    handler = make_openai_web_handler()
    history = MessageBuilder.assistant_message("У нас три тарифа.")
    handler.state.messages = [history]
    origin = ResponseOrigin(
        handler._cp_tool_generation(),
        handler._cp_caller_turns,
        handler._cp_tools,
        ResponsePurposeEnum.ANSWER,
        history=history,
        history_sequence=0,
        retired=True,
    )
    origin.recovery_started = True
    origin.playback = SpeechPlayback(24000, stopped_ms=500)
    handler._cp_response_origins = {"resp_retired": origin}
    handler._cp_active_response_id = "resp_retired"
    handler._cp_caller_turns += 1

    await handler._handle_response_done(
        {
            "type": "response.done",
            "response": {
                "id": "resp_retired",
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "content": [
                            {
                                "type": "output_audio",
                                "transcript": "У нас три тарифа. Вы записаны на завтра.",
                            }
                        ],
                    }
                ],
            },
        }
    )
    await handler._cp_await_tail()
    await handler._cp_drain_history()

    assert len(handler.state.messages) == 1
    assert handler.state.messages[0].interrupted is True
    assert history.content == "У нас три тарифа."
    assert not any(call.args[0].get("type") == "audio" for call in handler.send_to_browser.call_args_list)


async def test_web_reconnect_resumes_without_regreeting(monkeypatch):
    handler = make_openai_web_handler()
    handler.assistant_config = make_assistant_config(teammates=[], voice="sofia")
    handler.system_message = "BASE PROMPT"
    handler._cp_on_accepted_caller_turn()
    handler.state.messages = [
        MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Здравствуйте!"),
        MessageInput(speaker=SpeakerEnum.CALLER, content="расскажи о сервисе"),
    ]
    handler.state.waiting_for_initial_greeting = True
    handler._cp_play_reengagement = AsyncMock()
    handler._cp_push_session_update = AsyncMock()
    old_ws = handler.provider_ws
    new_ws = AsyncMock()
    new_ws.state.name = "OPEN"
    monkeypatch.setattr(handler.realtime, "open_session", AsyncMock(return_value=new_ws))

    await handler._cp_reconnect_session()

    handler._cp_play_reengagement.assert_awaited_once_with(
        RECONNECT_BRIDGE_LINE,
        HeardSourceEnum.FILLER,
        ResponsePurposeEnum.CONTROL,
    )
    assert handler.debt.reconnects == 1 and handler._reconnect_requested is False
    old_ws.close.assert_awaited_once()
    assert handler.provider_ws is new_ws
    assert handler.state.waiting_for_initial_greeting is False

    assert handler._cp_push_session_update.await_args.args[1] == "BASE PROMPT"

    assert handler._cp_push_session_update.await_args.args[0] is new_ws
    sent = wire_frames(new_ws)
    assert conversation_turns(sent) == []
    context = handler._cp_composed_context(handler._cp_tool_generation(), ())
    assert context[:2] == [
        {"role": "assistant", "content": "Здравствуйте!"},
        {"role": "user", "content": "расскажи о сервисе"},
    ]
    assert context[-1] == {"role": "developer", "content": NO_REGREET_WHISPER}
    assert [c for c in sent if c["type"] == "response.create"] == [{"type": "response.create"}]


async def test_web_reconnect_skips_redrive_when_assistant_answered_last(monkeypatch):
    handler = make_openai_web_handler()
    handler.assistant_config = make_assistant_config(teammates=[], voice="sofia")
    handler.system_message = "BASE"
    handler.state.messages = [MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Здравствуйте!")]
    handler._cp_mark_turn_answered(handler._cp_caller_turns)
    handler._cp_play_reengagement = AsyncMock()
    handler._cp_push_session_update = AsyncMock()
    new_ws = AsyncMock()
    new_ws.state.name = "OPEN"
    monkeypatch.setattr(handler.realtime, "open_session", AsyncMock(return_value=new_ws))

    await handler._cp_reconnect_session()

    assert handler._cp_push_session_update.await_args.args[0] is new_ws
    types = [provider_event(c.args[0])["type"] for c in new_ws.send.await_args_list]
    assert "conversation.item.create" not in types
    assert handler._cp_composed_context(handler._cp_tool_generation(), ()) == [
        {"role": "assistant", "content": "Здравствуйте!"},
    ]
    assert "response.create" not in types


async def test_web_reconnect_asks_again_when_the_session_never_answered_and_nobody_spoke(monkeypatch):
    handler = make_openai_web_handler()
    handler.assistant_config = make_assistant_config(teammates=[], voice="sofia")
    handler.system_message = "BASE"
    handler.state.messages = []
    handler._cp_owe_the_caller()
    handler._cp_play_reengagement = AsyncMock()
    handler._cp_push_session_update = AsyncMock()
    new_ws = AsyncMock()
    new_ws.state.name = "OPEN"
    monkeypatch.setattr(handler.realtime, "open_session", AsyncMock(return_value=new_ws))

    await handler._cp_reconnect_session()

    types = [provider_event(c.args[0])["type"] for c in new_ws.send.await_args_list]
    assert "response.create" in types
    assert handler.debt.owed_since > 0


async def test_web_reconnect_redrives_pending_despite_persisted_bridge_line(monkeypatch):
    handler = make_openai_web_handler(clock=DrivenClock())
    handler.assistant_config.voice = YandexVoiceEnum.SOFIA
    handler.system_message = "BASE PROMPT"
    handler._cp_on_accepted_caller_turn()
    handler.state.messages = [
        MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Здравствуйте!"),
        MessageInput(speaker=SpeakerEnum.CALLER, content="расскажи о сервисе"),
    ]
    handler.state.waiting_for_initial_greeting = True
    handler._cp_push_session_update = AsyncMock()
    handler._cp_send_audio_chunk = AsyncMock(return_value=True)
    monkeypatch.setattr(
        "src.handlers.call_helpers.control_plane.synthesize_timed_line",
        line_synthesizer(SynthesizedSpeech(b"\x00\x00", ())),
    )
    new_ws = AsyncMock()
    new_ws.state.name = "OPEN"
    handler._cp_push_session_update = AsyncMock()
    monkeypatch.setattr(handler.realtime, "open_session", AsyncMock(return_value=new_ws))
    costs = AsyncMock()
    monkeypatch.setattr("src.handlers.call_helpers.control_plane.CostService.record_cost", costs)

    await handler._cp_reconnect_session()
    await handler._cp_drain_history()
    await handler._cp_drain_costs()
    costs.assert_awaited_once()
    handler._cp_send_audio_chunk.assert_awaited_once_with(b"\x00\x00", handler._cp_audio_rate)

    assert any(m.content == RECONNECT_BRIDGE_LINE for m in handler.state.messages)
    driven = [provider_event(c.args[0]) for c in new_ws.send.await_args_list]
    assert not any(m["type"] == "conversation.item.create" for m in driven)
    context = handler._cp_composed_context(handler._cp_tool_generation(), ())
    assert context[:2] == [
        {"role": "assistant", "content": "Здравствуйте!"},
        {"role": "user", "content": "расскажи о сервисе"},
    ]
    assert any(item == {"role": "developer", "content": NO_REGREET_WHISPER} for item in context)
    assert any(m["type"] == "response.create" for m in driven)


async def test_web_reconnect_ends_gracefully_if_config_send_fails(monkeypatch):
    handler = make_openai_web_handler()
    handler.assistant_config = make_assistant_config(teammates=[], voice="sofia")
    handler.system_message = "BASE"
    handler.state.messages = []
    handler._cp_play_reengagement = AsyncMock()
    handler._cp_push_session = AsyncMock(side_effect=RuntimeError("socket died on config"))
    handler._cp_push_session_update = AsyncMock()
    monkeypatch.setattr(
        handler.realtime,
        "open_session",
        AsyncMock(return_value=_open_ws()),
    )

    await handler._cp_reconnect_session()

    assert handler.state.finalized is True
    assert handler.provider_ws is None


async def test_web_reconnect_drops_stale_control_state(monkeypatch):
    handler = make_openai_web_handler()
    handler.assistant_config = make_assistant_config(teammates=[], voice="sofia")
    handler.system_message = "BASE"
    handler.state.messages = []
    handler._cp_play_reengagement = AsyncMock()
    handler._cp_push_session_update = AsyncMock()
    handler._pending_post_swap_reply = (handler.provider_ws, handler._cp_reply_request_origin())
    handler._routed_this_utterance = True
    cancelled = asyncio.Event()

    async def _stale():
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    handler._control_task = asyncio.ensure_future(_stale())
    await asyncio.sleep(0)
    handler._cp_push_session_update = AsyncMock()
    monkeypatch.setattr(
        handler.realtime,
        "open_session",
        AsyncMock(return_value=_open_ws()),
    )

    await handler._cp_reconnect_session()
    await asyncio.sleep(0)

    assert cancelled.is_set()
    assert handler._control_task is None
    assert handler._pending_post_swap_reply is None
    assert handler._routed_this_utterance is False


async def test_web_initialize_session_keeps_the_opening_reply_scoped(monkeypatch):
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    handler = make_openai_web_handler()
    handler.system_message = "BASE PROMPT"
    handler.assistant_config = make_assistant_config(
        voice="sofia",
        first_message="Здравствуйте!",
        first_message_mode=FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST,
    )
    handler._cp_push_session_update = AsyncMock()
    ws = _open_ws()

    await handler.initialize_session(ws)

    opening_prompt = handler._cp_push_session_update.await_args.args[1]
    assert "BASE PROMPT" in opening_prompt
    assert "## Первая реплика" not in opening_prompt
    sent = [provider_event(c.args[0]) for c in ws.send.await_args_list]
    assert len(directed_requests(sent)) == 1
    assert "Здравствуйте!" in directed_requests(sent)[0]
    assert handler.system_message == "BASE PROMPT"


async def test_silence_clock_does_not_advance_through_our_own_injected_speech(monkeypatch):
    handler = make_openai_web_handler()
    clock = 1000.0
    monkeypatch.setattr(clock_module.time, "monotonic", lambda: clock)
    handler._cp_mark_activity()
    handler._cp_send_audio_chunk = AsyncMock(return_value=True)
    monkeypatch.setattr("asyncio.sleep", AsyncMock())

    rate = 24000
    answer_seconds = 65
    await handler._cp_play_pcm(
        SynthesizedSpeech(b"\x00\x00" * (rate * answer_seconds), ()),
        rate,
        "длинный ответ из базы знаний",
        None,
        HeardSourceEnum.OFF_BAND_ANSWER,
    )

    nudge_at = LIMITS.SILENCE_TIMEOUT - TIMEOUTS.IDLE_REENGAGE_LEAD
    for elapsed in (nudge_at, LIMITS.SILENCE_TIMEOUT, answer_seconds - 1):
        clock = 1000.0 + elapsed
        assert handler._cp_elapsed_silence() <= 0

    clock = 1000.0 + answer_seconds + TIMEOUTS.IDLE_ECHO_TAIL + 5
    assert handler._cp_elapsed_silence() == pytest.approx(5, abs=0.01)


async def test_web_genuine_barge_in_over_an_injected_line_flushes_the_browser():
    handler = make_openai_web_handler()
    handler.state.messages = []
    handler._cp_self_speech = IDLE_REENGAGE_LINE
    handler._launch_control_decision = MagicMock()
    handler.send_to_browser = AsyncMock(return_value=True)

    await handler._handle_provider_message(
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "transcript": "подождите, у меня другой вопрос",
        }
    )

    sent = [c.args[0]["type"] for c in handler.send_to_browser.call_args_list]
    assert "stop_playback" in sent


async def test_web_own_echo_over_an_injected_line_does_not_flush_the_browser():
    handler = make_openai_web_handler()
    handler.state.messages = []
    handler._cp_self_speech = IDLE_REENGAGE_LINE
    handler.send_to_browser = AsyncMock(return_value=True)

    await handler._handle_provider_message(
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "transcript": IDLE_REENGAGE_LINE,
        }
    )

    sent = [c.args[0]["type"] for c in handler.send_to_browser.call_args_list]
    assert "stop_playback" not in sent


async def test_web_admitted_barge_in_stops_injected_playback_without_booking_a_turn():
    handler = make_openai_web_handler()
    handler.clock = DrivenClock()
    handler._cp_init_caller_turns()
    handler.clock.idle_for(100.0)
    handler.state.messages = []
    handler._idle_reengaged = True
    handler._cp_self_speech = IDLE_REENGAGE_LINE
    handler.send_to_browser = AsyncMock(return_value=True)
    handler.caller_turn.self_speech_started()
    accepted_turn = handler._cp_last_accepted_turn
    await handler._cp_run_caller_intents(handler.caller_turn.voice_started())
    assert not any(c.args[0]["type"] == "stop_playback" for c in handler.send_to_browser.call_args_list)
    handler.clock.advance(0.31)
    await handler._cp_run_caller_intents(handler.caller_turn.caller_audio(b"\x01\x00" * 480, 24000))

    sent = [c.args[0]["type"] for c in handler.send_to_browser.call_args_list]
    assert "stop_playback" in sent
    assert handler._cp_self_speech_aborted is True
    assert handler.state.messages == []
    assert handler._idle_reengaged is False
    assert handler._cp_last_accepted_turn == accepted_turn


def _owe_for(handler, seconds: float) -> None:
    handler.debt.owed_since = handler.clock.now() - seconds


async def test_a_caller_turn_that_gets_no_audio_at_all_is_rescued():
    handler = make_openai_web_handler()
    handler.turn.audio_forwarded = False

    handler._cp_on_caller_turn()
    _owe_for(handler, TIMEOUTS.PROVIDER_QUIET_DEADLINE)
    await handler._cp_tick_response_debt()

    assert directed_requests(wire_frames(handler.provider_ws)) == [None]


async def test_the_greeting_owes_the_caller_exactly_like_a_turn_does():
    handler = make_openai_web_handler()
    handler.turn.audio_forwarded = False
    handler.state.waiting_for_initial_greeting = True

    handler._cp_owe_the_caller()
    _owe_for(handler, TIMEOUTS.PROVIDER_QUIET_DEADLINE)
    await handler._cp_tick_response_debt()
    assert directed_requests(wire_frames(handler.provider_ws)) == [None]
    assert handler.state.waiting_for_initial_greeting


async def test_the_debt_stands_down_once_audio_reaches_the_caller():
    handler = make_openai_web_handler()

    handler._cp_on_caller_turn()
    _owe_for(handler, TIMEOUTS.PROVIDER_QUIET_DEADLINE)
    handler.turn.last_audio_out_monotonic = monotonic()
    await handler._cp_tick_response_debt()

    sent = [provider_event(c.args[0]) for c in handler.provider_ws.send.await_args_list]
    assert not [m for m in sent if m.get("type") == "response.create"]
    assert handler.debt.owed_since == 0.0


async def test_the_debt_never_drives_over_a_speaking_caller():
    handler = make_openai_web_handler()
    handler.turn.audio_forwarded = False

    handler._cp_on_caller_turn()
    _owe_for(handler, TIMEOUTS.PROVIDER_QUIET_DEADLINE)
    handler.turn.caller_speaking = True
    await handler._cp_tick_response_debt()

    sent = [provider_event(c.args[0]) for c in handler.provider_ws.send.await_args_list]
    assert not [m for m in sent if m.get("type") == "response.create"]


async def test_a_new_caller_turn_supersedes_the_previous_debt():
    handler = make_openai_web_handler()
    handler.turn.audio_forwarded = False

    handler._cp_on_caller_turn()
    _owe_for(handler, TIMEOUTS.PROVIDER_QUIET_DEADLINE * 3)
    handler.debt.remedy_attempted = True
    handler._cp_on_caller_turn()

    assert handler.debt.remedy_attempted is False
    assert monotonic() - handler.debt.owed_since < TIMEOUTS.PROVIDER_QUIET_DEADLINE


async def test_a_running_tool_gets_a_filler_instead_of_a_competing_response():
    handler = make_openai_web_handler()
    handler.turn.audio_forwarded = False
    handler._cp_play_reengagement = AsyncMock(return_value=True)
    still_running = asyncio.Event()
    entered = asyncio.Event()

    async def slow_tool(call, is_current):
        entered.set()
        await still_running.wait()

    handler.tool_runner = ToolCallRunner(
        slow_tool,
        "slow",
        handler._cp_tool_generation,
        handler._cp_capture_tool_authority,
    )
    await handler.tool_runner.spawn({"name": "slow_mcp_tool"}, handler._cp_tool_generation())
    try:
        await asyncio.wait_for(entered.wait(), timeout=1)
        handler._cp_on_caller_turn()
        _owe_for(handler, TIMEOUTS.PROVIDER_QUIET_DEADLINE)
        await handler._cp_tick_response_debt()
    finally:
        still_running.set()
        await handler.tool_runner.drain()

    sent = [provider_event(c.args[0]) for c in handler.provider_ws.send.await_args_list]
    assert not [m for m in sent if m.get("type") == "response.create"]
    handler._cp_play_reengagement.assert_awaited_once_with(
        TOOL_FILLER_LINES[0],
        HeardSourceEnum.FILLER,
        ResponsePurposeEnum.CONTROL,
    )


async def test_a_session_that_ignores_the_redrive_is_reconnected():
    handler = make_openai_web_handler()
    handler.turn.audio_forwarded = False
    handler.debt.reconnects = 0

    handler._cp_on_caller_turn()
    handler.debt.remedy_attempted = True
    _owe_for(handler, TIMEOUTS.PROVIDER_QUIET_DEADLINE * 2)
    await handler._cp_tick_response_debt()

    assert handler._reconnect_requested is True
    handler.provider_ws.close.assert_awaited()


async def test_a_caller_is_never_left_in_silence_once_reconnects_are_spent():
    handler = make_openai_web_handler(clock=DrivenClock())
    handler.clock.advance(TIMEOUTS.PROVIDER_QUIET_DEADLINE * 3)
    handler.turn.audio_forwarded = False
    handler.debt.reconnects = LIMITS.MAX_CONSECUTIVE_RECONNECTS
    pcm = b"\x02\x00" * 1200
    handler._cp_synthesize_reengagement = AsyncMock(return_value=SynthesizedSpeech(pcm, ()))

    handler._cp_on_caller_turn()
    handler.debt.remedy_attempted = True
    _owe_for(handler, TIMEOUTS.PROVIDER_QUIET_DEADLINE * 2)
    await handler._cp_tick_response_debt()
    await handler._cp_drain_history()

    frames = [sent.args[0] for sent in handler.send_to_browser.call_args_list]
    assert sum(len(base64.b64decode(frame["audio"])) for frame in frames if frame.get("type") == "audio") == len(pcm)
    assert [frame["text"] for frame in frames if frame.get("type") == "transcript"][-1:] == [PROVIDER_STALLED_LINE]
    assert [frame["reason"] for frame in frames if frame.get("type") == "call_ended"] == ["assistant_request"]
    assert handler.state.finalized


async def test_the_debt_stands_down_while_a_control_line_is_still_synthesizing():
    handler = make_openai_web_handler()
    handler.turn.audio_forwarded = False

    handler._cp_on_caller_turn()
    _owe_for(handler, TIMEOUTS.PROVIDER_QUIET_DEADLINE * 2)
    handler._cp_speech_in_flight = 1
    await handler._cp_tick_response_debt()

    sent = [provider_event(c.args[0]) for c in handler.provider_ws.send.await_args_list]
    assert not [m for m in sent if m.get("type") == "response.create"]
    assert handler._reconnect_requested is False


async def test_a_debt_survives_a_caller_who_briefly_speaks():
    handler = make_openai_web_handler()
    handler.turn.audio_forwarded = False

    handler._cp_on_caller_turn()
    _owe_for(handler, TIMEOUTS.PROVIDER_QUIET_DEADLINE)
    handler.turn.caller_speaking = True
    await handler._cp_tick_response_debt()

    assert handler.debt.owed_since != 0.0


async def test_a_slow_but_working_provider_is_never_interrupted():
    handler = make_openai_web_handler()
    handler.turn.audio_forwarded = False

    handler._cp_on_caller_turn()
    _owe_for(handler, TIMEOUTS.PROVIDER_QUIET_DEADLINE * 5)
    handler.turn.mark_provider_event("response.output_text.delta")
    await handler._cp_tick_response_debt()

    sent = [provider_event(c.args[0]) for c in handler.provider_ws.send.await_args_list]
    assert not [m for m in sent if m.get("type") == "response.create"]
    assert handler.debt.owed_since != 0.0


async def test_a_provider_that_goes_quiet_after_accepting_still_fires():
    handler = make_openai_web_handler()
    handler.turn.audio_forwarded = False

    handler._cp_on_caller_turn()
    _owe_for(handler, TIMEOUTS.PROVIDER_QUIET_DEADLINE * 2)
    await handler._cp_tick_response_debt()

    sent = [provider_event(c.args[0]) for c in handler.provider_ws.send.await_args_list]
    assert [m for m in sent if m.get("type") == "response.create"]


async def test_web_assistant_rerun_collapses_the_growing_answer():
    handler = make_openai_web_handler()
    await handler._cp_commit_assistant_turn("Есть три тарифа: Росток 9 900 рублей в", None, False)
    await handler._cp_commit_assistant_turn("Есть три тарифа: Росток 9 900 рублей в месяц, Дерево 29 900.", None, False)
    assistant = [m for m in handler.state.messages if m.speaker == SpeakerEnum.ASSISTANT]
    assert len(assistant) == 1
    assert assistant[0].content == "Есть три тарифа: Росток 9 900 рублей в месяц, Дерево 29 900."
    flags = [
        c.args[0]["replaces_open_turn"]
        for c in handler.send_to_browser.await_args_list
        if c.args[0].get("type") == "transcript" and c.args[0].get("speaker") == "assistant"
    ]
    assert flags == [False, True]


async def test_web_assistant_exact_reemission_is_dropped():
    handler = make_openai_web_handler()
    await handler._cp_commit_assistant_turn("Чем могу помочь?", None, False)
    await handler._cp_commit_assistant_turn("Чем могу помочь?", None, False)
    assistant = [m for m in handler.state.messages if m.speaker == SpeakerEnum.ASSISTANT]
    assert len(assistant) == 1


async def test_web_assistant_keeps_distinct_turns_and_turns_across_a_caller_row():
    handler = make_openai_web_handler()
    await handler._cp_commit_assistant_turn("Здравствуйте!", None, False)
    await handler._cp_commit_assistant_turn("Чем могу помочь?", None, False)
    handler.state.messages.append(MessageBuilder.caller_message("расскажи про сервис"))
    await handler._cp_commit_assistant_turn("Чем могу помочь? Аллоя — это голосовые ассистенты.", None, False)
    contents = [m.content for m in handler.state.messages]
    assert contents == [
        "Здравствуйте!",
        "Чем могу помочь?",
        "расскажи про сервис",
        "Чем могу помочь? Аллоя — это голосовые ассистенты.",
    ]


@pytest.mark.parametrize("answer", ["ready", "pending", "none"])
async def test_web_a_filler_skips_its_echo_tail_only_when_the_answer_it_bridges_is_ready(answer):
    clock = DrivenClock()
    handler = make_openai_web_handler(clock=clock)
    handler.send_to_browser = AsyncMock(return_value=True)
    rate, seconds = 24000, 1.0
    pcm = bytes(range(256)) * (int(rate * 2 * seconds) // 256)
    handler._cp_synthesize_reengagement = AsyncMock(return_value=SynthesizedSpeech(pcm, ()))
    waits: list[float] = []

    async def record(wait_seconds):
        waits.append(wait_seconds)
        if answer == "ready" and not pending.done():
            pending.set_result(None)

    clock.on_wait = record
    pending = asyncio.get_running_loop().create_future()
    if answer == "none":
        played = await handler._cp_play_pcm(
            SynthesizedSpeech(pcm, ()), rate, TOOL_FILLER_LINES[0], None, HeardSourceEnum.FILLER
        )
    else:
        played = await handler._cp_bridge_the_wait(pending, TOOL_FILLER_LINES[0])
    if not pending.done():
        pending.cancel()

    assert played is True
    sent = [c.args[0] for c in handler.send_to_browser.await_args_list if c.args[0].get("type") == "audio"]
    assert b"".join(base64.b64decode(frame["audio"]) for frame in sent) == pcm
    tail = 0.0 if answer == "ready" else TIMEOUTS.IDLE_ECHO_TAIL
    assert sum(waits) == pytest.approx(seconds + tail, abs=0.01)
    assert handler._cp_playback_followup is None


async def test_web_finalize_settles_a_consented_callback_before_draining(monkeypatch):
    handler = make_openai_web_handler()
    order: list[str] = []
    settle = AsyncMock(side_effect=lambda: order.append("settle"))
    drain = AsyncMock(side_effect=lambda: order.append("drain"))
    monkeypatch.setattr(handler, "_cp_settle_consented_callback", settle)
    monkeypatch.setattr(handler, "_cp_drain_history", drain)
    monkeypatch.setattr(handler, "receive_from_browser", AsyncMock())
    monkeypatch.setattr(handler, "send_to_browser_from_provider", AsyncMock())
    monkeypatch.setattr(handler, "initialize_session", AsyncMock())
    provider = AsyncMock()
    provider.state.name = "OPEN"
    monkeypatch.setattr(handler.realtime, "open_session", AsyncMock(return_value=provider))

    await handler.handle_session()

    assert order[:2] == ["settle", "drain"]
    assert handler.state.finalized is True


async def test_a_narrated_call_cut_by_the_provider_recovers_instead_of_condemning_the_session():
    handler = make_openai_web_handler()
    handler.tools = ToolClassification(frozenset({"file_search"}), frozenset(), frozenset())
    await _run_response_done(
        handler,
        [{"content": [{"type": "output_text", "text": ' file_search{"query":"помощь с приложением Северный софт'}]}],
    )

    assert handler._cp_contaminated_ws is None
    assert len(directed_requests(wire_frames(handler.provider_ws))) == 1
    handler._handle_tool_call.assert_not_awaited()
