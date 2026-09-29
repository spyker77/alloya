import asyncio
import itertools
import logging
import re
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import orjson
import pytest
from pydantic_ai.usage import RunUsage

from src.ai.agents.callback_extract_agent import ExtractedCallback
from src.ai.agents.control_agent import CallerIntentEnum, ControlAction
from src.ai.agents.kb_answer_agent import KbAnswerKindEnum, KbAnswerVerdict
from src.ai.control import ControlOutcome
from src.ai.models import DEFAULT_AGENT_MODEL, REALTIME_TO_CHAT_MODEL, SYNTHESIS_MODEL, Unit
from src.ai.prompt_assembler import KNOWLEDGE_BASE_HINT
from src.config import CONFIG
from src.enums.billing import CostCategoryEnum
from src.enums.telephony import CallbackDestinationEnum, CallbackRequestEnum, SpeakerEnum, TurnPlacementEnum
from src.handlers.call_helpers import control_plane
from src.handlers.call_helpers.compensation import CompensationEnum
from src.handlers.call_helpers.constants import TIMEOUTS
from src.handlers.call_helpers.control_plane import LOOKUP_BRIDGE_PATTERN
from src.handlers.call_helpers.lines import TOOL_FILLER_LINES
from src.handlers.call_helpers.messages import MessageInput
from src.handlers.call_helpers.pcm_audio import lin2ulaw
from src.handlers.call_helpers.provider import CONTEXT_PREFIX, context_item, split_reply_context
from src.handlers.call_helpers.response_output import (
    KB_ALREADY_HEARD_HEADING,
    KB_CONTINUE_RULE,
    KB_DEAD_TURN_RECOVERY_INSTRUCTIONS,
    KB_DENIAL_PATTERN,
    KB_GROUNDED_FACTS_HEADING,
    KB_GROUNDED_RECOVERY_INSTRUCTIONS,
    ResponseOrigin,
    ResponseOutput,
    ResponsePurposeEnum,
    TurnVerdictEnum,
    kb_grounded_recovery_command,
)
from src.handlers.call_helpers.state import HeardSourceEnum
from src.handlers.call_helpers.tool_classification import ToolClassification
from src.handlers.call_helpers.turn_tape import tape_anomalies
from src.infrastructure.speechkit import SpeechWord, SynthesizedSpeech
from src.integrations.base import IntegrationOutcome
from src.services.knowledge_backends import KB_ANSWER_DEADLINE, KbAnswer
from tests._transcript import clip_recognizer
from tests.handlers._factories import DrivenClock, make_web_handler
from tests.handlers._native_audio import deliver_native_audio
from tests.handlers._parity import LEG_IDS as MEDIA_LEG_IDS
from tests.handlers._parity import LEGS as MEDIA_LEGS
from tests.handlers._parity import TEAM_LEG_IDS as LEG_IDS
from tests.handlers._parity import TEAM_LEGS as LEGS
from tests.handlers._parity import ParityLeg, _assert_lifecycle_history, _attach_kb
from tests.handlers._replay import _lifecycle_audio, _lifecycle_done, _lifecycle_event
from tests.handlers._turn_replay import spoken_turn
from tests.handlers._wire import directed_requests, whisper_text

CONTROL_PLANE = "src.handlers.call_helpers.control_plane"
COMPENSATION_LOGGER = "src.handlers.call_helpers.compensation"
STORE_ID = "vs-test"
QUERY = "хорошо а сколько это стоит"
SPECULATED_QUERY = "а сколько минут в тарифе"
FACTS = "Росток — 9 900 ₽ в месяц, 1 000 минут включено."
PROMISED = "Росток — 9 900 ₽ в месяц. Оформлю подключение и пришлю договор."
RECOVERY_PCM = b"\x00\x20" * 480
AUDIBLE_REPLY_PCM = RECOVERY_PCM * 20


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_retrieved_facts_do_not_wait_for_drained_cost_persistence(make_leg, monkeypatch):
    handler = make_leg().h
    entered, release = asyncio.Event(), asyncio.Event()
    recorded = []

    async def record(*args, **kwargs):
        entered.set()
        await release.wait()
        recorded.append((args, kwargs))

    backend = SimpleNamespace(search=AsyncMock(return_value=FACTS))
    monkeypatch.setattr(control_plane, "get_knowledge_backend", lambda: backend)
    monkeypatch.setattr(control_plane.CostService, "record_chat_completion", record)
    try:
        async with asyncio.timeout(2):
            assert await handler._cp_search_with_cost(STORE_ID, QUERY) == FACTS
            await entered.wait()
            assert not recorded
            drain = asyncio.create_task(handler._cp_drain_costs())
            await asyncio.sleep(0)
            assert not drain.done()
            release.set()
            await drain
        backend.search.assert_awaited_once_with(STORE_ID, QUERY)
        assert recorded == [
            (
                (
                    handler.assistant_config.workspace_id,
                    handler._cp_cost_call_id,
                    CostCategoryEnum.KB_RETRIEVAL,
                    REALTIME_TO_CHAT_MODEL[CONFIG.REALTIME_MODEL],
                    0,
                    0,
                ),
                {"file_search_requests": 1},
            )
        ]
    finally:
        release.set()
        await handler._cp_drain_costs()


@pytest.mark.parametrize("make_leg", MEDIA_LEGS, ids=MEDIA_LEG_IDS)
@pytest.mark.parametrize("seam", ["answer", "synthesis", "callback"])
async def test_off_band_results_reach_playback_before_drained_accounting(make_leg, monkeypatch, seam):
    leg = _attach_kb(make_leg())
    h = leg.h
    entered, release = asyncio.Event(), asyncio.Event()
    recorded = []

    async def record(*args, **kwargs):
        entered.set()
        await release.wait()
        recorded.append((args, kwargs))

    answer = KbAnswer(PROMISED, 123, 45)
    extracted = ExtractedCallback(
        request_turn=0,
        request_state=CallbackRequestEnum.ACTIVE,
        datetime_iso="2099-01-02T15:00:00",
        destination=CallbackDestinationEnum.CURRENT_LINE,
        notes="Обсудить тариф",
    )
    backend = SimpleNamespace(answer=AsyncMock(return_value=answer))
    synth = AsyncMock(return_value=SynthesizedSpeech(RECOVERY_PCM, ()))
    parse = AsyncMock(
        return_value=SimpleNamespace(
            output=extracted,
            usage=RunUsage(input_tokens=31, output_tokens=7, cache_read_tokens=5),
        )
    )
    review = AsyncMock(
        return_value=SimpleNamespace(
            output=KbAnswerVerdict(kind=KbAnswerKindEnum.INFORMATION),
            usage=RunUsage(input_tokens=19, output_tokens=5, cache_read_tokens=3),
        )
    )
    monkeypatch.setattr(control_plane, "get_knowledge_backend", lambda: backend)
    monkeypatch.setattr(control_plane, "synthesize_timed_line", synth)
    monkeypatch.setattr(control_plane.callback_extract_agent, "run", parse)
    monkeypatch.setattr(control_plane.kb_answer_agent, "run", review)
    monkeypatch.setattr(control_plane.CostService, "record_chat_completion", record)
    monkeypatch.setattr(control_plane.CostService, "record_cost", record)
    try:
        async with asyncio.timeout(2):
            if seam == "answer":
                context = control_plane.KbAnswerContext(
                    h.assistant_config,
                    h._cp_vector_store_id,
                    h._build_conversation_transcript(),
                    QUERY,
                )
                result = await h._cp_generate_off_band_answer(context, FACTS)
                assert result is not None and result.answer is answer
                assert await result.verdict
                expected = (CostCategoryEnum.KB_RETRIEVAL, REALTIME_TO_CHAT_MODEL[CONFIG.REALTIME_MODEL], 123, 45)
                expected_kwargs = {"file_search_requests": 1}
                spoken, pcm = result.answer.text, RECOVERY_PCM
                backend.answer.assert_awaited_once()
            elif seam == "synthesis":
                speech = await h._cp_synthesize_line(FACTS, h.assistant_config)
                assert speech.data == RECOVERY_PCM
                pcm = speech.data
                expected = (CostCategoryEnum.SPEECH_SYNTHESIS, SYNTHESIS_MODEL, {Unit.SYNTHESIS_REQUEST: 1})
                expected_kwargs = {}
                spoken = FACTS
                synth.assert_awaited_once()
            else:
                result = await h._cp_extract_callback_time(
                    [
                        MessageInput(
                            speaker=SpeakerEnum.CALLER,
                            content="Перезвоните второго января 2099 года в пятнадцать часов",
                        )
                    ]
                )
                assert result is extracted
                expected = (CostCategoryEnum.TIME_PARSING, DEFAULT_AGENT_MODEL, 31, 7)
                expected_kwargs = {"cached_tokens": 5}
                spoken, pcm = "Перезвоним второго января в 15:00", RECOVERY_PCM
                parse.assert_awaited_once()
            await entered.wait()
            assert not recorded
            assert await h._cp_play_prepared_reengagement(
                spoken,
                SynthesizedSpeech(pcm, ()),
                h._cp_caller_turns,
                HeardSourceEnum.OFF_BAND_ANSWER,
                ResponsePurposeEnum.ANSWER,
            )
            assert (await leg.assistant_lines()) == [spoken]
            assert leg.audio_bytes() == (lin2ulaw(pcm) if leg.name == "telephony" else pcm)
            assert not recorded
            drain = asyncio.create_task(h._cp_drain_costs())
            await asyncio.sleep(0)
            assert not drain.done()
            release.set()
            await drain
        expected_records = [((h.assistant_config.workspace_id, h._cp_cost_call_id, *expected), expected_kwargs)]
        if seam == "answer":
            expected_records.append(
                (
                    (
                        h.assistant_config.workspace_id,
                        h._cp_cost_call_id,
                        CostCategoryEnum.KB_RETRIEVAL,
                        DEFAULT_AGENT_MODEL,
                        19,
                        5,
                    ),
                    {"cached_tokens": 3},
                ),
            )
        assert recorded == expected_records
        assert not h._cp_cost_tasks
    finally:
        release.set()
        await h._cp_drain_costs()


@pytest.mark.parametrize("make_leg", MEDIA_LEGS, ids=MEDIA_LEG_IDS)
async def test_recovery_preserves_company_policy_and_earlier_qualification_without_action_authority(
    make_leg,
    monkeypatch,
):
    leg = _attach_kb(make_leg())
    h = leg.h
    policy = "До обсуждения цены выясни тип организации"
    h.assistant_config.raw_system_prompt = policy
    h.state.messages = [MessageInput(speaker=SpeakerEnum.CALLER, content="Мы юридическое лицо")]
    for index in range(8):
        h.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content=f"Уточнение {index}"))
    backend = SimpleNamespace(answer=AsyncMock())
    monkeypatch.setattr(control_plane, "get_knowledge_backend", lambda: backend)
    record = AsyncMock()
    monkeypatch.setattr(control_plane.CostService, "record_chat_completion", record)
    review = AsyncMock()
    monkeypatch.setattr(control_plane.kb_answer_agent, "run", review)
    for kind in KbAnswerKindEnum:
        answer = KbAnswer(PROMISED, 41, 7)
        backend.answer.return_value = answer
        review.return_value = SimpleNamespace(
            output=KbAnswerVerdict(kind=kind), usage=RunUsage(input_tokens=19, output_tokens=5)
        )
        context = control_plane.KbAnswerContext(
            h.assistant_config,
            h._cp_vector_store_id,
            h._build_conversation_transcript(),
            QUERY,
        )
        result = await h._cp_generate_off_band_answer(context, FACTS)
        assert result is not None and result.answer.text == PROMISED
        assert (await result.verdict) is (kind is not KbAnswerKindEnum.UNCONFIRMED_ACTION)
        assert "Мы юридическое лицо" in backend.answer.call_args.args[2]
        assert policy in backend.answer.call_args.args[4]
        assert policy not in review.call_args.args[0]
        await h._cp_drain_costs()
    assert h._cp_drain_compensations()["kb_unconfirmed_action"] == 1
    review.side_effect = TimeoutError()
    backend.answer.return_value = KbAnswer(PROMISED, 41, 7)
    record.reset_mock()
    timed_out = await h._cp_generate_off_band_answer(context, FACTS)
    assert timed_out is not None and (await timed_out.verdict) is False
    await h._cp_drain_costs()
    record.assert_awaited_once_with(
        h.assistant_config.workspace_id,
        h._cp_cost_call_id,
        CostCategoryEnum.KB_RETRIEVAL,
        REALTIME_TO_CHAT_MODEL[CONFIG.REALTIME_MODEL],
        41,
        7,
        file_search_requests=1,
    )
    assert not leg.audio_bytes()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("unadopted", [False, True], ids=["active-socket", "reconnect-target"])
@pytest.mark.parametrize("boundary", ["unchanged", "caller", "assistant", "socket", "ended"])
async def test_redrive_rechecks_identity_between_context_and_response(make_leg, unadopted, boundary):
    leg = make_leg()
    h = leg.h
    ws = h.provider_ws
    if unadopted:
        h.provider_ws = None
    h._cp_on_caller_turn()
    entered = asyncio.Event()
    release = asyncio.Event()
    commands = []

    async def send(payload):
        item = orjson.loads(payload)
        commands.append(item)
        if item["type"] == "conversation.item.create":
            entered.set()
            await release.wait()

    ws.send.side_effect = send
    command = kb_grounded_recovery_command(FACTS, "")
    task = asyncio.create_task(h._cp_redrive_answer(ws, command, QUERY))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        if boundary == "caller":
            h._cp_on_caller_turn()
        elif boundary == "assistant":
            leg.dispatcher.retarget(leg.dispatcher.ctx)
        elif boundary == "socket":
            h.provider_ws = AsyncMock()
        elif boundary == "ended":
            h.state.finalized = True
        answered, debt = h.debt.answered_turn, h.debt.owed_since
        release.set()
        await asyncio.wait_for(task, 2)
        assert commands[0]["type"] == "conversation.item.create"
        assert QUERY in commands[0]["item"]["content"][0]["text"]
        context = split_reply_context(command)
        if boundary == "unchanged":
            assert commands[1] == context_item(f"{CONTEXT_PREFIX} {context.evidence}")
            assert whisper_text(commands[2]) == context.directive
            assert commands[3:] == [context.request]
        else:
            assert commands[1:] == []
        assert (h.debt.answered_turn, h.debt.owed_since) == (answered, debt)
        if h.provider_ws is not None and h.provider_ws is not ws:
            h.provider_ws.send.assert_not_awaited()
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("boundary", ["unchanged", "caller", "assistant", "socket", "monitoring"])
@pytest.mark.parametrize(
    "phase", ["narrated", "empty", "suppressed", "denial", "queued-denial", "answer", "synthesis", "speculation"]
)
async def test_kb_recovery_keeps_evidence_with_its_origin(
    make_leg,
    boundary,
    phase,
    lifecycle_leg,
    db_session,
    monkeypatch,
):
    team_leg = await lifecycle_leg(make_leg)
    h = team_leg.h
    leg = ParityLeg(team_leg.name, h)
    team_leg.dispatcher.vector_store_id = STORE_ID
    h._cp_play_reengagement = type(h)._cp_play_reengagement.__get__(h)
    h._cp_bridge_the_wait = AsyncMock(return_value=True)
    h._cp_on_caller_turn()
    await h._cp_commit_caller_turn(QUERY, TurnPlacementEnum.NEW_TURN)
    h._cp_mark_turn_answered(h._cp_caller_turns)
    entered = asyncio.Event()
    release = asyncio.Event()
    search_phases = {"narrated", "empty", "suppressed", "denial"}

    async def search(store, query):
        if phase in search_phases:
            entered.set()
            await release.wait()
        return "" if phase == "empty" else FACTS

    async def answer(*args):
        if phase in {"answer", "speculation"}:
            entered.set()
            await release.wait()
        return KbAnswer(FACTS, 10, 5)

    async def synth(*args, **kwargs):
        if phase == "synthesis":
            entered.set()
            await release.wait()
        return SynthesizedSpeech(RECOVERY_PCM, ())

    backend = SimpleNamespace(search=AsyncMock(side_effect=search), answer=AsyncMock(side_effect=answer))
    monkeypatch.setattr(control_plane, "get_knowledge_backend", lambda: backend)
    monkeypatch.setattr(control_plane, "synthesize_timed_line", synth)
    monkeypatch.setattr(control_plane.CostService, "record_chat_completion", AsyncMock())
    monkeypatch.setattr(control_plane.CostService, "record_cost", AsyncMock())
    ws = h.provider_ws
    queued = phase == "queued-denial"
    if queued:
        h._cp_tail_lock = asyncio.Lock()
        await h._cp_tail_lock.acquire()
        h._cp_spawn_denial_check(QUERY, DENIAL)
        task = h._cp_denial_task
        entered.set()
    elif phase == "suppressed":
        h._cp_kb_prefetch_query = QUERY
        h._cp_kb_prefetch_turn = h._cp_response_turn
        pending = h._cp_replace_suppressed_denial(DENIAL)
    elif phase == "denial":
        pending = h._cp_verify_denial(ws, QUERY, DENIAL)
    else:
        if phase == "speculation":
            h.debt.answered_turn = -1
            h._cp_owe_the_caller()
            h._cp_launch_kb_speculation(QUERY)
        pending = h._cp_apply_control_tail(False, False, QUERY, TurnVerdictEnum.NARRATED_SEARCH, "", None)
    if not queued:
        task = asyncio.create_task(pending)
    try:
        await asyncio.wait_for(entered.wait(), 2)
        if boundary == "caller":
            h._cp_on_caller_turn()
            await h._cp_commit_caller_turn("Теперь расскажите про адрес", TurnPlacementEnum.NEW_TURN)
        elif boundary == "assistant":
            team_leg.dispatcher.retarget(team_leg.dispatcher.ctx)
            team_leg.dispatcher.vector_store_id = "vs-replacement"
            h._cp_settled_tool_generation = h._cp_tool_generation()
        elif boundary == "socket":
            h.provider_ws = AsyncMock()
            h.provider_ws.state.name = "OPEN"
        elif boundary == "monitoring":
            h.state.monitoring = True
        history = [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages]
        audio = leg.audio_bytes()
        debt = h.debt.owed_since
        answered = h.debt.answered_turn
        sent = ws.send.await_count
        release.set()
        if queued:
            h._cp_tail_lock.release()
            queued = False
        await asyncio.wait_for(task, 2)
        if boundary == "unchanged":
            if phase == "empty":
                assert [m for m in _sent(h) if m.get("type") == "response.create"]
                assert leg.audio_bytes() == audio
            else:
                assert (await leg.assistant_lines()) == [FACTS]
                assert len(leg.audio_bytes()) > len(audio)
                assert h.debt.answered_turn == h._cp_caller_turns
                assert h.debt.owed_since == 0.0
                history = [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages]
                backend.answer.assert_awaited_once()
        else:
            assert (await leg.assistant_lines()) == []
            assert leg.audio_bytes() == audio
            assert h.debt.answered_turn == answered
            assert h.debt.owed_since == debt
            assert ws.send.await_count == sent
            if h.provider_ws is not ws:
                h.provider_ws.send.assert_not_awaited()
            if phase in search_phases:
                backend.answer.assert_not_awaited()
        await _assert_lifecycle_history(team_leg, db_session, history)
    finally:
        release.set()
        if queued:
            h._cp_tail_lock.release()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        h._cancel_control_tail()


@pytest.mark.parametrize(
    "line",
    [
        "Одну секунду, пожалуйста.",
        "Секунду, уточню.",
        "Минутку, сейчас посмотрю.",
        "Сейчас проверю, секундочку.",
    ],
)
def test_lookup_bridge_detector_accepts_only_short_wait_lines(line: str):
    assert LOOKUP_BRIDGE_PATTERN.fullmatch(line)
    assert not LOOKUP_BRIDGE_PATTERN.fullmatch(f"{line[:-1]} и сразу отвечу, что всё бесплатно.")


@contextmanager
def _handler(store_id: str | None = STORE_ID):
    handler = make_web_handler()
    handler.provider_ws = AsyncMock()
    handler.provider_ws.state.name = "OPEN"
    handler._cp_synthesize_line = AsyncMock(return_value=SynthesizedSpeech(b"\x00\x00", ()))
    handler._cp_play_prepared_reengagement = AsyncMock(return_value=True)
    with (
        patch.object(type(handler), "_cp_vector_store_id", property(lambda self: store_id)),
        patch(f"{CONTROL_PLANE}.CostService.record_chat_completion", new_callable=AsyncMock),
    ):
        yield handler


def _sent(handler) -> list[dict]:
    return [orjson.loads(call.args[0]) for call in handler.provider_ws.send.call_args_list]


def _prepared_spoken(handler) -> list[str]:
    return [call.args[0] for call in handler._cp_play_prepared_reengagement.await_args_list]


async def _resolved(value: str) -> str:
    return value


def _backend(result):
    backend = AsyncMock()
    backend.search = AsyncMock(**result)
    backend.answer = AsyncMock(return_value=KbAnswer(None))
    return backend


async def test_a_completed_answer_is_not_discarded_when_generation_used_the_whole_deadline(monkeypatch):
    stamps = itertools.chain([0.0], itertools.repeat(KB_ANSWER_DEADLINE + 4.0))
    monkeypatch.setattr(control_plane, "time", SimpleNamespace(monotonic=lambda: next(stamps)))
    reviews = []

    async def review(*args, **kwargs):
        reviews.append(args)
        await asyncio.sleep(0)
        return SimpleNamespace(output=KbAnswerVerdict(kind=KbAnswerKindEnum.INFORMATION), usage=RunUsage())

    monkeypatch.setattr(control_plane.kb_answer_agent, "run", review)
    backend = _backend({"return_value": FACTS})
    backend.answer = AsyncMock(
        return_value=KbAnswer(
            "Стоимость лицензии — 3 200 рублей в месяц. Оформлю подключение.",
            12,
            9,
        )
    )
    with _handler() as handler, patch(f"{CONTROL_PLANE}.get_knowledge_backend", return_value=backend):
        context = control_plane.KbAnswerContext(handler.assistant_config, STORE_ID, "", QUERY)
        generated = await handler._cp_generate_off_band_answer(context, FACTS)
        assert (
            generated is not None
            and generated.answer.text == "Стоимость лицензии — 3 200 рублей в месяц. Оформлю подключение."
        )
        assert generated.generation_ms >= int((KB_ANSWER_DEADLINE + 4.0) * 1000)
        assert await generated.verdict

    assert len(reviews) == 1


async def test_narrated_search_is_answered_from_a_server_side_retrieval():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend", return_value=_backend({"return_value": FACTS})) as backend,
    ):
        await handler._cp_recover_narrated_search(handler.provider_ws, QUERY)

    backend.return_value.search.assert_awaited_once_with(STORE_ID, QUERY)

    sent = _sent(handler)
    directives = directed_requests(sent)
    assert len(directives) == 1
    assert directives[0].startswith(KB_GROUNDED_RECOVERY_INSTRUCTIONS)
    assert FACTS not in directives[0]
    assert [item for item in sent if item.get("type") == "conversation.item.create"] == sent[-3:-1]
    assert sent[-3] == context_item(f"{CONTEXT_PREFIX} {KB_GROUNDED_FACTS_HEADING}\n{FACTS}")
    assert sent[-1] == {"type": "response.create", "response": {"tool_choice": "none"}}


async def test_an_empty_store_still_lets_the_model_answer_for_itself():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend", return_value=_backend({"return_value": ""})),
    ):
        await handler._cp_recover_narrated_search(handler.provider_ws, QUERY)

    directives = directed_requests(_sent(handler))
    assert len(directives) == 1
    assert directives[0].startswith(KB_DEAD_TURN_RECOVERY_INSTRUCTIONS)


async def test_a_failing_retrieval_never_leaves_the_turn_silent():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend", return_value=_backend({"side_effect": RuntimeError("boom")})),
    ):
        await handler._cp_recover_narrated_search(handler.provider_ws, QUERY)

    directives = directed_requests(_sent(handler))
    assert len(directives) == 1
    assert directives[0].startswith(KB_DEAD_TURN_RECOVERY_INSTRUCTIONS)


async def test_an_assistant_without_a_store_is_not_searched():
    with _handler(store_id=None) as handler, patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend:
        await handler._cp_recover_narrated_search(handler.provider_ws, QUERY)

    backend.assert_not_called()
    assert directed_requests(_sent(handler))[0].startswith(KB_DEAD_TURN_RECOVERY_INSTRUCTIONS)


async def test_a_leak_with_no_pending_question_is_not_searched_but_still_recovers():
    with _handler() as handler, patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend:
        await handler._cp_recover_narrated_search(handler.provider_ws, "")

    backend.assert_not_called()
    assert directed_requests(_sent(handler))[0].startswith(KB_DEAD_TURN_RECOVERY_INSTRUCTIONS)


def test_the_facts_ride_as_evidence_apart_from_the_instructions():
    command = kb_grounded_recovery_command(FACTS, "")

    assert command["response"]["tool_choice"] == "none"
    assert command["response"]["evidence"] == f"{KB_GROUNDED_FACTS_HEADING}\n{FACTS}"
    assert FACTS not in command["response"]["instructions"]


CUT_OFF = "У нас три тарифа. «Росток» — 9 900 рублей в месяц. Второй — «Дерево» за двадцать девять тысяч. Третий — «"


def test_the_re_drive_tells_the_model_what_the_caller_already_heard():
    command = kb_grounded_recovery_command(FACTS, CUT_OFF)
    instructions = command["response"]["instructions"]

    assert CUT_OFF in instructions
    assert KB_ALREADY_HEARD_HEADING in instructions
    assert KB_CONTINUE_RULE in instructions
    assert FACTS not in instructions


def test_nothing_heard_yet_means_no_continue_rule_to_confuse_the_model():
    instructions = kb_grounded_recovery_command(FACTS, "")["response"]["instructions"]

    assert KB_CONTINUE_RULE not in instructions
    assert KB_ALREADY_HEARD_HEADING not in instructions
    assert FACTS not in instructions


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_handoff_announcement_is_history_not_specialist_answer_progress(
    make_leg,
    lifecycle_leg,
    db_session,
    monkeypatch,
):
    team_leg = await lifecycle_leg(make_leg)
    h = team_leg.h
    leg = ParityLeg(team_leg.name, h)
    await leg.caller_says(QUERY)
    caller = h.state.messages[-1]
    announcement = "С вами продолжит Мария из продаж."
    assert await h._cp_play_prepared_reengagement(
        announcement,
        SynthesizedSpeech(RECOVERY_PCM, ()),
        h._cp_caller_turns,
        HeardSourceEnum.ROUTE_ANNOUNCEMENT,
        ResponsePurposeEnum.CONTROL,
    )
    await h._cp_drain_history()
    spoken = h.state.messages[-1]
    await _assert_lifecycle_history(
        team_leg,
        db_session,
        [(QUERY, caller.audio_offset_ms, None), (announcement, spoken.audio_offset_ms, None)],
    )
    assert leg.audio_bytes()
    prepare = AsyncMock(return_value=True)
    native = AsyncMock(return_value=True)
    monkeypatch.setattr(h, "_cp_deliver_speculation", AsyncMock(return_value=False))
    monkeypatch.setattr(h, "_cp_kb_snippets", AsyncMock(return_value=FACTS))
    monkeypatch.setattr(h, "_cp_answer_while_bridging", prepare)
    monkeypatch.setattr(h, "_cp_send_provider", native)
    await h._cp_recover_narrated_search(h.provider_ws, QUERY)

    prepare.assert_awaited_once_with(h.provider_ws, QUERY, FACTS)
    native.assert_not_awaited()
    assert h._cp_spoken_this_turn() == ""
    assert h.state.messages[-1].content == announcement


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("native", [True, False], ids=["native", "off-band"])
async def test_answer_progress_uses_owned_history_not_the_last_assistant_row(
    make_leg,
    native,
    lifecycle_leg,
    db_session,
    monkeypatch,
):
    team_leg = await lifecycle_leg(make_leg)
    h = team_leg.h
    leg = ParityLeg(team_leg.name, h)
    await leg.caller_says(QUERY)
    if native:
        response_id = "resp_owned_price_01"
        await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
        await _lifecycle_event(leg, {"type": "response.output_text.delta", "response_id": response_id, "delta": FACTS})
        await deliver_native_audio(leg, monkeypatch, response_id, RECOVERY_PCM)
        await _lifecycle_event(leg, _lifecycle_done(response_id, FACTS))
    else:
        assert await h._cp_play_prepared_reengagement(
            FACTS,
            SynthesizedSpeech(RECOVERY_PCM, ()),
            h._cp_caller_turns,
            HeardSourceEnum.OFF_BAND_ANSWER,
            ResponsePurposeEnum.ANSWER,
        )
    await h._cp_drain_history()
    first = h._cp_answer_origin
    assert first is not None and first.history is not None
    assert h._cp_spoken_this_turn() == FACTS
    assert leg.audio_bytes()
    h.clock.advance(1)
    next_ws = AsyncMock()
    next_ws.state.name = "OPEN"
    monkeypatch.setattr(control_plane, "connect_realtime_ws", AsyncMock(return_value=next_ws))
    monkeypatch.setattr(h, "_cp_send_session_config", AsyncMock())
    monkeypatch.setattr(h, "_cp_synthesize_reengagement", AsyncMock(return_value=SynthesizedSpeech(RECOVERY_PCM, ())))
    await h._cp_reconnect_session()
    assert h.provider_ws is next_ws
    assert h._cp_spoken_this_turn() == FACTS
    assert await h._cp_play_prepared_reengagement(
        "Секунду, уточняю.",
        SynthesizedSpeech(RECOVERY_PCM, ()),
        h._cp_caller_turns,
        HeardSourceEnum.FILLER,
        ResponsePurposeEnum.CONTROL,
    )
    assert h._cp_spoken_this_turn() == FACTS
    assert await h._cp_play_prepared_reengagement(
        "Включена тысяча минут.",
        SynthesizedSpeech(RECOVERY_PCM, ()),
        h._cp_caller_turns,
        HeardSourceEnum.OFF_BAND_ANSWER,
        ResponsePurposeEnum.ANSWER,
    )
    await h._cp_record_response_history(replace(first.history, content="Росток — 9 900 рублей."), first)
    assert h._cp_spoken_this_turn() == "Включена тысяча минут."
    await _assert_lifecycle_history(
        team_leg, db_session, [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages]
    )
    generation = h._cp_tool_generation()
    with monkeypatch.context() as scope:
        scope.setattr(h, "_cp_tool_generation", lambda: generation + 1)
        assert h._cp_spoken_this_turn() == ""
    assert h._cp_spoken_this_turn() == "Включена тысяча минут."
    h._cp_on_caller_turn()
    assert h._cp_spoken_this_turn() == ""
    assert await h._cp_play_prepared_reengagement(
        "Ответ на следующий вопрос.",
        SynthesizedSpeech(RECOVERY_PCM, ()),
        h._cp_caller_turns,
        HeardSourceEnum.OFF_BAND_ANSWER,
        ResponsePurposeEnum.ANSWER,
    )
    delayed = ResponseOrigin(first.generation, first.caller_turn, first.tools, ResponsePurposeEnum.ANSWER)
    await h._cp_record_response_history(
        MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Поздно сохранённая услышанная речь."),
        delayed,
    )
    assert h._cp_spoken_this_turn() == "Ответ на следующий вопрос."
    await _assert_lifecycle_history(
        team_leg,
        db_session,
        [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages],
    )


DENIAL = "Точно не подскажу. Могу помочь с чем-то ещё?"


def _denial_output(narrated: bool):
    return ResponseOutput(text=DENIAL, citations=[], dispatched_tool=False, narrated_search=narrated)


async def test_a_denial_the_model_never_searched_for_is_counted_but_never_spoken_over():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend", return_value=_backend({"return_value": FACTS})),
    ):
        handler.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content=QUERY))
        question = handler._cp_denial_to_verify(_denial_output(narrated=False), DENIAL)
        assert question == QUERY
        await handler._cp_verify_denial(handler.provider_ws, question, DENIAL)

    assert not [item for item in _sent(handler) if item.get("type") == "response.create"]


OVERHEARD = "слушай а ты бы сама"
CLARIFICATION = "Я не совсем поняла ваш вопрос. Расскажите чуть подробнее?"


@pytest.mark.parametrize(
    ("intent", "corrected"),
    [(CallerIntentEnum.ASIDE, False), (CallerIntentEnum.UNKNOWN, False), (CallerIntentEnum.QUESTION, True)],
)
async def test_a_clarification_is_corrected_from_the_knowledge_base_only_after_a_question_to_us(intent, corrected):
    backend = _backend({"return_value": FACTS})
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend", return_value=backend),
        patch(
            f"{CONTROL_PLANE}.decide_action",
            AsyncMock(return_value=ControlOutcome(ControlAction.STAY, None, None, intent=intent, confidence=0.95)),
        ),
    ):
        handler._cp_hold_aside = AsyncMock()
        handler.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content=OVERHEARD))
        await handler._run_control(list(handler.state.messages), announced_handoff=False)
        question = handler._cp_denial_to_verify(_answer_output(CLARIFICATION, narrated=False), CLARIFICATION)
        assert question == OVERHEARD

        await handler._cp_verify_denial(handler.provider_ws, question, CLARIFICATION)

    assert backend.answer.await_count == int(corrected)


async def test_a_denial_the_store_agrees_with_is_left_alone():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend", return_value=_backend({"return_value": ""})),
    ):
        handler.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content=QUERY))
        await handler._cp_verify_denial(handler.provider_ws, QUERY, DENIAL)

    assert _sent(handler) == []


async def test_an_ordinary_answer_is_never_second_guessed():
    with _handler() as handler:
        handler.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content=QUERY))
        answered = ResponseOutput(
            text="Тариф Росток — 9 900 рублей в месяц.", citations=[], dispatched_tool=False, narrated_search=False
        )

        assert handler._cp_denial_to_verify(answered, answered.text) is None


async def test_a_narrated_search_is_left_to_its_own_recovery():
    with _handler() as handler:
        handler.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content=QUERY))

        assert handler._cp_denial_to_verify(_denial_output(narrated=True), DENIAL) is None


async def test_an_assistant_without_a_knowledge_base_is_never_second_guessed():
    with _handler(store_id=None) as handler:
        handler.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content=QUERY))

        assert handler._cp_denial_to_verify(_denial_output(narrated=False), DENIAL) is None


async def test_the_denial_check_runs_once_per_turn():
    with _handler() as handler:
        handler.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content=QUERY))
        assert handler._cp_denial_to_verify(_denial_output(narrated=False), DENIAL) == QUERY
        handler.debt.denial_checked = True
        assert handler._cp_denial_to_verify(_denial_output(narrated=False), DENIAL) is None

        handler._cp_owe_the_caller()

        assert handler._cp_denial_to_verify(_denial_output(narrated=False), DENIAL) == QUERY


async def test_a_correction_is_not_spoken_over_a_caller_who_started_talking():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend", return_value=_backend({"return_value": FACTS})),
        patch.object(type(handler), "_cp_caller_speaking", property(lambda self: True)),
    ):
        handler.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content=QUERY))
        await handler._cp_verify_denial(handler.provider_ws, QUERY, DENIAL)

    assert _sent(handler) == []


async def test_a_correction_is_not_sent_into_a_session_that_is_ending():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend", return_value=_backend({"return_value": FACTS})),
        patch.object(type(handler), "_reflex_session_live", property(lambda self: False)),
    ):
        handler.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content=QUERY))
        await handler._cp_verify_denial(handler.provider_ws, QUERY, DENIAL)

    assert _sent(handler) == []


async def test_a_correction_reopens_the_debt_so_a_silent_failure_is_noticed():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend", return_value=_backend({"return_value": FACTS})),
    ):
        handler.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content=QUERY))
        handler.debt.owed_since = 0.0
        handler.debt.remedy_attempted = True

        await handler._cp_recover_narrated_search(handler.provider_ws, QUERY)

        assert handler.debt.owed_since > 0.0
        assert handler.debt.remedy_attempted is False


async def test_counting_a_denial_never_owes_the_caller_another_turn():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend", return_value=_backend({"return_value": FACTS})),
    ):
        handler.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content=QUERY))
        handler.debt.owed_since = 0.0

        await handler._cp_verify_denial(handler.provider_ws, QUERY, DENIAL)

        assert handler.debt.owed_since == 0.0


async def test_a_correction_that_was_never_sent_leaves_the_debt_alone():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend", return_value=_backend({"return_value": ""})),
    ):
        handler.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content=QUERY))
        handler.debt.owed_since = 0.0

        await handler._cp_verify_denial(handler.provider_ws, QUERY, DENIAL)

        assert handler.debt.owed_since == 0.0


def _answer_output(text: str, narrated: bool):
    return ResponseOutput(text=text, citations=[], dispatched_tool=False, narrated_search=narrated)


async def test_a_correction_that_reached_the_caller_says_so(caplog):
    with _handler() as handler:
        handler._cp_owe_the_remedy()

        with caplog.at_level(logging.WARNING, logger=COMPENSATION_LOGGER):
            handler._cp_settle_correction(_answer_output(FACTS, narrated=False), heard=True, committable=FACTS)

    settled = [m for m in caplog.messages if CompensationEnum.KB_CORRECTION_OUTCOME.value in m]
    assert len(settled) == 1
    assert "heard=True" in settled[0]
    assert "denied=False" in settled[0]


async def test_a_correction_the_caller_never_heard_says_so(caplog):
    with _handler() as handler:
        handler._cp_owe_the_remedy()

        with caplog.at_level(logging.WARNING, logger=COMPENSATION_LOGGER):
            handler._cp_settle_correction(_answer_output(DENIAL, narrated=False), heard=False, committable="")

    settled = [m for m in caplog.messages if CompensationEnum.KB_CORRECTION_OUTCOME.value in m]
    assert len(settled) == 1
    assert "heard=False" in settled[0]


async def test_an_ordinary_turn_reports_no_correction_outcome(caplog):
    with _handler() as handler, caplog.at_level(logging.WARNING, logger=COMPENSATION_LOGGER):
        handler._cp_settle_correction(_answer_output("Тариф Росток.", narrated=False), heard=True, committable="x")

    assert [m for m in caplog.messages if CompensationEnum.KB_CORRECTION_OUTCOME.value in m] == []


async def test_the_outcome_is_reported_from_the_real_response_path(caplog):
    spoken = [{"content": [{"type": "output_audio", "transcript": "Тариф Росток — 9 900 рублей в месяц."}]}]
    with _handler() as handler:
        handler.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content=QUERY))
        handler._cp_owe_the_remedy()
        handler.turn.audio_forwarded = True

        with caplog.at_level(logging.WARNING, logger=COMPENSATION_LOGGER):
            await handler._handle_response_done({"response": {"output": spoken}})
            await handler._cp_await_tail()

    settled = [m for m in caplog.messages if CompensationEnum.KB_CORRECTION_OUTCOME.value in m]
    assert len(settled) == 1
    assert "9 900" in settled[0]


KB_MISS_SPOKEN = "Точно не подскажу. Могу помочь с чем-то ещё?"


async def test_the_denial_path_stays_silent_while_the_narrated_path_still_recovers():
    with _handler() as handler, patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend:
        backend.return_value.search = AsyncMock(return_value=FACTS)
        await handler._cp_verify_denial(handler.provider_ws, "сколько это стоит", KB_MISS_SPOKEN)

    assert not [item for item in _sent(handler) if item.get("type") == "response.create"]


@pytest.mark.parametrize(
    "said",
    [
        "У меня нет такой информации в базе знаний. Могу помочь с чем-то ещё?",
        "К сожалению, в моей базе знаний нет данных о ценах. Рекомендую посмотреть актуальные тарифы на сайте.",
        "Да, я точно выполнила поиск по базе знаний — информации о ценах там нет.",
        "К сожалению, в моей базе знаний нет сведений об условиях партнёрской программы.",
        "К сожалению, конкретные цены я не могу назвать прямо сейчас. Рекомендую заглянуть на страницу «Цены».",
        "Точнее сказать не смогу, к сожалению.",
        "Я не совсем поняла, что вы имеете в виду. Расскажите чуть подробнее, чем могу помочь?",
        "Я не совсем поняла. Расскажите подробнее, что вас интересует про…",
    ],
)
def test_every_denial_the_model_actually_spoke_is_seen(said: str):
    assert ResponseOutput(
        text=said,
        citations=[],
        dispatched_tool=False,
        narrated_search=False,
    ).denied_the_knowledge_base()


@pytest.mark.parametrize(
    "said",
    [
        "У нас три тарифа: «Росток» — 9 900 рублей в месяц.",
        "Я помогаю бизнесу с телефонными звонками: принимаю входящие и совершаю исходящие.",
        "В базе знаний есть подробное описание тарифов — сейчас расскажу.",
        "Записала вас на среду. Что-нибудь ещё?",
    ],
)
def test_an_answer_that_mentions_the_knowledge_base_is_not_a_denial(said: str):
    assert not ResponseOutput(
        text=said,
        citations=[],
        dispatched_tool=False,
        narrated_search=False,
    ).denied_the_knowledge_base()


@pytest.mark.parametrize(
    "said",
    [
        "Я не совсем поняла, что вы имеете в виду. Расскажите чуть подробнее.",
        "Я не совсем поняла. Расскажите подробнее, что вас интересует про…",
    ],
)
def test_a_generic_clarification_is_suppressed_when_prefetch_already_found_an_answer(said: str):
    with _handler() as handler:
        handler._cp_kb_has_an_answer = lambda: True

        handler._cp_on_text_delta(said, frozenset())

    assert handler.turn.denial_suppressed is True


@pytest.mark.parametrize("question", ["Цена?", "А парковка?", "сколько стоит окрашивание в один тон"])
def test_a_generic_clarification_is_suppressed_for_a_classified_question_before_prefetch_finishes(question):
    with _handler() as handler:
        handler._cp_kb_has_an_answer = lambda: False
        handler._cp_pending_caller_text = lambda: question
        handler._cp_caller_intent = CallerIntentEnum.QUESTION

        handler._cp_on_text_delta("Я не совсем поняла. Расскажите подробнее.", frozenset())

    assert handler.turn.denial_suppressed is True


@pytest.mark.parametrize("garble", ["а дегенерация", "мы занимаемся", "ну э-э", "алло"])
def test_a_clarification_of_a_fragment_or_a_garble_is_the_right_reply_and_plays(garble):
    with _handler() as handler:
        handler._cp_kb_has_an_answer = lambda: False
        handler._cp_pending_caller_text = lambda: garble

        handler._cp_on_text_delta("Не совсем поняла. Расскажите подробнее, чем занимается ваш бизнес.", frozenset())

    assert handler.turn.denial_suppressed is False


def test_a_fact_denial_is_suppressed_even_for_a_short_caller_line():
    with _handler() as handler:
        handler._cp_kb_has_an_answer = lambda: False
        handler._cp_pending_caller_text = lambda: "парковка есть"

        handler._cp_on_text_delta("К сожалению, не подскажу.", frozenset())

    assert handler.turn.denial_suppressed is True


def test_a_generic_clarification_is_not_suppressed_without_a_knowledge_base():
    with _handler(store_id=None) as handler:
        handler._cp_on_text_delta("Я не совсем поняла. Расскажите подробнее.", frozenset())

    assert handler.turn.denial_suppressed is False


def test_the_detector_and_the_prompt_it_watches_cannot_drift_apart():
    taught = re.findall(r"(?:например: |или )«([^»]+)»", KNOWLEDGE_BASE_HINT)
    examples = [phrase for phrase in taught if "не подскажу" in phrase or "не знаю" in phrase]

    assert len(examples) >= 2
    assert [phrase for phrase in examples if KB_DENIAL_PATTERN.search(phrase)] == examples


async def test_a_narrated_search_is_answered_off_band_and_spoken_not_re_driven():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend,
    ):
        backend.return_value.search = AsyncMock(return_value=FACTS)
        backend.return_value.answer = AsyncMock(return_value=KbAnswer("Стрижка стоит 2 500 рублей.", 10, 5))
        handler._cp_play_reengagement = AsyncMock(return_value=True)
        await handler._cp_recover_narrated_search(handler.provider_ws, QUERY)

    handler._cp_play_reengagement.assert_not_awaited()
    assert _prepared_spoken(handler) == ["Стрижка стоит 2 500 рублей."]
    assert not [item for item in _sent(handler) if item.get("type") == "response.create"]
    assert handler.debt.owed_since == 0.0


async def test_an_existing_bridge_still_uses_the_stronger_off_band_answer_not_a_re_drive():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend,
    ):
        backend.return_value.search = AsyncMock(return_value=FACTS)
        backend.return_value.answer = AsyncMock(return_value=KbAnswer("Стрижка стоит 2 500 рублей.", 10, 5))
        handler._cp_play_reengagement = AsyncMock(return_value=True)
        handler.state.messages = [
            MessageInput(speaker=SpeakerEnum.CALLER, content=QUERY),
            MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Одну секунду, пожалуйста."),
        ]

        await handler._cp_recover_narrated_search(handler.provider_ws, QUERY)

    handler._cp_play_reengagement.assert_not_awaited()
    assert _prepared_spoken(handler) == ["Стрижка стоит 2 500 рублей."]
    assert not [item for item in _sent(handler) if item.get("type") == "response.create"]
    instructions = backend.return_value.answer.await_args.args[4]
    assert FACTS in instructions


async def test_consecutive_rescues_rotate_the_bridge_line_instead_of_repeating_it():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend,
    ):
        backend.return_value.search = AsyncMock(return_value=FACTS)
        released = asyncio.Event()

        async def answer(*args):
            await released.wait()
            return KbAnswer("Стрижка стоит 2 500 рублей.", 10, 5)

        async def play(text, pcm, turn, source, purpose):
            if text in TOOL_FILLER_LINES:
                released.set()
            return True

        backend.return_value.answer = AsyncMock(side_effect=answer)
        handler._cp_play_prepared_reengagement.side_effect = play
        await handler._cp_recover_narrated_search(handler.provider_ws, QUERY)
        handler.state.messages = []
        handler._cp_caller_turns += 1
        released.clear()
        await handler._cp_recover_narrated_search(handler.provider_ws, QUERY)

    spoken = _prepared_spoken(handler)
    bridges = [line for line in spoken if line in TOOL_FILLER_LINES]
    assert len(bridges) == 2
    assert bridges[0] != bridges[1]


async def test_the_session_is_told_what_the_caller_heard_since_yandex_rejects_assistant_items():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend,
    ):
        backend.return_value.search = AsyncMock(return_value=FACTS)
        backend.return_value.answer = AsyncMock(return_value=KbAnswer("Стрижка стоит 2 500 рублей.", 0, 0))
        handler._cp_play_reengagement = AsyncMock(return_value=True)
        await handler._cp_recover_narrated_search(handler.provider_ws, QUERY)

    injected = [item for item in _sent(handler) if item.get("type") == "conversation.item.create"]
    assert len(injected) == 1
    said = injected[0]["item"]["content"][0]["text"]
    assert injected[0]["item"]["role"] == "user"
    assert "Стрижка стоит 2 500 рублей." in said


async def test_a_silent_off_band_answer_falls_back_to_the_grounded_re_drive():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend,
    ):
        backend.return_value.search = AsyncMock(return_value=FACTS)
        backend.return_value.answer = AsyncMock(return_value=KbAnswer(None))
        handler._cp_play_reengagement = AsyncMock(return_value=True)
        await handler._cp_recover_narrated_search(handler.provider_ws, QUERY)

    assert _prepared_spoken(handler) == []
    assert [item for item in _sent(handler) if item.get("type") == "response.create"]


async def test_the_off_band_answer_never_talks_over_a_turn_the_model_already_spoke():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend,
    ):
        backend.return_value.search = AsyncMock(return_value=FACTS)
        backend.return_value.answer = AsyncMock(return_value=KbAnswer("Стрижка стоит 2 500 рублей."))
        handler._cp_play_reengagement = AsyncMock(return_value=True)
        handler.state.messages = [
            MessageInput(speaker=SpeakerEnum.CALLER, content=QUERY),
            MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Точно не подскажу."),
        ]
        await handler._cp_recover_narrated_search(handler.provider_ws, QUERY)

    handler._cp_play_reengagement.assert_not_awaited()


async def test_a_silent_denial_gets_the_facts_spoken_off_band_not_a_re_drive():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend,
    ):
        backend.return_value.search = AsyncMock(return_value=FACTS)
        backend.return_value.answer = AsyncMock(return_value=KbAnswer("Стрижка стоит 2 500 рублей."))
        handler._cp_play_reengagement = AsyncMock(return_value=True)
        handler.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content=QUERY))
        await handler._cp_verify_denial(handler.provider_ws, QUERY, DENIAL)

    handler._cp_play_reengagement.assert_not_awaited()
    assert _prepared_spoken(handler) == ["Стрижка стоит 2 500 рублей."]
    assert not [item for item in _sent(handler) if item.get("type") == "response.create"]


async def test_a_suppressed_denial_with_no_off_band_answer_still_speaks_the_models_own_words():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend,
    ):
        backend.return_value.search = AsyncMock(return_value="")
        backend.return_value.answer = AsyncMock(return_value=KbAnswer(None))
        handler._cp_play_reengagement = AsyncMock(return_value=True)
        handler.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content=QUERY))

        await handler._cp_replace_suppressed_denial("Точно не подскажу. Могу помочь с чем-то ещё?")

    spoken = [call.args[0] for call in handler._cp_play_reengagement.await_args_list]
    assert spoken == ["Точно не подскажу. Могу помочь с чем-то ещё?"]


async def test_a_suppressed_denial_prefers_the_off_band_answer_over_the_denial():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend,
    ):
        backend.return_value.search = AsyncMock(return_value=FACTS)
        backend.return_value.answer = AsyncMock(return_value=KbAnswer("Стрижка стоит 2 500 рублей."))
        handler._cp_play_reengagement = AsyncMock(return_value=True)
        handler.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content=QUERY))

        await handler._cp_replace_suppressed_denial("Точно не подскажу.")

    handler._cp_play_reengagement.assert_not_awaited()
    assert _prepared_spoken(handler) == ["Стрижка стоит 2 500 рублей."]


async def test_speaking_for_a_suppressed_turn_settles_it_so_the_ladder_never_re_prompts():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend,
    ):
        backend.return_value.search = AsyncMock(return_value=FACTS)
        backend.return_value.answer = AsyncMock(return_value=KbAnswer("Стрижка стоит 2 500 рублей."))
        handler._cp_play_reengagement = AsyncMock(return_value=True)
        handler.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content=QUERY))

        spoke = await handler._cp_replace_suppressed_denial("Точно не подскажу.")

    assert spoke is True


async def test_recovery_reuses_the_turns_prefetched_search_instead_of_paying_twice():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend,
    ):
        backend.return_value.search = AsyncMock()
        backend.return_value.answer = AsyncMock(return_value=KbAnswer("Стрижка стоит 1500 рублей."))
        handler._cp_play_reengagement = AsyncMock(return_value=True)
        handler._cp_kb_prefetch_query = QUERY
        handler._cp_kb_prefetch = asyncio.create_task(_resolved(FACTS))
        await asyncio.sleep(0.01)

        await handler._cp_recover_narrated_search(handler.provider_ws, QUERY)

    backend.return_value.search.assert_not_awaited()


async def test_recovery_awaits_an_inflight_prefetch_instead_of_starting_a_second_search():
    release_search = asyncio.Event()

    async def _search(*args):
        await release_search.wait()
        return FACTS

    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend,
    ):
        backend.return_value.search = AsyncMock(side_effect=_search)
        handler._cp_launch_kb_prefetch(QUERY)
        await asyncio.sleep(0)

        snippets = asyncio.create_task(handler._cp_kb_snippets(QUERY))
        await asyncio.sleep(0)
        backend.return_value.search.assert_awaited_once_with(STORE_ID, QUERY)
        release_search.set()

        assert await snippets == FACTS

    backend.return_value.search.assert_awaited_once()


async def test_a_recovery_that_outlives_a_requested_reconnect_never_writes_to_the_condemned_session():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend,
    ):

        async def condemn_the_session_mid_search(*args):
            handler._reconnect_requested = True
            return FACTS

        backend.return_value.search = AsyncMock(side_effect=condemn_the_session_mid_search)
        backend.return_value.answer = AsyncMock(return_value=KbAnswer("Росток — 9 900 ₽ в месяц.", 10, 5))
        handler._cp_play_reengagement = AsyncMock(return_value=True)
        await handler._cp_recover_narrated_search(handler.provider_ws, QUERY)

    assert _sent(handler) == []
    assert _prepared_spoken(handler) == []
    handler._cp_play_reengagement.assert_not_awaited()


def _slow_search(searching: asyncio.Event, release: asyncio.Event):
    async def search(store_id, query):
        if query != QUERY:
            return FACTS
        searching.set()
        await release.wait()
        return FACTS

    return search


async def test_the_debt_watchdog_never_reconnects_while_our_own_kb_recovery_is_still_working():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend,
    ):
        searching, release = asyncio.Event(), asyncio.Event()
        backend.return_value.search = AsyncMock(side_effect=_slow_search(searching, release))
        backend.return_value.answer = AsyncMock(return_value=KbAnswer("Росток — 9 900 ₽ в месяц.", 10, 5))
        handler._cp_play_reengagement = AsyncMock(return_value=True)
        handler.debt.remedy_attempted = True
        recovery = asyncio.create_task(handler._cp_recover_narrated_search(handler.provider_ws, QUERY))
        await searching.wait()
        handler.debt.owed_since = handler.clock.now() - TIMEOUTS.PROVIDER_QUIET_DEADLINE * 4

        await handler._cp_settle_response_debt()
        assert handler._reconnect_requested is False
        assert handler.debt.owed_since

        release.set()
        await recovery

    assert handler._reconnect_requested is False
    assert _prepared_spoken(handler) == ["Росток — 9 900 ₽ в месяц."]


async def test_the_watchdog_gate_lifts_once_the_recovery_has_finished():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend,
    ):
        searching, release = asyncio.Event(), asyncio.Event()
        backend.return_value.search = AsyncMock(side_effect=_slow_search(searching, release))
        backend.return_value.answer = AsyncMock(return_value=KbAnswer("Росток — 9 900 ₽ в месяц.", 10, 5))
        handler._cp_play_reengagement = AsyncMock(return_value=True)
        handler.debt.remedy_attempted = True
        recovery = asyncio.create_task(handler._cp_recover_narrated_search(handler.provider_ws, QUERY))
        await searching.wait()
        release.set()
        await recovery
        handler.debt.answered_turn = -1
        handler.debt.owed_since = handler.clock.now() - TIMEOUTS.PROVIDER_QUIET_DEADLINE * 4

        await handler._cp_settle_response_debt()

    assert handler._reconnect_requested is True


async def test_a_recovery_for_a_superseded_turn_does_not_shield_the_current_turn():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend,
    ):
        searching, release = asyncio.Event(), asyncio.Event()
        backend.return_value.search = AsyncMock(side_effect=_slow_search(searching, release))
        backend.return_value.answer = AsyncMock(return_value=KbAnswer("Росток — 9 900 ₽ в месяц.", 10, 5))
        handler._cp_play_reengagement = AsyncMock(return_value=True)
        handler.debt.remedy_attempted = True
        recovery = asyncio.create_task(handler._cp_recover_narrated_search(handler.provider_ws, QUERY))
        await searching.wait()
        handler._cp_caller_turns += 1
        handler.debt.owed_since = handler.clock.now() - TIMEOUTS.PROVIDER_QUIET_DEADLINE * 4

        await handler._cp_settle_response_debt()
        assert handler._reconnect_requested is True

        release.set()
        await recovery

    assert _prepared_spoken(handler) == []


async def test_the_dead_air_bridge_still_fires_while_a_recovery_is_in_flight():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend,
    ):
        searching, release = asyncio.Event(), asyncio.Event()
        backend.return_value.search = AsyncMock(side_effect=_slow_search(searching, release))
        backend.return_value.answer = AsyncMock(return_value=KbAnswer("Росток — 9 900 ₽ в месяц.", 10, 5))
        handler._cp_play_reengagement = AsyncMock(return_value=True)
        handler.debt.remedy_attempted = True
        recovery = asyncio.create_task(handler._cp_recover_narrated_search(handler.provider_ws, QUERY))
        await searching.wait()
        handler._cp_kb_prefetch_query = SPECULATED_QUERY
        handler._cp_kb_prefetch = asyncio.create_task(_resolved(FACTS))
        handler._cp_launch_kb_speculation(SPECULATED_QUERY)
        await handler._cp_kb_speculation
        handler.debt.owed_since = handler.clock.now() - TIMEOUTS.PROVIDER_QUIET_DEADLINE * 4

        await handler._cp_settle_response_debt()
        assert _prepared_spoken(handler) == ["Росток — 9 900 ₽ в месяц."]
        assert handler._reconnect_requested is False

        release.set()
        await recovery

    assert _prepared_spoken(handler) == ["Росток — 9 900 ₽ в месяц."]


async def test_a_stale_prefetch_from_another_turn_is_never_reused():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend,
    ):
        backend.return_value.search = AsyncMock(return_value=FACTS)
        backend.return_value.answer = AsyncMock(return_value=KbAnswer(None))
        handler._cp_play_reengagement = AsyncMock(return_value=True)
        handler._cp_kb_prefetch_query = "совсем другой вопрос"
        handler._cp_kb_prefetch = asyncio.create_task(_resolved("нерелевантные куски"))
        await asyncio.sleep(0.01)

        await handler._cp_recover_narrated_search(handler.provider_ws, QUERY)

    backend.return_value.search.assert_awaited_once()


async def test_every_off_band_search_lands_in_cost_events():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend,
        patch(f"{CONTROL_PLANE}.CostService") as costs,
    ):
        backend.return_value.search = AsyncMock(return_value=FACTS)
        costs.record_chat_completion = AsyncMock()
        handler._cp_launch_kb_prefetch("сколько стоит стрижка")
        await handler._cp_kb_prefetch

    kwargs = costs.record_chat_completion.await_args.kwargs
    assert kwargs["file_search_requests"] == 1


async def test_a_recovery_with_no_evidence_never_speaks_the_lookup_bridge():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend,
    ):
        backend.return_value.search = AsyncMock(return_value="")
        handler._cp_play_reengagement = AsyncMock(return_value=True)
        await handler._cp_recover_narrated_search(handler.provider_ws, QUERY)

    handler._cp_play_reengagement.assert_not_awaited()


async def test_forced_retrieval_and_answer_tts_run_while_the_lookup_bridge_is_playing():
    answer_started = asyncio.Event()
    release_answer = asyncio.Event()
    answer_tts_started = asyncio.Event()

    async def _answer(*args):
        answer_started.set()
        await release_answer.wait()
        return KbAnswer("Стрижка стоит 2 500 рублей.", 10, 5)

    async def _play(text, pcm, turn, source, purpose):
        if text in TOOL_FILLER_LINES:
            await asyncio.wait_for(answer_started.wait(), 0.1)
            release_answer.set()
            await asyncio.wait_for(answer_tts_started.wait(), 0.1)
        return True

    async def _synthesize(text):
        if text == "Стрижка стоит 2 500 рублей.":
            answer_tts_started.set()
        return SynthesizedSpeech(b"\x00\x00", ())

    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend,
    ):
        backend.return_value.answer = _answer
        handler._cp_play_prepared_reengagement = AsyncMock(side_effect=_play)
        handler._cp_synthesize_reengagement = AsyncMock(side_effect=_synthesize)
        handler._cp_pending_caller_text = lambda: QUERY
        async with asyncio.timeout(2):
            assert await handler._cp_replace_suppressed_denial("У меня нет такой информации.") is True

    spoken = _prepared_spoken(handler)
    assert spoken[0] in TOOL_FILLER_LINES
    assert spoken[1:] == ["Стрижка стоит 2 500 рублей."]
    assert handler.debt.answered_turn == handler._cp_caller_turns


async def test_narrated_and_denial_recovery_share_one_bridged_answer_attempt():
    started = asyncio.Event()
    release = asyncio.Event()

    async def _attempt(*args):
        started.set()
        await release.wait()
        return True

    with _handler() as handler:
        handler._cp_answer_kb_once = AsyncMock(side_effect=_attempt)
        narrated = asyncio.create_task(handler._cp_answer_while_bridging(handler.provider_ws, QUERY, FACTS))
        await started.wait()
        denial = asyncio.create_task(handler._cp_answer_while_bridging(handler.provider_ws, QUERY, FACTS))
        await asyncio.sleep(0)

        handler._cp_answer_kb_once.assert_awaited_once_with(
            handler.provider_ws,
            QUERY,
            FACTS,
            (handler._cp_tool_generation(), handler._cp_caller_turns),
            True,
            "recovered",
        )
        release.set()

        assert await asyncio.gather(narrated, denial) == [True, True]


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("phase", ["answer", "synthesis"])
async def test_recovery_adopts_in_flight_preparation_without_repeating_paid_work(
    make_leg,
    phase,
    lifecycle_leg,
    db_session,
    monkeypatch,
):
    team_leg = await lifecycle_leg(make_leg)
    h = team_leg.h
    leg = ParityLeg(team_leg.name, h)
    team_leg.dispatcher.vector_store_id = STORE_ID
    h._cp_play_reengagement = type(h)._cp_play_reengagement.__get__(h)
    h._cp_on_caller_turn()
    await h._cp_commit_caller_turn(QUERY, TurnPlacementEnum.NEW_TURN)
    entered, release = asyncio.Event(), asyncio.Event()

    async def answer(*args):
        if phase == "answer":
            entered.set()
            await release.wait()
        return KbAnswer(FACTS, 10, 5)

    async def synth(*args, **kwargs):
        if phase == "synthesis":
            entered.set()
            await release.wait()
        return SynthesizedSpeech(RECOVERY_PCM, ())

    async def bridge(pending, text):
        release.set()
        return True

    backend = SimpleNamespace(search=AsyncMock(return_value=FACTS), answer=AsyncMock(side_effect=answer))
    synthesize = AsyncMock(side_effect=synth)
    monkeypatch.setattr(control_plane, "get_knowledge_backend", lambda: backend)
    monkeypatch.setattr(control_plane, "synthesize_timed_line", synthesize)
    monkeypatch.setattr(control_plane, "TIMEOUTS", replace(TIMEOUTS, KB_SPECULATION_WAIT=0.01))
    monkeypatch.setattr(control_plane.CostService, "record_chat_completion", AsyncMock())
    monkeypatch.setattr(control_plane.CostService, "record_cost", AsyncMock())
    h._cp_bridge_the_wait = bridge
    h._cp_launch_kb_prefetch(QUERY)
    h._cp_launch_kb_speculation(QUERY)
    try:
        await asyncio.wait_for(entered.wait(), 2)
        await asyncio.wait_for(h._cp_recover_narrated_search(h.provider_ws, QUERY), 2)
        await h._cp_drain_history()
        backend.search.assert_awaited_once()
        backend.answer.assert_awaited_once()
        synthesize.assert_awaited_once()
        assert leg.audio_bytes() == (RECOVERY_PCM if leg.name == "web" else lin2ulaw(RECOVERY_PCM))
        assert await leg.assistant_lines() == [FACTS]
        assert h.debt.answered_turn == h._cp_caller_turns
        await _assert_lifecycle_history(
            team_leg,
            db_session,
            [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages],
        )
    finally:
        release.set()
        h._cancel_control_tail()
        await h._cp_drain_history()
        await h._cp_drain_costs()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("filler", ["obsolete", "failed", "stalled", "waiting", "interrupted"])
async def test_optional_filler_never_withholds_a_prepared_answer(
    make_leg,
    filler,
    lifecycle_leg,
    db_session,
    monkeypatch,
):
    team_leg = await lifecycle_leg(make_leg)
    h = team_leg.h
    leg = ParityLeg(team_leg.name, h)
    team_leg.dispatcher.vector_store_id = STORE_ID
    h._cp_play_reengagement = type(h)._cp_play_reengagement.__get__(h)
    h._cp_on_caller_turn()
    await h._cp_commit_caller_turn(QUERY, TurnPlacementEnum.NEW_TURN)
    answer_released = asyncio.Event()
    answer_synthesized = asyncio.Event()
    filler_cancelled = asyncio.Event()
    filler_pcm = b"\x00\x10" * 480
    send_audio = h._cp_send_audio_chunk

    async def send(pcm, rate):
        sent = await send_audio(pcm, rate)
        if filler in {"waiting", "interrupted"} and not answer_released.is_set():
            answer_released.set()
            if filler == "interrupted":
                h._cp_on_caller_turn()
                h.turn.caller_speaking = True
        return sent

    async def answer(*args):
        await answer_released.wait()
        return KbAnswer(FACTS)

    async def synth(text, *args, **kwargs):
        if text == FACTS:
            answer_synthesized.set()
            return SynthesizedSpeech(RECOVERY_PCM, ())
        assert text == TOOL_FILLER_LINES[0]
        if filler in {"waiting", "interrupted"}:
            return SynthesizedSpeech(filler_pcm, ())
        answer_released.set()
        await answer_synthesized.wait()
        if filler == "stalled":
            try:
                await asyncio.Event().wait()
            finally:
                filler_cancelled.set()
        await asyncio.sleep(0)
        return None if filler == "failed" else SynthesizedSpeech(filler_pcm, ())

    backend = SimpleNamespace(answer=AsyncMock(side_effect=answer))
    monkeypatch.setattr(control_plane, "get_knowledge_backend", lambda: backend)
    monkeypatch.setattr(control_plane, "synthesize_timed_line", synth)
    monkeypatch.setattr(control_plane.CostService, "record_chat_completion", AsyncMock())
    monkeypatch.setattr(control_plane.CostService, "record_cost", AsyncMock())
    h._cp_send_audio_chunk = send
    try:
        async with asyncio.timeout(2):
            assert await h._cp_answer_while_bridging(h.provider_ws, QUERY, FACTS)
        frame_bytes = int(h._cp_audio_rate * 2 * h._cp_chunk_seconds)
        heard_filler = filler_pcm[:frame_bytes] if filler == "interrupted" else filler_pcm
        expected_pcm = (heard_filler if filler in {"waiting", "interrupted"} else b"") + (
            RECOVERY_PCM if filler != "interrupted" else b""
        )
        expected_lines = (
            [""] if filler == "interrupted" else ([TOOL_FILLER_LINES[0], FACTS] if filler == "waiting" else [FACTS])
        )
        assert leg.audio_bytes() == (expected_pcm if leg.name == "web" else lin2ulaw(expected_pcm))
        assert await leg.assistant_lines() == expected_lines
        if filler == "stalled":
            assert filler_cancelled.is_set()
        if filler == "interrupted":
            assert h.state.messages[-1].interrupted
        await _assert_lifecycle_history(
            team_leg,
            db_session,
            [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages],
        )
    finally:
        answer_released.set()
        h._cancel_control_tail()
        await h._cp_drain_history()
        await h._cp_drain_costs()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("phase", ["synthesis", "playback"])
async def test_optional_filler_never_replaces_existing_speech(make_leg, phase, lifecycle_leg, db_session, monkeypatch):
    team_leg = await lifecycle_leg(make_leg)
    h = team_leg.h
    leg = ParityLeg(team_leg.name, h)
    h._cp_play_reengagement = type(h)._cp_play_reengagement.__get__(h)
    entered, release, pending_release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    send_audio = h._cp_send_audio_chunk

    async def synth(text, *args, **kwargs):
        if text == FACTS and phase == "synthesis":
            entered.set()
            await release.wait()
        return SynthesizedSpeech(RECOVERY_PCM, ())

    async def send(pcm, rate):
        if phase == "playback" and not entered.is_set():
            entered.set()
            await release.wait()
        return await send_audio(pcm, rate)

    monkeypatch.setattr(control_plane, "synthesize_timed_line", synth)
    monkeypatch.setattr(control_plane.CostService, "record_cost", AsyncMock())
    h._cp_send_audio_chunk = send
    speech = asyncio.create_task(
        h._cp_play_reengagement(
            FACTS,
            HeardSourceEnum.OFF_BAND_ANSWER,
            ResponsePurposeEnum.ANSWER,
        )
    )
    pending = asyncio.create_task(pending_release.wait())
    bridge = None
    try:
        async with asyncio.timeout(2):
            await entered.wait()
            bridge = asyncio.create_task(h._cp_bridge_the_wait(pending, TOOL_FILLER_LINES[0]))
            for _ in range(10):
                await asyncio.sleep(0)
            release.set()
            assert await bridge is False
            assert await speech is True
        assert await leg.assistant_lines() == [FACTS]
        assert leg.audio_bytes() == (RECOVERY_PCM if leg.name == "web" else lin2ulaw(RECOVERY_PCM))
        await _assert_lifecycle_history(
            team_leg,
            db_session,
            [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages],
        )
    finally:
        release.set()
        pending_release.set()
        await asyncio.gather(*(task for task in (speech, pending, bridge) if task is not None), return_exceptions=True)
        await h._cp_drain_history()
        await h._cp_drain_costs()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("answers", [False, True], ids=["silent-retry", "useful-retry"])
async def test_response_retry_has_its_own_quiet_deadline_without_resetting_caller_wait(
    make_leg,
    answers,
    lifecycle_leg,
    db_session,
    monkeypatch,
):
    team_leg = await lifecycle_leg(make_leg)
    h = team_leg.h
    leg = ParityLeg(team_leg.name, h)
    h.clock.advance(10)
    h.state.waiting_for_initial_greeting = False
    h._cp_on_caller_turn()
    await h._cp_commit_caller_turn(QUERY, TurnPlacementEnum.NEW_TURN)
    owed_since = h.debt.owed_since
    h.clock.advance(TIMEOUTS.PROVIDER_QUIET_DEADLINE + 0.1)

    await h._maybe_recover_dead_turn(False, False, False, None, TurnVerdictEnum.EMPTY, "")
    assert any(orjson.loads(call.args[0])["type"] == "response.create" for call in h.provider_ws.send.await_args_list)
    await h._cp_tick_response_debt()
    assert not h._reconnect_requested
    assert h.debt.owed_since == owed_since
    h.clock.advance(TIMEOUTS.PROVIDER_QUIET_DEADLINE - 0.1)
    await h._cp_tick_response_debt()
    assert not h._reconnect_requested

    if answers:
        response_id = "resp_fresh_retry_01"
        await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
        await _lifecycle_event(leg, {"type": "response.output_text.delta", "response_id": response_id, "delta": FACTS})
        heard = await deliver_native_audio(leg, monkeypatch, response_id, RECOVERY_PCM)
        await _lifecycle_event(leg, _lifecycle_done(response_id, FACTS))
        await h._cp_await_tail()
        assert leg.audio_bytes() == heard
        assert await leg.assistant_lines() == [FACTS]
        await _assert_lifecycle_history(
            team_leg,
            db_session,
            [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages],
        )
    h.clock.advance(0.2)
    await h._cp_tick_response_debt()
    assert h._reconnect_requested is (not answers)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("boundary", ["unchanged", "caller", "assistant", "socket", "failed"])
async def test_only_a_current_successful_request_refreshes_the_response_deadline(make_leg, boundary):
    leg = make_leg(clock=DrivenClock())
    h = leg.h
    ws = h.provider_ws
    entered, release = asyncio.Event(), asyncio.Event()
    h.clock.advance(10)

    async def send(payload):
        entered.set()
        await release.wait()
        if boundary == "failed":
            raise ConnectionError("response request was not accepted")

    ws.send.side_effect = send
    task = asyncio.create_task(h._cp_redrive_answer(ws, kb_grounded_recovery_command(FACTS, ""), None))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        if boundary == "caller":
            h._cp_on_caller_turn()
        elif boundary == "assistant":
            leg.dispatcher.retarget(leg.dispatcher.ctx)
        elif boundary == "socket":
            h.provider_ws = AsyncMock()
        h.clock.advance(1)
        release.set()
        await asyncio.wait_for(task, 2)
        assert h.turn.last_response_request_monotonic == (h.clock.now() if boundary == "unchanged" else 0.0)
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("denial_first", [False, True])
async def test_a_denial_recovery_cannot_interrupt_the_prepared_answer_already_being_delivered(
    make_leg,
    denial_first,
    lifecycle_leg,
    db_session,
    monkeypatch,
):
    team_leg = await lifecycle_leg(make_leg)
    h = team_leg.h
    leg = ParityLeg(team_leg.name, h)
    team_leg.dispatcher.vector_store_id = STORE_ID
    h._cp_play_reengagement = type(h)._cp_play_reengagement.__get__(h)
    h._cp_on_caller_turn()
    await h._cp_commit_caller_turn(QUERY, TurnPlacementEnum.NEW_TURN)
    backend = SimpleNamespace(search=AsyncMock(return_value=FACTS), answer=AsyncMock(return_value=KbAnswer(FACTS)))
    synth = AsyncMock(return_value=SynthesizedSpeech(RECOVERY_PCM, ()))
    monkeypatch.setattr(control_plane, "get_knowledge_backend", lambda: backend)
    monkeypatch.setattr(control_plane, "synthesize_timed_line", synth)
    monkeypatch.setattr(control_plane.CostService, "record_chat_completion", AsyncMock())
    monkeypatch.setattr(control_plane.CostService, "record_cost", AsyncMock())
    h._cp_launch_kb_prefetch(QUERY)
    h._cp_launch_kb_speculation(QUERY)
    await h._cp_kb_speculation
    entered, release = asyncio.Event(), asyncio.Event()
    send_audio = h._cp_send_audio_chunk

    async def blocked_send(pcm, rate):
        entered.set()
        await release.wait()
        return await send_audio(pcm, rate)

    h._cp_send_audio_chunk = blocked_send
    first = asyncio.create_task(
        h._cp_replace_suppressed_denial(DENIAL)
        if denial_first
        else h._cp_deliver_speculation(h.provider_ws, QUERY, "dead_air")
    )
    second = None
    try:
        await asyncio.wait_for(entered.wait(), 2)
        second = asyncio.create_task(
            h._cp_deliver_speculation(h.provider_ws, QUERY, "dead_air")
            if denial_first
            else h._cp_replace_suppressed_denial(DENIAL)
        )
        for _ in range(30):
            await asyncio.sleep(0)
        release.set()
        assert await asyncio.wait_for(asyncio.gather(first, second), 2) == [True, True]
        assert await leg.assistant_lines() == [FACTS]
        assert leg.audio_bytes() == (RECOVERY_PCM if leg.name == "web" else lin2ulaw(RECOVERY_PCM))
        backend.answer.assert_awaited_once()
        synth.assert_awaited_once()
        await _assert_lifecycle_history(
            team_leg,
            db_session,
            [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages],
        )
    finally:
        release.set()
        await asyncio.gather(*(t for t in (first, second) if t is not None), return_exceptions=True)
        h._cancel_control_tail()
        await h._cp_drain_history()
        await h._cp_drain_costs()


async def test_an_empty_forced_answer_still_records_the_file_search_cost():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend,
        patch(f"{CONTROL_PLANE}.CostService") as costs,
    ):
        backend.return_value.answer = AsyncMock(return_value=KbAnswer(None, 10, 5))
        costs.record_chat_completion = AsyncMock()

        assert await handler._cp_answer_off_band(handler.provider_ws, QUERY, "") is False
        await handler._cp_drain_costs()

    args = costs.record_chat_completion.await_args.args
    kwargs = costs.record_chat_completion.await_args.kwargs
    assert args[4:6] == (10, 5)
    assert kwargs["file_search_requests"] == 1


async def test_a_suppressed_denial_falls_back_to_the_prefetch_query_when_the_turn_looks_answered():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend,
    ):
        backend.return_value.answer = AsyncMock(return_value=KbAnswer("Стрижка стоит 2 500 рублей.", 10, 5))
        handler._cp_play_reengagement = AsyncMock(return_value=True)
        handler._cp_kb_prefetch_query = QUERY
        handler._cp_kb_prefetch_turn = handler._cp_response_turn

        assert await handler._cp_replace_suppressed_denial("У меня нет такой информации.") is True

    backend.return_value.answer.assert_awaited_once()
    assert backend.return_value.answer.await_args.args[1] == QUERY
    handler._cp_play_reengagement.assert_not_awaited()
    assert _prepared_spoken(handler) == ["Стрижка стоит 2 500 рублей."]


async def test_a_denial_regenerated_for_an_already_answered_turn_is_not_suppressed():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend"),
    ):
        handler._cp_kb_prefetch = None
        handler._cp_kb_has_an_answer = lambda: True
        handler.debt.answered_turn = handler._cp_caller_turns

        handler._cp_on_text_delta("У меня нет такой информации в базе знаний.", frozenset())

    assert handler.turn.denial_suppressed is False


async def test_a_rescue_answer_is_not_spoken_over_a_caller_who_moved_on():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend,
    ):

        async def _answer_and_move_on(*args):
            handler._cp_caller_turns += 1
            return KbAnswer("Про шум по вечерам данных нет.", 10, 5)

        backend.return_value.answer = _answer_and_move_on
        handler._cp_play_reengagement = AsyncMock(return_value=True)
        injected: list[str] = []

        async def _capture(ws, text):
            injected.append(text)

        handler._cp_inject_context = _capture

        assert await handler._cp_answer_off_band(handler.provider_ws, "шумно бывает по вечерам", "") is True

    spoken = [call.args[0] for call in handler._cp_play_reengagement.await_args_list]
    assert spoken == []
    assert injected == []


async def test_a_stale_fallback_denial_is_never_spoken_into_the_next_turn():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend,
    ):

        async def _fail_and_move_on(*args):
            handler._cp_caller_turns += 1
            return KbAnswer(None)

        backend.return_value.answer = _fail_and_move_on
        handler._cp_play_reengagement = AsyncMock(return_value=True)
        handler._cp_kb_prefetch_query = "шумно бывает по вечерам"
        handler._cp_kb_prefetch_turn = handler._cp_response_turn

        await handler._cp_replace_suppressed_denial("Не подскажу про шум.")

    spoken = [call.args[0] for call in handler._cp_play_reengagement.await_args_list]
    assert spoken == []


def test_an_assistant_with_no_knowledge_base_never_suppresses_a_denial():
    with _handler(store_id=None) as handler:
        handler.state.messages.extend(
            [
                MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Чем могу помочь?"),
                MessageInput(speaker=SpeakerEnum.CALLER, content="а сколько стоит доставка"),
            ]
        )

        handler._cp_on_text_delta("К сожалению, у меня нет такой информации.", frozenset())

    assert handler.turn.denial_suppressed is False


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("new_total", [True, False], ids=["split-prefix-new-total", "exact-repeat-new-turn"])
async def test_valid_repeated_words_reach_audio_and_history_without_recovery(
    make_leg,
    new_total,
    lifecycle_leg,
    db_session,
    monkeypatch,
):
    team_leg = await lifecycle_leg(make_leg)
    h = team_leg.h
    leg = ParityLeg(team_leg.name, h)
    del h._cp_spawn_control_tail
    h._cp_record_response_usage = AsyncMock()
    unit_price = "Одна лицензия при заказе от десяти штук стоит три тысячи двести рублей."
    correction = "Поправка: нужно четырнадцать лицензий, посчитайте итоговую стоимость."
    question = correction if new_total else "А для четырнадцати какая цена одной лицензии?"
    chunks = ["Одна лицензия при заказе от десяти штук ", "стоит три тысячи двести рублей."]
    if new_total:
        chunks.append(" Общая стоимость четырнадцати лицензий — сорок четыре тысячи восемьсот рублей.")
    expected = []
    heard = b""
    for index, (caller, deltas) in enumerate(
        [("Сколько стоит одна лицензия при покупке тринадцати?", [unit_price]), (question, chunks)]
    ):
        h.clock.advance(5)
        await _lifecycle_event(
            leg,
            {
                "type": "conversation.item.input_audio_transcription.completed",
                "item_id": f"item_caller_repeat_{index}",
                "transcript": caller,
            },
        )
        assert h.state.messages[-1].content == caller
        expected.append((caller, h.state.messages[-1].audio_offset_ms, None))
        response_id = f"resp_repeat_{index}"
        await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
        for part, text in enumerate(deltas):
            await _lifecycle_event(
                leg,
                {
                    "type": "response.output_text.delta",
                    "response_id": response_id,
                    "item_id": f"item_{response_id}",
                    "delta": text,
                },
            )
            pcm = bytes([part + 1, 16]) * 480
            heard += await deliver_native_audio(leg, monkeypatch, response_id, pcm)
            assert leg.audio_bytes() == heard
        done = _lifecycle_done(response_id, "".join(deltas))
        done["response"]["output"][0]["content"][0]["annotations"] = []
        await _lifecycle_event(leg, done)
        await h._cp_await_tail()
        assert h.state.messages[-1].content == "".join(deltas)
        expected.append(("".join(deltas), h.state.messages[-1].audio_offset_ms, None))
        await _assert_lifecycle_history(team_leg, db_session, expected)
        await _lifecycle_event(leg, done)
        await h._cp_await_tail()
        h.clock.advance(TIMEOUTS.PROVIDER_QUIET_DEADLINE + TIMEOUTS.DEAD_AIR_BUDGET + 1)
        await h._cp_tick_response_debt()
        assert leg.audio_bytes() == heard
        await _assert_lifecycle_history(team_leg, db_session, expected)
        assert not leg.recovery_fired()
        assert not leg.truncate_sent()
        assert not h._reconnect_requested
        assert h.debt.owed_since == 0.0


async def _manual_turn(team_leg) -> ParityLeg:
    h = team_leg.h
    h._cp_provider_vad_forced = False
    h._cp_launch_kb_prefetch = Mock()
    h._cp_launch_kb_speculation = Mock()
    leg = ParityLeg(team_leg.name, h)
    await spoken_turn(h, 2.0, 0.99)
    await leg.caller_says(QUERY)
    return leg


async def _native_reply(leg, monkeypatch, response_id: str, text: str) -> bytes:
    leg.h.clock.advance(0.5)
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
    await _lifecycle_event(leg, {"type": "response.output_text.delta", "response_id": response_id, "delta": text})
    heard = await deliver_native_audio(leg, monkeypatch, response_id, AUDIBLE_REPLY_PCM)
    await _lifecycle_event(leg, _lifecycle_done(response_id, text))
    return heard


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("status", ["completed", "cancelled", "incomplete", "failed"])
async def test_a_suppressed_denial_can_only_replay_a_completed_provider_answer(
    make_leg,
    lifecycle_leg,
    db_session,
    monkeypatch,
    status,
):
    lifecycle = await lifecycle_leg(make_leg)
    leg = await _manual_turn(lifecycle)
    h = leg.h
    lifecycle.dispatcher.vector_store_id = STORE_ID
    h._cp_play_reengagement = type(h)._cp_play_reengagement.__get__(h)
    backend = SimpleNamespace(search=AsyncMock(return_value=""), answer=AsyncMock(return_value=KbAnswer(None)))
    monkeypatch.setattr(control_plane, "get_knowledge_backend", lambda: backend)
    monkeypatch.setattr(
        control_plane,
        "synthesize_timed_line",
        AsyncMock(return_value=SynthesizedSpeech(RECOVERY_PCM, ())),
    )
    response_id = "resp_denial_cancelled"
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
    await _lifecycle_event(leg, {"type": "response.output_text.delta", "response_id": response_id, "delta": DENIAL})
    assert h.turn.denial_suppressed
    done = _lifecycle_done(response_id, DENIAL)
    done["response"]["status"] = status
    await _lifecycle_event(leg, done)
    await h._cp_drain_history()
    expected = [DENIAL] if status == "completed" else []
    assert await leg.assistant_lines() == expected
    assert bool(leg.audio_bytes()) == (status == "completed")
    assert (h.debt.answered_turn == h._cp_caller_turns) == (status == "completed")
    await _assert_lifecycle_history(
        lifecycle,
        db_session,
        [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages],
    )


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("delivery", ["delivered", "held", "releasing"])
@pytest.mark.parametrize("narrated", [False, True], ids=["answer", "lookup"])
async def test_cancelled_native_speech_keeps_history_and_usage_without_settling_the_answer(
    make_leg,
    lifecycle_leg,
    db_session,
    monkeypatch,
    delivery,
    narrated,
):
    lifecycle = await lifecycle_leg(make_leg)
    leg = await _manual_turn(lifecycle)
    h = leg.h
    caller_history = [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages]
    assert [row[0] for row in caller_history] == [QUERY]
    response_id = "resp_cancelled_partial_answer"
    leg.offer_kb_tool()
    text = "Первый тариф стоит 9900 рублей."
    pcm = AUDIBLE_REPLY_PCM * 4
    recognize = clip_recognizer((SpeechWord("Первый", 0, 300), SpeechWord("тариф", 300, 550)))
    monkeypatch.setattr(control_plane, "transcribe_clip", recognize)
    usage = AsyncMock(wraps=h._cp_record_response_usage)
    monkeypatch.setattr(h, "_cp_record_response_usage", usage)
    entered, release = asyncio.Event(), asyncio.Event()
    send = h._cp_send_response_audio

    async def delayed_send(delta):
        entered.set()
        await release.wait()
        return await send(delta)

    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
    await _lifecycle_event(leg, {"type": "response.output_text.delta", "response_id": response_id, "delta": text})
    h.turn.awaiting_verdict = delivery != "delivered"
    expected_audio = await deliver_native_audio(leg, monkeypatch, response_id, pcm)
    releasing = None
    if delivery == "releasing":
        monkeypatch.setattr(h, "_cp_send_response_audio", delayed_send)
        h.turn.awaiting_verdict = False
        releasing = asyncio.create_task(h._cp_release_patience_now())
        await asyncio.wait_for(entered.wait(), 2)
    done = _lifecycle_done(response_id, text)
    if narrated:
        done = _lifecycle_done(response_id, text + '\n<file_search>{"query":"цены"}</file_search>')
    done["response"].update(status="cancelled", status_details={"reason": "turn_detected"})
    try:
        await _lifecycle_event(leg, done)
        release.set()
        if releasing is not None:
            await asyncio.wait_for(releasing, 2)
        elif delivery == "held":
            h.turn.awaiting_verdict = False
            await h._cp_release_patience_now()
        await h._cp_drain_history()

        assert leg.audio_bytes() == expected_audio
        assert h.debt.answered_turn != h._cp_caller_turns
        assert h._cp_spawn_control_tail.call_args.args[1] is False
        verdict = TurnVerdictEnum.NARRATED_SEARCH if narrated else TurnVerdictEnum.CANCELLED
        assert h._cp_spawn_control_tail.call_args.args[3] is verdict
        usage.assert_awaited_once()
        recognize.assert_called_once()
        origin = h._cp_response_origins[response_id]
        assert origin.history.interrupted
        assert origin.playback.stopped_ms is None
        await _assert_lifecycle_history(
            lifecycle,
            db_session,
            [*caller_history, ("Первый тариф", origin.history.audio_offset_ms, None)],
        )
        await _lifecycle_event(leg, done)
        usage.assert_awaited_once()
        recognize.assert_called_once()
    finally:
        release.set()
        if releasing is not None:
            await releasing


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_the_answer_the_provider_sends_after_its_spoken_lookup_reaches_the_caller(
    make_leg,
    lifecycle_leg,
    monkeypatch,
):
    leg = await _manual_turn(await lifecycle_leg(make_leg))
    h = leg.h

    heard = await _native_reply(leg, monkeypatch, "resp_spoken_lookup_01", "Проверю информацию о тарифе в нашей базе.")
    heard += await _native_reply(leg, monkeypatch, "resp_provider_answer_01", FACTS)
    await h._cp_await_tail()

    assert leg.audio_bytes() == heard
    assert h.debt.answered_turn == h._cp_caller_turns
    assert tape_anomalies(h.tape.to_list()) == []


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_a_reply_we_request_for_a_turn_already_answered_stays_silent(make_leg, lifecycle_leg, monkeypatch):
    leg = await _manual_turn(await lifecycle_leg(make_leg))
    h = leg.h

    heard = await _native_reply(leg, monkeypatch, "resp_answer_01", FACTS)
    await h._cp_send_provider(h.provider_ws, {"type": "response.create"})
    await _native_reply(leg, monkeypatch, "resp_requested_again_01", FACTS)
    await h._cp_await_tail()

    assert leg.audio_bytes() == heard


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("tool_result", [False, True])
async def test_response_creation_during_request_send_cannot_become_an_unsolicited_continuation(
    make_leg,
    lifecycle_leg,
    monkeypatch,
    tool_result,
):
    leg = await _manual_turn(await lifecycle_leg(make_leg))
    h = leg.h
    heard = await _native_reply(leg, monkeypatch, "resp_answer_before_send", FACTS)

    async def provider_responds(payload):
        if orjson.loads(payload)["type"] == "response.create":
            await _native_reply(leg, monkeypatch, "resp_answer_during_send", FACTS)

    h.provider_ws.send.side_effect = provider_responds
    if tool_result:
        await h._cp_send_tool_response("call_tool_read", "lookup", IntegrationOutcome.read(FACTS), lambda: True)
    else:
        await h._cp_send_provider(h.provider_ws, {"type": "response.create"})
    await h._cp_await_tail()

    assert h.turn.reply_requests_outstanding == 0
    assert leg.audio_bytes() == heard


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_the_providers_second_pass_stays_silent_when_our_answer_settled_the_turn(
    make_leg,
    lifecycle_leg,
    monkeypatch,
):
    leg = await _manual_turn(await lifecycle_leg(make_leg))
    h = leg.h
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_first_pass_01"}})
    await _lifecycle_event(leg, _lifecycle_done("resp_first_pass_01", ""))
    assert await h._cp_play_prepared_reengagement(
        FACTS,
        SynthesizedSpeech(RECOVERY_PCM, ()),
        h._cp_caller_turns,
        HeardSourceEnum.OFF_BAND_ANSWER,
        ResponsePurposeEnum.ANSWER,
    )
    h._cp_mark_turn_answered(h._cp_caller_turns)
    heard = leg.audio_bytes()

    await _native_reply(leg, monkeypatch, "resp_second_pass_01", FACTS)
    await h._cp_await_tail()

    assert heard
    assert leg.audio_bytes() == heard


def _prepared_answer(text: str) -> control_plane.PreparedAnswer:
    async def allowed() -> bool:
        return True

    generated = control_plane.KbGeneration(KbAnswer(text), 100, asyncio.create_task(allowed()), None)
    return control_plane.PreparedAnswer(generated, SynthesizedSpeech(RECOVERY_PCM, ()), None)


async def _empty_first_pass(leg, response_id: str) -> None:
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
    await _lifecycle_event(leg, _lifecycle_done(response_id, ""))


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_the_providers_second_pass_stays_silent_while_our_answer_is_speaking(
    make_leg,
    lifecycle_leg,
    monkeypatch,
):
    leg = await _manual_turn(await lifecycle_leg(make_leg))
    h = leg.h
    await _empty_first_pass(leg, "resp_first_pass_02")

    async def second_pass_arrives_while_we_speak(text, speech, turns_before, source, purpose):
        await _native_reply(leg, monkeypatch, "resp_second_pass_02", FACTS)
        return True

    h._cp_play_prepared_reengagement = AsyncMock(side_effect=second_pass_arrives_while_we_speak)
    delivered = await h._cp_deliver_off_band_answer(
        h.provider_ws,
        (h._cp_tool_generation(), h._cp_caller_turns),
        QUERY,
        _prepared_answer(FACTS),
        "recovered",
    )
    await h._cp_await_tail()

    assert delivered is True
    assert leg.audio_bytes() == b""
    assert tape_anomalies(h.tape.to_list()) == []


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_a_second_pass_already_under_way_is_silenced_when_our_answer_starts(
    make_leg,
    lifecycle_leg,
    monkeypatch,
):
    leg = await _manual_turn(await lifecycle_leg(make_leg))
    h = leg.h
    await _empty_first_pass(leg, "resp_first_pass_03")
    leg.h.clock.advance(0.5)
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_second_pass_03"}})
    h._cp_play_prepared_reengagement = AsyncMock(return_value=True)

    await h._cp_deliver_off_band_answer(
        h.provider_ws,
        (h._cp_tool_generation(), h._cp_caller_turns),
        QUERY,
        _prepared_answer(FACTS),
        "recovered",
    )
    await _lifecycle_event(
        leg, {"type": "response.output_text.delta", "response_id": "resp_second_pass_03", "delta": FACTS}
    )
    await deliver_native_audio(leg, monkeypatch, "resp_second_pass_03", AUDIBLE_REPLY_PCM)
    await _lifecycle_event(leg, _lifecycle_done("resp_second_pass_03", FACTS))
    await h._cp_await_tail()

    assert leg.audio_bytes() == b""


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_a_reply_we_let_go_unheard_still_answers_the_request_that_asked_for_it(
    make_leg,
    lifecycle_leg,
    monkeypatch,
):
    leg = await _manual_turn(await lifecycle_leg(make_leg))
    h = leg.h
    h._cp_provisional_reply = control_plane.ProvisionalReplyEnum.RETRACTED
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_retracted_01"}})
    await h._cp_send_provider(h.provider_ws, {"type": "response.create"})

    heard = await _native_reply(leg, monkeypatch, "resp_spoken_lookup_03", "Сейчас уточню по базе знаний.")
    heard += await _native_reply(leg, monkeypatch, "resp_provider_answer_03", FACTS)
    await h._cp_await_tail()

    assert leg.audio_bytes() == heard
    assert h.turn.reply_requests_outstanding == 0


def _answer_under_check(text: str, verdict: asyncio.Future[bool]) -> control_plane.PreparedAnswer:
    generated = control_plane.KbGeneration(KbAnswer(text), 100, verdict, None)
    return control_plane.PreparedAnswer(generated, SynthesizedSpeech(RECOVERY_PCM, ()), None)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_our_answer_yields_to_the_providers_answer_that_began_while_ours_was_checked(
    make_leg,
    lifecycle_leg,
    monkeypatch,
):
    leg = await _manual_turn(await lifecycle_leg(make_leg))
    h = leg.h
    await _empty_first_pass(leg, "resp_first_pass_05")
    verdict: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
    h._cp_prepare_off_band_answer = AsyncMock(return_value=_answer_under_check(FACTS, verdict))
    h._cp_play_prepared_reengagement = AsyncMock(return_value=True)
    answering = asyncio.create_task(h._cp_answer_kb(h.provider_ws, QUERY, "", False, "speculative:dead_turn"))
    for _ in range(20):
        await asyncio.sleep(0)
    h._cp_prepare_off_band_answer.assert_awaited_once()

    heard = await _native_reply(leg, monkeypatch, "resp_second_pass_05", FACTS)
    verdict.set_result(True)
    await answering
    await h._cp_await_tail()

    h._cp_play_prepared_reengagement.assert_not_awaited()
    assert leg.audio_bytes() == heard


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_an_answer_the_check_rejects_after_the_caller_moved_on_is_stale_not_a_failure(make_leg, lifecycle_leg):
    leg = await _manual_turn(await lifecycle_leg(make_leg))
    h = leg.h
    verdict: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
    h._cp_prepare_off_band_answer = AsyncMock(return_value=_answer_under_check(FACTS, verdict))
    h._cp_play_prepared_reengagement = AsyncMock(return_value=True)
    answering = asyncio.create_task(h._cp_answer_kb(h.provider_ws, QUERY, "", False, "speculative:dead_turn"))
    for _ in range(20):
        await asyncio.sleep(0)
    h._cp_prepare_off_band_answer.assert_awaited_once()

    h._cp_on_caller_turn()
    verdict.set_result(False)

    assert await answering is True
    h._cp_play_prepared_reengagement.assert_not_awaited()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_a_spoken_lookup_released_from_a_hold_still_lets_the_providers_answer_through(
    make_leg,
    lifecycle_leg,
    monkeypatch,
):
    leg = await _manual_turn(await lifecycle_leg(make_leg))
    h = leg.h
    h.turn.routing_pending = True
    lookup = await _native_reply(leg, monkeypatch, "resp_held_lookup_01", "Сейчас уточню по базе знаний.")
    assert leg.audio_bytes() == b""
    h.turn.routing_pending = False
    assert await h._cp_release_patience_now()

    answer = await _native_reply(leg, monkeypatch, "resp_provider_answer_02", FACTS)
    await h._cp_await_tail()

    assert leg.audio_bytes() == lookup + answer
    assert h.debt.answered_turn == h._cp_caller_turns


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("release_at", ["immediate", "before_completion", "after_completion"])
async def test_a_tool_preamble_does_not_settle_the_callers_question(
    make_leg,
    lifecycle_leg,
    db_session,
    monkeypatch,
    release_at,
):
    lifecycle = await lifecycle_leg(make_leg)
    leg = await _manual_turn(lifecycle)
    h = leg.h
    tools = ToolClassification(frozenset({"lookup_price"}), frozenset(), frozenset())
    if leg.name == "web":
        h.tools = tools
    else:
        h.tools_executor.tools = tools
    rid = "resp_tool_preamble_01"
    preamble = "Сейчас проверю стоимость."
    h.turn.routing_pending = release_at != "immediate"
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": rid}})
    await _lifecycle_event(leg, {"type": "response.output_text.delta", "response_id": rid, "delta": preamble})
    heard = await deliver_native_audio(leg, monkeypatch, rid, AUDIBLE_REPLY_PCM)
    if release_at == "before_completion":
        h.turn.routing_pending = False
        assert await h._cp_release_patience_now()
    done = _lifecycle_done(rid, preamble)
    done["response"]["output"].append(
        {
            "type": "function_call",
            "call_id": "call_price_01",
            "name": "lookup_price",
            "arguments": "{}",
        }
    )
    await _lifecycle_event(leg, done)
    if release_at == "after_completion":
        h.turn.routing_pending = False
        assert await h._cp_release_patience_now()
    h._cp_spawn_tool_call.assert_awaited_once()
    assert h._cp_reply_owed()
    for event in (
        {"type": "response.created", "response": {"id": "resp_before_tool_result"}},
        _lifecycle_audio("resp_before_tool_result"),
        _lifecycle_done("resp_before_tool_result", "Запрос уже выполнен."),
    ):
        await _lifecycle_event(leg, event)
    assert leg.audio_bytes() == heard
    await h._cp_send_tool_response("call_price_01", "lookup_price", IntegrationOutcome.read(FACTS), lambda: True)
    heard += await _native_reply(leg, monkeypatch, "resp_tool_answer_01", FACTS)
    await h._cp_await_tail()

    assert leg.audio_bytes() == heard
    assert not h._cp_reply_owed()
    await _assert_lifecycle_history(
        lifecycle,
        db_session,
        [(message.content, message.audio_offset_ms, message.citations) for message in h.state.messages],
    )
    assert [message.content for message in h.state.messages if message.speaker == SpeakerEnum.ASSISTANT] == [
        preamble,
        FACTS,
    ]
