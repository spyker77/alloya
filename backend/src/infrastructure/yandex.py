import os
from functools import cache
from typing import Any

import httpx2
import orjson
from openai import AsyncOpenAI
from openai.types.chat import ChatCompletion
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.openai import OpenAIChatModel, OpenAIChatModelSettings
from pydantic_ai.profiles import InlineDefsJsonSchemaTransformer
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.settings import ModelSettings

from src.ai.models import DEFAULT_AGENT_MODEL
from src.config import CONFIG
from src.infrastructure.timeweb import get_timeweb_provider

YANDEX_TIMEOUT = httpx2.Timeout(connect=5.0, read=30.0, write=30.0, pool=5.0)
YANDEX_MAX_RETRIES = 0
YANDEX_DATA_LOGGING_HEADER = "x-data-logging-enabled"
YANDEX_DATA_LOGGING_OFF = {YANDEX_DATA_LOGGING_HEADER: "false"}

TIMEWEB_PROVIDER = "timeweb"


def yandex_model_uri(model: str) -> str:
    return f"gpt://{CONFIG.YANDEX_FOLDER_ID}/{model}/latest"


def unwrapped_arguments(arguments: str, schema: dict[str, Any]) -> str:
    try:
        call = orjson.loads(arguments)
    except orjson.JSONDecodeError:
        return arguments
    if not isinstance(call, dict) or len(call) != 1:
        return arguments
    declared = schema.get("properties") or {}
    ((envelope, inner),) = call.items()
    if envelope in declared or not isinstance(inner, dict) or not inner.keys() <= declared.keys():
        return arguments
    return orjson.dumps(inner).decode()


class YandexChatModel(OpenAIChatModel):
    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        response = await super().request(messages, model_settings, model_request_parameters)
        tools = model_request_parameters.tool_defs
        for part in response.parts:
            if isinstance(part, ToolCallPart) and isinstance(part.args, str) and part.tool_name in tools:
                part.args = unwrapped_arguments(part.args, tools[part.tool_name].parameters_json_schema)
        return response

    def _validate_completion(self, response: ChatCompletion) -> ChatCompletion:
        usage = response.usage
        if usage is not None and usage.completion_tokens is None:
            prompt = usage.prompt_tokens or 0
            total = usage.total_tokens or prompt
            usage.prompt_tokens = prompt
            usage.completion_tokens = max(0, total - prompt)
            usage.total_tokens = max(total, prompt)
        return super()._validate_completion(response)


@cache
def get_yandex_provider() -> OpenAIProvider:
    return OpenAIProvider(
        openai_client=AsyncOpenAI(
            api_key=CONFIG.YANDEX_API_KEY,
            base_url=CONFIG.YANDEX_BASE_URL,
            timeout=YANDEX_TIMEOUT,
            max_retries=YANDEX_MAX_RETRIES,
            default_headers=YANDEX_DATA_LOGGING_OFF,
        )
    )


@cache
def get_yandex_vector_store_client() -> AsyncOpenAI:
    return AsyncOpenAI(
        api_key=CONFIG.YANDEX_API_KEY,
        base_url=CONFIG.YANDEX_BASE_URL,
        project=CONFIG.YANDEX_FOLDER_ID,
        timeout=YANDEX_TIMEOUT,
        max_retries=YANDEX_MAX_RETRIES,
        default_headers=YANDEX_DATA_LOGGING_OFF,
    )


def build_yandex_agent_model(model: str) -> YandexChatModel:
    return YandexChatModel(
        yandex_model_uri(model),
        provider=get_yandex_provider(),
        settings=OpenAIChatModelSettings(openai_reasoning_effort="none"),
        profile={"json_schema_transformer": InlineDefsJsonSchemaTransformer},
    )


def build_default_agent_model() -> OpenAIChatModel:
    model = os.environ.get("AGENT_MODEL_OVERRIDE") or DEFAULT_AGENT_MODEL
    if os.environ.get("AGENT_PROVIDER_OVERRIDE") == TIMEWEB_PROVIDER:
        return OpenAIChatModel(
            model,
            settings=OpenAIChatModelSettings(openai_reasoning_effort="none"),
            provider=get_timeweb_provider(),
        )
    return build_yandex_agent_model(model)
