import asyncio
import base64
import contextlib
from dataclasses import replace
from datetime import UTC, datetime
from itertools import product
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import orjson
import pytest
from pydantic_ai.usage import RunUsage
from sqlalchemy import select

from src.ai.agents.callback_extract_agent import ExtractedCallback
from src.ai.control import CONTROL_TIMEOUT, ControlOutcome
from src.ai.prompt_assembler import CALL_CONTEXT_VARIABLE, ROUTING_DISABLED_INSTRUCTION
from src.enums.billing import CostCategoryEnum
from src.enums.telephony import (
    CallbackDestinationEnum,
    CallbackRequestEnum,
    CallDirectionEnum,
    ControlAction,
    MessageKindEnum,
    SpeakerEnum,
    TurnPlacementEnum,
)
from src.handlers import call as call_module
from src.handlers.call import PROVIDER_SESSION_CLOSED_MESSAGE
from src.handlers.call_helpers import cascade as cascade_module
from src.handlers.call_helpers import control_plane as control_plane_module
from src.handlers.call_helpers.audio import CallRecorder
from src.handlers.call_helpers.caller_turn_engine import CallerTurnState, RequestReply, ScoreEndpoint
from src.handlers.call_helpers.constants import AUDIO, LIMITS, TIMEOUTS
from src.handlers.call_helpers.lines import PROVIDER_STALLED_LINE, RECONNECT_BRIDGE_LINE
from src.handlers.call_helpers.messages import MessageBuilder
from src.handlers.call_helpers.provider import provider_event
from src.handlers.call_helpers.realtime_provider import CascadeProvider
from src.handlers.call_helpers.response_debt import MAX_CANCELLED_REDRIVES
from src.handlers.call_helpers.response_lifecycle import CompletionStatusEnum
from src.handlers.call_helpers.response_output import (
    ENDPOINT_UNCERTAIN_INSTRUCTIONS,
    ResponseOrigin,
    ResponsePurposeEnum,
    TurnVerdictEnum,
    endpoint_uncertain_command,
    route_recovery_command,
)
from src.handlers.call_helpers.speech_playback import (
    MAX_CONCURRENT_RECOVERIES,
    MAX_RECOVERY_AUDIO_SECONDS,
    MIN_RECOVERY_AUDIO_SECONDS,
    SpeechPlayback,
)
from src.handlers.call_helpers.state import HeardSourceEnum
from src.handlers.call_helpers.tool_classification import NO_TOOLS, ToolClassification, classify_tools
from src.handlers.call_helpers.tool_dispatch import file_search_realtime
from src.handlers.call_helpers.write_ledger import write_key
from src.infrastructure.speechkit import SpeechWord, SynthesizedSpeech
from src.integrations.base import IntegrationOutcome
from src.integrations.yclients.tools import SEARCH_SERVICES
from src.models.cost_event import CostEvent
from src.models.message import Message
from src.services.cost_tracking import CostService
from tests._transcript import clip_recognizer
from tests.handlers._factories import DrivenClock, native_response_created, run_native_turn
from tests.handlers._parity import (
    B_ID,
    B_REF,
    BOOK,
    C_REF,
    COORDINATOR,
    D_ID,
    D_REF,
    SALES,
    SPECIALIST,
    ParityLeg,
    _assert_lifecycle_history,
    _team_telephony_leg,
    _team_web_leg,
    _wire_reconnect,
    callback_terms,
    seed_callback,
)
from tests.handlers._parity import TEAM_LEG_IDS as LEG_IDS
from tests.handlers._parity import TEAM_LEGS as LEGS
from tests.handlers._replay import _lifecycle_audio, _lifecycle_done, _lifecycle_event, _Tape
from tests.handlers._tool_catalog import offer_integrations
from tests.handlers._turn_replay import spoken_turn
from tests.handlers._wire import wire_frames
from tests.handlers.call_helpers._recording_audio import decode_channels, rms

pytestmark = pytest.mark.usefixtures("team_swap_leaves", "parity_boundaries", "silent_line_synthesis")
RECORD_ESTIMATE = CostService.record_estimate


def _canonical_content(host) -> list[str]:
    return [item["content"] for item in host._cp_composed_context(host._cp_tool_generation(), []) if "content" in item]


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_routing_releases_a_healthy_answer_before_drained_accounting(make_leg, monkeypatch):
    clock = DrivenClock()
    clock.advance(1)
    leg = make_leg(clock=clock)
    h = leg.h
    h.realtime = CascadeProvider()
    h.state.messages.append(MessageBuilder.caller_message("Какой у вас адрес?"))
    h._cp_caller_turns = 1
    h._cp_owe_the_caller()
    h._cp_escalate_unresponsive_session = AsyncMock()
    entered, release = asyncio.Event(), asyncio.Event()
    recorded = []

    async def cost(*args, **kwargs):
        entered.set()
        await release.wait()
        recorded.append((args, kwargs))

    monkeypatch.setattr(control_plane_module.CostService, "record_chat_completion", cost)
    monkeypatch.setattr(
        control_plane_module,
        "decide_route",
        AsyncMock(return_value=ControlOutcome(ControlAction.STAY, None, RunUsage(input_tokens=20, output_tokens=3))),
    )
    async with asyncio.timeout(2):
        h._launch_control_decision(h.state.messages, TurnPlacementEnum.NEW_TURN)
        await entered.wait()
        await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_address_cost"}})
        await _lifecycle_event(leg, _lifecycle_audio("resp_address_cost"))
        await _lifecycle_event(leg, _lifecycle_done("resp_address_cost", "Наш адрес — улица Лесная, пять."))
        await h._cp_await_tail()
        if leg.name == "web":
            assert any(call.args[0].get("type") == "audio" for call in h.send_to_browser.await_args_list)
        else:
            h.telephony.send_audio.assert_awaited()
        clock.advance(CONTROL_TIMEOUT + TIMEOUTS.PROVIDER_QUIET_DEADLINE + 0.1)
        await h._cp_tick_response_debt()
        h._cp_escalate_unresponsive_session.assert_not_awaited()
        drain = asyncio.create_task(h._cp_drain_costs())
        await asyncio.sleep(0)
        assert not drain.done()
        release.set()
        await drain
    assert len(recorded) == 1
    assert recorded[0][0][0] == COORDINATOR.workspace_id
    assert recorded[0][0][4:] == (20, 3)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_handoff_selects_the_validated_target_without_invented_speech(make_leg):
    clock = DrivenClock()
    leg = make_leg(clock=clock)

    await leg.route(B_REF)

    leg.h._cp_play_reengagement.assert_not_awaited()
    assert leg.active_name == B_REF.name
    assert leg.transfer_count == 1
    assert clock.now() == 0
    assert leg.reply_driven()
    await leg.session_updated()
    assert leg.reply_driven()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_caller_correction_during_floor_preparation_never_switches_assistant(make_leg):
    leg = make_leg()
    leg.h.clock = DrivenClock()
    correction = "Нет, не переводите. Скажите адрес."

    async def cancel():
        leg.h._cp_on_caller_turn()
        leg.h.state.messages.append(MessageBuilder.caller_message(correction))

    leg.h._cp_supersede_playback = AsyncMock(side_effect=cancel)
    await leg.route(B_REF)

    leg.h._cp_supersede_playback.assert_awaited_once()
    assert leg.active_name == COORDINATOR.name
    assert leg.transfer_count == 0
    assert not leg.reply_driven()
    assert [message.content for message in leg.h.state.messages] == [correction]


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_handoff_resolves_caller_input_before_switching(make_leg):
    async def check(resolution):
        clock = DrivenClock()
        leg = make_leg(clock=clock)
        h = leg.h
        if leg.name == "web" and resolution not in ("active", "confirmed"):
            return
        prepared = False

        async def supersede():
            nonlocal prepared
            if prepared:
                return
            prepared = True
            if resolution == "active":
                h.turn.caller_speaking = True
            elif resolution == "confirmed":
                h._cp_on_caller_turn()
            else:
                h.caller_turn.self_speech_started()
                h.caller_turn.voice_started()
                score = next(i for i in h.caller_turn.voice_ended() if isinstance(i, ScoreEndpoint))
                h.caller_turn.endpoint_scored(score.score_id, True, 0.99)
                h.caller_turn.self_speech_finished()
                assert h.caller_turn.provisional_pending

        async def resolve(seconds):
            if resolution == "echo":
                await h._cp_void_provisional_turn(control_plane_module.WordlessReasonEnum.SELF_ECHO)
            elif resolution == "lapsed":
                await h._cp_run_caller_intents(h.caller_turn.tick())

        clock.on_wait = resolve
        h._cp_supersede_playback = AsyncMock(side_effect=supersede)
        await leg.route(B_REF)

        h._cp_supersede_playback.assert_awaited()
        assert leg.transfer_count == int(resolution == "echo")
        assert leg.active_name == (B_REF.name if resolution == "echo" else COORDINATOR.name)
        assert leg.handoff_announced() is (resolution == "echo")
        if resolution == "echo":
            assert clock.now() <= TIMEOUTS.SILENCE_CHECK_INTERVAL
            h._cp_play_reengagement.assert_not_awaited()

    for resolution in ("active", "confirmed", "echo", "unresolved", "lapsed"):
        await check(resolution)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_route_preparation_excludes_new_native_replies_and_watchdog_redrives(make_leg):
    leg = make_leg()
    leg.h.clock = DrivenClock()
    leg.h.clock.advance(1)
    leg.h._cp_record_response_usage = AsyncMock()
    leg.h._cp_owe_the_caller()
    old_reply = "К сожалению, таких сведений у меня нет"

    created = native_response_created(leg.h, "late-native")

    async def supersede():
        for event in [
            created,
            {"type": "response.output_text.delta", "response_id": "late-native", "delta": old_reply},
            {
                "type": "response.output_audio.delta",
                "response_id": "late-native",
                "item_id": "late-native-item",
                "delta": base64.b64encode(b"\x01\x00" * 480).decode(),
            },
            {
                "type": "response.done",
                "response": {
                    "id": "late-native",
                    "status": "completed",
                    "output": [{"type": "message", "content": [{"type": "output_text", "text": old_reply}]}],
                },
            },
        ]:
            await leg.h._cp_dispatch_provider_event(orjson.dumps(event).decode())
        leg.h.clock.advance(10)
        await leg.h._cp_tick_response_debt()
        assert not leg.reply_driven()
        if leg.name == "web":
            assert not any(c.args[0].get("type") == "audio" for c in leg.h.send_to_browser.call_args_list)
        else:
            leg.h.telephony.send_audio.assert_not_awaited()
        assert not any(m.content == old_reply for m in leg.h.state.messages)
        return True

    leg.h._cp_supersede_playback = AsyncMock(side_effect=supersede)
    await leg.route(B_REF)
    leg.h._cp_supersede_playback.assert_awaited_once()
    assert leg.active_name == "Техподдержка"


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("arrival", ["load", "prewarm"])
async def test_parity_a_new_caller_turn_during_route_preparation_invalidates_the_route(make_leg, arrival, monkeypatch):
    leg = make_leg()

    async def correct():
        leg.h._cp_on_caller_turn()
        leg.h.state.messages.append(MessageBuilder.caller_message("Не надо переводить, я передумал."))

    async def load(assistant_id, workspace_id):
        if arrival == "load":
            await correct()
        return SPECIALIST

    async def prewarm(config):
        if arrival == "prewarm":
            await correct()

    monkeypatch.setattr(control_plane_module, "CallService", lambda db: SimpleNamespace(load_assistant_config=load))
    leg.h._cp_prewarm_tools = prewarm
    await leg.route(B_REF)

    assert leg.active_name == "Координатор"
    assert leg.transfer_count == 0
    assert not leg.handoff_announced()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize(
    "name_heard", [None, False, True], ids=["late-cut-before-name", "cut-before-name", "cut-after-name"]
)
async def test_parity_a_specialists_native_generation_cannot_inherit_the_outgoing_reply_directive(
    make_leg,
    monkeypatch,
    native_vendor_seams,
    name_heard,
):
    leg = make_leg(clock=DrivenClock())
    h = leg.h
    question = "Как написать, что ответила поддержка?"
    h._cp_on_accepted_caller_turn()
    h.state.messages.append(MessageBuilder.caller_message(question))
    await h._cp_send_provider(h.provider_ws, endpoint_uncertain_command())
    assert wire_frames(h.provider_ws)[-1]["response"]["instructions"] == ENDPOINT_UNCERTAIN_INSTRUCTIONS

    await leg.route(B_REF)
    await leg.session_updated()
    answer = f"Можно написать «С вами {B_REF.name}»."
    native_vendor_seams.reply["speech"] = answer
    native_vendor_seams.prime_prepared_lines(h)
    _, events = await run_native_turn(h, b"", [])

    assert leg.active_name == B_REF.name
    assert len(native_vendor_seams.requests) == 1
    messages = native_vendor_seams.requests[0]["messages"]
    assert question in str(messages)
    assert B_REF.name in messages[0]["content"]
    assert ENDPOINT_UNCERTAIN_INSTRUCTIONS not in str(messages)
    spoken = f"С вами {B_REF.name}. {answer}"
    assert native_vendor_seams.synthesized == [spoken]
    assert [e["text"] for e in events if e["type"] == "response.audio.unit_done"] == [spoken]
    assert [e["delta"] for e in events if e["type"] == "response.output_text.delta"] == [spoken]
    assert events[-1]["response"]["output"][-1]["content"][0]["transcript"] == spoken

    origin = h._cp_response_origins[events[-1]["response"]["id"]]
    playback = origin.playback
    step = playback.heard_limit_ms() // 9
    assert step > 0
    words = ["С", "вами", B_REF.name, "Можно", "написать", "С", "вами", B_REF.name]
    playback.words = tuple(SpeechWord(word, i * step, (i + 1) * step) for i, word in enumerate(words))
    if name_heard is None:
        h.clock.advance(playback.queued_until - h.clock.now() + 1)
    else:
        assert h.debt.answered_turn == origin.caller_turn
        h._cp_on_playback_position(origin.item_id, (3 if name_heard else 2) * step, True)
        assert playback.confirmed_stop_ms == (3 if name_heard else 2) * step
        assert h.debt.answered_turn != origin.caller_turn
    h._cp_on_accepted_caller_turn()
    h.state.messages.append(MessageBuilder.caller_message("Настройки сохранятся?"))
    monkeypatch.setattr(
        control_plane_module,
        "decide_route",
        AsyncMock(return_value=ControlOutcome(ControlAction.STAY, None, RunUsage())),
    )
    h._launch_control_decision(h.state.messages, TurnPlacementEnum.NEW_TURN)
    native_vendor_seams.reply["speech"] = "Настройки сохранятся."
    await run_native_turn(h, b"", [])
    follow_up = "Настройки сохранятся." if name_heard is not False else f"С вами {B_REF.name}. Настройки сохранятся."
    assert native_vendor_seams.synthesized == [spoken, follow_up]

    if name_heard is None:
        h._cp_on_playback_position(origin.item_id, 2 * step, True)
        assert playback.heard_text() == "С вами"
        h._cp_on_accepted_caller_turn()
        h.state.messages.append(MessageBuilder.caller_message("А договор?"))
        h._launch_control_decision(h.state.messages, TurnPlacementEnum.NEW_TURN)
        native_vendor_seams.reply["speech"] = "Договор тоже сохранится."
        await run_native_turn(h, b"", [])
        assert native_vendor_seams.synthesized[-1] == f"С вами {B_REF.name}. Договор тоже сохранится."


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_the_new_voice_identifies_itself_while_handoff_publication_is_pending(
    make_leg,
    native_vendor_seams,
    monkeypatch,
):
    leg = make_leg()
    h = leg.h
    native_vendor_seams.prime_prepared_lines(h)
    h.state.waiting_for_initial_greeting = False
    selector = AsyncMock(return_value=ControlOutcome(ControlAction.STAY, None, RunUsage()))
    monkeypatch.setattr(control_plane_module, "decide_route", selector)

    async def ask(question, answer):
        h._cp_on_accepted_caller_turn()
        await h._cp_commit_caller_turn(question, TurnPlacementEnum.NEW_TURN, None, False)
        h._launch_control_decision(h.state.messages, TurnPlacementEnum.NEW_TURN)
        native_vendor_seams.reply["speech"] = answer
        await h._cp_run_caller_intent(RequestReply(False))
        await _receive_native_answer(h)

    push = h._cp_push_active_config

    async def receive_after_destination_settles():
        await push()
        assert not h._cp_swap_settling
        await ask("Настройки сохранятся?", "Настройки сохранятся.")

    h._cp_push_active_config = receive_after_destination_settles
    h.provider_ws = await h.realtime.open_session(h)
    try:
        await leg.route(B_REF)
        assert not h._routed_this_utterance
        selector.return_value = ControlOutcome(ControlAction.STAY, None, None, failed=True, deadline_expired=True)
        await ask("А договор?", "Договор тоже сохранится.")
        assert native_vendor_seams.synthesized == [
            f"С вами {B_REF.name}. Настройки сохранятся.",
            "Договор тоже сохранится.",
        ]
    finally:
        await h.provider_ws.close()


async def _receive_native_answer(h) -> ResponseOrigin:
    async with asyncio.timeout(3), contextlib.aclosing(h.provider_ws.__aiter__()) as events:
        async for event in events:
            await h._cp_dispatch_provider_event(event)
            if event["type"] == "response.done":
                origin = h._cp_response_origins[event["response"]["id"]]
                assert origin.audio_admitted
                return origin
    raise AssertionError("Session closed before the answer")


@pytest.mark.parametrize("failed", [False, True], ids=["commit-pending", "commit-failed"])
async def test_telephone_reconnect_introduces_the_adopted_specialist_before_handoff_persistence(
    failed,
    monkeypatch,
    native_vendor_seams,
):
    leg = _team_telephony_leg()
    h = leg.h
    h.state.waiting_for_initial_greeting = False
    h._cp_on_accepted_caller_turn()
    await h._cp_commit_caller_turn("Настройки сохранятся?", TurnPlacementEnum.NEW_TURN, None, False)
    h._run_control = AsyncMock(return_value=ControlOutcome(ControlAction.STAY, None, None))
    entered, release = asyncio.Event(), asyncio.Event()

    async def persist(call):
        if failed:
            raise ConnectionError("Handoff persistence failed")
        entered.set()
        await release.wait()

    monkeypatch.setattr(call_module, "persist_call_record", persist)
    native_vendor_seams.reply["speech"] = "Настройки сохранятся."
    route = asyncio.create_task(leg.route(B_REF))
    try:
        if failed:
            await route
        else:
            await asyncio.wait_for(entered.wait(), 3)
            await h._cp_escalate_unresponsive_session()
        assert h._reconnect_requested and leg.active_name == B_REF.name
        await h._cp_reconnect_session()
        reply = await _receive_native_answer(h)
        assert reply.playback.heard_text() == f"С вами {B_REF.name}. Настройки сохранятся."
    finally:
        release.set()
        await route
        if h.provider_ws is not None:
            await h.provider_ws.close()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_two_cuts_preserve_late_evidence_of_the_first_introduction(
    make_leg,
    monkeypatch,
    native_vendor_seams,
):
    leg = make_leg(clock=DrivenClock())
    h = leg.h
    h.state.waiting_for_initial_greeting = False
    h._cp_on_accepted_caller_turn()
    h.state.messages.append(MessageBuilder.caller_message("Переключите в поддержку."))
    h._run_control = AsyncMock(return_value=ControlOutcome(ControlAction.STAY, None, None))
    entered, release = asyncio.Event(), asyncio.Event()

    async def recognize(pcm, rate, usage):
        entered.set()
        await release.wait()
        yield (SpeechWord("С", 0, 80), SpeechWord("вами", 80, 210), SpeechWord(B_REF.name, 210, 450))

    async def synthesize(fragments, voice, role, rate, timeout, usage):
        async for text in fragments:
            pcm = b"\x01\x00" * rate
            usage.submitted_characters += len(text)
            usage.received_bytes += len(pcm)
            yield pcm
        usage.completed = True

    async def ask(question, answer):
        h._cp_on_accepted_caller_turn()
        await h._cp_commit_caller_turn(question, TurnPlacementEnum.NEW_TURN, None, False)
        h._launch_control_decision(h.state.messages, TurnPlacementEnum.NEW_TURN)
        native_vendor_seams.reply["speech"] = answer
        await h._cp_run_caller_intent(RequestReply(False))
        return await _receive_native_answer(h)

    monkeypatch.setattr(control_plane_module, "transcribe_clip", recognize)
    monkeypatch.setattr(cascade_module, "stream_speech", synthesize)
    h.provider_ws = await h.realtime.open_session(h)
    try:
        await leg.route(B_REF)
        first = await _receive_native_answer(h)
        h.clock.advance(0.65)
        h._cp_on_playback_position(first.item_id, 650, True)
        try:
            await asyncio.wait_for(entered.wait(), 3)
            second = await ask("А договор?", "Второй ответ.")
            assert second.playback.heard_text() == f"С вами {B_REF.name}. Второй ответ."
            h._cp_on_playback_position(second.item_id, 0, True)
        finally:
            release.set()
            await h._cp_drain_history()
        assert first.playback.heard_text() == f"С вами {B_REF.name}"
        assert second.playback.heard_text() == ""
        third = await ask("А тариф?", "Третий ответ.")
        assert third.playback.heard_text() == "Третий ответ."
    finally:
        await h.provider_ws.close()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_handoff_speech_keeps_the_admitted_answer_and_terminal_farewell(
    make_leg,
    native_vendor_seams,
    subtests,
):
    for name, action, answer, expected in (
        ("Рада", "stay", "Я рада помочь с договором.", "С вами Рада. Я рада помочь с договором."),
        (
            "Анна-Мария",
            "stay",
            "Продиктуйте два предложения. С вами Анна-Мария.",
            "С вами Анна-Мария. Продиктуйте два предложения. С вами Анна-Мария.",
        ),
        ("Вера", "stay", "Можно написать «С вами Вера».", "С вами Вера. Можно написать «С вами Вера»."),
        ("Вера <think>", "stay", "Цена прежняя.", "Цена прежняя."),
        ("Вера", "end", "До свидания!", "До свидания!"),
    ):
        with subtests.test(name=name, action=action, answer=answer):
            leg = make_leg()
            h = leg.h
            h._cp_on_accepted_caller_turn()
            h.state.messages.append(MessageBuilder.caller_message("До свидания." if action == "end" else "Что нового?"))
            await leg.route(B_REF)
            await leg.session_updated()
            h.assistant_config = h.assistant_config.model_copy(update={"name": name})
            if action == "end" and leg.name == "telephony":
                h.call.call_sid = "test-handoff-room"
                h.telephony_control.terminate_call = AsyncMock(return_value=True)
            native_vendor_seams.prime_prepared_lines(h)
            native_vendor_seams.reply["tool"] = {
                "id": "call_conversation_turn_1",
                "type": "function",
                "function": {
                    "name": "conversation_turn",
                    "arguments": orjson.dumps(
                        {
                            "action": action,
                            "actions": [],
                            "intent": "other",
                            "speech": answer,
                            "basis": "Ответ по теме",
                        }
                    ).decode(),
                },
            }
            _, events = await run_native_turn(h, b"", [])
            assert native_vendor_seams.synthesized[-1] == expected
            assert [e["text"] for e in events if e["type"] == "response.audio.unit_done"] == [expected]


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("notice_finished", [False, True], ids=["notice-playing", "notice-finished"])
async def test_parity_a_talk_over_commit_after_a_route_repair_gets_its_own_reply(make_leg, notice_finished):
    leg = make_leg()
    ws = leg.h.provider_ws
    leg.h._cp_route_repaired_turn = leg.h._cp_caller_turns
    if notice_finished:
        leg.h.debt.mark_answered(leg.h._cp_caller_turns, None)
    await leg.h._cp_send_provider(ws, {"type": "input_audio_buffer.commit"})
    sent_before = len(wire_frames(ws))

    assert await leg.h._cp_send_provider(ws, {"type": "response.create"}) is True

    assert wire_frames(ws)[sent_before:] == [{"type": "response.create"}]


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_single_handoff_swaps_announces_and_drives_reply(make_leg):
    leg = make_leg()

    await leg.route(B_REF)
    assert leg.h._cp_confirmed_handoff_generation == leg.h._cp_tool_generation()

    assert leg.active_name == "Техподдержка"
    assert leg.transfer_count == 1
    assert leg.handoff_announced() is True
    assert leg.routed_this_utterance is True
    assert leg.reply_driven() is True

    stages = [entry["stage"] for entry in leg.h.tape.stages()]
    assert stages == ["swap_done", "destination_requested"]

    await leg.session_updated()
    assert leg.reply_driven() is True
    assert [entry["stage"] for entry in leg.h.tape.stages()][-1] == "destination_requested"


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_consumed_asr_preserves_the_specialist_reply(make_leg, lifecycle_leg, db_session, subtests):
    question = "Нужно тринадцать лицензий для моей сети салонов, сколько стоит одна?"
    answer = "Одна лицензия стоит 3200 рублей."
    for suffix, held, arrival in product(("", " ...", "revision"), (False, True), range(4)):
        with subtests.test(suffix=suffix, held=held, arrival=arrival):
            leg = await lifecycle_leg(make_leg)
            h = leg.h
            h.realtime = CascadeProvider()
            h.assistant_config = COORDINATOR
            h._cp_play_reengagement = type(h)._cp_play_reengagement.__get__(h)
            h._cp_synthesize_reengagement = AsyncMock(return_value=SynthesizedSpeech(b"\x02\x00" * 1200, ()))
            transcript = {
                "type": "conversation.item.input_audio_transcription.completed",
                "item_id": cascade_module.CallerInput(None).identity,
                "content_index": 0,
                "transcript": question,
                "incomplete": False,
            }
            await _lifecycle_event(leg, transcript)
            await leg.route(D_REF)
            await leg.session_updated()
            assert leg.active_name == "Продажи"
            assert h._cp_caller_transcript.open_text == question
            await h._cp_drain_history()
            history = [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages]
            assert not any(text == "С вами продолжит Продажи." for text, _, _ in history)
            audio_before = _routing_audio_bytes(leg)
            caller_turn = h._cp_caller_turns
            generation = h._cp_tool_generation()
            response_id = f"resp_specialist_{arrival}_{len(suffix)}"
            h.turn.patience_deadline = h.clock.now() + 1 if held else None
            completion = _lifecycle_done(response_id, answer)
            completion["control"] = {"action": "stay", "target": None, "actions": [], "intent": "question"}
            events = [
                native_response_created(h, response_id),
                _lifecycle_audio(response_id),
                completion,
            ]
            for event in events[:arrival]:
                await _lifecycle_event(leg, event)
            if held and arrival >= 2:
                assert h.turn.held_deltas
                assert _routing_audio_bytes(leg) == audio_before
                if arrival == 3:
                    assert h.turn.held_commit is not None
                    assert h.turn.held_response_done
            revised = (
                question.replace("моей сети", "моей небольшой сети") if suffix == "revision" else question + suffix
            )
            assert h._cp_caller_transcript.is_open is (arrival < 3 or held)
            open_revision = bool(suffix) and (arrival < 3 or held)
            await _lifecycle_event(leg, {**transcript, "transcript": revised})
            if open_revision:
                caller_turn += 1
                assert h._cp_caller_transcript.open_text == revised
                assert h._cp_caller_transcript.open_source == (transcript["item_id"], 0)
                history = [
                    (revised if text == question else text, offset, citations) for text, offset, citations in history
                ]
                if arrival == 0:
                    await h._cp_send_provider(h.provider_ws, {"type": "response.create"})
                    events[0] = native_response_created(h, response_id)
                else:
                    origin = h._cp_response_origins[response_id]
                    assert origin.caller_turn == caller_turn and not origin.retired
            else:
                assert h._cp_caller_transcript.open_text == question
                if arrival == 3 and not held:
                    assert not h._cp_caller_transcript.is_open
            for event in events[arrival:]:
                await _lifecycle_event(leg, event)
            assert h._cp_caller_turns == caller_turn
            assert h._cp_tool_generation() == generation
            origin = h._cp_response_origins[response_id]
            assert origin.caller_turn == caller_turn and not origin.retired
            assert origin.control is not None and origin.control.action is ControlAction.STAY
            h.turn.patience_deadline = None
            await h._cp_apply_control_tail(*h._cp_spawn_control_tail.call_args.args, origin)
            assert h.debt.answered_turn == caller_turn
            assert _routing_audio_bytes(leg) > audio_before
            citations = [{"file_id": "file-price", "filename": "Цены"}]
            offset = h.state.response_start_offset_ms
            if offset is not None:
                offset = max(0, offset - AUDIO.OFFSET_REWIND_MS)
            await _assert_lifecycle_history(
                leg,
                db_session,
                [*history, (answer, offset, citations)],
            )
            sent = [provider_event(call.args[0]) for call in h.provider_ws.send.await_args_list]
            assert not any(
                event.get("type") == "conversation.item.truncate" and event.get("item_id") == f"item_{response_id}"
                for event in sent
            )


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_handoff_answer_settles_resumed_caller_debt(make_leg, lifecycle_leg, db_session):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    h.realtime = CascadeProvider()
    h.assistant_config = COORDINATOR
    inputs = [cascade_module.CallerInput(None).identity for _ in range(2)]
    for identity in inputs:
        await spoken_turn(h, 1.5, 1.0)
        h._cp_bind_caller_input(identity)
    for identity, text in zip(inputs, ("Нужно девять лицензий", "Сколько за каждую и за всех вместе?"), strict=True):
        await _lifecycle_event(
            leg,
            {
                "type": "conversation.item.input_audio_transcription.completed",
                "item_id": identity,
                "content_index": 0,
                "transcript": text,
            },
        )
    assert h._cp_owed_before_onset
    await leg.route(D_REF)
    response_id = "resp_handoff_resumed_01"
    answer = "3700 рублей за лицензию, 33300 рублей за девять."
    await _lifecycle_event(leg, native_response_created(h, response_id))
    await _lifecycle_event(leg, _lifecycle_audio(response_id))
    done = _lifecycle_done(response_id, answer)
    done["control"] = {"action": "stay", "target": None, "actions": [], "intent": "question"}
    await _lifecycle_event(leg, done)
    await h._cp_drain_history()
    assert _routing_audio_bytes(leg) > 0
    await _assert_lifecycle_history(
        leg,
        db_session,
        [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages],
    )
    before = sum(event.get("type") == "response.create" for event in wire_frames(h.provider_ws))
    await h._cp_own_playout(False)
    assert sum(event.get("type") == "response.create" for event in wire_frames(h.provider_ws)) == before
    assert h.debt.answered_turn == h._cp_caller_turns
    assert [message.content for message in h.state.messages if message.speaker is SpeakerEnum.ASSISTANT] == [answer]
    await spoken_turn(h, 1.5, 1.0)
    correction = cascade_module.CallerInput(None).identity
    h._cp_bind_caller_input(correction)
    await _lifecycle_event(
        leg,
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "item_id": correction,
            "content_index": 0,
            "transcript": "Теперь нужно десять, пересчитайте",
        },
    )
    assert h.state.messages[-1].content == "Теперь нужно десять, пересчитайте"
    assert h.debt.answered_turn != h._cp_caller_turns


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_cross_team_target_rejected(make_leg):
    leg = make_leg()

    await leg.route(C_REF)

    assert leg.active_name == "Координатор"
    assert leg.transfer_count == 0
    assert leg.handoff_announced() is False


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_budget_exhausted_sticks_with_current_assistant(make_leg):
    leg = make_leg()
    leg.h.transfer_count = LIMITS.MAX_TRANSFERS_PER_CALL

    await leg.route(B_REF)

    assert leg.active_name == "Координатор"
    assert leg.transfer_count == LIMITS.MAX_TRANSFERS_PER_CALL
    assert leg.ended is False


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_route_deferred_while_caller_speaking(make_leg):
    leg = make_leg()
    leg.set_caller_speaking(True)

    await leg.route(B_REF)

    assert leg.active_name == "Координатор"
    assert leg.transfer_count == 0
    assert leg.reply_driven() is False
    assert leg.routed_this_utterance is False


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_one_transfer_per_utterance(make_leg):
    leg = make_leg()
    await leg.route(B_REF)
    assert leg.routed_this_utterance is True

    leg.h._launch_control_decision(
        [MessageBuilder.caller_message("переведите на техподдержку пожалуйста")],
        TurnPlacementEnum.OPEN_TURN,
    )
    assert leg.h._control_task is None

    leg.h._launch_control_decision(
        [MessageBuilder.caller_message("а ещё вопрос по оплате")], TurnPlacementEnum.NEW_TURN
    )
    assert leg.routed_this_utterance is False
    assert leg.h._control_task is not None
    leg.h._cancel_pending_control()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_history_preserved_across_swap(make_leg):
    leg = make_leg()
    leg.seed_history()
    before = leg.message_count()

    await leg.route(B_REF)

    assert leg.active_name == "Техподдержка"
    assert leg.message_count() >= before
    assert leg.h.state.messages[0].content == "хочу узнать про скидку на годовой тариф"


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_route_is_cancelled_when_caller_speaks_during_supersede(make_leg):
    leg = make_leg()

    async def _drain_then_caller_speaks() -> None:
        leg.set_caller_speaking(True)

    leg.h._cp_supersede_playback = AsyncMock(side_effect=_drain_then_caller_speaks)

    await leg.route(B_REF)
    await leg.session_updated()

    assert leg.active_name == "Координатор"
    assert leg.transfer_count == 0
    assert leg.reply_driven() is False


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_failed_swap_reconnects_instead_of_parking_recovery_forever(make_leg):
    leg = make_leg()
    leg.h.clock = DrivenClock()
    leg.h._cp_push_active_config = AsyncMock(side_effect=ConnectionError("session push failed"))

    await leg.route(B_REF)
    assert leg.h._cp_confirmed_handoff_generation is None

    assert leg.active_name == "Техподдержка"
    assert leg.h._reconnect_requested is True
    assert leg.h._cp_swap_settling is False
    assert not leg.reply_driven()
    assert not leg.handoff_announced()
    leg.h.provider_ws.close.assert_awaited_once()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("failure", ["session-push", "destination-after-callback-notice"])
async def test_parity_swap_recovery_answers_the_question_before_the_handoff_line(
    make_leg,
    monkeypatch,
    failure,
    lifecycle_leg,
    db_session,
):
    leg = _wire_reconnect(await lifecycle_leg(make_leg))
    h = leg.h
    h.assistant_config = COORDINATOR
    del h._cp_spawn_control_tail
    question = "Что делать с ошибкой семнадцать?"
    h._cp_on_accepted_caller_turn()
    await h._cp_commit_caller_turn(question, TurnPlacementEnum.NEW_TURN, None, False)

    async def speak(text, source, purpose):
        leg.h.state.messages.append(MessageBuilder.assistant_message(text))
        return True

    if failure == "session-push":
        h._cp_play_reengagement = AsyncMock(side_effect=speak)
        h._cp_push_active_config = AsyncMock(side_effect=ConnectionError("session push failed"))
        await leg.route(B_REF)
    else:
        h._cp_play_reengagement = control_plane_module.ControlPlaneMixin._cp_play_reengagement.__get__(h)
        receipt = "2099-01-02T12:00:00+00:00|"
        line = "Готово, перезвоним вам завтра в 15:00."
        seed_callback(h, receipt)
        notice = control_plane_module.CallbackResultNotice(
            callback_terms(receipt),
            None,
            line,
            "Перезвон уже оформлен.",
            control_plane_module.CallbackDeliveryEnum.PENDING,
        )
        h._cp_callback_result_notice = notice
        h._cp_create_callback = AsyncMock(side_effect=AssertionError("An admitted callback cannot book twice"))
        response_id = "resp_route_pending_callback_notice"
        await _lifecycle_event(leg, native_response_created(h, response_id))
        done = _lifecycle_done(response_id, "")
        done["response"]["output"] = []
        done["control"] = {
            "action": "route",
            "target": B_REF.model_dump(mode="json"),
            "actions": [],
            "intent": "unknown",
        }
        await _lifecycle_event(leg, done)
        await h._cp_await_tail()
        assert notice.delivery is control_plane_module.CallbackDeliveryEnum.HEARD
        assert _routing_audio_bytes(leg)
        assert h.debt.answered_turn < h._cp_last_accepted_turn
        await leg.session_updated()
        await leg.session_updated()
        assert len([frame for frame in wire_frames(h.provider_ws) if frame["type"] == "response.create"]) == 1
        for attempt in range(MAX_CANCELLED_REDRIVES + 2):
            response_id = f"resp_destination_failed_{attempt}"
            await _lifecycle_event(leg, native_response_created(h, response_id))
            done = _lifecycle_done(response_id, "")
            done["response"].update(status="failed", output=[])
            await _lifecycle_event(leg, done)
            await h._cp_await_tail()
        assert h._reconnect_requested
        h._cp_create_callback.assert_not_awaited()
    replacement = AsyncMock(reply=None)
    replacement.state.name = "OPEN"
    replacement.recognized = None
    replacement.reply = None
    monkeypatch.setattr(CascadeProvider, "open_session", AsyncMock(return_value=replacement))
    await leg.h._cp_reconnect_session()

    commands = [provider_event(c.args[0]) for c in replacement.send.call_args_list]
    assert leg.h.provider_ws is replacement
    assert any(c.get("type") == "response.create" for c in commands)
    assert question in _canonical_content(leg.h)
    assert "Техподдержка" in next(c["session"]["instructions"] for c in commands if c["type"] == "session.update")
    assert len([c for c in commands if c.get("type") == "response.create"]) == 1
    if failure != "session-push":
        assert [row.content for row in h.state.messages].count(line) == 1
        assert h.debt.answered_turn < h._cp_last_accepted_turn
        assert not any(c.get("type") == "input_audio_buffer.commit" for c in commands)
        await _assert_lifecycle_history(
            leg, db_session, [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages]
        )


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_reconnected_history_survives_a_later_handoff(make_leg, monkeypatch):
    leg = make_leg()
    leg.h.state.messages = [
        MessageBuilder.caller_message("Я Сергей из Северстроя, нужно тринадцать лицензий"),
        MessageBuilder.assistant_message("Одна лицензия стоит три тысячи двести рублей"),
        MessageBuilder.caller_message("Поправлю: Андрей, четырнадцать лицензий"),
    ]
    replacement = AsyncMock(reply=None)
    replacement.state.name = "OPEN"
    monkeypatch.setattr(CascadeProvider, "open_session", AsyncMock(return_value=replacement))

    await leg.h._cp_reconnect_session()
    await leg.route(B_REF)
    await leg.session_updated()

    commands = [provider_event(c.args[0]) for c in replacement.send.call_args_list]
    instructions = [c["session"]["instructions"] for c in commands if c["type"] == "session.update"][-1]
    conversation = _canonical_content(leg.h)
    assert leg.active_name == "Техподдержка"
    assert "Северстроя" not in instructions
    assert "Я Сергей из Северстроя, нужно тринадцать лицензий" in conversation
    assert "Поправлю: Андрей, четырнадцать лицензий" in conversation

    leg.h.state.messages.extend(
        [
            MessageBuilder.assistant_message("Одну секунду, пожалуйста"),
            MessageBuilder.caller_message("Приложение выдаёт ошибку семнадцать"),
            MessageBuilder.assistant_message("С вами продолжит техподдержка"),
            MessageBuilder.assistant_message("Отключите VPN и перезапустите приложение"),
            MessageBuilder.caller_message("Напомните моё имя, компанию и количество лицензий"),
            MessageBuilder.caller_message("Какие данные я назвал в начале разговора?"),
        ]
    )
    expected_history = [
        ("user" if message.speaker is SpeakerEnum.CALLER else "assistant", message.content)
        for message in leg.h.state.messages
        if message.speaker in (SpeakerEnum.CALLER, SpeakerEnum.ASSISTANT)
    ]
    second = AsyncMock(reply=None)
    second.state.name = "OPEN"
    monkeypatch.setattr(CascadeProvider, "open_session", AsyncMock(return_value=second))

    await leg.h._cp_reconnect_session()

    assert [
        (item["role"], item["content"])
        for item in leg.h._cp_composed_context(leg.h._cp_tool_generation(), [])
        if item.get("role") in ("user", "assistant")
    ] == expected_history
    assert leg.h.provider_ws is second
    replacement.close.assert_awaited_once()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_reconnect_records_the_interrupted_history_of_an_unsequenced_response(make_leg, monkeypatch):
    leg = make_leg()
    h = leg.h
    history = MessageBuilder.assistant_message("Стрижка стоит две тысячи", audio_offset_ms=0)
    origin = ResponseOrigin(
        h._cp_tool_generation(),
        h._cp_caller_turns,
        h._cp_tools,
        ResponsePurposeEnum.ANSWER,
        history=history,
    )
    h._cp_response_origins = {"resp_cut": origin}
    h._cp_record_response_history = AsyncMock()
    replacement = AsyncMock(reply=None)
    replacement.state.name = "OPEN"
    monkeypatch.setattr(CascadeProvider, "open_session", AsyncMock(return_value=replacement))

    await h._cp_reconnect_session()

    recorded = h._cp_record_response_history.await_args
    assert recorded.args[0].content == history.content
    assert recorded.args[1] is origin
    assert h.provider_ws is replacement
    before = wire_frames(replacement)
    await _lifecycle_event(leg, _lifecycle_done("resp_cut", "Стрижка стоит две тысячи"))
    assert wire_frames(replacement) == [
        *before,
        {
            "type": "conversation.item.truncate",
            "item_id": "item_resp_cut",
            "content_index": 0,
            "audio_end_ms": 0,
        },
    ]
    assert h._cp_response_origins["resp_cut"] is origin
    assert origin.retired and origin.control is None
    assert h._cp_active_response_id is None
    assert all(call.args[0].content == history.content for call in h._cp_record_response_history.await_args_list)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("boundary", ["bridge", "connect"])
@pytest.mark.parametrize("hangup", [False, True])
async def test_parity_reconnect_uses_current_caller_state_after_waits(make_leg, boundary, hangup, monkeypatch):
    leg = make_leg()
    h = leg.h
    h._cp_on_accepted_caller_turn()
    h.state.messages.append(MessageBuilder.caller_message("Я Сергей, тринадцать лицензий"))
    correction = "Поправлю: Андрей, четырнадцать лицензий"
    replacement = AsyncMock(reply=None)
    replacement.state.name = "OPEN"

    def change_caller_state():
        if hangup:
            h.state.finalized = True
        else:
            h._cp_on_accepted_caller_turn()
            h.state.messages.append(MessageBuilder.caller_message(correction))

    async def speak(text, source, purpose):
        if boundary == "bridge":
            change_caller_state()
        return True

    async def connect(provider, host):
        assert provider is h.realtime
        assert host is h
        if boundary == "connect":
            change_caller_state()
        return replacement

    h._cp_play_reengagement = AsyncMock(side_effect=speak)
    monkeypatch.setattr(CascadeProvider, "open_session", connect)

    await h._cp_reconnect_session()

    sent = [provider_event(call.args[0]) for call in replacement.send.await_args_list]
    if hangup:
        assert h.provider_ws is not replacement
        assert not any(event["type"] == "response.create" for event in sent)
        if boundary == "connect":
            replacement.close.assert_awaited_once()
    else:
        restored = [
            item["content"] for item in h._cp_composed_context(h._cp_tool_generation(), []) if item["role"] == "user"
        ]
        assert restored == ["Я Сергей, тринадцать лицензий", correction]
        assert any(event["type"] == "response.create" for event in sent)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_reconnect_does_not_redrive_an_already_heard_answer(make_leg, lifecycle_leg, monkeypatch):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    question = "Какой у вас адрес?"
    answer = "Наш адрес — улица Лесная, дом пять."
    h._cp_on_caller_turn()
    await h._cp_commit_caller_turn(question, TurnPlacementEnum.NEW_TURN, None, False)
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_answered"}})
    await _lifecycle_event(leg, _lifecycle_audio("resp_answered"))
    await _lifecycle_event(leg, _lifecycle_done("resp_answered", answer))
    await h._cp_await_tail()
    assert h.debt.answered_turn == h._cp_caller_turns
    assert any(message.content == answer for message in h.state.messages)
    h.clock.advance(1.1)
    replacement = _Tape([])
    monkeypatch.setattr(CascadeProvider, "open_session", AsyncMock(return_value=replacement))

    await h._cp_reconnect_session()

    assert h.provider_ws is replacement
    assert h.debt.answered_turn == h._cp_caller_turns
    assert not any(event["type"] == "response.create" for event in replacement.sent)
    restored = "\n".join(_canonical_content(h))
    assert question in restored and answer in restored
    h.clock.advance(TIMEOUTS.PROVIDER_QUIET_DEADLINE + 1)
    await h._cp_tick_response_debt()
    assert not any(event["type"] == "response.create" for event in replacement.sent)
    assert not h._reconnect_requested


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("classification_finished", [False, True])
async def test_reconnect_reclassifies_the_owed_question_before_releasing_team_audio(
    make_leg,
    classification_finished,
    lifecycle_leg,
    db_session,
    monkeypatch,
    native_vendor_seams,
):
    leg = await _routing_spoken_leg(make_leg, lifecycle_leg)
    h = leg.h
    old_ws = h.provider_ws
    entered, release, old_entered, old_wait = (asyncio.Event() for _ in range(4))

    async def classify(messages, context):
        assert any(message.content == question for message in messages)
        if context[0] is old_ws:
            old_entered.set()
            if not classification_finished:
                await old_wait.wait()
            return ControlOutcome(ControlAction.ROUTE, D_REF, None)
        entered.set()
        await release.wait()
        return ControlOutcome(ControlAction.ROUTE, B_REF, None)

    h._run_control = AsyncMock(side_effect=classify)
    question = "При входе ошибка семнадцать. Как её исправить?"
    h._cp_on_accepted_caller_turn()
    await h._cp_commit_caller_turn(question, TurnPlacementEnum.NEW_TURN, None, False)
    h._launch_control_decision(h.state.messages, TurnPlacementEnum.NEW_TURN)
    await asyncio.wait_for(old_entered.wait(), 2)
    old_selection = h._control_task
    if classification_finished:
        await old_selection
    replacement = await h.realtime.open_session(h)
    monkeypatch.setattr(CascadeProvider, "open_session", AsyncMock(return_value=replacement))
    answer = "Отключите VPN и перезапустите приложение."
    spoken = f"С вами {SPECIALIST.name}. {answer}"
    native_vendor_seams.reply["speech"] = answer
    native_vendor_seams.prime_prepared_lines(h)
    try:
        await h._cp_reconnect_session()
        h._cp_provider_task = asyncio.create_task(h._cp_pump_provider())
        await asyncio.wait_for(entered.wait(), 2)
        assert not native_vendor_seams.requests and not native_vendor_seams.synthesized
        bridge_audio = _routing_audio_bytes(leg)
        assert bridge_audio == (2400 if leg.name == "web" else 1200)
        bridge_history = [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages]
        assert [m.content for m in h.state.messages if m.speaker is SpeakerEnum.ASSISTANT] == [RECONNECT_BRIDGE_LINE]
        await _assert_lifecycle_history(leg, db_session, bridge_history)
        release.set()
        async with asyncio.timeout(3):
            while not any(message.content == spoken for message in h.state.messages):
                await asyncio.sleep(0)
        await h._cp_await_tail()
        await h._cp_drain_history()
        assert leg.active_name == SPECIALIST.name and leg.transfer_count == 1
        assert native_vendor_seams.synthesized == [spoken]
        assert len(native_vendor_seams.requests) == 1
        assert question in str(native_vendor_seams.requests[0]["messages"])
        assert SPECIALIST.name in native_vendor_seams.requests[0]["messages"][0]["content"]
        assert not any(
            SALES.name in message.content for message in h.state.messages if message.speaker is SpeakerEnum.ASSISTANT
        )
        assert _routing_audio_bytes(leg) > bridge_audio
        assert [m.content for m in h.state.messages if m.speaker is SpeakerEnum.ASSISTANT] == [
            RECONNECT_BRIDGE_LINE,
            spoken,
        ]
        await _assert_lifecycle_history(
            leg,
            db_session,
            [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages],
        )
        assert h.debt.answered_turn == h._cp_caller_turns
    finally:
        release.set()
        old_wait.set()
        await replacement.close()
        h._cancel_pending_control()
        if h._cp_provider_task is not None:
            h._cp_provider_task.cancel()
            await asyncio.gather(h._cp_provider_task, return_exceptions=True)
        await asyncio.gather(old_selection, return_exceptions=True)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_failed_native_configuration_closes_the_unadopted_session(make_leg, monkeypatch):
    leg = make_leg()
    leg.h.state.messages.append(MessageBuilder.caller_message("Сколько стоит лицензия?"))
    leg.h._cp_on_reopen_failure = AsyncMock()
    replacement = AsyncMock(reply=None)
    replacement.state.name = "OPEN"
    replacement.send.side_effect = ConnectionError("native configuration send failed")
    monkeypatch.setattr(CascadeProvider, "open_session", AsyncMock(return_value=replacement))

    await leg.h._cp_reconnect_session()

    assert leg.h.provider_ws is None
    leg.h._cp_on_reopen_failure.assert_awaited_once()
    replacement.close.assert_awaited_once()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_queued_control_tail_never_consumes_a_later_turns_decision(make_leg):
    leg = make_leg()
    leg.h._cp_tail_lock = asyncio.Lock()
    async with leg.h._cp_tail_lock:
        leg.h._cp_spawn_control_tail(True, TurnVerdictEnum.COMPLETE, "Секунду, пожалуйста")
        leg.h._cp_on_caller_turn()
        decision = ControlOutcome(action=ControlAction.ROUTE, target=B_REF, usage=None)
        pending = asyncio.get_running_loop().create_future()
        pending.set_result(decision)
        leg.h._control_task = pending
    await leg.h._cp_await_tail()

    assert leg.active_name == "Координатор"
    assert leg.h._control_task is pending


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_failed_floor_preparation_recovers_without_claiming_a_handoff(
    make_leg,
    lifecycle_leg,
    db_session,
):
    leg = await _routing_spoken_leg(make_leg, lifecycle_leg)
    h = leg.h
    question = "Помогите с ошибкой семнадцать"
    h._cp_on_caller_turn()
    await h._cp_commit_caller_turn(question, TurnPlacementEnum.NEW_TURN, None, False)
    h._cp_mark_turn_answered(h._cp_caller_turns, None)
    h._cp_synthesize_reengagement.return_value = None
    h._cp_prepare_route = AsyncMock(return_value=False)

    await leg.route(B_REF)

    assert leg.active_name == "Координатор"
    assert leg.transfer_count == 0
    commands = leg.forced_steering()
    assert commands == [route_recovery_command()]
    assert h.debt.owed_since > 0
    assert h.debt.answered_turn != h._cp_caller_turns
    assert _routing_audio_bytes(leg) == 0
    offset = 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None
    await _assert_lifecycle_history(leg, db_session, [(question, offset, None)])

    failure = commands[0]["response"]["control_line"]
    assert failure == control_plane_module.ROUTE_UNAVAILABLE_LINE
    response_id = "resp_route_failure_fallback"
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
    await _lifecycle_event(leg, {"type": "response.output_text.delta", "response_id": response_id, "delta": failure})
    await _lifecycle_event(leg, _lifecycle_audio(response_id))
    done = _lifecycle_done(response_id, failure)
    done["response"]["output"][0]["content"][0].pop("annotations")
    await _lifecycle_event(leg, done)
    await h._cp_await_tail()

    assert _routing_audio_bytes(leg) > 0
    await _assert_lifecycle_history(leg, db_session, [(question, offset, None), (failure, offset, None)])
    assert h.debt.answered_turn == h._cp_caller_turns
    assert not h.debt.continuation_expected
    assert len(leg.forced_steering()) == 1
    if leg.name == "web":
        assert not leg.handoff_announced()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("at_cap", [False, True])
async def test_parity_route_failure_is_terminal_until_a_new_caller_revision(
    make_leg,
    at_cap,
    lifecycle_leg,
    db_session,
):
    leg = await _routing_spoken_leg(make_leg, lifecycle_leg)
    h = leg.h
    if at_cap:
        h.transfer_count = LIMITS.MAX_TRANSFERS_PER_CALL
    h._cp_on_caller_turn()
    question = "Сколько стоят тринадцать лицензий?"
    await h._cp_commit_caller_turn(question, TurnPlacementEnum.NEW_TURN, None, False)
    h.debt.continuation_expected = True
    await h._cp_keep_current_assistant()

    assert h.debt.answered_turn == h._cp_caller_turns
    assert not h.debt.continuation_expected
    assert not leg.reply_driven()
    failure = control_plane_module.ROUTE_UNAVAILABLE_LINE
    offset = 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None
    expected = [(question, offset, None), (failure, offset, None)]
    await _assert_lifecycle_history(leg, db_session, expected)
    audible = _routing_audio_bytes(leg)
    assert audible == (2400 if leg.name == "web" else 1200)

    response_id = "resp_unsolicited_price_after_route_failure"
    price = "Одна лицензия стоит 4500 рублей."
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
    await _lifecycle_event(leg, {"type": "response.output_text.delta", "response_id": response_id, "delta": price})
    await _lifecycle_event(leg, _lifecycle_audio(response_id))
    await _lifecycle_event(leg, _lifecycle_done(response_id, price))
    await h._cp_await_tail()
    await h._cp_keep_current_assistant()
    assert _routing_audio_bytes(leg) == audible
    await _assert_lifecycle_history(leg, db_session, expected)
    assert not leg.reply_driven()

    h._cp_on_caller_turn()
    await h._cp_commit_caller_turn("Тогда соедините с техподдержкой", TurnPlacementEnum.NEW_TURN, None, False)
    assert h.debt.answered_turn != h._cp_caller_turns
    await leg.route(B_REF)
    await leg.session_updated()
    assert leg.active_name == (COORDINATOR.name if at_cap else SPECIALIST.name)
    assert leg.transfer_count == (LIMITS.MAX_TRANSFERS_PER_CALL if at_cap else 1)
    assert leg.reply_driven() is not at_cap
    assert _routing_audio_bytes(leg) == audible + (2400 if leg.name == "web" else 1200) * int(at_cap)
    await _assert_lifecycle_history(
        leg,
        db_session,
        [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages],
    )


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("start_at", ["synthesis", "playback"])
async def test_parity_route_notice_retires_responses_started_before_playback_finishes(
    make_leg,
    start_at,
    lifecycle_leg,
    db_session,
    monkeypatch,
):
    leg = await _routing_spoken_leg(make_leg, lifecycle_leg)
    h = leg.h
    vendor = await _routing_read_catalog(leg, monkeypatch, "Стрижка — 2300 рублей.")
    h._cp_on_caller_turn()
    question = "Соедините со специалистом по стрижкам"
    await h._cp_commit_caller_turn(question, TurnPlacementEnum.NEW_TURN, None, False)
    h.debt.continuation_expected = True
    h._cp_owed_before_onset = True
    response_id = "resp_unsolicited_during_route_notice"
    started = False

    async def start_response():
        nonlocal started
        if started:
            return
        started = True
        assert h.debt.answered_turn != h._cp_caller_turns
        assert not await h._cp_send_provider(h.provider_ws, {"type": "response.create"})
        await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})

    async def synthesize(text):
        assert text == control_plane_module.ROUTE_UNAVAILABLE_LINE
        await start_response()
        return SynthesizedSpeech(b"\x02\x00" * 1200, ())

    async def send_audio(*args):
        if leg.name != "web" or args[0].get("type") == "audio":
            await start_response()
        return True

    if start_at == "synthesis":
        h._cp_synthesize_reengagement.side_effect = synthesize
    elif leg.name == "web":
        h.send_to_browser.side_effect = send_audio
    else:
        h.telephony.send_audio.side_effect = send_audio
    await h._cp_keep_current_assistant()
    assert started
    assert h.caller_turn.state is CallerTurnState.LISTENING
    audible = _routing_audio_bytes(leg)
    assert audible == (2400 if leg.name == "web" else 1200)

    price = "Стрижка стоит 4500 рублей."
    await _lifecycle_event(leg, {"type": "response.output_text.delta", "response_id": response_id, "delta": price})
    await _lifecycle_event(leg, _lifecycle_audio(response_id))
    done = _lifecycle_done(response_id, price)
    done["response"]["output"].append(
        {
            "type": "function_call",
            "name": SEARCH_SERVICES.name,
            "call_id": "call_unsolicited_during_notice",
            "arguments": '{"query":"стрижка"}',
        }
    )
    await _lifecycle_event(leg, done)
    await h.tool_runner.drain()
    await h._cp_await_tail()

    vendor.assert_not_awaited()
    assert _routing_audio_bytes(leg) == audible
    offset = 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None
    await _assert_lifecycle_history(
        leg,
        db_session,
        [(question, offset, None), (control_plane_module.ROUTE_UNAVAILABLE_LINE, offset, None)],
    )
    assert not leg.reply_driven()
    assert h.debt.answered_turn == h._cp_caller_turns
    assert not h.debt.continuation_expected
    sent = [provider_event(call.args[0]) for call in h.provider_ws.send.await_args_list]
    assert not any(event.get("item", {}).get("type") == "function_call_output" for event in sent)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("completion", ["native-read", "narrated-read", "narrated-kb"])
async def test_parity_route_terminal_reply_never_authorizes_new_tool_or_kb_work(
    make_leg,
    completion,
    lifecycle_leg,
    db_session,
    monkeypatch,
):
    monkeypatch.setattr(control_plane_module.CostService, "record_chat_completion", AsyncMock())
    leg = await _routing_spoken_leg(make_leg, lifecycle_leg)
    h = leg.h
    price = "Стрижка — 2300 рублей."
    vendor = await _routing_read_catalog(leg, monkeypatch, price)
    backend = SimpleNamespace(search=AsyncMock(return_value=price))
    monkeypatch.setattr(control_plane_module, "get_knowledge_backend", lambda: backend)
    h._cp_on_caller_turn()
    question = "Сколько стоит стрижка?"
    await h._cp_commit_caller_turn(question, TurnPlacementEnum.NEW_TURN, None, False)
    if completion == "narrated-kb":
        leg.dispatcher.vector_store_id = "vs-route-terminal"
        classification = classify_tools([file_search_realtime(leg.dispatcher.vector_store_id)])
        if leg.name == "web":
            h.tools |= classification
        else:
            h.tools_executor.tools |= classification
        h._cp_launch_kb_prefetch(question)
        await h._cp_kb_prefetch.task
        assert h._cp_kb_prefetch.query == question
        assert h._cp_kb_prefetch.origin.caller_turn == h._cp_caller_turns
        assert await h._cp_kb_snippets_lookup(question) == price
    await h._cp_keep_current_assistant()
    audible = _routing_audio_bytes(leg)
    assert not leg.forced_steering()
    assert audible == (2400 if leg.name == "web" else 1200)

    response_id = "resp_route_terminal_tool"
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
    done = _lifecycle_done(response_id, "")
    if completion == "native-read":
        done["response"]["output"] = [
            {
                "type": "function_call",
                "name": SEARCH_SERVICES.name,
                "call_id": "call_route_terminal_tool",
                "arguments": '{"query":"стрижка"}',
            }
        ]
    else:
        name = "file_search" if completion == "narrated-kb" else SEARCH_SERVICES.name
        done["response"]["output"][0]["content"][0]["transcript"] = f'<{name}>{{"query":"стрижка"}}</{name}>'
    await _lifecycle_event(leg, done)
    await h.tool_runner.drain()
    await h._cp_await_tail()
    vendor.assert_not_awaited()
    assert backend.search.await_count == int(completion == "narrated-kb")
    assert _routing_audio_bytes(leg) == audible
    offset = 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None
    expected = [(question, offset, None), (control_plane_module.ROUTE_UNAVAILABLE_LINE, offset, None)]
    await _assert_lifecycle_history(leg, db_session, expected)
    sent = [provider_event(call.args[0]) for call in h.provider_ws.send.await_args_list]
    assert not any(event.get("item", {}).get("type") == "function_call_output" for event in sent)
    h.clock.advance(TIMEOUTS.PROVIDER_QUIET_DEADLINE + 0.1)
    await h._cp_tick_response_debt()
    assert not leg.reply_driven()
    assert h.debt.answered_turn == h._cp_caller_turns
    assert not h._reconnect_requested
    h.provider_ws.close.assert_not_awaited()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("completed_read", [False, True], ids=["no-evidence", "completed-read"])
async def test_parity_failed_route_notice_has_one_narrow_remedy_before_reconnect(
    make_leg,
    completed_read,
    lifecycle_leg,
    db_session,
    monkeypatch,
):
    leg = await _routing_spoken_leg(make_leg, lifecycle_leg)
    h = leg.h
    question = "Сколько стоит стрижка?"
    price = "Стрижка — 2300 рублей."
    vendor = await _routing_read_catalog(leg, monkeypatch, price)
    h._cp_on_caller_turn()
    await h._cp_commit_caller_turn(question, TurnPlacementEnum.NEW_TURN, None, False)
    offset = 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None
    expected = [(question, offset, None)]
    if completed_read:
        arguments = {"query": "стрижка"}
        assert await h._cp_dispatch_off_band_tool(
            SEARCH_SERVICES.name,
            arguments,
            leg.dispatcher.generation,
            h._cp_capture_tool_authority(),
        ) == IntegrationOutcome.read(price)
        vendor.assert_awaited_once()
        assert vendor.await_args.kwargs["arguments"] == arguments
        context = leg.dispatcher.ctx
        tool_messages = [
            MessageBuilder.tool_call_message(SEARCH_SERVICES.name, orjson.dumps(arguments).decode()),
            MessageBuilder.tool_result_message(SEARCH_SERVICES.name, price),
            MessageBuilder.tool_action_message(
                SEARCH_SERVICES.name,
                IntegrationOutcome.read(price),
                None,
                context.assistant_id,
                context.assistant_config.name,
            ),
        ]
        expected.extend((message.content, message.audio_offset_ms, message.citations) for message in tool_messages)
    h._cp_synthesize_reengagement.return_value = None
    await h._cp_keep_current_assistant()
    initial_commands = leg.forced_steering()
    assert initial_commands == [route_recovery_command()]
    assert initial_commands[0]["response"]["control_line"] == control_plane_module.ROUTE_UNAVAILABLE_LINE

    for index in range(2):
        response_id = f"resp_failed_route_notice_{index}"
        await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
        done = _lifecycle_done(response_id, "")
        done["response"]["status"] = "failed"
        done["response"]["output"] = []
        await _lifecycle_event(leg, done)
        await h._cp_await_tail()
        assert leg.forced_steering() == initial_commands * 2
        assert h.debt.answered_turn != h._cp_caller_turns
        assert h.debt.owed_since > 0
        assert not h._reconnect_requested

    h.clock.advance(TIMEOUTS.PROVIDER_QUIET_DEADLINE + 0.1)
    await h._cp_tick_response_debt()
    await h._cp_tick_response_debt()
    assert h._reconnect_requested
    h.provider_ws.close.assert_awaited_once()
    assert leg.forced_steering() == initial_commands * 2
    assert _routing_audio_bytes(leg) == 0
    assert vendor.await_count == int(completed_read)
    assert [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages] == expected
    if leg.name == "telephony":
        rows = (
            await db_session.execute(
                select(Message.content, Message.audio_offset_ms, Message.citations)
                .where(Message.call_id == h.call.id)
                .order_by(Message.sequence)
            )
        ).all()
        assert [tuple(row) for row in rows] == expected
    else:
        frames = [call.args[0] for call in h.send_to_browser.await_args_list]
        assert [frame["text"] for frame in frames if frame.get("type") == "transcript"] == [question]
        assert len([frame for frame in frames if frame.get("type") == "tool_call"]) == int(completed_read)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("delivered", [True, False])
async def test_parity_route_notice_cannot_settle_or_retry_on_a_replacement_socket(make_leg, lifecycle_leg, delivered):
    leg = await _routing_spoken_leg(make_leg, lifecycle_leg)
    h = leg.h
    h._cp_on_caller_turn()
    replacement = AsyncMock()
    replacement.state.name = "OPEN"

    async def replace_socket(*args):
        await h._cp_detach_replaced_session()
        h.provider_ws = replacement
        return SynthesizedSpeech(b"\x02\x00" * 1200, ()) if delivered else None

    h._cp_synthesize_reengagement.side_effect = replace_socket
    assert await h._cp_keep_current_assistant()
    assert _routing_audio_bytes(leg) == 0
    assert h.debt.answered_turn != h._cp_caller_turns
    replacement.send.assert_not_awaited()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_interrupted_route_failure_keeps_the_new_caller_revision_owed(make_leg, lifecycle_leg):
    leg = await _routing_spoken_leg(make_leg, lifecycle_leg)
    h = leg.h
    h._cp_on_caller_turn()
    h._cp_synthesize_reengagement.return_value = SynthesizedSpeech(b"\x02\x00" * h._cp_audio_rate * 2, ())
    interrupted = False
    frames = 0

    async def interrupt(*args):
        nonlocal interrupted, frames
        if leg.name == "web" and args[0].get("type") != "audio":
            return True
        frames += 1
        if frames == 2:
            interrupted = True
            h._cp_on_caller_turn()
            await h._cp_commit_caller_turn(
                "Нет, я хочу поговорить с техподдержкой",
                TurnPlacementEnum.NEW_TURN,
                None,
                False,
            )
        return True

    if leg.name == "web":
        h.send_to_browser.side_effect = interrupt
    else:
        h.telephony.send_audio.side_effect = interrupt
    await h._cp_keep_current_assistant()
    await h._cp_drain_history()

    assert interrupted
    assert 0 < _routing_audio_bytes(leg) < h._cp_audio_rate * (4 if leg.name == "web" else 2)
    assert h.debt.owed_since > 0
    assert h.debt.answered_turn != h._cp_caller_turns
    assert not leg.reply_driven()
    assert h.state.messages[-1].content == "Нет, я хочу поговорить с техподдержкой"
    assert leg.transfer_count == 0


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_late_response_completion_cannot_consume_the_new_caller_decision(make_leg):
    leg = make_leg()
    leg.h._cp_record_response_usage = AsyncMock()
    leg.h._cp_note_response_started("old-response")
    leg.h._cp_on_caller_turn()
    leg.h.state.messages.append(MessageBuilder.caller_message("Не надо переводить"))
    pending = asyncio.get_running_loop().create_future()
    pending.set_result(ControlOutcome(action=ControlAction.ROUTE, target=B_REF, usage=None))
    leg.h._control_task = pending

    await leg.h._cp_finish_response({"response": {"id": "old-response", "status": "completed", "output": []}})
    await leg.h._cp_await_tail()

    assert leg.active_name == "Координатор"
    assert leg.h._control_task is pending


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("identity", [None, "resp_unrequested", "resp_current"])
async def test_completion_identity_cannot_be_inferred_from_the_only_active_reply(make_leg, identity, lifecycle_leg):
    owned = await lifecycle_leg(make_leg)
    leg = ParityLeg(owned.name, owned.h)
    h = leg.h
    h._cp_on_caller_turn()
    await _lifecycle_event(leg, native_response_created(h, "resp_current"))
    origin = h._cp_response_origins["resp_current"]
    h.turn.audio_forwarded = True
    h._cp_record_response_usage = AsyncMock()
    completion = _lifecycle_done("resp_current", "Стоимость — 3200 рублей.")
    if identity is None:
        completion["response"].pop("id")
    else:
        completion["response"]["id"] = identity
    await h._cp_finish_response(completion)
    await h._cp_await_tail()
    await h._cp_drain_history()

    assert h._cp_active_response_id == "resp_current"
    if identity == "resp_current":
        assert origin.completion_status is CompletionStatusEnum.COMPLETED
        assert h.debt.answered_by is origin
        assert await leg.assistant_lines() == ["Стоимость — 3200 рублей."]
    else:
        assert origin.completion_status is None
        assert h.turn.response_in_flight
        assert h.debt.answered_turn != h._cp_caller_turns
        assert await leg.assistant_lines() == []
        h._cp_spawn_control_tail.assert_not_called()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_the_last_allowed_route_disables_further_routing_on_every_session_push(make_leg, monkeypatch):
    leg = make_leg()
    leg.h.clock = DrivenClock()
    leg.h.transfer_count = LIMITS.MAX_TRANSFERS_PER_CALL - 1
    await leg.route(B_REF)
    await leg.session_updated()
    await leg.h._cp_push_active_config()

    instructions = [u["session"]["instructions"] for u in leg.session_updates()]
    assert instructions
    assert all(text.count(ROUTING_DISABLED_INSTRUCTION) == 1 for text in instructions)
    decision = AsyncMock(return_value=ControlOutcome(action=ControlAction.STAY, target=None, usage=None))
    monkeypatch.setattr(control_plane_module, "decide_route", decision)
    await leg.h._start_control([MessageBuilder.caller_message("Теперь хочу поговорить о цене")])
    assert decision.await_args.args[1] == []


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_route_resolved_after_the_caller_changed_their_mind_is_discarded(make_leg):
    leg = make_leg()

    async def delayed_decision():
        leg.h._cp_on_caller_turn()
        leg.h.state.messages.append(MessageBuilder.caller_message("Не переводите, останемся здесь"))
        return ControlOutcome(action=ControlAction.ROUTE, target=B_REF, usage=None)

    leg.h._control_task = asyncio.create_task(delayed_decision())
    await leg.h._cp_apply_control_tail(True, TurnVerdictEnum.COMPLETE, "Секунду, пожалуйста", None)

    assert leg.active_name == "Координатор"
    assert leg.transfer_count == 0


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_handoff_rearms_idle_and_dead_turn_recovery(make_leg):
    leg = make_leg()
    leg.h._idle_reengaged = True
    leg.h.debt.remedy_attempted = True

    await leg.route(B_REF)

    assert leg.active_name == "Техподдержка"
    assert leg.h._idle_reengaged is False
    assert leg.h.debt.remedy_attempted is False


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_multi_hop_chain(make_leg):
    leg = make_leg()

    await leg.route(B_REF)
    assert leg.active_name == "Техподдержка"

    await leg.route(D_REF)

    assert leg.active_name == "Продажи"
    assert leg.transfer_count == 2


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_transfer_cap_holds_across_a_chain(make_leg):
    leg = make_leg()

    await leg.route(B_REF)
    await leg.route(D_REF)
    await leg.route(B_REF)
    assert leg.transfer_count == LIMITS.MAX_TRANSFERS_PER_CALL
    assert leg.active_name == "Техподдержка"

    await leg.route(D_REF)

    assert leg.transfer_count == LIMITS.MAX_TRANSFERS_PER_CALL
    assert leg.active_name == "Техподдержка"
    assert leg.ended is False


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("confirmation", ["absent", "pending", "superseded"])
async def test_parity_write_ledger_survives_a_handoff(make_leg, confirmation, lifecycle_leg, db_session):
    leg = _wire_reconnect(await lifecycle_leg(make_leg))
    h = leg.h
    h.assistant_config = COORDINATOR
    h._cp_play_reengagement = type(h)._cp_play_reengagement.__get__(h)
    del h._cp_spawn_control_tail
    ledger = leg.dispatcher.ledger
    ledger.reserve(write_key("yclients_book_appointment", {"service_id": 42}, "account-a"), True)
    if confirmation != "absent":
        h._cp_on_accepted_caller_turn()
        await h._cp_commit_caller_turn(
            "Перезвоните завтра в три. А что делать с ошибкой?",
            TurnPlacementEnum.NEW_TURN,
            None,
            False,
        )
        h._cp_callback_request_sequence = 0
        when = datetime(2099, 1, 2, 12, tzinfo=UTC)
        terms = control_plane_module.CallbackTerms(when, False, None, when.isoformat() + "|")
        ask = control_plane_module.CallbackConfirmationAsk(
            h._cp_caller_turns,
            0,
            terms,
            "Ошибка семнадцать",
            {"datetime": "02.01 в 15:00"},
        )
        h._cp_callback_confirmation_ask = ask
        h._cp_create_callback = AsyncMock(side_effect=AssertionError("A read-back is not consent"))
        if confirmation == "superseded":
            h._cp_on_accepted_caller_turn()
            await h._cp_commit_caller_turn("Нет, пока не перезванивайте", TurnPlacementEnum.NEW_TURN, None, False)

    await leg.route(B_REF)

    assert leg.dispatcher.ledger is ledger
    assert leg.dispatcher.ledger.writes == 1
    assert leg.dispatcher.ctx.assistant_config.name == "Техподдержка"
    if confirmation != "absent":
        current = h._cp_callback_confirmation_ask
        assert current.terms is terms and current.request_sequence == ask.request_sequence
        assert current.notes == ask.notes and current.spoken == ask.spoken
        assert h._cp_owes_callback_question() is (confirmation == "pending")
        if confirmation == "pending":
            await leg.session_updated()
            requests_before = len([frame for frame in wire_frames(h.provider_ws) if frame["type"] == "response.create"])
            response_id = "resp_readback_destination_failure"
            await _lifecycle_event(leg, native_response_created(h, response_id))
            done = _lifecycle_done(response_id, "")
            done["response"].update(status="failed", output=[])
            await _lifecycle_event(leg, done)
            await h._cp_await_tail()
            assert not _routing_audio_bytes(leg)
            assert h._cp_callback_confirmation_ask is current
            assert h.debt.answered_turn != h._cp_caller_turns
            assert (
                len([frame for frame in wire_frames(h.provider_ws) if frame["type"] == "response.create"])
                == requests_before + 1
            )
            h._cp_extract_callback_time = AsyncMock(return_value=None)
            response_id = "resp_readback_destination_answer"
            await _lifecycle_event(leg, native_response_created(h, response_id))
            await _lifecycle_event(leg, _lifecycle_audio(response_id))
            done = _lifecycle_done(response_id, "Отключите VPN и перезапустите приложение.")
            done["control"] = {"action": "stay", "target": None, "actions": [], "intent": "question"}
            await _lifecycle_event(leg, done)
            await h._cp_await_tail()
            await h._cp_drain_history()
            assert any(row.content == "Отключите VPN и перезапустите приложение." for row in h.state.messages)
            assert h.debt.answered_turn == h._cp_caller_turns
            delivered = True
        else:
            delivered = await h._cp_ask_owed_callback_confirmation(h._cp_caller_turns)
            assert not delivered
        h._cp_create_callback.assert_not_awaited()
        line = control_plane_module.callback_confirmation_line(ask.spoken, False)
        assert [row.content for row in h.state.messages].count(line) == int(delivered)
        assert bool(_routing_audio_bytes(leg)) is delivered
        if delivered:
            assert h._cp_current_callback_readback().line == line
            assert not await h._cp_ask_owed_callback_confirmation(h._cp_caller_turns)
        await _assert_lifecycle_history(
            leg,
            db_session,
            [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages],
        )


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_refused_route_is_audible_to_the_caller(make_leg):
    leg = make_leg()
    for _ in range(LIMITS.MAX_TRANSFERS_PER_CALL):
        await leg.route(B_REF)
        leg.h._routed_this_utterance = False
    spoken_before = leg.reengagement_lines()

    await leg.route(D_REF)

    assert leg.transfer_count == LIMITS.MAX_TRANSFERS_PER_CALL
    assert len(leg.reengagement_lines()) == len(spoken_before) + 1


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_cross_team_route_is_audible_to_the_caller(make_leg):
    leg = make_leg()
    spoken_before = leg.reengagement_lines()

    await leg.route(C_REF)

    assert leg.active_name == "Координатор"
    assert len(leg.reengagement_lines()) == len(spoken_before) + 1


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_tool_call_authored_before_the_swap_is_never_dispatched(make_leg):
    leg = make_leg()
    leg.stub_tool_execution()
    authored_under = leg.h._cp_tool_generation()

    await leg.route(B_REF)
    await leg.spawn_tool_call(authored_under)
    leg.dispatcher.execute_integration_tool.assert_not_awaited()
    leg.dispatcher.execute_mcp_tool.assert_not_awaited()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_tool_call_authored_after_the_swap_still_runs(make_leg):
    leg = make_leg()
    leg.stub_tool_execution()

    await leg.route(B_REF)
    await leg.spawn_tool_call(leg.h._cp_tool_generation())
    leg.dispatcher.execute_integration_tool.assert_awaited_once()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_tool_prewarm_overlaps_the_playback_supersede(make_leg):
    leg = make_leg()
    order: list[str] = []

    async def _drain() -> None:
        order.append("drain-start")
        await asyncio.sleep(0.02)
        order.append("drain-end")

    async def _prewarm(target_config) -> None:
        order.append("prewarm-start")
        await asyncio.sleep(0.02)
        order.append("prewarm-end")

    leg.h._cp_supersede_playback = _drain
    leg.h._cp_prewarm_tools = _prewarm

    await leg.route(B_REF)

    assert order.index("prewarm-start") < order.index("drain-end")
    assert leg.active_name == "Техподдержка"


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("search_finished", [False, True])
@pytest.mark.parametrize(
    "change",
    [
        "unchanged",
        "announcement",
        "swap",
        "configuration",
        "repeat",
        "socket",
        "generation",
        "store",
        "send_lock_caller",
        "send_lock_socket",
    ],
)
async def test_composed_handoff_reuses_only_current_destination_search(make_leg, monkeypatch, search_finished, change):
    leg = make_leg()
    h = leg.h
    h.realtime = CascadeProvider()
    question = "Двенадцать, не одиннадцать. Сколько за все лицензии?"
    entered, release = asyncio.Event(), asyncio.Event()
    searched = []

    async def search(store, query):
        searched.append((store, query))
        entered.set()
        await release.wait()
        return f"{store}: {query}"

    h._cp_search_with_cost = search
    monkeypatch.setattr(
        "src.services.knowledge.KnowledgeService.get_assistant_vector_store_id",
        AsyncMock(return_value="vs-sales"),
    )

    async def knowledge(dispatcher):
        dispatcher.vector_store_id = "vs-replacement" if change == "store" else "vs-sales"
        return True

    monkeypatch.setattr(type(leg.dispatcher), "check_knowledge", knowledge)

    async def announce(_turn):
        async with asyncio.timeout(1):
            await entered.wait()
        if search_finished:
            release.set()
            await asyncio.sleep(0)
        if change == "announcement":
            h._cp_on_caller_turn()
        return True

    h._cp_prepare_route = announce
    swap = h._cp_swap
    configured = asyncio.Event()

    async def swap_and_correct(*args):
        await swap(*args)
        if change == "swap":
            h._cp_on_caller_turn()
        elif change in {"configuration", "repeat"}:
            h._cp_on_caller_turn()
            h.state.messages.append(
                MessageBuilder.caller_message("Тринадцать лицензий" if change == "configuration" else question)
            )
        elif change == "generation":
            leg.dispatcher.retarget(leg.dispatcher.ctx)
            await leg.dispatcher.check_knowledge()
        elif change == "socket":
            h.provider_ws = AsyncMock(reply=None)
            h.provider_ws.state.name = "OPEN"
        configured.set()

    h._cp_swap = swap_and_correct
    h._cp_on_caller_turn()
    h.state.messages.append(MessageBuilder.caller_message(question))
    prior_socket = h.provider_ws
    if change.startswith("send_lock_"):
        async with h._cp_sending():
            routing = asyncio.create_task(leg.route(D_REF))
            await asyncio.wait_for(configured.wait(), 1)
            await asyncio.sleep(0)
            assert not routing.done()
            assert not leg.reply_driven()
            if change == "send_lock_caller":
                h._cp_on_caller_turn()
                question = "Тринадцать лицензий"
                h.state.messages.append(MessageBuilder.caller_message(question))
            else:
                h.provider_ws = AsyncMock(reply=None)
                h.provider_ws.state.name = "OPEN"
        await asyncio.wait_for(routing, 1)
        if change == "send_lock_socket":
            assert not any(
                provider_event(call.args[0])["type"] == "response.create" for call in prior_socket.send.call_args_list
            )
    else:
        await leg.route(D_REF)
    assert entered.is_set()
    adopted = change in {"unchanged", "store", "send_lock_caller", "send_lock_socket"}
    assert (h._cp_kb_prefetch is not None) is adopted
    if change == "configuration":
        question = "Тринадцать лицензий"
    release.set()
    if change != "announcement":
        await leg.session_updated()
        assert leg.reply_driven() is (change in {"unchanged", "store"})
        assert await h._cp_kb_snippets(question) == f"{h._cp_vector_store_id}: {question}"
        expected = [("vs-sales", "Двенадцать, не одиннадцать. Сколько за все лицензии?")]
        if change != "unchanged":
            expected.append((h._cp_vector_store_id, question))
        assert searched == expected


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("change", ["unchanged", "caller", "generation", "socket"])
async def test_handoff_adopts_only_current_target_preparation(
    make_leg,
    lifecycle_leg,
    db_session,
    monkeypatch,
    change,
    native_vendor_seams,
):
    leg = await _routing_spoken_leg(make_leg, lifecycle_leg)
    h = leg.h
    question = "Мы юридическое лицо. Сколько за восемь лицензий?"
    reply = "За восемь лицензий — 29600 рублей в месяц."
    policy = "До цены уточни тип организации"
    target = SALES.model_copy(update={"raw_system_prompt": policy, "system_prompt": policy})
    backend = SimpleNamespace(search=AsyncMock(return_value=reply))
    monkeypatch.setattr(control_plane_module, "get_knowledge_backend", lambda: backend)
    monkeypatch.setattr(
        control_plane_module,
        "CallService",
        lambda db: SimpleNamespace(load_assistant_config=AsyncMock(return_value=target)),
    )
    monkeypatch.setattr(
        "src.services.knowledge.KnowledgeService.get_assistant_vector_store_id",
        AsyncMock(return_value="vs-sales"),
    )

    async def knowledge(dispatcher):
        dispatcher.vector_store_id = "vs-sales" if dispatcher.ctx.assistant_id == D_ID else None
        return dispatcher.vector_store_id is not None

    monkeypatch.setattr(type(leg.dispatcher), "check_knowledge", knowledge)
    h._cp_on_caller_turn()
    await h._cp_commit_caller_turn(question, TurnPlacementEnum.NEW_TURN, None, False)
    await leg.route(D_REF)
    await leg.session_updated()
    assert leg.active_name == target.name
    assert _routing_audio_bytes(leg) == 0
    native_vendor_seams.reply["speech"] = reply
    native_vendor_seams.prime_prepared_lines(h)
    client = cascade_module.get_generation_client(cascade_module.VOICE_ANSWER_MODEL)
    generate = client.chat.completions.create
    entered, release = asyncio.Event(), asyncio.Event()
    captured = []

    async def gated(**kwargs):
        captured.append(kwargs)
        entered.set()
        await release.wait()
        return await generate(**kwargs)

    client.chat.completions.create = gated
    monkeypatch.setattr(cascade_module, "get_generation_client", lambda model: client)
    task = asyncio.create_task(run_native_turn(h, b"", []))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert question in str(captured[0]["messages"])
        assert policy in captured[0]["messages"][0]["content"]
        if change == "caller":
            h._cp_on_caller_turn()
        elif change == "generation":
            leg.dispatcher.retarget(leg.dispatcher.ctx)
        elif change == "socket":
            h.provider_ws = AsyncMock(reply=None)
            h.provider_ws.state.name = "OPEN"
        release.set()
        await task
        delivered = change == "unchanged"
        spoken = f"С вами {target.name}. {reply}"
        assert any(message.content == spoken for message in h.state.messages) is delivered
        assert (_routing_audio_bytes(leg) > 0) is delivered
        assert native_vendor_seams.synthesized == ([spoken] if delivered else [])
        assert len(native_vendor_seams.requests) == 1
        await _assert_lifecycle_history(
            leg,
            db_session,
            [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages],
        )
        if delivered:
            assert h.debt.answered_turn == h._cp_caller_turns
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("outcome", ["waiting", "failed", "empty"])
async def test_handoff_never_waits_for_or_speaks_unavailable_target_preparation(make_leg, monkeypatch, outcome):
    leg = make_leg()
    h = leg.h
    entered, release = asyncio.Event(), asyncio.Event()

    async def search(*args):
        entered.set()
        if outcome == "failed":
            raise TimeoutError()
        if outcome == "empty":
            return ""
        await release.wait()
        return "Факты специалиста"

    monkeypatch.setattr(control_plane_module, "get_knowledge_backend", lambda: SimpleNamespace(search=search))
    monkeypatch.setattr(
        "src.services.knowledge.KnowledgeService.get_assistant_vector_store_id",
        AsyncMock(return_value="vs-sales"),
    )

    async def knowledge(dispatcher):
        dispatcher.vector_store_id = "vs-sales"
        return True

    monkeypatch.setattr(type(leg.dispatcher), "check_knowledge", knowledge)

    async def prepare(_turn):
        await entered.wait()
        return True

    h._cp_prepare_route = prepare
    h._cp_on_caller_turn()
    h.state.messages.append(MessageBuilder.caller_message("Сколько стоят восемь лицензий?"))
    try:
        async with asyncio.timeout(2):
            await leg.route(D_REF)
        assert leg.active_name == SALES.name
        assert _routing_audio_bytes(leg) == 0
        await leg.session_updated()
        assert leg.reply_driven()
        release.set()
        assert (
            await h._cp_kb_snippets_lookup(h._cp_kb_prefetch.query)
            == {
                "waiting": "Факты специалиста",
                "failed": "Поиск в базе знаний не завершился. Наличие и содержание нужных сведений не проверены",
                "empty": "",
            }[outcome]
        )
    finally:
        release.set()
        if h._cp_kb_prefetch is not None:
            await asyncio.gather(h._cp_kb_prefetch.task, return_exceptions=True)
        h._cp_drop_kb_prefetch()
        await h._cp_drain_costs()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_swap_supersedes_audio_and_never_waits_for_the_grace_drain(monkeypatch, make_leg):
    leg = make_leg()
    calls: list[str] = []
    leg.h._cp_supersede_playback = AsyncMock(side_effect=lambda: calls.append("supersede"))
    leg.spy_on_real_drain(calls)
    leg.h._cp_prewarm_tools = AsyncMock()

    await leg.route(B_REF)

    assert "supersede" in calls
    assert "drain" not in calls


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_caller_turn_arms_the_response_debt(make_leg):
    leg = make_leg()

    leg.h._cp_on_caller_turn()

    assert leg.h.debt.owed_since > 0.0


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_the_greeting_owes_the_caller_on_both_legs(make_leg):
    leg = make_leg()

    leg.h._cp_owe_the_caller()

    assert leg.h.debt.owed_since > 0.0


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_wedged_session_is_reconnected_on_both_legs(make_leg):
    leg = make_leg()
    leg.h.debt.reconnects = 0

    await leg.h._cp_escalate_unresponsive_session()

    assert leg.h._reconnect_requested is True


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize(
    "spent,changed",
    [(False, "socket"), (True, "socket"), (True, "caller"), (True, "assistant"), (True, "playback")],
)
async def test_parity_stale_recovery_cannot_speak_or_end_the_replacement_context(
    make_leg,
    spent,
    changed,
    lifecycle_leg,
):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    initial_history = list(h.state.messages)
    entered = asyncio.Event()
    release = asyncio.Event()
    old_ws = h.provider_ws

    async def close():
        entered.set()
        await release.wait()

    async def synthesize(text):
        await close()
        return SynthesizedSpeech(b"\x02\x00" * 1200, ())

    old_ws.close = AsyncMock(side_effect=close)
    if spent:
        h.debt.reconnects = LIMITS.MAX_CONSECUTIVE_RECONNECTS
        h._cp_synthesize_reengagement = AsyncMock(side_effect=synthesize)
        h._cp_play_reengagement = type(h)._cp_play_reengagement.__get__(h)
    async with asyncio.timeout(2):
        first = asyncio.create_task(h._cp_escalate_unresponsive_session())
        await entered.wait()
        second = asyncio.create_task(h._cp_escalate_unresponsive_session())
        await asyncio.sleep(0)
        fresh = AsyncMock(reply=None)
        if changed == "socket":
            h.provider_ws = fresh
        elif changed == "caller":
            h._cp_caller_turns += 1
        elif changed == "playback":
            h._cp_stop_self_speech()
        else:
            h._cp_tool_generation = Mock(return_value=h._cp_tool_generation() + 1)
        h._reconnect_requested = False
        release.set()
        await asyncio.gather(first, second)

    assert old_ws.close.await_count == int(not spent)
    fresh.close.assert_not_awaited()
    assert not h._reconnect_requested
    assert not h._cp_call_over
    assert _routing_audio_bytes(leg) == 0
    await h._cp_drain_history()
    assert h.state.messages == initial_history


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("spent,competing_at", [(False, None), (True, None), (True, "synthesis"), (True, "playback")])
async def test_parity_a_spent_leg_ends_rather_than_holding_a_silent_caller(
    make_leg,
    spent,
    competing_at,
    lifecycle_leg,
    db_session,
):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    h._cp_play_reengagement = type(h)._cp_play_reengagement.__get__(h)
    pcm = b"\x02\x00" * 1200
    provider_ws = h.provider_ws
    if leg.name == "telephony":
        h.call.call_sid = "test-recovery-room"
        h.telephony_control.terminate_call = AsyncMock(return_value=True)
    h.debt.reconnects = LIMITS.MAX_CONSECUTIVE_RECONNECTS if spent else 0
    h.debt.owe_caller(h.clock.now())
    h.debt.take_remedy()
    h.clock.advance(TIMEOUTS.PROVIDER_QUIET_DEADLINE + 1)
    h.caller_turn.state = CallerTurnState.AWAITING_REPLY
    reached = asyncio.Event()
    release = asyncio.Event()
    send = h._cp_send_audio_chunk

    async def synthesize(text):
        if competing_at == "synthesis":
            reached.set()
            await release.wait()
        return SynthesizedSpeech(pcm, ())

    async def send_audio(chunk, rate, item_id):
        if competing_at == "playback":
            reached.set()
            await release.wait()
        return await send(chunk, rate, item_id)

    h._cp_synthesize_reengagement = AsyncMock(side_effect=synthesize)
    h._cp_send_audio_chunk = send_audio

    async with asyncio.timeout(2):
        await h._cp_tick_caller_turns()
        first = asyncio.create_task(h._cp_tick_response_debt())
        if competing_at:
            await reached.wait()
            second = asyncio.create_task(h._cp_escalate_unresponsive_session())
            await asyncio.sleep(0)
            release.set()
            await asyncio.gather(first, second)
        else:
            await first
        if leg.name == "telephony" and spent:
            await h.tasks.hangup_playback

    assert not h._caller_turn_lock.locked()
    assert h._cp_playback_lock is None or not h._cp_playback_lock.locked()
    assert not any(provider_event(c.args[0])["type"] == "response.create" for c in provider_ws.send.call_args_list)
    assert h._cp_call_over is spent
    assert h._reconnect_requested is not spent
    encoded_size = len(pcm) // 2 if leg.name == "telephony" else len(pcm)
    assert _routing_audio_bytes(leg) == (encoded_size if spent else 0)
    await h._cp_drain_history()
    offset = (
        2000 + int((TIMEOUTS.PROVIDER_QUIET_DEADLINE + 1) * 1000) - AUDIO.OFFSET_REWIND_MS
        if leg.name == "telephony"
        else None
    )
    expected = [(PROVIDER_STALLED_LINE, offset)] if spent else []
    assert [(m.content, m.audio_offset_ms) for m in h.state.messages if m.speaker is SpeakerEnum.ASSISTANT] == expected
    if leg.name == "telephony":
        rows = (
            await db_session.execute(
                select(Message.content, Message.audio_offset_ms).where(
                    Message.call_id == h.call.id,
                    Message.speaker == SpeakerEnum.ASSISTANT,
                )
            )
        ).all()
        assert [tuple(row) for row in rows] == expected
    else:
        spoken = [
            c.args[0]["text"]
            for c in h.send_to_browser.call_args_list
            if c.args[0].get("type") == "transcript" and c.args[0].get("speaker") == "assistant"
        ]
        assert spoken[-1:] == ([PROVIDER_STALLED_LINE] if spent else [])
    assert h._cp_synthesize_reengagement.await_count == int(spent)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_real_provider_audio_settles_the_debt_on_both_legs(make_leg):
    leg = make_leg()
    leg.h._cp_owe_the_caller()
    assert leg.h.debt.owed

    await leg.provider_audio_reaches_caller()
    await leg.h._cp_tick_response_debt()

    assert not leg.h.debt.owed


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_the_real_silence_loop_drives_the_debt_on_both_legs(make_leg, monkeypatch):
    leg = make_leg()
    fast = replace(
        control_plane_module.TIMEOUTS,
        PROVIDER_QUIET_DEADLINE=0.0,
        SILENCE_CHECK_INTERVAL=0.01,
    )
    monkeypatch.setattr(control_plane_module, "TIMEOUTS", fast)
    monkeypatch.setattr("src.handlers.call.TIMEOUTS", fast)
    monkeypatch.setattr("src.handlers.web_call.TIMEOUTS", fast)
    leg.h.turn.audio_forwarded = False
    leg.h._cp_on_caller_turn()

    loop = asyncio.create_task(leg.h._silence_monitor_loop())
    await asyncio.sleep(0.08)
    leg.h.state.finalized = True
    loop.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await loop

    assert leg.h.debt.remedy_attempted is True


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_unheard_opening_reaches_bounded_recovery_on_both_legs(make_leg, monkeypatch):
    leg = make_leg()
    fast = replace(
        control_plane_module.TIMEOUTS,
        PROVIDER_QUIET_DEADLINE=0.0,
        SILENCE_CHECK_INTERVAL=0.01,
    )
    monkeypatch.setattr(control_plane_module, "TIMEOUTS", fast)
    monkeypatch.setattr("src.handlers.call.TIMEOUTS", fast)
    monkeypatch.setattr("src.handlers.web_call.TIMEOUTS", fast)
    leg.h.turn.audio_forwarded = False
    leg.h.state.waiting_for_initial_greeting = True
    leg.h._cp_owe_the_caller()

    loop = asyncio.create_task(leg.h._silence_monitor_loop())
    await asyncio.sleep(0.08)
    leg.h.state.finalized = True
    loop.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await loop

    assert leg.h.state.waiting_for_initial_greeting
    assert leg.h._reconnect_requested
    assert any(frame["type"] == "response.create" for frame in wire_frames(leg.h.provider_ws))


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_swap_drops_the_outgoing_assistants_tail_on_both_legs(make_leg):
    leg = make_leg()
    leg.h.turn.account_audio_out("outgoing-item", base64.b64encode(bytes(480)).decode())
    leg.h._cp_prewarm_tools = AsyncMock()

    await leg.h._cp_supersede_playback()

    assert leg.h.turn.is_audio_dropped("outgoing-item") is True


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_handoff_reconfigures_the_session_for_the_specialist(make_leg):
    leg = make_leg()

    await leg.route(B_REF)

    pushed = orjson.dumps(leg.session_updates()).decode()
    assert leg.session_updates()
    assert SPECIALIST.name in pushed


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_handoff_drops_the_previous_assistants_kb_evidence(make_leg, monkeypatch):
    leg = make_leg()
    query = "Сколько стоит стрижка?"
    backend = SimpleNamespace(search=AsyncMock(return_value="Стрижка — 1500 ₽"))
    monkeypatch.setattr(control_plane_module, "get_knowledge_backend", lambda: backend)
    monkeypatch.setattr(control_plane_module.CostService, "record_chat_completion", AsyncMock())
    leg.dispatcher.vector_store_id = "vs-coordinator"
    leg.h._cp_launch_kb_prefetch(query)
    assert leg.h._cp_kb_prefetch.query == query
    assert leg.h._cp_kb_prefetch.origin.caller_turn == leg.h._cp_caller_turns
    assert await leg.h._cp_kb_snippets_lookup(query) == "Стрижка — 1500 ₽"

    await leg.route(B_REF)

    assert leg.h._cp_kb_prefetch is None
    assert leg.h._cp_vector_store_id is None
    assert await leg.h._cp_kb_snippets_lookup(query) == ""
    backend.search.assert_awaited_once_with("vs-coordinator", query)
    await leg.h._cp_drain_costs()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("early_ack", [False, True], ids=["after-swap", "during-swap"])
async def test_handoff_keeps_the_question_pending_and_prepares_the_specialists_knowledge(
    make_leg,
    early_ack,
    lifecycle_leg,
    db_session,
    monkeypatch,
    native_vendor_seams,
):
    leg = await _routing_spoken_leg(make_leg, lifecycle_leg)
    h = leg.h
    h._cp_prewarm_tools = AsyncMock()
    question = "Нужно девять лицензий. Сколько за одну и за все?"
    reply = "Одна лицензия — 3700 рублей, за девять — 33300 рублей в месяц."
    backend = SimpleNamespace(search=AsyncMock(return_value=reply))
    monkeypatch.setattr(control_plane_module, "get_knowledge_backend", lambda: backend)
    monkeypatch.setattr(
        "src.services.knowledge.KnowledgeService.get_assistant_vector_store_id",
        AsyncMock(return_value="vs-sales"),
    )

    async def knowledge(dispatcher):
        dispatcher.vector_store_id = "vs-sales" if dispatcher.ctx.assistant_id == D_ID else None
        return dispatcher.vector_store_id is not None

    monkeypatch.setattr(type(leg.dispatcher), "check_knowledge", knowledge)
    push = h._cp_push_active_config

    async def push_with_ack():
        await push()
        if early_ack:
            await leg.session_updated()

    h._cp_push_active_config = push_with_ack
    h._cp_on_caller_turn()
    await h._cp_commit_caller_turn(question, TurnPlacementEnum.NEW_TURN, None, False)
    await leg.route(D_REF)
    await h._cp_drain_history()
    assert leg.active_name == SALES.name
    assert h.debt.answered_turn != h._cp_caller_turns
    assert h._cp_pending_caller_text() == question
    assert _routing_audio_bytes(leg) == 0
    expected = [(MessageKindEnum.SPEECH, question)]
    if leg.name == "telephony":
        expected.append((MessageKindEnum.HANDOFF, SALES.name))
    assert [(m.kind, m.content) for m in h.state.messages] == expected
    assert leg.reply_driven()
    await leg.session_updated()
    await leg.session_updated()
    assert (
        sum(provider_event(call.args[0])["type"] == "response.create" for call in h.provider_ws.send.call_args_list)
        == 1
    )
    await h._cp_kb_prefetch.task
    backend.search.assert_awaited_once_with("vs-sales", question)
    assert h._cp_pending_caller_text() == question
    assert leg.reply_driven()
    spoken = f"С вами {SALES.name}. {reply}"
    native_vendor_seams.reply["speech"] = reply
    native_vendor_seams.prime_prepared_lines(h)
    await run_native_turn(h, b"", [])
    assert len(native_vendor_seams.requests) == 1
    assert native_vendor_seams.synthesized == [spoken]
    assert [(m.kind, m.content) for m in h.state.messages] == [*expected, (MessageKindEnum.SPEECH, spoken)]
    assert h._cp_pending_caller_text() is None
    assert h.debt.answered_turn == h._cp_caller_turns
    await _assert_lifecycle_history(
        leg,
        db_session,
        [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages],
    )


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize(
    "arrival", ["old-done-first", "new-audio-first", "new-held-first", "new-done-first", "new-held-done-first"]
)
@pytest.mark.parametrize("streamed", [False, True], ids=["completion-text", "streamed-text"])
async def test_parity_interrupted_history_survives_late_completion(
    make_leg,
    arrival,
    streamed,
    lifecycle_leg,
    db_session,
):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    old_text = "Стоимость услуги — четыре тысячи рублей."
    new_text = "Адрес — Лесная улица, дом пять."
    citations = [{"file_id": "file-price", "filename": "Цены"}]
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_old_1"}})
    if streamed:
        await _lifecycle_event(
            leg,
            {"type": "response.output_text.delta", "response_id": "resp_old_1", "delta": old_text},
        )
    await _lifecycle_event(leg, _lifecycle_audio("resp_old_1"))
    assert h.turn.audio_forwarded
    h.clock.advance(0.4)
    await leg.h._cp_leg_speech_started()
    assert h.turn.was_interrupted()
    await leg.h._cp_leg_speech_stopped()
    h._cp_on_caller_turn()
    h.clock.advance(3)
    pending = asyncio.get_running_loop().create_future()
    h._control_task = pending
    new_offset = None
    if arrival != "old-done-first":
        await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_new_2"}})
        if arrival in ("new-held-first", "new-held-done-first"):
            h.turn.patience_deadline = h.clock.now() + 1
        await _lifecycle_event(
            leg,
            {"type": "response.output_text.delta", "response_id": "resp_new_2", "delta": new_text},
        )
        await _lifecycle_event(leg, _lifecycle_audio("resp_new_2"))
        if arrival in ("new-held-first", "new-held-done-first"):
            assert h.turn.held_deltas and not h.turn.audio_forwarded
        else:
            assert h.turn.audio_forwarded
        new_offset = h.state.response_start_offset_ms
        if arrival in ("new-done-first", "new-held-done-first"):
            await _lifecycle_event(leg, _lifecycle_done("resp_new_2", new_text))
            h._cp_spawn_control_tail.reset_mock()
            if arrival == "new-held-done-first":
                assert h.turn.held_commit.text == new_text
                assert h.turn.held_commit.citations == citations
    before = (
        {**vars(h.turn), "held_deltas": tuple(h.turn.held_deltas)},
        h.caller_turn.state,
        h.state.response_start_offset_ms,
    )
    old_done = _lifecycle_done("resp_old_1", old_text + (" Эту часть ещё не слышали." if streamed else ""))
    old_done["response"]["output"].append(
        {
            "type": "function_call",
            "call_id": "call_old_write",
            "name": BOOK,
            "arguments": "{}",
        }
    )
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_old_1"}})
    await _lifecycle_event(
        leg,
        {"type": "response.output_text.delta", "response_id": "resp_old_1", "delta": "Не слышали"},
    )
    await _lifecycle_event(leg, _lifecycle_audio("resp_old_1"))
    await _lifecycle_event(leg, old_done)
    await _lifecycle_event(leg, old_done)
    assert (
        {**vars(h.turn), "held_deltas": tuple(h.turn.held_deltas)},
        h.caller_turn.state,
        h.state.response_start_offset_ms,
    ) == before
    assert h._control_task is pending and not pending.done()
    h._cp_spawn_control_tail.assert_not_called()
    h._cp_spawn_tool_call.assert_not_awaited()
    expected = [("", 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None, citations)]
    if arrival == "new-done-first":
        expected.append((new_text, None if new_offset is None else new_offset - AUDIO.OFFSET_REWIND_MS, citations))
    assert h.state.messages[0].interrupted
    await _assert_lifecycle_history(leg, db_session, expected)
    pending.cancel()
    h._control_task = None


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("arrival", ["retired-done-first", "admitted-done-first"])
async def test_parity_retired_native_start_cannot_displace_its_replacement(
    make_leg,
    arrival,
    lifecycle_leg,
    db_session,
):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    h._cp_record_response_usage = AsyncMock()
    retired_id = "resp_retired_A"
    active_id = "resp_admitted_B"
    answer = "Стоимость — 3200 рублей."
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": retired_id}})
    h._cp_retire_response()
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": active_id}})
    await _lifecycle_event(leg, {"type": "response.output_text.delta", "response_id": active_id, "delta": answer})
    await _lifecycle_event(leg, _lifecycle_audio(active_id))
    audible = _routing_audio_bytes(leg)
    before = (
        {**vars(h.turn), "held_deltas": tuple(h.turn.held_deltas)},
        h.caller_turn.state,
        h.state.response_start_offset_ms,
    )
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": retired_id}})
    await _lifecycle_event(leg, _lifecycle_audio(retired_id))
    assert (
        {**vars(h.turn), "held_deltas": tuple(h.turn.held_deltas)},
        h.caller_turn.state,
        h.state.response_start_offset_ms,
    ) == before
    active_done = _lifecycle_done(active_id, answer)
    active_done["response"]["output"][0]["content"][0].pop("annotations")
    retired_done = _lifecycle_done(retired_id, "")
    retired_done["response"]["status"] = "failed"
    retired_done["response"]["output"] = []
    order = (retired_done, active_done) if arrival == "retired-done-first" else (active_done, retired_done)
    for done in order:
        await _lifecycle_event(leg, done)
    await _lifecycle_event(leg, retired_done)
    await h._cp_await_tail()
    await h.tool_runner.drain()

    assert _routing_audio_bytes(leg) == audible > 0
    await _assert_lifecycle_history(
        leg,
        db_session,
        [(answer, 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None, None)],
    )
    assert h.debt.answered_turn == h._cp_caller_turns
    assert h.debt.answered_by is h._cp_response_origins[active_id]
    assert not h._reconnect_requested
    h._cp_spawn_tool_call.assert_not_awaited()
    h._cp_spawn_control_tail.assert_called_once_with(True, TurnVerdictEnum.COMPLETE, answer)
    completions = [call.args[0] for call in h._cp_record_response_usage.await_args_list]
    assert [completion.response_id for completion in completions] == [done["response"]["id"] for done in order]
    assert all(
        completion.usage == done["response"]["usage"] for completion, done in zip(completions, order, strict=True)
    )


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("arrival", ["before-next-start", "next-already-audible"])
@pytest.mark.parametrize("status", ["failed", "cancelled"])
async def test_a_retired_native_completion_preserves_the_next_answer_and_canonical_context(
    make_leg,
    arrival,
    status,
    lifecycle_leg,
    db_session,
    monkeypatch,
):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    old_prefix = "Уточняю ваш вопрос."
    new_prefix = "Проверяю актуальную стоимость."
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_retired_A"}})
    await _lifecycle_event(
        leg,
        {"type": "response.output_text.delta", "response_id": "resp_retired_A", "delta": old_prefix},
    )
    await _lifecycle_event(leg, _lifecycle_audio("resp_retired_A"))
    await leg.h._cp_leg_speech_started()
    await leg.h._cp_leg_speech_stopped()
    h.clock.advance(3)
    if arrival == "next-already-audible":
        await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_active_B"}})
        await _lifecycle_event(
            leg,
            {"type": "response.output_text.delta", "response_id": "resp_active_B", "delta": new_prefix},
        )
        await _lifecycle_event(leg, _lifecycle_audio("resp_active_B"))
        assert h.turn.audio_forwarded
    before = _routing_audio_bytes(leg)
    late = _lifecycle_done("resp_retired_A", old_prefix)
    late["response"]["status"] = status
    late["response"]["output"][0]["content"][0].pop("annotations")
    await _lifecycle_event(leg, late)
    if arrival == "before-next-start":
        await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_active_B"}})
    answer = new_prefix + " Стоимость — 3200 рублей."
    await _lifecycle_event(
        leg,
        {
            "type": "response.output_text.delta",
            "response_id": "resp_active_B",
            "delta": answer if arrival == "before-next-start" else " Стоимость — 3200 рублей.",
        },
    )
    await _lifecycle_event(leg, _lifecycle_audio("resp_active_B"))
    done = _lifecycle_done("resp_active_B", answer)
    done["response"]["output"][0]["content"][0].pop("annotations")
    await _lifecycle_event(leg, done)
    assert _routing_audio_bytes(leg) > before
    expected = [("", 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None, None)]
    expected.append((answer, 5000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None, None))
    await _assert_lifecycle_history(leg, db_session, expected)
    await h._cp_tick_response_debt()
    assert not h._reconnect_requested
    replacement = _Tape([])
    monkeypatch.setattr(CascadeProvider, "open_session", AsyncMock(return_value=replacement))
    await h._cp_reconnect_session()
    assert h.provider_ws is replacement
    restored = "\n".join(_canonical_content(h))
    assert "4500" not in restored and "tool_result" not in restored
    for text, _, _ in expected:
        if text:
            assert restored.count(text) == 1
    await _lifecycle_event(leg, late)
    assert not h._reconnect_requested


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_retired_native_read_cannot_dispatch_under_the_replacement_catalog(
    make_leg,
    lifecycle_leg,
    db_session,
):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    tool_owner = h if leg.name == "web" else h.tools_executor
    tool_owner.tools = ToolClassification(frozenset({"lookup_old"}), frozenset(), frozenset())
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_old_catalog"}})
    h._cp_retire_response()
    tool_owner.tools = NO_TOOLS
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_new_catalog"}})
    assert h._cp_response_origins["resp_old_catalog"].tools.names == frozenset({"lookup_old"})
    assert h._cp_response_origins["resp_new_catalog"].tools is NO_TOOLS
    done = _lifecycle_done("resp_old_catalog", "")
    done["response"]["output"] = [
        {"type": "function_call", "name": "lookup_old", "call_id": "call_old_catalog", "arguments": "{}"}
    ]
    await _lifecycle_event(leg, done)

    answer = "Помогу с техническим вопросом."
    await _lifecycle_event(
        leg,
        {"type": "response.output_text.delta", "response_id": "resp_new_catalog", "delta": answer},
    )
    await _lifecycle_event(leg, _lifecycle_audio("resp_new_catalog"))
    done = _lifecycle_done("resp_new_catalog", answer)
    done["response"]["output"][0]["content"][0].pop("annotations")
    await _lifecycle_event(leg, done)

    assert _routing_audio_bytes(leg) > 0
    await _assert_lifecycle_history(
        leg,
        db_session,
        [(answer, 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None, None)],
    )
    h._cp_spawn_tool_call.assert_not_awaited()
    assert not h._reconnect_requested


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_anonymous_completion_cannot_amend_interrupted_history(
    make_leg,
    lifecycle_leg,
    db_session,
):
    leg = await lifecycle_leg(make_leg)
    response_id = "resp_interrupted_1"
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
    await _lifecycle_event(leg, _lifecycle_audio(response_id))
    await leg.h._cp_leg_speech_started()
    done = _lifecycle_done(None, "Сейчас расскажу.")
    await _lifecycle_event(leg, done)
    await _lifecycle_event(leg, done)
    assert leg.h._cp_response_origins[response_id].completion_status is None
    await _assert_lifecycle_history(
        leg,
        db_session,
        [
            (
                "",
                2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None,
                None,
            )
        ],
    )
    leg.h._cp_spawn_control_tail.assert_not_called()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("delivery", ["unheard", "patience", "suppressed"])
async def test_parity_interrupted_unheard_content_never_enters_history(
    make_leg,
    delivery,
    lifecycle_leg,
    db_session,
):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_unheard_1"}})
    await _lifecycle_event(
        leg,
        {"type": "response.output_text.delta", "response_id": "resp_unheard_1", "delta": "Полная неслышанная реплика."},
    )
    if delivery == "patience":
        h.turn.on_caller_transcript("я хотел бы")
        assert h.turn.patience_active()
    elif delivery == "suppressed":
        h.turn.suppress_audio()
    if delivery != "unheard":
        await _lifecycle_event(leg, _lifecycle_audio("resp_unheard_1"))
    assert not h.turn.audio_forwarded
    if delivery == "patience":
        assert h.turn.held_deltas
    await leg.h._cp_leg_speech_started()
    await _lifecycle_event(leg, _lifecycle_done("resp_unheard_1", "Полная неслышанная реплика."))
    assert any(
        event.get("type") == "conversation.item.truncate"
        and event.get("item_id") == "item_resp_unheard_1"
        and event.get("audio_end_ms") == 0
        for event in wire_frames(h.provider_ws)
    )
    await _assert_lifecycle_history(leg, db_session, [])
    assert not h.turn.held_commit
    h._cp_spawn_control_tail.assert_not_called()
    h._cp_spawn_tool_call.assert_not_awaited()
    before = wire_frames(h.provider_ws)
    await _lifecycle_event(leg, _lifecycle_done("resp_unknown", "Чужая реплика"))
    assert wire_frames(h.provider_ws) == before


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_cancelled_unheard_history_cleanup_still_records_received_usage(
    make_leg,
    lifecycle_leg,
    db_session,
):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    response_id = "resp_unheard_cancelled_cleanup"
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
    await leg.h._cp_leg_speech_started()

    async def send(raw):
        if provider_event(raw).get("type") == "conversation.item.truncate":
            raise asyncio.CancelledError

    h.provider_ws.send.side_effect = send
    with pytest.raises(asyncio.CancelledError):
        await _lifecycle_event(leg, _lifecycle_done(response_id, "Неслышанная цена"))

    await _assert_lifecycle_history(leg, db_session, [])


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("delivery", ["stale", "suppressed", "ending", "current"])
async def test_parity_only_current_pcm_is_resampled_and_delivered(make_leg, delivery, monkeypatch):
    leg = make_leg()
    h = leg.h
    h.realtime = CascadeProvider()
    h._cp_spawn_control_tail = Mock()
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_meter_1"}})
    if delivery == "stale":
        h._cp_on_caller_speech()
    elif delivery == "suppressed":
        h.turn.suppress_audio()
    elif delivery == "ending":
        if leg.name == "telephony":
            h.hangup_state.requested = True
        else:
            h.state.finalized = True
    if leg.name == "telephony":
        downsampler = h._assistant_downsampler()
        resample = Mock(wraps=downsampler.push)
        monkeypatch.setattr(downsampler, "push", resample)
    else:
        resample = Mock(wraps=call_module.resample_pcm16)
        monkeypatch.setattr(call_module, "resample_pcm16", resample)
    await _lifecycle_event(leg, _lifecycle_audio("resp_meter_1"))
    if delivery == "current":
        assert h.turn.audio_forwarded
        if leg.name == "telephony":
            resample.assert_called_once()
            h.telephony.send_audio.assert_awaited_once()
        else:
            assert sum(c.args[0].get("type") == "audio" for c in h.send_to_browser.call_args_list) == 1
    else:
        assert not h.turn.audio_forwarded
        resample.assert_not_called()
        if leg.name == "telephony":
            h.telephony.send_audio.assert_not_awaited()
        else:
            assert not any(c.args[0].get("type") == "audio" for c in h.send_to_browser.call_args_list)
    if leg.name == "web":
        await h._handle_provider_message(_lifecycle_audio("resp_meter_1"))
    done = _lifecycle_done("resp_meter_1", "")
    await _lifecycle_event(leg, done)
    await _lifecycle_event(leg, done)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_unidentified_late_events_cannot_mutate_a_replacement(
    make_leg,
    lifecycle_leg,
    db_session,
):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_old_1"}})
    await _lifecycle_event(leg, _lifecycle_audio("resp_old_1"))
    await leg.h._cp_leg_speech_started()
    await leg.h._cp_leg_speech_stopped()
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_new_2"}})
    h.turn.patience_deadline = h.clock.now() + 1
    await _lifecycle_event(leg, _lifecycle_audio("resp_new_2"))
    before = ({**vars(h.turn), "held_deltas": tuple(h.turn.held_deltas)}, h.caller_turn.state)
    await _lifecycle_event(leg, {"type": "response.output_text.delta", "delta": "Неизвестная реплика."})
    await _lifecycle_event(leg, _lifecycle_audio(None))
    await _lifecycle_event(leg, _lifecycle_done(None, "Неизвестная реплика."))
    assert ({**vars(h.turn), "held_deltas": tuple(h.turn.held_deltas)}, h.caller_turn.state) == before
    await _assert_lifecycle_history(
        leg, db_session, [("", 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None, None)]
    )
    h._cp_spawn_control_tail.assert_not_called()
    h._cp_spawn_tool_call.assert_not_awaited()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("held", [False, True], ids=["streamed", "completed-held"])
@pytest.mark.parametrize("interrupt", [False, True], ids=["playback-drained", "playback-interrupted"])
async def test_parity_completed_playback_history_is_amended_once(
    make_leg,
    held,
    interrupt,
    lifecycle_leg,
    db_session,
):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    text = "Стоимость услуги — четыре тысячи рублей."
    response_id = "resp_completed_1"
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
    h.turn.patience_deadline = h.clock.now() + 1 if held else None
    await _lifecycle_event(leg, _lifecycle_audio(response_id))
    done = _lifecycle_done(response_id, text)
    await _lifecycle_event(leg, done)
    if held:
        await _assert_lifecycle_history(leg, db_session, [])
        assert h.turn.held_commit.text == text
        h.clock.advance(1)
        h.turn.patience_deadline = None
        await h._cp_release_patience_now()
    assert h.turn.still_reaching_the_caller()
    origin = h._cp_response_origins[response_id]
    offset = origin.history.audio_offset_ms
    citations = origin.history.citations
    assert offset == ((3000 if held else 2000) - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None)
    h.clock.advance(0.25 if interrupt else 3)
    if leg.name == "telephony":
        h.state.latest_media_timestamp += 250 if interrupt else 3000
    await leg.h._cp_leg_speech_started()
    expected = [("" if interrupt else text, offset, citations)]
    assert h.state.messages[0].interrupted is interrupt
    await _assert_lifecycle_history(leg, db_session, expected)
    if interrupt:
        wire = [provider_event(c.args[0]) for c in h.provider_ws.send.call_args_list]
        cuts = [event for event in wire if event.get("type") == "conversation.item.truncate"]
        assert cuts[-1]["item_id"] == f"item_{response_id}"
        assert cuts[-1]["audio_end_ms"] == 250
    before = (len(h.provider_ws.send.call_args_list), origin.history_sequence)
    await _lifecycle_event(leg, done)
    await h._cp_amend_interrupted_history(origin if interrupt else None)
    await _assert_lifecycle_history(leg, db_session, expected)
    assert (len(h.provider_ws.send.call_args_list), origin.history_sequence) == before


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_interrupted_history_amends_its_sequence_after_a_newer_reply(
    make_leg,
    lifecycle_leg,
    db_session,
    monkeypatch,
):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    old_text = "Стоимость услуги — четыре тысячи рублей."
    new_text = "Адрес — Лесная улица, дом пять."
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_old_1"}})
    await _lifecycle_event(leg, _lifecycle_audio("resp_old_1"))
    await _lifecycle_event(leg, _lifecycle_done("resp_old_1", old_text))
    old = h._cp_response_origins["resp_old_1"]
    offset, citations = old.history.audio_offset_ms, old.history.citations
    entered, release = asyncio.Event(), asyncio.Event()
    reserve = h._cp_reserve_audio_history

    async def blocked(write):
        entered.set()
        await release.wait()
        await write

    def reserve_history(message, origin):
        write = reserve(message, origin)
        return blocked(write) if origin is old else write

    monkeypatch.setattr(h, "_cp_reserve_audio_history", reserve_history)
    try:
        onset = asyncio.create_task(leg.h._cp_leg_speech_started())
        await entered.wait()
        assert old.retired
        await leg.h._cp_leg_speech_stopped()
        await h._cp_commit_caller_turn("А где вы?", TurnPlacementEnum.NEW_TURN, None, False)
        await h._cp_commit_caller_turn("А где вы находитесь?", TurnPlacementEnum.OPEN_TURN, None, False)
        h.clock.advance(2)
        await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_new_2"}})
        await _lifecycle_event(leg, _lifecycle_audio("resp_new_2"))
        await _lifecycle_event(leg, _lifecycle_done("resp_new_2", new_text))
        new = h._cp_response_origins["resp_new_2"]
        assert new.history_sequence == 2
    finally:
        release.set()
    await onset
    await _assert_lifecycle_history(
        leg,
        db_session,
        [
            ("", offset, citations),
            ("А где вы находитесь?", h.state.messages[1].audio_offset_ms, None),
            (new_text, new.history.audio_offset_ms, new.history.citations),
        ],
    )
    assert old.history_sequence == 0
    assert new.history_sequence == 2
    if leg.name == "web":
        frames = [c.args[0] for c in h.send_to_browser.call_args_list if c.args[0].get("type") == "transcript"]
        assert [frame["sequence"] for frame in frames] == [0, 1, 1, 2, 0]
        assert frames[-1]["replaces_open_turn"] is True
    else:
        frames = [
            c.args[1].message
            for c in call_module.publish_workspace_event.call_args_list
            if hasattr(c.args[1], "message")
        ]
        assert [frame.sequence for frame in frames] == [0, 1, 1, 2, 0]
        assert frames[-1].replaces_open_turn is True


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_interruption_while_releasing_completed_audio_commits_only_once(
    make_leg,
    lifecycle_leg,
    db_session,
):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    text = "Стоимость услуги — четыре тысячи рублей."
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_held_1"}})
    h.turn.patience_deadline = h.clock.now() + 1
    await _lifecycle_event(leg, _lifecycle_audio("resp_held_1"))
    await _lifecycle_event(leg, _lifecycle_audio("resp_held_1"))
    done = _lifecycle_done("resp_held_1", text)
    await _lifecycle_event(leg, done)
    await _assert_lifecycle_history(leg, db_session, [])
    sent = 0

    async def interrupt_delivery(*args):
        nonlocal sent
        if leg.name == "web" and args[0].get("type") != "audio":
            return None
        sent += 1
        await leg.h._cp_leg_speech_started()
        await leg.h._cp_leg_speech_stopped()
        h.clock.advance(4)
        await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_new_2"}})
        h.turn.patience_deadline = h.clock.now() + 1
        return True

    if leg.name == "web":
        h.send_to_browser.side_effect = interrupt_delivery
    else:
        h.telephony.send_audio.side_effect = interrupt_delivery
    h.turn.patience_deadline = None
    await h._cp_release_patience_now()
    assert sent == 1
    assert h._cp_active_response_id == "resp_new_2"
    assert h.turn.patience_active() and h.turn.response_in_flight
    assert not h.turn.audio_forwarded
    await _lifecycle_event(leg, done)
    await h._cp_amend_interrupted_history(h._cp_response_origins["resp_held_1"])
    await _assert_lifecycle_history(
        leg,
        db_session,
        [
            (
                "",
                2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None,
                [{"file_id": "file-price", "filename": "Цены"}],
            )
        ],
    )


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_native_send_finishing_after_retirement_preserves_only_its_history(
    make_leg,
    lifecycle_leg,
    db_session,
    subtests,
):
    async def check(boundary, accepted, completion_order):
        leg = await lifecycle_leg(make_leg)
        h = leg.h
        old_id = f"resp_sending_{boundary}_{accepted}_{completion_order}"
        await _lifecycle_event(leg, {"type": "response.created", "response": {"id": old_id}})
        entered, resume = asyncio.Event(), asyncio.Event()
        attempts = 0

        async def deliver(*args):
            nonlocal attempts
            if leg.name == "web" and args[0].get("type") != "audio":
                return True
            attempts += 1
            if attempts == 1:
                entered.set()
                await resume.wait()
                return accepted
            return True

        if leg.name == "web":
            h.send_to_browser.side_effect = deliver
        else:
            h.telephony.send_audio.side_effect = deliver
        audio = asyncio.create_task(_lifecycle_event(leg, _lifecycle_audio(old_id)))
        try:
            async with asyncio.timeout(5):
                await entered.wait()
                if boundary == "caller":
                    await leg.h._cp_leg_speech_started()
                    await leg.h._cp_leg_speech_stopped()
                else:
                    dispatcher = h._cp_tool_dispatcher
                    dispatcher.retarget(replace(dispatcher.ctx, assistant_config=SPECIALIST, assistant_id=B_ID))
                    h.assistant_config = SPECIALIST
                    h._cp_settled_tool_generation = h._cp_tool_generation()
                h.clock.advance(4)
                await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_after_send"}})
                old_done = _lifecycle_done(old_id, "Непрослушанная стоимость — 4500 рублей.")
                if completion_order == "send-pending":
                    await _lifecycle_event(leg, old_done)
                resume.set()
                await audio
                assert not h.turn.audio_forwarded
                assert h.turn.response_in_flight
                if completion_order == "old-first":
                    await _lifecycle_event(leg, old_done)
                text = "Наш адрес — Лесная улица, дом пять."
                await _lifecycle_event(leg, _lifecycle_audio("resp_after_send"))
                await _lifecycle_event(leg, _lifecycle_done("resp_after_send", text))
                if completion_order == "new-first":
                    await _lifecycle_event(leg, old_done)
                assert not any(
                    event.get("type") == "conversation.item.truncate"
                    and event.get("item_id") == f"item_{old_id}"
                    and event.get("audio_end_ms") == 0
                    for event in wire_frames(h.provider_ws)
                )
        finally:
            resume.set()
            await audio
            await h._cp_drain_history()
        fresh = h._cp_response_origins["resp_after_send"]
        expected = []
        if accepted:
            expected.append(
                (
                    "",
                    2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None,
                    None if completion_order == "send-pending" else [{"file_id": "file-price", "filename": "Цены"}],
                )
            )
        expected.append((text, fresh.history.audio_offset_ms, fresh.history.citations))
        await _assert_lifecycle_history(leg, db_session, expected)
        assert fresh.history_sequence == int(accepted)
        assert "4500" not in h._build_conversation_transcript()

    for boundary in ("caller", "generation"):
        for accepted in (False, True):
            for completion_order in ("old-first", "new-first", "send-pending"):
                with subtests.test(boundary=boundary, accepted=accepted, completion_order=completion_order):
                    await check(boundary, accepted, completion_order)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_held_release_settles_history_after_transport(
    make_leg,
    lifecycle_leg,
    db_session,
    subtests,
):
    async def check(completion, fail_at):
        leg = await lifecycle_leg(make_leg)
        h = leg.h
        response_id = f"resp_release_{completion}_{fail_at}"
        text = "Стоимость услуги — 4500 рублей."
        await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
        h.turn.patience_deadline = h.clock.now() + 1
        for _ in range(2):
            await _lifecycle_event(leg, _lifecycle_audio(response_id))
        done = _lifecycle_done(response_id, text)
        if completion == "before":
            await _lifecycle_event(leg, done)
        entered, resume = asyncio.Event(), asyncio.Event()
        attempts = 0
        sent = []

        async def deliver(*args):
            nonlocal attempts
            if leg.name == "web" and args[0].get("type") != "audio":
                return True
            attempts += 1
            if attempts == (2 if completion == "second" else 1):
                entered.set()
                await resume.wait()
            if attempts == fail_at:
                return False
            sent.append(args[0]["audio"] if leg.name == "web" else args[1])
            return True

        if leg.name == "web":
            h.send_to_browser.side_effect = deliver
        else:
            h.telephony.send_audio.side_effect = deliver
        h.turn.patience_deadline = None
        playback = asyncio.create_task(h._cp_release_patience_now())
        try:
            async with asyncio.timeout(5):
                await entered.wait()
                if completion in ("first", "second"):
                    await _lifecycle_event(leg, done)
                assert text not in [m.content for m in h.state.messages]
                assert h.debt.answered_turn != h._cp_caller_turns
                resume.set()
                assert await playback is (fail_at == 0)
                if completion == "after":
                    await _lifecycle_event(leg, done)
        finally:
            resume.set()
            await playback
            await h._cp_drain_history()
        assert len(sent) == (2 if fail_at == 0 else fail_at - 1)
        assert (h.debt.answered_turn == h._cp_caller_turns) is (fail_at == 0)
        expected = []
        if sent:
            offset = 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None
            citations = None if completion == "after" and fail_at else [{"file_id": "file-price", "filename": "Цены"}]
            expected = [("" if fail_at else text, offset, citations)]
        await _assert_lifecycle_history(leg, db_session, expected)
        assert ("4500" in h._build_conversation_transcript()) is (fail_at == 0)
        await _lifecycle_event(leg, done)

    for completion in ("before", "first", "second", "after"):
        for fail_at in (0, 1, 2):
            if completion == "second" and fail_at == 1:
                continue
            with subtests.test(completion=completion, fail_at=fail_at):
                await check(completion, fail_at)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_audio_arriving_during_held_release_keeps_order_and_authority(
    make_leg,
    lifecycle_leg,
    db_session,
    subtests,
    monkeypatch,
):
    async def check(pause_at, outcome):
        leg = await lifecycle_leg(make_leg)
        h = leg.h
        response_id = f"resp_draining_{pause_at}_{outcome}"
        text = "Стоимость услуги — 4500 рублей."
        caller_text = "Сколько стоит услуга?"
        complete = outcome in ("complete", "asr", "asr-completed")
        if outcome == "stopped":
            h._cp_caller_turns = h._cp_last_accepted_turn = 1
            h._cp_owe_the_caller()
        await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
        h.turn.patience_deadline = h.clock.now() + 1
        for sample in (1000, 2000):
            event = _lifecycle_audio(response_id)
            event["delta"] = base64.b64encode(sample.to_bytes(2, "little") * 24000).decode()
            await _lifecycle_event(leg, event)
        first_deltas = list(h.turn.held_deltas)
        entered, resume = asyncio.Event(), asyncio.Event()
        attempted, sent = [], []

        async def deliver(*args):
            if leg.name == "web" and args[0].get("type") != "audio":
                return True
            delta = args[0]["audio"] if leg.name == "web" else args[1]
            attempted.append(delta)
            if len(attempted) == pause_at:
                entered.set()
                await resume.wait()
            if outcome == "failed" and len(attempted) == 3:
                return False
            sent.append(delta)
            return True

        if leg.name == "web":
            h.send_to_browser.side_effect = deliver
        else:
            h.telephony.send_audio.side_effect = deliver
        h.turn.patience_deadline = None
        playback = asyncio.create_task(h._cp_release_patience_now())
        try:
            async with asyncio.timeout(5):
                await entered.wait()
                event = _lifecycle_audio(response_id)
                event["delta"] = base64.b64encode(b"\xb8\x0b" * 24000).decode()
                await _lifecycle_event(leg, event)
                assert attempted == first_deltas[:pause_at]
                assert sent == first_deltas[: pause_at - 1]
                if outcome == "asr":
                    await h._cp_ingest_caller_transcript({"transcript": caller_text})
                await _lifecycle_event(leg, _lifecycle_done(response_id, text))
                if outcome == "asr-completed":
                    await h._cp_ingest_caller_transcript({"transcript": caller_text})
                assert text not in [m.content for m in h.state.messages]
                assert h.debt.answered_turn != h._cp_caller_turns
                if outcome == "stopped":
                    monkeypatch.setattr(
                        control_plane_module,
                        "transcribe_clip",
                        clip_recognizer((SpeechWord("Стоимость", 0, 200), SpeechWord("услуги", 400, 600))),
                    )
                    h.clock.advance(0.5)
                    h._cp_on_playback_position(f"item_{response_id}", 350, True)
                    await h._cp_flush_history()
                    assert h.state.messages[-1].content == "Стоимость"
                elif outcome == "caller":
                    await leg.h._cp_leg_speech_started()
                    await leg.h._cp_leg_speech_stopped()
                elif outcome == "generation":
                    dispatcher = h._cp_tool_dispatcher
                    dispatcher.retarget(replace(dispatcher.ctx, assistant_config=SPECIALIST, assistant_id=B_ID))
                    h.assistant_config = SPECIALIST
                    h._cp_settled_tool_generation = h._cp_tool_generation()
                if outcome in ("caller", "generation"):
                    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_fresh_release"}})
                resume.set()
                assert await playback is complete
        finally:
            resume.set()
            await playback
            await h._cp_drain_history()
        assert sent[:2] == first_deltas[: min(2, len(sent))]
        assert len(sent) == (3 if complete else 2 if outcome == "failed" else pause_at)
        offset = 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None
        expected = [
            (
                text if complete else "Стоимость" if outcome == "stopped" else "",
                offset,
                [{"file_id": "file-price", "filename": "Цены"}],
            )
        ]
        if outcome in ("asr", "asr-completed"):
            caller = next(message for message in h.state.messages if message.speaker is SpeakerEnum.CALLER)
            expected.insert(0 if pause_at == 1 else 1, (caller_text, caller.audio_offset_ms, None))
        await _assert_lifecycle_history(leg, db_session, expected)
        if outcome == "stopped":
            assert h.state.messages[-1].interrupted
            await h._cp_tick_response_debt()
            assert h.debt.owed
            assert h._cp_reply_owed()
            owed_since = h.debt.owed_since
            h.clock.advance(0.2)
            h._cp_on_playback_position(f"item_{response_id}", 350, True)
            assert h.debt.owed_since == owed_since
        if outcome in ("caller", "generation"):
            assert not h.turn.audio_forwarded
            assert h.turn.response_in_flight
            fresh_text = "Наш адрес — Лесная улица, дом пять."
            await _lifecycle_event(leg, _lifecycle_audio("resp_fresh_release"))
            await _lifecycle_event(leg, _lifecycle_done("resp_fresh_release", fresh_text))
            fresh = h._cp_response_origins["resp_fresh_release"]
            await _assert_lifecycle_history(
                leg,
                db_session,
                [*expected, (fresh_text, fresh.history.audio_offset_ms, fresh.history.citations)],
            )
            assert fresh.history_sequence == 1

    for pause_at in (1, 2):
        for outcome in ("complete", "failed", "caller", "generation", "asr", "asr-completed", "stopped"):
            if outcome == "stopped" and pause_at == 1:
                continue
            with subtests.test(pause_at=pause_at, outcome=outcome):
                await check(pause_at, outcome)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("retired_by", ["response", "socket"])
async def test_parity_completion_tail_rechecks_retired_origin(make_leg, retired_by):
    leg = make_leg()
    h = leg.h
    h._cp_note_response_started("resp_tail_1")
    origin = h._cp_response_origins["resp_tail_1"]
    h._cp_tail_lock = asyncio.Lock()
    h._apply_control_decision = AsyncMock()
    h._maybe_recover_dead_turn = AsyncMock()
    await h._cp_tail_lock.acquire()
    try:
        await h._cp_finish_response(
            {
                "response": {"id": "resp_tail_1", "status": "completed", "output": []},
                "control": {"action": "stay", "target": None, "actions": [], "intent": "other"},
            }
        )
        decision = origin.control
        assert decision is not None
        if retired_by == "response":
            h._cp_retire_response()
        else:
            h.provider_ws = AsyncMock(reply=None)
    finally:
        h._cp_tail_lock.release()
    await h._cp_await_tail()
    assert origin.control is decision
    h._apply_control_decision.assert_not_awaited()
    h._maybe_recover_dead_turn.assert_not_awaited()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize(
    "outcome",
    ["complete", "zero", "partial", "cancel", "caller", "generation", "empty", "ending"],
)
async def test_parity_injected_history_contains_only_completed_text_or_an_interruption(
    make_leg,
    outcome,
    lifecycle_leg,
    db_session,
):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    h._cp_playback_lead_seconds = 0
    h._cp_on_caller_turn()
    planned = "Записала запрос. Итоговая стоимость 4500 рублей."
    chunk = int(h._cp_audio_rate * 2 * h._cp_chunk_seconds)
    pcm = b"\x01\x00" * (chunk * 3 // 2)
    attempts = 0
    sent = []

    async def deliver(*args):
        nonlocal attempts
        if leg.name == "web":
            if args[0].get("type") != "audio":
                return
            delta = args[0]["audio"]
        else:
            delta = args[1]
        attempts += 1
        if outcome == "cancel" and attempts == 2:
            raise asyncio.CancelledError()
        if outcome == "zero" or (outcome == "partial" and attempts == 2):
            if leg.name == "web":
                raise ConnectionError("audio socket failed")
            return False
        sent.append(delta)
        return True

    async def interleave(seconds):
        if not sent or h.clock.on_wait is None:
            return
        h.clock.on_wait = None
        if outcome == "caller":
            h._cp_on_caller_turn()
            await h._cp_commit_caller_turn("Нет, отмените", TurnPlacementEnum.NEW_TURN, None, False)
        elif outcome == "generation":
            h._cp_tool_dispatcher.generation += 1
            h._cp_settled_tool_generation = h._cp_tool_generation()
            h.assistant_config = SPECIALIST
            await h._cp_commit_assistant_turn("Отвечает новый специалист.", None, False)

    h.clock.on_wait = interleave
    if leg.name == "web":
        h.websocket.send_json.side_effect = deliver
    else:
        h.telephony.send_audio.side_effect = deliver
    if outcome == "ending":
        h.state.finalized = True
    playback = h._cp_play_prepared_reengagement(
        planned,
        SynthesizedSpeech(b"" if outcome == "empty" else pcm, ()),
        h._cp_caller_turns,
        HeardSourceEnum.OFF_BAND_ANSWER,
        ResponsePurposeEnum.ANSWER,
    )
    if outcome == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await playback
    else:
        assert await playback is (outcome == "complete")
    expected_sends = 3 if outcome == "complete" else int(outcome not in {"zero", "empty", "ending"})
    assert len(sent) == expected_sends
    expected = []
    offset = 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None
    if sent:
        expected.append((planned if outcome == "complete" else "", offset, None))
    if outcome in {"caller", "generation"}:
        next_offset = (
            2000 + int(h._cp_chunk_seconds * 1000) - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None
        )
        expected.append(("Нет, отмените" if outcome == "caller" else "Отвечает новый специалист.", next_offset, None))
    await _assert_lifecycle_history(leg, db_session, expected)
    assert ("4500" in h._build_conversation_transcript()) is (outcome == "complete")
    if sent and leg.name == "telephony":
        assert h.state.messages[0].sequence == 0


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("interrupted", [False, True])
async def test_callback_notice_tracks_the_answer_queued_before_it(make_leg, interrupted, lifecycle_leg, db_session):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    h._cp_on_caller_turn()
    started = h.clock.now()
    answer = ResponseOrigin(h._cp_tool_generation(), h._cp_caller_turns, NO_TOOLS, ResponsePurposeEnum.ANSWER)
    answer.playback = SpeechPlayback(h._cp_audio_rate, queued_until=started + 3)
    answer.playback.sent_bytes = h._cp_audio_rate * 2 * 3
    h._cp_response_origins = {"resp_answer": answer}
    h.clock.hold_audible_until(answer.playback.queued_until, 0.0)
    planned = "Готово, перезвоним завтра в 15:00."
    notice = ResponseOrigin(h._cp_tool_generation(), h._cp_caller_turns, NO_TOOLS, ResponsePurposeEnum.CONTROL)
    speech = SynthesizedSpeech(bytes(h._cp_audio_rate * 2), ())

    async def send(pcm, rate, item_id):
        if interrupted:
            h.clock.advance(0.1)
            h._cp_on_accepted_caller_turn()
        return True

    h._cp_send_audio_chunk = AsyncMock(side_effect=send)
    h._cp_recover_interrupted_history = Mock()
    played = await h._cp_play_pcm(speech, h._cp_audio_rate, planned, notice, HeardSourceEnum.NOTICE)
    await h._cp_drain_history()
    assert played is not interrupted
    if interrupted:
        assert notice.playback.played_ms(h.clock.now()) == 0
        assert notice.history.content == ""
        assert h.clock.elapsed_silence() == 0
    else:
        assert h.clock.now() >= started + 4
        assert notice.history.content == planned
    await _assert_lifecycle_history(
        leg,
        db_session,
        [("" if interrupted else planned, 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None, None)],
    )


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("interrupted", [False, True])
async def test_parity_injected_audio_keeps_pacing_while_history_persistence_is_blocked(
    make_leg,
    interrupted,
    lifecycle_leg,
    db_session,
    monkeypatch,
):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    h._cp_playback_lead_seconds = 0
    entered, release = asyncio.Event(), asyncio.Event()
    planned = "Проверила: итоговая стоимость 4500 рублей."
    if leg.name == "telephony":
        persist = h._persist_reserved_call_message

        async def blocked(*args):
            entered.set()
            await release.wait()
            return await persist(*args)

        monkeypatch.setattr(h, "_persist_reserved_call_message", blocked)
    else:
        send = h.send_to_browser

        async def blocked(frame):
            if frame.get("type") == "transcript":
                entered.set()
                await release.wait()
            return await send(frame)

        monkeypatch.setattr(h, "send_to_browser", AsyncMock(side_effect=blocked))
    chunk = int(h._cp_audio_rate * 2 * h._cp_chunk_seconds)
    pcm = b"\x01\x00" * (chunk * 3 // 2)

    async def interrupt(seconds):
        h._cp_self_speech_aborted = True

    if interrupted:
        h.clock.on_wait = interrupt
    drain = None
    playback = asyncio.create_task(
        h._cp_play_prepared_reengagement(
            planned,
            SynthesizedSpeech(pcm, ()),
            h._cp_caller_turns,
            HeardSourceEnum.OFF_BAND_ANSWER,
            ResponsePurposeEnum.ANSWER,
        )
    )
    try:
        async with asyncio.timeout(2):
            await entered.wait()
            assert await playback is not interrupted
            assert not release.is_set()
            wire_bytes = _routing_audio_bytes(leg)
            assert wire_bytes == chunk * (1 if interrupted else 3) // (2 if leg.name == "telephony" else 1)
            assert h.state.messages[0].content == ("" if interrupted else planned)
            assert h.state.messages[0].interrupted is interrupted
            if leg.name == "telephony":
                assert h.state.messages[0].id is None
            assert ("4500" in h._build_conversation_transcript()) is not interrupted
            drain = asyncio.create_task(h._cp_drain_history())
            await asyncio.sleep(0)
            assert not drain.done()
    finally:
        release.set()
        await playback
        await h._cp_drain_history()
        if drain is not None:
            await drain
    offset = 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None
    await _assert_lifecycle_history(leg, db_session, [("" if interrupted else planned, offset, None)])
    if leg.name == "telephony":
        row = h.state.messages[0]
        assert row.id is not None
        persisted = await db_session.get(Message, row.id)
        assert persisted.sequence == row.sequence == 0
        assert persisted.content == row.content
        assert persisted.updated_at == row.updated_at


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("playback_kind", ["injected", "held", "native"])
async def test_parity_teardown_drains_admitted_audio_history_without_admitting_more_speech(
    make_leg,
    playback_kind,
    lifecycle_leg,
    db_session,
):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    entered, release = asyncio.Event(), asyncio.Event()

    async def pending_send(*args):
        if leg.name == "web" and args[0].get("type") != "audio":
            return True
        entered.set()
        await release.wait()
        return True

    if leg.name == "web":
        h.send_to_browser.side_effect = pending_send
    else:
        h.telephony.send_audio.side_effect = pending_send
        h._cp_drain_costs = AsyncMock(side_effect=RuntimeError("history drained"))
    if playback_kind == "held":
        h._cp_note_response_started("resp_before_teardown")
        h.turn.patience_deadline = h.clock.now() + 1
        await _lifecycle_event(leg, _lifecycle_audio("resp_before_teardown"))
        h.turn.hold_commit("Итоговая стоимость 4500 рублей.", None, False)
        h.turn.patience_deadline = None
        playback = asyncio.create_task(h._cp_release_patience_now())
    elif playback_kind == "native":
        h._cp_note_response_started("resp_before_teardown")
        playback = asyncio.create_task(_lifecycle_event(leg, _lifecycle_audio("resp_before_teardown")))
        h._cp_provider_task = playback
    else:
        pcm = b"\x01\x00" * h._cp_audio_rate
        playback = asyncio.create_task(
            h._cp_play_prepared_reengagement(
                "Стоимость 4500 рублей.",
                SynthesizedSpeech(pcm, ()),
                h._cp_caller_turns,
                HeardSourceEnum.OFF_BAND_ANSWER,
                ResponsePurposeEnum.ANSWER,
            )
        )

    async def end():
        if leg.name == "telephony":
            with pytest.raises(RuntimeError, match="history drained"):
                await h.finalize_call_once()
        else:
            await h._force_end("disconnected")
            await h._cp_close_provider()
            await h._cp_drain_history()

    ending = None
    try:
        async with asyncio.timeout(2):
            await entered.wait()
            ending = asyncio.create_task(end())
            while not h.state.finalized:
                await asyncio.sleep(0)
            assert not ending.done()
            assert not await h._cp_play_prepared_reengagement(
                "Поздняя реплика.",
                SynthesizedSpeech(b"\x00\x00", ()),
                h._cp_caller_turns,
                HeardSourceEnum.OFF_BAND_ANSWER,
                ResponsePurposeEnum.ANSWER,
            )
            release.set()
            assert not await playback
            await ending
    finally:
        release.set()
        await playback
        if ending is not None:
            await ending
        await h._cp_drain_history()
    offset = 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None
    await _assert_lifecycle_history(leg, db_session, [("", offset, None)])
    assert "4500" not in h._build_conversation_transcript()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_native_delivery_is_persisted_before_post_call_analysis(
    make_leg,
    lifecycle_leg,
    db_session,
    monkeypatch,
    subtests,
):
    monkeypatch.setattr(control_plane_module, "TIMEOUTS", replace(TIMEOUTS, PROVIDER_DRAIN_TIMEOUT=0.05))

    async def run_case(send_finishes_first, delivered, end_cause):
        leg = await lifecycle_leg(make_leg)
        h = leg.h
        entered, release, ended, closed, exhausted = (asyncio.Event() for _ in range(5))
        observed = []
        recordings = []
        response_id = "resp_final_native_delivery"
        held_open = end_cause != "provider"

        class ProviderTape(_Tape):
            async def _iter(self):
                async for raw in super()._iter():
                    yield raw
                exhausted.set()
                if held_open:
                    await closed.wait()

        audio = _lifecycle_audio(response_id)
        audio["delta"] = base64.b64encode(b"\x00\x20" * 24000).decode()
        provider = ProviderTape(
            [
                native_response_created(h, response_id),
                audio,
                _lifecycle_done(response_id, "Стоимость 3200 рублей."),
            ],
            drop_at_end=end_cause == "provider",
        )

        async def send(*args):
            if leg.name == "web" and args[0].get("type") != "audio":
                return True
            entered.set()
            await release.wait()
            return delivered

        async def close():
            provider.state.name = "CLOSED"
            closed.set()

        async def analyze(*args):
            if leg.name == "telephony":
                rows = await db_session.execute(select(Message.content).where(Message.call_id == h.call.id))
                observed.append(list(rows.scalars()))
            else:
                observed.append([m.content for m in h.state.messages])

        async def wait_for_end(*args):
            await ended.wait()

        async def save_recording():
            recordings.append(await asyncio.to_thread(h.recorder.stop))

        drain_costs = h._cp_drain_costs

        async def finish_browser_work():
            await drain_costs()
            await analyze()

        provider.close = close
        ending = None
        if leg.name == "web":
            monkeypatch.setattr(CascadeProvider, "open_session", AsyncMock(return_value=provider))
            h.send_to_browser.side_effect = send
            h.initialize_session = AsyncMock()
            h.receive_from_browser = wait_for_end
            h._silence_monitor_loop = wait_for_end
            h._max_duration_loop = wait_for_end
            h._cp_drain_costs = finish_browser_work
            ending = asyncio.create_task(h.handle_session())
        else:
            h.call.duration = 0
            h.call.billed_cost = 0
            h.call.cost_details = {}
            h.telephony.send_audio.side_effect = send
            h._update_call_record = Mock()
            h._persist_call_safe = AsyncMock()
            h.recorder = CallRecorder()
            h.recorder.get_offset_ms = Mock(return_value=2000)
            h.recorder.start()
            h._mirror_pcm = call_module.CallWebSocketHandler._mirror_pcm.__get__(h)
            h._save_recording = save_recording
            h._bill_and_settle = AsyncMock()
            h._run_post_call_analysis = analyze
            h._end_call_session = AsyncMock()
            h._broadcast_and_notify = AsyncMock()
            h.lifecycle_manager.terminate_call = AsyncMock(return_value=True)
            h.lifecycle_manager.close_connections = AsyncMock(side_effect=h.finalize_call_once)
            monkeypatch.setattr(call_module, "emit_attributed_conversion", AsyncMock(return_value=False))
            monkeypatch.setattr(call_module, "kick_webhook_dispatch", AsyncMock())
            h.provider_ws = provider
            h._cp_provider_task = asyncio.create_task(h._cp_pump_provider())
        try:
            async with asyncio.timeout(2):
                await entered.wait()
                if send_finishes_first:
                    release.set()
                    if held_open:
                        await exhausted.wait()
                        await asyncio.sleep(0)
                    else:
                        await h._cp_provider_task
                if leg.name == "web":
                    if end_cause == "cancelled":
                        ending.cancel()
                    else:
                        ended.set()
                else:
                    ending = (
                        h.tasks.hangup_playback
                        if end_cause == "provider"
                        else asyncio.create_task(h.finalize_call_once())
                    )
                await closed.wait()
                assert h.state.finalized
                if not send_finishes_first:
                    assert not observed
                if delivered is not None:
                    release.set()
                (result,) = await asyncio.gather(asyncio.shield(ending), return_exceptions=True)
                if end_cause == "cancelled":
                    assert isinstance(result, asyncio.CancelledError)
                else:
                    assert result is None
                assert h._cp_provider_task.done()
                assert h._cp_provider_task.cancelled() == (delivered is None)
        finally:
            release.set()
            ended.set()
            await asyncio.gather(h._cp_provider_task, return_exceptions=True)
            if ending is not None:
                await asyncio.gather(ending, return_exceptions=True)
            await h._cp_drain_history()
        expected = [""] if delivered else []
        if leg.name == "web" and end_cause == "provider":
            expected = ["Стоимость 3200 рублей."]
        ended_by_the_provider = (
            [PROVIDER_SESSION_CLOSED_MESSAGE, MessageBuilder.hangup_request_message(1).content]
            if leg.name == "telephony" and end_cause == "provider"
            else []
        )
        assert [sorted(rows) for rows in observed] == [sorted(expected + ended_by_the_provider)]
        offset = 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None
        citations = [{"file_id": "file-price", "filename": "Цены"}] if send_finishes_first else None
        await _assert_lifecycle_history(
            leg,
            db_session,
            [(text, offset, citations) for text in expected] + [(text, None, None) for text in ended_by_the_provider],
        )
        if leg.name == "telephony":
            assert len(recordings) == 1
            if delivered:
                assert recordings[0].mp3 is not None
                assert recordings[0].duration >= 1.0
                _, right = decode_channels(recordings[0].mp3)
                assert rms(right) > 3000
            else:
                assert recordings[0].duration < 0.5

    cases = [(True, True, "caller"), (False, True, "caller"), (False, False, "caller"), (False, None, "caller")]
    cases.append((True, True, "provider"))
    if make_leg is _team_web_leg:
        cases.append((False, True, "cancelled"))
    for send_finishes_first, delivered, end_cause in cases:
        with subtests.test(send_finishes_first=send_finishes_first, delivered=delivered, end_cause=end_cause):
            await run_case(send_finishes_first, delivered, end_cause)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_interrupted_synthesis_persists_aligned_words_on_its_own_row(make_leg, lifecycle_leg, db_session):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    h._cp_chunk_seconds = 0.5
    h._cp_playback_lead_seconds = 0
    h._cp_on_caller_turn()
    speech = SynthesizedSpeech(
        b"\x01\x00" * h._cp_audio_rate * 2,
        (SpeechWord("Консультация", 100, 400), SpeechWord("стоит", 600, 900), SpeechWord("4500", 1100, 1400)),
    )

    async def interrupt(seconds):
        h.clock.on_wait = None
        h._cp_on_caller_turn()
        await h._cp_commit_caller_turn("Стоп, другой вопрос", TurnPlacementEnum.NEW_TURN, None, False)

    h.clock.on_wait = interrupt
    assert not await h._cp_play_prepared_reengagement(
        "Консультация стоит 4500 рублей",
        speech,
        h._cp_caller_turns,
        HeardSourceEnum.OFF_BAND_ANSWER,
        ResponsePurposeEnum.ANSWER,
    )
    await h._cp_drain_history()
    assert [(m.content, m.interrupted) for m in h.state.messages] == [
        ("Консультация", True),
        ("Стоп, другой вопрос", False),
    ]
    assert "4500" not in h._build_conversation_transcript()
    if leg.name == "telephony":
        rows = (
            await db_session.scalars(select(Message).where(Message.call_id == h.call.id).order_by(Message.sequence))
        ).all()
        assert [(m.content, m.interrupted) for m in rows] == [(m.content, m.interrupted) for m in h.state.messages]


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_native_interruption_recovery_cannot_replace_the_next_reply(
    make_leg,
    lifecycle_leg,
    db_session,
    monkeypatch,
):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    entered, release = asyncio.Event(), asyncio.Event()
    heard = []

    async def recognize(pcm, rate, usage):
        usage.submitted_bytes = usage.sent_bytes = len(pcm)
        heard.append((pcm, rate))
        entered.set()
        await release.wait()
        yield (SpeechWord("Могу", 0, 200), SpeechWord("рассказать", 200, 400))
        usage.completed = True

    monkeypatch.setattr(control_plane_module, "transcribe_clip", recognize)
    monkeypatch.setattr(control_plane_module.CostService, "record_cost", AsyncMock())
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_interrupted"}})
    await _lifecycle_event(leg, _lifecycle_audio("resp_interrupted"))
    h.clock.advance(0.5)
    await leg.h._cp_leg_speech_started()
    try:
        await asyncio.wait_for(entered.wait(), 1)
        assert h.state.messages[0].interrupted and not h.state.messages[0].content
        await _lifecycle_event(leg, _lifecycle_done("resp_interrupted", "Могу рассказать. Всё уже забронировано."))
        await h._cp_commit_assistant_turn("Ответ нового специалиста", None, False)
    finally:
        release.set()
    await h._cp_drain_history()
    await h._cp_drain_costs()
    assert [m.content for m in h.state.messages] == ["Могу рассказать", "Ответ нового специалиста"]
    assert len(heard) == 1
    pcm, rate = heard[0]
    assert len(pcm) == rate
    assert "забронировано" not in h._build_conversation_transcript()
    if leg.name == "telephony":
        rows = (
            await db_session.scalars(select(Message).where(Message.call_id == h.call.id).order_by(Message.sequence))
        ).all()
        assert [(m.content, m.interrupted) for m in rows] == [(m.content, m.interrupted) for m in h.state.messages]


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("report_first", [False, True])
async def test_playback_report_rejects_recovery_beyond_the_client_cutoff(
    make_leg,
    report_first,
    lifecycle_leg,
    db_session,
    monkeypatch,
):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    release = asyncio.Event()

    async def recognize(pcm, rate, usage):
        usage.submitted_bytes = usage.sent_bytes = len(pcm)
        await release.wait()
        yield (SpeechWord("Цена", 0, 150), SpeechWord("три", 350, 400), SpeechWord("тысячи", 400, 450))
        usage.completed = True

    monkeypatch.setattr(control_plane_module, "transcribe_clip", recognize)
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_client_cut"}})
    await _lifecycle_event(leg, _lifecycle_audio("resp_client_cut"))
    h.clock.advance(0.5)
    await leg.h._cp_leg_speech_started()
    try:
        if not report_first:
            release.set()
            await h._cp_drain_history()
            assert h.state.messages[0].content == "Цена три тысячи"
        h._cp_on_playback_position("item_resp_unrelated", 0, True)
        h._cp_on_playback_position("item_resp_client_cut", 350, True)
        for position in (-1, True, "100", 0.5, 2001):
            h._cp_on_playback_position("item_resp_client_cut", position, True)
        h._cp_on_playback_position("item_resp_client_cut", 450, False)
        h._cp_on_playback_position("item_resp_client_cut", 450, True)
        playback = h._cp_response_origins["resp_client_cut"].playback
        assert playback.confirmed_stop_ms == playback.stopped_ms == 350
    finally:
        release.set()
    await _assert_lifecycle_history(
        leg,
        db_session,
        [("Цена", 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None, None)],
    )
    assert h.state.messages[0].interrupted


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("report_first", [False, True])
@pytest.mark.parametrize("stop_ms", [350, 2000])
async def test_a_late_stop_receipt_corrects_completed_history(
    make_leg,
    report_first,
    stop_ms,
    lifecycle_leg,
    db_session,
    monkeypatch,
):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    recognized = clip_recognizer((SpeechWord("Цена", 0, 150), SpeechWord("три", 350, 400)))
    monkeypatch.setattr(control_plane_module, "transcribe_clip", recognized)
    h._cp_caller_turns = 1
    h._cp_last_accepted_turn = 1
    h._cp_owe_the_caller()
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_late_cut"}})
    await _lifecycle_event(leg, _lifecycle_audio("resp_late_cut"))
    h.clock.advance(2.1)
    if report_first:
        if stop_ms < 2000:
            entered, release = asyncio.Event(), asyncio.Event()
            sent = []

            async def send(*args):
                if leg.name == "web" and args[0].get("type") != "audio":
                    return True
                sent.append(args)
                entered.set()
                await release.wait()
                return True

            transport = h.send_to_browser if leg.name == "web" else h.telephony.send_audio
            monkeypatch.setattr(transport, "side_effect", send)
            output_at = h.turn.last_audio_out_monotonic
            delivery = asyncio.create_task(_lifecycle_event(leg, _lifecycle_audio("resp_late_cut")))
            try:
                await asyncio.wait_for(entered.wait(), 1)
                h._cp_on_playback_position("item_resp_late_cut", stop_ms, True)
            finally:
                release.set()
                await delivery
            assert h.turn.is_audio_dropped("item_resp_late_cut")
            assert h.turn.last_audio_out_monotonic == output_at
            await _lifecycle_event(leg, _lifecycle_audio("resp_late_cut"))
            assert len(sent) == 1
        else:
            h._cp_on_playback_position("item_resp_late_cut", stop_ms, True)
    await _lifecycle_event(leg, _lifecycle_done("resp_late_cut", "Цена три тысячи"))
    if not report_first:
        h._cp_on_playback_position("item_resp_late_cut", stop_ms, True)
    await h._cp_drain_history()
    await h._cp_drain_costs()
    interrupted = stop_ms < 2000
    assert [(m.content, m.interrupted) for m in h.state.messages] == [
        ("Цена" if interrupted else "Цена три тысячи", interrupted)
    ]
    assert recognized.call_count == int(interrupted)
    assert h._cp_turn_settled() is not interrupted
    assert h._cp_last_accepted_answered is not interrupted
    assert h._cp_reply_owed() is interrupted
    assert h.debt.owed is interrupted
    await _assert_lifecycle_history(
        leg, db_session, [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages]
    )
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_current_answer"}})
    await _lifecycle_event(leg, _lifecycle_audio("resp_current_answer"))
    await _lifecycle_event(leg, _lifecycle_done("resp_current_answer", "Новый полный ответ"))
    assert h._cp_turn_settled()
    h._cp_on_playback_position("item_resp_late_cut", 200, True)
    assert h._cp_turn_settled()
    assert not h._cp_reply_owed()
    h._cp_mark_turn_answered(h._cp_caller_turns, None)
    h._cp_on_playback_position("item_resp_current_answer", 350, True)
    assert h._cp_turn_settled()
    assert not h.debt.owed


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_interruption_recovery_keeps_a_queued_completed_reply(make_leg, lifecycle_leg, db_session, monkeypatch):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    recognized = clip_recognizer((SpeechWord("Первая", 0, 200), SpeechWord("реплика", 200, 400)))
    monkeypatch.setattr(control_plane_module, "transcribe_clip", recognized)
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_queued_first"}})
    await _lifecycle_event(leg, _lifecycle_audio("resp_queued_first"))
    await _lifecycle_event(leg, _lifecycle_done("resp_queued_first", "Первая реплика до конца"))
    h.debt.continuation_expected = True
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_queued_second"}})
    await _lifecycle_event(leg, _lifecycle_audio("resp_queued_second"))
    h.clock.advance(0.5)
    await leg.h._cp_leg_speech_started()
    await h._cp_drain_history()
    assert [(m.content, m.interrupted) for m in h.state.messages] == [("Первая реплика", True), ("", True)]
    assert recognized.call_count == 1
    assert len(recognized.call_args.args[0]) == h._cp_audio_rate


def test_recovery_audio_is_bounded_and_stop_never_advances():
    for rate in (8000, 24000):
        playback = SpeechPlayback(rate)
        pcm = b"\x01\x00" * rate
        for second in range(MAX_RECOVERY_AUDIO_SECONDS + 1):
            playback.sent(pcm, float(second))
        playback.stop(60.5)
        playback.stop(100)
        assert playback.played_ms(200) == 60500
        assert len(playback.heard_audio()) == rate * 2 * MAX_RECOVERY_AUDIO_SECONDS


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_recovery_admission_is_bounded_and_released_after_failure(make_leg, lifecycle_leg, monkeypatch):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    release = asyncio.Event()
    entered = []

    async def recognize(pcm, rate, usage):
        usage.submitted_bytes = usage.sent_bytes = len(pcm)
        entered.append(pcm)
        yield ()
        await release.wait()
        raise TimeoutError()

    monkeypatch.setattr(control_plane_module, "transcribe_clip", recognize)
    try:
        for index in range(MAX_CONCURRENT_RECOVERIES + 1):
            await _lifecycle_event(leg, {"type": "response.created", "response": {"id": f"resp_bound_{index}"}})
            await _lifecycle_event(leg, _lifecycle_audio(f"resp_bound_{index}"))
            h.clock.advance(MIN_RECOVERY_AUDIO_SECONDS + 0.1)
            await leg.h._cp_leg_speech_started()
            await leg.h._cp_leg_speech_stopped()
        assert h._cp_recoveries_in_flight == MAX_CONCURRENT_RECOVERIES
    finally:
        release.set()
        await h._cp_drain_history()
    assert len(entered) == MAX_CONCURRENT_RECOVERIES
    assert h._cp_recoveries_in_flight == 0
    assert all(m.content == "" and m.interrupted for m in h.state.messages)
    assert h._cp_drain_compensations()["transcript_recovery_limit"] == 1


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_finalized_interrupted_words_survive_a_later_recognition_timeout(
    make_leg,
    lifecycle_leg,
    test_user,
    db_session,
    monkeypatch,
    caplog,
):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    h.assistant_config = h.assistant_config.model_copy(update={"workspace_id": test_user.workspace_id})
    if leg.name == "telephony":
        h.call_id = str(h.call.id)
    monkeypatch.setattr(CostService, "record_estimate", staticmethod(RECORD_ESTIMATE))
    finalized, release = asyncio.Event(), asyncio.Event()

    async def recognize(pcm, rate, usage):
        usage.submitted_bytes = usage.sent_bytes = len(pcm)
        yield (SpeechWord("Могу", 0, 200), SpeechWord("рассказать", 200, 400))
        finalized.set()
        await release.wait()
        raise TimeoutError()

    monkeypatch.setattr(control_plane_module, "transcribe_clip", recognize)
    cost = AsyncMock()
    monkeypatch.setattr(control_plane_module.CostService, "record_cost", cost)
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_partial_final"}})
    await _lifecycle_event(leg, _lifecycle_audio("resp_partial_final"))
    h.clock.advance(0.5)
    await leg.h._cp_leg_speech_started()
    try:
        await asyncio.wait_for(finalized.wait(), 1)
        await h._cp_commit_assistant_turn("Новая реплика", None, False)
        assert h.state.messages[0].content == "Могу рассказать"
        h._cp_on_playback_position("item_resp_partial_final", 250, True)
    finally:
        release.set()
        await h._cp_drain_history()
        await h._cp_drain_costs()
    assert [(m.content, m.interrupted) for m in h.state.messages] == [("Могу", True), ("Новая реплика", False)]
    await _assert_lifecycle_history(
        leg,
        db_session,
        [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages],
    )
    assert "usage unknown" in caplog.text
    cost.assert_not_awaited()
    costs = (
        (
            await db_session.execute(
                select(CostEvent).where(
                    CostEvent.workspace_id == h.assistant_config.workspace_id,
                    CostEvent.category == CostCategoryEnum.TRANSCRIPT_RECOVERY,
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(costs) == 1
    unknown = costs[0]
    assert unknown.call_id == h._cp_cost_call_id
    assert unknown.detail["submitted_bytes"] == unknown.detail["sent_bytes"] > 0
    assert unknown.detail["cost_known"] is False and unknown.detail["provider_amount"] is None
    assert unknown.detail["estimated"] and not unknown.detail["reconciled_zero"]


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("stop_ms", [None, 100, 500])
@pytest.mark.parametrize("report_first", [False, True])
async def test_a_sub_syllable_interruption_is_recorded_without_paying_for_recognition(
    make_leg,
    stop_ms,
    report_first,
    lifecycle_leg,
    monkeypatch,
):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    recognized = clip_recognizer((SpeechWord("Цена", 0, 200),))
    monkeypatch.setattr(control_plane_module, "transcribe_clip", recognized)
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_brief"}})
    await _lifecycle_event(leg, _lifecycle_audio("resp_brief"))
    h.clock.advance(MIN_RECOVERY_AUDIO_SECONDS / 2)
    if stop_ms is not None and report_first:
        h._cp_on_playback_position("item_resp_brief", stop_ms, True)
    elif stop_ms is not None:

        async def report_during_grace(seconds):
            assert seconds == TIMEOUTS.AUDIO_DRAIN_GRACE
            h._cp_on_playback_position("item_resp_brief", stop_ms, True)

        h.clock.on_wait = report_during_grace
    await leg.h._cp_leg_speech_started()
    await h._cp_drain_history()

    admitted = stop_ms == 500 and (report_first or leg.name == "web")
    assert recognized.call_count == int(admitted)
    assert [(m.content, m.interrupted) for m in h.state.messages] == [("Цена" if admitted else "", True)]
    assert h._cp_drain_compensations().get("transcript_recovery_brief", 0) == int(not admitted)
    await h._cp_drain_costs()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_composed_handoff_changes_authority_without_an_announcement(make_leg, monkeypatch):
    leg = make_leg()
    h = leg.h
    h.realtime = CascadeProvider()
    h._cp_play_reengagement = AsyncMock(return_value=True)
    if leg.name != "web":
        h.call.direction = CallDirectionEnum.OUTGOING
        h.call.parent_call_id = B_ID
        h.call.call_variables = {
            CALL_CONTEXT_VARIABLE: "Уточнить удобное время доставки заказа",
            "callback_notes": "Собеседник просил перезвонить после обеда",
        }

    await leg.route(B_REF)

    assert leg.active_name == "Техподдержка"
    assert h.transfer_count == 1
    h._cp_play_reengagement.assert_not_awaited()
    assert _routing_audio_bytes(leg) == 0
    assert not any(message.speaker is SpeakerEnum.ASSISTANT for message in h.state.messages)
    if leg.name == "web":
        assert h.system_message == h.assistant_config.system_prompt
    else:
        assert h.system_message.startswith(h.assistant_config.system_prompt + "\n\n")
        assert "Уточнить удобное время доставки заказа" in h.system_message
        assert "Собеседник просил перезвонить после обеда" in h.system_message
        assert "ОБРАТНЫЙ звонок" in h.system_message
        assert "## Голосовое меню (IVR)" in h.system_message
    assert leg.session_updates()[-1]["session"]["instructions"].startswith(h.system_message)
    await leg.session_updated()
    assert leg.reply_driven()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_handoff_floor_keeps_carrier_resolution_without_native_grace_for_composed_replies(make_leg):
    async def check(resolution):
        leg = make_leg()
        h = leg.h
        h.realtime = CascadeProvider()
        h.clock = DrivenClock()
        h.clock.advance(1)
        started = h.clock.now()

        async def supersede():
            if resolution in ("echo", "caller", "unresolved"):
                h._cp_orphan_until = h.clock.now() + 1

        async def resolve(seconds):
            if resolution == "echo":
                h._cp_orphan_until = 0
            elif resolution == "caller":
                h._cp_on_caller_turn()

        h.clock.on_wait = resolve
        h._cp_supersede_playback = supersede
        h._cp_play_reengagement = AsyncMock(return_value=True)
        survived = await h._cp_prepare_route(h._cp_caller_turns)
        assert survived is (resolution in ("quiet", "echo"))
        h._cp_play_reengagement.assert_not_awaited()
        if resolution == "quiet":
            elapsed = h.clock.now() - started
            assert elapsed == 0
        if resolution == "echo":
            assert h.clock.now() > started

    for resolution in ("quiet", "echo", "caller", "unresolved"):
        await check(resolution)


async def _routing_leg(make_leg, lifecycle_leg):
    leg = await lifecycle_leg(make_leg)
    leg.h.assistant_config = COORDINATOR
    leg.h._launch_control_decision = type(leg.h)._launch_control_decision.__get__(leg.h)
    leg.h._cp_spawn_control_tail = type(leg.h)._cp_spawn_control_tail.__get__(leg.h)
    return leg


async def _routing_spoken_leg(make_leg, lifecycle_leg):
    leg = await _routing_leg(make_leg, lifecycle_leg)
    leg.h._cp_play_reengagement = type(leg.h)._cp_play_reengagement.__get__(leg.h)
    leg.h._cp_synthesize_reengagement = AsyncMock(return_value=SynthesizedSpeech(b"\x02\x00" * 1200, ()))
    return leg


async def _routing_read_catalog(leg, monkeypatch, result_text):
    del leg.h._cp_spawn_tool_call
    offered = await offer_integrations(leg.dispatcher, [SEARCH_SERVICES], monkeypatch)
    if leg.name == "web":
        leg.h.tools = classify_tools(offered)
    else:
        leg.h.tools_executor.tools = classify_tools(offered)
    assert SEARCH_SERVICES.name in leg.h._cp_tools.names
    assert SEARCH_SERVICES.name not in leg.h._cp_tools.writes
    assert leg.dispatcher.offered_tools
    vendor = AsyncMock(return_value=IntegrationOutcome.read(result_text))
    monkeypatch.setattr("src.handlers.call_helpers.tool_dispatch.dispatch_integration_tool", vendor)
    return vendor


def _routing_audio_bytes(leg):
    if leg.name == "web":
        payloads = [
            c.args[0]["audio"] for c in leg.h.send_to_browser.call_args_list if c.args[0].get("type") == "audio"
        ]
    else:
        payloads = [c.args[1] for c in leg.h.telephony.send_audio.call_args_list]
    return sum(len(base64.b64decode(payload)) for payload in payloads)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("arrival", ["duplicate-before-action-settles", "duplicate-after-action-settles"])
async def test_parity_route_and_side_action_settle_once_in_each_completion_order(
    make_leg,
    arrival,
    lifecycle_leg,
    db_session,
    withdrawn_callback,
):
    leg = await _routing_spoken_leg(make_leg, lifecycle_leg)
    h = leg.h
    actions = control_plane_module.SideActionEnum
    seed_callback(h, "2099-01-02T12:00:00+00:00|")
    callbacks = ["2099-01-02T12:00:00+00:00|"]
    dispatched, release = asyncio.Event(), asyncio.Event()

    async def cancel_callback():
        assert callbacks == ["2099-01-02T12:00:00+00:00|"]
        dispatched.set()
        await release.wait()
        callbacks.clear()
        return True

    h._cp_drop_callback = AsyncMock(side_effect=cancel_callback)
    question = "Отмените перезвон и соедините с продажами: нужны тринадцать лицензий"
    h._cp_on_accepted_caller_turn()
    await h._cp_commit_caller_turn(question, TurnPlacementEnum.NEW_TURN, None, False)
    response_id = "resp_route_with_cancel"
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
    done = _lifecycle_done(response_id, "")
    done["response"]["output"] = []
    done["control"] = {
        "action": ControlAction.ROUTE,
        "target": D_REF.model_dump(mode="json"),
        "actions": [actions.CANCEL_CALLBACK],
        "intent": "other",
        "callback": ExtractedCallback(
            request_turn=0,
            request_state=CallbackRequestEnum.WITHDRAWN,
            destination=CallbackDestinationEnum.UNCHANGED,
        ).model_dump(mode="json"),
    }
    try:
        await _lifecycle_event(leg, done)
        await asyncio.wait_for(dispatched.wait(), 2)
        assert callbacks == ["2099-01-02T12:00:00+00:00|"]
        assert _routing_audio_bytes(leg) == 0
        if arrival == "duplicate-before-action-settles":
            await _lifecycle_event(leg, done)
        release.set()
        await h._cp_await_tail()
        if arrival == "duplicate-after-action-settles":
            await _lifecycle_event(leg, done)
            await h._cp_await_tail()
        assert callbacks == []
        h._cp_drop_callback.assert_awaited_once()
        withdrawn_callback.assert_not_awaited()
        assert leg.active_name == SALES.name and leg.transfer_count == 1
        spoken = [m.content for m in h.state.messages if m.speaker is SpeakerEnum.ASSISTANT]
        confirmation = h._cp_spoken_line(control_plane_module.SpokenLineEnum.CALLBACK_CANCELLED)
        assert spoken == [confirmation]
        assert _routing_audio_bytes(leg) == (2400 if leg.name == "web" else 1200)
        assert len(leg.session_updates()) == 1
        await _assert_lifecycle_history(
            leg,
            db_session,
            [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages],
        )
    finally:
        release.set()
        await h._cp_await_tail()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_speech_during_dispatched_side_action_finishes_write_without_old_route(
    make_leg,
    lifecycle_leg,
    db_session,
    withdrawn_callback,
):
    leg = await _routing_spoken_leg(make_leg, lifecycle_leg)
    h = leg.h
    actions = control_plane_module.SideActionEnum
    seed_callback(h, "2099-01-02T12:00:00+00:00|")
    callbacks = ["2099-01-02T12:00:00+00:00|"]
    dispatched, finish_write = asyncio.Event(), asyncio.Event()

    async def cancel_callback():
        dispatched.set()
        await finish_write.wait()
        assert callbacks == ["2099-01-02T12:00:00+00:00|"]
        callbacks.clear()
        return True

    h._cp_drop_callback = AsyncMock(side_effect=cancel_callback)
    h._cp_on_accepted_caller_turn()
    await h._cp_commit_caller_turn("Отмените перезвон и соедините с продажами", TurnPlacementEnum.NEW_TURN, None, False)
    response_id = "resp_cancel_then_route"
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
    done = _lifecycle_done(response_id, "")
    done["response"]["output"] = []
    done["control"] = {
        "action": ControlAction.ROUTE,
        "target": D_REF.model_dump(mode="json"),
        "actions": [actions.CANCEL_CALLBACK],
        "intent": "other",
        "callback": ExtractedCallback(
            request_turn=0,
            request_state=CallbackRequestEnum.WITHDRAWN,
            destination=CallbackDestinationEnum.UNCHANGED,
        ).model_dump(mode="json"),
    }
    try:
        await _lifecycle_event(leg, done)
        await asyncio.wait_for(dispatched.wait(), 2)
        caller_before = [m.content for m in h.state.messages if m.speaker is SpeakerEnum.CALLER]
        h.provider_ws.send.reset_mock()
        await h._cp_leg_speech_started()
        await h._cp_leg_speech_stopped()
        finish_write.set()
        await h._cp_await_tail()
        assert callbacks == []
        h._cp_drop_callback.assert_awaited_once()
        withdrawn_callback.assert_not_awaited()
        assert [m.content for m in h.state.messages if m.speaker is SpeakerEnum.CALLER] == caller_before
        assert leg.active_name == COORDINATOR.name and leg.transfer_count == 0
        assert leg.session_updates() == [] and not leg.reply_driven()
        assert not any(SALES.name in m.content for m in h.state.messages if m.speaker is SpeakerEnum.ASSISTANT)
        await _assert_lifecycle_history(
            leg,
            db_session,
            [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages],
        )
    finally:
        finish_write.set()
        await h._cp_await_tail()
