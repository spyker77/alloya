import asyncio
import logging

from pydantic import BaseModel, Field
from pydantic_ai import Agent

from src.ai.agents.prompt_guards import TRANSCRIPT_INJECTION_GUARD
from src.infrastructure.yandex import build_default_agent_model

logger = logging.getLogger(__name__)

SPECIALTY_TIMEOUT = 30.0
SPECIALTY_CHARS = 300


class DerivedSpecialty(BaseModel):
    specialty: str = Field(description="Зона ответственности ассистента одной фразой, до 25 слов")


INSTRUCTIONS = """\
Из системного промпта ассистента извлеки его ЗОНУ ОТВЕТСТВЕННОСТИ — с какими запросами клиента он работает.
Ответь одной короткой фразой (до 25 слов), по-русски, без вводных.

Бери ТОЛЬКО тему: услуги, задачи, вопросы, которыми он занимается («запись на приём и перенос визитов»,
«счета, оплата и возвраты», «технические проблемы и ошибки входа»).
НЕ включай манеру общения: вежливость, обращение на «вы», темп речи, запреты спорить, длину ответов.
Если тема не названа явно — опиши её по смыслу промпта. Никогда не выдумывай услуги, которых там нет.
"""
INSTRUCTIONS = f"{INSTRUCTIONS}\n\n{TRANSCRIPT_INJECTION_GUARD}"

specialty_agent = Agent(
    build_default_agent_model(),
    output_type=DerivedSpecialty,
    instructions=INSTRUCTIONS,
    defer_model_check=True,
)


async def derive_specialty(system_prompt: str | None) -> str | None:
    """One call per assistant SAVE, never per call. The router reads this line for every teammate on every
    call, so it is bounded; a prompt that opens with tone boilerplate has no zone in its first sentences,
    which is why this is derived rather than sliced off the front."""
    if not system_prompt or not system_prompt.strip():
        return None
    try:
        async with asyncio.timeout(SPECIALTY_TIMEOUT):
            result = await specialty_agent.run(f"Системный промпт ассистента:\n\n{system_prompt}")
    except TimeoutError:
        logger.warning(f"Specialty derivation timed out after {SPECIALTY_TIMEOUT}s — routing by name")
        return None
    except Exception:
        logger.exception("Specialty derivation failed — this assistant routes by name until its next save")
        return None
    words = result.output.specialty.split()
    specialty = ""
    for word in words:
        candidate = f"{specialty} {word}".strip()
        if len(candidate) > SPECIALTY_CHARS:
            break
        specialty = candidate
    return specialty or None
