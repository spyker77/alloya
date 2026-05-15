from dataclasses import dataclass

from pydantic import BaseModel, Field
from pydantic_ai import Agent, RunContext
from pydantic_ai.models.openai import OpenAIChatModel

from src.ai.models import DEFAULT_CHAT_MODEL
from src.infrastructure.openrouter import get_openrouter_provider


class DedupVerdict(BaseModel):
    duplicate_of: int | None = Field(
        default=None,
        description=(
            "Номер рекомендации из списка (нумерация с 1), которую кандидат дублирует по СМЫСЛУ. "
            "None — если кандидат описывает поведение, которого в списке нет."
        ),
    )
    reasoning: str = Field(
        min_length=10,
        max_length=300,
        description="Короткое объяснение: какое действие совпало или почему кандидат несёт новое поведение.",
    )


@dataclass(frozen=True)
class DedupDeps:
    existing_guidelines: list[str]


INSTRUCTIONS = """\
Твоя единственная задача — решить, дублирует ли РЕКОМЕНДАЦИЯ-КАНДИДАТ по смыслу \
хотя бы одну рекомендацию из уже усвоенного списка ниже.

## Уже усвоенный список

{existing_block}

## Как решать

Главный критерий — СОВПАДАЕТ ЛИ ДЕЙСТВИЕ, а не совпадают ли слова. Спроси себя: \
если ассистент уже соблюдает рекомендации из списка, заставит ли кандидат его \
делать на следующем звонке что-то новое? Если нет — это дубль.

Дубль (верни номер совпавшей рекомендации):
- Почти дословное совпадение, отличается лишь вид глагола или пара слов.
- Перефразировка другими словами при том же смысле.
- Те же действие и смысл при ПОЛНОМ отсутствии общих слов: «Назови слот до \
прощания» ↔ «Проговаривай детали встречи в конце разговора».

Не дубль (верни None):
- Тот же глагол, но другой объект: «Подтверди номер телефона» ↔ «Подтверди адрес».
- Кандидат добавляет поведение, которого в списке нет ни в каком виде.

В пограничном случае склоняйся к дублю — лишняя почти-копия засоряет промпт \
ассистента. Но действительно новое поведение не отбрасывай.

Верни duplicate_of (номер из списка с 1 или None) и короткое reasoning.
"""


dedup_agent = Agent(
    OpenAIChatModel(f"openai/{DEFAULT_CHAT_MODEL}", provider=get_openrouter_provider()),
    deps_type=DedupDeps,
    output_type=DedupVerdict,
    defer_model_check=True,
)


@dedup_agent.instructions
def build_instructions(ctx: RunContext[DedupDeps]) -> str:
    existing_block = "\n".join(f"{i + 1}. {g}" for i, g in enumerate(ctx.deps.existing_guidelines))
    return INSTRUCTIONS.format(existing_block=existing_block)
