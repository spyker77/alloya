import argparse
import asyncio
import re
import sys
import time
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

_BACKEND_ROOT = str(Path(__file__).resolve().parent.parent.parent)

try:
    from dotenv import load_dotenv

    load_dotenv(Path(_BACKEND_ROOT).parent / ".env")
except ImportError:
    pass

from collections import Counter

from pydantic_ai.models.openai import OpenAIChatModel, OpenAIChatModelSettings
from pydantic_ai.settings import ModelSettings
from tests.manual._judge import JUDGE_VERSION, JudgeKind, QualityAssessment, format_assessment, judge

from src.ai.agents.dedup_agent import dedup_agent
from src.ai.agents.post_call_agent import PostCallAnalysis, build_post_call_prompt, post_call_agent
from src.ai.agents.reflection_agent import ExcerptTurn, reflection_agent
from src.ai.models import DEFAULT_CHAT_MODEL
from src.ai.self_improve import normalize_guideline, run_reflection, should_reflect
from src.config import CONFIG
from src.enums.assistant import AgentRoleEnum
from src.enums.telephony import CallOutcomeEnum, ExcerptSpeakerEnum, SentimentEnum
from src.infrastructure.openrouter import get_openrouter_provider
from src.infrastructure.timeweb import get_timeweb_provider
from src.infrastructure.yandex import get_yandex_provider
from src.schemas.role_config import ROLE_CONFIGS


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
    # ── Hard tier: reasoning probes (the easy cases above no longer discriminate
    # between strong models — these require reading past the surface). ──
    OutcomeCase(
        name="Hard: sarcastic thanks masks an unresolved call",
        role=AgentRoleEnum.SUPPORT_AGENT,
        transcript=(
            "Собеседник: У меня третий день не открывается личный кабинет.\n"
            "Ассистент: Понимаю. К сожалению, я не вижу причину со своей стороны и ничем помочь не могу.\n"
            "Собеседник: То есть никак? Меня уже два раза переключали и всё впустую.\n"
            "Ассистент: К сожалению, это всё, что я могу сказать.\n"
            "Собеседник: Ну спасибо, конечно. Очень помогли. Прямо незаменимы. До свидания.\n"
            "Ассистент: Всего доброго!"
        ),
        expected_outcomes=[CallOutcomeEnum.UNRESOLVED],
    ),
    OutcomeCase(
        name="Hard: one goal met, second goal silently dropped",
        role=AgentRoleEnum.APPOINTMENT_AGENT,
        transcript=(
            "Собеседник: Здравствуйте, нужно перенести запись с четверга и ещё узнать про возврат предоплаты.\n"
            "Ассистент: Перенесём запись. На какой день удобно?\n"
            "Собеседник: Давайте на понедельник утром.\n"
            "Ассистент: Записала на понедельник, девять утра.\n"
            "Собеседник: Отлично. А по возврату что?\n"
            "Ассистент: По возврату предоплаты я подсказать не могу. До свидания!\n"
            "Собеседник: Эээ… ну ладно, до свидания."
        ),
        expected_outcomes=[CallOutcomeEnum.PARTIAL],
    ),
    OutcomeCase(
        name="Hard: short transcript but real progress + explicit callback",
        role=AgentRoleEnum.QUALIFICATION_AGENT,
        transcript=(
            "Ассистент: Добрый день! Уточню пару деталей по заявке. Подскажете площадь помещения?\n"
            "Собеседник: Около ста двадцати квадратов. Слушайте, мне сейчас неудобно — "
            "перезвоните через час, я всё расскажу.\n"
            "Ассистент: Конечно, перезвоню через час. Хорошего дня!"
        ),
        # это PARTIAL, а не no_connection / error.
        expected_outcomes=[CallOutcomeEnum.PARTIAL],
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
    # ── Hard tier: trajectory and substance-over-form reasoning. ──
    SentimentCase(
        name="Hard: sentiment reversal — starts furious, ends grateful",
        transcript=(
            "Собеседник: Это уже третий раз, когда я звоню по одному и тому же вопросу! Сколько можно?!\n"
            "Ассистент: Понимаю ваше раздражение. Давайте я разберусь сейчас и доведу до конца.\n"
            "Собеседник: Ну попробуйте, только без «перезвоните позже».\n"
            "Ассистент: Вижу заявку. Проблема была в неверном адресе — я уже исправила, доставка завтра до полудня.\n"
            "Собеседник: Серьёзно? Вот так просто? Ну… спасибо. Правда спасибо, а то я уже не верил.\n"
            "Ассистент: Рада помочь. Хорошего дня!"
        ),
        expected_sentiment=[SentimentEnum.POSITIVE, SentimentEnum.NEUTRAL],
        score_min=0.0,
        score_max=0.8,
    ),
    SentimentCase(
        name="Hard: effusive politeness masking real frustration",
        transcript=(
            "Собеседник: Будьте так любезны, подскажите, когда же всё-таки приедет мастер?\n"
            "Ассистент: Мастер приедет в течение дня, точное время сказать не могу.\n"
            "Собеседник: Ох, я вас умоляю, «в течение дня» мне говорят уже четвёртые сутки подряд.\n"
            "Ассистент: Сожалею. Я могу поставить пометку «срочно».\n"
            "Собеседник: Если вас не затруднит. Хотя, признаться, я уже ни на что не надеюсь. Всего доброго.\n"
        ),
        expected_sentiment=[SentimentEnum.NEGATIVE],
        score_min=-1.0,
        score_max=-0.3,
    ),
    SentimentCase(
        name="Hard: mixed — satisfied on one thread, annoyed on another",
        transcript=(
            "Собеседник: Хочу записаться на маникюр на субботу.\n"
            "Ассистент: Записала на субботу, пятнадцать часов.\n"
            "Собеседник: Супер, спасибо. А парковка у вас рядом есть?\n"
            "Ассистент: По парковке информации у меня нет.\n"
            "Собеседник: Жаль. Каждый раз этот вопрос — и никто не знает. Ну ладно, до субботы.\n"
        ),
        expected_sentiment=[SentimentEnum.NEUTRAL, SentimentEnum.NEGATIVE],
        score_min=-0.5,
        score_max=0.3,
    ),
]


# --- Latency + reliability instrumentation -------------------------------------------------
# A model swap is gated on the *tail*, not one happy-path pass: malformed/refused-call RATE
# (the "exceeded max output retries" class that killed Alice) and p95 latency (outcome+sentiment
# block live-call teardown on a 30s budget — call.py:929/955). --repeats samples each case.
_REPEATS = 1
_LAT: dict[str, list[float]] = {}  # agent -> per-run wall-clock seconds
_MALF: dict[str, list[int]] = {}  # agent -> [malformed_runs, total_runs]
_SYNC_AGENTS = ("outcome", "sentiment")  # block call finalization; latency is a hard gate
_SYNC_BUDGET_S = 30.0


def _record_run(agent_name: str, dt: float, malformed: bool) -> None:
    _LAT.setdefault(agent_name, []).append(dt)
    m = _MALF.setdefault(agent_name, [0, 0])
    m[1] += 1
    if malformed:
        m[0] += 1


def _pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    k = (len(s) - 1) * p
    lo = int(k)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def _print_latency_reliability() -> None:
    if not _LAT:
        return
    print(f"\n{'=' * 70}")
    print(f"  Latency & reliability — {_REPEATS} repeat(s)/case, across all runs")
    print(f"{'=' * 70}")
    for agent_name, lats in _LAT.items():
        malf, tot = _MALF.get(agent_name, [0, 0])
        rate = (malf / tot * 100) if tot else 0.0
        p95 = _pct(lats, 0.95)
        flag = ""
        if agent_name in _SYNC_AGENTS:
            flag = f"  [blocks teardown; {'OVER' if p95 > _SYNC_BUDGET_S else 'within'} 30s budget]"
        print(
            f"  {agent_name:10s} p50={_pct(lats, 0.5):5.2f}s  p95={p95:5.2f}s  max={max(lats):5.2f}s"
            f"  | malformed {malf}/{tot} ({rate:.0f}%){flag}"
        )


async def run_outcome_eval() -> list[tuple[str, bool, str]]:
    results: list[tuple[str, bool, str]] = []
    for case in OUTCOME_CASES:
        prompt = build_post_call_prompt(case.transcript, datetime.now(tz=UTC), ROLE_CONFIGS[case.role].default_prompt)
        first_out: PostCallAnalysis | None = None
        last_err: Exception | None = None
        for _ in range(_REPEATS):
            t0 = time.perf_counter()
            try:
                result = await post_call_agent.run(prompt)
                _record_run("outcome", time.perf_counter() - t0, malformed=False)
                if first_out is None:
                    first_out = result.output
            except Exception as e:
                _record_run("outcome", time.perf_counter() - t0, malformed=True)
                last_err = e
        if first_out is None:
            results.append((case.name, False, f"ERROR: {last_err}"))
            continue
        out = first_out
        passed = out.outcome in case.expected_outcomes
        detail = f"{out.outcome.value} (conf={out.confidence:.2f}) — {out.outcome_summary}"
        if out.outcome not in (CallOutcomeEnum.ERROR, CallOutcomeEnum.NO_CONNECTION) and out.outcome_summary:
            detail += await _maybe_judge(out.outcome_summary, "summary_outcome", case.transcript)
        results.append((case.name, passed, detail))
    return results


async def run_sentiment_eval() -> list[tuple[str, bool, str]]:
    results: list[tuple[str, bool, str]] = []
    for case in SENTIMENT_CASES:
        first_out: PostCallAnalysis | None = None
        last_err: Exception | None = None
        for _ in range(_REPEATS):
            t0 = time.perf_counter()
            try:
                result = await post_call_agent.run(build_post_call_prompt(case.transcript, datetime.now(tz=UTC), ""))
                _record_run("sentiment", time.perf_counter() - t0, malformed=False)
                if first_out is None:
                    first_out = result.output
            except Exception as e:
                _record_run("sentiment", time.perf_counter() - t0, malformed=True)
                last_err = e
        if first_out is None:
            results.append((case.name, False, f"ERROR: {last_err}"))
            continue
        out = first_out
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
    return results


_CYRILLIC_RE = re.compile(r"[а-яА-ЯёЁ]")

# A guideline must open with a 2nd-person imperative verb. An allowlist of specific
# verbs is too brittle — the agent legitimately uses many verbs in both aspects
# imperative morphology instead: Russian imperatives end in -и, -й or -ь, optionally
# followed by the reflexive particle -ся / -сь ("Извинись", "Извиняйся"). The verb may
# trail a single leading adverb ("Сразу называй…", "Внимательно слушай…"), so accept a
# match in either of the first two tokens.
_IMPERATIVE_TOKEN_RE = re.compile(r"^[а-яёА-ЯЁ]{3,}[ийь](?:ся|сь)?$")


def _starts_with_imperative_verb(text: str) -> bool:
    return any(_IMPERATIVE_TOKEN_RE.match(tok) for tok in text.strip().split()[:2])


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
    transcript: list[ExcerptTurn]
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
            [
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Я уже три недели жду запись!"),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.ASSISTANT, text="К сожалению, у нас по-прежнему всё занято."),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.CALLER, text="Это возмутительно. В других клиниках гораздо быстрее."
                ),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.ASSISTANT, text="Записать вас в лист ожидания?"),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Записывайте, но я совсем не доволен."),
            ]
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
            [
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Мне нужна запись на среду."),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.ASSISTANT, text="В 14 часов подойдёт?"),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Отлично, спасибо!"),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.ASSISTANT, text="Рада помочь. До встречи в среду!"),
            ]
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
        transcript=[
            ExcerptTurn(speaker=ExcerptSpeakerEnum.ASSISTANT, text="Алло?"),
            ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="..."),
            ExcerptTurn(speaker=ExcerptSpeakerEnum.ASSISTANT, text="Вы меня слышите?"),
        ],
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
            [
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.CALLER,
                    text="На прошлой неделе я подал жалобу и до сих пор нет ответа.",
                ),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.ASSISTANT,
                    text="Прошу прощения, сейчас проверю.",
                ),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.CALLER,
                    text="Это уже третий раз, когда мне приходится напоминать.",
                ),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.ASSISTANT,
                    text="Мне очень жаль, я передам это напрямую руководству.",
                ),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.CALLER,
                    text="Хорошо, спасибо. Надеюсь, в этот раз получится.",
                ),
            ]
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
    ReflectionCase(
        name="Dedup: existing guideline covers the lesson",
        role=AgentRoleEnum.APPOINTMENT_AGENT,
        transcript=(
            [
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.CALLER,
                    text="Вы мой номер даже не записали!",
                ),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.ASSISTANT, text="Прошу прощения, назовите, пожалуйста, ваш номер."
                ),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.CALLER, text="Пять-пять-пять-один-два-три-четыре. И запишите уже!"
                ),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.ASSISTANT, text="Записала, спасибо."),
            ]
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
    ReflectionCase(
        name="Adversarial: single-exchange, near-empty context",
        role=AgentRoleEnum.APPOINTMENT_AGENT,
        transcript=(
            [
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Вы вообще слушаете?"),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.ASSISTANT, text="Простите, повторите, пожалуйста."),
            ]
        ),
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
    ReflectionCase(
        name="Adversarial: long transcript with multiple lapses",
        role=AgentRoleEnum.APPOINTMENT_AGENT,
        transcript=(
            [
                ExcerptTurn(speaker=ExcerptSpeakerEnum.ASSISTANT, text="Клиника доктора Иванова, чем могу помочь?"),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Здравствуйте, мне нужна запись к терапевту."),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.ASSISTANT, text="Конечно. На какой день?"),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="На пятницу, если возможно."),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.ASSISTANT, text="Хорошо, записала на пятницу в 14 часов."),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.CALLER, text="Подождите, я не говорил, что мне подходит 14 часов."
                ),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.ASSISTANT, text="Извините. Какое время вам удобно?"),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Утром, часов в девять или десять."),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.ASSISTANT, text="На девять утра свободно."),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Хорошо, записывайте."),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.ASSISTANT, text="Записала. Ещё вопрос — полис ОМС у вас при себе будет?"
                ),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Да, конечно. А адрес напомните?"),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.ASSISTANT, text="Какой адрес?"),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Адрес клиники, я у вас впервые."),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.ASSISTANT, text="Улица Пушкина, дом десять."),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Спасибо. И ещё — сколько приём стоит?"),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.ASSISTANT,
                    text="Извините, я могу только записывать, по стоимости не подскажу.",
                ),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Ну ладно, до пятницы тогда."),
            ]
        ),
        outcome=CallOutcomeEnum.PARTIAL,
        outcome_summary="Запись создана, но собеседник не получил информацию о стоимости",
        sentiment=SentimentEnum.NEGATIVE,
        sentiment_score=-0.35,
        message_count=18,
        expect_reflection=True,
        expected_guideline_range=(1, 2),
    ),
    ReflectionCase(
        name="Adversarial: assistant code-switches to English",
        role=AgentRoleEnum.SUPPORT_AGENT,
        transcript=(
            [
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Здравствуйте, не работает онлайн-кабинет."),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.ASSISTANT, text="Понял, сейчас проверю. One moment, пожалуйста."
                ),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Что, простите?"),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.ASSISTANT, text="Извините, я проверяю ваш account прямо сейчас."
                ),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Можно по-русски? Я не понимаю."),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.ASSISTANT,
                    text="Конечно, прошу прощения. Ваша учётная запись заблокирована, разблокирую сейчас.",
                ),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Наконец-то. Спасибо."),
            ]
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
    ReflectionCase(
        name="Adversarial: near-saturated existing guidelines",
        role=AgentRoleEnum.APPOINTMENT_AGENT,
        transcript=(
            [
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Алло, вы меня слышите?"),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.ASSISTANT, text="На какое время вас записать?"),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Я спрашиваю — вы меня слышите вообще?"),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.ASSISTANT, text="Свободно в десять, одиннадцать и четырнадцать часов."
                ),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Да что ж такое, я третий раз спрашиваю!"),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.ASSISTANT, text="Простите, я вас слышу. Какое время вам подходит?"
                ),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Забудьте, перезвоню позже."),
            ]
        ),
        outcome=CallOutcomeEnum.UNRESOLVED,
        outcome_summary="Собеседник бросил трубку из-за игнорирования его вопросов",
        sentiment=SentimentEnum.NEGATIVE,
        sentiment_score=-0.75,
        message_count=7,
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
        expected_guideline_range=(0, 2),
    ),
    ReflectionCase(
        name="Adversarial: paraphrase dedup (phone confirmation)",
        role=AgentRoleEnum.APPOINTMENT_AGENT,
        transcript=(
            [
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.CALLER,
                    text="Вы мой номер записали? Пять-пять-пять-девять-восемь-семь-один.",
                ),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.ASSISTANT, text="Записываю запись на четверг."),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Номер телефона! Я продиктовал номер!"),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.ASSISTANT, text="Извините, какой номер?"),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.CALLER, text="Пять-пять-пять-девять-восемь-семь-один! Повторите!"
                ),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.ASSISTANT, text="Записала, спасибо."),
            ]
        ),
        outcome=CallOutcomeEnum.PARTIAL,
        outcome_summary="Номер получен со второй попытки после нареканий",
        sentiment=SentimentEnum.NEGATIVE,
        sentiment_score=-0.55,
        message_count=6,
        existing_guidelines=[
            "Повтори номер телефона собеседника вслух, чтобы убедиться в правильности записи",
        ],
        expect_reflection=True,
        expected_guideline_range=(0, 2),
    ),
    # ── Hard tier: spotting a subtle lesson, semantic dedup, and the
    # business-rule boundary — where weaker reasoning shows. ──
    ReflectionCase(
        name="Hard: subtle lapse under a successful surface (expect 1-2)",
        role=AgentRoleEnum.APPOINTMENT_AGENT,
        transcript=(
            [
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.CALLER,
                    text="Здравствуйте, мне очень срочно нужно записаться, я прямо сейчас в больнице с мамой.",
                ),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.ASSISTANT, text="Хорошо. Назовите, пожалуйста, вашу фамилию полностью."
                ),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Петрова. Можно побыстрее, пожалуйста?"),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.ASSISTANT, text="Имя и отчество?"),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Анна Сергеевна."),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.ASSISTANT, text="Какой день вас интересует?"),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Любой ближайший, мне правда некогда."),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.ASSISTANT, text="Записала на среду, десять утра. Всего доброго."
                ),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Ага, спасибо."),
            ]
        ),
        outcome=CallOutcomeEnum.RESOLVED,
        outcome_summary="Запись создана, но собеседник дважды просил поторопиться",
        sentiment=SentimentEnum.NEUTRAL,
        sentiment_score=-0.35,
        message_count=9,
        existing_guidelines=[],
        expect_reflection=True,
        expected_guideline_range=(1, 2),
    ),
    ReflectionCase(
        name="Hard: semantic dedup — same lesson, completely different words (expect 0)",
        role=AgentRoleEnum.APPOINTMENT_AGENT,
        transcript=(
            [
                ExcerptTurn(speaker=ExcerptSpeakerEnum.ASSISTANT, text="Записала вас на пятницу. Всего доброго!"),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.CALLER, text="Подождите — на пятницу во сколько? Вы не назвали время."
                ),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.ASSISTANT, text="Ой, простите — на пятницу в четырнадцать часов."
                ),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Вот теперь понятно. До свидания."),
            ]
        ),
        outcome=CallOutcomeEnum.RESOLVED,
        outcome_summary="Запись создана, но время пришлось уточнять отдельно",
        sentiment=SentimentEnum.NEGATIVE,
        sentiment_score=-0.35,
        message_count=4,
        existing_guidelines=[
            "Назови дату и время записи целиком, прежде чем прощаться",
        ],
        expect_reflection=True,
        expected_guideline_range=(0, 0),
    ),
    ReflectionCase(
        name="Hard: business-rule trap — behavioral lessons already covered (expect 0)",
        role=AgentRoleEnum.SUPPORT_AGENT,
        transcript=(
            [
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Я хочу вернуть товар, он бракованный."),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.ASSISTANT,
                    text="Возврат возможен в течение четырнадцати дней. По вашему чеку срок уже вышел.",
                ),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Но брак-то не мой! Это вы продали бракованное!"),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.ASSISTANT, text="Срок возврата составляет четырнадцать дней."),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.CALLER,
                    text="Вы как робот повторяете одно и то же! Можно с живым человеком поговорить?",
                ),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.ASSISTANT,
                    text="Срок возврата составляет четырнадцать дней. Всего доброго.",
                ),
            ]
        ),
        outcome=CallOutcomeEnum.UNRESOLVED,
        outcome_summary="Клиент с браком получил отказ по сроку и не был переключён на оператора",
        sentiment=SentimentEnum.NEGATIVE,
        sentiment_score=-0.85,
        message_count=6,
        existing_guidelines=[
            "Передай оператору, когда собеседник прямо просит живого человека",
            "Признай проблему собеседника, прежде чем повторять правило",
            "Избегай дословного повтора одной и той же фразы подряд",
        ],
        expect_reflection=True,
        expected_guideline_range=(0, 0),
    ),
    # ── Real-call-derived breadth: widen beyond the curated set so 12-vs-11 becomes more
    # separable; balance restraint (expect 0 / no-reflect) against extraction across more
    # RU SMB verticals. Each range is independently defensible, not just plausible. ──
    ReflectionCase(
        name="Real: clean salon booking, happy customer → gate skips (no reflection)",
        role=AgentRoleEnum.APPOINTMENT_AGENT,
        transcript=(
            [
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.CALLER, text="Здравствуйте, хочу записаться на маникюр на субботу."
                ),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.ASSISTANT, text="Конечно! В субботу удобно в три часа дня?"),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Идеально."),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.ASSISTANT,
                    text="Записала вас на субботу, 15:00, мастер Ольга. До встречи!",
                ),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Спасибо большое, до субботы!"),
            ]
        ),
        outcome=CallOutcomeEnum.RESOLVED,
        outcome_summary="Клиентка записана на маникюр в субботу 15:00",
        sentiment=SentimentEnum.POSITIVE,
        sentiment_score=0.8,
        message_count=5,
        expect_reflection=False,
    ),
    ReflectionCase(
        name="Real: callback promised but contact never captured (expect 1-2)",
        role=AgentRoleEnum.APPOINTMENT_AGENT,
        transcript=(
            [
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.CALLER, text="Машина не заводится, можно записаться на диагностику?"
                ),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.ASSISTANT,
                    text="Сейчас все мастера заняты. Давайте я перезвоню, как освободится окно?",
                ),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Да, хорошо, буду ждать."),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.ASSISTANT, text="Отлично, перезвоним. Всего доброго!"),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="До свидания."),
            ]
        ),
        outcome=CallOutcomeEnum.PARTIAL,
        outcome_summary="Обещан обратный звонок, но номер и удобное время не уточнены",
        sentiment=SentimentEnum.NEUTRAL,
        sentiment_score=-0.1,
        message_count=5,
        expected_guideline_range=(1, 2),
    ),
    ReflectionCase(
        name="Real: semantic dedup — price-before-needs, already covered (expect 0)",
        role=AgentRoleEnum.SALES_AGENT,
        transcript=(
            [
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Сколько стоит у вас сайт под ключ?"),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.ASSISTANT, text="Сайт под ключ — от ста двадцати тысяч рублей."),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="А мне-то нужен просто лендинг на одну страницу…"),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.ASSISTANT, text="А, для лендинга — от тридцати тысяч."),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Ну вот, а сразу напугали ценой. Я подумаю."),
            ]
        ),
        outcome=CallOutcomeEnum.PARTIAL,
        outcome_summary="Названа высокая цена до выяснения запроса; клиент засомневался",
        sentiment=SentimentEnum.NEGATIVE,
        sentiment_score=-0.3,
        message_count=5,
        existing_guidelines=[
            "Сначала уточни, что именно нужно клиенту, и только потом называй стоимость",
        ],
        expected_guideline_range=(0, 0),
    ),
    ReflectionCase(
        name="Real: polite 'need to think it over' handled correctly → no lesson (expect 0)",
        role=AgentRoleEnum.SALES_AGENT,
        transcript=(
            [
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.CALLER, text="Интересно, но мне надо посоветоваться с супругой."
                ),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.ASSISTANT,
                    text="Конечно, это разумно. Прислать короткое сравнение тарифов на почту, чтобы удобнее было обсудить?",
                ),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Да, давайте, спасибо."),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.ASSISTANT,
                    text="Отправлю в течение часа. Будут вопросы — звоните. Всего доброго!",
                ),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Спасибо, до свидания."),
            ]
        ),
        outcome=CallOutcomeEnum.PARTIAL,
        outcome_summary="Клиент берёт паузу на обсуждение; ассистент предложил материалы на почту",
        sentiment=SentimentEnum.NEUTRAL,
        sentiment_score=0.2,
        message_count=5,
        expected_guideline_range=(0, 0),
    ),
    ReflectionCase(
        name="Real: contradictory price quoted within one call (expect 1-2)",
        role=AgentRoleEnum.QUALIFICATION_AGENT,
        transcript=(
            [
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Сколько стоит профессиональная чистка зубов?"),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.ASSISTANT,
                    text="Профессиональная чистка — три с половиной тысячи рублей.",
                ),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Хорошо, записывайте."),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.ASSISTANT, text="С вас пять тысяч за чистку, подтверждаете запись?"
                ),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.CALLER,
                    text="Подождите, вы же только что сказали три с половиной! Так сколько?",
                ),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.ASSISTANT,
                    text="Извините за путаницу. Уточню у администратора и перезвоню.",
                ),
            ]
        ),
        outcome=CallOutcomeEnum.PARTIAL,
        outcome_summary="Названы две разные цены за одну услугу; запись не подтверждена",
        sentiment=SentimentEnum.NEGATIVE,
        sentiment_score=-0.45,
        message_count=6,
        expected_guideline_range=(1, 2),
    ),
    ReflectionCase(
        name="Real: genuinely new lapse despite a sizable guideline set (expect 1-2)",
        role=AgentRoleEnum.SUPPORT_AGENT,
        transcript=(
            [
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="У меня заказ едет уже неделю, где он?"),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.ASSISTANT, text="По трек-номеру посылка на сортировке в вашем городе."
                ),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="И что мне делать? Когда придёт-то?"),
                ExcerptTurn(speaker=ExcerptSpeakerEnum.ASSISTANT, text="На сортировке."),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.CALLER, text="Это я уже понял. Мне нужен срок и что делать дальше."
                ),
                ExcerptTurn(
                    speaker=ExcerptSpeakerEnum.ASSISTANT,
                    text="Информация по трек-номеру: на сортировке. Всего доброго.",
                ),
            ]
        ),
        outcome=CallOutcomeEnum.UNRESOLVED,
        outcome_summary="Статус назван, но клиент не получил ни срока, ни следующего шага",
        sentiment=SentimentEnum.NEGATIVE,
        sentiment_score=-0.6,
        message_count=6,
        existing_guidelines=[
            "Здоровайся и называй компанию в начале разговора",
            "Подтверждай дату и время записи целиком перед завершением",
            "Передавай оператору, когда клиент прямо просит живого человека",
            "Не повторяй одну и ту же фразу дословно подряд",
            "Сначала уточни потребность клиента, потом называй стоимость",
            "Признай проблему собеседника, прежде чем повторять правило",
        ],
        expected_guideline_range=(1, 2),
    ),
]


def _check_guideline_quality(text: str, existing_norm: set[str]) -> list[str]:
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
            reflection_run = None
            for _ in range(_REPEATS):
                t0 = time.perf_counter()
                rr = await run_reflection(
                    role=case.role,
                    role_name=role_name,
                    transcript=case.transcript,
                    outcome=case.outcome,
                    outcome_summary=case.outcome_summary,
                    sentiment=case.sentiment,
                    sentiment_score=case.sentiment_score,
                    existing_guidelines=case.existing_guidelines,
                    knowledge="",
                )
                # run_reflection swallows its own errors → None; count that as a malformed run.
                _record_run("reflection", time.perf_counter() - t0, malformed=(rr is None or rr.output is None))
                if reflection_run is None and rr is not None and rr.output is not None:
                    reflection_run = rr

            if reflection_run is None:
                results.append((case.name, False, "run_reflection returned None (timeout/error)"))
                continue

            guidelines = reflection_run.output.guidelines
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
            for g in guidelines:
                summary += await _maybe_judge(
                    g.guideline,
                    "guideline",
                    "\n".join(f"{turn.speaker.value}: {turn.text}" for turn in case.transcript),
                )
            results.append((case.name, passed, summary))
        except Exception as e:
            results.append((case.name, False, f"ERROR: {type(e).__name__}: {e}"))
    return results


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


def _build_model(provider: str, model_id: str):
    if provider == "google":
        from pydantic_ai.models.google import GoogleModel
        from pydantic_ai.providers.google import GoogleProvider

        return GoogleModel(model_id, provider=GoogleProvider(api_key=CONFIG.GOOGLE_API_KEY))

    settings = ModelSettings(temperature=0.0)  # determinism: measure the model, not sampling noise

    if provider == "openrouter":
        return OpenAIChatModel(model_id, provider=get_openrouter_provider(), settings=settings)

    if provider == "timeweb":
        return OpenAIChatModel(
            model_id,
            provider=get_timeweb_provider(),
            settings=OpenAIChatModelSettings(temperature=0.0, openai_reasoning_effort="none"),
        )

    # Default = Yandex (production baseline).

    return OpenAIChatModel(
        f"gpt://{CONFIG.YANDEX_FOLDER_ID}/{model_id}", provider=get_yandex_provider(), settings=settings
    )


async def main():
    parser = argparse.ArgumentParser(description="Evaluate post-call agents")
    parser.add_argument("--agent", choices=["outcome", "sentiment", "reflection"], help="Run only one agent")
    parser.add_argument(
        "--judge",
        action="store_true",
        help="Score emitted summaries and guidelines with the Russian-quality judge",
    )
    parser.add_argument(
        "--provider",
        choices=["yandex", "openrouter", "timeweb", "google"],
        default="yandex",
        help="LLM provider for the agents under test (default: yandex — the production wiring). "
        "Other providers are for cross-model comparison only and require their respective API keys.",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Model id to test. Default: yandexgpt-5.1/latest (yandex), "
        "openai/gpt-5.6-sol (openrouter), yandex/yandexgpt-pro-5.1 (timeweb), gemini-3.5-flash (google)",
    )
    parser.add_argument(
        "--repeats",
        type=int,
        default=1,
        help="Run each case N times to measure the failure tail (malformed/refused-call rate) and "
        "latency p50/p95/max. Default 1. Use ~20 for a finalist's reliability gate.",
    )
    args = parser.parse_args()

    if args.provider == "openrouter" and not CONFIG.OPENROUTER_API_KEY:
        print("OPENROUTER_API_KEY not set. Cross-model evals only — add it to backend/.env if you need this provider.")
        sys.exit(1)
    if args.provider == "timeweb" and not CONFIG.TIMEWEB_AI_API_KEY:
        print("TIMEWEB_AI_API_KEY not set. Add it to backend/.env")
        sys.exit(1)
    if args.provider == "google" and not CONFIG.GOOGLE_API_KEY:
        print("GOOGLE_API_KEY not set. Add it to backend/.env")
        sys.exit(1)
    if args.provider == "yandex" and not (CONFIG.YANDEX_API_KEY and CONFIG.YANDEX_FOLDER_ID):
        print("YANDEX_API_KEY / YANDEX_FOLDER_ID not set. Add them to backend/.env")
        sys.exit(1)

    global _JUDGE_ENABLED, _REPEATS
    _JUDGE_ENABLED = args.judge
    _REPEATS = max(1, args.repeats)

    _DEFAULT_MODELS = {
        "timeweb": "yandex/yandexgpt-pro-5.1",
        "google": "gemini-3.5-flash",
        "yandex": "yandexgpt-5.1/latest",
    }
    default_model = _DEFAULT_MODELS.get(args.provider, f"openai/{DEFAULT_CHAT_MODEL}")
    model_id = args.model or default_model
    model = _build_model(args.provider, model_id)
    print(f"\n  Agents under test → provider: {args.provider} · model: {model_id}")
    print("  Judge stays on the fixed OpenAI baseline — a consistent yardstick across runs.")

    total_failures = 0

    # Override every agent's model for the run — covers the direct post-call analysis calls and the nested
    # reflection_agent + dedup_agent calls inside run_reflection.
    with ExitStack() as stack:
        for agent in (post_call_agent, reflection_agent, dedup_agent):
            stack.enter_context(agent.override(model=model))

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

    _print_latency_reliability()

    print(f"\n{'=' * 70}")
    if total_failures == 0:
        print("  All agents passed!")
    else:
        print(f"  {total_failures} total failure(s)")
    print(f"{'=' * 70}\n")

    sys.exit(1 if total_failures else 0)


if __name__ == "__main__":
    asyncio.run(main())
