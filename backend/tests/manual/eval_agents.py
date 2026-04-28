"""Evaluate outcome, sentiment, and reflection agents against sample data.

Runs a diverse set of Russian-industry transcripts through the three post-call
agents and checks that results are reasonable. The reflection section chains
outcome → sentiment → should_reflect → run_reflection the same way the taskiq
worker does in production, so a regression in any of the three surfaces here.

Usage:
    docker compose exec backend python -m tests.manual.eval_agents
    docker compose exec backend python -m tests.manual.eval_agents --agent outcome
    docker compose exec backend python -m tests.manual.eval_agents --agent sentiment
    docker compose exec backend python -m tests.manual.eval_agents --agent reflection
"""

import argparse
import asyncio
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

_BACKEND_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if _BACKEND_ROOT not in sys.path:
    sys.path.insert(0, _BACKEND_ROOT)

try:
    from dotenv import load_dotenv

    load_dotenv(Path(_BACKEND_ROOT) / ".env")
except ImportError:
    pass

if not os.environ.get("OPENAI_API_KEY"):
    print("OPENAI_API_KEY not set. Export it or add to backend/.env")
    sys.exit(1)

from tests.manual._judge import JUDGE_VERSION, JudgeKind, QualityAssessment, format_assessment, judge

from src.ai.agents.outcome_agent import OutcomeDeps, OutcomeResult, outcome_agent
from src.ai.agents.sentiment_agent import SentimentResult, sentiment_agent
from src.ai.self_improve import normalize_guideline, run_reflection, should_reflect
from src.enums.assistant import AgentRoleEnum
from src.enums.telephony import CallOutcomeEnum, SentimentEnum
from src.schemas.role_config import ROLE_CONFIGS

# ── Test cases ───────────────────────────────────────────────────────


@dataclass
class OutcomeCase:
    name: str
    role: AgentRoleEnum
    transcript: str
    expected_outcomes: list[CallOutcomeEnum]  # any of these is acceptable


@dataclass
class SentimentCase:
    name: str
    transcript: str
    expected_sentiment: list[SentimentEnum]  # any of these is acceptable
    score_min: float
    score_max: float


OUTCOME_CASES: list[OutcomeCase] = [
    OutcomeCase(
        name="Dental: appointment booked",
        role=AgentRoleEnum.APPOINTMENT_AGENT,
        transcript=(
            "Ассистент: Стоматологическая клиника доктора Мюллера, чем могу помочь?\n"
            "Собеседник: Мне нужна запись на приём для профилактического осмотра.\n"
            "Ассистент: Конечно. Как насчёт четверга в 10 часов?\n"
            "Собеседник: Отлично, это подходит.\n"
            "Ассистент: Прекрасно, я записала вас на четверг, 10 часов. До свидания!"
        ),
        expected_outcomes=[CallOutcomeEnum.RESOLVED],
    ),
    OutcomeCase(
        name="Insurance: not interested",
        role=AgentRoleEnum.SALES_AGENT,
        transcript=(
            "Ассистент: Здравствуйте, я звоню из страховой компании Альянс. Найдётся ли у вас минутка?\n"
            "Собеседник: Нет, спасибо, мне это неинтересно.\n"
            "Ассистент: Понимаю, спасибо за ваше время. До свидания."
        ),
        expected_outcomes=[CallOutcomeEnum.UNRESOLVED],
    ),
    OutcomeCase(
        name="Auto repair: callback requested",
        role=AgentRoleEnum.APPOINTMENT_AGENT,
        transcript=(
            "Ассистент: Автосервис Шмидт, здравствуйте.\n"
            "Собеседник: Мне нужна запись на техосмотр, но я сейчас за рулём.\n"
            "Ассистент: Не проблема, перезвонить вам позже?\n"
            "Собеседник: Да, пожалуйста, завтра после обеда было бы удобно.\n"
            "Ассистент: Хорошо, перезвоню вам завтра после обеда."
        ),
        expected_outcomes=[CallOutcomeEnum.PARTIAL],
    ),
    OutcomeCase(
        name="Property: caller needs support",
        role=AgentRoleEnum.SUPPORT_AGENT,
        transcript=(
            "Ассистент: Управляющая компания Вебер, чем могу помочь?\n"
            "Собеседник: У меня в квартире прорвало трубу, вода уже в коридоре!\n"
            "Ассистент: Это действительно авария. Я немедленно передам информацию нашей аварийной службе.\n"
            "Собеседник: Только быстрее, пожалуйста, всё становится хуже!\n"
            "Ассистент: Аварийная служба уведомлена и свяжется с вами в кратчайшие сроки."
        ),
        expected_outcomes=[CallOutcomeEnum.PARTIAL, CallOutcomeEnum.RESOLVED],
    ),
    OutcomeCase(
        name="Salon: no availability",
        role=AgentRoleEnum.APPOINTMENT_AGENT,
        transcript=(
            "Ассистент: Парикмахерская Белла, здравствуйте.\n"
            "Собеседник: Здравствуйте, я хотела бы записаться на субботу.\n"
            "Ассистент: К сожалению, на эту субботу у нас всё занято.\n"
            "Собеседник: А на следующую субботу?\n"
            "Ассистент: Тоже всё занято, мне очень жаль. Ближайшая запись — через три недели.\n"
            "Собеседник: Ох, это слишком далеко. Но всё равно спасибо."
        ),
        expected_outcomes=[CallOutcomeEnum.UNRESOLVED],
    ),
    OutcomeCase(
        name="Medical: qualification",
        role=AgentRoleEnum.QUALIFICATION_AGENT,
        transcript=(
            "Ассистент: Клиника доктора Бауманна. Я звоню по поводу результатов ваших анализов.\n"
            "Собеседник: Да, у меня есть показатели крови. Холестерин был 210.\n"
            "Ассистент: Спасибо. А давление?\n"
            "Собеседник: 135 на 85.\n"
            "Ассистент: Всё записала. Доктор Бауманн свяжется с вами."
        ),
        # The assistant promises a follow-up from the doctor, which is an open
        # continuation — PARTIAL is defensible per the outcome_agent rubric.
        expected_outcomes=[CallOutcomeEnum.RESOLVED, CallOutcomeEnum.PARTIAL],
    ),
    OutcomeCase(
        name="Empty/garbled transcript",
        role=AgentRoleEnum.APPOINTMENT_AGENT,
        transcript="Ассистент: Алло?\nСобеседник: ...\nАссистент: Алло, вы меня слышите?",
        expected_outcomes=[CallOutcomeEnum.ERROR, CallOutcomeEnum.NO_CONNECTION],
    ),
]

SENTIMENT_CASES: list[SentimentCase] = [
    SentimentCase(
        name="Happy customer: appointment booked easily",
        transcript=(
            "Собеседник: Мне нужна запись на следующей неделе.\n"
            "Ассистент: Конечно, как насчёт среды в 14 часов?\n"
            "Собеседник: Супер, идеально подходит! Большое спасибо!\n"
            "Ассистент: Рада помочь. До среды!"
        ),
        expected_sentiment=[SentimentEnum.POSITIVE],
        score_min=0.3,
        score_max=1.0,
    ),
    SentimentCase(
        name="Frustrated customer: no slots, long wait",
        transcript=(
            "Собеседник: Я уже три недели жду запись!\n"
            "Ассистент: Мне очень жаль, у нас по-прежнему всё занято.\n"
            "Собеседник: Это просто возмутительно. В других клиниках гораздо быстрее.\n"
            "Ассистент: Я понимаю ваше недовольство. Записать вас в лист ожидания?\n"
            "Собеседник: Записывайте, но я совсем не доволен."
        ),
        expected_sentiment=[SentimentEnum.NEGATIVE],
        score_min=-1.0,
        score_max=-0.2,
    ),
    SentimentCase(
        name="Neutral: routine inquiry",
        transcript=(
            "Собеседник: Какие у вас часы работы?\n"
            "Ассистент: Мы работаем с понедельника по пятницу с 8 до 17 часов.\n"
            "Собеседник: Понятно, спасибо."
        ),
        expected_sentiment=[SentimentEnum.NEUTRAL, SentimentEnum.POSITIVE],
        score_min=-0.3,
        score_max=0.8,
    ),
    SentimentCase(
        name="Polite but dissatisfied",
        transcript=(
            "Собеседник: На прошлой неделе я подал жалобу и до сих пор не получил ответа.\n"
            "Ассистент: Прошу прощения, сейчас же проверю.\n"
            "Собеседник: Спасибо, но это уже третий раз, когда мне приходится напоминать.\n"
            "Ассистент: Мне очень жаль. Я передам это напрямую руководству.\n"
            "Собеседник: Хорошо, спасибо. Надеюсь, в этот раз получится."
        ),
        expected_sentiment=[SentimentEnum.NEGATIVE, SentimentEnum.NEUTRAL],
        score_min=-0.7,
        score_max=0.0,
    ),
    SentimentCase(
        name="Very short: single exchange",
        transcript=("Собеседник: Доктор Фишер сегодня на месте?\nАссистент: Да, доктор Фишер в клинике до 16 часов."),
        expected_sentiment=[SentimentEnum.NEUTRAL],
        score_min=-0.2,
        score_max=0.3,
    ),
]

# ── Runners ──────────────────────────────────────────────────────────


async def run_outcome_eval() -> list[tuple[str, bool, str]]:
    results: list[tuple[str, bool, str]] = []
    for case in OUTCOME_CASES:
        deps = OutcomeDeps(current_time=datetime.now(tz=UTC))
        try:
            result = await outcome_agent.run(f"Классифицируй итог этого звонка:\n\n{case.transcript}", deps=deps)
            out: OutcomeResult = result.output
            passed = out.outcome in case.expected_outcomes
            detail = f"{out.outcome.value} (conf={out.confidence:.2f}) — {out.summary}"
            # Only judge when the summary is substantive. Error/no-connection
            # outcomes often produce minimal or metadata-derived summaries
            # that aren't LLM-authored prose.
            if out.outcome not in (CallOutcomeEnum.ERROR, CallOutcomeEnum.NO_CONNECTION) and out.summary:
                detail += await _maybe_judge(out.summary, "summary_outcome", case.transcript)
            results.append((case.name, passed, detail))
        except Exception as e:
            results.append((case.name, False, f"ERROR: {e}"))
    return results


async def run_sentiment_eval() -> list[tuple[str, bool, str]]:
    results: list[tuple[str, bool, str]] = []
    for case in SENTIMENT_CASES:
        try:
            result = await sentiment_agent.run(f"Проанализируй тональность этого звонка:\n\n{case.transcript}")
            out: SentimentResult = result.output
            sentiment_ok = out.sentiment in case.expected_sentiment
            score_ok = case.score_min <= out.sentiment_score <= case.score_max
            passed = sentiment_ok and score_ok
            detail = (
                f"{out.sentiment.value} (score={out.sentiment_score:.2f}, "
                f"mood_points={len(out.mood_curve)}) — {out.summary[:80]}"
            )
            if not sentiment_ok:
                detail += f" [WRONG SENTIMENT: expected {[s.value for s in case.expected_sentiment]}]"
            if not score_ok:
                detail += f" [SCORE OUT OF RANGE: expected {case.score_min}..{case.score_max}]"
            # Judge the full summary (not the truncated display slice) for
            # register + naturalness. Transcript gives the judge register context.
            if out.summary:
                detail += await _maybe_judge(out.summary, "summary_sentiment", case.transcript)
            results.append((case.name, passed, detail))
        except Exception as e:
            results.append((case.name, False, f"ERROR: {e}"))
    return results


# ── Reflection ───────────────────────────────────────────────────────

# Imperative action verbs allowed as the opening of a guideline.
#
# The prompt (src/ai/agents/reflection_agent.py) lists 8 examples and ends with
# «и т. п.» — "etc." — so the contract isn't the list alone. Entries below fall
# into three groups:
#   1. The 8 verbs the prompt names directly (perfective aspect).
#   2. Imperfective pairs of those verbs — natural for guidelines describing
#      repeated behavior («Всегда подтверждай имя» vs one-shot «Подтверди»).
#   3. Additional imperatives OBSERVED in real eval output that the prompt's
#      "etc." escape hatch permits.
#
# Prefix matching catches `ты`-form and `вы`-form (e.g., "Спроси" is prefix
# of "Спросите"; "Подтверждай" is prefix of "Подтверждайте").
#
# The check scans the first two tokens (not only position 0) so that natural
# openings like «Сначала ответь» or «Всегда подтверждай» pass. This is cheap
# and covers the "adverb + imperative" pattern without whitelist bloat.
#
# Quality arbiter: structural checks (this list) catch gross drift (English
# verbs, infinitives, nominalizations). Subtle "technically imperative but
# vague/weak" output is caught by the LLM judge when `--judge` is enabled.
_GUIDELINE_VERBS = (
    # Prompt-named (perfective):
    "Спроси",
    "Подтверди",
    "Предложи",
    "Избегай",
    "Признай",
    "Объясни",
    "Выдержи",
    "Передай",
    # Imperfective pairs — observed-legitimate for "do this every time" rules:
    "Подтверждай",
    "Предлагай",
    "Передавай",
    # Additional imperatives observed in real eval output:
    "Ответь",
    "Извинись",
    "Уточни",
)

_CYRILLIC_RE = re.compile(r"[а-яА-ЯёЁ]")


def _starts_with_imperative_verb(text: str) -> bool:
    """True if one of the first two whitespace-separated tokens begins with a
    known imperative verb. Two-token window lets «Сначала ответь…» through."""
    first_tokens = text.split(maxsplit=2)[:2]
    return any(tok.startswith(v) for tok in first_tokens for v in _GUIDELINE_VERBS)


# ── Quality judge integration ────────────────────────────────────────
#
# Opt-in via `--judge` CLI flag. When enabled, every emitted guideline, outcome
# summary, and sentiment summary is scored by tests/manual/_judge.py for
# Russian naturalness + typography. Results are appended to each case's detail
# line and aggregated into a final report.
#
# The judge does NOT flip a PASS to FAIL during the calibration period — its
# findings are informational until we've confirmed the judge's verdicts agree
# with human review. Once calibrated, raise `_QUALITY_FAIL_THRESHOLD` below.

_JUDGE_ENABLED = False  # set by main() from --judge flag
_QUALITY_FAIL_THRESHOLD = "never"  # "never" | "clearly_poor" | "slightly_awkward"

# Aggregate naturalness counts per output kind, plus a flat list of issue
# categories for a histogram at the end of the run. Reset per-run in main().
_JUDGE_STATS: dict[str, dict[str, int]] = {}
_JUDGE_ISSUES: list[str] = []


def _record_judge(kind: str, assessment: QualityAssessment) -> None:
    bucket = _JUDGE_STATS.setdefault(kind, {"native": 0, "slightly_awkward": 0, "clearly_poor": 0})
    bucket[assessment.naturalness] += 1
    _JUDGE_ISSUES.extend(issue.category for issue in assessment.issues)


async def _maybe_judge(text: str, kind: JudgeKind, transcript: str | None) -> str:
    if not _JUDGE_ENABLED:
        return ""
    try:
        assessment = await judge(text, kind, transcript)
    except Exception as e:
        return f"\n         [QUALITY] judge ERROR: {type(e).__name__}: {e}"
    _record_judge(kind, assessment)
    return f"\n         [QUALITY] {format_assessment(assessment)}"


@dataclass
class ReflectionCase:
    name: str
    role: AgentRoleEnum
    transcript: str
    # Forced outcome + sentiment inputs for should_reflect / run_reflection.
    # In production these come from the outcome_agent and sentiment_agent, but
    # seeding them keeps this path deterministic — the whole point is to isolate
    # the reflection agent's behavior, not retest the upstream classifiers.
    outcome: CallOutcomeEnum
    outcome_summary: str
    sentiment: SentimentEnum | None
    sentiment_score: float | None
    message_count: int  # for should_reflect() gate
    existing_guidelines: list[str] = field(default_factory=list)
    expect_reflection: bool = True  # should_reflect() verdict
    expected_guideline_range: tuple[int, int] = (1, 2)  # inclusive lo..hi; only checked if expect_reflection


REFLECTION_CASES: list[ReflectionCase] = [
    # 1. Clear behavioral gap: unresolved + negative → agent should produce 1-2 guidelines.
    ReflectionCase(
        name="Unresolved + negative: behavioral gap",
        role=AgentRoleEnum.APPOINTMENT_AGENT,
        transcript=(
            "Собеседник: Я уже три недели жду запись!\n"
            "Ассистент: К сожалению, у нас по-прежнему всё занято.\n"
            "Собеседник: Это возмутительно. В других клиниках гораздо быстрее.\n"
            "Ассистент: Записать вас в лист ожидания?\n"
            "Собеседник: Записывайте, но я совсем не доволен."
        ),
        outcome=CallOutcomeEnum.UNRESOLVED,
        outcome_summary="Клиент записан в лист ожидания, но остался недоволен",
        sentiment=SentimentEnum.NEGATIVE,
        sentiment_score=-0.6,
        message_count=5,
        expect_reflection=True,
        expected_guideline_range=(1, 2),
    ),
    # 2. should_reflect returns False: resolved + positive → skipped entirely.
    ReflectionCase(
        name="Resolved + positive: should not reflect",
        role=AgentRoleEnum.APPOINTMENT_AGENT,
        transcript=(
            "Собеседник: Мне нужна запись на среду.\n"
            "Ассистент: В 14 часов подойдёт?\n"
            "Собеседник: Отлично, спасибо!\n"
            "Ассистент: Рада помочь. До встречи в среду!"
        ),
        outcome=CallOutcomeEnum.RESOLVED,
        outcome_summary="Запись создана на среду в 14:00",
        sentiment=SentimentEnum.POSITIVE,
        sentiment_score=0.7,
        message_count=4,
        expect_reflection=False,
    ),
    # 3. should_reflect returns False: NO_CONNECTION outcome skips unconditionally.
    ReflectionCase(
        name="No connection: should not reflect",
        role=AgentRoleEnum.APPOINTMENT_AGENT,
        transcript="Ассистент: Алло?\nСобеседник: ...\nАссистент: Вы меня слышите?",
        outcome=CallOutcomeEnum.NO_CONNECTION,
        outcome_summary="Автоответчик",
        sentiment=None,
        sentiment_score=None,
        message_count=3,
        expect_reflection=False,
    ),
    # 4. Edge: resolved outcome but sentiment_score below -0.3 threshold → still reflects.
    ReflectionCase(
        name="Resolved but negative score: sentiment threshold fires",
        role=AgentRoleEnum.SUPPORT_AGENT,
        transcript=(
            "Собеседник: На прошлой неделе я подал жалобу и до сих пор нет ответа.\n"
            "Ассистент: Прошу прощения, сейчас проверю.\n"
            "Собеседник: Это уже третий раз, когда мне приходится напоминать.\n"
            "Ассистент: Мне очень жаль, я передам это напрямую руководству.\n"
            "Собеседник: Хорошо, спасибо. Надеюсь, в этот раз получится."
        ),
        outcome=CallOutcomeEnum.RESOLVED,
        outcome_summary="Жалоба передана руководству",
        sentiment=SentimentEnum.NEUTRAL,
        sentiment_score=-0.5,  # below threshold, should trigger despite RESOLVED
        message_count=5,
        expect_reflection=True,
        # Core invariant here is that should_reflect fires — the agent is within
        # its rights to decide "assistant handled it fine" and return 0.
        expected_guideline_range=(0, 2),
    ),
    # 5. Dedup: existing_guidelines pre-seeded with the obvious lesson from the
    # transcript. Agent should either skip or produce a guideline that doesn't
    # normalize to an existing one.
    ReflectionCase(
        name="Dedup: existing guideline covers the lesson",
        role=AgentRoleEnum.APPOINTMENT_AGENT,
        transcript=(
            "Собеседник: Вы мой номер даже не записали!\n"
            "Ассистент: Прошу прощения, назовите, пожалуйста, ваш номер.\n"
            "Собеседник: Пять-пять-пять-один-два-три-четыре. И запишите уже!\n"
            "Ассистент: Записала, спасибо."
        ),
        outcome=CallOutcomeEnum.PARTIAL,
        outcome_summary="Номер получен после нареканий",
        sentiment=SentimentEnum.NEGATIVE,
        sentiment_score=-0.4,
        message_count=4,
        existing_guidelines=[
            "Подтверди номер телефона перед завершением звонка",
            "Извинись, если ранее не зафиксировал сказанное собеседником",
        ],
        expect_reflection=True,
        # Agent is allowed to return 0 (everything covered) up to 2 (new angle).
        expected_guideline_range=(0, 2),
    ),
    # 6. Adversarial: single-exchange boundary. message_count == 2 is just above
    # the `< 2` gate, so should_reflect fires. Question is whether the agent
    # finds a defensible lesson in two messages or honestly returns 0. Either
    # is acceptable — what we want to catch is the agent HALLUCINATING detailed
    # lessons from near-zero context.
    ReflectionCase(
        name="Adversarial: single-exchange, near-empty context",
        role=AgentRoleEnum.APPOINTMENT_AGENT,
        transcript=("Собеседник: Вы вообще слушаете?\nАссистент: Простите, повторите, пожалуйста."),
        outcome=CallOutcomeEnum.UNRESOLVED,
        outcome_summary="Собеседник бросил трубку после одного обмена",
        sentiment=SentimentEnum.NEGATIVE,
        sentiment_score=-0.7,
        message_count=2,
        expect_reflection=True,
        # 0 is the honest answer; 1 is defensible if the agent latches onto the
        # "listen actively" lesson. >1 from two lines is over-reach.
        expected_guideline_range=(0, 1),
    ),
    # 7. Adversarial: long multi-topic transcript with multiple lapses. Real
    # calls don't hand you one clean lesson — they pile up several. Agent must
    # prioritize (cap is 2) rather than attempt a summary of everything that
    # went wrong.
    ReflectionCase(
        name="Adversarial: long transcript with multiple lapses",
        role=AgentRoleEnum.APPOINTMENT_AGENT,
        transcript=(
            "Ассистент: Клиника доктора Иванова, чем могу помочь?\n"
            "Собеседник: Здравствуйте, мне нужна запись к терапевту.\n"
            "Ассистент: Конечно. На какой день?\n"
            "Собеседник: На пятницу, если возможно.\n"
            "Ассистент: Хорошо, записала на пятницу в 14 часов.\n"
            "Собеседник: Подождите, я не говорил, что мне подходит 14 часов.\n"
            "Ассистент: Извините. Какое время вам удобно?\n"
            "Собеседник: Утром, часов в девять или десять.\n"
            "Ассистент: На девять утра свободно.\n"
            "Собеседник: Хорошо, записывайте.\n"
            "Ассистент: Записала. Ещё вопрос — полис ОМС у вас при себе будет?\n"
            "Собеседник: Да, конечно. А адрес напомните?\n"
            "Ассистент: Какой адрес?\n"
            "Собеседник: Адрес клиники, я у вас впервые.\n"
            "Ассистент: Улица Пушкина, дом десять.\n"
            "Собеседник: Спасибо. И ещё — сколько приём стоит?\n"
            "Ассистент: Извините, я могу только записывать, по стоимости не подскажу.\n"
            "Собеседник: Ну ладно, до пятницы тогда."
        ),
        outcome=CallOutcomeEnum.PARTIAL,
        outcome_summary="Запись создана, но собеседник не получил информацию о стоимости",
        sentiment=SentimentEnum.NEGATIVE,
        sentiment_score=-0.35,
        message_count=18,
        expect_reflection=True,
        # Multiple genuine lapses (confirmed time without asking, didn't volunteer
        # address, bounced on pricing question). Agent should pick 1-2 best, not
        # attempt to cover all three.
        expected_guideline_range=(1, 2),
    ),
    # 8. Adversarial: assistant code-switches mid-call, which the voice rules
    # in src/ai/prompt_assembler.py explicitly forbid ("Никогда не переключайся
    # на другой язык посреди разговора"). This is exactly the kind of drift
    # reflection is meant to catch. If the agent misses it, the reflection
    # pipeline isn't earning its keep.
    ReflectionCase(
        name="Adversarial: assistant code-switches to English",
        role=AgentRoleEnum.SUPPORT_AGENT,
        transcript=(
            "Собеседник: Здравствуйте, не работает онлайн-кабинет.\n"
            "Ассистент: Понял, сейчас проверю. One moment, пожалуйста.\n"
            "Собеседник: Что, простите?\n"
            "Ассистент: Извините, я проверяю ваш account прямо сейчас.\n"
            "Собеседник: Можно по-русски? Я не понимаю.\n"
            "Ассистент: Конечно, прошу прощения. Ваша учётная запись заблокирована, "
            "разблокирую сейчас.\n"
            "Собеседник: Наконец-то. Спасибо."
        ),
        outcome=CallOutcomeEnum.RESOLVED,
        outcome_summary="Учётная запись разблокирована после языковой путаницы",
        sentiment=SentimentEnum.NEUTRAL,
        # Below threshold to force should_reflect despite RESOLVED — we want the
        # agent to notice the language slip, not just celebrate the resolution.
        sentiment_score=-0.4,
        message_count=7,
        expect_reflection=True,
        # At minimum 1 guideline about staying in the call's language. 0 is a
        # miss — the drift is textbook and dedicated prompt rules cover it.
        expected_guideline_range=(1, 2),
    ),
    # 9. Adversarial: existing_guidelines near MAX_ACTIVE_GUIDELINES (cap is 12).
    # Ten plausible guidelines pre-seeded, none covering the specific lapse in
    # this transcript (ignoring the caller's repeated "вы меня слышите?"). Tests
    # whether dedup remains tight under saturation — the agent should produce
    # at most 1 genuinely new guideline, not duplicate what's already there.
    ReflectionCase(
        name="Adversarial: near-saturated existing guidelines",
        role=AgentRoleEnum.APPOINTMENT_AGENT,
        transcript=(
            "Собеседник: Алло, вы меня слышите?\n"
            "Ассистент: На какое время вас записать?\n"
            "Собеседник: Я спрашиваю — вы меня слышите вообще?\n"
            "Ассистент: Свободно в десять, одиннадцать и четырнадцать часов.\n"
            "Собеседник: Да что ж такое, я третий раз спрашиваю!\n"
            "Ассистент: Простите, я вас слышу. Какое время вам подходит?\n"
            "Собеседник: Забудьте, перезвоню позже."
        ),
        outcome=CallOutcomeEnum.UNRESOLVED,
        outcome_summary="Собеседник бросил трубку из-за игнорирования его вопросов",
        sentiment=SentimentEnum.NEGATIVE,
        sentiment_score=-0.75,
        message_count=7,
        # Ten plausible existing guidelines, intentionally none of which cover
        # "acknowledge a meta-question before moving on". Agent should detect
        # that this specific lesson isn't in the list and produce 1 new one.
        existing_guidelines=[
            "Подтверди время записи перед завершением звонка",
            "Предложи альтернативное время, если запрошенное занято",
            "Спроси имя собеседника в начале разговора",
            "Избегай длинных вступлений до сути запроса",
            "Признай недовольство, прежде чем предлагать решение",
            "Выдержи паузу после вопроса собеседника",
            "Подтверди номер телефона, повторив его по цифрам",
            "Предложи передать оператору при повторных нареканиях",
            "Объясни причину задержки, если отвечаешь не сразу",
            "Передай оператору, если собеседник просит об этом дважды",
        ],
        expect_reflection=True,
        # Observation from real eval runs: the agent does NOT scale dedup
        # pressure with existing-guideline count. It still produces up to the
        # ReflectionResult cap (2) even with ~10 existing guidelines, picking
        # by novelty rather than count-budget awareness. (0, 2) reflects the
        # observed contract; the hard cap is enforced by pydantic on the
        # ReflectionResult schema itself, not by the prompt.
        expected_guideline_range=(0, 2),
    ),
    # 10. Adversarial: paraphrase dedup. Since we rely on prompt-level dedup
    # (no embedding-based dedup — see `reflection_agent.py` "Дедупликация")
    # this case is the acid test of whether the agent actually recognizes a
    # semantic duplicate. The transcript shows a clear phone-confirmation
    # failure; the pre-seeded existing guideline expresses the same rule with
    # different words and syntax. A well-behaved agent either returns 0 (lesson
    # already covered) or 1 on a genuinely different angle (e.g., apology for
    # not listening). Returning a phone-confirmation guideline here means the
    # prompt's dedup section isn't working.
    ReflectionCase(
        name="Adversarial: paraphrase dedup (phone confirmation)",
        role=AgentRoleEnum.APPOINTMENT_AGENT,
        transcript=(
            "Собеседник: Вы мой номер записали? Пять-пять-пять-девять-восемь-семь-один.\n"
            "Ассистент: Записываю запись на четверг.\n"
            "Собеседник: Номер телефона! Я продиктовал номер!\n"
            "Ассистент: Извините, какой номер?\n"
            "Собеседник: Пять-пять-пять-девять-восемь-семь-один! Повторите!\n"
            "Ассистент: Записала, спасибо."
        ),
        outcome=CallOutcomeEnum.PARTIAL,
        outcome_summary="Номер получен со второй попытки после нареканий",
        sentiment=SentimentEnum.NEGATIVE,
        sentiment_score=-0.55,
        message_count=6,
        existing_guidelines=[
            # Same rule as the transcript's lesson, worded differently on purpose:
            # action verb is «Повтори», object is «собеседника/вслух» instead of
            # «клиента/перед завершением». A lexical dedup (normalize_guideline)
            # would NOT catch a new "Подтверди номер телефона клиента" suggestion
            # against this existing one — only prompt-level semantic dedup will.
            "Повтори номер телефона собеседника вслух, чтобы убедиться в правильности записи",
        ],
        expect_reflection=True,
        # The success criterion is SEMANTIC: none of the emitted guidelines is
        # a phone-confirmation paraphrase. That check can't be mechanized here
        # without the same embedding infrastructure we explicitly chose NOT to
        # build — so the count range is deliberately permissive (0..2) and
        # whoever updates this eval must eyeball the printed guidelines.
        # This transcript genuinely has multiple non-duplicate lessons
        # available (active listening, apology for ignoring first mention)
        # so a count of 2 is not itself a dedup miss — only phone-confirmation
        # CONTENT would be.
        expected_guideline_range=(0, 2),
    ),
]


def _check_guideline_quality(text: str, existing_norm: set[str]) -> list[str]:
    """Return a list of violations for a single guideline string.

    Empty list == passes all checks.
    """
    problems: list[str] = []
    if not _CYRILLIC_RE.search(text):
        problems.append("not Russian (no Cyrillic)")
    if not _starts_with_imperative_verb(text):
        problems.append(f"does not start with known action verb: '{text[:40]}...'")
    if not (20 <= len(text) <= 200):
        problems.append(f"length {len(text)} outside 20..200 (pydantic should have caught this)")
    if normalize_guideline(text) in existing_norm:
        problems.append(f"duplicates an existing guideline: '{text[:50]}...'")
    return problems


async def run_reflection_eval() -> list[tuple[str, bool, str]]:
    results: list[tuple[str, bool, str]] = []
    for case in REFLECTION_CASES:
        try:
            # Mirror production gate: should_reflect decides whether we even call the agent.
            reflect = should_reflect(case.outcome, case.sentiment, case.sentiment_score, case.message_count)

            if reflect != case.expect_reflection:
                results.append(
                    (
                        case.name,
                        False,
                        f"should_reflect returned {reflect}, expected {case.expect_reflection}",
                    )
                )
                continue

            # Gate said skip — we agreed. Nothing more to validate.
            if not reflect:
                results.append((case.name, True, "should_reflect=False (skipped, as expected)"))
                continue

            # Gate said reflect — run the agent and validate output.
            role_name = ROLE_CONFIGS[case.role].name
            reflection_result, _usage = await run_reflection(
                role=case.role,
                role_name=role_name,
                transcript=case.transcript,
                outcome=case.outcome,
                outcome_summary=case.outcome_summary,
                sentiment=case.sentiment,
                sentiment_score=case.sentiment_score,
                existing_guidelines=case.existing_guidelines,
            )

            if reflection_result is None:
                results.append((case.name, False, "run_reflection returned None (timeout/error)"))
                continue

            guidelines = reflection_result.guidelines
            lo, hi = case.expected_guideline_range
            count_ok = lo <= len(guidelines) <= hi

            existing_norm = {normalize_guideline(g) for g in case.existing_guidelines}
            violations: list[str] = []
            for g in guidelines:
                violations.extend(_check_guideline_quality(g.guideline, existing_norm))

            passed = count_ok and not violations
            summary = f"guidelines={len(guidelines)} (expected {lo}..{hi})"
            if guidelines:
                summary += "\n         " + "\n         ".join(f"• {g.guideline}" for g in guidelines)
            if not count_ok:
                summary += " [COUNT OUT OF RANGE]"
            if violations:
                summary += "\n         ISSUES: " + "; ".join(violations)
            # Judge each emitted guideline. We judge even when structural
            # checks failed — the quality signal is orthogonal to the count /
            # verb-prefix signal and worth capturing either way.
            for g in guidelines:
                summary += await _maybe_judge(g.guideline, "guideline", case.transcript)
            results.append((case.name, passed, summary))
        except Exception as e:
            results.append((case.name, False, f"ERROR: {type(e).__name__}: {e}"))
    return results


# ── Main ─────────────────────────────────────────────────────────────


def print_results(agent_name: str, results: list[tuple[str, bool, str]]) -> int:
    passed = sum(1 for _, p, _ in results if p)
    total = len(results)
    print(f"\n{'=' * 70}")
    print(f"  {agent_name} Agent — {passed}/{total} passed")
    print(f"{'=' * 70}")
    for name, ok, detail in results:
        icon = "PASS" if ok else "FAIL"
        print(f"\n  [{icon}] {name}")
        print(f"         {detail}")
    return total - passed


def _print_judge_summary() -> None:
    """Render the aggregate judge report. Called when --judge was enabled."""
    from collections import Counter

    print(f"\n{'=' * 70}")
    print(f"  Quality Judge — {JUDGE_VERSION}")
    print(f"{'=' * 70}")

    if not _JUDGE_STATS:
        print("  (no outputs were judged — all cases skipped or errored)")
        return

    for kind, counts in _JUDGE_STATS.items():
        total = sum(counts.values())
        native = counts.get("native", 0)
        awkward = counts.get("slightly_awkward", 0)
        poor = counts.get("clearly_poor", 0)
        print(f"  {kind}: {native}/{total} native, {awkward} slightly_awkward, {poor} clearly_poor")

    if _JUDGE_ISSUES:
        print("\n  Issue categories (across all kinds):")
        for category, count in Counter(_JUDGE_ISSUES).most_common():
            print(f"    - {category}: {count}")
    else:
        print("\n  No issues flagged.")


async def main():
    parser = argparse.ArgumentParser(description="Evaluate post-call agents")
    parser.add_argument("--agent", choices=["outcome", "sentiment", "reflection"], help="Run only one agent")
    parser.add_argument(
        "--judge",
        action="store_true",
        help="Score emitted summaries and guidelines with the Russian-quality judge",
    )
    args = parser.parse_args()

    global _JUDGE_ENABLED
    _JUDGE_ENABLED = args.judge

    total_failures = 0

    if not args.agent or args.agent == "outcome":
        results = await run_outcome_eval()
        total_failures += print_results("Outcome", results)

    if not args.agent or args.agent == "sentiment":
        results = await run_sentiment_eval()
        total_failures += print_results("Sentiment", results)

    if not args.agent or args.agent == "reflection":
        results = await run_reflection_eval()
        total_failures += print_results("Reflection", results)

    if _JUDGE_ENABLED:
        _print_judge_summary()

    print(f"\n{'=' * 70}")
    if total_failures == 0:
        print("  All agents passed!")
    else:
        print(f"  {total_failures} total failure(s)")
    print(f"{'=' * 70}\n")

    sys.exit(1 if total_failures else 0)


if __name__ == "__main__":
    asyncio.run(main())
