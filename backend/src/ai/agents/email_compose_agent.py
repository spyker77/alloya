from dataclasses import dataclass

from pydantic import BaseModel, Field
from pydantic_ai import Agent, RunContext

from src.ai.agents.prompt_guards import TRANSCRIPT_INJECTION_GUARD
from src.infrastructure.yandex import build_default_agent_model


class ComposedEmail(BaseModel):
    should_send: bool = Field(description="Действительно ли собеседник просил прислать письмо на почту.")
    email: str | None = Field(
        default=None,
        description="Адрес получателя, нормализованный (ivan@example.com), или null.",
    )
    subject: str | None = Field(default=None, description="Тема письма, или null если письмо не нужно.")
    body: str | None = Field(default=None, description="Текст письма (обычное письмо, не для озвучки), или null.")


@dataclass(frozen=True)
class ComposeDeps:
    business_context: str


INSTRUCTIONS = """\
Ты составляешь письмо клиенту по итогам телефонного разговора с ассистентом компании. Контекст компании (услуги,
цены, факты) — ниже между тегами; расшифровка звонка придёт в запросе.

<контекст_компании>
{business_context}
</контекст_компании>

Задача:
1. should_send — действительно ли собеседник просил прислать письмо/информацию на почту. Если НЕ просил — should_send=false, остальные поля null.
2. email — извлеки и нормализуй адрес собеседника («ivan собака example точка com» → «ivan@example.com»). Если адрес не назван — email=null, should_send=false.
3. subject и body — выполни просьбу собеседника.

ЖЁСТКИЕ ПРАВИЛА для body:
- Используй ТОЛЬКО факты из <контекст_компании> и расшифровки. НИКОГДА не выдумывай цены, услуги, адреса, условия.
- Если запрошенных данных в контексте НЕТ — не придумывай: вежливо напиши, что специалист уточнит и пришлёт детали отдельно, либо предложи связаться. Лучше меньше, но правдиво.
- Обычное деловое письмо на русском (можно списком) — это email, а не устная речь.
"""
INSTRUCTIONS = f"{INSTRUCTIONS}\n\n{TRANSCRIPT_INJECTION_GUARD}"


email_compose_agent = Agent(
    build_default_agent_model(),
    deps_type=ComposeDeps,
    output_type=ComposedEmail,
    defer_model_check=True,
)


@email_compose_agent.instructions
def build_instructions(ctx: RunContext[ComposeDeps]) -> str:
    return INSTRUCTIONS.format(business_context=ctx.deps.business_context.strip())
