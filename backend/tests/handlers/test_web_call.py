import asyncio
import base64
import itertools
import logging
from collections import Counter
from time import monotonic
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call
from uuid import uuid4

import orjson
import pytest
from sqlalchemy import select
from tests.handlers._factories import DrivenClock, make_web_handler

from src.ai.agents.control_agent import ControlAction
from src.ai.control import ControlOutcome
from src.ai.models import DEFAULT_AGENT_MODEL, REALTIME_TO_CHAT_MODEL, price_usage
from src.ai.prompt_assembler import NO_EXTERNAL_WRITES_RULE
from src.config import CONFIG, Config
from src.enums.assistant import FirstMessageModeEnum, YandexAmpluaEnum, YandexVoiceEnum
from src.enums.billing import CostCategoryEnum
from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers import clock as clock_module
from src.handlers.call_helpers.caller_turn_engine import CallerTurnState, ReplyKindEnum, RequestReply
from src.handlers.call_helpers.clock import ConversationClock
from src.handlers.call_helpers.constants import LIMITS, TIMEOUTS
from src.handlers.call_helpers.control_plane import (
    CONTEXT_PREFIX,
    NO_REGREET_WHISPER,
    WHISPER_PREFIX,
    AnswerContinuation,
)
from src.handlers.call_helpers.lines import (
    ESCALATE_UNAVAILABLE_LINE,
    IDLE_FAREWELL_LINE,
    IDLE_REENGAGE_LINE,
    PROVIDER_STALLED_LINE,
    RECONNECT_BRIDGE_LINE,
    TOOL_FILLER_LINES,
)
from src.handlers.call_helpers.messages import MessageBuilder, MessageInput
from src.handlers.call_helpers.realtime_provider import OpenAIRealtimeProvider
from src.handlers.call_helpers.response_debt import MAX_CANCELLED_REDRIVES
from src.handlers.call_helpers.response_output import (
    DEAD_TURN_RECOVERY_INSTRUCTIONS,
    ResponseOrigin,
    ResponsePurposeEnum,
    TurnVerdictEnum,
)
from src.handlers.call_helpers.session import BROWSER_BYTES_PER_MS
from src.handlers.call_helpers.state import HeardSourceEnum
from src.handlers.call_helpers.tool_classification import ToolClassification
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher
from src.handlers.call_helpers.tool_runner import ToolCallRunner
from src.handlers.web_call import WebCallHandler, WebCallState
from src.infrastructure.speechkit import ANSWER_PART_GAP_MS, SpeechWord, SynthesizedSpeech
from src.models.cost_event import CostEvent
from src.services.cost_tracking import CostService
from src.services.knowledge_backends import FakeKnowledgeBackend

# Mirrors TEST_USD_TO_RUB seeded into Redis by the autouse _seed_fx_rate fixture in conftest.
USD_TO_RUB = 77.0

KB_SEEDED_FACT = "Бесплатно 60 минут на пробу."

_YANDEX_MODEL = "speech-realtime-260528"
_YANDEX_FIRST_TURN = {
    "input_token_details": {"cached_tokens_details": {"text_tokens": 0}, "text_tokens": 1185},
    "output_token_details": {"audio_tokens": 3, "text_tokens": 7},
}

_AUDIO_CHUNK = base64.b64encode(b"\x00\x01" * 240).decode()  # 480 B PCM16 @ 24kHz ≈ 10 ms


def _open_ws():
    ws = AsyncMock()
    ws.state.name = "OPEN"
    return ws


def _make_handler(**overrides) -> WebCallHandler:
    handler = make_web_handler(**overrides)
    handler.session_id = "leak-web"
    handler.state = WebCallState(session_id="leak-web")
    handler.tools = ToolClassification(frozenset({"transfer_to_assistant", "end_call"}), frozenset(), frozenset())
    handler.realtime = OpenAIRealtimeProvider()
    handler._control_task = None
    handler._routed_this_utterance = False
    handler.debt.remedy_attempted = False
    handler.dispatcher = ToolDispatcher(
        ctx=ToolContext(
            caller_direction=None,
            assistant_config=handler.assistant_config,
            assistant_id=uuid4(),
            session_id="leak-web",
        ),
        transcript=handler.state.messages,
    )
    handler.send_to_browser = AsyncMock(return_value=True)
    handler._handle_tool_call = AsyncMock()
    return handler


async def _run_response_done(handler, output: list[dict]) -> None:
    await handler._handle_response_done({"response": {"output": output}})
    await handler._cp_await_tail()


async def test_web_leg_cannot_escalate_so_it_says_so_instead_of_promising_a_transfer():
    handler = _make_handler()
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
    handler = _make_handler()
    await _run_response_done(handler, [])
    handler.provider_ws.send.assert_awaited_once()
    sent = orjson.loads(handler.provider_ws.send.await_args.args[0])
    assert sent["type"] == "response.create"
    assert sent["response"]["tool_choice"] == "none"
    assert handler.debt.remedy_attempted is True


CANCELLED_BY_PROVIDER = {
    "response": {
        "status": "cancelled",
        "status_details": {"type": "cancelled", "reason": "turn_detected"},
        "output": [],
    }
}


async def _cancelled_by_provider(handler) -> None:
    await handler._handle_response_done(CANCELLED_BY_PROVIDER)
    await handler._cp_await_tail()


async def test_a_response_the_provider_cancelled_on_its_own_vad_is_re_driven_not_re_prompted():
    handler = _make_handler()
    handler._cp_owe_the_caller()

    await _cancelled_by_provider(handler)

    sent = [orjson.loads(c.args[0]) for c in handler.provider_ws.send.await_args_list]
    assert sent == [{"type": "response.create"}]
    compensations = handler._cp_drain_compensations()
    assert compensations["provider_cancelled_response"] == 1
    assert "dead_turn_reprompt" not in compensations
    assert handler.debt.remedy_attempted is False


async def test_provider_cancellations_are_re_driven_only_a_bounded_number_of_times():
    handler = _make_handler()
    handler._cp_owe_the_caller()

    for _ in range(MAX_CANCELLED_REDRIVES):
        await _cancelled_by_provider(handler)
    await _cancelled_by_provider(handler)

    sent = [orjson.loads(c.args[0]) for c in handler.provider_ws.send.await_args_list]
    assert sent[:MAX_CANCELLED_REDRIVES] == [{"type": "response.create"}] * MAX_CANCELLED_REDRIVES
    assert "instructions" in sent[MAX_CANCELLED_REDRIVES]["response"]
    compensations = handler._cp_drain_compensations()
    assert compensations["provider_cancelled_response"] == MAX_CANCELLED_REDRIVES
    assert compensations["dead_turn_reprompt"] == 1


async def test_the_manual_reply_request_is_spaced_from_the_commit_by_the_measured_default(monkeypatch):
    assert Config.model_fields["MANUAL_REPLY_DELAY_MS"].default == 150
    monkeypatch.setattr(CONFIG, "MANUAL_REPLY_DELAY_MS", 150)
    clock = DrivenClock()
    handler = _make_handler(clock=clock)

    await handler._cp_run_caller_intent(RequestReply(ReplyKindEnum.TURN, False))
    handler.provider_ws.send.assert_not_awaited()
    await asyncio.gather(*handler._caller_side_tasks)

    sent = [orjson.loads(c.args[0]) for c in handler.provider_ws.send.await_args_list]
    assert sent == [{"type": "response.create"}]
    assert clock.time == pytest.approx(0.15)


async def test_a_spaced_reply_request_is_dropped_when_the_caller_turn_moves_on(monkeypatch):
    monkeypatch.setattr(CONFIG, "MANUAL_REPLY_DELAY_MS", 250)
    clock = DrivenClock()
    handler = _make_handler(clock=clock)

    async def caller_speaks_again(seconds: float) -> None:
        handler._cp_caller_turns += 1

    clock.on_wait = caller_speaks_again
    await handler._cp_run_caller_intent(RequestReply(ReplyKindEnum.TURN, False))
    await asyncio.gather(*handler._caller_side_tasks)

    handler.provider_ws.send.assert_not_awaited()
    assert handler._cp_drain_compensations()["reply_request_superseded"] == 1


async def test_a_cancelled_completion_releases_input_without_discarding_new_speech():
    for resumed in (False, True):
        handler = _make_handler()
        handler._cp_owe_the_caller()
        response_id = "resp_01K5ZQ7TKY16KYGXX44CAH61Z7"
        await handler._cp_on_response_created({"type": "response.created", "response": {"id": response_id}})
        assert handler.caller_turn.state is CallerTurnState.AWAITING_REPLY
        if resumed:
            await handler._cp_run_caller_intents(handler.caller_turn.voice_started())

        await handler._handle_response_done({"response": {**CANCELLED_BY_PROVIDER["response"], "id": response_id}})
        await handler._cp_await_tail()

        sent = [orjson.loads(c.args[0]) for c in handler.provider_ws.send.await_args_list]
        assert sent == ([] if resumed else [{"type": "response.create"}])
        assert handler.caller_turn.state is (CallerTurnState.SPEAKING if resumed else CallerTurnState.LISTENING)
        handler.provider_ws.send.reset_mock()
        pcm = b"\x01\x00" * 480
        await handler._cp_caller_turns_frame(pcm, 24000)
        assert handler.provider_ws.send.await_count == 1
        await handler._cp_run_caller_intents(handler.caller_turn.voice_started())
        await handler._cp_caller_turns_frame(pcm, 24000)
        forwarded = b"".join(
            base64.b64decode(row["audio"])
            for row in (orjson.loads(c.args[0]) for c in handler.provider_ws.send.await_args_list)
            if row["type"] == "input_audio_buffer.append"
        )
        assert forwarded == pcm * 2


async def test_a_cancellation_while_the_caller_really_speaks_is_left_to_their_new_turn():
    handler = _make_handler()
    handler._cp_owe_the_caller()
    handler.turn.caller_speaking = True

    await _cancelled_by_provider(handler)

    handler.provider_ws.send.assert_not_awaited()
    assert "provider_cancelled_response" not in handler._cp_drain_compensations()


async def test_a_second_empty_completion_escalates_instead_of_re_prompting():
    handler = _make_handler()
    handler._cp_owe_the_caller()
    handler.debt.remedy_attempted = True
    handler._cp_escalate_unresponsive_session = AsyncMock()

    await _run_response_done(handler, [])

    sent = [orjson.loads(c.args[0])["type"] for c in handler.provider_ws.send.await_args_list]
    assert "response.create" not in sent
    handler._cp_escalate_unresponsive_session.assert_awaited_once()
    assert handler._cp_drain_compensations()["dead_turn_escalated"] == 1
    assert handler.debt.owed_since == 0.0


async def test_a_second_empty_completion_waits_while_a_newer_response_streams():
    handler = _make_handler()
    handler._cp_owe_the_caller()
    handler.debt.remedy_attempted = True
    handler._cp_escalate_unresponsive_session = AsyncMock()

    await handler._handle_response_done({"response": {"output": []}})
    handler.turn.response_in_flight = True
    await handler._cp_await_tail()

    handler._cp_escalate_unresponsive_session.assert_not_awaited()
    handler.provider_ws.send.assert_not_awaited()


async def test_a_second_empty_completion_defers_to_our_own_kb_recovery():
    handler = _make_handler()
    handler._cp_owe_the_caller()
    handler.debt.remedy_attempted = True
    handler._cp_escalate_unresponsive_session = AsyncMock()
    handler._cp_kb_recoveries = Counter({(handler._cp_tool_generation(), handler._cp_caller_turns): 1})

    await _run_response_done(handler, [])

    handler._cp_escalate_unresponsive_session.assert_not_awaited()
    assert "dead_turn_escalated" not in handler._cp_drain_compensations()


async def test_structural_kb_recovery_supersedes_a_generic_quiet_remedy_once():
    handler = _make_handler()
    handler.debt.remedy_attempted = True  # the quiet-response clock raced response.done and blind-reprompted
    handler._cp_caller_turns = 3
    handler._cp_recover_narrated_search = AsyncMock()

    await handler._maybe_recover_dead_turn(
        False,
        False,
        False,
        "сколько стоит",
        TurnVerdictEnum.NARRATED_SEARCH,
        "",
    )
    await handler._maybe_recover_dead_turn(
        False,
        False,
        False,
        "сколько стоит",
        TurnVerdictEnum.NARRATED_SEARCH,
        "",
    )

    handler._cp_recover_narrated_search.assert_awaited_once_with(handler.provider_ws, "сколько стоит")
    assert handler._cp_kb_recovery_key == (handler._cp_tool_generation(), 3)


TRUNCATED_OUTPUT = [{"content": [{"type": "output_audio", "transcript": "У нас три тарифа. Первый — «Росток» за"}]}]


async def test_a_truncated_answer_continues_even_after_an_earlier_remedy():
    handler = _make_handler()
    handler.turn.audio_forwarded = True
    handler.debt.remedy_attempted = True  # a dead-turn reprompt already fired this caller turn

    await _run_response_done(handler, TRUNCATED_OUTPUT)

    handler.provider_ws.send.assert_awaited_once()
    sent = orjson.loads(handler.provider_ws.send.await_args.args[0])
    assert sent["type"] == "response.create"
    assert "оборвался на полуслове" in sent["response"]["instructions"]
    assert handler.debt.truncation_remedied is True


async def test_a_twice_truncated_answer_is_redelivered_off_band():
    handler = _make_handler()
    handler.turn.audio_forwarded = True
    handler.debt.truncation_remedied = True  # the continuation already ran and the retry died too
    handler.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content="сколько это стоит"))
    handler._cp_answer_off_band = AsyncMock(return_value=True)

    await _run_response_done(handler, TRUNCATED_OUTPUT)

    handler._cp_answer_off_band.assert_awaited_once()
    assert handler._cp_answer_off_band.await_args.args[1] == "сколько это стоит"
    assert handler.debt.answered_turn == handler._cp_caller_turns


async def test_redelivery_falls_back_to_restating_complete_sentences():
    handler = _make_handler()
    handler.turn.audio_forwarded = True
    handler.debt.truncation_remedied = True
    handler.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content="сколько это стоит"))
    handler._cp_answer_off_band = AsyncMock(return_value=False)
    handler._cp_play_reengagement = AsyncMock(return_value=True)

    await _run_response_done(handler, TRUNCATED_OUTPUT)

    spoken = handler._cp_play_reengagement.await_args.args[0]
    assert spoken.startswith("Извините, меня прервало")
    assert spoken.endswith("У нас три тарифа.")
    assert "Росток" not in spoken  # the mid-word tail is never read back
    assert handler.debt.answered_turn == handler._cp_caller_turns


async def test_a_late_closing_retry_never_answers_a_turn_twice():
    handler = _make_handler()
    handler.turn.audio_forwarded = True
    handler.debt.truncation_remedied = True
    handler.debt.truncation_redelivered = True  # the off-band redelivery already spoke this turn
    handler._cp_answer_off_band = AsyncMock(return_value=True)
    handler._cp_play_reengagement = AsyncMock(return_value=True)

    await _run_response_done(handler, TRUNCATED_OUTPUT)

    handler._cp_answer_off_band.assert_not_awaited()
    handler._cp_play_reengagement.assert_not_awaited()


async def test_an_empty_done_never_reprompts_while_a_newer_response_streams():
    handler = _make_handler()
    handler._cp_owe_the_caller()

    await handler._handle_response_done({"response": {"output": []}})
    handler.turn.response_in_flight = True  # the real answer's response.created lands before the tail task runs
    await handler._cp_await_tail()

    handler.provider_ws.send.assert_not_awaited()
    assert handler.debt.remedy_attempted is False  # the budget survives for a genuinely dead turn later


async def test_idle_reengage_nudges_within_window_web():
    handler = _make_handler()
    handler._cp_play_reengagement = AsyncMock()

    await handler._maybe_idle_reengage(elapsed_silence=20, silence_timeout=30)  # >= the check-in at timeout-LEAD (20)

    handler._cp_play_reengagement.assert_awaited_once_with(
        IDLE_REENGAGE_LINE,
        HeardSourceEnum.CHECK_IN,
        ResponsePurposeEnum.CONTROL,
    )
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


async def test_a_silence_that_is_ours_to_break_gets_a_filler_not_a_check_in():
    handler = _make_handler()
    handler._cp_play_reengagement = AsyncMock(return_value=True)
    handler._cp_caller_turns = 4
    handler.debt.answered_turn = 3

    await handler._maybe_idle_reengage(elapsed_silence=20, silence_timeout=30)

    handler._cp_play_reengagement.assert_awaited_once()
    assert handler._cp_play_reengagement.await_args.args[0] in TOOL_FILLER_LINES
    assert handler.debt.owed_since


async def test_a_caller_who_went_quiet_after_our_answer_still_gets_the_check_in():
    handler = _make_handler()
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
    handler = _make_handler()
    handler._cp_play_reengagement = AsyncMock(return_value=True)
    handler._cp_speech_in_flight = 1

    assert await handler._cp_play_filler(RECONNECT_BRIDGE_LINE) is False
    handler._cp_play_reengagement.assert_not_awaited()


async def test_a_filler_plays_when_the_line_is_quiet():
    handler = _make_handler()
    handler._cp_play_reengagement = AsyncMock(return_value=True)

    assert await handler._cp_play_filler(RECONNECT_BRIDGE_LINE) is True
    handler._cp_play_reengagement.assert_awaited_once_with(
        RECONNECT_BRIDGE_LINE,
        HeardSourceEnum.FILLER,
        ResponsePurposeEnum.CONTROL,
    )


async def test_a_line_that_must_be_heard_reaches_playback_even_with_speech_in_flight():
    handler = _make_handler()
    handler._cp_synthesize_line = AsyncMock(return_value=SynthesizedSpeech(b"\x00\x00" * 240, ()))
    handler._cp_play_pcm = AsyncMock(return_value=True)
    handler._cp_speech_in_flight = 1

    assert (
        await handler._cp_play_reengagement(PROVIDER_STALLED_LINE, HeardSourceEnum.NOTICE, ResponsePurposeEnum.CONTROL)
        is True
    )
    assert handler._cp_play_pcm.await_args.args[2] == PROVIDER_STALLED_LINE


async def test_web_injected_filler_is_heard_first_and_the_off_band_answer_closes_the_turn(monkeypatch):
    handler = _make_handler()
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    handler.state.turn_latency.mark_speech_stopped(handler.clock.now())

    await handler._cp_play_pcm(
        SynthesizedSpeech(b"\x00\x00" * 240, ()),
        24000,
        TOOL_FILLER_LINES[0],
        None,
        HeardSourceEnum.FILLER,
        None,
    )
    (turn,) = handler.state.turn_latency.turns
    assert turn.first_audio_source is HeardSourceEnum.FILLER
    assert turn.answer_source is None

    await handler._cp_play_pcm(
        SynthesizedSpeech(b"\x00\x00" * 240, ()),
        24000,
        "Стоимость 4500 рублей.",
        None,
        HeardSourceEnum.OFF_BAND_ANSWER,
        None,
    )
    assert turn.answer_source is HeardSourceEnum.OFF_BAND_ANSWER
    assert turn.inference_ms >= turn.first_audio_ms


async def test_web_injected_audio_is_marked(monkeypatch):
    handler = _make_handler()
    monkeypatch.setattr("asyncio.sleep", AsyncMock())  # skip the echo-tail wait

    await handler._cp_play_pcm(
        SynthesizedSpeech(b"\x00\x00" * 240, ()),
        24000,
        IDLE_REENGAGE_LINE,
        None,
        HeardSourceEnum.CHECK_IN,
        None,
    )

    audio = [
        c.args[0]
        for c in handler.send_to_browser.call_args_list
        if isinstance(c.args[0], dict) and c.args[0].get("type") == "audio"
    ]
    # The browser must play injected lines (nudge/goodbye) past a stale barge-in flag → they carry injected=True.
    assert audio and all(m.get("injected") is True for m in audio)


async def test_web_keeps_a_genuine_caller_turn_spoken_over_the_nudge():
    handler = _make_handler()
    handler.state.messages = []
    handler._cp_self_speech = IDLE_REENGAGE_LINE  # our nudge is playing right now
    handler._launch_control_decision = MagicMock()

    await handler._handle_openai_message(
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "transcript": "да, запишите меня на завтра",
        }
    )

    assert [m.content for m in handler.state.messages] == ["да, запишите меня на завтра"]


async def test_web_drops_own_nudge_echo_during_playback():
    handler = _make_handler()
    handler.clock.idle_for(100.0)
    handler.state.messages = []
    handler._idle_reengaged = True
    handler._cp_self_speech = IDLE_REENGAGE_LINE
    handler.send_to_browser = AsyncMock(return_value=True)

    await handler._handle_openai_message({"type": "input_audio_buffer.speech_started"})
    await handler._handle_openai_message(
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "transcript": IDLE_REENGAGE_LINE.rstrip(".").lower(),
        }
    )

    assert handler.clock.elapsed_silence() >= 100.0  # clock not reset → hangup still progresses
    assert handler._idle_reengaged is True  # check-in not re-armed by the echo
    assert handler.state.messages == []  # echo not committed as a caller turn
    assert handler.turn.caller_speaking is False


async def test_two_clips_never_share_the_wire_or_the_echo_guard():
    handler = _make_handler()
    handler.send_to_browser = AsyncMock(return_value=True)
    guard_during_send: list[str | None] = []

    async def record_guard(piece, rate):
        guard_during_send.append(handler._cp_self_speech)
        return True

    handler._cp_send_audio_chunk = record_guard
    rate = 24000
    nudge = bytes(2) * int(rate * 1.0)  # 1 s check-in — the SHORTER clip, so its exit lands mid-goodbye
    goodbye = bytes(2) * int(rate * 3.0)  # 3 s goodbye, decided while the check-in is still playing

    async def preempt():
        await asyncio.sleep(0.05)
        await handler._cp_play_pcm(
            SynthesizedSpeech(goodbye, ()),
            rate,
            IDLE_FAREWELL_LINE,
            None,
            HeardSourceEnum.NOTICE,
            None,
        )

    await asyncio.gather(
        handler._cp_play_pcm(
            SynthesizedSpeech(nudge, ()), rate, IDLE_REENGAGE_LINE, None, HeardSourceEnum.CHECK_IN, None
        ),
        preempt(),
    )

    assert guard_during_send
    assert None not in guard_during_send
    assert guard_during_send[-1] == IDLE_FAREWELL_LINE
    transitions = sum(a != b for a, b in itertools.pairwise(guard_during_send))
    assert transitions <= 1
    assert handler._cp_self_speech is None  # both clips done; the slot is released exactly once


async def test_web_cp_play_pcm_paces_the_clip_and_holds_the_guard():
    clock = DrivenClock()
    handler = _make_handler(clock=clock)
    handler.send_to_browser = AsyncMock(return_value=True)
    flags: list[tuple[float, bool]] = []

    async def record(seconds):
        flags.append((seconds, handler._idle_nudge_in_flight))

    clock.on_wait = record
    rate, seconds = 24000, 2.0
    pcm = bytes(range(256)) * (int(rate * 2 * seconds) // 256)

    await handler._cp_play_pcm(
        SynthesizedSpeech(pcm, ()), rate, IDLE_REENGAGE_LINE, None, HeardSourceEnum.CHECK_IN, None
    )

    sent = [base64.b64decode(c.args[0]["audio"]) for c in handler.send_to_browser.await_args_list]
    assert len(sent) > 1
    assert b"".join(sent) == pcm  # every byte, in order
    assert all(guard for _, guard in flags)  # guard up across every chunk and the tail
    assert flags[-1][0] == pytest.approx(TIMEOUTS.IDLE_ECHO_TAIL)
    assert flags[-2][0] == pytest.approx(TIMEOUTS.INJECTED_PLAYBACK_LEAD)
    assert sum(s for s, _ in flags[:-2]) == pytest.approx(seconds - TIMEOUTS.INJECTED_PLAYBACK_LEAD, abs=0.01)
    assert handler._idle_nudge_in_flight is False


async def test_web_injected_clip_stops_when_the_caller_talks_over_it(monkeypatch):
    handler = _make_handler()
    handler.send_to_browser = AsyncMock(return_value=True)
    rate, seconds = 24000, 60.0
    pcm = b"\x00\x00" * int(rate * seconds)

    async def abort_after_two_chunks(seconds_):
        if handler.send_to_browser.await_count == 2:
            handler._cp_on_caller_turn()  # the caller starts talking two chunks in

    monkeypatch.setattr("asyncio.sleep", abort_after_two_chunks)

    await handler._cp_play_pcm(
        SynthesizedSpeech(pcm, ()),
        rate,
        "длинный ответ из базы знаний",
        None,
        HeardSourceEnum.OFF_BAND_ANSWER,
        None,
    )

    full_clip_chunks = seconds / TIMEOUTS.INJECTED_CHUNK_SECONDS
    assert handler.send_to_browser.await_count < full_clip_chunks / 10
    assert handler._cp_self_speech_aborted is True
    assert handler._cp_elapsed_silence() >= 0  # clock no longer credits audio we never played


async def test_web_injected_clip_stops_when_the_call_finalizes(monkeypatch):
    handler = _make_handler()
    handler.send_to_browser = AsyncMock(return_value=True)
    rate = 24000
    pcm = b"\x00\x00" * int(rate * 60.0)

    async def finalize_after_two_chunks(seconds_):
        if handler.send_to_browser.await_count == 2:
            handler.state.finalized = True

    monkeypatch.setattr("asyncio.sleep", finalize_after_two_chunks)
    await handler._cp_play_pcm(
        SynthesizedSpeech(pcm, ()),
        rate,
        "длинный ответ из базы знаний",
        None,
        HeardSourceEnum.OFF_BAND_ANSWER,
        None,
    )

    assert handler.send_to_browser.await_count < 10


async def test_web_injected_clip_stops_once_the_leg_is_hanging_up(monkeypatch):
    handler = _make_handler()
    handler.send_to_browser = AsyncMock(return_value=True)
    rate = 24000
    pcm = b"\x00\x00" * int(rate * 60.0)

    async def end_after_two_chunks(seconds_):
        if handler.send_to_browser.await_count == 2:
            handler.state.ending = True  # what _cp_ending reads on this leg

    monkeypatch.setattr("asyncio.sleep", end_after_two_chunks)
    await handler._cp_play_pcm(
        SynthesizedSpeech(pcm, ()),
        rate,
        "длинный ответ из базы знаний",
        None,
        HeardSourceEnum.OFF_BAND_ANSWER,
        None,
    )

    assert handler._cp_ending is True
    assert handler.send_to_browser.await_count < 10


async def test_web_a_real_caller_transcript_aborts_the_clip(monkeypatch):
    handler = _make_handler()
    handler.send_to_browser = AsyncMock(return_value=True)
    handler.state.messages = []
    handler._launch_control_decision = MagicMock()
    rate = 24000
    pcm = b"\x00\x00" * int(rate * 60.0)

    async def caller_speaks_after_two_chunks(seconds_):
        if handler.send_to_browser.await_count == 2:
            await handler._handle_openai_message(
                {
                    "type": "conversation.item.input_audio_transcription.completed",
                    "transcript": "стоп, а сколько стоит маникюр",
                }
            )

    monkeypatch.setattr("asyncio.sleep", caller_speaks_after_two_chunks)
    await handler._cp_play_pcm(
        SynthesizedSpeech(pcm, ()), rate, IDLE_REENGAGE_LINE, None, HeardSourceEnum.CHECK_IN, None
    )

    assert handler._cp_self_speech_aborted is True
    assert handler.send_to_browser.await_count < 10
    assert [msg.content for msg in handler.state.messages] == ["стоп, а сколько стоит маникюр"]


async def test_web_our_own_echo_does_not_abort_the_clip(monkeypatch):
    handler = _make_handler()
    handler.send_to_browser = AsyncMock(return_value=True)
    handler.state.messages = []
    rate = 24000
    pcm = b"\x00\x00" * int(rate * 4.0)

    async def echo_after_two_chunks(seconds_):
        if handler.send_to_browser.await_count == 2:
            await handler._handle_openai_message(
                {
                    "type": "conversation.item.input_audio_transcription.completed",
                    "transcript": IDLE_REENGAGE_LINE.split("?")[0],  # a prefix of what we are saying
                }
            )

    monkeypatch.setattr("asyncio.sleep", echo_after_two_chunks)
    await handler._cp_play_pcm(
        SynthesizedSpeech(pcm, ()), rate, IDLE_REENGAGE_LINE, None, HeardSourceEnum.CHECK_IN, None
    )

    assert handler._cp_self_speech_aborted is False
    assert handler.state.messages == []  # and the echo was not committed as a caller turn


async def test_a_caller_who_speaks_during_synthesis_is_not_talked_over(monkeypatch):
    handler = _make_handler()
    handler.send_to_browser = AsyncMock(return_value=True)
    handler._cp_commit_assistant_turn = AsyncMock()

    async def slow_synth(text, voice, amplua, sample_rate=None):
        handler._cp_on_caller_turn()  # the caller starts talking while SpeechKit is still working
        return SynthesizedSpeech(b"\x00\x00" * 24000, ())

    monkeypatch.setattr("src.handlers.call_helpers.control_plane.synthesize_timed_line", slow_synth)
    handler.assistant_config = SimpleNamespace(
        teammates=[],
        voice=YandexVoiceEnum.MARINA,
        amplua=YandexAmpluaEnum.NEUTRAL,
    )

    spoke = await handler._cp_play_reengagement(
        IDLE_REENGAGE_LINE,
        HeardSourceEnum.CHECK_IN,
        ResponsePurposeEnum.CONTROL,
    )

    assert spoke is False
    handler.send_to_browser.assert_not_awaited()  # not a single chunk went out over the caller
    handler._cp_commit_assistant_turn.assert_not_awaited()  # and no phantom line they never heard


async def test_web_silence_countdown_starts_when_the_assistant_stops_speaking(monkeypatch):
    handler = _make_handler()
    handler._cp_play_reengagement = AsyncMock()
    handler._force_end = AsyncMock()
    clock = [0.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])

    handler.clock.hold_audible_until(90.0)

    steps = iter([30.0, 60.0, 90.0, 95.0])  # the last tick is 5s AFTER playback ended — well inside the window

    async def fake_sleep(_seconds):
        clock[0] = next(steps, clock[0] + 100)
        if clock[0] > 95.0:
            handler.state.finalized = True  # stop the loop once the scenario is exhausted

    monkeypatch.setattr("asyncio.sleep", fake_sleep)

    await handler._silence_monitor_loop()
    handler._force_end.assert_not_awaited()
    assert IDLE_FAREWELL_LINE not in [c.args[0] for c in handler._cp_play_reengagement.await_args_list]


async def test_web_silence_monitor_nudges_then_ends_if_unanswered(monkeypatch):
    handler = _make_handler()
    handler.assistant_config = SimpleNamespace(teammates=[], voice="marina")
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
        call(IDLE_REENGAGE_LINE, HeardSourceEnum.CHECK_IN, ResponsePurposeEnum.CONTROL),
        call(IDLE_FAREWELL_LINE, HeardSourceEnum.NOTICE, ResponsePurposeEnum.CONTROL),
    ]
    handler._force_end.assert_awaited_once_with("silence_timeout")


async def test_narrated_file_search_only_turn_is_dead_and_recovers():
    handler = _make_handler()
    handler.tools = ToolClassification(frozenset({"file_search"}), frozenset(), frozenset())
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
    handler = _make_handler()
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
    handler.tools = ToolClassification(frozenset({"file_search"}), frozenset(), frozenset())
    await handler._handle_openai_message(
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
    handler.provider_ws.send.assert_awaited_once()  # dead-turn recovery still fires for the real answer


async def test_narrated_query_tag_under_invented_name_is_dead_turn():
    handler = _make_handler()
    handler.tools = ToolClassification(frozenset({"file_search"}), frozenset(), frozenset())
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
    handler._cp_enable_caller_vad = AsyncMock()
    await _run_response_done(handler, [])

    sent = [orjson.loads(c.args[0]) for c in handler.provider_ws.send.await_args_list]
    assert not any(message["type"] == "response.create" for message in sent)
    assert [message["item"] for message in sent if message["type"] == "conversation.item.create"] == [
        {
            "type": "message",
            "role": "user",
            "content": [{"type": "input_text", "text": f"{WHISPER_PREFIX} {NO_REGREET_WHISPER}"}],
        }
    ]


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
        return_value=ControlOutcome(
            action=ControlAction.ROUTE,
            target=SimpleNamespace(name="Продажи"),
            usage=None,
        )
    )
    handler._apply_control_decision = AsyncMock()  # stand in for the real swap + post-swap response.create
    await _run_response_done(handler, [])  # silent hand-off turn
    handler._apply_control_decision.assert_awaited_once()
    handler.provider_ws.send.assert_not_awaited()  # no colliding recovery re-prompt
    assert handler.debt.remedy_attempted is False


async def test_text_leak_gates_audio():
    handler = _make_handler()
    for delta in ["Соединяю вас", " со специалистом.", "\n\n", '{"name":', ' "end_call"}']:
        await handler._handle_openai_message({"type": "response.output_text.delta", "delta": delta})
    assert handler.turn.leak_guard.suppress_audio is True

    await handler._handle_openai_message({"type": "response.audio.delta", "delta": "AAAAAA=="})
    handler.send_to_browser.assert_not_called()  # leaked-turn audio must never reach the browser


async def test_clean_text_does_not_gate_audio():
    handler = _make_handler()
    await handler._handle_openai_message({"type": "response.output_text.delta", "delta": "Здравствуйте! Чем помочь?"})
    assert handler.turn.leak_guard.suppress_audio is False

    await handler._handle_openai_message({"type": "response.audio.delta", "delta": "AAAAAA=="})
    handler.send_to_browser.assert_called_once_with({"type": "audio", "audio": "AAAAAA==", "item_id": None})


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
    handler.send_to_browser.assert_awaited_with({"type": "audio", "audio": _AUDIO_CHUNK, "item_id": "resp_1"})

    # Caller barges in: must truncate the active item on the provider (Yandex ignores response.cancel).
    await handler._handle_openai_message({"type": "input_audio_buffer.speech_started"})
    sent = [orjson.loads(c.args[0]) for c in handler.provider_ws.send.call_args_list]
    truncate = next((m for m in sent if m.get("type") == "conversation.item.truncate"), None)
    assert truncate is not None
    assert truncate["item_id"] == "resp_1"

    # Audio that keeps arriving while the caller speaks must NOT be forwarded — don't talk over them.
    handler.send_to_browser.reset_mock()
    await handler._handle_openai_message(
        {
            "type": "response.output_audio.delta",
            "delta": _AUDIO_CHUNK,
            "item_id": "resp_1",
        }
    )
    audio_after = [c for c in handler.send_to_browser.call_args_list if c.args[0].get("type") == "audio"]
    assert audio_after == []


async def test_barge_in_discards_interrupted_response_until_next(monkeypatch):
    handler = _make_handler()
    handler.provider_ws = AsyncMock()

    # Assistant mid-response (item_1) → audio flows.
    await handler._handle_openai_message({"type": "response.created", "response": {"id": "resp_1"}})
    await handler._handle_openai_message(
        {
            "type": "response.output_audio.delta",
            "delta": _AUDIO_CHUNK,
            "item_id": "item_1",
            "response_id": "resp_1",
        }
    )
    # Caller barges in, then stops talking.
    await handler._handle_openai_message({"type": "input_audio_buffer.speech_started"})
    await handler._handle_openai_message({"type": "input_audio_buffer.speech_stopped"})

    handler.send_to_browser.reset_mock()
    # item_1 KEEPS streaming after the caller stopped (Yandex ignores truncate) — must stay dropped.
    await handler._handle_openai_message(
        {
            "type": "response.output_audio.delta",
            "delta": _AUDIO_CHUNK,
            "item_id": "item_1",
            "response_id": "resp_1",
        }
    )
    assert not any(c.args[0].get("type") == "audio" for c in handler.send_to_browser.call_args_list)
    # A genuinely NEW response (item_2) → forwarding resumes.
    await handler._handle_openai_message({"type": "response.created", "response": {"id": "resp_2"}})
    await handler._handle_openai_message(
        {
            "type": "response.output_audio.delta",
            "delta": _AUDIO_CHUNK,
            "item_id": "item_2",
            "response_id": "resp_2",
        }
    )
    assert any(c.args[0].get("audio") == _AUDIO_CHUNK for c in handler.send_to_browser.call_args_list if c.args)


async def test_new_response_recovers_stuck_caller_speaking():
    handler = _make_handler(_cp_provider_vad_forced=True)
    handler.provider_ws = AsyncMock()
    assert not handler._cp_owns_caller_turns

    await handler._handle_openai_message({"type": "response.created", "response": {"id": "resp_A"}})
    await handler._handle_openai_message(
        {
            "type": "response.output_audio.delta",
            "delta": _AUDIO_CHUNK,
            "item_id": "A",
            "response_id": "resp_A",
        }
    )
    await handler._handle_openai_message({"type": "input_audio_buffer.speech_started"})  # no speech_stopped follows
    assert handler.turn.caller_speaking is True

    handler.send_to_browser.reset_mock()
    await handler._handle_openai_message({"type": "response.created", "response": {"id": "resp_B"}})
    await handler._handle_openai_message(
        {
            "type": "response.output_audio.delta",
            "delta": _AUDIO_CHUNK,
            "item_id": "B",
            "response_id": "resp_B",
        }
    )
    assert handler.turn.caller_speaking is False  # new response cleared the stuck flag
    assert any(c.args[0].get("audio") == _AUDIO_CHUNK for c in handler.send_to_browser.call_args_list if c.args)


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
            {
                "type": "response.output_audio.delta",
                "delta": big_chunk,
                "item_id": "resp_1",
            }
        )

    now[0] = 100.5  # 500 ms of wall-clock playback elapsed before the barge-in
    await handler._handle_openai_message({"type": "input_audio_buffer.speech_started"})

    sent = [orjson.loads(c.args[0]) for c in handler.provider_ws.send.call_args_list]
    truncate = next(m for m in sent if m.get("type") == "conversation.item.truncate")
    assert truncate["audio_end_ms"] == 500  # what was HEARD (~500 ms), not the ~5000 ms queued ahead


async def test_idle_silence_timeout_ends_session(monkeypatch):
    handler = _make_handler()
    handler.assistant_config = SimpleNamespace(teammates=[], voice="marina")

    clock = [0.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])

    async def fake_sleep(_seconds):
        clock[0] += 100  # jump well past the 10s timeout on the first silence check

    monkeypatch.setattr("asyncio.sleep", fake_sleep)

    await handler._silence_monitor_loop()

    assert handler.state.finalized is True
    ended = [c.args[0] for c in handler.send_to_browser.call_args_list if c.args[0].get("type") == "call_ended"]
    assert [m["reason"] for m in ended] == ["silence_timeout"]
    assert "compensations" in ended[0]  # the odometer rides every call_ended so no session's counts are write-only


async def test_silence_monitor_spares_a_caller_still_HEARING_the_answer(monkeypatch):
    handler = _make_handler()
    handler.assistant_config = SimpleNamespace(teammates=[], voice="marina")
    handler._cp_play_reengagement = AsyncMock()
    clock = [0.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])

    for _ in range(3600):  # 3600 × 10 ms = 36 s of PCM16 @ 24 kHz, all sent at t=0
        await handler._handle_openai_message(
            {
                "type": "response.output_audio.delta",
                "item_id": "A",
                "delta": _AUDIO_CHUNK,
            }
        )
    assert handler.turn.remaining_playback_ms(BROWSER_BYTES_PER_MS) == pytest.approx(36_000, abs=100)

    async def fake_sleep(_seconds):
        clock[0] += 5.0  # by t=20 the check-in is due and by t=30 the hangup is — both while audio is still playing
        if clock[0] >= 35.0:
            handler.state.finalized = True  # stop before playback genuinely drains at t=36

    monkeypatch.setattr("asyncio.sleep", fake_sleep)

    await handler._silence_monitor_loop()

    assert not any(c.args[0].get("type") == "call_ended" for c in handler.send_to_browser.call_args_list)
    handler._cp_play_reengagement.assert_not_awaited()  # and no check-in talked over the answer


async def test_barge_in_releases_the_claimed_playback_so_the_ladder_restarts(monkeypatch):
    handler = _make_handler()
    clock = [0.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])
    handler.clock = ConversationClock()  # rebuilt under the patched source, so t=0 is a real baseline

    for _ in range(3600):  # 36 s of audio, streamed instantly at t=0
        await handler._handle_openai_message(
            {"type": "response.output_audio.delta", "item_id": "A", "delta": _AUDIO_CHUNK}
        )
    clock[0] = 2.0
    assert handler.clock.elapsed_silence() == pytest.approx(-34.0)  # still "audible" until t=36

    await handler._handle_openai_message({"type": "input_audio_buffer.speech_started"})

    clock[0] = 25.0
    assert handler.clock.elapsed_silence() == pytest.approx(23.0)  # counted from the barge, not from t=36


async def test_model_audio_during_a_nudge_still_holds_the_clock(monkeypatch):
    handler = _make_handler()
    handler._cp_self_speech = IDLE_REENGAGE_LINE  # what _idle_nudge_in_flight is derived from
    clock = [0.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])
    handler.clock = ConversationClock()  # rebuilt under the patched source, so t=0 is a real baseline

    for _ in range(500):  # 5 s of model audio arriving while our nudge is playing
        await handler._handle_openai_message(
            {"type": "response.output_audio.delta", "item_id": "A", "delta": _AUDIO_CHUNK}
        )

    assert handler.send_to_browser.await_count == 500  # the caller really is being sent this audio
    clock[0] = 1.0
    assert handler.clock.elapsed_silence() == pytest.approx(-4.0)  # ...so the line reads audible until t=5


async def test_silence_monitor_spares_speaking_caller(monkeypatch):
    handler = _make_handler()
    handler.assistant_config = SimpleNamespace(teammates=[], voice="marina")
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
    assert not any(
        sent.args[0].get("type") in {"transcript", "audio"} for sent in handler.send_to_browser.call_args_list
    )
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
    handler.clock.idle_for(600.0)

    await handler._handle_openai_message({"type": "response.audio.delta", "delta": _AUDIO_CHUNK})

    assert handler.clock.elapsed_silence() < 1.0


async def test_suppressed_audio_does_not_refresh_silence_activity():
    handler = _make_handler()
    handler.clock.idle_for(600.0)
    handler.turn.discarded_item_id = "item_1"  # a prior barge-in marked this response for dropping

    await handler._handle_openai_message({"type": "response.audio.delta", "delta": _AUDIO_CHUNK, "item_id": "item_1"})

    assert handler.clock.elapsed_silence() >= 600.0  # untouched by audio the caller never hears


async def test_max_duration_ends_session(monkeypatch):
    handler = _make_handler()
    monkeypatch.setattr("asyncio.sleep", AsyncMock())  # don't actually wait out the cap

    await handler._max_duration_loop(300)

    assert handler.state.finalized is True
    ended = [c.args[0] for c in handler.send_to_browser.call_args_list if c.args[0].get("type") == "call_ended"]
    assert [m["reason"] for m in ended] == ["max_duration"]
    assert "compensations" in ended[0]  # the odometer rides every call_ended so no session's counts are write-only


async def test_response_done_handles_function_call_with_null_content():
    handler = _make_handler()
    response_id = str(uuid4())
    await handler._cp_dispatch_provider_event(
        orjson.dumps({"type": "response.created", "response": {"id": response_id}}).decode()
    )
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
    await handler._handle_response_done(response)  # must not raise
    await handler._cp_await_tail()
    await handler.tool_runner.drain()  # tool calls now run off the receive loop
    handler._handle_tool_call.assert_awaited_once()


async def test_supervisor_debounce_cancels_in_flight_decision(monkeypatch):
    handler = _make_handler()

    async def _slow(_messages, announced_handoff):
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
    handler = make_web_handler()
    handler.assistant_config = SimpleNamespace(workspace_id=test_user.workspace_id)
    handler.state = WebCallState(session_id="sess-test")
    handler.state.tokens.update_from_openai(_YANDEX_FIRST_TURN, cached_inclusive=False)
    handler.state.tokens.add_output_audio(44100 * 2 * 5, 44100)  # 5s out

    expected_rub = price_usage(_YANDEX_MODEL, handler.state.tokens.to_units())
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
    assert event.amount_minor == round(expected_rub * 100)
    assert event.detail["usage"]["input_text_token"] == 1185


async def test_web_transcription_collapses_growing_prefix():
    handler = _make_handler()
    handler._launch_control_decision = MagicMock()
    for t in ["привет", "привет я не знаю", "привет я не знаю о чём ты можешь помочь"]:
        await handler._handle_openai_message(
            {"type": "conversation.item.input_audio_transcription.completed", "transcript": t, "item_id": "item_prefix"}
        )
    caller = [m for m in handler.state.messages if m.speaker == SpeakerEnum.CALLER]
    assert len(caller) == 1
    assert caller[0].content == "привет я не знаю о чём ты можешь помочь"


async def test_web_transcript_event_carries_the_placement_decision():
    handler = _make_handler()
    handler._launch_control_decision = MagicMock()
    for t in ["привет", "привет я не знаю", "спасибо, всё"]:
        await handler._handle_openai_message(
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
    handler = _make_handler()
    handler._launch_control_decision = MagicMock()
    for t in ["привет", "привет я не знаю", "спасибо, всё"]:  # the last is a new utterance, not a prefix
        await handler._handle_openai_message(
            {
                "type": "conversation.item.input_audio_transcription.completed",
                "transcript": t,
                "item_id": "item_greeting" if t != "спасибо, всё" else "item_farewell",
            }
        )
    caller = [m.content for m in handler.state.messages if m.speaker == SpeakerEnum.CALLER]
    assert caller == ["привет я не знаю", "спасибо, всё"]


async def test_web_transcription_dedups_exact_duplicate():
    handler = _make_handler()
    handler._launch_control_decision = MagicMock()
    for _ in range(2):
        await handler._handle_openai_message(
            {
                "type": "conversation.item.input_audio_transcription.completed",
                "transcript": "хочу записаться",
                "item_id": "item_request",
            }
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
            {
                "type": "response.output_audio.delta",
                "delta": _AUDIO_CHUNK,
                "item_id": "A",
            }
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


def _empty_text_error() -> dict:
    return {"message": "INVALID_ARGUMENT: Empty text", "type": "server_error", "code": None}


async def test_first_empty_text_reprompts_not_reconnect():
    handler = _make_handler()
    handler._maybe_recover_dead_turn = AsyncMock()

    handled = await handler._recover_if_recoverable_error(_empty_text_error())

    assert handled is True  # absorbed, call continues
    assert handler.debt.empty_text_streak == 1
    assert handler._reconnect_requested is False
    handler._maybe_recover_dead_turn.assert_awaited_once()  # a single in-session re-prompt is still tried first


async def test_a_session_that_answers_again_earns_back_its_reconnect_budget():
    handler = _make_handler()
    handler.debt.reconnects = LIMITS.MAX_CONSECUTIVE_RECONNECTS
    delta = base64.b64encode(b"\x00" * 960).decode()
    await handler._handle_openai_message({"type": "response.output_audio.delta", "item_id": "A", "delta": delta})

    await _run_response_done(handler, [{"type": "message", "content": [{"type": "audio", "transcript": "Готово."}]}])

    assert handler.debt.reconnects == 0


async def test_a_narrated_search_turn_does_not_earn_back_the_reconnect_budget():
    handler = _make_handler()
    handler.debt.reconnects = LIMITS.MAX_CONSECUTIVE_RECONNECTS
    handler.turn.leak_guard.file_search_narrated = True

    await _run_response_done(handler, [])

    assert handler.debt.reconnects == LIMITS.MAX_CONSECUTIVE_RECONNECTS


async def test_stuck_empty_text_ends_once_the_reconnect_budget_is_spent():
    handler = _make_handler()
    handler.debt.reconnects = LIMITS.MAX_CONSECUTIVE_RECONNECTS  # the budget, not a leg that "cannot reconnect" —
    handler._maybe_recover_dead_turn = AsyncMock()

    await handler._recover_if_recoverable_error(_empty_text_error())  # streak 1 → re-prompt
    handled = await handler._recover_if_recoverable_error(_empty_text_error())  # streak 2 → escalate

    assert handler.debt.empty_text_streak == 2
    assert handler._reconnect_requested is False
    assert handled is False  # → error handler ends the call


async def test_stuck_empty_text_requests_reconnect_when_leg_can(monkeypatch):
    handler = _make_handler()
    handler._maybe_recover_dead_turn = AsyncMock()

    await handler._recover_if_recoverable_error(_empty_text_error())  # streak 1 → re-prompt
    handled = await handler._recover_if_recoverable_error(_empty_text_error())  # streak 2 → reconnect

    assert handled is True
    assert handler._reconnect_requested is True


async def test_reconnect_capped_then_ends(monkeypatch):
    handler = _make_handler()
    handler._maybe_recover_dead_turn = AsyncMock()
    handler.debt.reconnects = LIMITS.MAX_CONSECUTIVE_RECONNECTS  # cap already spent

    await handler._recover_if_recoverable_error(_empty_text_error())
    handled = await handler._recover_if_recoverable_error(_empty_text_error())

    assert handler._reconnect_requested is False
    assert handled is False  # cap exhausted → ends instead of another reconnect


async def test_produced_turn_resets_empty_text_streak():
    handler = _make_handler()
    handler._maybe_recover_dead_turn = AsyncMock()
    handler._resolve_pending_control = AsyncMock(return_value=None)

    await handler._recover_if_recoverable_error(_empty_text_error())
    assert handler.debt.empty_text_streak == 1

    await handler._cp_apply_control_tail(
        is_greeting=False,
        produced=True,
        kb_query=None,
        verdict=TurnVerdictEnum.COMPLETE,
        response_text="",
        origin=None,
    )
    assert handler.debt.empty_text_streak == 0  # the session answered → streak cleared


def test_reconnect_summary_preserves_context_and_pending_turn():
    handler = _make_handler()
    handler.state.messages = [
        MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Здравствуйте!"),
        MessageInput(speaker=SpeakerEnum.CALLER, content="привет"),
        MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Чем могу помочь?"),
        MessageInput(speaker=SpeakerEnum.CALLER, content="расскажи о сервисе"),
    ]

    summary = handler._build_reconnect_summary()
    assert "Ассистент: Чем могу помочь?" in summary
    assert "Клиент: расскажи о сервисе" in summary

    assert handler._cp_pending_caller_text() == "расскажи о сервисе"  # the unanswered turn to re-drive


def test_pending_caller_none_when_assistant_answered_last():
    handler = _make_handler()
    handler.state.messages = [
        MessageInput(speaker=SpeakerEnum.CALLER, content="привет"),
        MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Здравствуйте!"),
    ]
    handler._cp_mark_turn_answered(handler._cp_caller_turns)
    assert handler._cp_pending_caller_text() is None


async def test_a_reconnect_bridge_is_not_stacked_on_a_line_already_in_flight(monkeypatch):
    handler = _make_handler()
    handler.assistant_config = SimpleNamespace(teammates=[], voice="marina")
    handler.system_message = "BASE PROMPT"
    handler.state.messages = [
        MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Здравствуйте!"),
        MessageInput(speaker=SpeakerEnum.CALLER, content="расскажи о сервисе"),
    ]
    handler._cp_play_reengagement = AsyncMock()
    handler._cp_push_session_update = AsyncMock()
    new_ws = AsyncMock()
    new_ws.state.name = "OPEN"
    monkeypatch.setattr("src.handlers.call_helpers.control_plane.connect_realtime_ws", AsyncMock(return_value=new_ws))
    handler._cp_speech_in_flight = 1

    await handler._cp_reconnect_session()

    handler._cp_play_reengagement.assert_not_awaited()
    assert handler.provider_ws is new_ws


async def test_a_denial_replacement_that_loses_the_turn_still_records_the_interrupted_history(caplog):
    handler = _make_handler()
    history = MessageBuilder.assistant_message("К сожалению, у меня нет такой информации")
    origin = ResponseOrigin(
        handler._cp_tool_generation(),
        handler._cp_caller_turns,
        handler._cp_tools,
        ResponsePurposeEnum.ANSWER,
        history=history,
    )
    handler._cp_response_origins = {"resp_denial": origin}
    handler._cp_active_response_id = "resp_denial"
    handler.turn.denial_suppressed = True
    handler._cp_record_response_history = AsyncMock()

    async def replaced(text: str) -> bool:
        handler._cp_caller_turns += 1
        return True

    handler._cp_replace_suppressed_denial = AsyncMock(side_effect=replaced)
    with caplog.at_level(logging.ERROR, logger="src.handlers.call_helpers.control_plane"):
        await handler._handle_response_done(
            {
                "type": "response.done",
                "response": {
                    "id": "resp_denial",
                    "status": "completed",
                    "output": [
                        {"type": "message", "content": [{"type": "output_audio", "transcript": history.content}]}
                    ],
                },
            }
        )
        await handler._cp_await_tail()

    assert "error handling response.done" not in caplog.text
    recorded = handler._cp_record_response_history.await_args
    assert recorded.args[0].content == history.content
    assert recorded.args[1] is origin


async def test_web_reconnect_resumes_without_regreeting(monkeypatch):
    handler = _make_handler()
    handler.assistant_config = SimpleNamespace(teammates=[], voice="marina")
    handler.system_message = "BASE PROMPT"
    handler.state.messages = [
        MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Здравствуйте!"),
        MessageInput(speaker=SpeakerEnum.CALLER, content="расскажи о сервисе"),  # unanswered → must be re-driven
    ]
    handler.state.waiting_for_initial_greeting = True  # must be cleared (no re-greeting)
    handler._cp_play_reengagement = AsyncMock()
    handler._cp_push_session_update = AsyncMock()
    old_ws = handler.provider_ws
    new_ws = AsyncMock()
    new_ws.state.name = "OPEN"
    monkeypatch.setattr("src.handlers.call_helpers.control_plane.connect_realtime_ws", AsyncMock(return_value=new_ws))

    await handler._cp_reconnect_session()

    handler._cp_play_reengagement.assert_awaited_once_with(
        RECONNECT_BRIDGE_LINE, HeardSourceEnum.FILLER, ResponsePurposeEnum.CONTROL
    )  # gap bridged
    assert (
        handler.debt.reconnects == 1 and handler._reconnect_requested is False and handler.debt.empty_text_streak == 0
    )
    old_ws.close.assert_awaited_once()  # dead socket closed
    assert handler.provider_ws is new_ws  # fresh socket adopted
    assert handler.state.waiting_for_initial_greeting is False  # greeting suppressed

    assert handler._cp_push_session_update.await_args.args[2] == "BASE PROMPT"

    assert handler._cp_push_session_update.await_args.args[0] is new_ws  # config pushed to the NEW socket
    sent = [orjson.loads(c.args[0]) for c in new_ws.send.await_args_list]
    history = next(c["item"]["content"][0]["text"] for c in sent if c["type"] == "conversation.item.create")
    assert "НЕ здоровайся заново" in history and "Клиент: расскажи о сервисе" in history
    types = [c["type"] for c in sent]
    assert "conversation.item.create" in types and "response.create" in types  # pending turn re-driven


async def test_web_reconnect_skips_redrive_when_assistant_answered_last(monkeypatch):
    handler = _make_handler()
    handler.assistant_config = SimpleNamespace(teammates=[], voice="marina")
    handler.system_message = "BASE"
    handler.state.messages = [MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Здравствуйте!")]  # nothing pending
    handler._cp_mark_turn_answered(handler._cp_caller_turns)
    handler._cp_play_reengagement = AsyncMock()
    handler._cp_push_session_update = AsyncMock()
    new_ws = AsyncMock()
    new_ws.state.name = "OPEN"
    monkeypatch.setattr("src.handlers.call_helpers.control_plane.connect_realtime_ws", AsyncMock(return_value=new_ws))

    await handler._cp_reconnect_session()

    assert handler._cp_push_session_update.await_args.args[0] is new_ws  # config pushed to the NEW socket
    types = [orjson.loads(c.args[0])["type"] for c in new_ws.send.await_args_list]
    assert "conversation.item.create" in types
    assert "response.create" not in types


async def test_web_reconnect_asks_again_when_the_session_never_answered_and_nobody_spoke(monkeypatch):
    handler = _make_handler()
    handler.assistant_config = SimpleNamespace(teammates=[], voice="marina")
    handler.system_message = "BASE"
    handler.state.messages = []
    handler._cp_play_reengagement = AsyncMock()
    handler._cp_push_session_update = AsyncMock()
    new_ws = AsyncMock()
    new_ws.state.name = "OPEN"
    monkeypatch.setattr("src.handlers.call_helpers.control_plane.connect_realtime_ws", AsyncMock(return_value=new_ws))

    await handler._cp_reconnect_session()

    types = [orjson.loads(c.args[0])["type"] for c in new_ws.send.await_args_list]
    assert "response.create" in types
    assert handler.debt.owed_since > 0


async def test_web_reconnect_redrives_pending_despite_persisted_bridge_line(monkeypatch):
    handler = _make_handler(clock=DrivenClock())
    handler.assistant_config.voice = YandexVoiceEnum.LERA
    handler.system_message = "BASE PROMPT"
    handler.state.messages = [
        MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Здравствуйте!"),
        MessageInput(speaker=SpeakerEnum.CALLER, content="расскажи о сервисе"),  # MUST be re-driven, not the bridge
    ]
    handler.state.waiting_for_initial_greeting = True
    handler._cp_push_session_update = AsyncMock()
    handler._cp_send_audio_chunk = AsyncMock(return_value=True)
    monkeypatch.setattr(
        "src.handlers.call_helpers.control_plane.synthesize_timed_line",
        AsyncMock(return_value=SynthesizedSpeech(b"\x00\x00", ())),
    )
    new_ws = AsyncMock()
    new_ws.state.name = "OPEN"
    handler._cp_push_session_update = AsyncMock()
    monkeypatch.setattr("src.handlers.call_helpers.control_plane.connect_realtime_ws", AsyncMock(return_value=new_ws))
    costs = AsyncMock()
    monkeypatch.setattr("src.handlers.call_helpers.control_plane.CostService.record_cost", costs)

    await handler._cp_reconnect_session()
    await handler._cp_drain_history()
    await handler._cp_drain_costs()
    costs.assert_awaited_once()
    handler._cp_send_audio_chunk.assert_awaited_once_with(b"\x00\x00", handler._cp_audio_rate)

    assert any(m.content == RECONNECT_BRIDGE_LINE for m in handler.state.messages)  # the buggy path was truly exercised
    driven = [orjson.loads(c.args[0]) for c in new_ws.send.await_args_list]
    item = next(m for m in driven if m["type"] == "conversation.item.create")
    assert "расскажи о сервисе" in item["item"]["content"][0]["text"]  # the caller turn, not the bridge line
    assert any(m["type"] == "response.create" for m in driven)  # and the model was asked to answer it


async def test_web_reconnect_ends_gracefully_if_config_send_fails(monkeypatch):
    handler = _make_handler()
    handler.assistant_config = SimpleNamespace(teammates=[], voice="marina")
    handler.system_message = "BASE"
    handler.state.messages = []
    handler._cp_play_reengagement = AsyncMock()
    handler._cp_send_reconnect_config = AsyncMock(side_effect=RuntimeError("socket died on config"))
    handler._cp_push_session_update = AsyncMock()
    monkeypatch.setattr(
        "src.handlers.call_helpers.control_plane.connect_realtime_ws",
        AsyncMock(return_value=_open_ws()),
    )

    await handler._cp_reconnect_session()  # must NOT raise

    assert handler.state.finalized is True  # post-reopen failure routed to graceful end
    assert handler.provider_ws is None  # never published → audio can't flow to a broken session


async def test_web_reconnect_drops_stale_control_state(monkeypatch):
    handler = _make_handler()
    handler.assistant_config = SimpleNamespace(teammates=[], voice="marina")
    handler.system_message = "BASE"
    handler.state.messages = []
    handler._cp_play_reengagement = AsyncMock()
    handler._cp_push_session_update = AsyncMock()
    handler._pending_post_swap_reply = True
    handler._routed_this_utterance = True
    cancelled = asyncio.Event()

    async def _stale():
        try:
            await asyncio.Event().wait()  # blocks until cancelled → proves the in-flight decision was killed
        except asyncio.CancelledError:
            cancelled.set()
            raise

    handler._control_task = asyncio.ensure_future(_stale())
    await asyncio.sleep(0)  # let the stale task start
    handler._cp_push_session_update = AsyncMock()
    monkeypatch.setattr(
        "src.handlers.call_helpers.control_plane.connect_realtime_ws",
        AsyncMock(return_value=_open_ws()),
    )

    await handler._cp_reconnect_session()
    await asyncio.sleep(0)  # let the cancellation propagate

    assert cancelled.is_set()  # the dead-session control decision was actually cancelled
    assert handler._control_task is None  # ...and cleared, so it can't resolve on the fresh session
    assert handler._pending_post_swap_reply is False
    assert handler._routed_this_utterance is False


async def test_cp_kb_recovery_query_returns_caller_question_when_file_search_attempted():
    handler = _make_handler()
    handler.dispatcher = SimpleNamespace(vector_store_id="vs-1", generation=0)
    handler.state.messages = [MessageInput(speaker=SpeakerEnum.CALLER, content="сколько минут бесплатно")]
    assert handler._cp_kb_recovery_query(attempted_file_search=True) == "сколько минут бесплатно"


async def test_cp_kb_recovery_query_none_without_file_search_attempt():
    handler = _make_handler()
    handler.dispatcher = SimpleNamespace(vector_store_id="vs-1", generation=0)
    handler.state.messages = [MessageInput(speaker=SpeakerEnum.CALLER, content="спасибо, до свидания")]
    assert handler._cp_kb_recovery_query(attempted_file_search=False) is None  # a non-file_search turn never retrieves


async def test_cp_kb_recovery_query_none_without_knowledge_base():
    handler = _make_handler()
    handler.dispatcher = SimpleNamespace(vector_store_id=None, generation=0)  #
    handler.state.messages = [MessageInput(speaker=SpeakerEnum.CALLER, content="сколько минут бесплатно")]
    assert handler._cp_kb_recovery_query(attempted_file_search=True) is None


async def _seed_kb(vector_store_id: str, text: str = KB_SEEDED_FACT) -> None:
    backend = FakeKnowledgeBackend()
    file_id = await backend.upload_file("kb.md", text.encode(), "text/markdown")
    await backend.attach(vector_store_id, file_id)


def _driven_instructions(handler) -> list[str]:
    messages = [orjson.loads(c.args[0]) for c in handler.provider_ws.send.await_args_list]
    return [m.get("response", {}).get("instructions", "") for m in messages if m.get("type") == "response.create"]


async def test_empty_text_after_file_search_redrives_grounded_facts_when_synthesis_fails(monkeypatch):
    record_cost = AsyncMock()
    monkeypatch.setattr(CostService, "record_chat_completion", record_cost)
    synthesize = AsyncMock(side_effect=RuntimeError("synthetic synthesis failure"))
    monkeypatch.setattr("src.handlers.call_helpers.control_plane.synthesize_timed_line", synthesize)
    handler = _make_handler()
    handler.dispatcher = SimpleNamespace(vector_store_id="vs-1", generation=0)
    handler.turn.leak_guard.file_search_narrated = True
    handler.state.messages = [MessageInput(speaker=SpeakerEnum.CALLER, content="сколько минут бесплатно")]
    await _seed_kb("vs-1")

    handled = await handler._recover_if_recoverable_error({"message": "INVALID_ARGUMENT: Empty text"})
    await asyncio.gather(*handler._caller_side_tasks, return_exceptions=True)
    await handler._cp_drain_costs()

    assert handled is True
    assert record_cost.await_count == 3
    assert all(item.args[2] == CostCategoryEnum.KB_RETRIEVAL for item in record_cost.await_args_list)
    assert Counter((item.args[3], tuple(item.kwargs.items())) for item in record_cost.await_args_list) == Counter(
        {
            (REALTIME_TO_CHAT_MODEL[CONFIG.REALTIME_MODEL], (("file_search_requests", 1),)): 2,
            (DEFAULT_AGENT_MODEL, (("cached_tokens", 0),)): 1,
        }
    )
    synthesize.assert_awaited()
    assert handler.debt.empty_text_streak == 0
    assert any(KB_SEEDED_FACT in i for i in _driven_instructions(handler))
    sent = [orjson.loads(c.args[0]).get("type") for c in handler.provider_ws.send.await_args_list]
    assert "session.update" not in sent


async def test_cp_kb_recovery_query_is_empty_not_none_when_the_pending_question_is_unknown():
    handler = _make_handler()
    handler.dispatcher = SimpleNamespace(vector_store_id="vs-1", generation=0)
    handler.state.messages = [MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Секунду, уточню.")]
    assert handler._cp_kb_recovery_query(attempted_file_search=True) == ""


async def test_cp_kb_recovery_query_uses_this_turns_prefetch_after_provider_text_was_committed():
    handler = _make_handler()
    handler.dispatcher = SimpleNamespace(vector_store_id="vs-1", generation=0)
    handler.state.messages = [MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Секунду, уточню.")]
    handler._cp_response_turn = 4
    handler._cp_kb_prefetch_turn = 4
    handler._cp_kb_prefetch_query = "можно использовать свой номер"

    assert handler._cp_kb_recovery_query(attempted_file_search=True) == "можно использовать свой номер"


async def test_cp_kb_recovery_query_never_uses_another_turns_prefetch():
    handler = _make_handler()
    handler.dispatcher = SimpleNamespace(vector_store_id="vs-1", generation=0)
    handler.state.messages = [MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Секунду, уточню.")]
    handler._cp_response_turn = 5
    handler._cp_kb_prefetch_turn = 4
    handler._cp_kb_prefetch_query = "старый вопрос"

    assert handler._cp_kb_recovery_query(attempted_file_search=True) == ""


async def test_a_leaked_file_search_recovers_as_kb_even_without_a_pending_question():
    handler = _make_handler()
    handler.dispatcher = SimpleNamespace(vector_store_id="vs-1", generation=0)
    handler.turn.leak_guard.file_search_narrated = True
    handler.state.messages = [MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Секунду, уточню.")]

    handled = await handler._recover_if_recoverable_error({"message": "INVALID_ARGUMENT: Empty text"})

    instructions = _driven_instructions(handler)
    assert handled is True
    assert handler.debt.empty_text_streak == 0
    assert len(instructions) == 1
    assert all(KB_SEEDED_FACT not in i for i in instructions)


async def test_empty_text_flake_without_file_search_reprompts_and_climbs_streak(monkeypatch):
    handler = _make_handler()
    handler.dispatcher = SimpleNamespace(vector_store_id="vs-1", generation=0)
    handler.turn.leak_guard.file_search_narrated = False
    question = "спасибо, до свидания"
    handler.state.messages = [MessageInput(speaker=SpeakerEnum.CALLER, content=question)]
    handled = await handler._recover_if_recoverable_error({"message": "INVALID_ARGUMENT: Empty text"})

    assert handled is True
    assert all(KB_SEEDED_FACT not in i for i in _driven_instructions(handler))
    assert handler.debt.empty_text_streak == 1
    sent = [orjson.loads(c.args[0]) for c in handler.provider_ws.send.await_args_list]
    assert [message for message in sent if message["type"] == "response.create"] == [
        {
            "type": "response.create",
            "response": {
                "tool_choice": "none",
                "instructions": f"{NO_EXTERNAL_WRITES_RULE}\n\n{DEAD_TURN_RECOVERY_INSTRUCTIONS}",
            },
        }
    ]
    assert [message["item"] for message in sent if message["type"] == "conversation.item.create"] == [
        {
            "type": "message",
            "role": "user",
            "content": [
                {
                    "type": "input_text",
                    "text": f"{CONTEXT_PREFIX} собеседник ждёт ответа на свой вопрос: «{question}»",
                }
            ],
        }
    ]


async def test_web_initialize_session_folds_opening_line_into_first_push_only(monkeypatch):
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    handler = _make_handler()
    handler.system_message = "BASE PROMPT"
    handler.assistant_config = SimpleNamespace(
        voice="marina",
        first_message="Здравствуйте!",
        first_message_mode=FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST,
    )
    handler._cp_push_session_update = AsyncMock()
    handler._cp_inject_call_facts = AsyncMock()
    ws = _open_ws()

    await handler.initialize_session(ws)

    # Web has no consent, so the opening line is the greeting; it rides the opening push, folded into the prompt.
    opening_prompt = handler._cp_push_session_update.await_args.args[2]
    assert "BASE PROMPT" in opening_prompt
    assert "## Первая реплика" in opening_prompt and "Здравствуйте!" in opening_prompt
    sent = [orjson.loads(c.args[0]) for c in ws.send.await_args_list]
    assert {"type": "response.create"} in sent  # bare trigger — no per-response instruction
    # The stored prompt is never mutated — VAD re-enable / swap / reconnect must reuse the clean one (no re-greet).
    assert handler.system_message == "BASE PROMPT"


async def test_silence_clock_does_not_advance_through_our_own_injected_speech(monkeypatch):
    handler = _make_handler()
    clock = 1000.0
    monkeypatch.setattr(clock_module.time, "monotonic", lambda: clock)
    handler._cp_mark_activity()  # caller's last turn ends now
    handler._cp_send_audio_chunk = AsyncMock(return_value=True)
    monkeypatch.setattr("asyncio.sleep", AsyncMock())  # the loop paces in real time — don't wait out the clip

    rate = 24000
    answer_seconds = 65
    await handler._cp_play_pcm(
        SynthesizedSpeech(b"\x00\x00" * (rate * answer_seconds), ()),
        rate,
        "длинный ответ из базы знаний",
        None,
        HeardSourceEnum.OFF_BAND_ANSWER,
        None,
    )

    nudge_at = LIMITS.SILENCE_TIMEOUT - TIMEOUTS.IDLE_REENGAGE_LEAD
    for elapsed in (nudge_at, LIMITS.SILENCE_TIMEOUT, answer_seconds - 1):
        clock = 1000.0 + elapsed
        assert handler._cp_elapsed_silence() <= 0

    clock = 1000.0 + answer_seconds + TIMEOUTS.IDLE_ECHO_TAIL + 5
    assert handler._cp_elapsed_silence() == pytest.approx(5, abs=0.01)  # counts only from when we stopped


async def test_web_genuine_barge_in_over_an_injected_line_flushes_the_browser():
    handler = _make_handler()
    handler.state.messages = []
    handler._cp_self_speech = IDLE_REENGAGE_LINE  # a long injected KB answer is mid-flight
    handler._launch_control_decision = MagicMock()
    handler.send_to_browser = AsyncMock(return_value=True)

    await handler._handle_openai_message(
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "transcript": "подождите, у меня другой вопрос",
        }
    )

    sent = [c.args[0]["type"] for c in handler.send_to_browser.call_args_list]
    assert "stop_playback" in sent


async def test_web_own_echo_over_an_injected_line_does_not_flush_the_browser():
    handler = _make_handler()
    handler.state.messages = []
    handler._cp_self_speech = IDLE_REENGAGE_LINE
    handler.send_to_browser = AsyncMock(return_value=True)

    await handler._handle_openai_message(
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "transcript": IDLE_REENGAGE_LINE,
        }
    )

    sent = [c.args[0]["type"] for c in handler.send_to_browser.call_args_list]
    assert "stop_playback" not in sent


async def test_web_speech_started_stops_injected_playback_without_crediting_a_turn():
    handler = _make_handler()
    handler.clock.idle_for(100.0)
    handler.state.messages = []
    handler._idle_reengaged = True
    handler._cp_self_speech = IDLE_REENGAGE_LINE
    handler.send_to_browser = AsyncMock(return_value=True)

    await handler._handle_openai_message({"type": "input_audio_buffer.speech_started"})

    sent = [c.args[0]["type"] for c in handler.send_to_browser.call_args_list]
    assert "stop_playback" in sent
    assert handler._cp_self_speech_aborted is True
    # The cheap half only. Echo must never buy a caller turn, re-arm the ladder, or touch the clock.
    assert handler.state.messages == []
    assert handler._idle_reengaged is True
    assert handler.clock.elapsed_silence() >= 100.0


async def test_web_kb_dead_turn_redrives_grounded_facts_when_synthesis_fails(monkeypatch):
    record_cost = AsyncMock()
    monkeypatch.setattr(CostService, "record_chat_completion", record_cost)
    synthesize = AsyncMock(side_effect=RuntimeError("synthetic synthesis failure"))
    monkeypatch.setattr("src.handlers.call_helpers.control_plane.synthesize_timed_line", synthesize)
    handler = _make_handler()
    handler.dispatcher = SimpleNamespace(vector_store_id="vs-1", generation=0)
    handler.debt.remedy_attempted = False
    handler.state.messages = []
    await _seed_kb("vs-1")

    await handler._maybe_recover_dead_turn(
        is_greeting=False,
        produced=False,
        control_acted=False,
        kb_query="сколько минут бесплатно",
        verdict=TurnVerdictEnum.EMPTY,
        response_text="",
        side_acted=False,
    )
    await asyncio.gather(*handler._caller_side_tasks, return_exceptions=True)
    await handler._cp_drain_costs()

    assert record_cost.await_count == 3
    assert all(item.args[2] == CostCategoryEnum.KB_RETRIEVAL for item in record_cost.await_args_list)
    assert Counter((item.args[3], tuple(item.kwargs.items())) for item in record_cost.await_args_list) == Counter(
        {
            (REALTIME_TO_CHAT_MODEL[CONFIG.REALTIME_MODEL], (("file_search_requests", 1),)): 2,
            (DEFAULT_AGENT_MODEL, (("cached_tokens", 0),)): 1,
        }
    )
    synthesize.assert_awaited()
    assert any(KB_SEEDED_FACT in i for i in _driven_instructions(handler))
    assert handler.send_to_browser.call_count == 0


def _owe_for(handler, seconds: float) -> None:
    handler.debt.owed_since = handler.clock.now() - seconds


async def test_a_caller_turn_that_gets_no_audio_at_all_is_rescued():
    handler = _make_handler()
    handler.turn.audio_forwarded = False

    handler._cp_on_caller_turn()
    _owe_for(handler, TIMEOUTS.PROVIDER_QUIET_DEADLINE)
    await handler._cp_tick_response_debt()

    sent = [orjson.loads(c.args[0]) for c in handler.provider_ws.send.await_args_list]
    instructions = [m.get("response", {}).get("instructions") for m in sent if m.get("type") == "response.create"]
    assert f"{NO_EXTERNAL_WRITES_RULE}\n\n{DEAD_TURN_RECOVERY_INSTRUCTIONS}" in instructions


async def test_the_greeting_owes_the_caller_exactly_like_a_turn_does():
    handler = _make_handler()
    handler.turn.audio_forwarded = False
    handler.state.waiting_for_initial_greeting = True
    handler._cp_enable_caller_vad = AsyncMock()

    handler._cp_owe_the_caller()
    _owe_for(handler, TIMEOUTS.PROVIDER_QUIET_DEADLINE)
    await handler._cp_tick_response_debt()
    handler._cp_enable_caller_vad.assert_awaited_once()


async def test_the_debt_stands_down_once_audio_reaches_the_caller():
    handler = _make_handler()

    handler._cp_on_caller_turn()
    _owe_for(handler, TIMEOUTS.PROVIDER_QUIET_DEADLINE)
    handler.turn.last_audio_out_monotonic = monotonic()
    await handler._cp_tick_response_debt()

    sent = [orjson.loads(c.args[0]) for c in handler.provider_ws.send.await_args_list]
    assert not [m for m in sent if m.get("type") == "response.create"]
    assert handler.debt.owed_since == 0.0


async def test_the_debt_never_drives_over_a_speaking_caller():
    handler = _make_handler()
    handler.turn.audio_forwarded = False

    handler._cp_on_caller_turn()
    _owe_for(handler, TIMEOUTS.PROVIDER_QUIET_DEADLINE)
    handler.turn.caller_speaking = True
    await handler._cp_tick_response_debt()

    sent = [orjson.loads(c.args[0]) for c in handler.provider_ws.send.await_args_list]
    assert not [m for m in sent if m.get("type") == "response.create"]


async def test_a_new_caller_turn_supersedes_the_previous_debt():
    handler = _make_handler()
    handler.turn.audio_forwarded = False

    handler._cp_on_caller_turn()
    _owe_for(handler, TIMEOUTS.PROVIDER_QUIET_DEADLINE * 3)
    handler.debt.remedy_attempted = True
    handler._cp_on_caller_turn()

    assert handler.debt.remedy_attempted is False
    assert monotonic() - handler.debt.owed_since < TIMEOUTS.PROVIDER_QUIET_DEADLINE


async def test_a_running_tool_gets_a_filler_instead_of_a_competing_response():
    handler = _make_handler()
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

    sent = [orjson.loads(c.args[0]) for c in handler.provider_ws.send.await_args_list]
    assert not [m for m in sent if m.get("type") == "response.create"]
    handler._cp_play_reengagement.assert_awaited_once_with(
        TOOL_FILLER_LINES[0],
        HeardSourceEnum.FILLER,
        ResponsePurposeEnum.CONTROL,
    )


async def test_a_session_that_ignores_the_redrive_is_reconnected():
    handler = _make_handler()
    handler.turn.audio_forwarded = False
    handler.debt.reconnects = 0

    handler._cp_on_caller_turn()
    handler.debt.remedy_attempted = True
    _owe_for(handler, TIMEOUTS.PROVIDER_QUIET_DEADLINE * 2)
    await handler._cp_tick_response_debt()

    assert handler._reconnect_requested is True
    handler.provider_ws.close.assert_awaited()


async def test_a_caller_is_never_left_in_silence_once_reconnects_are_spent():
    handler = _make_handler(clock=DrivenClock())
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
    handler = _make_handler()
    handler.turn.audio_forwarded = False

    handler._cp_on_caller_turn()
    _owe_for(handler, TIMEOUTS.PROVIDER_QUIET_DEADLINE * 2)
    handler._cp_speech_in_flight = 1  # a control-plane line is mid-SpeechKit synthesis
    await handler._cp_tick_response_debt()

    sent = [orjson.loads(c.args[0]) for c in handler.provider_ws.send.await_args_list]
    assert not [m for m in sent if m.get("type") == "response.create"]
    assert handler._reconnect_requested is False


async def test_a_greeting_that_never_lands_unmutes_the_caller():
    handler = _make_handler()
    handler.turn.audio_forwarded = False
    handler.state.waiting_for_initial_greeting = True
    handler._cp_enable_caller_vad = AsyncMock()

    handler._cp_owe_the_caller()
    _owe_for(handler, TIMEOUTS.PROVIDER_QUIET_DEADLINE)
    await handler._cp_tick_response_debt()
    handler._cp_enable_caller_vad.assert_awaited_once()
    assert handler.state.waiting_for_initial_greeting is False


async def test_a_slow_greeting_is_never_pre_empted_by_an_improvised_opener():
    handler = _make_handler()
    handler.turn.audio_forwarded = False
    handler.state.waiting_for_initial_greeting = True
    handler._cp_enable_caller_vad = AsyncMock()

    handler._cp_owe_the_caller()
    _owe_for(handler, TIMEOUTS.PROVIDER_QUIET_DEADLINE)
    await handler._cp_tick_response_debt()

    sent = [orjson.loads(c.args[0]) for c in handler.provider_ws.send.await_args_list]
    assert not [m for m in sent if m.get("type") == "response.create"]


async def test_a_debt_survives_a_caller_who_briefly_speaks():
    handler = _make_handler()
    handler.turn.audio_forwarded = False

    handler._cp_on_caller_turn()
    _owe_for(handler, TIMEOUTS.PROVIDER_QUIET_DEADLINE)
    handler.turn.caller_speaking = True
    await handler._cp_tick_response_debt()

    assert handler.debt.owed_since != 0.0


async def test_a_slow_but_working_provider_is_never_interrupted():
    handler = _make_handler()
    handler.turn.audio_forwarded = False

    handler._cp_on_caller_turn()
    _owe_for(handler, TIMEOUTS.PROVIDER_QUIET_DEADLINE * 5)
    handler.turn.mark_provider_event(
        "response.output_text.delta"
    )  # still streaming: text deltas, content parts, anything
    await handler._cp_tick_response_debt()

    sent = [orjson.loads(c.args[0]) for c in handler.provider_ws.send.await_args_list]
    assert not [m for m in sent if m.get("type") == "response.create"]
    assert handler.debt.owed_since != 0.0


async def test_a_provider_that_goes_quiet_after_accepting_still_fires():
    handler = _make_handler()
    handler.turn.audio_forwarded = False

    handler._cp_on_caller_turn()
    _owe_for(handler, TIMEOUTS.PROVIDER_QUIET_DEADLINE * 2)
    await handler._cp_tick_response_debt()

    sent = [orjson.loads(c.args[0]) for c in handler.provider_ws.send.await_args_list]
    assert [m for m in sent if m.get("type") == "response.create"]


async def test_web_assistant_rerun_collapses_the_growing_answer():
    handler = _make_handler()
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
    handler = _make_handler()
    await handler._cp_commit_assistant_turn("Чем могу помочь?", None, False)
    await handler._cp_commit_assistant_turn("Чем могу помочь?", None, False)
    assistant = [m for m in handler.state.messages if m.speaker == SpeakerEnum.ASSISTANT]
    assert len(assistant) == 1


async def test_web_assistant_keeps_distinct_turns_and_turns_across_a_caller_row():
    handler = _make_handler()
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
    handler = _make_handler(clock=clock)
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
            SynthesizedSpeech(pcm, ()),
            rate,
            TOOL_FILLER_LINES[0],
            None,
            HeardSourceEnum.FILLER,
            None,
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
    handler = _make_handler()
    order: list[str] = []
    settle = AsyncMock(side_effect=lambda: order.append("settle"))
    drain = AsyncMock(side_effect=lambda: order.append("drain"))
    monkeypatch.setattr(handler, "_cp_settle_consented_callback", settle)
    monkeypatch.setattr(handler, "_cp_drain_history", drain)
    monkeypatch.setattr(handler, "receive_from_browser", AsyncMock())
    monkeypatch.setattr(handler, "send_to_browser_from_openai", AsyncMock())
    monkeypatch.setattr(handler, "initialize_session", AsyncMock())
    monkeypatch.setattr(handler, "_record_session_cost", AsyncMock())
    provider = AsyncMock()
    provider.state.name = "OPEN"
    monkeypatch.setattr("src.handlers.web_call.connect_realtime_ws", AsyncMock(return_value=provider))

    await handler.handle_session()

    assert order[:2] == ["settle", "drain"]
    assert handler.state.finalized is True


async def test_a_narrated_call_cut_by_the_provider_recovers_instead_of_condemning_the_session():
    handler = _make_handler()
    handler.tools = ToolClassification(frozenset({"file_search"}), frozenset(), frozenset())
    await _run_response_done(
        handler,
        [{"content": [{"type": "output_text", "text": ' file_search{"query":"помощь с приложением Северный софт'}]}],
    )

    assert handler._cp_contaminated_ws is None
    handler.provider_ws.send.assert_awaited_once()
    handler._handle_tool_call.assert_not_awaited()


def _clip(seconds: float, rate: int, word: str) -> SynthesizedSpeech:
    pcm = bytes(range(256)) * (int(rate * 2 * seconds) // 256)
    return SynthesizedSpeech(pcm, (SpeechWord(word, 0, int(seconds * 1000)),))


def _streaming_player(release_on_wait):
    clock = DrivenClock()
    handler = _make_handler(clock=clock)
    handler.send_to_browser = AsyncMock(return_value=True)
    handler._cp_queue_audio_history = MagicMock()
    clock.on_wait = release_on_wait
    origin = ResponseOrigin(
        handler._cp_tool_generation(),
        handler._cp_caller_turns,
        handler._cp_tools,
        ResponsePurposeEnum.ANSWER,
    )
    return handler, origin


def _sent_audio(handler) -> bytes:
    return b"".join(base64.b64decode(c.args[0]["audio"]) for c in handler.send_to_browser.await_args_list)


async def test_web_a_streamed_answer_appends_the_remainder_behind_the_first_clip():
    rate = 24000
    first, rest = _clip(1.0, rate, "Первая."), _clip(0.5, rate, "вторая.")
    release = asyncio.Event()

    async def continue_answer():
        await release.wait()
        return AnswerContinuation("Первая. вторая.", rest)

    async def release_mid_clip(_seconds):
        if handler.send_to_browser.await_count >= 1:
            release.set()

    handler, origin = _streaming_player(release_mid_clip)
    continuation = asyncio.create_task(continue_answer())

    played = await handler._cp_play_pcm(first, rate, "Первая.", origin, HeardSourceEnum.OFF_BAND_ANSWER, continuation)

    gap = bytes(rate * 2 * ANSWER_PART_GAP_MS // 1000)
    assert played is True
    assert _sent_audio(handler) == first.data + gap + rest.data
    stages = [entry["stage"] for entry in handler.tape.stages()]
    assert "answer_continued" in stages
    assert "first_clip_drained" not in stages
    message = handler._cp_queue_audio_history.call_args.args[0]
    assert message.content == "Первая. вторая."
    assert message.interrupted is False
    assert handler._cp_echo_reference[0] == "Первая. вторая."


async def test_web_a_late_remainder_still_follows_after_the_first_clip_drains():
    rate = 24000
    first, rest = _clip(1.0, rate, "Первая."), _clip(0.5, rate, "вторая.")
    release = asyncio.Event()
    polls: list[float] = []

    async def continue_answer():
        await release.wait()
        return AnswerContinuation("Первая. вторая.", rest)

    async def release_after_polls(seconds):
        if seconds == TIMEOUTS.AUDIO_PLAYBACK_POLL_INTERVAL:
            polls.append(seconds)
            if len(polls) == 8:
                release.set()

    handler, origin = _streaming_player(release_after_polls)
    continuation = asyncio.create_task(continue_answer())

    played = await handler._cp_play_pcm(first, rate, "Первая.", origin, HeardSourceEnum.OFF_BAND_ANSWER, continuation)

    gap = bytes(rate * 2 * ANSWER_PART_GAP_MS // 1000)
    assert played is True
    assert _sent_audio(handler) == first.data + gap + rest.data
    stages = [entry["stage"] for entry in handler.tape.stages()]
    assert stages.index("first_clip_drained") < stages.index("answer_continued")
    assert handler._cp_queue_audio_history.call_args.args[0].content == "Первая. вторая."


async def test_web_a_dropped_remainder_ends_the_answer_after_the_first_clip():
    rate = 24000
    first = _clip(1.0, rate, "Первая.")

    async def continue_answer():
        return None

    async def no_release(_seconds):
        return None

    handler, origin = _streaming_player(no_release)
    continuation = asyncio.create_task(continue_answer())

    played = await handler._cp_play_pcm(first, rate, "Первая.", origin, HeardSourceEnum.OFF_BAND_ANSWER, continuation)

    assert played is True
    assert _sent_audio(handler) == first.data
    assert "answer_continued" not in [entry["stage"] for entry in handler.tape.stages()]
    message = handler._cp_queue_audio_history.call_args.args[0]
    assert message.content == "Первая."
    assert message.interrupted is False


async def test_web_the_caller_talking_over_the_pause_stops_the_streamed_answer():
    rate = 24000
    first, rest = _clip(1.0, rate, "Первая."), _clip(0.5, rate, "вторая.")
    release = asyncio.Event()

    async def continue_answer():
        await release.wait()
        return AnswerContinuation("Первая. вторая.", rest)

    async def caller_speaks_during_the_pause(seconds):
        if seconds == TIMEOUTS.AUDIO_PLAYBACK_POLL_INTERVAL:
            handler._cp_on_caller_turn()

    handler, origin = _streaming_player(caller_speaks_during_the_pause)
    continuation = asyncio.create_task(continue_answer())

    played = await handler._cp_play_pcm(first, rate, "Первая.", origin, HeardSourceEnum.OFF_BAND_ANSWER, continuation)
    release.set()
    await continuation

    assert played is False
    assert _sent_audio(handler) == first.data
    assert "answer_continued" not in [entry["stage"] for entry in handler.tape.stages()]
