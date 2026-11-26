from unittest.mock import AsyncMock, MagicMock

import orjson
import pytest
from openai import NotGiven, Omit
from openai.types.chat import ChatCompletion
from pydantic import ValidationError
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.usage import RunUsage

from src.ai.agents.dedup_agent import DedupVerdict, dedup_agent
from src.ai.agents.reflection_agent import ExcerptTurn, Guideline, ReflectionResult, reflection_agent
from src.ai.models import DEDUP_MODEL
from src.ai.self_improve import (
    MAX_ACTIVE_GUIDELINES,
    build_enhanced_prompt,
    filter_semantic_duplicates,
    normalize_guideline,
    run_reflection,
    should_reflect,
)
from src.enums.assistant import AgentRoleEnum
from src.enums.telephony import CallOutcomeEnum, ExcerptSpeakerEnum, SentimentEnum
from src.infrastructure.generation import generation_model_name


def test_should_reflect_skips_when_no_conversation():
    assert should_reflect(CallOutcomeEnum.UNRESOLVED, SentimentEnum.NEGATIVE, -0.8, 0) is False
    assert should_reflect(CallOutcomeEnum.UNRESOLVED, SentimentEnum.NEGATIVE, -0.8, 1) is False


@pytest.mark.parametrize(
    "outcome", [CallOutcomeEnum.NO_CONNECTION, CallOutcomeEnum.ERROR, CallOutcomeEnum.ANALYSIS_FAILED]
)
def test_should_reflect_skips_no_connection_error_or_a_failed_analysis(outcome):
    assert should_reflect(outcome, SentimentEnum.NEGATIVE, -0.8, 10) is False


def test_should_reflect_skips_resolved_with_positive_sentiment():
    assert should_reflect(CallOutcomeEnum.RESOLVED, SentimentEnum.POSITIVE, 0.7, 10) is False


def test_should_reflect_skips_resolved_with_neutral_sentiment():
    assert should_reflect(CallOutcomeEnum.RESOLVED, SentimentEnum.NEUTRAL, 0.0, 10) is False


def test_should_reflect_reflects_resolved_with_negative_sentiment():
    assert should_reflect(CallOutcomeEnum.RESOLVED, SentimentEnum.NEGATIVE, -0.5, 10) is True


def test_should_reflect_reflects_resolved_with_low_sentiment_score():
    assert should_reflect(CallOutcomeEnum.RESOLVED, None, -0.4, 10) is True


@pytest.mark.parametrize("outcome", [CallOutcomeEnum.PARTIAL, CallOutcomeEnum.UNRESOLVED])
def test_should_reflect_reflects_partial_or_unresolved_regardless_of_sentiment(outcome):
    assert should_reflect(outcome, SentimentEnum.POSITIVE, 0.8, 10) is True
    assert should_reflect(outcome, SentimentEnum.NEGATIVE, -0.8, 10) is True


def test_should_reflect_no_outcome_still_reflects_if_conversation_present():
    assert should_reflect(None, SentimentEnum.NEGATIVE, -0.5, 10) is True


def test_build_enhanced_prompt_no_guidelines_returns_base():
    assert build_enhanced_prompt("Ты помощник.", []) == "Ты помощник."


def test_build_enhanced_prompt_appends_guidelines():
    prompt = build_enhanced_prompt("Ты помощник.", ["Подтверди номер", "Говори коротко"])
    assert "## Усвоенные рекомендации" in prompt
    assert "- Подтверди номер" in prompt
    assert "- Говори коротко" in prompt
    assert prompt.startswith("Ты помощник.")


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("  Hello World  ", "hello world"),
        ("Hello World.", "hello world"),
        ("Hello World...", "hello world"),
        ("Подтверди номер телефона.", "подтверди номер телефона"),
        ("", ""),
        ("   ", ""),
    ],
)
def test_normalize_guideline_strips_case_whitespace_and_trailing_periods(raw, expected):
    assert normalize_guideline(raw) == expected


def test_normalize_guideline_strips_whitespace():
    assert normalize_guideline("  Ask caller  ") == "ask caller"


def test_normalize_guideline_detects_near_duplicates():
    a = normalize_guideline("Подтверди номер телефона.")
    b = normalize_guideline("  Подтверди номер телефона  ")
    c = normalize_guideline("подтверди номер телефона")
    assert a == b == c


def test_max_active_guidelines_is_positive():
    assert MAX_ACTIVE_GUIDELINES > 0


def _make_guideline(text: str) -> Guideline:
    return Guideline(
        guideline=text,
        reason="Объяснение причины рекомендации для теста.",
        excerpt_turn_indices=[1, 2],
    )


async def test_filter_semantic_duplicates_no_existing_skips_agent(monkeypatch):
    spy = AsyncMock()
    monkeypatch.setattr(dedup_agent, "run", spy)
    guidelines = [_make_guideline("Подтверди номер телефона перед завершением звонка")]

    kept, usage = await filter_semantic_duplicates(guidelines, [])

    assert kept == guidelines
    assert usage is None
    spy.assert_not_awaited()


async def test_filter_semantic_duplicates_empty_guidelines_noop():
    kept, usage = await filter_semantic_duplicates([], ["Подтверди номер телефона перед завершением"])
    assert kept == []
    assert usage is None


CONFIGURED_DEDUP_MODEL = dedup_agent.model


async def test_filter_semantic_duplicates_drops_flagged_keeps_new(monkeypatch):
    dup = _make_guideline("Назови дату и время записи целиком перед прощанием")
    fresh = _make_guideline("Признай спешку собеседника, прежде чем продолжать по скрипту")

    requests = []

    async def respond(**request):
        requests.append(request)
        duplicate_of = 1 if dup.guideline in request["messages"][-1]["content"] else None
        return ChatCompletion.model_validate(
            {
                "id": "chatcmpl-dedup",
                "object": "chat.completion",
                "created": 0,
                "model": request["model"],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "id": "call-dedup",
                                    "type": "function",
                                    "function": {
                                        "name": request["tools"][0]["function"]["name"],
                                        "arguments": orjson.dumps(
                                            {
                                                "duplicate_of": duplicate_of,
                                                "reasoning": "Тестовое объяснение решения.",
                                            }
                                        ).decode(),
                                    },
                                }
                            ],
                        },
                    }
                ],
            }
        )

    monkeypatch.setattr(CONFIGURED_DEDUP_MODEL.client.chat.completions, "create", respond)

    with dedup_agent.override(model=CONFIGURED_DEDUP_MODEL):
        kept, usage = await filter_semantic_duplicates([dup, fresh], ["Проговаривай слот до прощания"])

    assert kept == [fresh]
    assert usage is not None
    assert usage.input_tokens == 200
    assert usage.output_tokens == 40
    assert len(requests) == 2
    for request in requests:
        assert request["model"] == generation_model_name(DEDUP_MODEL)
        assert request["reasoning_effort"] == "none"
        for field in (
            "temperature",
            "top_p",
            "presence_penalty",
            "frequency_penalty",
            "max_tokens",
            "max_completion_tokens",
        ):
            assert field not in request or isinstance(request[field], (NotGiven, Omit))


@pytest.mark.parametrize("index", [None, -1, 0, 1, 2, 3, 99])
async def test_dedup_only_discards_a_reference_to_an_existing_rule(monkeypatch, index):
    candidate = _make_guideline("Переформулируй вопрос, если собеседник его не понял")
    result = MagicMock(
        output=DedupVerdict(duplicate_of=index, reasoning="Проверяем ссылку на существующее правило"),
        usage=RunUsage(input_tokens=80, output_tokens=15),
    )
    run = AsyncMock(return_value=result)
    monkeypatch.setattr(dedup_agent, "run", run)

    kept, usage = await filter_semantic_duplicates([candidate], ["Говори короче", "Переформулируй непонятный вопрос"])

    assert kept == ([] if index in (1, 2) else [candidate])
    assert usage is result.usage
    run.assert_awaited_once()


@pytest.mark.parametrize("error", [Exception("API down"), TimeoutError()], ids=["generic_exception", "timeout"])
async def test_filter_semantic_duplicates_fails_open_on_error(monkeypatch, error):
    monkeypatch.setattr(dedup_agent, "run", AsyncMock(side_effect=error))
    guidelines = [_make_guideline("Подтверди адрес клиники, если собеседник звонит впервые")]

    kept, usage = await filter_semantic_duplicates(guidelines, ["Подтверди номер телефона перед завершением"])

    assert kept == guidelines
    assert usage is None


async def _run_reflection(existing_guidelines: list[str], knowledge: str = ""):
    return await run_reflection(
        role=AgentRoleEnum.APPOINTMENT_AGENT,
        role_name="Агент записи",
        transcript=[
            ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Здравствуйте."),
            ExcerptTurn(speaker=ExcerptSpeakerEnum.ASSISTANT, text="Чем помочь?"),
        ],
        outcome=CallOutcomeEnum.PARTIAL,
        outcome_summary="Звонок с прогрессом",
        sentiment=SentimentEnum.NEGATIVE,
        sentiment_score=-0.4,
        existing_guidelines=existing_guidelines,
        knowledge=knowledge,
        policy=None,
    )


def _reflection_run(lapse_turn: int | None, guidelines, input_tokens: int):
    run = MagicMock()
    run.output = ReflectionResult(lapse_turn=lapse_turn, guidelines=guidelines)
    run.usage = RunUsage(input_tokens=input_tokens, output_tokens=10)
    return run


@pytest.mark.parametrize("error", [Exception("API Error"), TimeoutError()], ids=["generic_exception", "timeout"])
async def test_run_reflection_returns_none_on_failure(monkeypatch, error):
    monkeypatch.setattr(reflection_agent, "run", AsyncMock(side_effect=error))

    assert await _run_reflection([]) is None


async def test_run_reflection_assembles_result_with_separate_usages(monkeypatch):
    candidate = _make_guideline("Признай спешку собеседника, прежде чем продолжать по скрипту")
    reflection_result = MagicMock()
    reflection_result.output = ReflectionResult(
        lapse_turn=2,
        guidelines=[candidate],
    )
    reflection_result.usage = RunUsage(input_tokens=500, output_tokens=120)
    monkeypatch.setattr(reflection_agent, "run", AsyncMock(return_value=reflection_result))

    dedup_result = MagicMock()
    dedup_result.output = DedupVerdict(duplicate_of=None, reasoning="Новое поведение, в списке нет.")
    dedup_result.usage = RunUsage(input_tokens=80, output_tokens=15)
    monkeypatch.setattr(dedup_agent, "run", AsyncMock(return_value=dedup_result))

    run = await _run_reflection(["Подтверди номер телефона перед завершением"])

    assert run is not None
    assert run.output.guidelines == [candidate]
    assert run.reflection_usage.input_tokens == 500
    assert run.dedup_usage.input_tokens == 80


async def test_run_reflection_skips_dedup_without_existing_guidelines(monkeypatch):
    candidate = _make_guideline("Признай спешку собеседника, прежде чем продолжать по скрипту")
    reflection_result = MagicMock()
    reflection_result.output = ReflectionResult(
        lapse_turn=2,
        guidelines=[candidate],
    )
    reflection_result.usage = RunUsage(input_tokens=500, output_tokens=120)
    monkeypatch.setattr(reflection_agent, "run", AsyncMock(return_value=reflection_result))

    dedup_spy = AsyncMock()
    monkeypatch.setattr(dedup_agent, "run", dedup_spy)

    run = await _run_reflection([])

    assert run is not None
    assert run.output.guidelines == [candidate]
    assert run.dedup_usage is None
    dedup_spy.assert_not_awaited()


def test_a_guideline_cannot_be_returned_without_the_misstep_that_earned_it():
    lesson = Guideline(
        guideline="Уточняй у собеседника удобное время до конца разговора.",
        reason="Ассистент закончил, не назначив время.",
        excerpt_turn_indices=[1, 2],
    )
    assert ReflectionResult().guidelines == []
    assert ReflectionResult(lapse_turn=2, guidelines=[lesson]).guidelines == [lesson]

    with pytest.raises(ValidationError):
        ReflectionResult(guidelines=[lesson])


async def test_grounded_pass_runs_only_after_the_blind_gate_finds_a_lesson(monkeypatch):
    candidate = _make_guideline("Не называй услуг, которых нет в базе знаний")
    gate = _reflection_run(2, [candidate], input_tokens=500)
    grounded = _reflection_run(2, [candidate], input_tokens=700)
    agent_spy = AsyncMock(side_effect=[gate, grounded])
    monkeypatch.setattr(reflection_agent, "run", agent_spy)

    run = await _run_reflection([], knowledge="Услуги: стрижка 2500 ₽.")

    assert run is not None
    assert agent_spy.await_count == 2
    assert agent_spy.await_args_list[0].kwargs["deps"].knowledge == ""
    assert agent_spy.await_args_list[1].kwargs["deps"].knowledge == "Услуги: стрижка 2500 ₽."
    assert run.reflection_usage.input_tokens == 1200


async def test_clean_gate_skips_the_grounded_pass(monkeypatch):
    agent_spy = AsyncMock(return_value=_reflection_run(None, [], input_tokens=500))
    monkeypatch.setattr(reflection_agent, "run", agent_spy)

    run = await _run_reflection([], knowledge="Услуги: стрижка 2500 ₽.")

    assert run is not None
    assert agent_spy.await_count == 1
    assert run.output.guidelines == []
    assert run.reflection_usage.input_tokens == 500


async def test_failed_grounded_pass_rejects_the_lesson_and_retains_known_usage(monkeypatch):
    candidate = _make_guideline("Не называй услуг, которых нет в базе знаний")
    gate = _reflection_run(2, [candidate], input_tokens=500)
    agent_spy = AsyncMock(side_effect=[gate, TimeoutError()])
    monkeypatch.setattr(reflection_agent, "run", agent_spy)

    run = await _run_reflection([], knowledge="Услуги: стрижка 2500 ₽.")

    assert run is not None
    assert agent_spy.await_count == 2
    assert run.output is None
    assert run.reflection_usage.input_tokens == 500


async def test_grounded_pass_can_veto_a_blind_lesson(monkeypatch):
    candidate = _make_guideline("Не называй услуг, которых нет в базе знаний")
    monkeypatch.setattr(
        reflection_agent,
        "run",
        AsyncMock(side_effect=[_reflection_run(2, [candidate], 500), _reflection_run(None, [], 700)]),
    )

    run = await _run_reflection([], knowledge="Компания действительно оказывает названную услугу")

    assert run.output.guidelines == []
    assert run.reflection_usage.input_tokens == 1200


@pytest.mark.parametrize(
    "lapse_turn,indices",
    [
        (1, [1, 2]),
        (3, [2, 3]),
        (2, [1]),
        (2, [2, 1]),
        (2, [1, 3]),
        (2, [2, 2]),
        (2, [0, 1, 2]),
        (True, [1, 2]),
        (2, [1, "2"]),
    ],
)
async def test_model_cannot_invent_or_relabel_its_evidence(lapse_turn, indices):
    def reply(messages, info):
        return ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name=info.output_tools[0].name,
                    args={
                        "lapse_turn": lapse_turn,
                        "guidelines": [
                            {
                                "guideline": "Переформулируй вопрос, если собеседник его не понял",
                                "reason": "Собеседник не понял заданный вопрос",
                                "excerpt_turn_indices": indices,
                            }
                        ],
                    },
                )
            ]
        )

    with reflection_agent.override(model=FunctionModel(reply)):
        assert await _run_reflection([]) is None


async def test_real_output_validator_accepts_source_references():
    def reply(messages, info):
        return ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name=info.output_tools[0].name,
                    args=ReflectionResult(
                        lapse_turn=2,
                        guidelines=[_make_guideline("Переформулируй вопрос, если собеседник его не понял")],
                    ).model_dump(),
                )
            ]
        )

    with reflection_agent.override(model=FunctionModel(reply)):
        result = await _run_reflection([])
    assert result is not None
    assert result.output.guidelines[0].excerpt_turn_indices == [1, 2]


async def test_both_reflection_passes_receive_the_same_captured_policy():
    policy = "Уточняй непонятные вопросы.\nНе обещай недоступных действий."
    seen = []
    candidate = _make_guideline("Переформулируй вопрос, если собеседник его не понял")

    def reply(messages, info):
        seen.append(info.instructions)
        output = ReflectionResult(lapse_turn=2, guidelines=[candidate]) if len(seen) == 1 else ReflectionResult()
        return ModelResponse(parts=[ToolCallPart(tool_name=info.output_tools[0].name, args=output.model_dump())])

    with reflection_agent.override(model=FunctionModel(reply)):
        result = await run_reflection(
            role=AgentRoleEnum.CUSTOM,
            role_name="Ассистент",
            transcript=[
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Не понял вопрос"),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.ASSISTANT, text="Какой вопрос?"),
            ],
            outcome=CallOutcomeEnum.PARTIAL,
            outcome_summary=None,
            sentiment=None,
            sentiment_score=None,
            existing_guidelines=[],
            knowledge="Текущий прайс: диагностика 900 рублей",
            policy=policy,
        )

    assert result is not None and result.output.guidelines == []
    assert len(seen) == 2
    assert all(orjson.dumps({"captured_call_policy": policy}).decode() in instructions for instructions in seen)
    assert "Текущий прайс: диагностика 900 рублей" not in seen[0]
    assert "Текущий прайс: диагностика 900 рублей" in seen[1]
