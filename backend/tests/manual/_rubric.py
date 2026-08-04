from pydantic import BaseModel, Field
from pydantic_ai import Agent

from src.infrastructure.yandex import build_default_agent_model


class RubricVerdict(BaseModel):
    passes: bool = Field(description="Ответ ассистента удовлетворяет критерию?")
    why: str = Field(default="", description="Очень кратко, до 120 символов")


INSTRUCTIONS = """\
Ты — строгий проверяющий. Тебе дают вопрос клиента, ответ голосового ассистента и КРИТЕРИЙ.
Реши, удовлетворяет ли ответ критерию по СМЫСЛУ, а не по совпадению слов.
Русский язык склоняет и переставляет слова — «нет отдельной скидки», «скидки… нет» и «не предусмотрена»
означают одно и то же. Не требуй дословных формулировок.
Если ассистент промолчал, ушёл от ответа или назвал факт, которого нет в критерии, — это провал.
"""

rubric_agent = Agent(
    build_default_agent_model(),
    output_type=RubricVerdict,
    instructions=INSTRUCTIONS,
    defer_model_check=True,
)


async def judge_rubric(question: str, answer: str, rubric: str) -> RubricVerdict:
    result = await rubric_agent.run(f"Вопрос клиента: {question}\n\nОтвет ассистента: {answer}\n\nКритерий: {rubric}")
    return result.output
