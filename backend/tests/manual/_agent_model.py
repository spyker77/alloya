import os

from pydantic_ai.models.openai import OpenAIChatModel

from src.infrastructure.yandex import build_yandex_agent_model

BASELINE_AGENT_MODEL = "aliceai-llm-flash"
BASELINE_CHAT_MODEL = "deepseek-v4.1-flash"


def build_baseline_agent_model() -> OpenAIChatModel:
    return build_yandex_agent_model(os.environ.get("AGENT_MODEL_OVERRIDE") or BASELINE_AGENT_MODEL)
