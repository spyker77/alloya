import asyncio
import base64
import contextlib
import logging
from dataclasses import replace
from datetime import timedelta
from html import escape, unescape
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, call, patch
from uuid import uuid4

import orjson
import pytest
from fastapi.websockets import WebSocketDisconnect
from pydantic_ai.usage import RunUsage
from sqlalchemy import String, literal, select, update
from sqlalchemy.orm import undefer

from src.ai.agents.post_call_agent import (
    CallConclusion,
    ConclusionKindEnum,
    PostCallAnalysis,
    SpokenFacts,
    post_call_agent,
)
from src.ai.call_analyst import PostCallResult
from src.ai.control import ControlOutcome
from src.ai.models import POST_CALL_MODEL, STREAMING_STT_MODEL, SYNTHESIS_MODEL, VOICE_ANSWER_MODEL, Unit, price_usage
from src.ai.prompt_assembler import build_call_facts_section
from src.config import CONFIG
from src.enums.assistant import BuiltinToolEnum, ModelProviderEnum, YandexAmpluaEnum, YandexVoiceEnum
from src.enums.billing import CostCategoryEnum
from src.enums.common import WorkspaceRoleEnum
from src.enums.conversion import ConversionGoalEnum, ConversionStatusEnum
from src.enums.integration import IntegrationOutcomeStatusEnum
from src.enums.notification import NotificationChannelKindEnum, NotificationChannelStatusEnum
from src.enums.telephony import (
    AudioSourceEnum,
    CallDirectionEnum,
    CallOutcomeEnum,
    CallSessionStatusEnum,
    CallStatusEnum,
    ControlAction,
    EndCallReasonEnum,
    MessageKindEnum,
    SentimentEnum,
    SpeakerEnum,
    TurnPlacementEnum,
)
from src.handlers import call as call_module
from src.handlers.call import CallWebSocketHandler
from src.handlers.call_helpers import control_plane as control_plane_module
from src.handlers.call_helpers.clock import ConversationClock
from src.handlers.call_helpers.compensation import CompensationEnum
from src.handlers.call_helpers.constants import AUDIO, LIMITS, TIMEOUTS
from src.handlers.call_helpers.control_plane import NO_REGREET_WHISPER
from src.handlers.call_helpers.events import EventDispatcher
from src.handlers.call_helpers.lifecycle import CallLifecycleManager
from src.handlers.call_helpers.lines import GOODBYE_LINE, IDLE_FAREWELL_LINE, IDLE_REENGAGE_LINE, RECONNECT_BRIDGE_LINE
from src.handlers.call_helpers.messages import MessageBuilder, MessageInput
from src.handlers.call_helpers.pcm_audio import ulaw2lin
from src.handlers.call_helpers.persistence import persist_call_record, terminal_guarded_value
from src.handlers.call_helpers.provider import provider_event
from src.handlers.call_helpers.realtime_provider import CascadeProvider
from src.handlers.call_helpers.response_lifecycle import CompletionStatusEnum, parse_completion
from src.handlers.call_helpers.response_output import ResponsePurposeEnum
from src.handlers.call_helpers.state import (
    CallState,
    Handover,
    HangupState,
    HeardSourceEnum,
    TaskState,
)
from src.handlers.call_helpers.telephony.events import TelephonyMediaReceived
from src.handlers.call_helpers.telephony.livekit_bridge import WS_CLOSE_MEDIA_LOST
from src.handlers.call_helpers.telephony.livekit_provider import LiveKitProvider
from src.handlers.call_helpers.tool_classification import ToolClassification
from src.handlers.call_helpers.tools import CallToolsExecutor
from src.handlers.shutdown import ShutdownManager
from src.infrastructure.db import db_context
from src.infrastructure.speechkit import SynthesizedSpeech
from src.models.call import Call
from src.models.call_session import CallSession
from src.models.conversion_event import ConversionEvent
from src.models.cost_event import CostEvent
from src.models.message import Message
from src.models.user import User
from src.models.user_notification_channel import UserNotificationChannel
from src.models.workspace import Workspace
from src.models.workspace_membership import WorkspaceMembership
from src.notifications.email.channel import SPEC as EMAIL_NOTIFICATION_SPEC
from src.notifications.registry import CHANNELS
from src.notifications.telegram.channel import SPEC as TELEGRAM_NOTIFICATION_SPEC
from src.notifications.telegram.client import TelegramBotClient
from src.schemas.assistant import AssistantUpdate
from src.schemas.call import ActionOutcome, AssistantConfig, TeammateRef
from src.services.assistant import AssistantService
from src.services.call import CallService
from src.services.call_session import (
    HANDLER_ID,
    HEARTBEAT_INTERVAL_SECONDS,
    HEARTBEAT_RETRY_SECONDS,
    STALE_THRESHOLD_SECONDS,
    CallSessionService,
)
from src.services.demo import DEMO_WORKSPACE_SLUG
from src.services.live import LiveConnectionManager
from src.services.telephony_cost import TransferLeg
from src.taskiq.tasks.email import send_transcript_email_task
from src.taskiq.tasks.notification import notify_workspace_new_call_task
from src.utils.time_utils import utcnow
from tests._transcript import line_synthesizer
from tests.handlers._factories import (
    DrivenClock,
    make_assistant_config,
    make_call_handler,
    make_call_row,
    native_response_created,
    run_native_turn,
)
from tests.handlers._parity import seed_callback
from tests.handlers._turn_replay import spoken_turn
from tests.handlers._wire import conversation_turns, directed_requests, wire_frames


def _open_ws():
    ws = AsyncMock(reply=None)
    ws.state.name = "OPEN"
    return ws


@pytest.mark.parametrize("fail_pricing", [False, True])
async def test_running_cost_publication_cannot_block_completion_or_outlive_teardown(monkeypatch, fail_pricing):
    h = make_call_handler(clock=DrivenClock())
    h.clock.advance(TIMEOUTS.RUNNING_COST_BROADCAST_INTERVAL)
    entered, release = asyncio.Event(), asyncio.Event()
    published = AsyncMock()

    async def price(usage):
        entered.set()
        await release.wait()
        if fail_pricing:
            raise RuntimeError("pricing unavailable")
        return 100

    monkeypatch.setattr(call_module, "price_running_total", price)
    monkeypatch.setattr(call_module, "publish_workspace_event", published)
    tail = Mock()
    monkeypatch.setattr(h, "_cp_spawn_control_tail", tail)
    event = {"response": {"id": "resp_cost", "status": "completed", "output": []}}
    completion = parse_completion(event)
    try:
        async with asyncio.timeout(2):
            await h._cp_on_response_created(native_response_created(h, "resp_cost"))
            await h._cp_finish_response(event)
            await entered.wait()
            assert h._cp_response_origins["resp_cost"].completion_status is CompletionStatusEnum.COMPLETED
            tail.assert_called_once()
            original = h.tasks.running_cost
            h.clock.advance(TIMEOUTS.RUNNING_COST_BROADCAST_INTERVAL)
            await h._cp_record_response_usage(completion)
            assert h.tasks.running_cost is original
            published.assert_not_awaited()
            release.set()
            await original
            assert published.await_count == int(not fail_pricing)
            entered.clear()
            release.clear()
            h.clock.advance(TIMEOUTS.RUNNING_COST_BROADCAST_INTERVAL)
            await h._cp_record_response_usage(completion)
            await entered.wait()
            h.state.finalized = True
            h.clock.advance(TIMEOUTS.RUNNING_COST_BROADCAST_INTERVAL)

            async def close_provider():
                await h._cp_record_response_usage(completion)

            monkeypatch.setattr(h, "_cp_close_provider", close_provider)
            await h._drain_call_work()
            assert h.tasks.running_cost is not None and h.tasks.running_cost.cancelled()
            assert published.await_count == int(not fail_pricing)
    finally:
        h._cp_cancel_caller_turn_tasks()
        release.set()
        if h.tasks.running_cost:
            await asyncio.gather(h.tasks.running_cost, return_exceptions=True)


async def test_carrier_conversion_preserves_fragmented_pcm_and_fails_closed_on_conversion_errors(monkeypatch):
    h = make_call_handler()
    frame = {"type": "response.audio.delta", "response_id": "resp_codec", "item_id": "item_codec"}
    encoded = lambda pcm: {**frame, "delta": base64.b64encode(pcm).decode()}
    first = await h._normalize_conversation_event(encoded(b"\x00"))
    assert first["delta"] == ""
    second = await h._normalize_conversation_event(encoded(b"\x00" * 479))
    assert base64.b64decode(second["delta"]) == b"\xff" * 80
    done = {"type": "response.done", "response": {"id": "resp_codec", "status": "completed", "output": []}}
    assert await h._normalize_conversation_event(done) == done
    await h._normalize_conversation_event(encoded(b"\x00"))
    failed = await h._normalize_conversation_event(done)
    assert parse_completion(failed).status is CompletionStatusEnum.FAILED
    h._assistant_downsampler().reset()
    h.turn.release_failed = False
    monkeypatch.setattr(h._assistant_downsampler(), "push", lambda pcm: (_ for _ in ()).throw(ValueError("bad PCM")))
    failed_audio = await h._normalize_conversation_event(encoded(b"\x01\x00"))
    assert failed_audio["type"] == "response.output_audio.delta"
    assert failed_audio["delta"] == ""
    assert h.turn.release_failed
    assert parse_completion(await h._normalize_conversation_event(done)).status is CompletionStatusEnum.FAILED


def _make_closing_handler() -> CallWebSocketHandler:
    handler = make_call_handler()
    handler.call_id = "test-closing"
    handler.state = CallState()
    handler.hangup_state = HangupState()
    handler.provider_ws = AsyncMock(reply=None)
    handler.recorder = None
    handler.call = SimpleNamespace(workspace_id=None, call_variables=None, direction=CallDirectionEnum.INCOMING)
    handler.assistant_config = make_assistant_config(
        forward_phone_number="+79991112233",
        teammates=[],
        voice="sofia",
    )
    handler.update_call_messages = AsyncMock()
    handler.request_hangup = AsyncMock()
    handler.tools_executor = CallToolsExecutor(handler)
    handler._control_task = None
    return handler


def _function_call(name: str) -> dict:
    return {"response": {"output": [{"type": "function_call", "name": name, "call_id": "c1", "arguments": "{}"}]}}


def _offline_provider():
    provider = CascadeProvider()

    return provider


async def test_transcription_launches_control_plane_for_single_assistant():
    handler = make_call_handler()
    handler.call_id = "solo"
    handler.state = CallState()
    handler.recorder = None
    handler.update_call_messages = AsyncMock()
    handler._launch_control_decision = MagicMock()

    await handler._handle_transcription({"transcript": "я передумал, на этом всё, пока"})

    handler._launch_control_decision.assert_called_once()


def _make_response_handler() -> CallWebSocketHandler:
    handler = make_call_handler()
    handler.call_id = "response-test"
    handler.state = CallState()
    handler.recorder = None
    handler.call = SimpleNamespace(workspace_id=None, call_variables=None, direction=CallDirectionEnum.INCOMING)
    handler.assistant_config = make_assistant_config(teammates=[], voice="sofia")
    handler.tools_executor = CallToolsExecutor(handler)
    handler.tools_executor.tools = ToolClassification(
        frozenset({"lookup_slots"}),
        frozenset(),
        frozenset(),
    )
    handler._control_task = None
    handler.handle_tool_call = AsyncMock()
    handler.update_call_messages = AsyncMock()
    return handler


async def test_clean_text_does_not_gate_audio():
    handler = _make_response_handler()
    await handler._handle_output_text_delta_event({"delta": "Здравствуйте! Чем помочь?"})
    assert handler.turn.audio_suppressed is False

    await handler._handle_audio_delta_event({"delta": "AAAAAA=="})
    handler.telephony.send_audio.assert_awaited_once()


async def test_completed_native_tool_call_is_dispatched_without_recovery():
    handler = _make_response_handler()
    response_id = str(uuid4())
    await handler._cp_dispatch_provider_event(orjson.dumps(native_response_created(handler, response_id)).decode())
    response = {
        "response": {
            "id": response_id,
            "status": "completed",
            "output": [
                {"type": "function_call", "name": "lookup_slots", "call_id": "call_slots_1", "arguments": "{}"},
            ],
        }
    }
    await handler.handle_response_done(response)
    await handler._cp_await_tail()
    await handler.tool_runner.drain()
    handler.handle_tool_call.assert_called_once()


async def test_dead_turn_reprompts_for_direct_answer():
    handler = _make_response_handler()
    handler.hangup_state = HangupState()
    handler.debt.remedy_attempted = False

    await handler._cp_on_response_created(native_response_created(handler, "resp_empty"))
    await handler.handle_response_done({"response": {"id": "resp_empty", "status": "completed", "output": []}})
    await handler._cp_await_tail()

    frames = wire_frames(handler.provider_ws)
    assert directed_requests(frames) == [None]
    assert frames[-1] == {"type": "response.create"}


async def test_failed_native_turn_recovers_without_recording_unheard_speech():
    handler = _make_response_handler()
    handler.hangup_state = HangupState()
    handler.debt.remedy_attempted = False
    await handler._cp_on_response_created(native_response_created(handler, "resp_invalid_1"))

    await handler.handle_response_done(
        {
            "response": {
                "id": "resp_invalid_1",
                "status": "failed",
                "status_details": {"error": "Invalid conversation decision"},
                "output": [],
            }
        }
    )
    await handler._cp_await_tail()

    assert len(directed_requests(wire_frames(handler.provider_ws))) == 1
    handler.update_call_messages.assert_not_awaited()
    handler.handle_tool_call.assert_not_awaited()
    handler.telephony.send_audio.assert_not_awaited()


def _make_error_handler() -> CallWebSocketHandler:
    handler = make_call_handler()
    handler.call_id = "test-provider-error"
    handler.state = CallState()
    handler.hangup_state = HangupState()
    handler.assistant_config = make_assistant_config()
    handler.update_call_messages = AsyncMock()
    handler.request_hangup = AsyncMock()
    return handler


async def test_native_receive_failure_requests_hangup():
    handler = _make_error_handler()

    await handler._cp_on_receive_fatal()

    assert handler.hangup_state.provider_error is True
    handler.request_hangup.assert_awaited_once_with()
    handler.update_call_messages.assert_awaited_once()


async def test_native_receive_failure_is_noop_when_already_winding_down():
    handler = _make_error_handler()
    handler.hangup_state.requested = True

    await handler._cp_on_receive_fatal()

    assert handler.hangup_state.provider_error is False
    handler.request_hangup.assert_not_called()


def _make_transcription_handler() -> CallWebSocketHandler:
    handler = make_call_handler()
    handler.call_id = "transcription"
    handler.state = CallState()
    handler.recorder = None
    handler.update_call_messages = AsyncMock()
    handler._launch_control_decision = MagicMock()
    return handler


async def test_junk_transcript_skipped_entirely():
    handler = _make_transcription_handler()

    await handler._handle_transcription({"transcript": "…"})

    handler.update_call_messages.assert_not_called()
    handler._launch_control_decision.assert_not_called()


async def test_transcription_refreshes_silence_activity():
    handler = _make_transcription_handler()
    handler.clock.idle_for(600.0)

    await handler._handle_transcription({"transcript": "я ещё рассказываю свою историю"})

    assert handler.clock.elapsed_silence() < 1.0


async def test_silence_monitor_spares_speaking_caller(monkeypatch, control_handler):
    handler = control_handler
    handler.turn.caller_speaking = True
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

    handler.request_hangup.assert_not_called()
    assert handler.hangup_state.silence_timeout is False


def test_provider_error_resolves_to_error_end_reason():
    handler = _make_error_handler()
    now = utcnow()
    handler.state.call_start_time = now
    handler.state.call_end_time = now
    handler.hangup_state.provider_error = True

    assert handler._determine_end_call_reason() == EndCallReasonEnum.ERROR


def _make_native_handler(call) -> CallWebSocketHandler:
    handler = make_call_handler(call=call, call_id=str(call.id))
    return handler


@pytest.mark.parametrize("known_usage", [True, False], ids=["known-generation", "unknown-generation"])
async def test_native_call_persists_each_vendor_stage_without_double_billing(
    create_call,
    native_stage_database,
    native_vendor_seams,
    quiet_handler,
    known_usage,
):
    db_session = native_stage_database
    call = await create_call()
    await db_session.commit()
    handler = quiet_handler(_make_native_handler(call))
    handler.assistant_config.workspace_id = call.workspace_id
    handler._cp_caller_turns = 1
    handler.state.waiting_for_initial_greeting = False
    handler.state.messages.append(MessageBuilder.caller_message("Сколько стоит?"))
    native_vendor_seams.reply["usage"] = known_usage
    native_vendor_seams.prime_prepared_lines(handler)
    pcm = b"\x01\x00" * 24000

    session, events = await run_native_turn(handler, pcm, [])

    rows = (await db_session.scalars(select(CostEvent).where(CostEvent.call_id == call.id))).all()
    assert len(rows) == 3
    stages = {row.source: row for row in rows}
    assert set(stages) == {STREAMING_STT_MODEL, VOICE_ANSWER_MODEL, SYNTHESIS_MODEL}
    recognition = stages[STREAMING_STT_MODEL]
    assert recognition.category == CostCategoryEnum.SPEECH_RECOGNITION
    assert recognition.detail["usage"] == {"input_audio_second": 15}
    assert recognition.detail["submitted_audio_bytes"] == len(pcm)
    assert recognition.detail["completed"] is True
    assert recognition.amount_minor == round(price_usage(STREAMING_STT_MODEL, {Unit.INPUT_AUDIO_SECOND: 15}) * 100)
    generation = stages[VOICE_ANSWER_MODEL]
    assert generation.category == CostCategoryEnum.REALTIME_TOKENS
    assert generation.detail["response_id"] == session.reply.identity
    assert generation.detail["cost_known"] is known_usage
    if known_usage:
        units = {Unit.INPUT_TEXT_TOKEN: 17, Unit.CACHED_INPUT_TEXT_TOKEN: 1168, Unit.OUTPUT_TEXT_TOKEN: 7}
        assert generation.detail["usage"] == {unit.value: value for unit, value in units.items()}
        assert generation.amount_minor == round(price_usage(VOICE_ANSWER_MODEL, units) * 100)
    else:
        assert generation.detail["provider_amount"] is None
        assert generation.detail["reconciled_zero"] is False
        assert "usage" not in generation.detail
    synthesis = stages[SYNTHESIS_MODEL]
    assert synthesis.category == CostCategoryEnum.SPEECH_SYNTHESIS
    assert synthesis.detail["usage"] == {"synthesis_request": 1}
    assert synthesis.detail["submitted_characters"] == len("Цена 1500 рублей.")
    assert synthesis.detail["response_id"] == session.reply.identity
    assert synthesis.amount_minor == round(price_usage(SYNTHESIS_MODEL, {Unit.SYNTHESIS_REQUEST: 1}) * 100)
    assert events[-1]["response"]["output"][0]["content"][0]["transcript"] == "Цена 1500 рублей."
    assert bytes(native_vendor_seams.streams[0].audio) == pcm
    assert len(native_vendor_seams.requests) == 1
    assert all(row.workspace_id == call.workspace_id for row in rows)


async def test_a_finished_call_keeps_its_turn_tape(create_call, db_session):
    call = await create_call()
    handler = _make_native_handler(call)
    handler.tape.note_vad(1.0, 0, "speech_started")
    handler.tape.note_commit(1.5, 1, "model", False, 1.4)

    await handler._persist_turn_tape_safe()

    stored = (await db_session.execute(select(Call.turn_tape).where(Call.id == call.id))).scalar_one()
    assert stored == handler.tape.to_list()
    assert [entry["kind"] for entry in stored] == ["vad", "commit"]


def _handler_with_call(call: Call) -> CallWebSocketHandler:
    handler = make_call_handler()
    handler.call = call
    return handler


async def test_record_config_segment_first_swap_seeds_entry(
    db_session,
    create_call,
    create_assistant,
    assistant_config_factory,
):
    entry = await create_assistant(name="Reception")
    designer_id = uuid4()
    call = await create_call(assistant_id=entry.id)
    handler = _handler_with_call(call)
    target = assistant_config_factory(name="Designer", assistant_id=designer_id)

    await handler._record_config_segment(target)

    await db_session.refresh(call)
    history = call.assistant_config_history
    assert len(history) == 2
    assert history[0]["assistant_id"] == str(entry.id)
    assert history[0]["name"] == call.assistant_config["name"]
    assert history[0]["config"] == call.assistant_config
    assert history[1]["assistant_id"] == str(designer_id)
    assert history[1]["name"] == "Designer"
    assert history[1]["config"]["name"] == "Designer"


async def test_record_config_segment_appends_without_reseeding(db_session, create_call, assistant_config_factory):
    a_id, b_id, c_id = uuid4(), uuid4(), uuid4()
    call = await create_call(
        assistant_config_history=[
            {"assistant_id": str(a_id), "name": "A", "config": {"name": "A"}, "at": "t0"},
            {"assistant_id": str(b_id), "name": "B", "config": {"name": "B"}, "at": "t1"},
        ],
    )
    handler = _handler_with_call(call)
    target = assistant_config_factory(name="C", assistant_id=c_id)

    await handler._record_config_segment(target)

    await db_session.refresh(call)
    assert [h["name"] for h in call.assistant_config_history] == ["A", "B", "C"]
    assert call.assistant_config_history[2]["assistant_id"] == str(c_id)


async def test_no_history_written_without_swap(db_session, create_call):
    call = await create_call()
    assert call.assistant_config_history is None


def _patch_load(monkeypatch, target) -> None:
    monkeypatch.setattr(
        control_plane_module,
        "CallService",
        lambda db: SimpleNamespace(load_assistant_config=AsyncMock(return_value=target)),
    )


async def test_control_decision_dispatches_route_and_escalate(control_handler):
    handler = control_handler
    handler._apply_route = AsyncMock()
    handler._cp_apply_escalate = AsyncMock()
    handler._cp_play_reengagement = AsyncMock()
    tm = TeammateRef(assistant_id=uuid4(), name="Tech", description="d")

    await handler._apply_control_decision(ControlOutcome(ControlAction.ROUTE, tm, None), None)
    handler._apply_route.assert_awaited_once()
    assert handler._apply_route.await_args.args[0] == tm
    await handler._apply_control_decision(ControlOutcome(ControlAction.ESCALATE, None, None), None)
    handler._cp_apply_escalate.assert_awaited_once()


@pytest.mark.parametrize("changed", [None, "synthesis_failure", "playback", "socket", "caller", "grace"])
async def test_control_escalate_announces_before_transfer(control_handler, changed):
    handler = control_handler
    handler.state.finalized = False
    handler.turn.caller_speaking = False
    handler._cp_apply_escalate = AsyncMock()

    async def announce(*args):
        if changed == "playback":
            handler._cp_stop_self_speech()
        elif changed == "socket":
            handler.provider_ws = AsyncMock(reply=None)
        elif changed == "caller":
            handler._cp_caller_turns += 1
        return changed is None or changed == "grace"

    async def floor(*args):
        if changed == "grace":
            handler._cp_stop_self_speech()
        return True

    handler._cp_play_reengagement = AsyncMock(side_effect=announce)
    handler._cp_floor_stayed_ours = AsyncMock(side_effect=floor)

    await handler._apply_escalate_decision()

    handler._cp_play_reengagement.assert_awaited_once_with(
        control_plane_module.ESCALATE_LINE,
        HeardSourceEnum.NOTICE,
        ResponsePurposeEnum.CONTROL,
    )
    assert handler._cp_apply_escalate.await_count == int(changed in (None, "synthesis_failure"))


async def test_control_escalate_deferred_while_caller_speaking(control_handler):
    handler = control_handler
    handler.state.finalized = False
    handler.turn.caller_speaking = True
    handler._cp_apply_escalate = AsyncMock()
    handler._cp_play_reengagement = AsyncMock()

    await handler._apply_escalate_decision()

    handler._cp_apply_escalate.assert_not_awaited()
    handler._cp_play_reengagement.assert_not_awaited()


async def test_control_end_hangs_up_directly_with_a_clean_goodbye(control_handler):
    handler = control_handler
    handler.hangup_state = HangupState()
    handler.state.finalized = False
    handler.debt.mark_answered(handler._cp_caller_turns - 1, None)
    handler._cp_apply_end = AsyncMock()
    handler._cp_play_reengagement = AsyncMock()
    goodbye = SynthesizedSpeech(b"\x00\x00" * 200, ())
    handler._cp_synthesize_reengagement = AsyncMock(return_value=goodbye)
    handler._cp_play_prepared_reengagement = AsyncMock(return_value=True)

    await handler._apply_control_decision(ControlOutcome(ControlAction.END, None, None), None)

    handler._cp_synthesize_reengagement.assert_awaited_once_with(GOODBYE_LINE)
    handler._cp_play_prepared_reengagement.assert_awaited_once_with(
        GOODBYE_LINE,
        goodbye,
        handler._cp_caller_turns,
        HeardSourceEnum.NOTICE,
        ResponsePurposeEnum.CONTROL,
    )
    handler._cp_play_reengagement.assert_not_awaited()
    handler._cp_apply_end.assert_awaited_once()


async def test_control_end_skips_injected_goodbye_when_model_already_heard(control_handler):
    handler = control_handler
    handler.hangup_state = HangupState()
    handler.state.finalized = False
    handler.debt.mark_answered(handler._cp_caller_turns, None)
    handler._cp_apply_end = AsyncMock()
    handler._cp_play_reengagement = AsyncMock()

    await handler._apply_control_decision(ControlOutcome(ControlAction.END, None, None), None)

    handler._cp_play_reengagement.assert_not_awaited()
    handler._cp_apply_end.assert_awaited_once()


async def test_control_decision_stay_is_noop(control_handler):
    handler = control_handler
    handler._apply_route = AsyncMock()
    handler._cp_apply_end = AsyncMock()
    handler._cp_apply_escalate = AsyncMock()
    await handler._apply_control_decision(ControlOutcome(ControlAction.STAY, None, None), None)
    handler._apply_route.assert_not_called()
    handler._cp_apply_end.assert_not_called()
    handler._cp_apply_escalate.assert_not_called()


async def test_control_route_swaps_and_requests_a_reply_after_configuration(monkeypatch, control_handler):
    handler = control_handler
    handler._cp_play_reengagement = AsyncMock(return_value=True)
    handler.call.called_number = "+79991112233"
    handler.call.outgoing_number = "+79994445566"
    target = handler.assistant_config.model_copy(update={"name": "Tech", "assistant_id": uuid4()})

    async def swap(config, reason, confidence):
        handler.assistant_config = config
        handler.active_assistant_id = config.assistant_id
        handler.tools_executor.retarget()

    handler.swap_active_assistant.side_effect = swap
    _patch_load(monkeypatch, target)
    handler.turn.caller_speaking = False

    await handler._apply_route(TeammateRef(assistant_id=target.assistant_id, name="Tech", description="d"))

    handler.swap_active_assistant.assert_awaited_once()
    handler._cp_play_reengagement.assert_not_awaited()
    assert handler.swap_active_assistant.await_args.args[0] == target
    assert handler.transfer_count == 1
    sent = [provider_event(c.args[0]) for c in handler.provider_ws.send.call_args_list]
    assert any(m.get("type") == "response.create" for m in sent)


async def test_route_supersedes_playback_before_swap(monkeypatch, control_handler):
    handler = control_handler
    handler._cp_play_reengagement = AsyncMock(return_value=True)
    target = SimpleNamespace(team_id=handler.assistant_config.team_id, name="Tech", assistant_id=uuid4())
    _patch_load(monkeypatch, target)
    handler.turn.caller_speaking = False
    order: list[str] = []
    handler._cp_supersede_playback = AsyncMock(side_effect=lambda: order.append("supersede"))
    handler.swap_active_assistant = AsyncMock(side_effect=lambda *a, **k: order.append("swap"))

    await handler._apply_route(TeammateRef(assistant_id=target.assistant_id, name="Tech", description="d"))

    assert order == ["supersede", "swap"]
    handler._cp_play_reengagement.assert_not_awaited()


@pytest.mark.parametrize("changed", [None, "playback", "socket", "caller", "assistant"])
async def test_escalate_drains_playback_before_bridge(control_handler, changed):
    handler = control_handler
    order: list[str] = []

    async def drain():
        order.append("drain")
        if changed == "playback":
            handler._cp_stop_self_speech()
        elif changed == "socket":
            handler.provider_ws = AsyncMock(reply=None)
        elif changed == "caller":
            handler._cp_caller_turns += 1
        elif changed == "assistant":
            handler.call.called_number = "+79991112233"
            handler.call.outgoing_number = None
            handler.tools_executor.retarget()

    handler.lifecycle_manager = SimpleNamespace(drain_playback=AsyncMock(side_effect=drain))
    handler.tools_executor.execute_transfer = AsyncMock(side_effect=lambda *a, **k: order.append("bridge"))

    await CallWebSocketHandler._cp_apply_escalate(handler)

    assert order == ["drain", "bridge"] if changed is None else order == ["drain"]


async def test_control_route_deferred_entirely_when_caller_speaking(monkeypatch, control_handler):
    handler = control_handler
    target = SimpleNamespace(team_id=handler.assistant_config.team_id, name="Tech", assistant_id=uuid4())
    _patch_load(monkeypatch, target)
    handler.turn.caller_speaking = True

    await handler._apply_route(TeammateRef(assistant_id=target.assistant_id, name="Tech", description="d"))

    handler.swap_active_assistant.assert_not_called()
    handler.provider_ws.send.assert_not_called()
    assert handler.transfer_count == 0
    assert handler._routed_this_utterance is False


async def test_control_route_rejects_cross_team_target(
    monkeypatch,
    control_handler,
    silent_line_synthesis,
    platform_speech_costs,
):
    handler = control_handler
    foreign = SimpleNamespace(team_id=uuid4(), name="Other", assistant_id=uuid4())
    _patch_load(monkeypatch, foreign)

    await handler._apply_route(TeammateRef(assistant_id=foreign.assistant_id, name="Other", description="d"))

    handler.swap_active_assistant.assert_not_called()


async def test_control_route_respects_transfer_budget(control_handler, silent_line_synthesis, platform_speech_costs):
    handler = control_handler
    handler.transfer_count = control_plane_module.LIMITS.MAX_TRANSFERS_PER_CALL
    await handler._apply_route(TeammateRef(assistant_id=uuid4(), name="Tech", description="d"))
    handler.swap_active_assistant.assert_not_called()


async def test_run_control_books_control_plane_cost(monkeypatch, control_handler):
    handler = control_handler
    usage = RunUsage(requests=1, input_tokens=12, output_tokens=34, cache_read_tokens=8)
    outcome = ControlOutcome(ControlAction.STAY, None, usage)
    monkeypatch.setattr(control_plane_module, "decide_route", AsyncMock(return_value=outcome))
    record = AsyncMock()
    monkeypatch.setattr(control_plane_module.CostService, "record_chat_completion", record)

    result = await handler._start_control([MessageInput(speaker=SpeakerEnum.CALLER, content="хочу")])

    assert result.action is outcome.action
    assert result.usage is usage
    await handler._cp_drain_costs()
    record.assert_awaited_once()
    assert CostCategoryEnum.CONTROL_PLANE in record.await_args.args


async def test_run_control_skips_cost_without_usage(monkeypatch, control_handler):
    handler = control_handler
    monkeypatch.setattr(
        control_plane_module,
        "decide_route",
        AsyncMock(return_value=ControlOutcome(ControlAction.STAY, None, None)),
    )
    record = AsyncMock()
    monkeypatch.setattr(control_plane_module.CostService, "record_chat_completion", record)

    await handler._start_control([MessageInput(speaker=SpeakerEnum.CALLER, content="хочу")])
    await handler._cp_drain_costs()

    record.assert_not_called()


async def test_cancel_pending_control_cancels_inflight(control_handler):
    handler = control_handler
    task = asyncio.create_task(asyncio.sleep(60))
    handler._control_task = task
    handler._cancel_pending_control()
    assert handler._control_task is None
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert task.cancelled()


async def test_launch_control_decision_ignores_turns_without_caller(control_handler):
    handler = control_handler
    handler._launch_control_decision(
        [MessageInput(speaker=SpeakerEnum.ASSISTANT, content="чем помочь?")],
        TurnPlacementEnum.NEW_TURN,
    )
    assert handler._control_task is None


async def test_control_routes_once_per_utterance(monkeypatch, control_handler):
    handler = control_handler
    monkeypatch.setattr(handler, "_run_control", AsyncMock())
    handler.assistant_config.teammates = [TeammateRef(assistant_id=uuid4(), name="Tech", description="Support")]

    def caller(text: str) -> MessageInput:
        return MessageInput(speaker=SpeakerEnum.CALLER, content=text)

    handler._launch_control_decision([caller("хочу")], TurnPlacementEnum.NEW_TURN)
    first = handler._control_task
    assert first is not None

    handler._routed_this_utterance = True
    handler._launch_control_decision([caller("хочу купить тарифы")], TurnPlacementEnum.OPEN_TURN)
    assert handler._control_task is first

    handler._launch_control_decision([caller("нет, техподдержка")], TurnPlacementEnum.NEW_TURN)
    assert handler._control_task is not first

    handler._control_task.cancel()
    first.cancel()


async def test_control_end_hangs_up_promptly_after_the_prespoken_goodbye(control_handler):
    handler = control_handler
    await handler._cp_apply_end()
    handler.request_hangup.assert_awaited_once_with()


async def test_control_escalate_forwards_to_operator(control_handler):
    handler = control_handler
    await handler._cp_apply_escalate()
    handler.tools_executor.execute_transfer.assert_awaited_once_with("+79991112233")


async def test_control_escalate_without_phone_does_not_forward(control_handler):
    handler = control_handler
    handler.assistant_config.forward_phone_number = None
    await handler._cp_apply_escalate()
    handler.tools_executor.execute_transfer.assert_not_called()
    handler.update_call_messages.assert_awaited_once()


async def test_telephony_barge_in_truncates_response_and_clears_carrier():
    handler = make_call_handler()
    handler.call_id = "test-barge"
    handler.state = CallState()
    handler.state.marks_pending = 1
    handler.state.response_start_timestamp = 1000
    handler.state.latest_media_timestamp = 1800
    handler.turn.account_audio_out("item_42", "AAAA")
    handler.provider_ws = AsyncMock(reply=None)
    handler.websocket = SimpleNamespace()
    handler.telephony = SimpleNamespace(send_clear=AsyncMock())

    await handler.handle_speech_started_event()
    await handler._cp_drain_history()

    sent = [provider_event(c.args[0]) for c in handler.provider_ws.send.call_args_list]
    truncate = next((m for m in sent if m.get("type") == "conversation.item.truncate"), None)
    assert truncate is not None and truncate["item_id"] == "item_42"
    assert truncate["audio_end_ms"] == 800
    handler.telephony.send_clear.assert_awaited_once_with(handler.websocket)
    assert handler.state.marks_pending == 0 and handler.turn.last_assistant_item is None
    assert handler.turn.discarded_item_id == "item_42"


async def test_telephony_barge_in_arms_discard_when_mark_queue_drained():
    handler = make_call_handler()
    handler.call_id = "test-barge-drained"
    handler.state = CallState()
    handler.turn.account_audio_out("item_7", "AAAA")
    handler.state.response_start_timestamp = 1000
    handler.state.latest_media_timestamp = 1500
    handler.provider_ws = AsyncMock(reply=None)
    handler.websocket = SimpleNamespace()
    handler.telephony = SimpleNamespace(send_clear=AsyncMock())

    await handler.handle_speech_started_event()
    await handler._cp_drain_history()

    assert handler.turn.discarded_item_id == "item_7"
    sent = [provider_event(c.args[0]) for c in handler.provider_ws.send.call_args_list]
    truncate = next((m for m in sent if m.get("type") == "conversation.item.truncate"), None)
    assert truncate is not None and truncate["item_id"] == "item_7"
    handler.telephony.send_clear.assert_awaited_once_with(handler.websocket)
    assert handler.turn.last_assistant_item is None


async def test_telephony_mark_event_decrements_pending_without_going_negative():
    handler = make_call_handler()
    handler.state = CallState()
    handler.state.marks_pending = 3

    for _ in range(3):
        await handler._handle_mark_event(SimpleNamespace())
    assert handler.state.marks_pending == 0

    await handler._handle_mark_event(SimpleNamespace())
    assert handler.state.marks_pending == 0


async def test_telephony_drops_interrupted_response_audio():
    handler = make_call_handler()
    handler.call_id = "test-barge"
    handler.state = CallState()
    handler.turn.discarded_item_id = "item_42"
    handler.hangup_state = HangupState()
    handler.websocket = SimpleNamespace()
    handler.telephony = SimpleNamespace(send_audio=AsyncMock(return_value=True))
    handler.recorder = None
    handler.live_manager = None
    handler.send_mark = AsyncMock()
    audio = base64.b64encode(b"\xff" * 160).decode()

    await handler.handle_audio_delta({"delta": audio, "item_id": "item_42"})
    handler.telephony.send_audio.assert_not_called()

    await handler.handle_audio_delta({"delta": audio, "item_id": "item_99"})
    handler.telephony.send_audio.assert_awaited_once()
    assert handler.turn.discarded_item_id is None


async def test_new_response_recovers_stuck_user_speaking_telephony():
    handler = make_call_handler()
    handler.call_id = "test-stale-speaking"
    handler.state = CallState()
    handler.turn.caller_speaking = True
    handler.hangup_state = HangupState()
    handler.websocket = SimpleNamespace()
    handler.telephony = SimpleNamespace(send_audio=AsyncMock(return_value=True))
    handler.recorder = None
    handler.live_manager = None
    handler.send_mark = AsyncMock()
    audio = base64.b64encode(b"\xff" * 160).decode()

    await handler.handle_audio_delta({"delta": audio, "item_id": "item_new"})

    assert handler.turn.caller_speaking is False


def _finalized_caller_audio(caller_turns: int) -> dict:
    handler = _make_lifecycle_handler()
    handler.telephony.frames_received = 1500
    handler.state.speech.started_count = 3
    handler.state.call_start_time = utcnow() - timedelta(seconds=30)
    handler.state.call_end_time = utcnow()
    handler.state.messages = [
        MessageInput(speaker=SpeakerEnum.CALLER if i < caller_turns else SpeakerEnum.ASSISTANT, content="x")
        for i in range(caller_turns + 1)
    ]
    handler._update_call_record(EndCallReasonEnum.USER_HANGUP)
    return handler.call.cost_details["caller_audio"]


def test_concurrency_at_join_is_recorded_for_a_peak_query():
    handler = _make_lifecycle_handler()
    handler.telephony.frames_received = 0
    handler.state.concurrency = {"platform": 7, "workspace": 2}
    handler.state.call_start_time = utcnow() - timedelta(seconds=30)
    handler.state.call_end_time = utcnow()
    handler.state.messages = []
    handler._update_call_record(EndCallReasonEnum.USER_HANGUP)
    assert handler.call.cost_details["concurrency"] == {"platform": 7, "workspace": 2}


def test_eou_policy_arm_is_recorded_with_the_call(monkeypatch):
    monkeypatch.setattr(CONFIG, "EOU_RUNG_THRESHOLDS", (0.97, 0.99, 0.99))
    handler = _make_lifecycle_handler()
    handler.state.call_start_time = utcnow() - timedelta(seconds=30)
    handler.state.call_end_time = utcnow()

    handler._update_call_record(EndCallReasonEnum.USER_HANGUP)

    assert handler.call.cost_details["eou_rung_thresholds"] == [0.97, 0.99, 0.99]


def test_caller_audio_counters_land_in_cost_details():
    block = _finalized_caller_audio(caller_turns=2)
    assert block == {"frames": 1500, "speech": 3, "transcripts": 2}


def test_a_call_that_streamed_audio_but_transcribed_nobody_is_visible():
    silent = _finalized_caller_audio(caller_turns=0)
    assert silent["transcripts"] == 0
    assert silent["frames"] > 0
    assert _finalized_caller_audio(caller_turns=1)["transcripts"] == 1


async def test_ai_end_records_the_call_although_teardown_cancels_the_hangup_task(
    create_call,
    db_session,
    test_user,
    monkeypatch,
):
    call = await create_call(
        status=CallStatusEnum.PROCESSING,
        duration=0,
        started_at=utcnow() - timedelta(seconds=165),
        call_sid="CA_end_race",
    )
    await db_session.commit()

    handler = _make_lifecycle_handler()
    handler.call = call
    handler.call_id = str(call.id)
    handler.recorder = None
    handler.live_manager = None
    handler.call_session = None
    handler.assistant_config = make_assistant_config(
        teammates=[],
        recording_enabled=False,
        transcript_email_recipients=[],
    )
    handler.state.call_start_time = utcnow() - timedelta(seconds=165)
    handler.telephony_control.terminate_call = AsyncMock(return_value=True)
    handler._run_post_call_analysis = AsyncMock()
    handler._end_call_session = AsyncMock()
    handler._broadcast_and_notify = AsyncMock()

    sockets_closed = asyncio.Event()
    handler.websocket.close = AsyncMock(side_effect=lambda: sockets_closed.set())

    async def media_loop():
        await sockets_closed.wait()

    async def owner():
        async with handler._call_resources():
            await asyncio.gather(media_loop())

    owner_task = asyncio.create_task(owner())
    await asyncio.sleep(0)
    await handler.request_hangup()
    await asyncio.wait_for(owner_task, timeout=10)

    await db_session.refresh(call)
    assert call.duration == pytest.approx(165, abs=2)
    assert call.cost_details is not None


def _make_lifecycle_handler():
    handler = make_call_handler()
    handler.call_id = "test-lifecycle"
    handler.state = CallState()
    handler.hangup_state = HangupState()
    handler.tasks = TaskState()
    handler.assistant_config = make_assistant_config(teammates=[], voice="sofia")
    handler.call = SimpleNamespace(
        id=uuid4(),
        workspace_id=None,
        call_sid="CA_test",
        direction=CallDirectionEnum.INCOMING,
    )
    handler.telephony_control = AsyncMock()
    handler.provider_ws = AsyncMock(reply=None)
    handler.websocket = AsyncMock()
    handler.update_call_messages = AsyncMock()
    handler.lifecycle_manager = CallLifecycleManager(handler)
    handler._persist_reserved_call_message = AsyncMock(return_value=True)
    return handler


async def test_silence_monitor_ends_call_on_timeout(monkeypatch, silent_line_synthesis, platform_speech_costs):
    handler = _make_lifecycle_handler()
    handler.request_hangup = AsyncMock()
    clock = [0.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])

    async def fake_sleep(_seconds):
        clock[0] += 100

    monkeypatch.setattr("asyncio.sleep", fake_sleep)

    await handler._silence_monitor_loop()

    assert handler.hangup_state.silence_timeout is True
    handler.request_hangup.assert_awaited_once_with()


async def test_silence_monitor_skips_when_closing(monkeypatch):
    handler = _make_lifecycle_handler()
    handler.hangup_state.closing = True
    handler.request_hangup = AsyncMock()
    clock = [0.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])

    async def fake_sleep(_seconds):
        clock[0] += 100

    monkeypatch.setattr("asyncio.sleep", fake_sleep)

    await handler._silence_monitor_loop()

    handler.request_hangup.assert_not_called()
    assert handler.hangup_state.silence_timeout is False


async def test_idle_reengage_single_checkin():
    handler = _make_lifecycle_handler()
    handler._cp_play_reengagement = AsyncMock()

    await handler._maybe_idle_reengage(elapsed_silence=20, silence_timeout=30)

    handler._cp_play_reengagement.assert_awaited_once_with(
        IDLE_REENGAGE_LINE,
        HeardSourceEnum.CHECK_IN,
        ResponsePurposeEnum.CONTROL,
    )
    assert handler._idle_reengaged is True


async def test_idle_reengage_silent_before_threshold():
    handler = _make_lifecycle_handler()
    handler._cp_play_reengagement = AsyncMock()

    await handler._maybe_idle_reengage(elapsed_silence=19, silence_timeout=30)

    handler._cp_play_reengagement.assert_not_awaited()
    assert handler._idle_reengaged is False


async def test_idle_reengage_fires_once_then_stops():
    handler = _make_lifecycle_handler()
    handler._cp_play_reengagement = AsyncMock()

    await handler._maybe_idle_reengage(20, 30)
    await handler._maybe_idle_reengage(25, 30)
    await handler._maybe_idle_reengage(28, 30)

    handler._cp_play_reengagement.assert_awaited_once_with(
        IDLE_REENGAGE_LINE,
        HeardSourceEnum.CHECK_IN,
        ResponsePurposeEnum.CONTROL,
    )
    assert handler._idle_reengaged is True


async def test_idle_reengage_spares_speaking_caller():
    handler = _make_lifecycle_handler()
    handler.turn.caller_speaking = True
    handler._cp_play_reengagement = AsyncMock()

    await handler._maybe_idle_reengage(22, 30)

    handler._cp_play_reengagement.assert_not_awaited()


async def test_idle_reengage_skipped_when_timeout_too_short():
    handler = _make_lifecycle_handler()
    handler._cp_play_reengagement = AsyncMock()

    await handler._maybe_idle_reengage(elapsed_silence=11, silence_timeout=12)

    handler._cp_play_reengagement.assert_not_awaited()
    assert handler._idle_reengaged is False


async def _idle_schedule(silence_timeout: float) -> list[tuple[int, str]]:
    handler = _make_lifecycle_handler()
    handler._cp_play_reengagement = AsyncMock()
    fired: list[tuple[int, str]] = []
    seen = 0
    for elapsed in range(int(silence_timeout)):
        await handler._maybe_idle_reengage(float(elapsed), float(silence_timeout))
        if handler._cp_play_reengagement.await_count > seen:
            seen = handler._cp_play_reengagement.await_count
            fired.append((elapsed, handler._cp_play_reengagement.await_args.args[0]))
    return fired


@pytest.mark.parametrize(
    "timeout, expected",
    [
        (5, []),
        (17, []),
        (18, [(8, IDLE_REENGAGE_LINE)]),
        (30, [(20, IDLE_REENGAGE_LINE)]),
        (60, [(50, IDLE_REENGAGE_LINE)]),
        (120, [(110, IDLE_REENGAGE_LINE)]),
    ],
    ids=[
        "check-in-before-zero-goodbye-only",
        "check-in-below-min-silence",
        "check-in-at-min-silence-floor",
        "default-lead-before-hangup",
        "scales-with-patience-60",
        "scales-with-patience-120",
    ],
)
async def test_idle_checkin_schedule_across_patience(timeout, expected):
    assert await _idle_schedule(timeout) == expected


async def test_telephony_drops_own_nudge_echo_during_playback():
    handler = make_call_handler(clock=DrivenClock())
    handler.clock.idle_for(100.0)
    handler._idle_reengaged = True
    handler._cp_self_speech = IDLE_FAREWELL_LINE
    handler.update_call_messages = AsyncMock()

    await handler._cp_caller_turns_self_speech(True)
    await spoken_turn(handler, 2.0, 0.99)
    handler._cp_replay.bind_input("input_nudge_echo")
    assert handler.caller_turn.provisional_pending
    assert handler._cp_replay.is_current_input("input_nudge_echo")

    await handler._handle_transcription({"item_id": "input_nudge_echo", "transcript": IDLE_FAREWELL_LINE})

    assert handler.clock.elapsed_silence() >= 100.0
    assert handler._idle_reengaged is True
    assert handler.turn.caller_speaking is False
    handler.update_call_messages.assert_not_awaited()


async def test_telephony_cp_play_pcm_holds_echo_guard_through_tail(monkeypatch):
    handler = _make_lifecycle_handler()
    flags: list[tuple[float, bool]] = []

    async def rec_sleep(seconds):
        flags.append((seconds, handler._idle_nudge_in_flight))

    monkeypatch.setattr("asyncio.sleep", rec_sleep)

    await handler._cp_play_pcm(
        SynthesizedSpeech(b"\x00\x00" * 200, ()),
        8000,
        IDLE_REENGAGE_LINE,
        None,
        HeardSourceEnum.CHECK_IN,
    )

    assert all(flag for _, flag in flags)
    assert TIMEOUTS.IDLE_ECHO_TAIL <= flags[-1][0] <= TIMEOUTS.IDLE_ECHO_TAIL + 0.025
    assert handler._idle_nudge_in_flight is False


async def test_telephony_injected_audio_stays_out_of_turn_tracker():
    handler = _make_lifecycle_handler()
    handler.telephony = AsyncMock()
    handler.telephony.send_audio = AsyncMock(return_value=True)
    handler.recorder = None
    handler.live_manager = None
    handler.pcm_mirror_warned = set()
    handler.send_mark = AsyncMock()

    await handler._cp_play_pcm(
        SynthesizedSpeech(b"\x00\x00" * 240, ()),
        8000,
        IDLE_REENGAGE_LINE,
        None,
        HeardSourceEnum.CHECK_IN,
    )

    assert handler.turn.last_assistant_item is None


async def test_mirror_pcm_warns_once_per_source():
    handler = make_call_handler()
    handler.call_id = "test-mirror"
    handler.call = SimpleNamespace(id="call-mirror")
    handler.live_manager = None
    handler.recorder = SimpleNamespace(enqueue=MagicMock(side_effect=RuntimeError("disk full")))
    handler.pcm_mirror_warned = set()
    frame = base64.b64encode(b"\xff" * 160).decode()

    with patch("src.handlers.call.logger") as log:
        await handler._mirror_pcm(frame, AudioSourceEnum.CALLER)
        await handler._mirror_pcm(frame, AudioSourceEnum.CALLER)
        await handler._mirror_pcm(frame, AudioSourceEnum.OPERATOR)

    assert handler.recorder.enqueue.call_count == 3
    assert handler.pcm_mirror_warned == {AudioSourceEnum.CALLER, AudioSourceEnum.OPERATOR}
    assert log.warning.call_count == 2


async def test_nudge_audio_does_not_reset_the_silence_clock():
    handler = _make_lifecycle_handler()
    handler.telephony = AsyncMock()
    handler.telephony.send_audio = AsyncMock(return_value=True)
    handler.send_mark = AsyncMock()
    handler.recorder = None
    handler.live_manager = None
    handler.pcm_mirror_warned = set()
    handler.turn.discarded_item_id = None
    handler.state.latest_media_timestamp = 42
    delta = base64.b64encode(b"\x00" * 160).decode()

    handler.clock = ConversationClock()
    await handler.handle_audio_delta({"item_id": "a", "delta": delta})
    assert handler.clock.elapsed_silence() < 0.5

    handler.clock = ConversationClock()
    handler.clock.idle_for(5.0)
    await handler._emit_audio_frame(delta)
    assert handler.clock.elapsed_silence() == pytest.approx(5.0, abs=0.5)


async def test_silence_monitor_nudges_then_hangs_up_if_unanswered(monkeypatch):
    handler = _make_lifecycle_handler()
    handler.request_hangup = AsyncMock()
    handler._cp_play_reengagement = AsyncMock()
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
    handler.request_hangup.assert_awaited_once_with()
    assert handler.hangup_state.silence_timeout is True


async def test_injected_audio_streams_paced_frames(monkeypatch):
    handler = _make_lifecycle_handler()
    monkeypatch.setattr("asyncio.sleep", AsyncMock())

    await handler._cp_play_pcm(
        SynthesizedSpeech(b"\x00\x00" * 800, ()),
        8000,
        IDLE_REENGAGE_LINE,
        None,
        HeardSourceEnum.CHECK_IN,
    )

    assert handler.telephony.send_audio.await_count == 5
    assert handler._idle_nudge_in_flight is False


async def test_injected_audio_aborts_when_call_finalized(monkeypatch):
    handler = _make_lifecycle_handler()
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    handler.state.finalized = True

    await handler._cp_play_pcm(
        SynthesizedSpeech(b"\x00\x00" * 2000, ()),
        8000,
        IDLE_REENGAGE_LINE,
        None,
        HeardSourceEnum.CHECK_IN,
    )

    handler.telephony.send_audio.assert_not_awaited()
    assert handler._idle_nudge_in_flight is False


async def test_post_call_artefacts_go_to_the_assistant_that_answered_not_the_one_that_took_over(monkeypatch):
    handler = _make_lifecycle_handler()
    handler.call = SimpleNamespace(
        id=uuid4(),
        assistant_id=uuid4(),
        call_sid="CA_test",
        direction=CallDirectionEnum.INCOMING,
        messages=[],
    )
    handler.owning_config = SimpleNamespace(
        transcript_email_recipients=["reception@example.com"],
        self_improve_enabled=True,
    )
    handler.assistant_config = make_assistant_config(
        transcript_email_recipients=["irina@example.com"],
        self_improve_enabled=False,
    )
    handler.state.messages = []
    emails = AsyncMock()
    reflect = AsyncMock()
    monkeypatch.setattr("src.handlers.call.send_transcript_email_task.kiq", emails)
    monkeypatch.setattr("src.handlers.call.reflect_on_call_task.kiq", reflect)
    monkeypatch.setattr("src.handlers.call.analyze_post_call", AsyncMock(side_effect=RuntimeError("skip")))
    monkeypatch.setattr("src.handlers.call.persist_call_record", AsyncMock())

    await handler._run_post_call_analysis(EndCallReasonEnum.USER_HANGUP)

    assert emails.await_args.args[1] == ["reception@example.com"]
    reflect.assert_awaited_once()


async def _prepare_resolved_call_conversion(handler, monkeypatch):
    handler.call.status = CallStatusEnum.COMPLETED
    handler.call.started_at = utcnow() - timedelta(seconds=10)
    handler.call.ended_at = utcnow()
    handler.call.end_call_reason = EndCallReasonEnum.USER_HANGUP
    handler.call.call_sid = f"RM_{uuid4().hex}"
    handler.call.called_number = "+70001234567"
    handler.call.outgoing_number = "+70007654321"
    handler.owning_config = make_assistant_config(transcript_email_recipients=[], self_improve_enabled=False)
    async with db_context() as db:
        await db.execute(
            update(Workspace)
            .where(Workspace.id == handler.call.workspace_id)
            .values(attribution={"ym_client_id": "resolved-call-test"})
        )
        await db.execute(
            update(Call)
            .where(Call.id == handler.call.id)
            .values(
                call_sid=handler.call.call_sid,
                called_number=handler.call.called_number,
                outgoing_number=handler.call.outgoing_number,
            )
        )
        await db.commit()
    await persist_call_record(handler.call)
    analysis = PostCallAnalysis(
        extracted_data=SpokenFacts(),
        requested_operations=[],
        outcome=CallOutcomeEnum.RESOLVED,
        conclusions=[
            CallConclusion(
                kind=ConclusionKindEnum.INFORMATION,
                request_summary="Клиент уточнил время работы",
                caller_turn=0,
                caller_excerpt="Во сколько закрываетесь?",
                answer_turn=0,
                answer_summary="Ассистент сообщил, что компания работает до шести",
            )
        ],
        sentiment=SentimentEnum.NEUTRAL,
        sentiment_score=0,
    )
    agent = AsyncMock(return_value=SimpleNamespace(output=analysis, usage=None))
    monkeypatch.setattr(post_call_agent, "run", agent)
    return agent


async def _save_resolved_call_exchange(handler, speaker):
    for message in (
        MessageInput(SpeakerEnum.CALLER, "Во сколько закрываетесь?", turn=TurnPlacementEnum.NEW_TURN),
        MessageInput(speaker, "Работаем до шести вечера", turn=TurnPlacementEnum.NEW_TURN),
    ):
        await handler.update_call_messages(message)
    await handler._cp_drain_history()


@pytest.mark.parametrize("speaker", [SpeakerEnum.ASSISTANT, SpeakerEnum.OPERATOR])
async def test_first_resolved_call_conversion_preserves_legacy_and_deduplicates(
    committed_handler,
    monkeypatch,
    speaker,
):
    handler = committed_handler
    await _prepare_resolved_call_conversion(handler, monkeypatch)
    await _save_resolved_call_exchange(handler, speaker)
    persisted_ended_at = handler.call.ended_at
    handler.call.ended_at += timedelta(seconds=5)
    async with db_context() as db:
        legacy = ConversionEvent(
            workspace_id=handler.call.workspace_id,
            goal=ConversionGoalEnum.ACTIVATION,
            occurred_at=handler.call.started_at,
            status=ConversionStatusEnum.UPLOADED,
        )
        db.add(legacy)
        await db.commit()
    for _ in range(2):
        await handler._run_post_call_analysis(EndCallReasonEnum.USER_HANGUP)
    async with db_context() as db:
        saved = await db.get_one(Call, handler.call.id)
        events = list(
            await db.scalars(select(ConversionEvent).where(ConversionEvent.workspace_id == saved.workspace_id))
        )
        speech = list(await db.scalars(select(Message).where(Message.call_id == saved.id).order_by(Message.sequence)))
    assert saved.outcome is CallOutcomeEnum.RESOLVED
    assert saved.status is CallStatusEnum.COMPLETED
    assert saved.end_call_reason is EndCallReasonEnum.USER_HANGUP
    assert saved.ended_at == persisted_ended_at
    assert [message.speaker for message in speech] == [SpeakerEnum.CALLER, speaker]
    assert {event.goal for event in events} == {ConversionGoalEnum.ACTIVATION, ConversionGoalEnum.FIRST_RESOLVED_CALL}
    assert len(events) == 2
    old = next(event for event in events if event.goal is ConversionGoalEnum.ACTIVATION)
    fresh = next(event for event in events if event.goal is ConversionGoalEnum.FIRST_RESOLVED_CALL)
    assert (old.id, old.status, old.occurred_at) == (legacy.id, legacy.status, legacy.occurred_at)
    assert fresh.status is ConversionStatusEnum.PENDING
    assert fresh.occurred_at == persisted_ended_at
    assert fresh.occurred_at != handler.call.ended_at
    assert fresh.price_minor is None
    assert fresh.currency is None


@pytest.mark.parametrize("case", ["empty", "greeting", "no_answer", "analysis_failed"])
async def test_finalization_never_converts_without_resolved_analysis(committed_handler, monkeypatch, case):
    handler = committed_handler
    agent = await _prepare_resolved_call_conversion(handler, monkeypatch)
    if case == "greeting":
        await handler.update_call_messages(MessageInput(SpeakerEnum.ASSISTANT, "Здравствуйте, чем помочь?"))
    elif case == "analysis_failed":
        await _save_resolved_call_exchange(handler, SpeakerEnum.ASSISTANT)
        agent.side_effect = RuntimeError("analysis unavailable")
        stale = {
            "summary": "Предыдущее неподтверждённое резюме",
            "sentiment": SentimentEnum.POSITIVE,
            "sentiment_score": 1,
            "mood_curve": [{"score": 1, "caller_turn_index": 0}],
        }
        async with db_context() as db:
            await db.execute(update(Call).where(Call.id == handler.call.id).values(**stale))
            await db.commit()
        for field, value in stale.items():
            setattr(handler.call, field, value)
    await handler._cp_drain_history()
    handler.state.call_start_time = handler.call.started_at
    handler._save_recording = AsyncMock()
    handler._bill_and_settle = AsyncMock()
    handler._broadcast_and_notify = AsyncMock()
    handler._end_call_session = AsyncMock()
    monkeypatch.setattr(call_module, "kick_webhook_dispatch", AsyncMock())
    if case == "no_answer":
        monkeypatch.setattr(handler, "_determine_end_call_reason", lambda: EndCallReasonEnum.NO_ANSWER)
        async with db_context() as db:
            await db.execute(
                update(Call).where(Call.id == handler.call.id).values(end_call_reason=EndCallReasonEnum.NO_ANSWER)
            )
            await db.commit()
    await handler.finalize_call_once()
    async with db_context() as db:
        saved = await db.get_one(Call, handler.call.id)
        events = list(
            await db.scalars(select(ConversionEvent).where(ConversionEvent.workspace_id == saved.workspace_id))
        )
    assert saved.outcome is (
        CallOutcomeEnum.ANALYSIS_FAILED if case == "analysis_failed" else CallOutcomeEnum.NO_CONNECTION
    )
    if case == "analysis_failed":
        assert (saved.summary, saved.sentiment, saved.sentiment_score, saved.mood_curve) == (None, None, None, None)
    assert not events


@pytest.mark.parametrize("outcome", [value for value in CallOutcomeEnum if value is not CallOutcomeEnum.RESOLVED])
async def test_first_resolved_call_excludes_nonresolved_outcomes(committed_handler, monkeypatch, outcome):
    handler = committed_handler
    await _prepare_resolved_call_conversion(handler, monkeypatch)
    await _save_resolved_call_exchange(handler, SpeakerEnum.ASSISTANT)
    result = PostCallResult(outcome, "Итог разговора", None, "Разговор состоялся", SentimentEnum.NEUTRAL, 0, [], None)
    monkeypatch.setattr(call_module, "analyze_post_call", AsyncMock(return_value=result))
    await handler._run_post_call_analysis(EndCallReasonEnum.USER_HANGUP)
    async with db_context() as db:
        saved = await db.get_one(Call, handler.call.id)
        assert saved.outcome is outcome
        assert (
            await db.scalar(select(ConversionEvent).where(ConversionEvent.workspace_id == saved.workspace_id)) is None
        )


@pytest.mark.parametrize(
    "case",
    ["error_status", "error_end", "silence_timeout", "media_lost", "missing_sid", "missing_end", "demo", "organic"],
)
async def test_first_resolved_call_rechecks_persisted_eligibility(committed_handler, monkeypatch, case):
    handler = committed_handler
    await _prepare_resolved_call_conversion(handler, monkeypatch)
    await _save_resolved_call_exchange(handler, SpeakerEnum.ASSISTANT)
    values = {
        "error_status": {"status": CallStatusEnum.ERROR},
        "error_end": {"end_call_reason": EndCallReasonEnum.ERROR},
        "silence_timeout": {"end_call_reason": EndCallReasonEnum.SILENCE_TIMEOUT},
        "media_lost": {"end_call_reason": EndCallReasonEnum.MEDIA_LOST},
        "missing_sid": {"call_sid": None},
        "missing_end": {"ended_at": None},
        "demo": {},
        "organic": {},
    }[case]
    async with db_context() as db:
        if values:
            await db.execute(update(Call).where(Call.id == handler.call.id).values(**values))
        elif case == "demo":
            await db.execute(
                update(Workspace).where(Workspace.id == handler.call.workspace_id).values(slug=DEMO_WORKSPACE_SLUG)
            )
        elif case == "organic":
            await db.execute(
                update(Workspace).where(Workspace.id == handler.call.workspace_id).values(attribution=None)
            )
        await db.commit()
    await handler._run_post_call_analysis(EndCallReasonEnum.USER_HANGUP)
    async with db_context() as db:
        saved = await db.get_one(Call, handler.call.id)
        assert saved.outcome is CallOutcomeEnum.RESOLVED
        assert (
            await db.scalar(select(ConversionEvent).where(ConversionEvent.workspace_id == saved.workspace_id)) is None
        )


@pytest.mark.parametrize("case", ["unpersisted", "only_caller", "reversed", "interrupted", "internal", "punctuation"])
async def test_first_resolved_call_requires_persisted_caller_then_reply(committed_handler, monkeypatch, case):
    handler = committed_handler
    await _prepare_resolved_call_conversion(handler, monkeypatch)
    messages = [
        MessageInput(SpeakerEnum.CALLER, "Во сколько закрываетесь?"),
        MessageInput(SpeakerEnum.ASSISTANT, "Работаем до шести вечера"),
    ]
    if case == "only_caller":
        messages.pop()
    elif case == "reversed":
        messages.reverse()
    elif case == "interrupted":
        messages[1] = replace(messages[1], interrupted=True)
    elif case == "internal":
        messages[1] = replace(messages[1], kind=MessageKindEnum.INTERNAL)
    elif case == "punctuation":
        messages[0] = replace(messages[0], content="…")
    if case != "unpersisted":
        for message in messages:
            await handler.update_call_messages(message)
        await handler._cp_drain_history()
    else:
        handler.state.messages = messages
    result = PostCallResult(
        CallOutcomeEnum.RESOLVED, "Итог разговора", None, "Разговор состоялся", SentimentEnum.NEUTRAL, 0, [], None
    )
    monkeypatch.setattr(call_module, "analyze_post_call", AsyncMock(return_value=result))
    await handler._run_post_call_analysis(EndCallReasonEnum.USER_HANGUP)
    async with db_context() as db:
        saved = await db.get_one(Call, handler.call.id)
        assert saved.outcome is CallOutcomeEnum.RESOLVED
        assert (
            await db.scalar(select(ConversionEvent).where(ConversionEvent.workspace_id == saved.workspace_id)) is None
        )


@pytest.mark.parametrize("failed_step", ["persistence", "conversion"])
async def test_first_resolved_call_failure_does_not_retry_analysis_or_billing(
    committed_handler,
    monkeypatch,
    failed_step,
):
    handler = committed_handler
    agent = await _prepare_resolved_call_conversion(handler, monkeypatch)
    await _save_resolved_call_exchange(handler, SpeakerEnum.ASSISTANT)
    target = "persist_call_record" if failed_step == "persistence" else "emit_attributed_conversion"
    monkeypatch.setattr(call_module, target, AsyncMock(side_effect=RuntimeError("database unavailable")))
    billing = AsyncMock(side_effect=AssertionError("post-call conversion cannot settle billing"))
    monkeypatch.setattr(handler, "_bill_and_settle", billing)
    await handler._run_post_call_analysis(EndCallReasonEnum.USER_HANGUP)
    async with db_context() as db:
        saved = await db.get_one(Call, handler.call.id)
        assert saved.outcome is (None if failed_step == "persistence" else CallOutcomeEnum.RESOLVED)
        assert (
            await db.scalar(select(ConversionEvent).where(ConversionEvent.workspace_id == saved.workspace_id)) is None
        )
    agent.assert_awaited_once()
    billing.assert_not_awaited()


@pytest.mark.parametrize("analysis_available", [True, False])
async def test_journal_persists_the_committed_time_after_a_correction(
    committed_handler,
    monkeypatch,
    analysis_available,
):
    handler = committed_handler
    messages = [
        MessageInput(SpeakerEnum.CALLER, "Перезвоните завтра в три"),
        MessageInput(SpeakerEnum.ASSISTANT, "Завтра в три?"),
        MessageInput(SpeakerEnum.CALLER, "Нет, лучше в четыре"),
        MessageInput(SpeakerEnum.ASSISTANT, "Перезвонить в четыре часа?"),
        MessageInput(SpeakerEnum.CALLER, "Да, подтверждаю"),
    ]
    for message in messages:
        await handler.update_call_messages(message)
    await handler._cp_drain_history()
    seed_callback(handler, "2026-11-17T13:00:00+00:00|")
    analysis = PostCallAnalysis(
        extracted_data=SpokenFacts(),
        requested_operations=[ConclusionKindEnum.SCHEDULE_CALLBACK],
        conclusions=[
            CallConclusion(
                kind=ConclusionKindEnum.SCHEDULE_CALLBACK,
                request_summary="Попросил перезвонить",
                caller_turn=1,
                agreed_terms={"время": "2026-11-17 16:00", "телефон": None},
                caller_excerpt="Нет, лучше в четыре",
                answer_turn=None,
                answer_summary=None,
            )
        ],
        sentiment=SentimentEnum.NEUTRAL,
        sentiment_score=0,
        outcome=CallOutcomeEnum.RESOLVED,
    )
    agent = AsyncMock(return_value=SimpleNamespace(output=analysis, usage=RunUsage()))
    monkeypatch.setattr(post_call_agent, "run", agent)
    if not analysis_available:
        monkeypatch.setattr(call_module, "analyze_post_call", AsyncMock(side_effect=RuntimeError("unavailable")))
    await handler._run_post_call_analysis(EndCallReasonEnum.USER_HANGUP)
    async with db_context() as db:
        stored = await db.get(Call, handler.call.id)
        assert stored.outcome_extracted_data == {
            "scheduled_callback_at": "2026-11-17T13:00:00+00:00",
            **({"callback_time": "Нет, лучше в четыре"} if analysis_available else {}),
        }
        if analysis_available:
            assert '"schedule_callback":["время","телефон"]' in agent.await_args.args[0]
            assert "2026-11-17 16:00" not in agent.await_args.args[0]
            assert stored.outcome is CallOutcomeEnum.RESOLVED
            assert "Назначен перезвон" in stored.summary
        else:
            assert stored.outcome is None


@pytest.mark.parametrize(
    "has_receipt,has_callback,heard_confirmation,has_caller",
    [
        (False, False, False, True),
        (True, True, False, True),
        (True, True, True, True),
        (True, False, False, False),
        (False, True, False, False),
    ],
)
async def test_post_call_analysis_persists_receipts_and_its_actual_model_tariff(
    committed_handler,
    monkeypatch,
    has_receipt,
    has_callback,
    heard_confirmation,
    has_caller,
):
    handler = committed_handler
    receipt = ActionOutcome(
        assistant_id=None,
        assistant_name="Анна",
        tool_name="crm_create_booking",
        outcome=IntegrationOutcomeStatusEnum.UNKNOWN,
        summary="Результат не подтверждён",
    )
    messages = [MessageInput(SpeakerEnum.CALLER, "Запишите меня завтра")] if has_caller else []
    if has_receipt:
        messages.append(MessageBuilder.action_message(receipt, None))
    if heard_confirmation:
        messages.append(MessageInput(SpeakerEnum.ASSISTANT, "Вы записаны"))
    for message in messages:
        await handler.update_call_messages(message)
    await handler._cp_drain_history()
    callback = "2026-10-04T12:00:00+00:00|"
    if has_callback:
        seed_callback(handler, callback)
    prompts = []
    usage = RunUsage(input_tokens=4000, output_tokens=200, cache_read_tokens=1000)
    summary = ". ".join(
        part
        for present, part in (
            (has_caller, "Собеседник: «Запишите меня завтра»"),
            (has_receipt, "Результат действия не подтверждён"),
            (has_callback, "Назначен перезвон"),
            (has_caller and not has_receipt, "Выполнение просьбы не подтверждено"),
        )
        if present
    )
    outcome_summary = summary
    outcome = CallOutcomeEnum.PARTIAL if has_receipt or has_callback else CallOutcomeEnum.UNRESOLVED

    async def analyze(prompt):
        prompts.append(prompt)
        return SimpleNamespace(
            output=PostCallAnalysis(
                extracted_data=SpokenFacts(),
                requested_operations=[ConclusionKindEnum.ACTION],
                conclusions=[
                    CallConclusion(
                        kind=ConclusionKindEnum.ACTION,
                        request_summary="Клиент попросил записать его завтра",
                        caller_turn=0,
                        caller_excerpt=None,
                        answer_turn=None,
                        answer_summary=None,
                    )
                ]
                if has_caller
                else [],
                outcome=outcome,
                sentiment=SentimentEnum.NEUTRAL,
                sentiment_score=0,
            ),
            usage=usage,
        )

    monkeypatch.setattr(post_call_agent, "run", analyze)
    await handler._run_post_call_analysis(EndCallReasonEnum.USER_HANGUP)

    async with db_context() as db:
        stored = await db.get(Call, handler.call.id)
        actions = list((await db.scalars(select(Message).where(Message.call_id == handler.call.id))).all())
        cost = await db.scalar(
            select(CostEvent).where(
                CostEvent.call_id == handler.call.id,
                CostEvent.category == CostCategoryEnum.POST_CALL_ANALYSIS,
            )
        )
    if has_callback:
        assert stored.outcome_extracted_data == {
            "scheduled_callback_at": handler._cp_callback_result_notice.terms.callback_dt.isoformat()
        }
    assert stored.outcome is outcome
    assert stored.outcome_summary == outcome_summary
    assert stored.summary == summary
    assert len(actions) == has_caller + has_receipt + heard_confirmation
    assert len(prompts) == 1
    assert ('"outcome":"unknown"' in prompts[0]) is has_receipt
    assert ('"schedule_callback":[' in prompts[0]) is has_callback
    assert callback not in prompts[0]
    assert cost.source == POST_CALL_MODEL
    assert cost.detail["usage"] == {
        Unit.INPUT_TEXT_TOKEN.value: 3000,
        Unit.CACHED_INPUT_TEXT_TOKEN.value: 1000,
        Unit.OUTPUT_TEXT_TOKEN.value: 200,
    }
    assert cost.amount_minor == round(
        price_usage(
            POST_CALL_MODEL,
            {
                Unit.INPUT_TEXT_TOKEN: 3000,
                Unit.CACHED_INPUT_TEXT_TOKEN: 1000,
                Unit.OUTPUT_TEXT_TOKEN: 200,
            },
        )
        * 100
    )


async def test_post_call_summary_reaches_persisted_telegram_and_email_projections(
    committed_handler,
    monkeypatch,
    configured_telegram,
    clean_notification_registry,
    mock_send_email,
):
    handler = committed_handler
    recipient = f"summary-{uuid4().hex}@example.com"
    chat_id = "123456789"
    async with db_context() as db:
        user = User(email=recipient, password_hash="unused", is_active=True)
        db.add(user)
        await db.flush()
        db.add(
            WorkspaceMembership(
                user_id=user.id,
                workspace_id=handler.call.workspace_id,
                role=WorkspaceRoleEnum.OWNER,
                joined_at=utcnow(),
            )
        )
        db.add_all(
            UserNotificationChannel(
                user_id=user.id,
                kind=kind,
                status=NotificationChannelStatusEnum.ACTIVE,
                destination=destination,
            )
            for kind, destination in (
                (NotificationChannelKindEnum.EMAIL, recipient),
                (NotificationChannelKindEnum.TELEGRAM, chat_id),
            )
        )
        await db.commit()
    CHANNELS.update(
        {
            NotificationChannelKindEnum.EMAIL: EMAIL_NOTIFICATION_SPEC,
            NotificationChannelKindEnum.TELEGRAM: TELEGRAM_NOTIFICATION_SPEC,
        }
    )
    telegram_send = AsyncMock(return_value={"message_id": 1})
    monkeypatch.setattr(TelegramBotClient, "send_message", telegram_send)
    question = "Сколько стоит консультация в салоне <Лён & шёлк>?"
    answer = "Консультация стоит 3200 рублей."
    request = (
        "Запишите меня завтра после обеда. До полудня я занят на работе. "
        "Пожалуйста, не предлагайте утреннее время: мне нужна вторая половина дня."
    )
    receipt = ActionOutcome(
        assistant_id=None,
        assistant_name="Анна",
        tool_name="crm_create_booking",
        outcome=IntegrationOutcomeStatusEnum.UNKNOWN,
        summary="PRIVATE_VENDOR_RECEIPT: Вы записаны",
    )
    for message in (
        MessageInput(SpeakerEnum.CALLER, question),
        MessageInput(SpeakerEnum.ASSISTANT, answer),
        MessageInput(SpeakerEnum.CALLER, request),
        MessageBuilder.action_message(receipt, None),
    ):
        await handler.update_call_messages(message)
    await handler._cp_drain_history()
    expected_summary = (
        "Клиент уточнил стоимость консультации в салоне <Лён & шёлк>. Ассистент назвал стоимость консультации — 3200 рублей. "
        f"Собеседник: «{request.removesuffix('.')}». Результат действия не подтверждён"
    )
    expected_outcome_summary = (
        "Результат действия не подтверждён: 1. "
        "Клиент уточнил стоимость консультации в салоне <Лён & шёлк>. "
        f"Собеседник: «{request.removesuffix('.')}». Подробнее в резюме"
    )
    analyze = AsyncMock(
        return_value=SimpleNamespace(
            output=PostCallAnalysis(
                extracted_data=SpokenFacts(),
                requested_operations=[ConclusionKindEnum.ACTION],
                conclusions=[
                    CallConclusion(
                        kind=ConclusionKindEnum.INFORMATION,
                        request_summary="Клиент уточнил стоимость консультации в салоне <Лён & шёлк>",
                        caller_turn=0,
                        caller_excerpt=question,
                        answer_turn=0,
                        answer_summary="Ассистент назвал стоимость консультации — 3200 рублей",
                    ),
                    CallConclusion(
                        kind=ConclusionKindEnum.ACTION,
                        request_summary=(
                            "Попросил записать его завтра после обеда; до полудня он занят на работе и не может прийти утром, "
                            "поэтому утреннее время ему не подходит"
                        ),
                        caller_turn=1,
                        caller_excerpt=None,
                        answer_turn=None,
                        answer_summary=None,
                    ),
                ],
                outcome=CallOutcomeEnum.RESOLVED,
                sentiment=SentimentEnum.NEUTRAL,
                sentiment_score=0,
            ),
            usage=None,
        )
    )
    monkeypatch.setattr(post_call_agent, "run", analyze)
    await handler._run_post_call_analysis(EndCallReasonEnum.USER_HANGUP)

    async with db_context() as db:
        stored = await db.get(Call, handler.call.id)
        assert stored.summary == expected_summary
        assert stored.outcome_summary == expected_outcome_summary
        assert len(stored.outcome_summary) <= 280 < len(stored.summary)
        assert stored.outcome is CallOutcomeEnum.PARTIAL
    handler.call.summary = "UNPERSISTED_SUMMARY"
    result = await notify_workspace_new_call_task(str(handler.call.id))
    assert result["results"][str(user.id)] == {"email": True, "telegram": True}
    (notification_email,) = mock_send_email.await_args_list
    assert notification_email.kwargs["to"] == recipient
    notification_html = notification_email.kwargs["html"]
    telegram_send.assert_awaited_once()
    telegram = telegram_send.await_args.kwargs
    assert telegram["chat_id"] == chat_id
    assert telegram["parse_mode"] == "HTML"
    assert f"Резюме: {escape(expected_summary)}" in telegram["text"]
    assert len(telegram["text"].encode("utf-16-le")) // 2 <= 4096
    summary_html = "<br>".join(escape(line) for line in expected_summary.splitlines())
    assert f"Резюме: {unescape(summary_html)}</p>" in unescape(notification_html)

    result = await send_transcript_email_task(str(handler.call.id), [recipient])
    assert result["status"] == "sent"
    assert mock_send_email.await_count == 2
    transcript_email = mock_send_email.await_args
    assert transcript_email.kwargs["to"] == [recipient]
    transcript_html = transcript_email.kwargs["html"]
    assert "<h2>Итог</h2>" in transcript_html
    assert f"<p>{unescape(summary_html)}</p>" in unescape(transcript_html)
    assert escape(question) in transcript_html and answer in transcript_html and request in transcript_html
    for rendered in (telegram["text"], notification_html, transcript_html):
        assert CONFIG.call_url(handler.call.id) in rendered
        assert "&lt;Лён &amp; шёлк&gt;" in rendered
        assert "<Лён & шёлк>" not in rendered
        assert expected_outcome_summary not in rendered
        assert "UNPERSISTED_SUMMARY" not in rendered
        assert "PRIVATE_VENDOR_RECEIPT" not in rendered
        assert "Вы записаны" not in rendered
    analyze.assert_awaited_once()


async def test_enforce_max_call_length_terminates_without_recording_the_end(
    monkeypatch,
    silent_line_synthesis,
    platform_speech_costs,
):
    handler = _make_lifecycle_handler()
    handler.finalize_call_once = AsyncMock()
    handler.lifecycle_manager.terminate_call = AsyncMock(return_value=True)
    handler.lifecycle_manager.close_connections = AsyncMock()
    monkeypatch.setattr("asyncio.sleep", AsyncMock())

    await handler.lifecycle_manager.enforce_max_call_length(300)

    handler.lifecycle_manager.terminate_call.assert_awaited_once()
    handler.lifecycle_manager.close_connections.assert_awaited_once()
    handler.finalize_call_once.assert_not_awaited()


async def test_enforce_max_call_length_skips_when_already_finalized(monkeypatch):
    handler = _make_lifecycle_handler()
    handler.state.finalized = True
    handler.finalize_call_once = AsyncMock()
    handler.lifecycle_manager.terminate_call = AsyncMock(return_value=True)
    monkeypatch.setattr("asyncio.sleep", AsyncMock())

    await handler.lifecycle_manager.enforce_max_call_length(300)

    handler.lifecycle_manager.terminate_call.assert_not_called()


async def test_receive_from_provider_hangs_up_after_its_audio_on_stream_error(monkeypatch):
    handler = _make_lifecycle_handler()
    handler.call.workspace_id = uuid4()
    availability = AsyncMock()
    monkeypatch.setattr("src.handlers.call.publish_whisper_availability", availability)
    handler.provider = ModelProviderEnum.YANDEX
    handler.finalize_call_once = AsyncMock()
    handler.lifecycle_manager.wait_for_playback_then_hangup = AsyncMock()
    handler.event_dispatcher = EventDispatcher("Conversation")
    handler._setup_event_handlers()

    class _BoomTape:
        state = SimpleNamespace(name="CLOSED")

        def __aiter__(self):
            return self._gen()

        async def _gen(self):
            raise RuntimeError("provider stream died")
            yield

    handler.provider_ws = _BoomTape()
    await handler.receive_from_provider()
    await handler.tasks.hangup_playback

    assert handler.hangup_state.requested is True
    assert handler.hangup_state.provider_error is True
    handler.lifecycle_manager.wait_for_playback_then_hangup.assert_awaited_once()
    handler.finalize_call_once.assert_not_awaited()
    availability.assert_awaited_once_with(handler.call.workspace_id, handler.call.id, False)


async def test_lifecycle_request_hangup_marks_state_and_spawns_playback():
    handler = _make_lifecycle_handler()
    handler.lifecycle_manager.wait_for_playback_then_hangup = AsyncMock()

    await handler.lifecycle_manager.request_hangup()

    assert handler.hangup_state.requested is True
    assert handler.hangup_state.attempts == 1
    assert handler.tasks.hangup_playback is not None
    await handler.tasks.hangup_playback


async def test_lifecycle_request_hangup_is_idempotent():
    handler = _make_lifecycle_handler()
    handler.hangup_state.requested = True
    handler.lifecycle_manager.wait_for_playback_then_hangup = AsyncMock()

    await handler.lifecycle_manager.request_hangup()

    handler.lifecycle_manager.wait_for_playback_then_hangup.assert_not_called()


async def test_wait_for_playback_terminates_and_closes_without_recording_the_end():
    handler = _make_lifecycle_handler()
    lm = handler.lifecycle_manager
    lm.terminate_call = AsyncMock(return_value=True)
    lm.close_connections = AsyncMock()
    handler.finalize_call_once = AsyncMock()

    await lm.wait_for_playback_then_hangup()

    lm.terminate_call.assert_awaited_once()
    lm.close_connections.assert_awaited_once()
    handler.finalize_call_once.assert_not_awaited()


async def test_wait_for_playback_retries_on_termination_failure(monkeypatch):
    handler = _make_lifecycle_handler()
    lm = handler.lifecycle_manager
    lm.terminate_call = AsyncMock(return_value=False)
    handler.hangup_state.attempts = 0
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    lm.request_hangup = AsyncMock()

    await lm.wait_for_playback_then_hangup()

    lm.request_hangup.assert_awaited_once()
    assert handler.hangup_state.requested is False


async def test_wait_for_playback_stops_retrying_at_max_attempts(monkeypatch):
    handler = _make_lifecycle_handler()
    lm = handler.lifecycle_manager
    lm.terminate_call = AsyncMock(return_value=False)
    lm.close_connections = AsyncMock()
    handler.finalize_call_once = AsyncMock()
    handler.hangup_state.attempts = handler.hangup_state.max_attempts
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    lm.request_hangup = AsyncMock()

    await lm.wait_for_playback_then_hangup()

    lm.request_hangup.assert_not_called()
    lm.close_connections.assert_awaited_once()
    handler.finalize_call_once.assert_not_awaited()


async def test_terminate_call_without_call_sid_returns_false():
    handler = _make_lifecycle_handler()
    handler.call.call_sid = None

    assert await handler.lifecycle_manager.terminate_call() is False


async def test_terminate_call_success_invokes_carrier():
    handler = _make_lifecycle_handler()
    handler.call.call_sid = "CA1"
    handler.telephony_control.terminate_call = AsyncMock(return_value=True)

    assert await handler.lifecycle_manager.terminate_call() is True
    handler.telephony_control.terminate_call.assert_awaited_once_with("CA1")


async def test_terminate_call_failure_records_error():
    handler = _make_lifecycle_handler()
    handler.call.call_sid = "CA1"
    handler.telephony_control.terminate_call = AsyncMock(return_value=False)

    assert await handler.lifecycle_manager.terminate_call() is False
    assert handler.update_call_messages.await_count >= 1


async def test_close_connections_closes_both_sockets():
    handler = _make_lifecycle_handler()
    provider, caller = handler.provider_ws, handler.websocket

    await handler.lifecycle_manager.close_connections()

    provider.close.assert_awaited_once()
    caller.close.assert_awaited_once()


async def test_monitor_mode_keeps_the_session_heartbeat_alive():
    handler = _make_lifecycle_handler()
    handler.unregister_whisper_listener = AsyncMock()

    async def _forever():
        await asyncio.sleep(3600)

    handler.tasks.silence_monitor = asyncio.create_task(_forever())
    handler.tasks.session_heartbeat = asyncio.create_task(_forever())
    await asyncio.sleep(0)

    await handler.enter_monitor_mode("+79995556677")
    await asyncio.sleep(0)

    assert handler.tasks.silence_monitor.cancelled() or handler.tasks.silence_monitor.cancelling()
    assert not handler.tasks.session_heartbeat.done()

    handler.tasks.session_heartbeat.cancel()


async def test_closing_twice_closes_the_provider_once():
    handler = _make_lifecycle_handler()
    provider = handler.provider_ws

    await handler.lifecycle_manager.close_connections()
    await handler.lifecycle_manager.close_connections()

    provider.close.assert_awaited_once()
    assert handler.provider_ws is None


async def test_a_second_close_of_the_carrier_socket_does_not_propagate():
    handler = _make_lifecycle_handler()
    handler.websocket.close = AsyncMock(side_effect=[None, RuntimeError("already closed")])

    await handler.lifecycle_manager.close_connections()
    await handler.lifecycle_manager.close_connections()


async def test_the_carrier_socket_stays_addressable_after_close():
    handler = _make_lifecycle_handler()

    await handler.lifecycle_manager.close_connections()

    assert handler.websocket is not None


async def test_master_failsafe_terminates_without_recording_the_end(monkeypatch):
    handler = _make_lifecycle_handler()
    lm = handler.lifecycle_manager
    lm.terminate_call = AsyncMock(return_value=True)
    lm.close_connections = AsyncMock()
    handler.finalize_call_once = AsyncMock()
    monkeypatch.setattr("asyncio.sleep", AsyncMock())

    await lm.master_failsafe_termination(60)

    lm.terminate_call.assert_awaited_once()
    lm.close_connections.assert_awaited_once()
    handler.finalize_call_once.assert_not_awaited()


async def test_master_failsafe_skips_when_already_finalized(monkeypatch):
    handler = _make_lifecycle_handler()
    handler.state.finalized = True
    lm = handler.lifecycle_manager
    lm.terminate_call = AsyncMock()
    monkeypatch.setattr("asyncio.sleep", AsyncMock())

    await lm.master_failsafe_termination(60)

    lm.terminate_call.assert_not_called()


@pytest.mark.parametrize("winner", [None, CallStatusEnum.COMPLETED, CallStatusEnum.ERROR])
async def test_finalize_call_with_error_is_idempotent(committed_handler, monkeypatch, winner):
    handler = committed_handler
    handler.state.call_start_time = utcnow() - timedelta(seconds=30)
    handler.assistant_config.recording_enabled = False
    handler._run_post_call_analysis = AsyncMock()
    handler._end_call_session = AsyncMock()
    handler._broadcast_and_notify = AsyncMock()
    handler._save_recording = AsyncMock()

    async def persist_settlement():
        await persist_call_record(handler.call)

    handler._bill_and_settle = AsyncMock(side_effect=persist_settlement)
    entered, release = asyncio.Event(), asyncio.Event()
    notice_count = 0

    async def held_notice(*args):
        nonlocal notice_count
        notice_count += 1
        if notice_count == 1:
            entered.set()
            await release.wait()
        return False

    monkeypatch.setattr(handler, "_cp_play_reengagement", held_notice)
    if winner is None:
        handler.state.finalized = True
        before = handler.call.status
        await handler.finalize_call_with_error("late error")
        assert handler.call.status is before
        handler._save_recording.assert_not_awaited()
        handler._bill_and_settle.assert_not_awaited()
        return

    pending_error = asyncio.create_task(handler.finalize_call_with_error("late error"))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        if winner is CallStatusEnum.COMPLETED:
            await handler.finalize_call_once()
        else:
            await handler.finalize_call_with_error("winning error")
        ended_at = handler.call.ended_at
    finally:
        release.set()
        await pending_error

    async with db_context() as db:
        saved = await db.get_one(Call, handler.call.id)
        assert saved.status is winner
        assert saved.ended_at == ended_at
        assert saved.error == ("winning error" if winner is CallStatusEnum.ERROR else None)
    assert handler.call.status is winner
    handler._save_recording.assert_awaited_once()
    handler._bill_and_settle.assert_awaited_once()


async def test_finalize_with_error_saves_recording_and_runs_fraud(monkeypatch):
    handler = _make_lifecycle_handler()
    handler.call = Call(
        id=uuid4(),
        workspace_id=None,
        assistant_id=uuid4(),
        duration=0,
        billed_cost=0,
    )
    handler.state.call_start_time = utcnow()
    handler.recorder = None
    handler._save_recording = AsyncMock()
    handler._end_call_session = AsyncMock()

    @contextlib.asynccontextmanager
    async def _noop_db():
        yield AsyncMock()

    monkeypatch.setattr("src.handlers.call.db_context", _noop_db)
    monkeypatch.setattr("src.handlers.call.settle_call_usage", AsyncMock(return_value=0))
    fraud_kiq = AsyncMock()
    monkeypatch.setattr("src.handlers.call.detect_fraud_task", SimpleNamespace(kiq=fraud_kiq))

    await handler.finalize_call_with_error("boom")

    handler._save_recording.assert_awaited_once()
    fraud_kiq.assert_awaited_once_with(str(handler.call.id))


async def test_silence_timer_resets_only_for_forwarded_audio(monkeypatch):
    handler = make_call_handler()
    handler.call_id = "silence-reset"
    handler.state = CallState()
    handler.hangup_state = HangupState()
    handler.recorder = None
    handler.live_manager = None
    handler.provider_ws = AsyncMock(reply=None)
    handler.websocket = AsyncMock()
    handler.telephony = SimpleNamespace(
        stream_id="MZ",
        send_audio=AsyncMock(return_value=True),
        send_mark=AsyncMock(return_value=True),
    )
    audio = base64.b64encode(b"\xff" * 160).decode()
    monkeypatch.setattr("time.monotonic", lambda: 1000.0)

    handler.turn.discarded_item_id = "item_X"
    handler.clock.idle_for(500.0)
    await handler.handle_audio_delta({"delta": audio, "item_id": "item_X"})
    assert handler.clock.elapsed_silence() == 500.0
    handler.telephony.send_audio.assert_not_called()

    await handler.handle_audio_delta({"delta": audio, "item_id": "item_NEW"})
    assert handler.clock.elapsed_silence() == pytest.approx(-0.020)
    handler.telephony.send_audio.assert_awaited_once()


async def test_update_call_messages_collapses_growing_prefix(create_call, db_session, monkeypatch):
    monkeypatch.setattr("src.handlers.call.publish_workspace_event", AsyncMock())
    call = await create_call()
    await db_session.commit()
    handler = make_call_handler()
    handler.state = CallState()
    handler.call = call

    for t in ["привет", "привет я не знаю", "привет я не знаю о чём"]:
        await handler.update_call_messages(MessageBuilder.caller_message(t))

    in_memory = [m for m in handler.state.messages if m.speaker == SpeakerEnum.CALLER]
    assert len(in_memory) == 1 and in_memory[0].content == "привет я не знаю о чём"
    rows = (
        (
            await db_session.execute(
                select(Message).where(
                    Message.call_id == call.id,
                    Message.speaker == SpeakerEnum.CALLER,
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1 and rows[0].content == "привет я не знаю о чём"


async def test_transcript_publication_keeps_internal_vendor_evidence_private(create_call, db_session, monkeypatch):
    published = []

    async def publish(workspace_id, event):
        published.append(event.model_dump(mode="json"))

    monkeypatch.setattr(call_module, "publish_workspace_event", publish)
    call = await create_call(status=CallStatusEnum.PROCESSING)
    await db_session.commit()
    handler = make_call_handler()
    handler.state = CallState()
    handler.call = call
    outcome = ActionOutcome(
        assistant_id=None,
        assistant_name="Продажи",
        tool_name="create_booking",
        outcome=IntegrationOutcomeStatusEnum.UNKNOWN,
        summary="Результат не подтверждён",
    )
    messages = [
        MessageBuilder.tool_call_message("create_booking", "PRIVATE_VENDOR_ARGUMENTS"),
        MessageBuilder.tool_result_message("create_booking", "PRIVATE_VENDOR_RESULT"),
        MessageBuilder.caller_message("Проверьте запись"),
        MessageBuilder.action_message(outcome, None),
    ]
    for message in messages:
        await handler.update_call_messages(message)
    await handler._cp_drain_history()
    assert [event["message"]["sequence"] for event in published] == [2, 3]
    assert published[0]["message"]["message"] == "Проверьте запись"
    assert published[1]["message"]["action_outcome"] == outcome.model_dump(mode="json")
    assert "PRIVATE_VENDOR" not in orjson.dumps(published).decode()
    stored = (
        await db_session.execute(
            select(Message.kind, Message.content).where(Message.call_id == call.id).order_by(Message.sequence)
        )
    ).all()
    assert [row.content for row in stored] == [message.content for message in messages]
    assert [row.kind for row in stored] == [
        MessageKindEnum.INTERNAL,
        MessageKindEnum.INTERNAL,
        MessageKindEnum.SPEECH,
        MessageKindEnum.ACTION,
    ]


async def test_a_transcript_row_outlives_the_cancellation_of_the_task_that_wrote_it(
    create_call,
    db_session,
    monkeypatch,
):
    published = []

    async def publish(workspace_id, event):
        published.append(event.message.message)

    monkeypatch.setattr("src.handlers.call.publish_workspace_event", publish)
    call = await create_call(status=CallStatusEnum.PROCESSING)
    await db_session.commit()
    handler = make_call_handler()
    handler.state = CallState()
    handler.call = call
    persisting = asyncio.Event()
    released = asyncio.Event()
    persist = handler._persist_reserved_call_message

    async def persist_once_released(row, message, replaces_open_turn):
        persisting.set()
        await released.wait()
        return await persist(row, message, replaces_open_turn)

    handler._persist_reserved_call_message = persist_once_released
    row = MessageBuilder.caller_message("Завершим разговор")

    writer = asyncio.create_task(handler.update_call_messages(row))
    await persisting.wait()
    writer.cancel()
    await asyncio.gather(writer, return_exceptions=True)
    draining = asyncio.create_task(handler._cp_drain_history())
    await asyncio.sleep(0)

    assert not draining.done()
    released.set()
    await draining
    assert published == [row.content]
    stored = (await db_session.execute(select(Message.content).where(Message.call_id == call.id))).scalars().all()
    assert stored == [row.content]


async def test_supersede_survives_generated_search_vector(create_call, db_session, fresh_session_db, monkeypatch):
    monkeypatch.setattr("src.handlers.call.publish_workspace_event", AsyncMock())
    call = await create_call()
    await db_session.commit()
    handler = make_call_handler()
    handler.state = CallState()
    handler.call = call

    await handler.update_call_messages(MessageBuilder.caller_message("привет"))
    message_id = handler.state.messages[-1].id
    async with db_context() as db:
        loaded = (
            await db.execute(select(Message).options(undefer(Message.search_vector)).where(Message.id == message_id))
        ).scalar_one()
    assert "search_vector" in loaded.__dict__ and loaded.search_vector is not None
    handler.state.messages[-1] = loaded

    await handler.update_call_messages(MessageBuilder.caller_message("привет я не знаю о чём"))

    rows = (
        (
            await db_session.execute(
                select(Message).where(Message.call_id == call.id, Message.speaker == SpeakerEnum.CALLER)
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1 and rows[0].id == message_id and rows[0].content == "привет я не знаю о чём"


async def test_persist_call_record_immune_to_generated_search_vector(create_call, db_session, fresh_session_db):
    call = await create_call()
    await db_session.commit()

    async with db_context() as db:
        loaded = (
            (await db.execute(select(Call).options(undefer(Call.search_vector)).where(Call.id == call.id)))
            .scalars()
            .first()
        )
    assert "search_vector" in loaded.__dict__
    loaded.status = CallStatusEnum.COMPLETED
    loaded.duration = 42

    await persist_call_record(loaded)

    async with db_context() as db:
        row = (await db.execute(select(Call).where(Call.id == call.id))).scalars().first()
    assert row.duration == 42 and row.status == CallStatusEnum.COMPLETED


@pytest.mark.parametrize("initializes", [False, True])
async def test_handle_call_publishes_whisper_available_only_after_initialization(monkeypatch, initializes):
    handler = make_call_handler(provider_ws=None, telephony=LiveKitProvider(), live_manager=LiveConnectionManager())
    handler.call.workspace_id = uuid4()
    handler.assistant_config.recording_enabled = False
    handler.realtime = _offline_provider()
    handler.websocket.receive_text = AsyncMock(
        return_value=orjson.dumps({"event": "start", "stream_id": "whisper-start", "voice_events": True}).decode()
    )
    handler._session_heartbeat_loop = AsyncMock()
    handler.receive_from_provider = AsyncMock()
    handler.receive_from_caller = AsyncMock()
    handler.finalize_call_once = AsyncMock()
    handler.finalize_call_with_error = AsyncMock()
    provider_ws = _open_ws()
    published = AsyncMock()
    monkeypatch.setattr(handler.realtime, "open_session", AsyncMock(return_value=provider_ws))
    monkeypatch.setattr("src.services.live.publish_workspace_event", published)

    def availability():
        return [sent.args[1].available for sent in published.await_args_list]

    async def start(_event):
        await handler.register_whisper_listener()

    async def initialize(ws):
        assert ws is provider_ws
        assert availability() == [False]
        if not initializes:
            raise RuntimeError("provider initialization failed")

    handler._handle_start_event = start
    handler.initialize_session = initialize
    try:
        await handler.handle_call()
        await asyncio.sleep(0)
    finally:
        handler.tasks.cancel_all(False)
        await asyncio.gather(handler.tasks.session_heartbeat, return_exceptions=True)

    assert availability() == ([False, True, False] if initializes else [False])
    assert all(
        sent.args[0] == handler.call.workspace_id
        and sent.args[1].call_id == str(handler.call.id)
        and sent.args[1].type == "whisper_availability"
        for sent in published.await_args_list
    )
    if initializes:
        handler.finalize_call_with_error.assert_not_awaited()
        handler.finalize_call_once.assert_awaited_once()
        handler.receive_from_caller.assert_awaited_once()
    else:
        handler.finalize_call_with_error.assert_awaited_once_with("provider initialization failed")
        handler.receive_from_caller.assert_not_awaited()
    provider_ws.close.assert_awaited_once()
    assert handler.provider_ws is None


async def test_provider_start_waits_for_persisted_call_billing_terms(
    create_call,
    create_subscription,
    db_session,
    fresh_session_db,
    monkeypatch,
):
    sub = await create_subscription(cycle_bundle_seconds_used=59_940)
    queued_at = utcnow() - timedelta(days=3)
    call = await create_call(created_at=queued_at, status=CallStatusEnum.PROCESSING)
    await db_session.commit()
    handler = make_call_handler(call=call, call_id=str(call.id), provider_ws=None, telephony=LiveKitProvider())
    handler.websocket.receive_text = AsyncMock(
        return_value=orjson.dumps({"event": "start", "stream_id": "billing-start", "voice_events": True}).decode()
    )
    handler.finalize_call_with_error = AsyncMock()
    observed = []

    async def open_after_capture(host):
        async with db_context() as db:
            persisted = (await db.execute(select(Call).where(Call.id == call.id))).scalar_one()
            observed.append((persisted.billing_plan_id, persisted.billing_included_seconds, persisted.started_at))
        raise RuntimeError("Provider unavailable after billing capture")

    monkeypatch.setattr(handler.realtime, "open_session", open_after_capture)
    monkeypatch.setattr(call_module, "publish_workspace_event", AsyncMock())
    monkeypatch.setattr(call_module, "kick_webhook_dispatch", AsyncMock())
    try:
        await handler.handle_call()
    finally:
        handler.tasks.cancel_all(False)

    assert len(observed) == 1
    plan_id, included, started_at = observed[0]
    assert plan_id == sub.plan_id
    assert included == 60_000
    assert started_at == handler.state.call_start_time
    assert started_at > queued_at + timedelta(days=2)
    handler.websocket.send_json.assert_not_awaited()


async def test_failed_billing_capture_never_opens_the_voice_provider(create_call, db_session, monkeypatch):
    call = await create_call()
    await db_session.commit()
    handler = make_call_handler(call=call, call_id=str(call.id), provider_ws=None, telephony=LiveKitProvider())
    handler.websocket.receive_text = AsyncMock(
        return_value=orjson.dumps({"event": "start", "stream_id": "billing-failed", "voice_events": True}).decode()
    )
    handler.finalize_call_with_error = AsyncMock()
    provider = AsyncMock()
    monkeypatch.setattr(handler.realtime, "open_session", provider)
    monkeypatch.setattr(
        call_module,
        "capture_call_billing",
        AsyncMock(side_effect=RuntimeError("database unavailable")),
    )
    try:
        await handler.handle_call()
    finally:
        handler.tasks.cancel_all(False)

    provider.assert_not_awaited()
    handler.websocket.send_json.assert_not_awaited()
    assert handler.state.call_start_time is None
    assert call.started_at is None


def test_the_terminal_guard_binds_through_the_column_type_not_a_bare_string():
    guarded = terminal_guarded_value(
        Call.status.in_((CallStatusEnum.COMPLETED,)),
        "end_call_reason",
        EndCallReasonEnum.SILENCE_TIMEOUT,
    )
    compiled = update(Call).values(end_call_reason=guarded).compile()
    bind = next(b for b in compiled.binds.values() if isinstance(b.value, EndCallReasonEnum))
    processor = bind.type.bind_processor(compiled.dialect)

    assert processor is not None
    assert processor(bind.value) == EndCallReasonEnum.SILENCE_TIMEOUT.name

    near_miss = literal(EndCallReasonEnum.SILENCE_TIMEOUT, String).type.bind_processor(compiled.dialect)
    assert near_miss is None or type(near_miss(EndCallReasonEnum.SILENCE_TIMEOUT)) is not str


async def test_our_own_teardown_does_not_log_the_close_as_a_surprise(monkeypatch, caplog):
    handler = make_call_handler()
    handler.finalize_call_once = AsyncMock()
    handler.websocket.receive_text = AsyncMock(side_effect=WebSocketDisconnect(code=WS_CLOSE_MEDIA_LOST))
    handler.hangup_state.own_teardown = True

    with caplog.at_level(logging.WARNING, logger="src.handlers.call"):
        await handler.receive_from_caller()

    assert handler.hangup_state.media_lost is True
    assert "Media leg lost" not in caplog.text


async def test_a_genuine_media_loss_still_warns(caplog):
    handler = make_call_handler()
    handler.finalize_call_once = AsyncMock()
    handler.websocket.receive_text = AsyncMock(side_effect=WebSocketDisconnect(code=WS_CLOSE_MEDIA_LOST))

    with caplog.at_level(logging.WARNING, logger="src.handlers.call"):
        await handler.receive_from_caller()

    assert "Media leg lost" in caplog.text


@pytest.mark.parametrize("enabled", [False, True])
async def test_control_plane_escalate_reaches_the_real_transfer_executor(
    create_assistant,
    create_call,
    test_user,
    db_session,
    monkeypatch,
    enabled,
):
    assistant = await create_assistant(
        forward_phone_number="+79991234567",
        enabled_builtin_tools=[BuiltinToolEnum.TRANSFER],
    )
    if not enabled:
        await AssistantService(db_session).update_assistant(
            assistant.id,
            AssistantUpdate(enabled_builtin_tools=[]),
            test_user.workspace_id,
        )
    config = await CallService(db_session).load_assistant_config(assistant.id, test_user.workspace_id)
    assert config is not None
    assert config.forward_phone_number == "+79991234567"
    assert config.enabled_builtin_tools == ([BuiltinToolEnum.TRANSFER] if enabled else [])
    call = await create_call(assistant_id=assistant.id, call_sid="call_room", status=CallStatusEnum.PROCESSING)
    handler = make_call_handler(
        assistant_config=config,
        call=call,
        call_id=str(call.id),
        active_assistant_id=assistant.id,
    )
    handler.telephony_control.transfer_call = AsyncMock(return_value=True)
    handler.lifecycle_manager = AsyncMock()
    monkeypatch.setattr(call_module, "publish_workspace_event", AsyncMock())
    monkeypatch.setattr(call_module, "publish_whisper_availability", AsyncMock())

    assert handler._cp_can_escalate is enabled
    await handler._cp_apply_escalate()

    messages = (await db_session.scalars(select(Message).where(Message.call_id == call.id))).all()
    assert len(messages) == 1
    if enabled:
        handler.telephony_control.transfer_call.assert_awaited_once_with("call_room", "+79991234567")
        assert messages[0].kind is MessageKindEnum.HANDOVER
        assert messages[0].content == "+79991234567"
        assert handler.state.monitoring
        assert handler.state.handover.to == "+79991234567"
    else:
        handler.telephony_control.transfer_call.assert_not_awaited()
        handler.lifecycle_manager.drain_playback.assert_not_awaited()
        assert messages[0].kind is MessageKindEnum.HANDOVER_FAILED
        assert messages[0].content == "Перевод на человека отключён"
        assert not handler.state.monitoring
        assert handler.state.handover is None


def test_a_lost_media_leg_is_not_recorded_as_the_caller_hanging_up():
    handler = make_call_handler()
    handler.state.call_start_time = utcnow()
    handler.state.call_end_time = utcnow()

    handler.hangup_state.media_lost = True

    assert handler._determine_end_call_reason() == EndCallReasonEnum.MEDIA_LOST


def test_our_own_teardown_outranks_the_media_loss_it_causes():
    handler = make_call_handler()
    handler.state.call_start_time = utcnow()
    handler.state.call_end_time = utcnow()

    handler.hangup_state.requested = True
    handler.hangup_state.media_lost = True

    assert handler._determine_end_call_reason() == EndCallReasonEnum.ASSISTANT_REQUEST


def test_a_clean_disconnect_is_still_the_caller_hanging_up():
    handler = make_call_handler()
    handler.state.call_start_time = utcnow()
    handler.state.call_end_time = utcnow()

    assert handler._determine_end_call_reason() == EndCallReasonEnum.USER_HANGUP


async def test_the_bridge_close_code_is_what_marks_the_media_lost(monkeypatch):
    handler = make_call_handler()
    handler.finalize_call_once = AsyncMock()

    def disconnect_with(code):
        handler.websocket.receive_text = AsyncMock(side_effect=WebSocketDisconnect(code=code))

    disconnect_with(WS_CLOSE_MEDIA_LOST)
    await handler.receive_from_caller()
    assert handler.hangup_state.media_lost is True

    handler.hangup_state.media_lost = False
    disconnect_with(1006)
    await handler.receive_from_caller()
    assert handler.hangup_state.media_lost is True

    handler.hangup_state.media_lost = False
    disconnect_with(1000)
    await handler.receive_from_caller()
    assert handler.hangup_state.media_lost is False


async def test_a_db_failure_rewriting_an_open_turn_also_leaves_the_call_running(monkeypatch):
    handler = make_call_handler()
    session = AsyncMock()
    session.add = MagicMock()
    session.execute = AsyncMock(side_effect=OSError("statement timeout"))

    @contextlib.asynccontextmanager
    async def _session():
        yield session

    monkeypatch.setattr("src.handlers.call.db_context", _session)

    committed = await handler.update_call_messages(MessageBuilder.caller_message("запишите меня"))
    assert committed is True

    committed = await handler.update_call_messages(
        MessageBuilder.caller_message(
            "запишите меня на пятницу",
            turn=TurnPlacementEnum.OPEN_TURN,
        )
    )

    assert committed is True
    assert len(handler.state.messages) == 1
    assert handler.state.messages[-1].content == "запишите меня на пятницу"


async def test_a_commit_failure_inside_the_write_also_leaves_the_call_running(monkeypatch):
    handler = make_call_handler()
    session = AsyncMock()
    session.add = MagicMock()
    session.commit = AsyncMock(side_effect=OSError("commit failed"))

    @contextlib.asynccontextmanager
    async def _session():
        yield session

    monkeypatch.setattr("src.handlers.call.db_context", _session)

    committed = await handler.update_call_messages(MessageBuilder.caller_message("перезвоните завтра"))

    assert committed is True
    assert handler.state.messages[-1].content == "перезвоните завтра"


async def test_a_db_failure_on_a_caller_transcript_does_not_end_the_call(monkeypatch):
    handler = make_call_handler()

    @contextlib.asynccontextmanager
    async def exploding_db():
        raise OSError("connection reset by peer")
        yield

    monkeypatch.setattr("src.handlers.call.db_context", exploding_db)

    committed = await handler.update_call_messages(MessageBuilder.caller_message("запишите меня на пятницу"))

    assert committed is True
    assert handler.state.messages[-1].content == "запишите меня на пятницу"


async def test_terminalizing_persist_stores_enum_names_the_orm_can_read_back(create_call, db_session, fresh_session_db):
    call = await create_call(status=CallStatusEnum.PROCESSING)
    await db_session.commit()

    async with db_context() as db:
        detached = (await db.execute(select(Call).where(Call.id == call.id))).scalars().first()

    detached.status = CallStatusEnum.COMPLETED
    detached.end_call_reason = EndCallReasonEnum.SILENCE_TIMEOUT
    detached.ended_at = utcnow()

    await persist_call_record(detached)

    async with db_context() as db:
        row = (await db.execute(select(Call).where(Call.id == call.id))).scalars().first()
    assert row.status == CallStatusEnum.COMPLETED
    assert row.end_call_reason == EndCallReasonEnum.SILENCE_TIMEOUT


async def test_persist_never_overwrites_a_terminal_row(create_call, db_session, fresh_session_db):
    call = await create_call(status=CallStatusEnum.PROCESSING)
    await db_session.commit()

    async with db_context() as db:
        detached = (await db.execute(select(Call).where(Call.id == call.id))).scalars().first()

    ended = utcnow()
    async with db_context() as db:
        await db.execute(
            update(Call)
            .where(Call.id == call.id)
            .values(status=CallStatusEnum.CANCELLED, end_call_reason=EndCallReasonEnum.USER_HANGUP, ended_at=ended)
        )
        await db.commit()

    detached.status = CallStatusEnum.COMPLETED
    detached.end_call_reason = EndCallReasonEnum.ASSISTANT_REQUEST
    detached.ended_at = utcnow()
    detached.duration = 60
    detached.summary = "итог"

    await persist_call_record(detached)

    async with db_context() as db:
        row = (await db.execute(select(Call).where(Call.id == call.id))).scalars().first()
    assert row.status == CallStatusEnum.CANCELLED
    assert row.end_call_reason == EndCallReasonEnum.USER_HANGUP
    assert row.ended_at == ended
    assert row.duration == 60 and row.summary == "итог"


async def test_mid_call_persist_cannot_resurrect_a_terminal_row(create_call, db_session, fresh_session_db):
    call = await create_call(status=CallStatusEnum.PROCESSING)
    await db_session.commit()

    async with db_context() as db:
        detached = (await db.execute(select(Call).where(Call.id == call.id))).scalars().first()

    async with db_context() as db:
        await db.execute(
            update(Call)
            .where(Call.id == call.id)
            .values(status=CallStatusEnum.COMPLETED, end_call_reason=EndCallReasonEnum.USER_HANGUP)
        )
        await db.commit()

    await persist_call_record(detached)

    async with db_context() as db:
        row = (await db.execute(select(Call).where(Call.id == call.id))).scalars().first()
    assert row.status == CallStatusEnum.COMPLETED
    assert row.end_call_reason == EndCallReasonEnum.USER_HANGUP


async def test_full_call_persistence_lifecycle(create_call, db_session, fresh_session_db, monkeypatch):
    monkeypatch.setattr("src.handlers.call.publish_workspace_event", AsyncMock())
    call = await create_call()
    await db_session.commit()
    handler = make_call_handler()
    handler.state = CallState()
    handler.call = call

    for t in ["алло", "алло здравствуйте", "алло здравствуйте я хочу"]:
        await handler.update_call_messages(MessageBuilder.caller_message(t))
    await handler.update_call_messages(MessageBuilder.assistant_message("Здравствуйте! Чем могу помочь?"))
    for t in ["записаться", "записаться на завтра"]:
        await handler.update_call_messages(MessageBuilder.caller_message(t))
    await handler.update_call_messages(MessageBuilder.assistant_message("На какое время вас записать?"))
    await handler.update_call_messages(MessageBuilder.system_message("Передано специалисту: Мастер"))

    handler.call.status = CallStatusEnum.COMPLETED
    handler.call.duration = 47
    handler.call.summary = "Запись на завтра"
    await persist_call_record(handler.call)

    async with db_context() as db:
        rows = (
            (await db.execute(select(Message).where(Message.call_id == call.id).order_by(Message.sequence)))
            .scalars()
            .all()
        )
        saved = (await db.execute(select(Call).where(Call.id == call.id))).scalars().first()

    assert [(m.speaker, m.content) for m in rows] == [
        (SpeakerEnum.CALLER, "алло здравствуйте я хочу"),
        (SpeakerEnum.ASSISTANT, "Здравствуйте! Чем могу помочь?"),
        (SpeakerEnum.CALLER, "записаться на завтра"),
        (SpeakerEnum.ASSISTANT, "На какое время вас записать?"),
        (SpeakerEnum.SYSTEM, "Передано специалисту: Мастер"),
    ]
    assert saved.status == CallStatusEnum.COMPLETED and saved.duration == 47 and saved.summary == "Запись на завтра"


async def test_telephony_reconnect_resumes_without_regreeting(monkeypatch):
    handler = make_call_handler()
    handler.call_id = "test-recon"
    handler.state = CallState()
    handler._cp_on_accepted_caller_turn()
    handler.state.messages = [
        MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Здравствуйте!"),
        MessageInput(speaker=SpeakerEnum.CALLER, content="расскажи о сервисе"),
    ]
    handler.state.waiting_for_initial_greeting = True
    handler.hangup_state = HangupState()
    handler.system_message = "BASE PROMPT"
    handler.assistant_config = make_assistant_config(teammates=[])
    handler.realtime = _offline_provider()
    handler._cp_play_reengagement = AsyncMock()
    handler.finalize_call_once = AsyncMock()
    old_ws = AsyncMock(reply=None)
    handler.provider_ws = old_ws
    new_ws = AsyncMock(reply=None)
    new_ws.state.name = "OPEN"
    handler._cp_push_session_update = AsyncMock()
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
    handler.finalize_call_once.assert_not_awaited()

    handler._cp_push_session_update.assert_awaited_once()
    facts = build_call_facts_section(handler._cp_caller_number)
    assert handler._cp_push_session_update.await_args.args[1] == f"BASE PROMPT\n\n{facts}"

    sent = wire_frames(new_ws)
    assert conversation_turns(sent) == []
    context = handler._cp_composed_context(handler._cp_tool_generation(), ())
    assert context[:2] == [
        {"role": "assistant", "content": "Здравствуйте!", "turn": 0, "speaker": SpeakerEnum.ASSISTANT},
        {"role": "user", "content": "расскажи о сервисе", "turn": 1, "speaker": SpeakerEnum.CALLER},
    ]
    assert context[-1] == {"role": "developer", "content": NO_REGREET_WHISPER}
    assert [c for c in sent if c["type"] == "response.create"] == [{"type": "response.create"}]


@pytest.mark.parametrize(
    ("direction", "number_field"),
    [(CallDirectionEnum.INCOMING, "outgoing_number"), (CallDirectionEnum.OUTGOING, "called_number")],
)
def test_the_session_instructions_carry_the_other_partys_number_for_either_direction(direction, number_field):
    row = make_call_row(direction=direction)
    handler = make_call_handler(call=row)

    instructions = handler._cp_session_policy("BASE PROMPT")

    assert row.called_number != row.outgoing_number
    assert instructions == f"BASE PROMPT\n\n{build_call_facts_section(getattr(row, number_field))}"


async def test_telephony_reconnect_ends_call_if_reopen_fails(monkeypatch):
    handler = make_call_handler()
    handler.call_id = "test-recon-fail"
    handler.state = CallState()
    handler.state.messages = []
    handler.hangup_state = HangupState()
    handler.system_message = "BASE"
    handler.assistant_config = make_assistant_config(teammates=[], voice="sofia")
    handler.realtime = _offline_provider()
    handler._cp_play_reengagement = AsyncMock()
    handler.finalize_call_once = AsyncMock()
    handler.provider_ws = AsyncMock(reply=None)
    handler._cp_push_session_update = AsyncMock()
    monkeypatch.setattr(
        handler.realtime,
        "open_session",
        AsyncMock(side_effect=RuntimeError("no session")),
    )

    await handler._cp_reconnect_session()

    handler.finalize_call_once.assert_awaited_once()


async def test_telephony_reconnect_redrives_pending_despite_persisted_bridge_line(monkeypatch):
    handler = make_call_handler()
    handler.call_id = "recon-p0"
    handler.state = CallState()
    handler._cp_on_accepted_caller_turn()
    handler.state.messages = [
        MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Здравствуйте!"),
        MessageInput(speaker=SpeakerEnum.CALLER, content="расскажи о сервисе"),
    ]
    handler.state.waiting_for_initial_greeting = True
    handler.hangup_state = HangupState()
    handler.system_message = "BASE PROMPT"
    handler.assistant_config.voice = YandexVoiceEnum.SOFIA
    handler.assistant_config.amplua = YandexAmpluaEnum.CASUAL
    handler.assistant_config.workspace_id = uuid4()
    record_cost = AsyncMock()
    monkeypatch.setattr(control_plane_module.CostService, "record_cost", record_cost)
    handler.realtime = _offline_provider()
    handler.finalize_call_once = AsyncMock()

    async def deliver(pcm, rate, text, origin, source):
        handler._cp_queue_audio_history(handler._cp_injected_message(text), origin)
        return True

    handler._cp_play_pcm = AsyncMock(side_effect=deliver)
    handler._cp_persist_audio_history = AsyncMock()
    monkeypatch.setattr(
        "src.handlers.call_helpers.control_plane.synthesize_timed_line",
        line_synthesizer(SynthesizedSpeech(b"\x00\x00", ())),
    )
    new_ws = AsyncMock(reply=None)
    new_ws.state.name = "OPEN"
    handler._cp_push_session_update = AsyncMock()
    monkeypatch.setattr(handler.realtime, "open_session", AsyncMock(return_value=new_ws))
    handler.provider_ws = AsyncMock(reply=None)

    try:
        await handler._cp_reconnect_session()
    finally:
        await handler._cp_drain_history()
        await handler._cp_drain_costs()

    record_cost.assert_awaited_once()
    assert any(m.content == RECONNECT_BRIDGE_LINE for m in handler.state.messages)
    driven = [provider_event(c.args[0]) for c in new_ws.send.await_args_list]
    assert not any(m["type"] == "conversation.item.create" for m in driven)
    context = handler._cp_composed_context(handler._cp_tool_generation(), ())
    assert context[:2] == [
        {"role": "assistant", "content": "Здравствуйте!", "turn": 0, "speaker": SpeakerEnum.ASSISTANT},
        {"role": "user", "content": "расскажи о сервисе", "turn": 1, "speaker": SpeakerEnum.CALLER},
    ]
    assert any(item == {"role": "developer", "content": NO_REGREET_WHISPER} for item in context)
    assert any(m["type"] == "response.create" for m in driven)


async def test_telephony_reconnect_ends_gracefully_if_config_send_fails(monkeypatch):
    handler = make_call_handler()
    handler.call_id = "recon-cfgfail"
    handler.state = CallState()
    handler.state.messages = []
    handler.hangup_state = HangupState()
    handler.system_message = "BASE"
    handler.assistant_config = make_assistant_config(teammates=[], voice="sofia")
    handler.realtime = _offline_provider()
    handler._cp_play_reengagement = AsyncMock()
    handler.finalize_call_once = AsyncMock()
    handler.provider_ws = AsyncMock(reply=None)
    handler._cp_push_session_update = AsyncMock(side_effect=RuntimeError("socket died"))
    monkeypatch.setattr(
        handler.realtime,
        "open_session",
        AsyncMock(return_value=_open_ws()),
    )

    await handler._cp_reconnect_session()

    handler.finalize_call_once.assert_awaited_once()
    assert handler.provider_ws is None


def _monitoring_handler(
    monitor_seconds: float | None,
    forward: str | None = "+79995556677",
    recording_offset_ms: int | None = None,
) -> CallWebSocketHandler:
    handler = make_call_handler(clock=DrivenClock())
    handler.call_id = "test-monitor"
    handler.state = CallState()
    handler.clock.advance(100)
    if monitor_seconds is not None and forward:
        handler.state.handover = Handover(
            to=forward,
            started_monotonic=handler.clock.now() - monitor_seconds,
            recording_offset_ms=recording_offset_ms,
        )
    handler.assistant_config = make_assistant_config(forward_phone_number=forward)
    handler.call = SimpleNamespace(cost_details=None, status=None, started_at=None, ended_at=None, duration=0)
    handler._capture_call_end()
    handler.state.call_start_time = handler.state.call_end_time - timedelta(seconds=90)
    return handler


def test_transferred_call_records_the_operator_leg_for_metering():
    handler = _monitoring_handler(monitor_seconds=42)
    ended = handler.state.call_end_time
    handler.clock.advance(180)
    handler._capture_call_end()

    handler._update_call_record(EndCallReasonEnum.USER_HANGUP)

    leg = TransferLeg.from_summary(handler.call.cost_details["transfer_leg"])
    assert leg is not None and leg.to == "+79995556677"
    assert leg.seconds == 42
    assert handler.call.duration == 90
    assert handler.call.ended_at == ended


def test_transfer_leg_carries_the_recording_offset_the_ui_marks_the_handover_at():
    handler = _monitoring_handler(monitor_seconds=42, recording_offset_ms=29500)

    handler._update_call_record(EndCallReasonEnum.USER_HANGUP)

    leg = TransferLeg.from_summary(handler.call.cost_details["transfer_leg"])
    assert leg is not None and leg.at_ms == 29500


def test_transfer_leg_offset_is_absent_when_the_call_was_not_recorded():
    handler = _monitoring_handler(monitor_seconds=42, recording_offset_ms=None)

    handler._update_call_record(EndCallReasonEnum.USER_HANGUP)

    leg = TransferLeg.from_summary(handler.call.cost_details["transfer_leg"])
    assert leg is not None and leg.at_ms is None


def test_operator_leg_bills_the_number_dialled_even_if_the_active_assistant_changes_after():
    handler = _monitoring_handler(monitor_seconds=42, forward="+79995556677")
    handler.assistant_config = make_assistant_config(forward_phone_number="+70000000000")

    handler._update_call_record(EndCallReasonEnum.USER_HANGUP)

    leg = TransferLeg.from_summary(handler.call.cost_details["transfer_leg"])
    assert leg is not None and leg.to == "+79995556677"


def test_untransferred_call_records_no_operator_leg():
    handler = _monitoring_handler(monitor_seconds=None)

    handler._update_call_record(EndCallReasonEnum.USER_HANGUP)

    assert "transfer_leg" not in handler.call.cost_details


def test_transfer_leg_is_omitted_when_the_destination_is_gone():
    handler = _monitoring_handler(monitor_seconds=10, forward=None)

    handler._update_call_record(EndCallReasonEnum.USER_HANGUP)

    assert "transfer_leg" not in handler.call.cost_details


async def test_control_plane_stays_out_of_a_conversation_a_human_took_over():
    handler = make_call_handler()
    handler.state = CallState()
    handler.state.monitoring = True
    handler.provider_ws = AsyncMock(reply=None)
    handler.provider_ws.state.name = "OPEN"
    handler._cp_apply_end = AsyncMock()
    handler._maybe_recover_dead_turn = AsyncMock()
    response_id = "resp_human_takeover"
    await handler._cp_on_response_created(native_response_created(handler, response_id))
    await handler._cp_finish_response(
        {
            "response": {"id": response_id, "status": "completed", "output": []},
            "control": {"action": "end", "target": None, "actions": [], "intent": "other"},
        }
    )
    await handler._cp_await_tail()

    handler._cp_apply_end.assert_not_awaited()
    handler._maybe_recover_dead_turn.assert_not_awaited()


async def test_operator_audio_is_recorded_and_never_reaches_the_model():
    handler = make_call_handler()
    handler.state = CallState()
    handler.provider_ws = AsyncMock(reply=None)
    handler.provider_ws.state.name = "OPEN"
    handler._mirror_pcm = AsyncMock()

    await handler._handle_media_event(TelephonyMediaReceived(audio_payload="b64", timestamp=1, track="operator"))

    handler._mirror_pcm.assert_awaited_once_with("b64", AudioSourceEnum.OPERATOR)
    handler.provider_ws.send.assert_not_awaited()


async def test_caller_audio_is_recorded_even_with_no_provider_session():
    handler = make_call_handler()
    handler.state = CallState()
    handler.provider_ws = None
    handler._mirror_pcm = AsyncMock()

    await handler._handle_media_event(TelephonyMediaReceived(audio_payload="b64", timestamp=1))

    handler._mirror_pcm.assert_awaited_once_with("b64", AudioSourceEnum.CALLER)


async def test_phone_pcm_reaches_the_caller_turn_owner_once_without_a_second_json_append(
    monkeypatch,
    native_vendor_seams,
    quiet_handler,
):
    handler = quiet_handler(make_call_handler())
    session = await handler.realtime.open_session(handler)
    handler.provider_ws = session
    handler._mirror_pcm = AsyncMock()
    handler._cp_caller_turns_frame = AsyncMock(wraps=handler._cp_caller_turns_frame)
    monkeypatch.setattr(session, "append", AsyncMock(wraps=session.append))
    monkeypatch.setattr(session, "send", AsyncMock(wraps=session.send))
    monkeypatch.setattr(control_plane_module.CostService, "record_cost", AsyncMock())
    payload = base64.b64encode(bytes(range(256)) * 4).decode()
    try:
        await handler._cp_run_caller_intents(handler.caller_turn.voice_started())
        await handler._handle_media_event(TelephonyMediaReceived(audio_payload=payload, timestamp=42))
        for _ in range(5):
            await asyncio.sleep(0)

        handler._cp_caller_turns_frame.assert_awaited_once_with(ulaw2lin(base64.b64decode(payload)), 8000)
        session.append.assert_awaited_once()
        assert native_vendor_seams.streams
        assert bytes(native_vendor_seams.streams[0].audio) == session.append.await_args.args[0]
        assert not any(
            provider_event(call.args[0])["type"] == "input_audio_buffer.append" for call in session.send.await_args_list
        )
        assert handler.state.latest_media_timestamp == 42
        handler._mirror_pcm.assert_awaited_once_with(payload, AudioSourceEnum.CALLER)
    finally:
        await session.close()
        await handler._cp_drain_costs()


async def test_silence_clock_does_not_advance_through_our_own_injected_speech_telephony():
    clock = DrivenClock()
    clock.advance(2000.0)
    handler = make_call_handler(clock=clock)
    handler._cp_mark_activity()
    handler._cp_send_audio_chunk = AsyncMock(return_value=True)

    rate = 8000
    answer_seconds = 65
    started = clock.now()
    checkpoints = (LIMITS.SILENCE_TIMEOUT - TIMEOUTS.IDLE_REENGAGE_LEAD, LIMITS.SILENCE_TIMEOUT, answer_seconds - 1)
    observed = set()

    async def observe_silence(seconds):
        assert seconds > 0
        assert handler._cp_elapsed_silence() <= 0
        observed.update(point for point in checkpoints if clock.now() - started >= point)

    clock.on_wait = observe_silence
    pcm = b"\x00\x20" * (rate * answer_seconds)
    completed = await handler._cp_play_pcm(
        SynthesizedSpeech(pcm, ()),
        rate,
        "длинный ответ из базы знаний",
        None,
        HeardSourceEnum.OFF_BAND_ANSWER,
    )

    assert completed
    assert observed == set(checkpoints)
    assert b"".join(sent.args[0] for sent in handler._cp_send_audio_chunk.await_args_list) == pcm
    assert clock.now() - started == pytest.approx(answer_seconds + TIMEOUTS.IDLE_ECHO_TAIL)
    assert clock.playback_until <= clock.now()

    clock.advance(clock.playback_until + TIMEOUTS.IDLE_ECHO_TAIL + 5 - clock.now())
    assert handler._cp_elapsed_silence() == pytest.approx(5, abs=0.01)


async def test_telephony_injected_clip_stops_when_the_caller_talks_over_it(monkeypatch):
    handler = _make_lifecycle_handler()
    rate, seconds = 8000, 60.0
    pcm = b"\x00\x00" * int(rate * seconds)

    async def barge_in_once_two_frames_are_out(*_args, **_kwargs):
        if handler.telephony.send_audio.await_count >= 2:
            handler._cp_on_caller_turn()
        return True

    handler.telephony.send_audio.side_effect = barge_in_once_two_frames_are_out
    monkeypatch.setattr("asyncio.sleep", AsyncMock())

    await handler._cp_play_pcm(
        SynthesizedSpeech(pcm, ()), rate, "длинный ответ из базы знаний", None, HeardSourceEnum.OFF_BAND_ANSWER
    )

    full_clip_frames = seconds / 0.02
    assert handler.telephony.send_audio.await_count < full_clip_frames / 100
    assert handler._cp_self_speech_aborted is True


async def test_a_route_records_why_it_chose_that_specialist(monkeypatch, control_handler):
    handler = control_handler
    target = SimpleNamespace(team_id=handler.assistant_config.team_id, name="Tech", assistant_id=uuid4())
    _patch_load(monkeypatch, target)
    handler.turn.caller_speaking = False
    handler.call.assistant_config_history = None
    handler.call.assistant_config = {"name": "Координатор"}
    handler.call.assistant_id = uuid4()
    handler.call.started_at = None

    routed_to = AssistantConfig(
        workspace_id=uuid4(),
        assistant_id=uuid4(),
        name="Техподдержка",
        system_prompt="p",
        raw_system_prompt="p",
        voice=YandexVoiceEnum.SOFIA,
    )
    with patch("src.handlers.call.persist_call_record", new=AsyncMock()):
        await handler._record_config_segment(routed_to, "новый вопрос про настройку, зона специалиста номер 1", 0.92)

    history = handler.call.assistant_config_history
    assert history is not None and len(history) == 2
    assert history[0].get("reason") is None
    assert history[1]["reason"] == "новый вопрос про настройку, зона специалиста номер 1"
    assert history[1]["confidence"] == 0.92


async def test_settlement_result_is_persisted_after_it_lands(monkeypatch):
    order: list[str] = []
    handler = make_call_handler()
    handler.call.duration = 60
    handler.call.billed_cost = 0
    handler.call.cost_details = {}

    monkeypatch.setattr(
        call_module,
        "settle_call_usage",
        AsyncMock(side_effect=lambda *a: order.append("settle") or 1200),
    )
    monkeypatch.setattr(handler, "_persist_call_safe", AsyncMock(side_effect=lambda: order.append("persist")))

    await handler._bill_and_settle()

    assert order == ["settle", "persist"]
    assert handler.call.billed_cost == 1200
    assert "settlement_failed" not in handler.call.cost_details


async def test_failed_settlement_leaves_the_call_unbilled_and_flagged(monkeypatch):
    handler = make_call_handler()
    handler.call.duration = 60
    handler.call.billed_cost = 0
    handler.call.cost_details = {}

    monkeypatch.setattr(call_module, "settle_call_usage", AsyncMock(side_effect=RuntimeError("db down")))
    persist = AsyncMock()
    monkeypatch.setattr(handler, "_persist_call_safe", persist)

    await handler._bill_and_settle()

    assert handler.call.billed_cost is None
    assert handler.call.cost_details["settlement_failed"] is True
    persist.assert_awaited_once()


async def test_an_injected_line_is_stamped_where_it_was_actually_spoken(monkeypatch):
    handler = make_call_handler()
    handler.call_id = "offset-injected"
    handler.state = CallState()
    handler.recorder = SimpleNamespace(get_offset_ms=lambda: 29500)
    handler.state.response_start_offset_ms = 11845
    handler._cp_send_audio_chunk = AsyncMock(return_value=True)
    handler.clock.wait = AsyncMock()
    handler.assistant_config.voice = YandexVoiceEnum.SOFIA
    handler.assistant_config.amplua = YandexAmpluaEnum.NEUTRAL
    handler.assistant_config.workspace_id = uuid4()
    record_cost = AsyncMock()
    monkeypatch.setattr(control_plane_module.CostService, "record_cost", record_cost)
    monkeypatch.setattr(
        "src.handlers.call_helpers.control_plane.synthesize_timed_line",
        line_synthesizer(SynthesizedSpeech(b"\x00\x00", ())),
    )
    committed: list = []

    async def persist(message, reserved):
        if reserved is not None:
            committed.append(message)

    handler._cp_persist_audio_history = AsyncMock(side_effect=persist)

    try:
        await handler._cp_play_reengagement(IDLE_REENGAGE_LINE, HeardSourceEnum.CHECK_IN, ResponsePurposeEnum.CONTROL)
    finally:
        await handler._cp_drain_history()
        await handler._cp_drain_costs()

    record_cost.assert_awaited_once()
    handler._cp_send_audio_chunk.assert_awaited_once()
    assert committed
    assert handler.state.messages[-1].content == IDLE_REENGAGE_LINE
    assert committed[-1].audio_offset_ms == 29500 - AUDIO.OFFSET_REWIND_MS


async def test_an_stt_revision_does_not_re_open_routing_for_the_same_utterance(monkeypatch, control_handler):
    handler = control_handler
    monkeypatch.setattr(type(handler), "_run_control", AsyncMock())
    handler._routed_this_utterance = True

    handler._launch_control_decision(
        [MessageInput(speaker=SpeakerEnum.CALLER, content="а а давай короче")],
        TurnPlacementEnum.OPEN_TURN,
    )

    assert handler._routed_this_utterance is True


async def test_a_genuinely_new_utterance_re_opens_routing(monkeypatch, control_handler):
    handler = control_handler
    monkeypatch.setattr(type(handler), "_run_control", AsyncMock())
    handler._routed_this_utterance = True

    handler._launch_control_decision(
        [MessageInput(speaker=SpeakerEnum.CALLER, content="нет, передумал")],
        TurnPlacementEnum.NEW_TURN,
    )

    assert handler._routed_this_utterance is False


async def test_update_call_messages_collapses_a_rerun_assistant_answer(create_call, db_session, monkeypatch):
    monkeypatch.setattr("src.handlers.call.publish_workspace_event", AsyncMock())
    call = await create_call()
    await db_session.commit()
    handler = make_call_handler()
    handler.state = CallState()
    handler.call = call

    await handler.update_call_messages(MessageBuilder.assistant_message("Есть три тарифа: Росток 9 900 рублей в"))
    await handler.update_call_messages(
        MessageBuilder.assistant_message("Есть три тарифа: Росток 9 900 рублей в месяц, Дерево 29 900.")
    )

    in_memory = [m for m in handler.state.messages if m.speaker == SpeakerEnum.ASSISTANT]
    assert len(in_memory) == 1
    assert in_memory[0].content == "Есть три тарифа: Росток 9 900 рублей в месяц, Дерево 29 900."
    rows = (
        (
            await db_session.execute(
                select(Message).where(
                    Message.call_id == call.id,
                    Message.speaker == SpeakerEnum.ASSISTANT,
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1 and rows[0].content == "Есть три тарифа: Росток 9 900 рублей в месяц, Дерево 29 900."


async def test_update_call_messages_keeps_assistant_turns_across_a_caller_row(create_call, db_session, monkeypatch):
    monkeypatch.setattr("src.handlers.call.publish_workspace_event", AsyncMock())
    call = await create_call()
    await db_session.commit()
    handler = make_call_handler()
    handler.state = CallState()
    handler.call = call

    await handler.update_call_messages(MessageBuilder.assistant_message("Чем могу помочь?"))
    await handler.update_call_messages(MessageBuilder.caller_message("расскажи про сервис"))
    await handler.update_call_messages(MessageBuilder.assistant_message("Чем могу помочь? Аллоя — это ассистенты."))

    contents = [m.content for m in handler.state.messages]
    assert contents == ["Чем могу помочь?", "расскажи про сервис", "Чем могу помочь? Аллоя — это ассистенты."]


def test_finalize_persists_the_compensation_odometer_on_the_call_record():
    handler = _make_lifecycle_handler()
    handler.telephony.frames_received = 0
    handler.state.call_start_time = utcnow() - timedelta(seconds=30)
    handler.state.call_end_time = utcnow()
    handler.state.messages = []
    handler._cp_compensate(CompensationEnum.DEAD_TURN_REPROMPT, "q='цена'")
    handler._cp_compensate(CompensationEnum.DEAD_TURN_REPROMPT, "q='тариф'")

    handler._update_call_record(EndCallReasonEnum.USER_HANGUP)

    assert handler.call.cost_details["compensations"] == {"dead_turn_reprompt": 2}
    handler._update_call_record(EndCallReasonEnum.USER_HANGUP)
    assert handler.call.cost_details["compensations"] == {}


async def test_a_media_leg_that_dies_before_attach_is_media_loss_not_a_hangup():
    handler = make_call_handler()
    handler.call_id = "test-preattach-death"
    handler.state = CallState()
    handler.websocket = SimpleNamespace(
        receive_text=AsyncMock(side_effect=RuntimeError('WebSocket is not connected. Need to call "accept" first.'))
    )
    handler.finalize_call_once = AsyncMock()

    await handler.receive_from_caller()

    assert handler.hangup_state.media_lost is True
    handler.finalize_call_once.assert_awaited_once()


async def test_a_bug_inside_the_event_loop_is_logged_as_a_bug_not_as_media_loss(caplog):
    handler = make_call_handler()
    handler.finalize_call_once = AsyncMock()
    handler.telephony.parse_event = MagicMock(side_effect=RuntimeError("a real bug on the hot path"))
    handler.websocket.receive_text = AsyncMock(return_value="{}")

    with caplog.at_level(logging.WARNING, logger="src.handlers.call"):
        await handler.receive_from_caller()

    assert handler.hangup_state.media_lost is False
    assert "a real bug on the hot path" in caplog.text
    assert "Media leg died" not in caplog.text


async def test_a_receive_after_disconnect_is_still_treated_as_media_loss(caplog):
    handler = make_call_handler()
    handler.finalize_call_once = AsyncMock()
    handler.websocket.receive_text = AsyncMock(side_effect=RuntimeError("Cannot call receive once a disconnect..."))

    with caplog.at_level(logging.WARNING, logger="src.handlers.call"):
        await handler.receive_from_caller()

    assert handler.hangup_state.media_lost is True
    assert "Media leg died before attach completed" in caplog.text


def _session_service_with(heartbeats: list[object]) -> type:
    results = list(heartbeats)

    class Service:
        calls = 0

        def __init__(self, db) -> None:
            pass

        async def heartbeat(self, call_id):
            Service.calls += 1
            outcome = results.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

    return Service


@contextlib.asynccontextmanager
async def _fake_db_context():
    yield MagicMock()


async def test_a_failed_heartbeat_is_retried_quickly_instead_of_waiting_a_full_interval(monkeypatch):
    clock = DrivenClock()
    handler = make_call_handler(clock=clock)
    service = _session_service_with([RuntimeError("db down"), RuntimeError("db down"), True, True])
    monkeypatch.setattr("src.handlers.call.db_context", _fake_db_context)
    monkeypatch.setattr("src.handlers.call.CallSessionService", service)
    handler.lifecycle_manager.terminate_call = AsyncMock()
    waits: list[float] = []

    async def note_wait(seconds: float) -> None:
        waits.append(seconds)

    clock.on_wait = note_wait
    loop = asyncio.create_task(handler._session_heartbeat_loop())
    while service.calls < 3:
        await asyncio.sleep(0)
    handler.state.finalized = True
    loop.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await loop

    assert waits[:3] == [HEARTBEAT_INTERVAL_SECONDS, HEARTBEAT_RETRY_SECONDS, HEARTBEAT_RETRY_SECONDS]
    assert set(waits[3:]) <= {HEARTBEAT_INTERVAL_SECONDS}
    assert handler.hangup_state.media_lost is False
    handler.lifecycle_manager.terminate_call.assert_not_awaited()


@pytest.mark.parametrize("finalized", [False, True])
async def test_a_lost_lease_ends_the_leg_as_media_lost(monkeypatch, finalized):
    handler = make_call_handler()
    handler.state.finalized = finalized
    monkeypatch.setattr("src.handlers.call.db_context", _fake_db_context)
    monkeypatch.setattr("src.handlers.call.CallSessionService", _session_service_with([False]))
    monkeypatch.setattr("src.handlers.call.HEARTBEAT_INTERVAL_SECONDS", 0.001)
    handler.lifecycle_manager.terminate_call = AsyncMock()
    handler.lifecycle_manager.close_connections = AsyncMock()

    await asyncio.wait_for(handler._session_heartbeat_loop(), timeout=1)

    assert handler.hangup_state.media_lost is not finalized
    assert handler.lifecycle_manager.terminate_call.await_count == int(not finalized)
    assert handler.lifecycle_manager.close_connections.await_count == int(not finalized)


async def test_a_provider_drain_timeout_is_the_drain_outcome_not_the_handlers_own_cancellation(
    create_call,
    db_session,
    monkeypatch,
):
    call = await create_call(status=CallStatusEnum.PROCESSING, call_sid="CA_drain_timeout")
    await db_session.commit()
    handler = make_call_handler(call=call, call_id=str(call.id), provider_ws=None, telephony=LiveKitProvider())
    handler.assistant_config.recording_enabled = False
    handler.realtime = _offline_provider()
    handler.websocket.receive_text = AsyncMock(
        return_value=orjson.dumps({"event": "start", "stream_id": "drain-timeout"}).decode()
    )
    handler._session_heartbeat_loop = AsyncMock()
    handler._handle_start_event = AsyncMock()
    handler.initialize_session = AsyncMock()
    handler._cp_provider_availability_changed = AsyncMock()
    handler._run_post_call_analysis = AsyncMock()
    handler._end_call_session = AsyncMock()
    handler._broadcast_and_notify = AsyncMock()
    provider_ws = _open_ws()
    monkeypatch.setattr(handler.realtime, "open_session", AsyncMock(return_value=provider_ws))
    monkeypatch.setattr(control_plane_module, "TIMEOUTS", replace(TIMEOUTS, PROVIDER_DRAIN_TIMEOUT=0.01))

    async def pump_still_awaiting_after_the_close():
        await asyncio.Event().wait()

    async def caller_hangs_up():
        await handler.finalize_call_once()

    handler.receive_from_provider = pump_still_awaiting_after_the_close
    handler.receive_from_caller = caller_hangs_up

    handling = asyncio.create_task(handler.handle_call())
    await asyncio.wait({handling})

    assert not handling.cancelled() and handling.exception() is None
    assert handler._cp_provider_task.cancelled()
    provider_ws.close.assert_awaited_once()
    handler._broadcast_and_notify.assert_awaited_once()


@pytest.mark.parametrize("startup_error,notification_failure", [(False, False), (False, True), (True, False)])
@pytest.mark.parametrize("transport_ended", [False, True])
async def test_telephony_finalize_settles_a_consented_callback_before_draining(
    create_call,
    create_call_session,
    create_phone_number,
    db_session,
    monkeypatch,
    startup_error,
    notification_failure,
    transport_ended,
):
    call = await create_call(status=CallStatusEnum.PROCESSING, call_sid="CA_consented_callback")
    number = await create_phone_number()
    serving_session = await create_call_session(
        call_id=call.id,
        phone_number_id=number.id,
        workspace_id=call.workspace_id,
        handler_id=HANDLER_ID,
    )
    await db_session.commit()
    handler = _make_lifecycle_handler()
    handler.call = call
    handler.call_id = str(call.id)
    handler.recorder = None
    handler.live_manager = None
    handler.call_session = serving_session
    handler.assistant_config = make_assistant_config(
        teammates=[],
        recording_enabled=False,
        transcript_email_recipients=[],
    )
    handler.clock = DrivenClock()
    handler.clock.advance(100)
    handler.state.handover = Handover(to="+70000000000", started_monotonic=80, recording_offset_ms=10000)
    ended = utcnow()
    handler.state.call_start_time = ended - timedelta(seconds=30)
    handler.state.call_end_time = None
    now = MagicMock(return_value=ended)
    monkeypatch.setattr("src.handlers.call.utcnow", now)
    monkeypatch.setattr("src.services.call_session.utcnow", now)
    order: list[str] = []
    heartbeat_waiting, heartbeat_completed = asyncio.Event(), asyncio.Event()
    heartbeat_ticks = asyncio.Queue()
    heartbeat = CallSessionService.heartbeat

    async def wait_for_heartbeat_tick(seconds):
        heartbeat_waiting.set()
        await heartbeat_ticks.get()
        heartbeat_waiting.clear()

    async def observed_heartbeat(service, call_id):
        owned = await heartbeat(service, call_id)
        heartbeat_completed.set()
        return owned

    monkeypatch.setattr(handler.clock, "wait", wait_for_heartbeat_tick)
    monkeypatch.setattr(CallSessionService, "heartbeat", observed_heartbeat)

    @contextlib.asynccontextmanager
    async def maker():
        yield db_session

    manager = ShutdownManager(asyncio.Event(), maker)

    async def assert_terminal_call_still_blocks(phase):
        async with asyncio.timeout(5):
            await heartbeat_waiting.wait()
            assert handler.state.finalized is True
            assert not handler.tasks.session_heartbeat.done()
            now.return_value += timedelta(seconds=STALE_THRESHOLD_SECONDS + HEARTBEAT_INTERVAL_SECONDS)
            heartbeat_completed.clear()
            heartbeat_ticks.put_nowait(None)
            await heartbeat_completed.wait()
            assert await CallSessionService(db_session).cleanup_stale_sessions() == 0
            assert (
                await db_session.scalar(
                    select(CallSession.last_heartbeat_at).where(CallSession.id == serving_session.id)
                )
                == now.return_value
            )
        status, session_status = (
            await db_session.execute(
                select(Call.status, CallSession.status).join(CallSession).where(CallSession.id == serving_session.id)
            )
        ).one()
        assert status is (CallStatusEnum.ERROR if startup_error else CallStatusEnum.COMPLETED)
        assert session_status is CallSessionStatusEnum.ACTIVE
        assert await manager._count_active_calls() == 1
        order.append(phase)

    async def analysis(*args):
        await assert_terminal_call_still_blocks("analysis")

    async def broadcast(*args):
        await assert_terminal_call_still_blocks("broadcast")

    close_connections = handler.lifecycle_manager.close_connections

    async def close():
        await assert_terminal_call_still_blocks("connections")
        await close_connections()

    handler._run_post_call_analysis = AsyncMock(side_effect=analysis)
    monkeypatch.setattr("src.handlers.call.publish_workspace_event", AsyncMock(side_effect=broadcast))
    notification = AsyncMock(side_effect=RuntimeError("broker unavailable") if notification_failure else None)
    monkeypatch.setattr(call_module.notify_workspace_new_call_task, "kiq", notification)
    monkeypatch.setattr(handler.lifecycle_manager, "close_connections", close)

    if transport_ended:
        handler._capture_call_end()
        now.return_value = ended + timedelta(seconds=10)
        handler.clock.advance(10)

    def drain():
        order.append("drain")
        now.return_value = ended + timedelta(seconds=45)
        handler.clock.advance(45)

    monkeypatch.setattr(handler, "_cp_settle_consented_callback", AsyncMock(side_effect=lambda: order.append("settle")))
    monkeypatch.setattr(handler, "_cp_drain_history", AsyncMock(side_effect=drain))
    monkeypatch.setattr(handler, "_cp_play_reengagement", AsyncMock(return_value=False))
    monkeypatch.setattr(handler, "_cp_close_provider", AsyncMock(side_effect=lambda: order.append("close")))
    monkeypatch.setattr(handler, "_cp_drain_costs", AsyncMock(side_effect=lambda: order.append("costs")))

    handler.tasks.session_heartbeat = asyncio.create_task(handler._session_heartbeat_loop())
    try:
        if startup_error:
            await handler.finalize_call_with_error("provider initialization failed")
        else:
            await handler.finalize_call_once()
        assert handler.tasks.session_heartbeat.done()
        assert handler.hangup_state.media_lost is False
    finally:
        handler.tasks.session_heartbeat.cancel()
        await asyncio.gather(handler.tasks.session_heartbeat, return_exceptions=True)

    assert order == [
        "close",
        "settle",
        "drain",
        "costs",
        *([] if startup_error else ["analysis"]),
        "broadcast",
        "connections",
    ]
    assert handler.state.finalized is True
    assert handler.call.ended_at == ended
    assert handler.call.duration == 30
    leg = TransferLeg.from_summary(handler.call.cost_details["transfer_leg"])
    assert leg == TransferLeg(to="+70000000000", seconds=20, at_ms=10000)
    saved = (
        await db_session.execute(select(Call.duration, Call.ended_at, Call.cost_details).where(Call.id == call.id))
    ).one()
    assert saved.duration == 30
    assert saved.ended_at == ended
    assert saved.cost_details["transfer_leg"] == leg.to_summary()
    await db_session.refresh(serving_session)
    assert serving_session.status is (CallSessionStatusEnum.FAILED if startup_error else CallSessionStatusEnum.ENDED)
    assert serving_session.ended_at is not None
    assert await manager._count_active_calls() == 0
    if startup_error:
        assert handler.call.status is CallStatusEnum.ERROR
        notification.assert_not_awaited()
    else:
        assert handler.call.status is CallStatusEnum.COMPLETED
        notification.assert_awaited_once_with(str(call.id))
