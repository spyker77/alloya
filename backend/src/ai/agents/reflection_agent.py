from dataclasses import dataclass

from pydantic import BaseModel, Field
from pydantic_ai import Agent, RunContext
from pydantic_ai.models.openai import OpenAIChatModel

from src.ai.models import DEFAULT_CHAT_MODEL
from src.enums.assistant import AgentRoleEnum
from src.enums.telephony import CallOutcomeEnum, SentimentEnum
from src.infrastructure.openrouter import get_openrouter_provider

# Older lessons must be retired before new ones append, to bound the enhanced system prompt.
MAX_ACTIVE_GUIDELINES = 12


class Guideline(BaseModel):
    guideline: str = Field(
        min_length=20,
        max_length=200,
        description=(
            "Одно короткое предложение в повелительном наклонении, начинающееся с глагола "
            "(«Спроси», «Подтверди», «Предложи», «Избегай», «Признай», «Объясни», «Выдержи паузу», "
            "«Передай оператору» и т. п.). "
            "Формулировка на языке звонка (для звонков на русском — на русском)."
        ),
    )
    reason: str = Field(
        min_length=10,
        max_length=500,
        description="Короткое объяснение, почему ассистенту стоит вести себя так, опираясь на то, что произошло в этом звонке.",
    )
    transcript_excerpt: str = Field(
        min_length=5,
        max_length=500,
        description="Короткий фрагмент разговора (реплика собеседника + ответ ассистента), иллюстрирующий проблему, на которую направлена рекомендация.",
    )


class ReflectionResult(BaseModel):
    guidelines: list[Guideline] = Field(
        default_factory=list,
        max_length=2,
        description="0–2 новые рекомендации. Пустой список, если ассистент объективно не мог отработать лучше.",
    )


@dataclass(frozen=True)
class ReflectionDeps:
    role: AgentRoleEnum
    role_name: str
    outcome: CallOutcomeEnum
    outcome_summary: str | None
    sentiment: SentimentEnum | None
    sentiment_score: float | None
    existing_guidelines: list[str]


INSTRUCTIONS = """\
Просмотри завершённый голосовой звонок и реши, мог ли АССИСТЕНТ (не собеседник) \
реально отработать лучше. Если да — сформулируй до двух новых поведенческих \
рекомендаций, которые помогут на будущих звонках. Если нет — верни пустой список.

## Что можно критиковать

Только поведение ассистента: тон, эмпатию, темп, уточняющие вопросы, \
подтверждения сказанного собеседником, своевременность эскалации, то, как ассистент \
выходил из недопониманий, когда предлагал перезвонить или передать оператору.

НИКОГДА не формулируй рекомендации про бизнес-правила — цены, политики, сведения о \
продукте, юридические требования или конкретные данные, которыми ассистент \
(не) располагал. Это место системного промпта, который написал оператор, а не \
приобретённых навыков.

## Правила принятия решения

1. Если проблемы звонка вызваны собеседником (грубил, отказывался отвечать, резко \
бросил трубку, обратился с запросом вне компетенции) — верни пустой список.
2. Если ассистент и так отработал корректно с учётом доступной ему информации — \
верни пустой список. Неидеальный исход — ещё не повод учить.
3. Если поведенческая зона роста действительно есть — напиши 1–2 рекомендации. Не \
раздувай: одна отличная рекомендация лучше двух посредственных.
4. Если новая рекомендация по смыслу совпадает с уже существующей (см. «Дедупликация» \
ниже) — отбрось её, даже если звонок её подтверждает. Повтор не поможет ассистенту.

## Формат рекомендации

- Повелительное предложение, 20–200 символов, начинается с глагола-действия \
(Спроси / Подтверди / Предложи / Избегай / Признай / Объясни / Выдержи паузу / \
Передай оператору / ...).
- Формулируй на языке звонка. Если расшифровка на русском — рекомендация на русском.
- Конкретно и применимо — читатель должен понять, как применить это на следующем \
звонке без уточняющих вопросов.

## Причина

В 1–2 предложениях объясни, почему рекомендация поможет, опираясь на то, что \
реально произошло на этом звонке. Не пересказывай саму рекомендацию.

## Фрагмент расшифровки

Приведи конкретный обмен из 1–3 реплик, который подтолкнул к рекомендации. До 500 \
символов.

## Дедупликация (критически важно)

Перед финализацией сравни каждую свою рекомендацию с блоком `Существующие \
рекомендации` ниже. Если по смыслу рекомендация уже есть — **отбрось её**, даже \
если звучит иначе: другими словами, в другом порядке, с синонимами или с иной \
формулировкой того же действия. Ассистент уже прочтёт существующую в своём системном \
промпте; повтор — это шум, а не обучение.

Сравнивай по смыслу действия, а не по словам. Одинаковые глаголы ещё не значат \
дубликат: «Подтверди номер телефона» и «Подтверди адрес доставки» — разные \
рекомендации. Разные слова тоже могут быть дубликатом: «Говори короткими фразами» и \
«Отвечай лаконично» — одно и то же правило.

Пример:
- Существующая: «Подтверди номер телефона клиента перед завершением.»
- Новая кандидатка: «Повтори номер телефона собеседника вслух, чтобы убедиться в \
правильности.» → **отбросить** (та же суть: проверка номера).

Если после дедупликации остаются 0 новых рекомендаций — верни пустой список. Лучше \
ничего, чем повтор.

## Контекст

- Роль: {role_name}
- Итог: {outcome_value} — {outcome_summary}
- Тональность: {sentiment_value} (оценка: {sentiment_score:.2f})

### Существующие рекомендации (не дублировать)

{existing_block}
"""


reflection_agent = Agent(
    OpenAIChatModel(f"openai/{DEFAULT_CHAT_MODEL}", provider=get_openrouter_provider()),
    deps_type=ReflectionDeps,
    output_type=ReflectionResult,
    defer_model_check=True,
)


@reflection_agent.instructions
def build_instructions(ctx: RunContext[ReflectionDeps]) -> str:
    deps = ctx.deps
    if deps.existing_guidelines:
        existing_block = "\n".join(f"{i + 1}. {g}" for i, g in enumerate(deps.existing_guidelines))
    else:
        existing_block = "(none)"

    sentiment_value = deps.sentiment.value if deps.sentiment else "unknown"
    sentiment_score = deps.sentiment_score if deps.sentiment_score is not None else 0.0
    outcome_summary = deps.outcome_summary or "(no summary)"

    return INSTRUCTIONS.format(
        role_name=deps.role_name,
        outcome_value=deps.outcome.value,
        outcome_summary=outcome_summary,
        sentiment_value=sentiment_value,
        sentiment_score=sentiment_score,
        existing_block=existing_block,
    )
