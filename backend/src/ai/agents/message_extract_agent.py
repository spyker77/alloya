from pydantic import BaseModel, Field
from pydantic_ai import Agent

from src.ai.agents.prompt_guards import TRANSCRIPT_INJECTION_GUARD
from src.infrastructure.yandex import build_default_agent_model


class CapturedMessage(BaseModel):
    should_capture: bool = Field(description="Действительно ли собеседник оставил сообщение/заявку для компании.")
    summary: str | None = Field(
        default=None,
        description="Кратко и по делу суть сообщения/заявки собеседника для сотрудников; null если сообщения нет.",
    )
    caller_name: str | None = Field(default=None, description="Имя собеседника, если он его назвал; иначе null.")


INSTRUCTIONS = """\
Из расшифровки телефонного разговора извлеки сообщение, которое собеседник просит передать компании (заявку,
вопрос или просьбу, которую ассистент не может выполнить сам).

- should_capture — true, только если собеседник действительно оставил сообщение/заявку для сотрудников; иначе false.
- summary — кратко и по делу перескажи суть для сотрудников (что нужно собеседнику). Только то, что он сказал;
  ничего не выдумывай. Если сообщения нет — null.
- caller_name — имя собеседника, если прозвучало; иначе null.
"""
INSTRUCTIONS = f"{INSTRUCTIONS}\n\n{TRANSCRIPT_INJECTION_GUARD}"


message_extract_agent = Agent(
    build_default_agent_model(),
    output_type=CapturedMessage,
    instructions=INSTRUCTIONS,
    defer_model_check=True,
)
