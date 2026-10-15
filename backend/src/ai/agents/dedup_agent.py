from dataclasses import dataclass

from pydantic import BaseModel, Field
from pydantic_ai import Agent, RunContext

from src.ai.models import DEDUP_MODEL
from src.infrastructure.yandex import build_yandex_agent_model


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
Сравни рекомендацию-кандидат с уже усвоенным списком.
Дубль — только одинаковое предписание: совпадают действие, его объект, область применения и условия, \
отрицание и обязательный порядок действий. Перефразирование с тем же поведением — дубль даже без общих слов. \
Общая тема или глагол не делают разные предписания дублями. Изменение объекта, условия, отрицания или порядка — \
не дубль; противоречие тоже не дубль. Не исправляй кандидата и не оценивай его полезность. \
Если смысловая эквивалентность не установлена, не отбрасывай кандидата.

Уже усвоенный список:
{existing_block}

Верни duplicate_of: номер эквивалентной рекомендации (с 1) либо JSON null, если дубля нет. \
null — значение JSON, не строка и не None. В reasoning кратко объясни совпадение или различие поведения."""


dedup_agent = Agent(
    build_yandex_agent_model(DEDUP_MODEL),
    deps_type=DedupDeps,
    output_type=DedupVerdict,
    defer_model_check=True,
)


@dedup_agent.instructions
def build_instructions(ctx: RunContext[DedupDeps]) -> str:
    existing_block = "\n".join(f"{i + 1}. {g}" for i, g in enumerate(ctx.deps.existing_guidelines))
    return INSTRUCTIONS.format(existing_block=existing_block)
