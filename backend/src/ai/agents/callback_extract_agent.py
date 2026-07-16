from dataclasses import dataclass
from datetime import datetime

from pydantic import BaseModel, Field
from pydantic_ai import Agent, RunContext

from src.ai.agents.prompt_guards import TRANSCRIPT_INJECTION_GUARD
from src.infrastructure.yandex import build_default_agent_model


class ExtractedCallback(BaseModel):
    datetime_iso: str | None = Field(
        default=None,
        description="Дата и время обратного звонка в ISO 8601 (ГГГГ-ММ-ДДTчч:мм:сс), в будущем; null если не названо/неясно/в прошлом.",
    )
    notes: str | None = Field(
        default=None,
        description="Короткая причина/контекст звонка, если прозвучала; иначе null.",
    )


@dataclass(frozen=True)
class CallbackDeps:
    current_time: datetime


INSTRUCTIONS = """\
Из расшифровки телефонного разговора извлеки, на какую дату и время собеседник просит перезвонить.
Текущий момент (местное время собеседника): {current_time}. Считай относительные даты от него; абсолютные дату и время («в 15:00») понимай как МЕСТНЫЕ и выводи как есть, без перевода в другой часовой пояс.

- datetime_iso — абсолютные дата и время в формате ISO 8601 (ГГГГ-ММ-ДДTчч:мм:сс), ОБЯЗАТЕЛЬНО в будущем относительно
  текущего момента. Если время не названо, названо неоднозначно или уже в прошлом — верни null.
- notes — короткая причина звонка, если прозвучала; иначе null.
Бери только то, что собеседник действительно сказал; ничего не выдумывай.
"""
INSTRUCTIONS = f"{INSTRUCTIONS}\n\n{TRANSCRIPT_INJECTION_GUARD}"


callback_extract_agent = Agent(
    build_default_agent_model(),
    deps_type=CallbackDeps,
    output_type=ExtractedCallback,
    defer_model_check=True,
)


@callback_extract_agent.instructions
def build_instructions(ctx: RunContext[CallbackDeps]) -> str:
    return INSTRUCTIONS.format(current_time=ctx.deps.current_time.strftime("%Y-%m-%d %H:%M:%S"))
