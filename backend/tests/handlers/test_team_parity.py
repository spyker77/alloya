import asyncio
import base64
import contextlib
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import orjson
import pytest
from pydantic_ai.usage import RunUsage
from sqlalchemy import select
from tests.handlers._factories import DrivenClock
from tests.handlers._parity import (
    B_ID,
    B_REF,
    BOOK,
    C_ID,
    C_REF,
    COORDINATOR,
    D_ID,
    D_REF,
    FOREIGN,
    SALES,
    SPECIALIST,
    _assert_lifecycle_history,
    _lifecycle_leg,
)
from tests.handlers._parity import TEAM_LEG_IDS as LEG_IDS
from tests.handlers._parity import TEAM_LEGS as LEGS
from tests.handlers._replay import _lifecycle_audio, _lifecycle_done, _lifecycle_event, _Tape
from tests.handlers._tool_catalog import offer_integrations

from src.ai.agents.control_agent import ControlAction
from src.ai.control import CONTROL_TIMEOUT, ControlOutcome
from src.ai.prompt_assembler import ROUTING_DISABLED_INSTRUCTION
from src.enums.telephony import SpeakerEnum, TurnPlacementEnum
from src.handlers import call as call_module
from src.handlers.call_helpers import control_plane as control_plane_module
from src.handlers.call_helpers.caller_turn_engine import ReplyKindEnum, RequestReply
from src.handlers.call_helpers.constants import AUDIO, LIMITS, TIMEOUTS
from src.handlers.call_helpers.lines import PROVIDER_STALLED_LINE
from src.handlers.call_helpers.messages import MessageBuilder
from src.handlers.call_helpers.realtime_provider import YandexRealtimeProvider
from src.handlers.call_helpers.response_output import CUT_MARKER, TurnVerdictEnum
from src.handlers.call_helpers.tool_classification import NO_TOOLS, ToolClassification, classify_tools
from src.handlers.call_helpers.tool_dispatch import file_search_realtime
from src.handlers.call_helpers.write_ledger import write_key
from src.integrations.base import IntegrationOutcome
from src.integrations.yclients.tools import SEARCH_SERVICES
from src.models.message import Message

_CONFIG_BY_ID = {B_ID: SPECIALIST, C_ID: FOREIGN, D_ID: SALES}


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize(
    "transcript,filtered_by",
    [
        ("", "empty"),
        ("  ", "empty"),
        ("э", "junk"),
        ("...", "junk"),
        ("Здравствуйте, чем могу помочь?", "self_echo"),
        ("Какой у вас адрес?", "duplicate"),
    ],
    ids=["empty", "blank", "filler", "punctuation", "self-echo", "duplicate"],
)
async def test_a_transcript_the_filters_drop_never_leaves_a_team_reply_held(make_leg, transcript, filtered_by):
    leg = make_leg()
    h = leg.h
    if filtered_by == "self_echo":
        h._cp_self_speech = transcript
    if filtered_by == "duplicate":
        h.state.messages.append(MessageBuilder.caller_message(transcript))
    h.turn.routing_pending = True
    h._cp_control_turn = -1

    await h._cp_ingest_caller_transcript(transcript)

    assert h.turn.routing_pending is False
    assert not any(m.speaker is SpeakerEnum.CALLER and m.content == transcript for m in h.state.messages[1:])


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_routing_releases_a_healthy_answer_before_drained_accounting(make_leg, monkeypatch):
    clock = DrivenClock()
    clock.advance(1)
    leg = make_leg(clock=clock)
    h = leg.h
    h.realtime = YandexRealtimeProvider()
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
        "decide_action",
        AsyncMock(return_value=ControlOutcome(ControlAction.STAY, None, RunUsage(input_tokens=20, output_tokens=3))),
    )
    async with asyncio.timeout(2):
        h._launch_control_decision(h.state.messages)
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


@pytest.fixture(autouse=True)
def _patch_swap_leaves(monkeypatch):
    # _apply_route loads the target through CallService inside a db_context; return our in-memory roster instead.
    async def _load(assistant_id, workspace_id):
        return _CONFIG_BY_ID.get(assistant_id)

    monkeypatch.setattr(
        control_plane_module,
        "CallService",
        lambda db: SimpleNamespace(load_assistant_config=AsyncMock(side_effect=_load)),
    )
    monkeypatch.setattr("src.handlers.call.persist_call_record", AsyncMock())  # telephony config-history db write


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_handoff_speaks_the_validated_target_before_switching(make_leg):
    leg = make_leg()
    leg.h.clock = DrivenClock()
    announced_by = []

    async def speak(text):
        announced_by.append((leg.active_name, text))
        return True

    leg.h._cp_play_reengagement = AsyncMock(side_effect=speak)
    await leg.route(B_REF)

    assert announced_by == [("Координатор", "С вами продолжит Техподдержка.")]
    assert leg.active_name == "Техподдержка"


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_cancelled_announcement_never_switches_assistant(make_leg):
    leg = make_leg()
    leg.h.clock = DrivenClock()

    async def cancel(text):
        leg.h._cp_on_caller_turn()
        leg.h.state.messages.append(MessageBuilder.caller_message("Нет, не переводите. Скажите адрес."))
        return False

    leg.h._cp_play_reengagement = AsyncMock(side_effect=cancel)
    await leg.route(B_REF)

    assert leg.active_name == "Координатор"
    assert leg.transfer_count == 0
    assert not leg.reply_pending


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_route_preparation_excludes_new_native_replies_and_watchdog_redrives(make_leg):
    leg = make_leg()
    leg.h.clock = DrivenClock()
    leg.h.clock.advance(1)
    leg.h._cp_record_response_usage = AsyncMock()
    leg.h._cp_owe_the_caller()
    old_reply = "К сожалению, таких сведений у меня нет"

    async def announce(text):
        for event in [
            {"type": "response.created", "response": {"id": "late-native"}},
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

    leg.h._cp_play_reengagement = AsyncMock(side_effect=announce)
    await leg.route(B_REF)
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


# 1. single handoff A→B: the swap actually happens, is announced, and the new assistant is driven to answer
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_single_handoff_swaps_announces_and_drives_reply(make_leg):
    leg = make_leg()

    await leg.route(B_REF)

    assert leg.active_name == "Техподдержка"  # the active assistant is now the specialist (REAL swap ran)
    assert leg.transfer_count == 1
    assert leg.handoff_announced() is True  # web browser event / telephony transcript line
    assert leg.routed_this_utterance is True  # loop guard armed for the rest of this utterance
    assert leg.reply_driven() is False  # the reply is DEFERRED — not raced against the swap's session.update
    assert leg.reply_pending is True

    await leg.session_updated()  # provider ACKs the new session → NOW drive the specialist's first reply
    assert leg.reply_driven() is True
    assert leg.reply_pending is False


# 2. a target on ANOTHER team is rejected — never swap to someone outside the roster
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_cross_team_target_rejected(make_leg):
    leg = make_leg()

    await leg.route(C_REF)  # C belongs to FOREIGN_TEAM

    assert leg.active_name == "Координатор"  # no swap
    assert leg.transfer_count == 0
    assert leg.handoff_announced() is False


# 3. transfer budget exhausted → the route is dropped, but the caller is NOT stranded: the call sticks with A
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_budget_exhausted_sticks_with_current_assistant(make_leg):
    leg = make_leg()
    leg.h.transfer_count = LIMITS.MAX_TRANSFERS_PER_CALL  # cap already hit

    await leg.route(B_REF)

    assert leg.active_name == "Координатор"  # no swap
    assert leg.transfer_count == LIMITS.MAX_TRANSFERS_PER_CALL  # unchanged
    assert leg.ended is False  # graceful stickiness, not a dead/stranded call


# 4. a route classified while the caller is mid-utterance defers entirely (re-decided once they stop)
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_route_deferred_while_caller_speaking(make_leg):
    leg = make_leg()
    leg.set_caller_speaking(True)

    await leg.route(B_REF)

    assert leg.active_name == "Координатор"  # no swap over a talking caller
    assert leg.transfer_count == 0
    assert leg.reply_driven() is False
    assert leg.routed_this_utterance is False  # must re-decide once the utterance completes


# 5. one transfer per utterance: after a swap, a growing-prefix increment of the SAME utterance can't re-route
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_one_transfer_per_utterance(make_leg):
    leg = make_leg()
    await leg.route(B_REF)
    assert leg.routed_this_utterance is True

    leg.h._last_control_caller_msg = "переведите на"
    leg.h._launch_control_decision([MessageBuilder.caller_message("переведите на техподдержку пожалуйста")])
    assert leg.h._control_task is None  # same utterance, already routed → no second decision launched

    leg.h._launch_control_decision([MessageBuilder.caller_message("а ещё вопрос по оплате")])
    assert leg.routed_this_utterance is False  # a genuinely new utterance re-opens routing
    assert leg.h._control_task is not None
    leg.h._cancel_pending_control()  # neutralized decide_action would return STAY; don't leak the task


# 6. drain-before-swap: DELETED. It mocked _cp_drain_playback + _cp_swap — the two methods under test — and then
# asserted that Python ran two adjacent awaits top-to-bottom. Green by construction; it could not fail on real drift.


# 7. conversation history is carried across the swap — the specialist inherits the caller's already-asked question
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_history_preserved_across_swap(make_leg):
    leg = make_leg()
    leg.seed_history()
    before = leg.message_count()

    await leg.route(B_REF)

    assert leg.active_name == "Техподдержка"
    assert leg.message_count() >= before  # the swap never WIPES the transcript (new assistant has context)
    assert leg.h.state.messages[0].content == "хочу узнать про скидку на годовой тариф"


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_route_is_cancelled_when_caller_speaks_during_supersede(make_leg):
    leg = make_leg()

    async def _drain_then_caller_speaks() -> None:
        leg.set_caller_speaking(True)  # caller barges in while the coordinator's line drains

    leg.h._cp_supersede_playback = AsyncMock(side_effect=_drain_then_caller_speaks)

    await leg.route(B_REF)
    await leg.session_updated()

    assert leg.active_name == "Координатор"
    assert leg.transfer_count == 0
    assert leg.reply_pending is False
    assert leg.reply_driven() is False


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_failed_swap_reconnects_instead_of_parking_recovery_forever(make_leg):
    leg = make_leg()
    leg.h.clock = DrivenClock()
    leg.h._cp_push_active_config = AsyncMock(side_effect=ConnectionError("session push failed"))

    await leg.route(B_REF)

    assert leg.active_name == "Техподдержка"
    assert leg.h._reconnect_requested is True
    assert leg.h._cp_swap_settling is False
    assert leg.reply_pending is False
    assert not leg.handoff_announced()
    leg.h.provider_ws.close.assert_awaited_once()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_swap_recovery_answers_the_question_before_the_handoff_line(make_leg, monkeypatch):
    leg = make_leg()
    leg.h.clock = DrivenClock()
    question = "Что делать с ошибкой семнадцать?"
    leg.h._cp_on_caller_turn()
    leg.h.state.messages.append(MessageBuilder.caller_message(question))

    async def speak(text):
        leg.h.state.messages.append(MessageBuilder.assistant_message(text))
        return True

    leg.h._cp_play_reengagement = AsyncMock(side_effect=speak)
    leg.h._cp_push_active_config = AsyncMock(side_effect=ConnectionError("session push failed"))
    await leg.route(B_REF)
    replacement = AsyncMock()
    replacement.state.name = "OPEN"
    monkeypatch.setattr(control_plane_module, "connect_realtime_ws", AsyncMock(return_value=replacement))
    await leg.h._cp_reconnect_session()

    commands = [orjson.loads(c.args[0]) for c in replacement.send.call_args_list]
    assert leg.h.provider_ws is replacement
    assert any(c.get("type") == "response.create" for c in commands)
    assert any(question in orjson.dumps(c).decode() for c in commands if c.get("type") == "conversation.item.create")
    assert "Техподдержка" in next(c["session"]["instructions"] for c in commands if c["type"] == "session.update")


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_reconnected_history_survives_a_later_handoff(make_leg, monkeypatch):
    leg = make_leg()
    leg.h.state.messages = [
        MessageBuilder.caller_message("Я Сергей из Северстроя, нужно тринадцать лицензий"),
        MessageBuilder.assistant_message("Одна лицензия стоит три тысячи двести рублей"),
        MessageBuilder.caller_message("Поправлю: Андрей, четырнадцать лицензий"),
    ]
    replacement = AsyncMock()
    replacement.state.name = "OPEN"
    monkeypatch.setattr(control_plane_module, "connect_realtime_ws", AsyncMock(return_value=replacement))

    await leg.h._cp_reconnect_session()
    await leg.route(B_REF)
    await leg.session_updated()

    commands = [orjson.loads(c.args[0]) for c in replacement.send.call_args_list]
    instructions = [c["session"]["instructions"] for c in commands if c["type"] == "session.update"][-1]
    conversation = "\n".join(
        c["item"]["content"][0]["text"] for c in commands if c["type"] == "conversation.item.create"
    )
    assert leg.active_name == "Техподдержка"
    assert "Северстроя" not in instructions
    assert "Клиент: Я Сергей из Северстроя, нужно тринадцать лицензий" in conversation
    assert "Клиент: Поправлю: Андрей, четырнадцать лицензий" in conversation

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
    expected_history = "\n".join(
        f"{'Клиент' if message.speaker is SpeakerEnum.CALLER else 'Ассистент'}: {message.content}"
        for message in leg.h.state.messages
        if message.speaker in (SpeakerEnum.CALLER, SpeakerEnum.ASSISTANT)
    )
    second = AsyncMock()
    second.state.name = "OPEN"
    monkeypatch.setattr(control_plane_module, "connect_realtime_ws", AsyncMock(return_value=second))

    await leg.h._cp_reconnect_session()

    restored = [
        payload["item"]["content"][0]["text"]
        for call in second.send.await_args_list
        if (payload := orjson.loads(call.args[0]))["type"] == "conversation.item.create"
    ]
    assert restored[0] == (
        f"{control_plane_module.CONTEXT_PREFIX} {control_plane_module.RECONNECT_SUMMARY_PREAMBLE}\n{expected_history}"
    )
    assert leg.h.provider_ws is second
    replacement.close.assert_awaited_once()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("boundary", ["bridge", "connect"])
@pytest.mark.parametrize("hangup", [False, True])
async def test_parity_reconnect_uses_current_caller_state_after_waits(make_leg, boundary, hangup, monkeypatch):
    leg = make_leg()
    h = leg.h
    h._cp_on_caller_turn()
    h.state.messages.append(MessageBuilder.caller_message("Я Сергей, тринадцать лицензий"))
    correction = "Поправлю: Андрей, четырнадцать лицензий"
    replacement = AsyncMock()
    replacement.state.name = "OPEN"

    def change_caller_state():
        if hangup:
            h.state.finalized = True
        else:
            h._cp_on_caller_turn()
            h.state.messages.append(MessageBuilder.caller_message(correction))

    async def speak(text):
        if boundary == "bridge":
            change_caller_state()
        return True

    async def connect(url, headers):
        if boundary == "connect":
            change_caller_state()
        return replacement

    h._cp_play_reengagement = AsyncMock(side_effect=speak)
    monkeypatch.setattr(control_plane_module, "connect_realtime_ws", connect)

    await h._cp_reconnect_session()

    sent = [orjson.loads(call.args[0]) for call in replacement.send.await_args_list]
    if hangup:
        assert h.provider_ws is not replacement
        assert not any(event["type"] == "response.create" for event in sent)
        if boundary == "connect":
            replacement.close.assert_awaited_once()
    else:
        restored = [
            event["item"]["content"][0]["text"] for event in sent if event["type"] == "conversation.item.create"
        ]
        assert correction in restored[0]
        assert correction in restored[-1]
        assert "тринадцать" not in restored[-1]
        assert any(event["type"] == "response.create" for event in sent)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_reconnect_does_not_redrive_an_already_heard_answer(make_leg, create_call, monkeypatch):
    leg = await _lifecycle_leg(make_leg, create_call, monkeypatch)
    h = leg.h
    question = "Какой у вас адрес?"
    answer = "Наш адрес — улица Лесная, дом пять."
    h._cp_on_caller_turn()
    await h._cp_commit_caller_turn(question, TurnPlacementEnum.NEW_TURN)
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_answered"}})
    await _lifecycle_event(leg, _lifecycle_audio("resp_answered"))
    await _lifecycle_event(leg, _lifecycle_done("resp_answered", answer))
    await h._cp_await_tail()
    assert h._cp_answered_turn == h._cp_caller_turns
    assert any(message.content == answer for message in h.state.messages)
    replacement = _Tape([])
    monkeypatch.setattr(control_plane_module, "connect_realtime_ws", AsyncMock(return_value=replacement))

    await h._cp_reconnect_session()

    assert h.provider_ws is replacement
    assert h._cp_answered_turn == h._cp_caller_turns
    assert not any(event["type"] == "response.create" for event in replacement.sent)
    restored = "\n".join(
        event["item"]["content"][0]["text"] for event in replacement.sent if event["type"] == "conversation.item.create"
    )
    assert question in restored and answer in restored
    h.clock.advance(TIMEOUTS.PROVIDER_QUIET_DEADLINE + 1)
    await h._cp_tick_response_debt()
    assert not any(event["type"] == "response.create" for event in replacement.sent)
    assert not h._reconnect_requested


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_failed_history_restore_closes_the_unadopted_session(make_leg, monkeypatch):
    leg = make_leg()
    leg.h._cp_send_reconnect_config = AsyncMock()
    leg.h._cp_on_reopen_failure = AsyncMock()
    replacement = AsyncMock()
    replacement.state.name = "OPEN"
    replacement.send.side_effect = ConnectionError("history send failed")
    monkeypatch.setattr(control_plane_module, "connect_realtime_ws", AsyncMock(return_value=replacement))

    await leg.h._cp_reconnect_session()

    assert leg.h.provider_ws is None
    leg.h._cp_on_reopen_failure.assert_awaited_once()
    replacement.close.assert_awaited_once()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_queued_control_tail_never_consumes_a_later_turns_decision(make_leg):
    leg = make_leg()
    leg.h._cp_tail_lock = asyncio.Lock()
    async with leg.h._cp_tail_lock:
        leg.h._cp_spawn_control_tail(False, True, None, TurnVerdictEnum.COMPLETE, "Секунду, пожалуйста")
        leg.h._cp_on_caller_turn()
        decision = ControlOutcome(action=ControlAction.ROUTE, target=B_REF, usage=None)
        pending = asyncio.get_running_loop().create_future()
        pending.set_result(decision)
        leg.h._control_task = pending
    await leg.h._cp_await_tail()

    assert leg.active_name == "Координатор"
    assert leg.h._control_task is pending


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_failed_announcement_recovers_without_claiming_a_handoff(
    make_leg,
    create_call,
    db_session,
    monkeypatch,
):
    leg = await _routing_spoken_leg(make_leg, create_call, monkeypatch)
    h = leg.h
    question = "Помогите с ошибкой семнадцать"
    h._cp_on_caller_turn()
    await h._cp_commit_caller_turn(question, TurnPlacementEnum.NEW_TURN)
    h._cp_mark_turn_answered(h._cp_caller_turns)
    h._cp_synthesize_reengagement.return_value = None

    await leg.route(B_REF)

    assert leg.active_name == "Координатор"
    assert leg.transfer_count == 0
    commands = leg.forced_steering()
    assert len(commands) == 1
    assert commands[0]["response"]["tool_choice"] == "none"
    assert h._cp_owed_since > 0
    assert h._cp_answered_turn != h._cp_caller_turns
    assert _routing_audio_bytes(leg) == 0
    offset = 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None
    await _assert_lifecycle_history(leg, db_session, [(question, offset, None)])

    failure = commands[0]["response"]["instructions"].partition("«")[2].partition("»")[0]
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
    assert h._cp_answered_turn == h._cp_caller_turns
    assert not h._cp_continuation_expected
    assert len(leg.forced_steering()) == 1
    if leg.name == "web":
        assert not leg.handoff_announced()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("at_cap", [False, True])
async def test_parity_route_failure_is_terminal_until_a_new_caller_revision(
    make_leg,
    at_cap,
    create_call,
    db_session,
    monkeypatch,
):
    leg = await _routing_spoken_leg(make_leg, create_call, monkeypatch)
    h = leg.h
    if at_cap:
        h.transfer_count = LIMITS.MAX_TRANSFERS_PER_CALL
    h._cp_on_caller_turn()
    question = "Сколько стоят тринадцать лицензий?"
    await h._cp_commit_caller_turn(question, TurnPlacementEnum.NEW_TURN)
    h._cp_continuation_expected = True
    await h._cp_keep_current_assistant()

    assert h._cp_answered_turn == h._cp_caller_turns
    assert not h._cp_continuation_expected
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
    await h._cp_commit_caller_turn("Тогда соедините с техподдержкой", TurnPlacementEnum.NEW_TURN)
    assert h._cp_answered_turn != h._cp_caller_turns
    try:
        await leg.route(B_REF)
        await leg.session_updated()
        assert leg.active_name == (COORDINATOR.name if at_cap else SPECIALIST.name)
        assert leg.transfer_count == (LIMITS.MAX_TRANSFERS_PER_CALL if at_cap else 1)
        assert leg.reply_driven() is not at_cap
        assert _routing_audio_bytes(leg) > audible
    finally:
        h._cancel_post_swap_fallback()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("start_at", ["synthesis", "playback"])
async def test_parity_route_notice_retires_responses_started_before_playback_finishes(
    make_leg,
    start_at,
    create_call,
    db_session,
    monkeypatch,
):
    leg = await _routing_spoken_leg(make_leg, create_call, monkeypatch)
    h = leg.h
    vendor = await _routing_read_catalog(leg, monkeypatch, "Стрижка — 2300 рублей.")
    h._cp_on_caller_turn()
    question = "Соедините со специалистом по стрижкам"
    await h._cp_commit_caller_turn(question, TurnPlacementEnum.NEW_TURN)
    h._cp_continuation_expected = True
    response_id = "resp_unsolicited_during_route_notice"
    started = False

    async def start_response():
        nonlocal started
        if started:
            return
        started = True
        assert h._cp_answered_turn != h._cp_caller_turns
        await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})

    async def synthesize(text):
        assert text == control_plane_module.ROUTE_UNAVAILABLE_LINE
        await start_response()
        return b"\x02\x00" * 1200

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
    assert h._cp_answered_turn == h._cp_caller_turns
    assert not h._cp_continuation_expected
    sent = [orjson.loads(call.args[0]) for call in h.provider_ws.send.await_args_list]
    assert not any(event.get("item", {}).get("type") == "function_call_output" for event in sent)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("completion", ["native-read", "narrated-read", "narrated-kb", "fallback-read"])
async def test_parity_route_terminal_reply_never_authorizes_new_tool_or_kb_work(
    make_leg,
    completion,
    create_call,
    db_session,
    monkeypatch,
):
    monkeypatch.setattr(control_plane_module.CostService, "record_chat_completion", AsyncMock())
    leg = await _routing_spoken_leg(make_leg, create_call, monkeypatch)
    h = leg.h
    price = "Стрижка — 2300 рублей."
    vendor = await _routing_read_catalog(leg, monkeypatch, price)
    backend = SimpleNamespace(
        search=AsyncMock(return_value=price),
        answer=AsyncMock(return_value=control_plane_module.KbAnswer(price)),
    )
    monkeypatch.setattr(control_plane_module, "get_knowledge_backend", lambda: backend)
    h._cp_on_caller_turn()
    question = "Сколько стоит стрижка?"
    await h._cp_commit_caller_turn(question, TurnPlacementEnum.NEW_TURN)
    if completion == "narrated-kb":
        leg.dispatcher.vector_store_id = "vs-route-terminal"
        classification = classify_tools([file_search_realtime(leg.dispatcher.vector_store_id)])
        if leg.name == "web":
            h.tools |= classification
        else:
            h.tools_executor.tools |= classification
        h._cp_launch_kb_prefetch(question)
        await h._cp_kb_prefetch
        assert h._cp_prefetched_snippets() == price
    fallback = completion == "fallback-read"
    if fallback:
        h._cp_synthesize_reengagement.return_value = None
    await h._cp_keep_current_assistant()
    audible = _routing_audio_bytes(leg)
    initial_commands = leg.forced_steering()
    assert len(initial_commands) == int(fallback)
    if fallback:
        assert initial_commands[0]["response"]["tool_choice"] == "none"
    else:
        assert audible == (2400 if leg.name == "web" else 1200)

    response_id = "resp_route_terminal_tool"
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
    done = _lifecycle_done(response_id, "")
    if completion in {"native-read", "fallback-read"}:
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
    backend.answer.assert_not_awaited()
    assert _routing_audio_bytes(leg) == audible
    offset = 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None
    expected = [(question, offset, None)]
    if not fallback:
        expected.append((control_plane_module.ROUTE_UNAVAILABLE_LINE, offset, None))
    await _assert_lifecycle_history(leg, db_session, expected)
    sent = [orjson.loads(call.args[0]) for call in h.provider_ws.send.await_args_list]
    assert not any(event.get("item", {}).get("type") == "function_call_output" for event in sent)
    if fallback:
        assert h._cp_answered_turn != h._cp_caller_turns
        assert h._cp_owed_since > 0
        assert 1 <= len(leg.forced_steering()) <= 2
        assert all(command == initial_commands[0] for command in leg.forced_steering())
    else:
        h.clock.advance(TIMEOUTS.PROVIDER_QUIET_DEADLINE + 0.1)
        await h._cp_tick_response_debt()
        assert not leg.reply_driven()
        assert h._cp_answered_turn == h._cp_caller_turns
        assert not h._reconnect_requested
        h.provider_ws.close.assert_not_awaited()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("prefetched", [False, True], ids=["no-evidence", "actual-prefetch"])
async def test_parity_empty_route_fallback_has_one_narrow_remedy_before_reconnect(
    make_leg,
    prefetched,
    create_call,
    db_session,
    monkeypatch,
):
    leg = await _routing_spoken_leg(make_leg, create_call, monkeypatch)
    h = leg.h
    question = "Сколько стоит стрижка?"
    price = "Стрижка — 2300 рублей."
    vendor = await _routing_read_catalog(leg, monkeypatch, price)
    h._cp_on_caller_turn()
    await h._cp_commit_caller_turn(question, TurnPlacementEnum.NEW_TURN)
    offset = 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None
    expected = [(question, offset, None)]
    if prefetched:
        arguments = {"query": "стрижка"}
        selection = AsyncMock(
            return_value=SimpleNamespace(
                usage=None,
                output=SimpleNamespace(tool_name=SEARCH_SERVICES.name, arguments=arguments),
            )
        )
        monkeypatch.setattr(control_plane_module.tool_intent_agent, "run", selection)
        h._cp_launch_tool_prefetch()
        await h._cp_tool_prefetch
        assert h._cp_prefetched_tool_result() == (SEARCH_SERVICES.name, price)
        selection.assert_awaited_once()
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
    assert len(initial_commands) == 1
    assert initial_commands[0]["response"]["tool_choice"] == "none"
    assert control_plane_module.ROUTE_UNAVAILABLE_LINE in initial_commands[0]["response"]["instructions"]

    for index in range(2):
        response_id = f"resp_empty_route_fallback_{index}"
        await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
        done = _lifecycle_done(response_id, "")
        done["response"]["output"] = []
        await _lifecycle_event(leg, done)
        await h._cp_await_tail()
        assert leg.forced_steering() == initial_commands * 2
        assert h._cp_answered_turn != h._cp_caller_turns
        assert h._cp_owed_since > 0
        assert not h._reconnect_requested

    h.clock.advance(TIMEOUTS.PROVIDER_QUIET_DEADLINE + 0.1)
    await h._cp_tick_response_debt()
    await h._cp_tick_response_debt()
    assert h._reconnect_requested
    h.provider_ws.close.assert_awaited_once()
    assert leg.forced_steering() == initial_commands * 2
    assert _routing_audio_bytes(leg) == 0
    assert vendor.await_count == int(prefetched)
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
        assert len([frame for frame in frames if frame.get("type") == "tool_call"]) == int(prefetched)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_interrupted_route_failure_keeps_the_new_caller_revision_owed(make_leg, create_call, monkeypatch):
    leg = await _routing_spoken_leg(make_leg, create_call, monkeypatch)
    h = leg.h
    h._cp_on_caller_turn()
    h._cp_synthesize_reengagement.return_value = b"\x02\x00" * h._cp_audio_rate * 2
    interrupted = False

    async def interrupt(*args):
        nonlocal interrupted
        if leg.name == "web" and args[0].get("type") != "audio":
            return None
        if not interrupted:
            interrupted = True
            h._cp_on_caller_turn()
            await h._cp_commit_caller_turn("Нет, я хочу поговорить с техподдержкой", TurnPlacementEnum.NEW_TURN)
        return True

    if leg.name == "web":
        h.send_to_browser.side_effect = interrupt
    else:
        h.telephony.send_audio.side_effect = interrupt
    await h._cp_keep_current_assistant()

    assert interrupted
    assert 0 < _routing_audio_bytes(leg) < h._cp_audio_rate * (4 if leg.name == "web" else 2)
    assert h._cp_owed_since > 0
    assert h._cp_answered_turn != h._cp_caller_turns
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
    monkeypatch.setattr(control_plane_module, "decide_action", decision)
    await leg.h._run_control([MessageBuilder.caller_message("Теперь хочу поговорить о цене")], False)
    assert decision.await_args.args[1] == []


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_route_resolved_after_the_caller_changed_their_mind_is_discarded(make_leg):
    leg = make_leg()

    async def delayed_decision():
        leg.h._cp_on_caller_turn()
        leg.h.state.messages.append(MessageBuilder.caller_message("Не переводите, останемся здесь"))
        return ControlOutcome(action=ControlAction.ROUTE, target=B_REF, usage=None)

    leg.h._control_task = asyncio.create_task(delayed_decision())
    await leg.h._cp_apply_control_tail(False, True, None, TurnVerdictEnum.COMPLETE, "Секунду, пожалуйста", None)

    assert leg.active_name == "Координатор"
    assert leg.transfer_count == 0


# 8b. a handoff re-arms the caller-turn state: idle clock reset + dead-turn recovery re-armed for the specialist
# (found in the live eval: without this, the idle nudge collided with the swap and the specialist's dropped first
# reply couldn't recover → caller heard silence after "соединяю со специалистом")
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_handoff_rearms_idle_and_dead_turn_recovery(make_leg):
    leg = make_leg()
    leg.h._idle_reengaged = True  # coordinator had already fired its idle check-in
    leg.h._cp_remedy_attempted = True  # ...and already spent its one dead-turn recovery

    await leg.route(B_REF)

    assert leg.active_name == "Техподдержка"
    assert leg.h._idle_reengaged is False  # specialist gets a fresh idle window (no nudge colliding with the swap)
    assert leg.h._cp_remedy_attempted is False  # specialist's dropped first reply can be re-prompted


# 9. multi-hop chain A→B→C: a specialist can hand ONWARD to a third same-team teammate
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_multi_hop_chain(make_leg):
    leg = make_leg()

    await leg.route(B_REF)  # coordinator → техподдержка
    assert leg.active_name == "Техподдержка"

    await leg.route(D_REF)  # техподдержка → продажи (onward, still same team)

    assert leg.active_name == "Продажи"
    assert leg.transfer_count == 2  # two hops counted


# 10. the transfer cap holds across a real chain: the 4th hop is refused, call sticks with the 3rd assistant
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_transfer_cap_holds_across_a_chain(make_leg):
    leg = make_leg()

    await leg.route(B_REF)  # hop 1 → Техподдержка
    await leg.route(D_REF)  # hop 2 → Продажи
    await leg.route(B_REF)  # hop 3 → Техподдержка (cap reached)
    assert leg.transfer_count == LIMITS.MAX_TRANSFERS_PER_CALL
    assert leg.active_name == "Техподдержка"

    await leg.route(D_REF)  # hop 4 → refused

    assert leg.transfer_count == LIMITS.MAX_TRANSFERS_PER_CALL  # not incremented past the cap
    assert leg.active_name == "Техподдержка"  # still the 3rd assistant — no runaway ping-pong
    assert leg.ended is False


# 11. the write ledger belongs to the CALL, so a handoff must retarget the dispatcher, never replace it
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_write_ledger_survives_a_handoff(make_leg):
    leg = make_leg()
    ledger = leg.dispatcher.ledger
    ledger.reserve(write_key("yclients_book_appointment", {"service_id": 42}), True)

    await leg.route(B_REF)

    assert leg.dispatcher.ledger is ledger
    assert leg.dispatcher.ledger.writes == 1
    assert leg.dispatcher.ctx.assistant_config.name == "Техподдержка"  # but it IS pointing at the new assistant


# 12. a route that cannot happen must SAY so — the model already promised a specialist
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_refused_route_is_audible_to_the_caller(make_leg):
    leg = make_leg()
    for _ in range(LIMITS.MAX_TRANSFERS_PER_CALL):
        await leg.route(B_REF)
        leg.h._routed_this_utterance = False
    spoken_before = leg.reengagement_lines()

    await leg.route(D_REF)  # over the cap

    assert leg.transfer_count == LIMITS.MAX_TRANSFERS_PER_CALL
    assert len(leg.reengagement_lines()) == len(spoken_before) + 1


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_cross_team_route_is_audible_to_the_caller(make_leg):
    leg = make_leg()
    spoken_before = leg.reengagement_lines()

    await leg.route(C_REF)  # C belongs to FOREIGN_TEAM

    assert leg.active_name == "Координатор"  # still refused
    assert len(leg.reengagement_lines()) == len(spoken_before) + 1


# 13. the swap window: a tool call the OUTGOING assistant authored must never run against the INCOMING
# assistant's connections. build_tools already UNIONS write classifications because the model keeps holding the
# previous tool list; entitlement needs the same treatment, and a generation is what carries it across the
# spawn→execute gap that the off-loop runner opens.
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_tool_call_authored_before_the_swap_is_never_dispatched(make_leg):
    leg = make_leg()
    leg.stub_tool_execution()
    authored_under = leg.h._cp_tool_generation()

    await leg.route(B_REF)  # the swap retargets the dispatcher onto Техподдержка's connections
    await leg.spawn_tool_call(authored_under)
    leg.dispatcher.execute_integration_tool.assert_not_awaited()
    leg.dispatcher.execute_mcp_tool.assert_not_awaited()


# 13b. ...and the guard is an epoch, not a mute: the specialist's own tool calls still run
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_tool_call_authored_after_the_swap_still_runs(make_leg):
    leg = make_leg()
    leg.stub_tool_execution()

    await leg.route(B_REF)
    await leg.spawn_tool_call(leg.h._cp_tool_generation())
    leg.dispatcher.execute_integration_tool.assert_awaited_once()


# 14. the same window on the steering side: between the swap's session.update and the provider's ack we do not
# know which instructions/tools the session holds, so nothing forces a tool_choice into it. Deferred, not spent.
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_no_forced_steering_between_the_swap_and_its_ack(make_leg):
    leg = make_leg()
    await leg.route(B_REF)
    leg.h._cancel_post_swap_fallback()  # hold the window open; the 1.5s timer must not settle it mid-assert

    await leg.dead_turn()

    assert leg.forced_steering() == []
    assert leg.h._cp_remedy_attempted is False  # deferred, so the specialist still gets its one recovery

    await leg.session_updated()
    await leg.dead_turn()

    assert leg.forced_steering() != []  # once the session is confirmed, recovery works exactly as before


# 15. the incoming assistant's MCP servers are probed WHILE the outgoing line drains, not after it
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

    assert leg.h._cp_owed_since > 0.0


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_the_greeting_owes_the_caller_on_both_legs(make_leg):
    leg = make_leg()

    leg.h._cp_owe_the_caller()

    assert leg.h._cp_owed_since > 0.0


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_audio_out_pays_the_debt_on_both_legs(make_leg):
    leg = make_leg()

    leg.h.turn.last_audio_out_monotonic = 100.0
    assert leg.h._cp_response_debt_open(armed_at=50.0) is False
    assert leg.h._cp_response_debt_open(armed_at=150.0) is True


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_wedged_session_is_reconnected_on_both_legs(make_leg):
    leg = make_leg()
    leg.h._reconnect_count = 0

    await leg.h._cp_escalate_unresponsive_session()

    assert leg.h._reconnect_requested is True


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_spent_leg_ends_rather_than_holding_a_silent_caller(make_leg):
    leg = make_leg()
    leg.h._reconnect_count = LIMITS.MAX_CONSECUTIVE_RECONNECTS
    leg.h._cp_play_reengagement = AsyncMock(return_value=True)
    leg.h._cp_apply_end = AsyncMock()

    await leg.h._cp_escalate_unresponsive_session()

    leg.h._cp_play_reengagement.assert_awaited_once_with(PROVIDER_STALLED_LINE)
    leg.h._cp_apply_end.assert_awaited_once()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_real_provider_audio_settles_the_debt_on_both_legs(make_leg):
    leg = make_leg()
    armed_at = leg.h.turn._now()

    await leg.provider_audio_reaches_caller()

    assert leg.h._cp_response_debt_open(armed_at) is False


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

    assert leg.h._cp_remedy_attempted is True


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_the_real_loop_reaches_the_greeting_rung_on_both_legs(make_leg, monkeypatch):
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
    vad = leg.spy_on_vad()
    leg.h._cp_owe_the_caller()

    loop = asyncio.create_task(leg.h._silence_monitor_loop())
    await asyncio.sleep(0.08)
    leg.h.state.finalized = True
    loop.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await loop

    vad.assert_awaited()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_barged_in_turn_is_marked_cut_on_both_legs(make_leg):
    leg = make_leg()

    await leg.caller_barges_in()

    assert leg.h.turn.was_interrupted() is True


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


async def _prefetched(value: str) -> str:
    return value


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_handoff_drops_the_previous_assistants_kb_evidence(make_leg):
    leg = make_leg()
    leg.h._cp_kb_prefetch = asyncio.create_task(_prefetched("Стрижка — 1500 ₽"))
    await asyncio.sleep(0.01)
    assert leg.h._cp_kb_has_an_answer() is True

    await leg.route(B_REF)

    assert leg.h._cp_kb_prefetch is None
    assert leg.h._cp_kb_has_an_answer() is False


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize(
    "arrival", ["old-done-first", "new-audio-first", "new-held-first", "new-done-first", "new-held-done-first"]
)
@pytest.mark.parametrize("streamed", [False, True], ids=["completion-text", "streamed-text"])
async def test_parity_interrupted_history_survives_late_completion(
    make_leg,
    arrival,
    streamed,
    create_call,
    db_session,
    monkeypatch,
):
    leg = await _lifecycle_leg(make_leg, create_call, monkeypatch)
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
    await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_started"})
    assert h.turn.was_interrupted()
    await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_stopped"})
    h._cp_on_caller_turn()
    h.clock.advance(3)
    pending = asyncio.get_running_loop().create_future()
    h._control_task = pending
    new_offset = None
    if arrival != "old-done-first":
        await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_new_2"}})
        if arrival in ("new-held-first", "new-held-done-first"):
            h.turn.routing_pending = True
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
    before = (vars(h.turn).copy(), h.turn.streamed_text(), h.caller_turn.state, h.state.response_start_offset_ms)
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
        vars(h.turn).copy(),
        h.turn.streamed_text(),
        h.caller_turn.state,
        h.state.response_start_offset_ms,
    ) == before
    assert h._control_task is pending and not pending.done()
    h._cp_spawn_control_tail.assert_not_called()
    h._cp_spawn_tool_call.assert_not_awaited()
    expected = []
    if arrival == "new-done-first":
        expected.append((new_text, None if new_offset is None else new_offset - AUDIO.OFFSET_REWIND_MS, citations))
    expected.append(
        (old_text + CUT_MARKER, 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None, citations)
    )
    await _assert_lifecycle_history(leg, db_session, expected)
    tokens = h.tokens if leg.name == "telephony" else h.state.tokens
    assert tokens.output_text == (14 if arrival in ("new-done-first", "new-held-done-first") else 7)
    pending.cancel()
    h._control_task = None


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize(
    "held,interrupted,completion,prefix",
    [
        (False, False, "full", "Сейчас уточню стоимость."),
        (False, True, "full", "Сейчас уточню стоимость."),
        (True, False, "full", "Сейчас уточню стоимость."),
        (True, True, "full", "Сейчас уточню стоимость."),
        (False, False, "metadata-only", "Сейчас уточню стоимость."),
        (False, True, "metadata-only", "Сейчас уточню стоимость."),
        (False, False, "tag-free", "Сейчас уточню стоимость."),
        (False, True, "tag-free", "Сейчас уточню стоимость."),
        (False, False, "missing", "Сейчас уточню стоимость."),
        (False, True, "missing", "Сейчас уточню стоимость."),
        (False, False, "tag-free", ""),
        (False, True, "missing", ""),
    ],
)
async def test_parity_fabricated_evidence_never_enters_heard_history(
    make_leg,
    held,
    interrupted,
    completion,
    prefix,
    create_call,
    db_session,
    monkeypatch,
):
    leg = await _lifecycle_leg(make_leg, create_call, monkeypatch)
    h = leg.h
    response_id = "resp_price_recovery_1"
    fabricated = " `<tool_result>`цена 4500`</tool_result>` Стоимость — 4500 рублей."
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
    h.turn.routing_pending = held
    await _lifecycle_event(leg, {"type": "response.output_text.delta", "response_id": response_id, "delta": prefix})
    await _lifecycle_event(leg, _lifecycle_audio(response_id))
    audible_before_leak = _routing_audio_bytes(leg)
    await _lifecycle_event(leg, {"type": "response.output_text.delta", "response_id": response_id, "delta": fabricated})
    await _lifecycle_event(leg, _lifecycle_audio(response_id))
    done = _lifecycle_done(response_id, prefix + fabricated)
    done["response"]["output"][0]["content"][0].pop("annotations")
    if completion == "metadata-only":
        done["response"]["output"] = []
    elif completion == "tag-free":
        done["response"]["output"][0]["content"][0]["transcript"] = prefix + " Стоимость — 4500 рублей."
    if interrupted:
        await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_started"})
    if completion != "missing":
        await _lifecycle_event(leg, done)
        await _lifecycle_event(leg, done)
    h.turn.routing_pending = False
    await h._cp_release_patience_now()

    assert _routing_audio_bytes(leg) == audible_before_leak
    assert bool(audible_before_leak) is not held
    expected = (
        []
        if held or not prefix
        else [
            (
                prefix + CUT_MARKER,
                2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None,
                None,
            )
        ]
    )
    if completion != "missing":
        await _assert_lifecycle_history(leg, db_session, expected)
    replacement = _Tape([])
    monkeypatch.setattr(control_plane_module, "connect_realtime_ws", AsyncMock(return_value=replacement))
    await h._cp_reconnect_session()
    assert h.provider_ws is replacement
    await _assert_lifecycle_history(leg, db_session, expected)
    restored = "\n".join(
        event["item"]["content"][0]["text"] for event in replacement.sent if event["type"] == "conversation.item.create"
    )
    if expected:
        assert restored.count(prefix + CUT_MARKER) == 1
    else:
        assert CUT_MARKER not in restored
    assert "4500" not in restored and "tool_result" not in restored
    assert "4500" not in h._build_reconnect_summary()
    tokens = h.tokens if leg.name == "telephony" else h.state.tokens
    assert tokens.output_text == (0 if completion == "missing" else 7)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("arrival", ["rejected-done-first", "admitted-done-first"])
@pytest.mark.parametrize("identified_rejected", [False, True], ids=["anonymous-B", "identified-B"])
async def test_parity_tainted_socket_rejects_unsolicited_start_without_displacing_its_answer(
    make_leg,
    arrival,
    identified_rejected,
    create_call,
    db_session,
    monkeypatch,
):
    leg = await _lifecycle_leg(make_leg, create_call, monkeypatch)
    h = leg.h
    del h._cp_spawn_control_tail
    del h._cp_spawn_tool_call
    prefix = "Сейчас уточню стоимость."
    tainted = prefix + " <tool_result>4500</tool_result> Цена — 4500 рублей."
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_admitted_A"}})
    await _lifecycle_event(
        leg, {"type": "response.output_text.delta", "response_id": "resp_admitted_A", "delta": prefix}
    )
    await _lifecycle_event(leg, _lifecycle_audio("resp_admitted_A"))
    await _lifecycle_event(
        leg,
        {"type": "response.output_text.delta", "response_id": "resp_admitted_A", "delta": tainted[len(prefix) :]},
    )
    audible = _routing_audio_bytes(leg)
    before = (vars(h.turn).copy(), h.turn.streamed_text(), h.caller_turn.state, h.state.response_start_offset_ms)
    rejected_id = "resp_unsolicited_B" if identified_rejected else None
    await _lifecycle_event(
        leg,
        {"type": "response.created", "response": {"id": rejected_id} if identified_rejected else {}},
    )
    await _lifecycle_event(
        leg,
        {"type": "response.output_text.delta", "response_id": rejected_id, "delta": "Стоимость — 4500 рублей."},
    )
    await _lifecycle_event(leg, _lifecycle_audio(rejected_id))
    assert (
        vars(h.turn).copy(),
        h.turn.streamed_text(),
        h.caller_turn.state,
        h.state.response_start_offset_ms,
    ) == before
    admitted_done = _lifecycle_done("resp_admitted_A", tainted)
    admitted_done["response"]["output"][0]["content"][0].pop("annotations")
    rejected_done = _lifecycle_done(rejected_id, "Стоимость — 4500 рублей.")
    rejected_done["response"]["output"].append(
        {"type": "function_call", "name": BOOK, "call_id": "call_rejected_B", "arguments": "{}"}
    )
    for done in (rejected_done, admitted_done) if arrival == "rejected-done-first" else (admitted_done, rejected_done):
        await _lifecycle_event(leg, done)
    await h._cp_await_tail()
    await h.tool_runner.drain()

    assert _routing_audio_bytes(leg) == audible > 0
    await _assert_lifecycle_history(
        leg,
        db_session,
        [(prefix + CUT_MARKER, 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None, None)],
    )
    assert h._reconnect_requested
    assert h._cp_answered_turn != h._cp_caller_turns
    sent = [orjson.loads(call.args[0]) for call in h.provider_ws.send.await_args_list]
    assert not any(event["type"] == "response.create" for event in sent)
    assert not any(event.get("item", {}).get("call_id") == "call_rejected_B" for event in sent)
    tokens = h.tokens if leg.name == "telephony" else h.state.tokens
    assert tokens.output_text == 14


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("arrival", ["before-next-start", "next-already-audible"])
@pytest.mark.parametrize("machinery", ["<tool_result>4500</tool_result>", '{"price":4500}'])
async def test_parity_retired_same_socket_completion_quarantines_the_next_answer(
    make_leg,
    arrival,
    machinery,
    create_call,
    db_session,
    monkeypatch,
):
    leg = await _lifecycle_leg(make_leg, create_call, monkeypatch)
    h = leg.h
    old_prefix = "Уточняю ваш вопрос."
    new_prefix = "Проверяю актуальную стоимость."
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_retired_A"}})
    await _lifecycle_event(
        leg,
        {"type": "response.output_text.delta", "response_id": "resp_retired_A", "delta": old_prefix},
    )
    await _lifecycle_event(leg, _lifecycle_audio("resp_retired_A"))
    await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_started"})
    await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_stopped"})
    h.clock.advance(3)
    if arrival == "next-already-audible":
        await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_active_B"}})
        await _lifecycle_event(
            leg,
            {"type": "response.output_text.delta", "response_id": "resp_active_B", "delta": new_prefix},
        )
        await _lifecycle_event(leg, _lifecycle_audio("resp_active_B"))
        assert h.turn.audio_forwarded
    new_offset = h.state.response_start_offset_ms
    before = _routing_audio_bytes(leg)
    late = _lifecycle_done("resp_retired_A", old_prefix + " " + machinery + " Стоимость — 4500 рублей.")
    late["response"]["output"][0]["content"][0].pop("annotations")
    await _lifecycle_event(leg, late)
    if arrival == "before-next-start":
        await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_active_B"}})
    await _lifecycle_event(
        leg,
        {"type": "response.output_text.delta", "response_id": "resp_active_B", "delta": " Стоимость — 4500 рублей."},
    )
    await _lifecycle_event(leg, _lifecycle_audio("resp_active_B"))
    done = _lifecycle_done("resp_active_B", new_prefix + " Стоимость — 4500 рублей.")
    done["response"]["output"][0]["content"][0].pop("annotations")
    await _lifecycle_event(leg, done)
    assert _routing_audio_bytes(leg) == before
    expected = [(old_prefix + CUT_MARKER, 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None, None)]
    if arrival == "next-already-audible":
        expected.append(
            (new_prefix + CUT_MARKER, new_offset - AUDIO.OFFSET_REWIND_MS if new_offset is not None else None, None)
        )
    await _assert_lifecycle_history(leg, db_session, expected)
    await h._cp_run_caller_intent(RequestReply(ReplyKindEnum.TURN, False))
    assert h._reconnect_requested
    assert not any(
        orjson.loads(call.args[0])["type"] == "response.create" for call in h.provider_ws.send.await_args_list
    )
    replacement = _Tape([])
    monkeypatch.setattr(control_plane_module, "connect_realtime_ws", AsyncMock(return_value=replacement))
    await h._cp_reconnect_session()
    assert h.provider_ws is replacement
    restored = "\n".join(
        event["item"]["content"][0]["text"] for event in replacement.sent if event["type"] == "conversation.item.create"
    )
    assert "4500" not in restored and "tool_result" not in restored
    for text, _, _ in expected:
        assert restored.count(text) == 1
    await _lifecycle_event(leg, late)
    await h._cp_run_caller_intent(RequestReply(ReplyKindEnum.TURN, False))
    assert any(event["type"] == "response.create" for event in replacement.sent)
    assert not h._reconnect_requested


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_retired_narrated_read_uses_its_original_catalog(make_leg, create_call, db_session, monkeypatch):
    leg = await _lifecycle_leg(make_leg, create_call, monkeypatch)
    h = leg.h
    tool_owner = h if leg.name == "web" else h.tools_executor
    tool_owner.tools = ToolClassification(frozenset({"lookup_old"}), frozenset(), frozenset())
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_old_catalog"}})
    h._cp_retire_response()
    tool_owner.tools = NO_TOOLS
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_new_catalog"}})
    await _lifecycle_event(leg, _lifecycle_done("resp_old_catalog", '{"name":"lookup_old","arguments":{}}'))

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
    assert h._cp_contaminated_ws is None
    assert not h._reconnect_requested


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_structured_call_does_not_legitimise_spoken_fabrication(make_leg):
    leg = make_leg()
    h = leg.h
    h._cp_spawn_control_tail = Mock()
    h._cp_spawn_tool_call = AsyncMock()
    h._cp_on_caller_turn()
    response_id = "resp_mixed_fabrication"
    text = "Сейчас уточню. <tool_result>цена 4500</tool_result> Цена — 4500 рублей."
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
    await _lifecycle_event(leg, _lifecycle_audio(response_id))
    done = _lifecycle_done(response_id, text)
    done["response"]["output"].append(
        {
            "type": "function_call",
            "name": "get_price",
            "call_id": "call_price",
            "arguments": "{}",
        }
    )

    await _lifecycle_event(leg, done)

    assert h._cp_answered_turn != h._cp_caller_turns
    assert h._cp_spawn_control_tail.call_args.args[1] is False
    assert h._cp_spawn_control_tail.call_args.args[3] is TurnVerdictEnum.FABRICATED


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("continuation", ["dead-turn", "handoff", "caller-turn"])
async def test_parity_fabricated_context_is_rebuilt_before_another_answer(make_leg, continuation, monkeypatch):
    leg = make_leg()
    h = leg.h
    h.system_message = "Ты — Координатор. Помогай по доступным фактам."
    h._cp_provider_vad_forced = True
    h._cp_spawn_control_tail = Mock()
    question = "Сколько стоит лицензия?"
    h._cp_on_caller_turn()
    h.state.messages.append(MessageBuilder.caller_message(question))
    response_id = "resp_fabricated_context"
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
    text = "<tool_result>цена 4500</tool_result> Стоимость — 4500 рублей."
    await _lifecycle_event(leg, {"type": "response.output_text.delta", "response_id": response_id, "delta": text})
    await _lifecycle_event(leg, _lifecycle_done(response_id, text))
    old = h.provider_ws

    if continuation == "handoff":
        await leg.route(B_REF)
        await leg.session_updated()
    elif continuation == "caller-turn":
        await h._cp_run_caller_intent(RequestReply(ReplyKindEnum.TURN, False))
    else:
        await h._maybe_recover_dead_turn(False, False, False, None, TurnVerdictEnum.FABRICATED, "")

    assert not any(orjson.loads(call.args[0])["type"] == "response.create" for call in old.send.await_args_list)
    assert h._reconnect_requested is True
    replacement = AsyncMock()
    replacement.state.name = "OPEN"
    monkeypatch.setattr(control_plane_module, "connect_realtime_ws", AsyncMock(return_value=replacement))
    await h._cp_reconnect_session()
    sent = [orjson.loads(call.args[0]) for call in replacement.send.await_args_list]
    assert h.provider_ws is replacement
    assert any(event["type"] == "response.create" for event in sent)
    restored = "\n".join(
        event["item"]["content"][0]["text"] for event in sent if event["type"] == "conversation.item.create"
    )
    assert question in restored
    assert "4500" not in restored and "tool_result" not in restored
    config = next(event["session"]["instructions"] for event in sent if event["type"] == "session.update")
    assert leg.active_name in config


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("identified_start", [False, True])
async def test_parity_interrupted_history_has_an_unambiguous_no_id_fallback(
    make_leg,
    identified_start,
    create_call,
    db_session,
    monkeypatch,
):
    leg = await _lifecycle_leg(make_leg, create_call, monkeypatch)
    response_id = "resp_anonymous_1" if identified_start else None
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
    await _lifecycle_event(leg, _lifecycle_audio(response_id))
    await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_started"})
    done = _lifecycle_done(None, "Сейчас расскажу.")
    await _lifecycle_event(leg, done)
    await _lifecycle_event(leg, done)
    await _assert_lifecycle_history(
        leg,
        db_session,
        [
            (
                "Сейчас расскажу." + CUT_MARKER,
                2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None,
                [{"file_id": "file-price", "filename": "Цены"}],
            )
        ],
    )
    tokens = leg.h.tokens if leg.name == "telephony" else leg.h.state.tokens
    assert tokens.output_text == 7
    leg.h._cp_spawn_control_tail.assert_not_called()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("delivery", ["unheard", "patience", "routing", "suppressed"])
async def test_parity_interrupted_unheard_content_never_enters_history(
    make_leg,
    delivery,
    create_call,
    db_session,
    monkeypatch,
):
    leg = await _lifecycle_leg(make_leg, create_call, monkeypatch)
    h = leg.h
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_unheard_1"}})
    await _lifecycle_event(
        leg,
        {"type": "response.output_text.delta", "response_id": "resp_unheard_1", "delta": "Полная неслышанная реплика."},
    )
    if delivery == "patience":
        h.turn.on_caller_transcript("я хотел бы")
        assert h.turn.patience_active()
    elif delivery == "routing":
        h.turn.routing_pending = True
    elif delivery == "suppressed":
        h.turn.suppress_as_denial()
    if delivery != "unheard":
        await _lifecycle_event(leg, _lifecycle_audio("resp_unheard_1"))
    assert not h.turn.audio_forwarded
    if delivery in ("patience", "routing"):
        assert h.turn.held_deltas
    await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_started"})
    await _lifecycle_event(leg, _lifecycle_done("resp_unheard_1", "Полная неслышанная реплика."))
    await _assert_lifecycle_history(leg, db_session, [])
    assert not h.turn.held_commit
    h._cp_spawn_control_tail.assert_not_called()
    h._cp_spawn_tool_call.assert_not_awaited()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("kind", ["response.audio.delta", "response.output_audio.delta"])
@pytest.mark.parametrize("delivery", ["stale", "suppressed", "ending", "current"])
async def test_parity_received_pcm_is_metered_once_independently_of_delivery(make_leg, kind, delivery, monkeypatch):
    leg = make_leg()
    h = leg.h
    h.realtime = YandexRealtimeProvider()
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
    resample = Mock(wraps=call_module.resample_pcm16)
    monkeypatch.setattr(call_module, "resample_pcm16", resample)
    await _lifecycle_event(leg, _lifecycle_audio("resp_meter_1", kind))
    tokens = h.tokens if leg.name == "telephony" else h.state.tokens
    assert tokens.output_audio_seconds == 1.0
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
        await h._handle_openai_message(_lifecycle_audio("resp_meter_1", kind))
        assert tokens.output_audio_seconds == 2.0
    done = _lifecycle_done("resp_meter_1", "")
    await _lifecycle_event(leg, done)
    await _lifecycle_event(leg, done)
    assert tokens.output_text == 7


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_unidentified_late_events_cannot_mutate_a_replacement(
    make_leg,
    create_call,
    db_session,
    monkeypatch,
):
    leg = await _lifecycle_leg(make_leg, create_call, monkeypatch)
    h = leg.h
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_old_1"}})
    await _lifecycle_event(leg, _lifecycle_audio("resp_old_1"))
    await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_started"})
    await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_stopped"})
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_new_2"}})
    h.turn.routing_pending = True
    await _lifecycle_event(leg, _lifecycle_audio("resp_new_2"))
    before = (vars(h.turn).copy(), h.turn.streamed_text(), h.caller_turn.state)
    await _lifecycle_event(leg, {"type": "response.output_text.delta", "delta": "Неизвестная реплика."})
    await _lifecycle_event(leg, _lifecycle_audio(None))
    await _lifecycle_event(leg, _lifecycle_done(None, "Неизвестная реплика."))
    assert (vars(h.turn).copy(), h.turn.streamed_text(), h.caller_turn.state) == before
    await _assert_lifecycle_history(leg, db_session, [])
    h._cp_spawn_control_tail.assert_not_called()
    h._cp_spawn_tool_call.assert_not_awaited()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("held", [False, True], ids=["streamed", "completed-held"])
@pytest.mark.parametrize("interrupt", [False, True], ids=["playback-drained", "playback-interrupted"])
async def test_parity_completed_playback_history_is_amended_once(
    make_leg,
    held,
    interrupt,
    create_call,
    db_session,
    monkeypatch,
):
    leg = await _lifecycle_leg(make_leg, create_call, monkeypatch)
    h = leg.h
    text = "Стоимость услуги — четыре тысячи рублей."
    response_id = "resp_completed_1"
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
    h.turn.routing_pending = held
    await _lifecycle_event(leg, _lifecycle_audio(response_id))
    done = _lifecycle_done(response_id, text)
    await _lifecycle_event(leg, done)
    if held:
        await _assert_lifecycle_history(leg, db_session, [])
        assert h.turn.held_commit.text == text
        h.clock.advance(1)
        h.turn.routing_pending = False
        await h._cp_release_patience_now()
    assert h.turn.still_reaching_the_caller()
    origin = h._cp_response_origins[response_id]
    offset = origin.history.audio_offset_ms
    citations = origin.history.citations
    assert offset == ((3000 if held else 2000) - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None)
    h.clock.advance(0.25 if interrupt else 3)
    if leg.name == "telephony":
        h.state.latest_media_timestamp += 250 if interrupt else 3000
    await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_started"})
    expected = [(text + (CUT_MARKER if interrupt else ""), offset, citations)]
    await _assert_lifecycle_history(leg, db_session, expected)
    if interrupt:
        wire = [orjson.loads(c.args[0]) for c in h.provider_ws.send.call_args_list]
        cuts = [event for event in wire if event.get("type") == "conversation.item.truncate"]
        assert cuts[-1]["item_id"] == f"item_{response_id}"
        assert cuts[-1]["audio_end_ms"] == 250
    before = (len(h.provider_ws.send.call_args_list), origin.history_sequence)
    await _lifecycle_event(leg, done)
    await h._cp_amend_interrupted_history(origin if interrupt else None)
    await _assert_lifecycle_history(leg, db_session, expected)
    assert (len(h.provider_ws.send.call_args_list), origin.history_sequence) == before
    tokens = h.tokens if leg.name == "telephony" else h.state.tokens
    assert tokens.output_text == 7


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_interrupted_history_amends_its_sequence_after_a_newer_reply(
    make_leg,
    create_call,
    db_session,
    monkeypatch,
):
    leg = await _lifecycle_leg(make_leg, create_call, monkeypatch)
    h = leg.h
    old_text = "Стоимость услуги — четыре тысячи рублей."
    new_text = "Адрес — Лесная улица, дом пять."
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_old_1"}})
    await _lifecycle_event(leg, _lifecycle_audio("resp_old_1"))
    await _lifecycle_event(leg, _lifecycle_done("resp_old_1", old_text))
    old = h._cp_response_origins["resp_old_1"]
    offset, citations = old.history.audio_offset_ms, old.history.citations
    await old.history_lock.acquire()
    try:
        onset = asyncio.create_task(_lifecycle_event(leg, {"type": "input_audio_buffer.speech_started"}))
        for _ in range(20):
            if old.retired:
                break
            await asyncio.sleep(0)
        assert old.retired
        await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_stopped"})
        await h._cp_commit_caller_turn("А где вы?", TurnPlacementEnum.NEW_TURN)
        await h._cp_commit_caller_turn("А где вы находитесь?", TurnPlacementEnum.OPEN_TURN)
        h.clock.advance(2)
        await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_new_2"}})
        await _lifecycle_event(leg, _lifecycle_audio("resp_new_2"))
        await _lifecycle_event(leg, _lifecycle_done("resp_new_2", new_text))
        new = h._cp_response_origins["resp_new_2"]
        assert new.history_sequence == 2
    finally:
        old.history_lock.release()
    await onset
    await _assert_lifecycle_history(
        leg,
        db_session,
        [
            (old_text + CUT_MARKER, offset, citations),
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
    create_call,
    db_session,
    monkeypatch,
):
    leg = await _lifecycle_leg(make_leg, create_call, monkeypatch)
    h = leg.h
    text = "Стоимость услуги — четыре тысячи рублей."
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_held_1"}})
    h.turn.routing_pending = True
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
        await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_started"})
        await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_stopped"})
        h.clock.advance(4)
        await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_new_2"}})
        h.turn.routing_pending = True
        return True

    if leg.name == "web":
        h.send_to_browser.side_effect = interrupt_delivery
    else:
        h.telephony.send_audio.side_effect = interrupt_delivery
    h.turn.routing_pending = False
    await h._cp_release_patience_now()
    assert sent == 1
    assert h._cp_active_response_id == "resp_new_2"
    assert h.turn.routing_pending and h.turn.response_in_flight
    assert not h.turn.audio_forwarded
    await _lifecycle_event(leg, done)
    await h._cp_amend_interrupted_history(h._cp_response_origins["resp_held_1"])
    await _assert_lifecycle_history(
        leg,
        db_session,
        [
            (
                text + CUT_MARKER,
                2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None,
                [{"file_id": "file-price", "filename": "Цены"}],
            )
        ],
    )


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("retire_at", ["queued", "classifier"])
async def test_parity_completion_tail_rechecks_retired_origin(make_leg, retire_at):
    leg = make_leg()
    h = leg.h
    h._cp_note_response_started("resp_tail_1")
    origin = h._cp_response_origins["resp_tail_1"]
    decision = ControlOutcome(action=ControlAction.STAY, target=None, usage=None)
    h._cp_tail_lock = asyncio.Lock()
    started = asyncio.Event()
    resume = asyncio.Event()

    async def classify():
        started.set()
        await resume.wait()
        return decision

    h._resolve_pending_control = AsyncMock(side_effect=classify)
    h._apply_control_decision = AsyncMock()
    h._maybe_recover_dead_turn = AsyncMock()
    if retire_at == "queued":
        await h._cp_tail_lock.acquire()
    task = asyncio.create_task(
        h._cp_run_control_tail(
            h._cp_caller_turns,
            False,
            False,
            None,
            TurnVerdictEnum.EMPTY,
            "",
            origin,
            h._cp_tool_generation(),
        )
    )
    if retire_at == "classifier":
        await started.wait()
    h._cp_retire_response()
    if retire_at == "queued":
        h._cp_tail_lock.release()
    resume.set()
    await task
    h._apply_control_decision.assert_not_awaited()
    h._maybe_recover_dead_turn.assert_not_awaited()
    if retire_at == "queued":
        h._resolve_pending_control.assert_not_awaited()


async def _routing_leg(make_leg, create_call, monkeypatch):
    leg = await _lifecycle_leg(make_leg, create_call, monkeypatch)
    leg.h.assistant_config = COORDINATOR
    leg.h._cp_spawn_control_tail = type(leg.h)._cp_spawn_control_tail.__get__(leg.h)
    return leg


async def _routing_spoken_leg(make_leg, create_call, monkeypatch):
    leg = await _routing_leg(make_leg, create_call, monkeypatch)
    leg.h._cp_play_reengagement = type(leg.h)._cp_play_reengagement.__get__(leg.h)
    leg.h._cp_synthesize_reengagement = AsyncMock(return_value=b"\x02\x00" * 1200)
    return leg


async def _routing_read_catalog(leg, monkeypatch, result_text):
    del leg.h._cp_spawn_tool_call
    offered = await offer_integrations(leg.dispatcher, [SEARCH_SERVICES])
    if leg.name == "web":
        leg.h.tools = classify_tools(offered)
    else:
        leg.h.tools_executor.tools = classify_tools(offered)
    assert SEARCH_SERVICES.name in leg.h._cp_tools.names
    assert SEARCH_SERVICES.name not in leg.h._cp_tools.writes
    assert leg.h._cp_read_tool_defs()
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
@pytest.mark.parametrize("arrival", ["done-before-asr", "done-before-classifier", "classifier-before-done"])
async def test_parity_route_and_side_action_settle_once_in_each_completion_order(
    make_leg,
    arrival,
    create_call,
    monkeypatch,
):
    leg = await _routing_spoken_leg(make_leg, create_call, monkeypatch)
    h = leg.h
    actions = control_plane_module.SideActionEnum
    h._mark_side_action_committed(actions.SCHEDULE_CALLBACK, "confirmed-callback")
    callbacks = ["confirmed-callback"]

    async def cancel_callback():
        assert callbacks == ["confirmed-callback"]
        callbacks.clear()
        return True

    h._cp_drop_callback = AsyncMock(side_effect=cancel_callback)
    decision = asyncio.get_running_loop().create_future()

    async def classify(*args, **kwargs):
        return await decision

    h._run_control = AsyncMock(side_effect=classify)
    await h._cp_run_caller_intent(RequestReply(ReplyKindEnum.TURN, False))
    assert leg.reply_driven()
    response_id = "resp_route_with_cancel"
    native_text = "Перезвон оставила на завтра. Тринадцать лицензий стоят пять тысяч рублей."
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
    await _lifecycle_event(leg, _lifecycle_audio(response_id))
    done = _lifecycle_done(response_id, native_text)
    if arrival == "done-before-asr":
        await _lifecycle_event(leg, done)
        await h._cp_await_tail()
    await _lifecycle_event(
        leg,
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "item_id": "item_caller_route_with_cancel",
            "transcript": "Отмените перезвон и соедините с продажами: нужны тринадцать лицензий",
        },
    )
    if arrival == "done-before-classifier":
        await _lifecycle_event(leg, done)
    assert callbacks == ["confirmed-callback"]
    assert _routing_audio_bytes(leg) == 0
    decision.set_result(ControlOutcome(ControlAction.ROUTE, D_REF, None, actions=[actions.CANCEL_CALLBACK]))
    try:
        await h._cp_await_tail()
        h._cancel_post_swap_fallback()
        if arrival == "classifier-before-done":
            await _lifecycle_event(leg, done)
            await h._cp_await_tail()
        assert callbacks == []
        h._cp_drop_callback.assert_awaited_once()
        assert leg.active_name == SALES.name
        assert leg.transfer_count == 1
        spoken = [m.content for m in h.state.messages if m.speaker is SpeakerEnum.ASSISTANT]
        confirmation = h._cp_spoken_line(control_plane_module.SpokenLineEnum.CALLBACK_CANCELLED)
        assert spoken.count(confirmation) == 1
        assert native_text not in spoken
        assert _routing_audio_bytes(leg) == (4800 if leg.name == "web" else 2400)
        commands = [orjson.loads(c.args[0]) for c in h.provider_ws.send.call_args_list]
        assert any(
            c.get("type") == "conversation.item.truncate"
            and c["item_id"] == f"item_{response_id}"
            and c["audio_end_ms"] == 0
            for c in commands
        )
        assert len(leg.session_updates()) == 1
    finally:
        h._cancel_post_swap_fallback()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("arrival", ["done-before-asr", "done-before-classifier", "classifier-before-done"])
async def test_parity_failed_route_and_empty_completion_produce_one_terminal_reply(
    make_leg,
    arrival,
    create_call,
    db_session,
    monkeypatch,
):
    leg = await _routing_spoken_leg(make_leg, create_call, monkeypatch)
    h = leg.h
    decision = asyncio.get_running_loop().create_future()

    async def classify(*args, **kwargs):
        return await decision

    h._run_control = AsyncMock(side_effect=classify)
    await h._cp_run_caller_intent(RequestReply(ReplyKindEnum.TURN, False))
    assert leg.reply_driven()
    h.provider_ws.send.reset_mock()
    response_id = "resp_failed_route"
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
    done = _lifecycle_done(response_id, "")
    done["response"]["output"] = []
    if arrival == "done-before-asr":
        await _lifecycle_event(leg, done)
        await h._cp_await_tail()
    await _lifecycle_event(
        leg,
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "item_id": "item_caller_failed_route",
            "transcript": "Сколько стоят тринадцать лицензий?",
        },
    )
    if arrival == "done-before-classifier":
        await _lifecycle_event(leg, done)
    assert _routing_audio_bytes(leg) == 0
    decision.set_result(ControlOutcome(ControlAction.STAY, None, None, failed=True))
    await h._cp_await_tail()
    if arrival == "classifier-before-done":
        await _lifecycle_event(leg, done)
        await h._cp_await_tail()
    commands = [orjson.loads(c.args[0]) for c in h.provider_ws.send.call_args_list]
    assert not any(c.get("type") == "response.create" for c in commands)
    assert leg.active_name == COORDINATOR.name
    assert leg.transfer_count == 0
    spoken = [m.content for m in h.state.messages if m.speaker is SpeakerEnum.ASSISTANT]
    assert spoken == [control_plane_module.ROUTE_UNAVAILABLE_LINE]
    assert _routing_audio_bytes(leg) == (2400 if leg.name == "web" else 1200)
    assert h._cp_answered_turn == h._cp_caller_turns
    assert not h._cp_continuation_expected
    offset = 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None
    expected = [
        ("Сколько стоят тринадцать лицензий?", offset, None),
        (control_plane_module.ROUTE_UNAVAILABLE_LINE, offset, None),
    ]
    await _assert_lifecycle_history(leg, db_session, expected)
    recovery_text = "Одна лицензия стоит 4500 рублей."
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_route_recovery"}})
    await _lifecycle_event(leg, _lifecycle_audio("resp_route_recovery"))
    await _lifecycle_event(leg, _lifecycle_done("resp_route_recovery", recovery_text))
    await h._cp_await_tail()
    await _assert_lifecycle_history(leg, db_session, expected)
    assert _routing_audio_bytes(leg) == (2400 if leg.name == "web" else 1200)
    commands = [orjson.loads(c.args[0]) for c in h.provider_ws.send.call_args_list]
    assert not any(c.get("type") == "response.create" for c in commands)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_speech_during_dispatched_side_action_finishes_write_without_old_route(
    make_leg,
    create_call,
    monkeypatch,
):
    leg = await _routing_spoken_leg(make_leg, create_call, monkeypatch)
    h = leg.h
    actions = control_plane_module.SideActionEnum
    h._mark_side_action_committed(actions.SCHEDULE_CALLBACK, "confirmed-callback")
    callbacks = ["confirmed-callback"]
    dispatched = asyncio.Event()
    finish_write = asyncio.Event()

    async def cancel_callback():
        dispatched.set()
        await finish_write.wait()
        assert callbacks == ["confirmed-callback"]
        callbacks.clear()
        return True

    h._cp_drop_callback = AsyncMock(side_effect=cancel_callback)
    h._run_control = AsyncMock(
        return_value=ControlOutcome(ControlAction.ROUTE, D_REF, None, actions=[actions.CANCEL_CALLBACK])
    )
    await h._cp_run_caller_intent(RequestReply(ReplyKindEnum.TURN, False))
    response_id = "resp_cancel_then_route"
    native_text = "Перезвон оставила на завтра. Сейчас соединю с продажами."
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
    await _lifecycle_event(leg, _lifecycle_audio(response_id))
    await _lifecycle_event(
        leg,
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "item_id": "item_caller_cancel_then_route",
            "transcript": "Отмените перезвон и соедините с продажами",
        },
    )
    early_tail = h._cp_tail_task
    try:
        await asyncio.wait_for(dispatched.wait(), 2)
        await _lifecycle_event(leg, _lifecycle_done(response_id, native_text))
        completion_tail = h._cp_tail_task
        caller_before = [m.content for m in h.state.messages if m.speaker is SpeakerEnum.CALLER]
        h.provider_ws.send.reset_mock()
        await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_started"})
        await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_stopped"})
        finish_write.set()
        await asyncio.gather(early_tail, completion_tail)
        assert callbacks == []
        h._cp_drop_callback.assert_awaited_once()
        assert [m.content for m in h.state.messages if m.speaker is SpeakerEnum.CALLER] == caller_before
        assert leg.active_name == COORDINATOR.name
        assert leg.transfer_count == 0
        assert leg.session_updates() == []
        assert not leg.reply_driven()
        spoken = [m.content for m in h.state.messages if m.speaker is SpeakerEnum.ASSISTANT]
        assert native_text not in spoken
        assert not any(SALES.name in text for text in spoken)
    finally:
        finish_write.set()
        await h._cp_await_tail()
        h._cancel_post_swap_fallback()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("completion_first", [False, True])
@pytest.mark.parametrize("route", [False, True], ids=["general-question", "sales-question"])
async def test_parity_team_audio_waits_for_authority_in_both_completion_orders(
    make_leg,
    completion_first,
    route,
    create_call,
    monkeypatch,
):
    leg = await _routing_leg(make_leg, create_call, monkeypatch)
    h = leg.h
    decision = asyncio.get_running_loop().create_future()

    async def classify(*args, **kwargs):
        return await decision

    h._run_control = AsyncMock(side_effect=classify)
    h._routed_this_utterance = True
    await h._cp_run_caller_intent(RequestReply(ReplyKindEnum.TURN, False))
    assert leg.reply_driven()
    assert h.turn.routing_pending
    text = "Цена — пять тысяч рублей." if route else "Мы работаем с девяти до восемнадцати."
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_coordinator"}})
    await _lifecycle_event(
        leg, {"type": "response.output_text.delta", "response_id": "resp_coordinator", "delta": text}
    )
    await _lifecycle_event(leg, _lifecycle_audio("resp_coordinator"))
    assert not h.turn.audio_forwarded and h.turn.held_deltas
    done = _lifecycle_done("resp_coordinator", text)
    if completion_first:
        await _lifecycle_event(leg, done)
    await h._cp_ingest_caller_transcript(
        "Нужны тринадцать лицензий, сколько стоит?" if route else "Какой у вас график?"
    )
    if not completion_first:
        await _lifecycle_event(leg, done)
    assert not any(m.speaker is SpeakerEnum.ASSISTANT and m.content == text for m in h.state.messages)
    decision.set_result(
        ControlOutcome(ControlAction.ROUTE if route else ControlAction.STAY, D_REF if route else None, None)
    )
    await h._cp_await_tail()
    assert not h.turn.routing_pending
    if route:
        assert leg.active_name == SALES.name
        assert leg.transfer_count == 1
        assert not any("пять тысяч" in m.content for m in h.state.messages)
        commands = [orjson.loads(c.args[0]) for c in h.provider_ws.send.call_args_list]
        assert any(
            c.get("type") == "conversation.item.truncate"
            and c["item_id"] == "item_resp_coordinator"
            and c["audio_end_ms"] == 0
            for c in commands
        )
        await leg.session_updated()
        await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_sales"}})
        await _lifecycle_event(leg, _lifecycle_audio("resp_sales"))
        await _lifecycle_event(leg, _lifecycle_done("resp_sales", "От десяти лицензий — три тысячи двести рублей."))
        await h._cp_await_tail()
        assert any("три тысячи двести" in m.content for m in h.state.messages)
        h._cancel_post_swap_fallback()
    else:
        assert leg.transfer_count == 0
        assert [m.content for m in h.state.messages if m.speaker is SpeakerEnum.ASSISTANT] == [text]
        await h._cp_run_caller_intent(RequestReply(ReplyKindEnum.REASK, False))
        assert not h.turn.routing_pending


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_pending_route_is_cancelled_before_the_next_transcript(make_leg, create_call, monkeypatch):
    leg = await _routing_leg(make_leg, create_call, monkeypatch)
    h = leg.h
    decision = asyncio.get_running_loop().create_future()

    async def classify(*args, **kwargs):
        return await decision

    h._run_control = AsyncMock(side_effect=classify)
    await h._cp_run_caller_intent(RequestReply(ReplyKindEnum.TURN, False))
    await h._cp_ingest_caller_transcript("Расскажите о тарифах")
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_pending"}})
    await _lifecycle_event(leg, _lifecycle_audio("resp_pending"))
    await _lifecycle_event(leg, _lifecycle_done("resp_pending", "Цена — пять тысяч рублей."))
    await asyncio.sleep(0)
    await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_started"})
    await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_stopped"})
    await h._cp_await_tail()
    assert decision.cancelled()
    assert leg.active_name == COORDINATOR.name
    assert leg.transfer_count == 0
    assert not h.turn.held_deltas
    assert not any(m.speaker is SpeakerEnum.ASSISTANT for m in h.state.messages)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_missing_asr_has_a_bounded_recovery_without_releasing_a_quote(make_leg, create_call, monkeypatch):
    leg = await _routing_leg(make_leg, create_call, monkeypatch)
    h = leg.h
    h._cp_deliver_speculation = AsyncMock(return_value=True)
    await h._cp_run_caller_intent(RequestReply(ReplyKindEnum.TURN, False))
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_no_asr"}})
    await _lifecycle_event(leg, _lifecycle_audio("resp_no_asr"))
    h.provider_ws.send.reset_mock()
    h.clock.advance(3)
    await h._cp_tick_response_debt()
    h._cp_deliver_speculation.assert_not_awaited()
    h.provider_ws.send.assert_not_awaited()
    assert h.turn.routing_pending
    h.clock.advance(6)
    await _lifecycle_event(leg, _lifecycle_audio("resp_no_asr"))
    await h._cp_tick_response_debt()
    assert h._reconnect_requested
    assert not h.turn.held_deltas and not h.turn.audio_forwarded
    h.provider_ws.close.assert_awaited_once()
    assert not any(m.speaker is SpeakerEnum.ASSISTANT for m in h.state.messages)
