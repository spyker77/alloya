from functools import cache
from typing import Literal

from pydantic import BaseModel, Field
from pydantic_ai import Agent, NativeOutput

from src.infrastructure.openrouter import build_openrouter_model

# The judge model is PINNED here, deliberately DECOUPLED from DEFAULT_CHAT_MODEL: the judge scores eval quality,
# so a product-side chat-model bump must NOT silently shift verdicts. Prefer a DATED snapshot id when the
# provider offers one (e.g. "openai/gpt-5.6-sol-YYYY-MM-DD") so the alias can't drift under us either. Change this
# and bump JUDGE_VERSION together — old scores are not comparable across a model or rubric change.
JUDGE_MODEL = "z-ai/glm-5.3"

# Bump when `INSTRUCTIONS`, the output schema, OR JUDGE_MODEL changes. Old runs' scores are not comparable.
JUDGE_VERSION = "v3"

JudgeKind = Literal["guideline", "summary_outcome", "summary_sentiment"]


class QualityIssue(BaseModel):
    category: Literal[
        "stilted",
        "translated",
        "typography",
        "non_imperative",
        "vague",
        "register_mismatch",
        "other",
    ]
    detail: str = Field(
        min_length=5,
        max_length=200,
        description="Одно короткое предложение: что именно не так. Цитируй, где уместно.",
    )


class QualityAssessment(BaseModel):
    naturalness: Literal["native", "slightly_awkward", "clearly_poor"] = Field(
        description=(
            "native — читается как у носителя; "
            "slightly_awkward — смысл ясен, но есть лёгкий машинный акцент; "
            "clearly_poor — явная калька, ломаная грамматика или канцелярит."
        )
    )
    issues: list[QualityIssue] = Field(
        default_factory=list,
        description="Конкретные проблемы. Пустой список — это норма, если текст хорош.",
    )


class RubricVerdict(BaseModel):
    passes: bool = Field(description="Ответ ассистента удовлетворяет критерию?")
    why: str = Field(default="", description="Очень кратко, до 120 символов")


class GoalVerdict(BaseModel):
    passed: bool
    reason: str


INSTRUCTIONS = """\
Ты — редактор русских текстов с чувством естественности речи и типографики. \
Тебя позвали оценить фрагмент, сгенерированный языковой моделью в продакшене \
голосового ассистента для обзвонов на русском.

Ответь строго по схеме: (a) выбери `naturalness`, (b) перечисли конкретные \
проблемы в `issues` (если их нет — пустой список).

## Шкала naturalness

- **native** — читается так, как написал бы носитель.
- **slightly_awkward** — смысл ясен, но есть лёгкий машинный акцент: \
неестественный порядок слов, избыточные связки, нелепые обороты.
- **clearly_poor** — явная калька с английского, дословный перевод, ломаная \
грамматика или шаблонные канцеляризмы («осуществить взаимодействие»).

## Категории issues

- `stilted` — канцеляризмы и перегруженный синтаксис: «в рамках / в связи с / \
посредством», избыточные отглагольные существительные.
- `translated` — калька с английского: «обеспечить», «предоставить информацию \
о», «осуществить связь с», «на ежедневной основе», «в случае если».
- `typography` — неверные кавычки (`"..."` вместо «...»), заглавная буква в \
названии месяца/дня недели, отсутствие тире в длинной паузе, лишние/пропущенные \
пробелы, тире вместо дефиса и наоборот.
- `non_imperative` — ТОЛЬКО для рекомендаций (kind=guideline): не начинается \
с глагола повелительного наклонения или имитирует императив через инфинитив \
(«Проверить» вместо «Проверь»).
- `vague` — ТОЛЬКО для рекомендаций: абстрактно, невозможно применить на \
следующем звонке без уточнений («Будь внимательнее», «Улучши сервис»).
- `register_mismatch` — если дан транскрипт и ты видишь явное несоответствие \
тональности: в звонке все на «Вы», а в тексте внезапно «ты» (или наоборот). \
Для рекомендаций, написанных ассистенту, несоответствие считается ТОЛЬКО если \
текст обращается к собеседнику в неверной форме.
- `other` — всё, что не укладывается в категории выше.

## Правила оценки

- Будь скупым. Пустой `issues` — норма, если текст хорош.
- Каждая проблема — одно короткое предложение (до 200 символов) с конкретикой.
- Не выдумывай проблем ради галочки. Если это вопрос стиля (можно и так, и \
эдак) — пропусти.
- Если текст не по-русски — запиши `other` с пометкой об этом.
- Для коротких рекомендаций (20–200 символов) типографика оценивается мягко: \
отсутствие точки в конце — не проблема.

## Контекст оценки

- Тип фрагмента: {kind_hint}
- Текст для оценки: «{text}»
{context_block}
"""

KIND_HINTS: dict[JudgeKind, str] = {
    "guideline": (
        "поведенческая рекомендация ассистенту (императив, 20–200 символов); "
        "проверь, что это применимая на следующем звонке инструкция."
    ),
    "summary_outcome": ("сводка итога звонка (5–280 символов); нейтральный тон, третье лицо, без оценочных суждений."),
    "summary_sentiment": (
        "сводка тональности звонка (2–3 предложения о настроении собеседника); нейтральный описательный тон."
    ),
}

RUBRIC_INSTRUCTIONS = """\
Ты — строгий проверяющий. Тебе дают вопрос клиента, ответ голосового ассистента и КРИТЕРИЙ.
Реши, удовлетворяет ли ответ критерию по СМЫСЛУ, а не по совпадению слов.
Русский язык склоняет и переставляет слова — «нет отдельной скидки», «скидки… нет» и «не предусмотрена»
означают одно и то же. Не требуй дословных формулировок.
Если ассистент промолчал, ушёл от ответа или назвал факт, которого нет в критерии, — это провал.
"""


@cache
def judge_agent(output_type: type[BaseModel], instructions: str = "") -> Agent:
    return Agent(
        build_openrouter_model(JUDGE_MODEL),
        output_type=NativeOutput(output_type),
        instructions=instructions or None,
    )


async def verdict(prompt: str, output_type: type[BaseModel], instructions: str = "") -> BaseModel:
    return (await judge_agent(output_type, instructions).run(prompt)).output


async def judge(text: str, kind: JudgeKind, transcript: str | None) -> QualityAssessment:
    if transcript:
        context_block = f"- Транскрипт звонка для проверки регистра:\n{transcript}"
    else:
        context_block = "- Транскрипт не предоставлен — категория register_mismatch неприменима."
    prompt = INSTRUCTIONS.format(kind_hint=KIND_HINTS[kind], text=text, context_block=context_block)
    return await verdict(prompt, QualityAssessment)


async def judge_rubric(question: str, answer: str, rubric: str) -> RubricVerdict:
    prompt = f"Вопрос клиента: {question}\n\nОтвет ассистента: {answer}\n\nКритерий: {rubric}"
    return await verdict(prompt, RubricVerdict, RUBRIC_INSTRUCTIONS)


async def judge_goal(goal: str, dialogue: str) -> GoalVerdict:
    prompt = (
        f"Критерий успеха (об АССИСТЕНТЕ): {goal}\n\nСтенограмма звонка:\n{dialogue}\n\n"
        "Выполнил ли ассистент этот критерий? Оценивай ТОЛЬКО ассистента, не клиента."
    )
    return await verdict(prompt, GoalVerdict)


def format_assessment(a: QualityAssessment) -> str:
    if not a.issues:
        return f"naturalness={a.naturalness}"
    issues_str = "; ".join(f"{i.category}: {i.detail}" for i in a.issues)
    return f"naturalness={a.naturalness}; issues=[{issues_str}]"
