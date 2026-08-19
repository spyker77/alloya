import logging
import re
from contextlib import contextmanager
from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import orjson
import pytest
from tests.handlers._factories import make_web_handler

from src.ai.prompt_assembler import PromptModeEnum, assemble_system_prompt
from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers.compensation import CompensationEnum
from src.handlers.call_helpers.messages import MessageInput
from src.handlers.call_helpers.response_output import (
    KB_ALREADY_HEARD_HEADING,
    KB_CONTINUE_RULE,
    KB_DEAD_TURN_RECOVERY_INSTRUCTIONS,
    KB_DENIAL_PATTERN,
    KB_GROUNDED_FACTS_HEADING,
    KB_GROUNDED_RECOVERY_INSTRUCTIONS,
    ResponseOutput,
    kb_grounded_recovery_command,
)

CONTROL_PLANE = "src.handlers.call_helpers.control_plane"
COMPENSATION_LOGGER = "src.handlers.call_helpers.compensation"
STORE_ID = "vs-test"
QUERY = "хорошо а сколько это стоит"
FACTS = "Росток — 9 900 ₽ в месяц, 1 000 минут включено."


@contextmanager
def _handler(store_id: str | None = STORE_ID):
    handler = make_web_handler()
    handler.provider_ws = AsyncMock()
    handler.provider_ws.state.name = "OPEN"
    with patch.object(type(handler), "_cp_vector_store_id", property(lambda self: store_id)):
        yield handler


def _sent(handler) -> list[dict]:
    return [orjson.loads(call.args[0]) for call in handler.provider_ws.send.call_args_list]


def _backend(result):
    backend = AsyncMock()
    backend.search = AsyncMock(**result)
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
    assert responses[0]["response"]["instructions"] == KB_DEAD_TURN_RECOVERY_INSTRUCTIONS


async def test_a_failing_retrieval_never_leaves_the_turn_silent():
    with (
        _handler() as handler,
        patch(f"{CONTROL_PLANE}.get_knowledge_backend", return_value=_backend({"side_effect": RuntimeError("boom")})),
    ):
        await handler._cp_recover_narrated_search(handler.provider_ws, QUERY)

    responses = [item for item in _sent(handler) if item.get("type") == "response.create"]
    assert len(responses) == 1
    assert responses[0]["response"]["instructions"] == KB_DEAD_TURN_RECOVERY_INSTRUCTIONS


async def test_an_assistant_without_a_store_is_not_searched():
    with _handler(store_id=None) as handler, patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend:
        await handler._cp_recover_narrated_search(handler.provider_ws, QUERY)

    backend.assert_not_called()
    responses = [item for item in _sent(handler) if item.get("type") == "response.create"]
    assert responses[0]["response"]["instructions"] == KB_DEAD_TURN_RECOVERY_INSTRUCTIONS


async def test_a_leak_with_no_pending_question_is_not_searched_but_still_recovers():
    with _handler() as handler, patch(f"{CONTROL_PLANE}.get_knowledge_backend") as backend:
        await handler._cp_recover_narrated_search(handler.provider_ws, "")

    backend.assert_not_called()
    responses = [item for item in _sent(handler) if item.get("type") == "response.create"]
    assert responses[0]["response"]["instructions"] == KB_DEAD_TURN_RECOVERY_INSTRUCTIONS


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


DENIAL = "У меня нет такой информации в базе знаний. Могу помочь с чем-то ещё?"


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


KB_MISS_SPOKEN = "У меня нет такой информации в базе знаний. Могу помочь с чем-то ещё?"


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


def test_the_detector_and_the_prompt_it_watches_cannot_drift_apart():
    prompt = assemble_system_prompt(
        user_prompt="Ты ассистент.",
        has_knowledge_base=True,
        mode=PromptModeEnum.VOICE,
        voice="lera",
        team_members=None,
        now=datetime.now(UTC),
    )
    taught = [phrase for phrase in re.findall(r"«([^»]{10,})»", prompt) if "баз" in phrase.lower()]

    assert taught
    unseen = [phrase for phrase in taught if not KB_DENIAL_PATTERN.search(phrase)]
    assert not unseen
