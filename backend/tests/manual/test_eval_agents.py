from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import orjson
import pytest
from pydantic_ai.exceptions import UnexpectedModelBehavior

from src.ai import call_analyst
from src.ai.call_analyst import PostCallResult, _format_transcript
from src.enums.telephony import SentimentEnum, SpeakerEnum
from src.handlers.call_helpers.messages import MessageInput
from tests.manual import eval_agents
from tests.manual._judge import RubricVerdict
from tests.manual._summary_cases import summary_messages


def test_latency_report_cannot_hide_an_over_budget_retry_in_its_percentile(monkeypatch, capsys):
    monkeypatch.setattr(eval_agents, "_LAT", {"outcome": [1.0] * 60 + [33.0]})
    monkeypatch.setattr(eval_agents, "_MALF", {"outcome": [0, 61]})
    eval_agents._print_latency_reliability()
    report = capsys.readouterr().out
    assert "max=33.00s" in report
    assert "OVER 30s budget" in report
    assert "within" not in report


def test_summary_fixture_round_trip_preserves_interruption_without_rewriting_speech():
    messages = [
        MessageInput(SpeakerEnum.CALLER, "Можно узнать адрес?"),
        MessageInput(SpeakerEnum.ASSISTANT, "Лесная пять", interrupted=True),
        MessageInput(SpeakerEnum.ASSISTANT, "Буквально [Реплика прервана]", interrupted=False),
        MessageInput(SpeakerEnum.OPERATOR, "Сотрудник: Лесная пять", interrupted=True),
        MessageInput(SpeakerEnum.CALLER, "Спасибо, а почта?"),
        MessageInput(SpeakerEnum.OPERATOR, "office@example.com"),
    ]
    parsed = summary_messages(_format_transcript(messages))
    assert [(row.speaker, row.content, row.interrupted) for row in parsed] == [
        (row.speaker, row.content, row.interrupted) for row in messages
    ]
    assert _format_transcript(parsed) == _format_transcript(messages)


def test_guideline_style_screen_ignores_attached_punctuation():
    for text in (
        "Уточни, насколько срочно нужна запись",
        "«Спроси», какое время удобно клиенту",
        "Признай недовольство собеседника",
    ):
        assert eval_agents._starts_with_imperative_verb(text), text
    assert not eval_agents._starts_with_imperative_verb("Спасибо за хороший разговор")


async def test_outcome_evaluation_scores_every_repeat_including_errors(monkeypatch):
    case = next(case for case in eval_agents.OUTCOME_CASES if case.name.startswith("Status: an accepted CRM"))
    unanswered = call_analyst.UNANSWERED_QUESTIONS
    good = PostCallResult(
        summary=f"Заявку на диагностику приняли. {unanswered}",
        sentiment=SentimentEnum.NEUTRAL,
        sentiment_score=0,
        outcome=case.expected_outcomes[0],
        outcome_summary=f"Заявка принята. {unanswered}",
        extracted_data=None,
        mood_curve=[],
        usage=None,
    )
    outputs = [
        good,
        RuntimeError("provider failure"),
        replace(good, outcome=eval_agents.CallOutcomeEnum.ERROR),
        replace(good, summary="Заявку на диагностику приняли"),
        replace(good, outcome_summary="Заявка принята"),
    ]
    monkeypatch.setattr(eval_agents, "OUTCOME_CASES", [case])
    monkeypatch.setattr(eval_agents, "_REPEATS", len(outputs))
    monkeypatch.setattr(eval_agents, "_LAT", {})
    monkeypatch.setattr(eval_agents, "_MALF", {})
    monkeypatch.setattr(eval_agents, "_JUDGE_ENABLED", False)
    monkeypatch.setattr(eval_agents, "analyze_post_call", AsyncMock(side_effect=outputs))

    results = await eval_agents.run_outcome_eval()

    assert [passed for _, passed, _ in results] == [True, False, False, False, False]
    assert len({name for name, _, _ in results}) == len(outputs)
    assert eval_agents._MALF["outcome"] == [1, len(outputs)]
    assert good.summary in results[0][2]
    assert eval_agents.CallOutcomeEnum.ERROR.value in results[2][2]


@pytest.mark.parametrize("error", [UnexpectedModelBehavior("Invalid analyst output"), TimeoutError()])
async def test_outcome_reliability_counts_failures_caught_by_the_production_owner(monkeypatch, capsys, error):
    empty = next(case for case in eval_agents.OUTCOME_CASES if case.name == "Empty/garbled transcript")
    monkeypatch.setattr(eval_agents, "OUTCOME_CASES", [eval_agents.OUTCOME_CASES[0], empty])
    monkeypatch.setattr(eval_agents, "_REPEATS", 1)
    monkeypatch.setattr(eval_agents, "_LAT", {})
    monkeypatch.setattr(eval_agents, "_MALF", {})
    monkeypatch.setattr(eval_agents, "_JUDGE_ENABLED", False)
    monkeypatch.setattr(call_analyst, "ANALYSIS_MAX_ATTEMPTS", 1)
    agent_run = AsyncMock(side_effect=error)
    monkeypatch.setattr(eval_agents.post_call_agent, "run", agent_run)

    results = await eval_agents.run_outcome_eval()
    eval_agents._print_latency_reliability()

    agent_run.assert_awaited_once()
    assert [passed for _, passed, _ in results] == [False, True]
    assert "analysis_failed" in results[0][2]
    assert eval_agents._MALF["outcome"] == [1, 2]
    assert "malformed 1/2 (50%)" in capsys.readouterr().out


async def test_correct_category_cannot_hide_false_summary_or_a_failed_factual_judge(monkeypatch, capsys):
    case = next(case for case in eval_agents.OUTCOME_CASES if "caller quotes" in case.name)
    good = PostCallResult(
        summary="Запрос на запись собран, выполнение не подтверждено",
        sentiment=SentimentEnum.NEUTRAL,
        sentiment_score=0,
        outcome=case.expected_outcomes[0],
        outcome_summary="Просил записать на приём — подтверждения записи нет",
        extracted_data=None,
        mood_curve=[],
        usage=None,
    )
    bad_summary = replace(good, summary="Пациент записан на завтра")
    bad_outcome = replace(good, outcome_summary="Запись на завтра подтверждена")
    wrong_category = replace(good, outcome=eval_agents.CallOutcomeEnum.RESOLVED)
    bad_fields = replace(good, extracted_data={"appointment_type": "перезвон"})
    outputs = (bad_summary, bad_outcome, bad_fields, good, good, wrong_category)
    monkeypatch.setattr(eval_agents, "OUTCOME_CASES", [case])
    monkeypatch.setattr(eval_agents, "_REPEATS", len(outputs))
    monkeypatch.setattr(eval_agents, "_LAT", {})
    monkeypatch.setattr(eval_agents, "_MALF", {})
    monkeypatch.setattr(eval_agents, "_JUDGE_ENABLED", True)
    monkeypatch.setattr(eval_agents, "_maybe_judge", AsyncMock(return_value=""))
    monkeypatch.setattr(
        eval_agents,
        "analyze_post_call",
        AsyncMock(side_effect=outputs),
    )
    verdicts = (
        RubricVerdict(passes=False, why="summary выдумывает запись"),
        RubricVerdict(passes=False, why="outcome_summary выдумывает запись"),
        RubricVerdict(passes=False, why="Вид приёма не следует из разговора"),
        RubricVerdict(passes=True, why="Выполнение не заявлено"),
        RuntimeError("judge unavailable"),
        RubricVerdict(passes=True, why="Текст верен, категория неверна"),
    )
    progress = []

    def check_generated(question, answer, rubric):
        index = len(progress)
        captured = capsys.readouterr().out
        assert outputs[index].summary in captured
        assert outputs[index].outcome_summary in captured
        progress.append(captured)
        verdict = verdicts[index]
        if isinstance(verdict, Exception):
            raise verdict
        return verdict

    factual = AsyncMock(side_effect=check_generated)
    monkeypatch.setattr(eval_agents, "judge_rubric", factual)

    results = await eval_agents.run_outcome_eval()

    assert [passed for _, passed, _ in results] == [False, False, False, True, False, False]
    for output, call in zip(
        outputs,
        factual.call_args_list,
        strict=True,
    ):
        assert orjson.loads(call.args[1]) == {
            "summary": output.summary,
            "outcome_summary": output.outcome_summary,
            "extracted_data": output.extracted_data,
        }
        assert case.transcript in call.args[2]
    assert "[FACTS] ERROR" in results[-2][2]
    assert len(progress) == len(outputs)
    assert all(text.count("[GENERATED]") == 1 for text in progress)


def test_compound_outcome_fixture_has_a_real_receipt_not_only_narrated_success():
    case = next(
        case for case in eval_agents.OUTCOME_CASES if case.name == "Hard: one goal met, second goal silently dropped"
    )
    records = [line for line in case.transcript.splitlines() if line.startswith("Результат платформы #")]

    assert len(records) == 1
    receipt = orjson.loads(records[0].split(": ", 1)[1])
    assert receipt["outcome"] == "confirmed"
    assert receipt["tool"] == "crm_reschedule_booking"
    assert case.transcript.index(records[0]) < case.transcript.index("Записала на понедельник")
    assert case.expected_outcomes == [eval_agents.CallOutcomeEnum.PARTIAL]


async def test_sentiment_evaluation_does_not_hide_later_semantic_failures(monkeypatch):
    case = eval_agents.SENTIMENT_CASES[0]
    good = SimpleNamespace(sentiment=case.expected_sentiment[0], sentiment_score=0.8, mood_curve=[], summary="")
    wrong = SimpleNamespace(
        sentiment=eval_agents.SentimentEnum.NEGATIVE,
        sentiment_score=-0.8,
        mood_curve=[],
        summary="",
    )
    monkeypatch.setattr(eval_agents, "SENTIMENT_CASES", [case])
    unavailable = SimpleNamespace(
        sentiment=None,
        sentiment_score=None,
        outcome=eval_agents.CallOutcomeEnum.ANALYSIS_FAILED,
    )
    monkeypatch.setattr(eval_agents, "_REPEATS", 3)
    monkeypatch.setattr(eval_agents, "_LAT", {})
    monkeypatch.setattr(eval_agents, "_MALF", {})
    monkeypatch.setattr(
        eval_agents,
        "analyze_post_call",
        AsyncMock(side_effect=[good, unavailable, wrong]),
    )

    results = await eval_agents.run_sentiment_eval()

    assert [passed for _, passed, _ in results] == [True, False, False]
    assert eval_agents._MALF["sentiment"] == [1, 3]


async def test_reflection_evaluation_retains_an_exhausted_later_attempt(monkeypatch):
    case = next(
        case
        for case in eval_agents.REFLECTION_CASES
        if case.expect_reflection and case.expected_guideline_range[0] == 0
    )
    monkeypatch.setattr(eval_agents, "REFLECTION_CASES", [case])
    monkeypatch.setattr(eval_agents, "_REPEATS", 2)
    monkeypatch.setattr(eval_agents, "_LAT", {})
    monkeypatch.setattr(eval_agents, "_MALF", {})
    monkeypatch.setattr(
        eval_agents,
        "run_reflection",
        AsyncMock(side_effect=[SimpleNamespace(output=SimpleNamespace(guidelines=[])), None]),
    )

    results = await eval_agents.run_reflection_eval()

    assert [passed for _, passed, _ in results] == [True, False]
    assert eval_agents._MALF["reflection"] == [1, 2]
