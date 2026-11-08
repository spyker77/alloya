import os

from pydantic_ai.models.openai import OpenAIChatModel, OpenAIChatModelSettings

from src.infrastructure.timeweb import get_timeweb_provider
from src.infrastructure.yandex import build_yandex_agent_model

BASELINE_AGENT_MODEL = "aliceai-llm-flash"
BASELINE_CHAT_MODEL = "deepseek-v4.1-flash"


def build_baseline_agent_model() -> OpenAIChatModel:
    model = os.environ.get("AGENT_MODEL_OVERRIDE") or BASELINE_AGENT_MODEL
    if os.environ.get("AGENT_PROVIDER_OVERRIDE") == "timeweb":
        return OpenAIChatModel(
            model,
            settings=OpenAIChatModelSettings(openai_reasoning_effort="none"),
            provider=get_timeweb_provider(),
        )
    return build_yandex_agent_model(model)
