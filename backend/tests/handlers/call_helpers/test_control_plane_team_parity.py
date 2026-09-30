import asyncio
import base64
import contextlib
from dataclasses import replace
from itertools import product
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import orjson
import pytest
from pydantic_ai.usage import RunUsage
from sqlalchemy import select

from src.ai.agents.control_agent import ControlAction
from src.ai.control import CONTROL_TIMEOUT, ControlOutcome
from src.ai.prompt_assembler import ROUTING_DISABLED_INSTRUCTION
from src.config import CONFIG
from src.enums.assistant import VoiceEngineEnum
from src.enums.telephony import SpeakerEnum, TurnPlacementEnum
from src.handlers import call as call_module
from src.handlers.call import PROVIDER_SESSION_CLOSED_MESSAGE
from src.handlers.call_helpers import control_plane as control_plane_module
from src.handlers.call_helpers.caller_turn_engine import CallerTurnState, ReplyKindEnum, RequestReply, ScoreEndpoint
from src.handlers.call_helpers.constants import AUDIO, LIMITS, REALTIME_WS, TIMEOUTS
from src.handlers.call_helpers.lines import PROVIDER_STALLED_LINE
from src.handlers.call_helpers.messages import MessageBuilder
from src.handlers.call_helpers.realtime_provider import CascadeProvider, YandexRealtimeProvider
from src.handlers.call_helpers.response_output import (
    ENDPOINT_UNCERTAIN_INSTRUCTIONS,
    ResponseOrigin,
    ResponsePurposeEnum,
    TurnVerdictEnum,
    endpoint_uncertain_command,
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
from src.models.message import Message
from tests._transcript import clip_recognizer
from tests.handlers._factories import DrivenClock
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
    _assert_lifecycle_history,
    _team_web_leg,
)
from tests.handlers._parity import TEAM_LEG_IDS as LEG_IDS
from tests.handlers._parity import TEAM_LEGS as LEGS
from tests.handlers._replay import _lifecycle_audio, _lifecycle_done, _lifecycle_event, _Tape
from tests.handlers._tool_catalog import offer_integrations
from tests.handlers._wire import conversation_turns, whisper_text, wire_frames

pytestmark = pytest.mark.usefixtures("team_swap_leaves", "parity_boundaries", "silent_line_synthesis")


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
        h._cp_caller_transcript.accept(transcript, transcript, ("item_duplicate", 0))
    h.turn.routing_pending = True
    h._cp_control_turn = -1

    await h._cp_ingest_caller_transcript({"transcript": transcript, "item_id": "item_duplicate"})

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
async def test_parity_a_handoff_speaks_the_validated_target_before_switching(make_leg):
    clock = DrivenClock()
    leg = make_leg(clock=clock)
    announced_by = []

    async def speak(text, source, purpose):
        announced_by.append((leg.active_name, text))
        clock.advance(2)
        return True

    leg.h._cp_play_reengagement = AsyncMock(side_effect=speak)
    await leg.route(B_REF)

    assert announced_by == [("Координатор", "С вами продолжит Техподдержка.")]
    assert leg.active_name == "Техподдержка"
    assert 2 + TIMEOUTS.ACTION_GRACE <= clock.now() < 2 + TIMEOUTS.ACTION_GRACE + TIMEOUTS.SILENCE_CHECK_INTERVAL
    assert not leg.reply_driven()
    await leg.session_updated()
    assert leg.reply_driven()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_cancelled_announcement_never_switches_assistant(make_leg):
    leg = make_leg()
    leg.h.clock = DrivenClock()

    async def cancel(text, source, purpose):
        leg.h._cp_on_caller_turn()
        leg.h.state.messages.append(MessageBuilder.caller_message("Нет, не переводите. Скажите адрес."))
        return False

    leg.h._cp_play_reengagement = AsyncMock(side_effect=cancel)
    await leg.route(B_REF)

    assert leg.active_name == "Координатор"
    assert leg.transfer_count == 0
    assert not leg.reply_pending


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_handoff_resolves_caller_input_before_switching(make_leg):
    async def check(resolution):
        clock = DrivenClock()
        leg = make_leg(clock=clock)
        h = leg.h
        if leg.name == "web" and resolution not in ("active", "confirmed"):
            return

        async def announce(text, source, purpose):
            if text != control_plane_module.ROUTE_ANNOUNCEMENT_LINE.format(name=B_REF.name):
                return True
            clock.advance(2)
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
            return True

        async def resolve(seconds):
            if resolution == "echo":
                await h._cp_void_provisional_turn(control_plane_module.WordlessReasonEnum.SELF_ECHO)
            elif resolution == "lapsed":
                await h._cp_run_caller_intents(h.caller_turn.tick())

        clock.on_wait = resolve
        h._cp_play_reengagement = AsyncMock(side_effect=announce)
        await leg.route(B_REF)

        assert leg.transfer_count == int(resolution == "echo")
        assert leg.active_name == (B_REF.name if resolution == "echo" else COORDINATOR.name)
        assert leg.handoff_announced() is (resolution == "echo")
        if resolution == "echo":
            assert (
                2 + TIMEOUTS.ACTION_GRACE <= clock.now() < 2 + TIMEOUTS.ACTION_GRACE + TIMEOUTS.SILENCE_CHECK_INTERVAL
            )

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

    async def announce(text, source, purpose):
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


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_handoff_withdraws_the_directive_the_previous_assistant_left_open(make_leg):
    leg = make_leg()
    ws = leg.h.provider_ws
    await leg.h._cp_send_provider(ws, endpoint_uncertain_command())
    [invite] = [f for f in wire_frames(ws) if whisper_text(f) == ENDPOINT_UNCERTAIN_INSTRUCTIONS]

    await leg.route(B_REF)

    assert leg.active_name == "Техподдержка"
    assert {"type": "conversation.item.delete", "item_id": invite["item"]["id"]} in wire_frames(ws)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("notice_finished", [False, True], ids=["notice-playing", "notice-finished"])
async def test_parity_a_talk_over_commit_after_a_route_repair_gets_its_own_reply(make_leg, notice_finished):
    leg = make_leg()
    ws = leg.h.provider_ws
    leg.h._cp_route_repaired_turn = leg.h._cp_caller_turns
    if notice_finished:
        leg.h.debt.answered_turn = leg.h._cp_caller_turns
    await leg.h._cp_send_provider(ws, {"type": "input_audio_buffer.commit"})
    sent_before = len(wire_frames(ws))

    assert await leg.h._cp_send_provider(ws, {"type": "response.create"}) is True

    assert wire_frames(ws)[sent_before:] == [{"type": "response.create"}]


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_single_handoff_swaps_announces_and_drives_reply(make_leg):
    leg = make_leg()

    await leg.route(B_REF)

    assert leg.active_name == "Техподдержка"
    assert leg.transfer_count == 1
    assert leg.handoff_announced() is True
    assert leg.routed_this_utterance is True
    assert leg.reply_driven() is False
    assert leg.reply_pending is True

    stages = [entry["stage"] for entry in leg.h.tape.stages()]
    assert stages == ["announcement_started", "announcement_done", "swap_done"]

    await leg.session_updated()
    assert leg.reply_driven() is True
    assert leg.reply_pending is False
    assert [entry["stage"] for entry in leg.h.tape.stages()][-1] == "destination_requested"


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_consumed_asr_preserves_the_specialist_reply(make_leg, lifecycle_leg, db_session, subtests):
    question = "Нужно тринадцать лицензий для моей сети салонов, сколько стоит одна?"
    answer = "Одна лицензия стоит 3200 рублей."
    for suffix, held, arrival in product(("", " ...", "revision"), (False, True), range(4)):
        with subtests.test(suffix=suffix, held=held, arrival=arrival):
            leg = await lifecycle_leg(make_leg)
            h = leg.h
            h.realtime = YandexRealtimeProvider()
            h.assistant_config = COORDINATOR
            h._cp_play_reengagement = type(h)._cp_play_reengagement.__get__(h)
            h._cp_synthesize_reengagement = AsyncMock(return_value=SynthesizedSpeech(b"\x02\x00" * 1200, ()))
            transcript = {
                "type": "conversation.item.input_audio_transcription.completed",
                "item_id": "item_caller_license_request",
                "transcript": question,
            }
            await _lifecycle_event(leg, transcript)
            await leg.route(D_REF)
            await leg.session_updated()
            assert leg.active_name == "Продажи"
            assert h._cp_caller_transcript.consumed == question
            await h._cp_drain_history()
            history = [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages]
            assert any(text == "С вами продолжит Продажи." for text, _, _ in history)
            audio_before = _routing_audio_bytes(leg)
            caller_turn = h._cp_caller_turns
            generation = h._cp_tool_generation()
            response_id = f"resp_specialist_{arrival}_{len(suffix)}"
            h.turn.routing_pending = held
            events = [
                {"type": "response.created", "response": {"id": response_id}},
                _lifecycle_audio(response_id),
                _lifecycle_done(response_id, answer),
            ]
            for event in events[:arrival]:
                await _lifecycle_event(leg, event)
            if held and arrival >= 2:
                assert h.turn.held_deltas
                assert _routing_audio_bytes(leg) == audio_before
                if arrival == 3:
                    assert h.turn.held_commit is not None
                    assert h.turn.held_response_done
            await _lifecycle_event(
                leg,
                {
                    **transcript,
                    "item_id": "item_cumulative_repeat",
                    "transcript": question.replace("моей сети", "моей небольшой сети")
                    if suffix == "revision"
                    else question + suffix,
                },
            )
            for event in events[arrival:]:
                await _lifecycle_event(leg, event)
            assert h._cp_caller_turns == caller_turn
            assert h._cp_tool_generation() == generation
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
            tokens = h.state.tokens if leg.name == "web" else h.tokens
            assert tokens.output_text == 7
            assert tokens.output_audio == 3
            sent = [orjson.loads(call.args[0]) for call in h.provider_ws.send.await_args_list]
            assert not any(
                event.get("type") == "conversation.item.truncate" and event.get("item_id") == f"item_{response_id}"
                for event in sent
            )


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
    leg.h._cp_on_accepted_caller_turn()
    leg.h.state.messages.append(MessageBuilder.caller_message(question))

    async def speak(text, source, purpose):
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
    conversation = [c["item"]["content"][0]["text"] for c in commands if c["type"] == "conversation.item.create"]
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
    second = AsyncMock()
    second.state.name = "OPEN"
    monkeypatch.setattr(control_plane_module, "connect_realtime_ws", AsyncMock(return_value=second))

    await leg.h._cp_reconnect_session()

    assert conversation_turns(wire_frames(second)) == expected_history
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
    replacement = AsyncMock()
    replacement.state.name = "OPEN"
    monkeypatch.setattr(control_plane_module, "connect_realtime_ws", AsyncMock(return_value=replacement))

    await h._cp_reconnect_session()

    recorded = h._cp_record_response_history.await_args
    assert recorded.args[0].content == history.content
    assert recorded.args[1] is origin
    assert h.provider_ws is replacement
    before = wire_frames(replacement)
    await _lifecycle_event(leg, _lifecycle_done("resp_cut", "Стрижка стоит две тысячи"))
    assert wire_frames(replacement) == before


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("boundary", ["bridge", "connect"])
@pytest.mark.parametrize("hangup", [False, True])
async def test_parity_reconnect_uses_current_caller_state_after_waits(make_leg, boundary, hangup, monkeypatch):
    leg = make_leg()
    h = leg.h
    h._cp_on_accepted_caller_turn()
    h.state.messages.append(MessageBuilder.caller_message("Я Сергей, тринадцать лицензий"))
    correction = "Поправлю: Андрей, четырнадцать лицензий"
    replacement = AsyncMock()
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
        assert restored == ["Я Сергей, тринадцать лицензий", correction]
        assert any(event["type"] == "response.create" for event in sent)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_reconnect_does_not_redrive_an_already_heard_answer(make_leg, lifecycle_leg, monkeypatch):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    question = "Какой у вас адрес?"
    answer = "Наш адрес — улица Лесная, дом пять."
    h._cp_on_caller_turn()
    await h._cp_commit_caller_turn(question, TurnPlacementEnum.NEW_TURN)
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_answered"}})
    await _lifecycle_event(leg, _lifecycle_audio("resp_answered"))
    await _lifecycle_event(leg, _lifecycle_done("resp_answered", answer))
    await h._cp_await_tail()
    assert h.debt.answered_turn == h._cp_caller_turns
    assert any(message.content == answer for message in h.state.messages)
    h.clock.advance(1.1)
    replacement = _Tape([])
    monkeypatch.setattr(control_plane_module, "connect_realtime_ws", AsyncMock(return_value=replacement))

    await h._cp_reconnect_session()

    assert h.provider_ws is replacement
    assert h.debt.answered_turn == h._cp_caller_turns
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
@pytest.mark.parametrize("classification_finished", [False, True])
async def test_reconnect_reclassifies_the_owed_question_before_releasing_team_audio(
    make_leg,
    classification_finished,
    lifecycle_leg,
    db_session,
    monkeypatch,
):
    leg = await _routing_spoken_leg(make_leg, lifecycle_leg)
    h = leg.h
    old_ws = h.provider_ws
    replacement = AsyncMock()
    replacement.state.name = "OPEN"
    entered, release = asyncio.Event(), asyncio.Event()
    old_entered = asyncio.Event()
    old_wait = asyncio.Event()
    h._cp_tail_lock = asyncio.Lock()
    blocked_tail = classification_finished
    if classification_finished:
        await h._cp_tail_lock.acquire()

    async def classify(*args, **kwargs):
        if h.provider_ws is old_ws:
            old_entered.set()
            if not classification_finished:
                await old_wait.wait()
            return ControlOutcome(ControlAction.ROUTE, D_REF, None)
        entered.set()
        await release.wait()
        return ControlOutcome(ControlAction.ROUTE, B_REF, None)

    h._run_control = AsyncMock(side_effect=classify)
    h._cp_play_filler = AsyncMock(return_value=False)
    monkeypatch.setattr(control_plane_module, "connect_realtime_ws", AsyncMock(return_value=replacement))
    question = "При входе ошибка семнадцать. Как её исправить?"
    h._cp_on_accepted_caller_turn()
    await h._cp_commit_caller_turn(question, TurnPlacementEnum.NEW_TURN)
    h._launch_control_decision(h.state.messages, TurnPlacementEnum.NEW_TURN)
    async with asyncio.timeout(1):
        await old_entered.wait()
    old_tail = h._cp_tail_task
    h._cp_contaminated_ws = old_ws

    try:
        await h._cp_reconnect_session()
        assert h.turn.routing_pending
        if classification_finished:
            h._cp_tail_lock.release()
            blocked_tail = False
        async with asyncio.timeout(1):
            await entered.wait()
        await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_reconnect_wrong"}})
        await _lifecycle_event(leg, _lifecycle_audio("resp_reconnect_wrong"))
        assert _routing_audio_bytes(leg) == 0
        release.set()
        await h._cp_await_tail()
        await old_tail
        assert leg.active_name == SPECIALIST.name
        assert leg.transfer_count == 1
        await leg.session_updated()
        answer = "Отключите VPN и перезапустите приложение."
        await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_reconnect_support"}})
        await _lifecycle_event(leg, _lifecycle_audio("resp_reconnect_support"))
        await _lifecycle_event(leg, _lifecycle_done("resp_reconnect_support", answer))
        await h._cp_await_tail()
        await h._cp_drain_history()
        spoken = [m.content for m in h.state.messages if m.speaker is SpeakerEnum.ASSISTANT]
        assert answer in spoken
        assert not any(SALES.name in text for text in spoken)
        assert _routing_audio_bytes(leg) > 0
        if leg.name == "telephony":
            rows = (await db_session.scalars(select(Message).where(Message.call_id == h.call.id))).all()
            assert answer in [row.content for row in rows]
        assert h.debt.answered_turn == h._cp_caller_turns
    finally:
        release.set()
        old_wait.set()
        if blocked_tail:
            h._cp_tail_lock.release()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_failed_history_restore_closes_the_unadopted_session(make_leg, monkeypatch):
    leg = make_leg()
    leg.h.state.messages.append(MessageBuilder.caller_message("Сколько стоит лицензия?"))
    leg.h._cp_send_session_config = AsyncMock()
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
    lifecycle_leg,
    db_session,
):
    leg = await _routing_spoken_leg(make_leg, lifecycle_leg)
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
    assert h.debt.owed_since > 0
    assert h.debt.answered_turn != h._cp_caller_turns
    assert _routing_audio_bytes(leg) == 0
    offset = 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None
    await _assert_lifecycle_history(leg, db_session, [(question, offset, None)])

    failure = leg.steering_directives()[0].partition("«")[2].partition("»")[0]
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
    await h._cp_commit_caller_turn(question, TurnPlacementEnum.NEW_TURN)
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
    await h._cp_commit_caller_turn("Тогда соедините с техподдержкой", TurnPlacementEnum.NEW_TURN)
    assert h.debt.answered_turn != h._cp_caller_turns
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
    lifecycle_leg,
    db_session,
    monkeypatch,
):
    leg = await _routing_spoken_leg(make_leg, lifecycle_leg)
    h = leg.h
    vendor = await _routing_read_catalog(leg, monkeypatch, "Стрижка — 2300 рублей.")
    h._cp_on_caller_turn()
    question = "Соедините со специалистом по стрижкам"
    await h._cp_commit_caller_turn(question, TurnPlacementEnum.NEW_TURN)
    h.debt.continuation_expected = True
    response_id = "resp_unsolicited_during_route_notice"
    started = False

    async def start_response():
        nonlocal started
        if started:
            return
        started = True
        assert h.debt.answered_turn != h._cp_caller_turns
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
    sent = [orjson.loads(call.args[0]) for call in h.provider_ws.send.await_args_list]
    assert not any(event.get("item", {}).get("type") == "function_call_output" for event in sent)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("completion", ["native-read", "narrated-read", "narrated-kb", "fallback-read"])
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
        assert h.debt.answered_turn != h._cp_caller_turns
        assert h.debt.owed_since > 0
        assert 1 <= len(leg.forced_steering()) <= 2
        assert all(command == initial_commands[0] for command in leg.forced_steering())
    else:
        h.clock.advance(TIMEOUTS.PROVIDER_QUIET_DEADLINE + 0.1)
        await h._cp_tick_response_debt()
        assert not leg.reply_driven()
        assert h.debt.answered_turn == h._cp_caller_turns
        assert not h._reconnect_requested
        h.provider_ws.close.assert_not_awaited()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("prefetched", [False, True], ids=["no-evidence", "actual-prefetch"])
async def test_parity_empty_route_fallback_has_one_narrow_remedy_before_reconnect(
    make_leg,
    prefetched,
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
    assert control_plane_module.ROUTE_UNAVAILABLE_LINE in leg.steering_directives()[0]

    for index in range(2):
        response_id = f"resp_empty_route_fallback_{index}"
        await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
        done = _lifecycle_done(response_id, "")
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
            await h._cp_commit_caller_turn("Нет, я хочу поговорить с техподдержкой", TurnPlacementEnum.NEW_TURN)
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
    await leg.h._start_control([MessageBuilder.caller_message("Теперь хочу поговорить о цене")], False)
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
async def test_parity_write_ledger_survives_a_handoff(make_leg):
    leg = make_leg()
    ledger = leg.dispatcher.ledger
    ledger.reserve(write_key("yclients_book_appointment", {"service_id": 42}), True)

    await leg.route(B_REF)

    assert leg.dispatcher.ledger is ledger
    assert leg.dispatcher.ledger.writes == 1
    assert leg.dispatcher.ctx.assistant_config.name == "Техподдержка"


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
async def test_parity_no_forced_steering_between_the_swap_and_its_ack(make_leg):
    leg = make_leg(clock=DrivenClock())
    await leg.route(B_REF)
    leg.h._cancel_post_swap_fallback()

    await leg.dead_turn()

    assert leg.forced_steering() == []
    assert leg.h.debt.remedy_attempted is False

    await leg.session_updated()
    leg.h.clock.advance(TIMEOUTS.PROVIDER_QUIET_DEADLINE)
    await leg.dead_turn()

    assert leg.forced_steering() != []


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
@pytest.mark.parametrize("change", ["unchanged", "announcement", "swap", "before_ack", "repeat", "socket", "store"])
async def test_composed_handoff_reuses_only_current_destination_search(make_leg, monkeypatch, search_finished, change):
    monkeypatch.setattr(CONFIG, "VOICE_ENGINE", VoiceEngineEnum.CASCADE)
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

    async def announce(_name, _turn):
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

    async def swap_and_correct(*args):
        await swap(*args)
        if change == "swap":
            h._cp_on_caller_turn()
        elif change == "socket":
            h.provider_ws = AsyncMock()
            h.provider_ws.state.name = "OPEN"

    h._cp_swap = swap_and_correct
    h._cp_on_caller_turn()
    h.state.messages.append(MessageBuilder.caller_message(question))
    await leg.route(D_REF)
    assert entered.is_set()
    adopted = change in {"unchanged", "before_ack", "repeat"}
    assert (h._cp_kb_prefetch is not None) is adopted
    if change in {"before_ack", "repeat"}:
        h._cp_on_caller_turn()
        if change == "before_ack":
            question = "Тринадцать лицензий"
        h.state.messages.append(MessageBuilder.caller_message(question))
    release.set()
    if change != "announcement":
        await leg.session_updated()
        assert await h._cp_kb_snippets(question) == f"{h._cp_vector_store_id}: {question}"
        expected = [("vs-sales", "Двенадцать, не одиннадцать. Сколько за все лицензии?")]
        if change != "unchanged":
            expected.append((h._cp_vector_store_id, question))
        assert searched == expected
    assert h._cp_kb_speculation is None


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("change", ["unchanged", "during_announcement", "during_swap", "before_ack", "socket", "store"])
async def test_handoff_adopts_only_current_target_preparation(make_leg, lifecycle_leg, db_session, monkeypatch, change):
    leg = await _routing_spoken_leg(make_leg, lifecycle_leg)
    h = leg.h
    question = "Мы юридическое лицо. Сколько за восемь лицензий?"
    reply = "За восемь лицензий — 29600 рублей в месяц."
    target = SALES.model_copy(update={"raw_system_prompt": "До цены уточни тип организации"})
    backend = SimpleNamespace(
        search=AsyncMock(return_value=reply),
        answer=AsyncMock(return_value=control_plane_module.KbAnswer(reply)),
    )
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
        dispatcher.vector_store_id = (
            ("vs-replacement" if change == "store" else "vs-sales") if dispatcher.ctx.assistant_id == D_ID else None
        )
        return dispatcher.vector_store_id is not None

    monkeypatch.setattr(type(leg.dispatcher), "check_knowledge", knowledge)
    prepared = asyncio.Event()

    async def synthesize(*args):
        prepared.set()
        return SynthesizedSpeech(b"\x10\x27" * (h._cp_audio_rate // 10), ())

    async def announce(_name, _turn):
        async with asyncio.timeout(1):
            await prepared.wait()
        if change == "during_announcement":
            h._cp_on_caller_turn()
        return True

    h._cp_synthesize_line = AsyncMock(side_effect=synthesize)
    h._cp_prepare_route = announce
    swap = h._cp_swap

    async def swap_and_correct(*args):
        await swap(*args)
        if change == "during_swap":
            h._cp_on_caller_turn()

    h._cp_swap = swap_and_correct
    h._cp_on_caller_turn()
    await h._cp_commit_caller_turn(question, TurnPlacementEnum.NEW_TURN)
    await leg.route(D_REF)
    assert prepared.is_set()
    if change == "before_ack":
        h._cp_on_caller_turn()
    elif change == "socket":
        h.provider_ws = AsyncMock()
        h.provider_ws.state.name = "OPEN"
    await leg.session_updated()
    await asyncio.sleep(0)
    if h._cp_kb_answer_task is not None:
        await h._cp_kb_answer_task
    await h._cp_drain_history()

    assert backend.answer.await_args_list[0].args[:2] == ("vs-sales", question)
    assert question in backend.answer.await_args_list[0].args[2]
    assert target.raw_system_prompt in backend.answer.await_args_list[0].args[4]
    delivered = change == "unchanged"
    assert any(message.content == reply for message in h.state.messages) is delivered
    assert (_routing_audio_bytes(leg) > 0) is delivered
    if delivered:
        assert h._cp_synthesize_line.await_args_list.count(call(reply, target)) == 1
        assert h.debt.answered_turn == h._cp_caller_turns
        assert not leg.reply_driven()
    if leg.name == "telephony":
        rows = (await db_session.execute(select(Message.content).where(Message.call_id == h.call.id))).scalars().all()
        assert (reply in rows) is delivered


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("outcome", ["waiting", "failed", "rejected"])
async def test_handoff_never_waits_for_or_speaks_unavailable_target_preparation(make_leg, monkeypatch, outcome):
    leg = make_leg()
    h = leg.h
    entered = asyncio.Event()
    cancelled = asyncio.Event()

    async def answer(*args):
        entered.set()
        if outcome == "failed":
            raise TimeoutError()
        if outcome == "rejected":
            return control_plane_module.KbAnswer(None)
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    backend = SimpleNamespace(search=AsyncMock(return_value="Факты специалиста"), answer=AsyncMock(side_effect=answer))
    monkeypatch.setattr(control_plane_module, "get_knowledge_backend", lambda: backend)
    monkeypatch.setattr(
        "src.services.knowledge.KnowledgeService.get_assistant_vector_store_id",
        AsyncMock(return_value="vs-sales"),
    )

    async def announce(_name, _turn):
        await entered.wait()
        return True

    h._cp_prepare_route = announce
    h._cp_on_caller_turn()
    h.state.messages.append(MessageBuilder.caller_message("Сколько стоят восемь лицензий?"))
    async with asyncio.timeout(2):
        await leg.route(D_REF)
    assert leg.active_name == SALES.name
    assert cancelled.is_set() is (outcome == "waiting")
    assert h._cp_kb_speculation is None
    assert _routing_audio_bytes(leg) == 0
    await leg.session_updated()
    assert leg.reply_driven()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_failed_ready_speculation_cannot_escape_the_handoff_ack(make_leg):
    leg = make_leg()
    h = leg.h
    question = "Сколько стоит лицензия?"
    h._cp_on_caller_turn()
    h.state.messages.append(MessageBuilder.caller_message(question))

    async def failed():
        raise TimeoutError()

    task = asyncio.create_task(failed())
    with pytest.raises(TimeoutError):
        await task
    h._cp_kb_speculation = task
    h._cp_kb_speculation_key = (h.provider_ws, h._cp_tool_generation(), h._cp_caller_turns, question)
    h._pending_post_swap_reply = True
    await leg.session_updated()
    await asyncio.gather(*tuple(h._caller_side_tasks or ()))
    assert leg.reply_driven()
    assert _routing_audio_bytes(leg) == 0
    assert h._cp_kb_speculation is None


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
async def test_parity_audio_out_pays_the_debt_on_both_legs(make_leg):
    leg = make_leg()

    leg.h.turn.last_audio_out_monotonic = 100.0
    assert leg.h._cp_response_debt_open(armed_at=50.0) is False
    assert leg.h._cp_response_debt_open(armed_at=150.0) is True


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_wedged_session_is_reconnected_on_both_legs(make_leg):
    leg = make_leg()
    leg.h.debt.reconnects = 0

    await leg.h._cp_escalate_unresponsive_session()

    assert leg.h._reconnect_requested is True


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("spent,changed", [(False, "socket"), (True, "socket"), (True, "caller"), (True, "assistant")])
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
        fresh = AsyncMock()
        if changed == "socket":
            h.provider_ws = fresh
        elif changed == "caller":
            h._cp_caller_turns += 1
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
    h._cp_provider_vad_forced = False
    h._cp_play_reengagement = type(h)._cp_play_reengagement.__get__(h)
    pcm = b"\x02\x00" * 1200
    provider_ws = h.provider_ws
    if leg.name == "telephony":
        h.call.call_sid = "test-recovery-room"
        h.telephony_control.terminate_call = AsyncMock(return_value=True)
    h.debt.reconnects = LIMITS.MAX_CONSECUTIVE_RECONNECTS if spent else 0
    h._cp_contaminated_ws = h.provider_ws
    h.caller_turn.state = CallerTurnState.AWAITING_REPLY
    h.caller_turn._reask_at = h.clock.now() - 1
    reached = asyncio.Event()
    release = asyncio.Event()
    send = h._cp_send_audio_chunk

    async def synthesize(text):
        if competing_at == "synthesis":
            reached.set()
            await release.wait()
        return SynthesizedSpeech(pcm, ())

    async def send_audio(chunk, rate):
        if competing_at == "playback":
            reached.set()
            await release.wait()
        return await send(chunk, rate)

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
    assert not any(orjson.loads(c.args[0])["type"] == "response.create" for c in provider_ws.send.call_args_list)
    assert h._cp_call_over is spent
    assert h._reconnect_requested is not spent
    encoded_size = len(pcm) // 2 if leg.name == "telephony" else len(pcm)
    assert _routing_audio_bytes(leg) == (encoded_size if spent else 0)
    await h._cp_drain_history()
    offset = 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None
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

    assert leg.h.debt.remedy_attempted is True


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
async def test_handoff_keeps_the_question_pending_and_prepares_the_specialists_knowledge(
    make_leg,
    lifecycle_leg,
    db_session,
    monkeypatch,
):
    leg = await _routing_spoken_leg(make_leg, lifecycle_leg)
    h = leg.h
    h._cp_prewarm_tools = AsyncMock()
    question = "Нужно девять лицензий. Сколько за одну и за все?"
    reply = "Одна лицензия — 3700 рублей, за девять — 33300 рублей в месяц."
    backend = SimpleNamespace(
        search=AsyncMock(return_value=reply),
        answer=AsyncMock(return_value=control_plane_module.KbAnswer(reply)),
    )
    monkeypatch.setattr(control_plane_module, "get_knowledge_backend", Mock(return_value=backend))

    async def knowledge(dispatcher):
        dispatcher.vector_store_id = "vs-sales" if dispatcher.ctx.assistant_id == D_ID else None
        return dispatcher.vector_store_id is not None

    monkeypatch.setattr(type(leg.dispatcher), "check_knowledge", knowledge)
    h._cp_synthesize_line = AsyncMock(return_value=h._cp_synthesize_reengagement.return_value)
    h._cp_on_caller_turn()
    await h._cp_commit_caller_turn(question, TurnPlacementEnum.NEW_TURN)

    await leg.route(D_REF)
    await h._cp_drain_history()
    assert leg.active_name == SALES.name
    assert h.debt.answered_turn != h._cp_caller_turns
    assert h._cp_pending_caller_text() == question
    assert _routing_audio_bytes(leg) > 0
    assert any(
        message.content == control_plane_module.ROUTE_ANNOUNCEMENT_LINE.format(name=SALES.name)
        for message in h.state.messages
    )

    await leg.session_updated()
    await leg.session_updated()
    assert h._cp_kb_speculation is not None
    await h._cp_kb_speculation
    backend.search.assert_awaited_once_with("vs-sales", question)
    assert backend.answer.await_args.args[:2] == ("vs-sales", question)
    assert h._cp_pending_caller_text() == question
    assert leg.reply_driven()
    assert not any(message.content == reply for message in h.state.messages)
    response_id = "resp_specialist_native_after_swap"
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
    await _lifecycle_event(leg, _lifecycle_audio(response_id))
    await _lifecycle_event(leg, _lifecycle_done(response_id, reply))
    await h._cp_await_tail()
    await h._cp_drain_history()
    assert h.state.messages[-1].content == reply
    assert h._cp_pending_caller_text() is None
    assert h.debt.answered_turn == h._cp_caller_turns
    await _assert_lifecycle_history(
        leg,
        db_session,
        [(message.content, message.audio_offset_ms, message.citations) for message in h.state.messages],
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
    expected = [("", 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None, citations)]
    if arrival == "new-done-first":
        expected.append((new_text, None if new_offset is None else new_offset - AUDIO.OFFSET_REWIND_MS, citations))
    assert h.state.messages[0].interrupted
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
    lifecycle_leg,
    db_session,
    monkeypatch,
):
    leg = await lifecycle_leg(make_leg)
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
        if held
        else [
            (
                prefix,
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
    if expected and prefix:
        assert restored.count(prefix) == 1
    else:
        assert "…" not in restored
    assert "4500" not in restored and "tool_result" not in restored
    assert "4500" not in h._build_conversation_transcript()
    tokens = h.tokens if leg.name == "telephony" else h.state.tokens
    assert tokens.output_text == (0 if completion == "missing" else 7)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("arrival", ["rejected-done-first", "admitted-done-first"])
@pytest.mark.parametrize("identified_rejected", [False, True], ids=["anonymous-B", "identified-B"])
async def test_parity_tainted_socket_rejects_unsolicited_start_without_displacing_its_answer(
    make_leg,
    arrival,
    identified_rejected,
    lifecycle_leg,
    db_session,
):
    leg = await lifecycle_leg(make_leg)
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
        [(prefix, 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None, None)],
    )
    assert h._reconnect_requested
    assert h.debt.answered_turn != h._cp_caller_turns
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
    expected = [("", 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None, None)]
    if arrival == "next-already-audible":
        expected.append((new_prefix, new_offset - AUDIO.OFFSET_REWIND_MS if new_offset is not None else None, None))
    await _assert_lifecycle_history(leg, db_session, expected)
    await h._cp_run_caller_intent(RequestReply(ReplyKindEnum.TURN, False))
    await h._cp_tick_response_debt()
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
        if text:
            assert restored.count(text) == 1
    await _lifecycle_event(leg, late)
    await h._cp_run_caller_intent(RequestReply(ReplyKindEnum.TURN, False))
    assert any(event["type"] == "response.create" for event in replacement.sent)
    assert not h._reconnect_requested


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_retired_narrated_read_uses_its_original_catalog(make_leg, lifecycle_leg, db_session):
    leg = await lifecycle_leg(make_leg)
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

    assert h.debt.answered_turn != h._cp_caller_turns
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
    h._cp_on_accepted_caller_turn()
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
    await h._cp_tick_response_debt()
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
    lifecycle_leg,
    db_session,
):
    leg = await lifecycle_leg(make_leg)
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
                "",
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
    await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_started"})

    async def send(raw):
        if orjson.loads(raw).get("type") == "conversation.item.truncate":
            raise asyncio.CancelledError

    h.provider_ws.send.side_effect = send
    with pytest.raises(asyncio.CancelledError):
        await _lifecycle_event(leg, _lifecycle_done(response_id, "Неслышанная цена"))

    tokens = h.tokens if leg.name == "telephony" else h.state.tokens
    assert tokens.output_text == 7
    await _assert_lifecycle_history(leg, db_session, [])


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
    if leg.name == "telephony":
        downsampler = h._assistant_downsampler()
        resample = Mock(wraps=downsampler.push)
        monkeypatch.setattr(downsampler, "push", resample)
    else:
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
    lifecycle_leg,
    db_session,
):
    leg = await lifecycle_leg(make_leg)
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
    expected = [("" if interrupt else text, offset, citations)]
    assert h.state.messages[0].interrupted is interrupt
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
        onset = asyncio.create_task(_lifecycle_event(leg, {"type": "input_audio_buffer.speech_started"}))
        await entered.wait()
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
                    await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_started"})
                    await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_stopped"})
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
        tokens = h.tokens if leg.name == "telephony" else h.state.tokens
        assert tokens.output_text == 14
        assert tokens.output_audio_seconds == 2.0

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
        h.turn.routing_pending = True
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
        h.turn.routing_pending = False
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
        tokens = h.tokens if leg.name == "telephony" else h.state.tokens
        assert tokens.output_text == 7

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
):
    async def check(pause_at, outcome):
        leg = await lifecycle_leg(make_leg)
        h = leg.h
        response_id = f"resp_draining_{pause_at}_{outcome}"
        text = "Стоимость услуги — 4500 рублей."
        caller_text = "Сколько стоит услуга?"
        complete = outcome in ("complete", "asr", "asr-completed")
        await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
        h.turn.routing_pending = True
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
        h.turn.routing_pending = False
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
                if outcome == "caller":
                    await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_started"})
                    await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_stopped"})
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
                text if complete else "",
                offset,
                [{"file_id": "file-price", "filename": "Цены"}],
            )
        ]
        if outcome in ("asr", "asr-completed"):
            caller = next(message for message in h.state.messages if message.speaker is SpeakerEnum.CALLER)
            expected.insert(0 if pause_at == 1 else 1, (caller_text, caller.audio_offset_ms, None))
        await _assert_lifecycle_history(leg, db_session, expected)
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
        tokens = h.tokens if leg.name == "telephony" else h.state.tokens
        assert tokens.output_text == (14 if outcome in ("caller", "generation") else 7)

    for pause_at in (1, 2):
        for outcome in ("complete", "failed", "caller", "generation", "asr", "asr-completed"):
            with subtests.test(pause_at=pause_at, outcome=outcome):
                await check(pause_at, outcome)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("retire_at", ["queued", "classifier"])
@pytest.mark.parametrize("retired_by", ["response", "socket"])
async def test_parity_completion_tail_rechecks_retired_origin(make_leg, retire_at, retired_by):
    leg = make_leg()
    h = leg.h
    h._cp_note_response_started("resp_tail_1")
    origin = h._cp_response_origins["resp_tail_1"] if retired_by == "response" else None
    decision = ControlOutcome(action=ControlAction.STAY, target=None, usage=None)
    h._cp_tail_lock = asyncio.Lock()
    started = asyncio.Event()
    resume = asyncio.Event()

    async def classify(captured_origin):
        assert captured_origin is origin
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
            h.provider_ws,
        )
    )
    if retire_at == "classifier":
        await asyncio.wait_for(started.wait(), 5)
    if retired_by == "response":
        h._cp_retire_response()
    else:
        h.provider_ws = AsyncMock()
    if retire_at == "queued":
        h._cp_tail_lock.release()
    resume.set()
    await task
    h._apply_control_decision.assert_not_awaited()
    h._maybe_recover_dead_turn.assert_not_awaited()
    if retire_at == "queued":
        h._resolve_pending_control.assert_not_awaited()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize(
    "outcome",
    [
        "exact",
        "done-only",
        "price",
        "promise",
        "suffix",
        "rewritten",
        "incomplete",
        "tool",
        "silent",
        "send-zero",
        "send-partial",
    ],
)
async def test_parity_native_route_recovery_enforces_the_notice_at_audio_output(
    make_leg,
    outcome,
    lifecycle_leg,
    db_session,
):
    leg = await _routing_spoken_leg(make_leg, lifecycle_leg)
    h = leg.h
    h._cp_spawn_control_tail = Mock()
    h._cp_on_caller_turn()
    question = "Сколько стоят тринадцать лицензий?"
    await h._cp_commit_caller_turn(question, TurnPlacementEnum.NEW_TURN)
    h._cp_synthesize_reengagement.return_value = None
    await h._cp_keep_current_assistant()
    assert len(leg.forced_steering()) == 1
    assert h.debt.answered_turn != h._cp_caller_turns
    notice = control_plane_module.ROUTE_UNAVAILABLE_LINE
    invented = "Одна лицензия стоит 4500 рублей."
    text = {
        "price": invented,
        "promise": "Я передам ваш вопрос команде продаж.",
        "suffix": f"{notice} {invented}",
    }.get(outcome, notice)
    sent = []
    attempts = 0

    async def deliver(*args):
        nonlocal attempts
        if leg.name == "web":
            if args[0].get("type") != "audio":
                return
            delta = args[0]["audio"]
        else:
            delta = args[1]
        attempts += 1
        failed = outcome == "send-zero" or (outcome == "send-partial" and attempts == 2)
        if failed:
            if leg.name == "web":
                raise ConnectionError("audio socket failed")
            return False
        sent.append(delta)
        return True

    if leg.name == "web":
        h.websocket.send_json.side_effect = deliver
    else:
        h.telephony.send_audio.side_effect = deliver
    response_id = "resp_exact_route_notice"
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
    if outcome != "silent":
        await _lifecycle_event(leg, _lifecycle_audio(response_id))
        await _lifecycle_event(leg, _lifecycle_audio(response_id))
    if outcome != "done-only":
        await _lifecycle_event(
            leg,
            {
                "type": "response.output_text.delta",
                "response_id": response_id,
                "delta": invented if outcome == "rewritten" else text,
            },
        )
    await h._cp_settle_routing_hold()
    await h._cp_release_patience_now()
    assert sent == []
    assert attempts == 0
    done = _lifecycle_done(response_id, text)
    done["response"]["output"][0]["content"][0].pop("annotations")
    if outcome == "incomplete":
        done["response"]["status"] = "incomplete"
    if outcome == "tool":
        done["response"]["output"].append(
            {
                "type": "function_call",
                "name": "schedule_callback",
                "call_id": "call_forbidden",
                "arguments": "{}",
            }
        )
    await _lifecycle_event(leg, done)
    accepted = outcome in {"exact", "done-only"}
    assert len(sent) == (2 if accepted else int(outcome == "send-partial"))
    assert (h.debt.answered_turn == h._cp_caller_turns) is accepted
    h._cp_spawn_tool_call.assert_not_awaited()
    offset = 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None
    expected = [(question, offset, None)]
    if accepted or sent:
        expected.append((notice if accepted else "", offset, None))
    await _assert_lifecycle_history(leg, db_session, expected)
    assert "4500" not in h._build_conversation_transcript()
    assert "передам" not in h._build_conversation_transcript().lower()
    tokens = h.tokens if leg.name == "telephony" else h.state.tokens
    assert tokens.output_text == 7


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
            await h._cp_commit_caller_turn("Нет, отмените", TurnPlacementEnum.NEW_TURN)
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
        h.turn.routing_pending = True
        await _lifecycle_event(leg, _lifecycle_audio("resp_before_teardown"))
        h.turn.hold_commit("Итоговая стоимость 4500 рублей.", None, False)
        h.turn.routing_pending = False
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
    (monkeypatch.setattr(control_plane_module, "REALTIME_WS", replace(REALTIME_WS, CLOSE_TIMEOUT=0.05)))

    async def run_case(send_finishes_first, delivered, end_cause):
        leg = await lifecycle_leg(make_leg)
        h = leg.h
        entered, release, ended, closed, exhausted = (asyncio.Event() for _ in range(5))
        observed = []
        response_id = "resp_final_native_delivery"
        held_open = end_cause != "provider"

        class ProviderTape(_Tape):
            async def _iter(self):
                async for raw in super()._iter():
                    yield raw
                exhausted.set()
                if held_open:
                    await closed.wait()

        provider = ProviderTape(
            [
                {"type": "response.created", "response": {"id": response_id}},
                _lifecycle_audio(response_id),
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

        provider.close = close
        ending = None
        if leg.name == "web":
            monkeypatch.setattr(control_plane_module, "connect_realtime_ws", AsyncMock(return_value=provider))
            h.send_to_browser.side_effect = send
            h.initialize_session = AsyncMock()
            h.receive_from_browser = wait_for_end
            h._silence_monitor_loop = wait_for_end
            h._max_duration_loop = wait_for_end
            h._record_session_cost = analyze
            ending = asyncio.create_task(h.handle_session())
        else:
            h.call.duration = 0
            h.call.billed_cost = 0
            h.call.cost_details = {}
            h.telephony.send_audio.side_effect = send
            h._update_call_record = Mock()
            h._persist_call_safe = AsyncMock()
            h._save_recording = AsyncMock()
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
        await h._cp_commit_caller_turn("Стоп, другой вопрос", TurnPlacementEnum.NEW_TURN)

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

    async def recognize(pcm, rate):
        heard.append((pcm, rate))
        entered.set()
        await release.wait()
        yield (SpeechWord("Могу", 0, 200), SpeechWord("рассказать", 200, 400))

    monkeypatch.setattr(control_plane_module, "transcribe_clip", recognize)
    monkeypatch.setattr(control_plane_module.CostService, "record_cost", AsyncMock())
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_interrupted"}})
    await _lifecycle_event(leg, _lifecycle_audio("resp_interrupted"))
    h.clock.advance(0.5)
    await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_started"})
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

    async def recognize(pcm, rate):
        await release.wait()
        yield (SpeechWord("Цена", 0, 150), SpeechWord("три", 200, 300), SpeechWord("тысячи", 300, 450))

    monkeypatch.setattr(control_plane_module, "transcribe_clip", recognize)
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_client_cut"}})
    await _lifecycle_event(leg, _lifecycle_audio("resp_client_cut"))
    h.clock.advance(0.5)
    await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_started"})
    try:
        if not report_first:
            release.set()
            await h._cp_drain_history()
            assert h.state.messages[0].content == "Цена три тысячи"
        h._cp_on_playback_position("item_resp_unrelated", 0)
        h._cp_on_playback_position("item_resp_client_cut", 200)
    finally:
        release.set()
    await _assert_lifecycle_history(
        leg,
        db_session,
        [("Цена", 2000 - AUDIO.OFFSET_REWIND_MS if leg.name == "telephony" else None, None)],
    )
    assert h.state.messages[0].interrupted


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
    await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_started"})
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

    async def recognize(pcm, rate):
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
            await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_started"})
            await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_stopped"})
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
    db_session,
    monkeypatch,
    caplog,
):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    finalized, release = asyncio.Event(), asyncio.Event()

    async def recognize(pcm, rate):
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
    await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_started"})
    try:
        await asyncio.wait_for(finalized.wait(), 1)
        await h._cp_commit_assistant_turn("Новая реплика", None, False)
        assert h.state.messages[0].content == "Могу рассказать"
        h._cp_on_playback_position("item_resp_partial_final", 250)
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


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_a_sub_syllable_interruption_is_recorded_without_paying_for_recognition(
    make_leg,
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
    await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_started"})
    await h._cp_drain_history()

    recognized.assert_not_called()
    assert [(m.content, m.interrupted) for m in h.state.messages] == [("", True)]
    assert h._cp_drain_compensations()["transcript_recovery_brief"] == 1


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_composed_handoff_changes_authority_without_an_announcement(make_leg, monkeypatch):
    monkeypatch.setattr(CONFIG, "VOICE_ENGINE", VoiceEngineEnum.CASCADE)
    leg = make_leg()
    h = leg.h
    h.realtime = CascadeProvider()
    h._cp_play_reengagement = AsyncMock(return_value=True)

    await leg.route(B_REF)

    assert leg.active_name == "Техподдержка"
    assert h.transfer_count == 1
    h._cp_play_reengagement.assert_not_awaited()
    assert _routing_audio_bytes(leg) == 0
    assert not any(message.speaker is SpeakerEnum.ASSISTANT for message in h.state.messages)
    await leg.session_updated()
    assert leg.reply_driven()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("provider", [YandexRealtimeProvider, CascadeProvider])
async def test_handoff_floor_keeps_carrier_resolution_without_native_grace_for_composed_replies(make_leg, provider):
    async def check(resolution):
        leg = make_leg()
        h = leg.h
        h.realtime = provider()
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
        h._cp_play_reengagement = AsyncMock(return_value=resolution != "unplayed")
        survived = await h._cp_prepare_route("Мария", h._cp_caller_turns)
        assert survived is (resolution in ("quiet", "echo"))
        if provider is CascadeProvider:
            h._cp_play_reengagement.assert_not_awaited()
        if resolution == "quiet":
            elapsed = h.clock.now() - started
            assert elapsed == 0 if provider is CascadeProvider else elapsed >= TIMEOUTS.ACTION_GRACE
        if resolution == "echo":
            assert h.clock.now() > started

    resolutions = ["quiet", "echo", "caller", "unresolved"]
    if provider is YandexRealtimeProvider:
        resolutions.append("unplayed")
    for resolution in resolutions:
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
@pytest.mark.usefixtures("withdrawn_callback")
async def test_parity_route_and_side_action_settle_once_in_each_completion_order(
    make_leg,
    arrival,
    lifecycle_leg,
):
    leg = await _routing_spoken_leg(make_leg, lifecycle_leg)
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
    lifecycle_leg,
    db_session,
):
    leg = await _routing_spoken_leg(make_leg, lifecycle_leg)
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
    assert h.debt.answered_turn == h._cp_caller_turns
    assert not h.debt.continuation_expected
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
@pytest.mark.usefixtures("withdrawn_callback")
async def test_parity_speech_during_dispatched_side_action_finishes_write_without_old_route(
    make_leg,
    lifecycle_leg,
):
    leg = await _routing_spoken_leg(make_leg, lifecycle_leg)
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
    lifecycle_leg,
):
    leg = await _routing_leg(make_leg, lifecycle_leg)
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
        {"transcript": "Нужны тринадцать лицензий, сколько стоит?" if route else "Какой у вас график?"}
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
async def test_parity_a_pending_route_is_cancelled_before_the_next_transcript(make_leg, lifecycle_leg):
    leg = await _routing_leg(make_leg, lifecycle_leg)
    h = leg.h
    decision = asyncio.get_running_loop().create_future()

    async def classify(*args, **kwargs):
        return await decision

    h._run_control = AsyncMock(side_effect=classify)
    await h._cp_run_caller_intent(RequestReply(ReplyKindEnum.TURN, False))
    await h._cp_ingest_caller_transcript({"transcript": "Расскажите о тарифах"})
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
async def test_parity_missing_asr_has_a_bounded_recovery_without_releasing_a_quote(make_leg, lifecycle_leg):
    leg = await _routing_leg(make_leg, lifecycle_leg)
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


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("ready", [True, False], ids=["answer-ready", "answer-pending"])
async def test_parity_a_ready_destination_answer_skips_the_post_announcement_grace(
    make_leg,
    lifecycle_leg,
    monkeypatch,
    ready,
):
    leg = await _routing_spoken_leg(make_leg, lifecycle_leg)
    h = leg.h
    clock = DrivenClock()
    h.clock = clock
    question = "Мы юридическое лицо. Сколько за восемь лицензий?"
    reply = "За восемь лицензий — 29600 рублей в месяц."
    prepared = asyncio.Event()
    release = asyncio.Event()

    async def answer(*args):
        if not ready:
            await release.wait()
        return control_plane_module.KbAnswer(reply)

    backend = SimpleNamespace(search=AsyncMock(return_value=reply), answer=AsyncMock(side_effect=answer))
    monkeypatch.setattr(control_plane_module, "get_knowledge_backend", lambda: backend)
    monkeypatch.setattr(
        control_plane_module,
        "CallService",
        lambda db: SimpleNamespace(load_assistant_config=AsyncMock(return_value=SALES)),
    )
    monkeypatch.setattr(
        "src.services.knowledge.KnowledgeService.get_assistant_vector_store_id",
        AsyncMock(return_value="vs-sales"),
    )

    async def knowledge(dispatcher):
        dispatcher.vector_store_id = "vs-sales" if dispatcher.ctx.assistant_id == D_ID else None
        return dispatcher.vector_store_id is not None

    monkeypatch.setattr(type(leg.dispatcher), "check_knowledge", knowledge)

    async def synthesize(*args):
        prepared.set()
        return SynthesizedSpeech(b"\x10\x27" * (h._cp_audio_rate // 10), ())

    async def speak(text, source, purpose):
        if ready:
            async with asyncio.timeout(1):
                await prepared.wait()
        clock.advance(2)
        return True

    swap = h._cp_swap
    swapped_at: list[float] = []

    async def record_swap(*args):
        swapped_at.append(clock.now())
        await swap(*args)

    h._cp_swap = record_swap
    h._cp_synthesize_line = AsyncMock(side_effect=synthesize)
    h._cp_play_reengagement = AsyncMock(side_effect=speak)
    h._cp_on_caller_turn()
    await h._cp_commit_caller_turn(question, TurnPlacementEnum.NEW_TURN)
    try:
        await leg.route(D_REF)
        assert leg.active_name == SALES.name
        assert leg.transfer_count == 1
        if ready:
            assert not leg.reply_driven()
            assert leg.reply_pending
            assert swapped_at == [2]
        else:
            assert len(swapped_at) == 1
            assert (
                2 + TIMEOUTS.ACTION_GRACE <= swapped_at[0] < 2 + TIMEOUTS.ACTION_GRACE + TIMEOUTS.SILENCE_CHECK_INTERVAL
            )
        release.set()
        await leg.session_updated()
        await asyncio.sleep(0)
        if h._cp_kb_answer_task is not None:
            await h._cp_kb_answer_task
        await h._cp_drain_history()
        assert any(message.content == reply for message in h.state.messages) is ready
        assert leg.reply_driven() is not ready
        if ready:
            assert h.debt.answered_turn == h._cp_caller_turns
            assert [entry["stage"] for entry in h.tape.stages()][-2:] == ["destination_requested", "rescue_playback"]
    finally:
        release.set()
        h._cancel_control_tail()
        await h._cp_drain_history()
        await h._cp_drain_costs()
