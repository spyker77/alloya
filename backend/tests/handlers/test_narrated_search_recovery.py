import asyncio
import logging
import re
from contextlib import contextmanager
from unittest.mock import AsyncMock, patch

import orjson
import pytest
from tests.handlers._factories import make_web_handler

from src.ai.prompt_assembler import KNOWLEDGE_BASE_HINT
from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers.compensation import CompensationEnum
from src.handlers.call_helpers.control_plane import LOOKUP_BRIDGE_PATTERN
from src.handlers.call_helpers.lines import TOOL_FILLER_LINES
from src.handlers.call_helpers.messages import MessageInput
from src.handlers.call_helpers.response_output import (
    KB_ALREADY_HEARD_HEADING,
    KB_CONTINUE_RULE,
    KB_DEAD_TURN_RECOVERY_INSTRUCTIONS,
    KB_DENIAL_PATTERN,
    KB_GROUNDED_FACTS_HEADING,
    KB_GROUNDED_RECOVERY_INSTRUCTIONS,
    REPHRASE_INSTRUCTIONS,
    ResponseOutput,
    kb_grounded_recovery_command,
)
from src.services.knowledge_backends import KbAnswer

CONTROL_PLANE = "src.handlers.call_helpers.control_plane"
COMPENSATION_LOGGER = "src.handlers.call_helpers.compensation"
STORE_ID = "vs-test"
QUERY = "хорошо а сколько это стоит"
FACTS = "Росток — 9 900 ₽ в месяц, 1 000 минут включено."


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
    handler._cp_synthesize_line = AsyncMock(return_value=b"\x00\x00")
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


async def test_narrated_search_is_answered_from_a_server_side_retrieval():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend", return_value=_backend({"return_value": FACTS})) as backend,
    ):
        await handler._cp_recover_narrated_search(handler.provider_ws, QUERY)

    backend.return_value.search.assert_awaited_once_with(STORE_ID, QUERY)

    sent = _sent(handler)
    assert [item for item in sent if item.get("type") == "conversation.item.create"] == []

    responses = [item for item in sent if item.get("type") == "response.create"]
    assert len(responses) == 1
    instructions = responses[0]["response"]["instructions"]
    assert instructions.startswith(KB_GROUNDED_RECOVERY_INSTRUCTIONS)
    assert FACTS in instructions
    assert responses[0]["response"]["tool_choice"] == "none"


async def test_an_empty_store_still_lets_the_model_answer_for_itself():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend", return_value=_backend({"return_value": ""})),
    ):
        await handler._cp_recover_narrated_search(handler.provider_ws, QUERY)

    responses = [item for item in _sent(handler) if item.get("type") == "response.create"]
    assert len(responses) == 1
    assert responses[0]["response"]["instructions"].startswith(KB_DEAD_TURN_RECOVERY_INSTRUCTIONS)


async def test_a_failing_retrieval_never_leaves_the_turn_silent():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend", return_value=_backend({"side_effect": RuntimeError("boom")})),
    ):
        await handler._cp_recover_narrated_search(handler.provider_ws, QUERY)

    responses = [item for item in _sent(handler) if item.get("type") == "response.create"]
    assert len(responses) == 1
    assert responses[0]["response"]["instructions"].startswith(KB_DEAD_TURN_RECOVERY_INSTRUCTIONS)


async def test_an_assistant_without_a_store_is_not_searched():
    with _handler(store_id=None) as handler, patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend:
        await handler._cp_recover_narrated_search(handler.provider_ws, QUERY)

    backend.assert_not_called()
    responses = [item for item in _sent(handler) if item.get("type") == "response.create"]
    assert responses[0]["response"]["instructions"].startswith(KB_DEAD_TURN_RECOVERY_INSTRUCTIONS)


async def test_a_leak_with_no_pending_question_is_not_searched_but_still_recovers():
    with _handler() as handler, patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend:
        await handler._cp_recover_narrated_search(handler.provider_ws, "")

    backend.assert_not_called()
    responses = [item for item in _sent(handler) if item.get("type") == "response.create"]
    assert responses[0]["response"]["instructions"].startswith(KB_DEAD_TURN_RECOVERY_INSTRUCTIONS)


def test_the_facts_ride_in_the_instructions_not_a_conversation_item():
    command = kb_grounded_recovery_command(FACTS, "")

    assert command["response"]["tool_choice"] == "none"
    assert FACTS in command["response"]["instructions"]
    assert KB_GROUNDED_FACTS_HEADING in command["response"]["instructions"]


CUT_OFF = "У нас три тарифа. «Росток» — 9 900 рублей в месяц. Второй — «Дерево» за двадцать девять тысяч. Третий — «"


def test_the_re_drive_tells_the_model_what_the_caller_already_heard():
    command = kb_grounded_recovery_command(FACTS, CUT_OFF)
    instructions = command["response"]["instructions"]

    assert CUT_OFF in instructions
    assert KB_ALREADY_HEARD_HEADING in instructions
    assert KB_CONTINUE_RULE in instructions
    assert FACTS in instructions


def test_nothing_heard_yet_means_no_continue_rule_to_confuse_the_model():
    instructions = kb_grounded_recovery_command(FACTS, "")["response"]["instructions"]

    assert KB_CONTINUE_RULE not in instructions
    assert KB_ALREADY_HEARD_HEADING not in instructions
    assert FACTS in instructions


def test_the_turn_reads_back_only_what_this_turn_actually_spoke():
    with _handler() as handler:
        handler.state.messages = [
            MessageInput(speaker=SpeakerEnum.CALLER, content="сколько стоит"),
            MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Три тарифа. Росток — 9 900"),
        ]
        assert handler._cp_spoken_this_turn() == "Три тарифа. Росток — 9 900"

        handler.state.messages = [
            MessageInput(speaker=SpeakerEnum.ASSISTANT, content="ответ прошлого хода"),
            MessageInput(speaker=SpeakerEnum.CALLER, content="сколько стоит"),
        ]
        assert handler._cp_spoken_this_turn() == ""

        handler.state.messages = []
        assert handler._cp_spoken_this_turn() == ""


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
        handler._cp_denial_checked = True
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
        handler._cp_owed_since = 0.0
        handler._cp_remedy_attempted = True

        await handler._cp_recover_narrated_search(handler.provider_ws, QUERY)

        assert handler._cp_owed_since > 0.0
        assert handler._cp_remedy_attempted is False


async def test_counting_a_denial_never_owes_the_caller_another_turn():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend", return_value=_backend({"return_value": FACTS})),
    ):
        handler.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content=QUERY))
        handler._cp_owed_since = 0.0

        await handler._cp_verify_denial(handler.provider_ws, QUERY, DENIAL)

        assert handler._cp_owed_since == 0.0  # owing a remedy here is what produced the second spoken turn


async def test_a_correction_that_was_never_sent_leaves_the_debt_alone():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend", return_value=_backend({"return_value": ""})),
    ):
        handler.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content=QUERY))
        handler._cp_owed_since = 0.0

        await handler._cp_verify_denial(handler.provider_ws, QUERY, DENIAL)

        assert handler._cp_owed_since == 0.0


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


def test_a_generic_clarification_is_suppressed_before_slow_prefetch_finishes():
    with _handler() as handler:
        handler._cp_kb_has_an_answer = lambda: False
        handler._cp_pending_caller_text = lambda: "сколько стоит окрашивание в один тон"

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

    spoken = [call.args[0] for call in handler._cp_play_reengagement.await_args_list]
    assert spoken[0] in TOOL_FILLER_LINES
    assert len(spoken) == 1
    assert _prepared_spoken(handler) == ["Стрижка стоит 2 500 рублей."]
    assert not [item for item in _sent(handler) if item.get("type") == "response.create"]
    assert handler._cp_owed_since == 0.0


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
        backend.return_value.answer = AsyncMock(return_value=KbAnswer("Стрижка стоит 2 500 рублей.", 10, 5))
        handler._cp_play_reengagement = AsyncMock(return_value=True)
        await handler._cp_recover_narrated_search(handler.provider_ws, QUERY)
        handler.state.messages = []
        handler._cp_caller_turns += 1
        await handler._cp_recover_narrated_search(handler.provider_ws, QUERY)

    spoken = [call.args[0] for call in handler._cp_play_reengagement.await_args_list]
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

    spoken = [call.args[0] for call in handler._cp_play_reengagement.await_args_list]
    assert len(spoken) == 1
    assert spoken[0] in TOOL_FILLER_LINES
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
    assert spoken[0] in TOOL_FILLER_LINES
    assert spoken[1:] == ["Точно не подскажу. Могу помочь с чем-то ещё?"]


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

    spoken = [call.args[0] for call in handler._cp_play_reengagement.await_args_list]
    assert spoken[0] in TOOL_FILLER_LINES
    assert len(spoken) == 1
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

    async def _play(text, **kwargs):
        if text in TOOL_FILLER_LINES:
            await asyncio.wait_for(answer_started.wait(), 0.1)
            release_answer.set()
            await asyncio.wait_for(answer_tts_started.wait(), 0.1)
        return True

    async def _synthesize(*args, **kwargs):
        answer_tts_started.set()
        return b"\x00\x00"

    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend,
    ):
        backend.return_value.answer = _answer
        handler._cp_play_reengagement = AsyncMock(side_effect=_play)
        handler._cp_synthesize_reengagement = AsyncMock(side_effect=_synthesize)
        handler._cp_pending_caller_text = lambda: QUERY
        assert await handler._cp_replace_suppressed_denial("У меня нет такой информации.") is True

    spoken = [call.args[0] for call in handler._cp_play_reengagement.await_args_list]
    assert spoken[0] in TOOL_FILLER_LINES
    assert len(spoken) == 1
    assert _prepared_spoken(handler) == ["Стрижка стоит 2 500 рублей."]
    assert handler._cp_answered_turn == handler._cp_caller_turns


async def test_narrated_and_denial_recovery_share_one_bridged_answer_attempt():
    started = asyncio.Event()
    release = asyncio.Event()

    async def _attempt(*args):
        started.set()
        await release.wait()
        return True

    with _handler() as handler:
        handler._cp_answer_while_bridging_once = AsyncMock(side_effect=_attempt)
        narrated = asyncio.create_task(handler._cp_answer_while_bridging(handler.provider_ws, QUERY, FACTS))
        await started.wait()
        denial = asyncio.create_task(handler._cp_answer_while_bridging(handler.provider_ws, QUERY, FACTS))
        await asyncio.sleep(0)

        handler._cp_answer_while_bridging_once.assert_awaited_once_with(handler.provider_ws, QUERY, FACTS)
        release.set()

        assert await asyncio.gather(narrated, denial) == [True, True]


async def test_an_empty_forced_answer_still_records_the_file_search_cost():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend,
        patch(f"{CONTROL_PLANE}.CostService") as costs,
    ):
        backend.return_value.answer = AsyncMock(return_value=KbAnswer(None, 10, 5))
        costs.record_chat_completion = AsyncMock()

        assert await handler._cp_answer_off_band(handler.provider_ws, QUERY, "") is False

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
    spoken = [call.args[0] for call in handler._cp_play_reengagement.await_args_list]
    assert spoken[0] in TOOL_FILLER_LINES
    assert len(spoken) == 1
    assert _prepared_spoken(handler) == ["Стрижка стоит 2 500 рублей."]


async def test_a_denial_regenerated_for_an_already_answered_turn_is_not_suppressed():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend"),
    ):
        handler._cp_kb_prefetch = None
        handler._cp_kb_has_an_answer = lambda: True
        handler._cp_answered_turn = handler._cp_caller_turns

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
    assert any("шумно бывает по вечерам" in text for text in injected)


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
    assert any(line in TOOL_FILLER_LINES for line in spoken)
    assert "Не подскажу про шум." not in spoken


LAST_LINE = "Расскажите подробнее, чем именно занимается ваш бизнес — подскажу, как Аллоя поможет именно вам."


def _said_before(handler, assistant: str, caller: str) -> None:
    handler.state.messages.append(MessageInput(speaker=SpeakerEnum.ASSISTANT, content=assistant))
    handler.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content=caller))


def test_a_reply_that_repeats_our_previous_sentence_is_held_back_in_the_text_lead():
    with _handler() as handler:
        _said_before(handler, LAST_LINE, "а дегенерация")

        handler._cp_on_text_delta("Не совсем поняла. " + LAST_LINE, frozenset())

    assert handler.turn.repeat_suppressed is True
    assert handler.turn.leak_guard.suppress_audio is True
    assert handler._cp_compensations[CompensationEnum.REPEAT_SUPPRESSED.value] == 1


def test_an_assistant_with_no_knowledge_base_still_stops_itself_repeating_the_last_line():
    with _handler(store_id=None) as handler:
        _said_before(handler, LAST_LINE, "а дегенерация")

        handler._cp_on_text_delta("Не совсем поняла. " + LAST_LINE, frozenset())

    assert handler.turn.repeat_suppressed is True


def test_an_assistant_with_no_knowledge_base_never_suppresses_a_denial():
    with _handler(store_id=None) as handler:
        _said_before(handler, "Чем могу помочь?", "а сколько стоит доставка")

        handler._cp_on_text_delta("К сожалению, у меня нет такой информации.", frozenset())

    assert handler.turn.denial_suppressed is False


def test_a_caller_who_asked_us_to_repeat_gets_the_same_words_again():
    with _handler() as handler:
        _said_before(handler, LAST_LINE, "повторите, пожалуйста")

        handler._cp_on_text_delta(LAST_LINE, frozenset())

    assert handler.turn.repeat_suppressed is False


def test_a_different_sentence_is_never_mistaken_for_a_repeat():
    with _handler() as handler:
        _said_before(handler, LAST_LINE, "мы занимаемся")

        handler._cp_on_text_delta(
            "Понял: занимаетесь ремонтом? Тогда вот что умеет Аллоя для строительных фирм.", frozenset()
        )

    assert handler.turn.repeat_suppressed is False


def test_the_repeat_is_held_back_only_once_per_turn():
    with _handler() as handler:
        _said_before(handler, LAST_LINE, "а дегенерация")
        handler._cp_on_text_delta(LAST_LINE, frozenset())
        handler.turn.on_response_done()
        handler.turn.leak_guard.reset()

        handler._cp_on_text_delta(LAST_LINE, frozenset())

    assert handler.turn.repeat_suppressed is False


async def test_a_suppressed_repeat_is_replaced_by_a_rephrase_the_caller_actually_hears():
    spoken = [{"content": [{"type": "output_audio", "transcript": LAST_LINE}]}]
    with _handler() as handler:
        _said_before(handler, LAST_LINE, "а дегенерация")
        handler._cp_on_text_delta(LAST_LINE, frozenset())

        await handler._handle_response_done({"response": {"output": spoken}})
        await handler._cp_await_tail()

    requested = [
        orjson.loads(call.args[0])
        for call in handler.provider_ws.send.call_args_list
        if orjson.loads(call.args[0]).get("type") == "response.create"
    ]
    assert [r for r in requested if REPHRASE_INSTRUCTIONS in r["response"].get("instructions", "")]
    assert handler._cp_continuation_expected is True
    assert [m.content for m in handler.state.messages if m.speaker is SpeakerEnum.ASSISTANT] == [LAST_LINE]
