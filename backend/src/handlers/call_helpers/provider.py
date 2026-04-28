import logging
from typing import Any

import orjson

from src.ai.models import MODEL_REGISTRY, ModelProviderEnum
from src.config import CONFIG

logger = logging.getLogger(__name__)


def get_provider(llm_model: str) -> ModelProviderEnum:
    spec = MODEL_REGISTRY.get(llm_model)
    return spec.provider if spec else ModelProviderEnum.OPENAI


def build_ws_connection_params(llm_model: str, temperature: float) -> tuple[str, dict]:
    provider = get_provider(llm_model)

    if provider == ModelProviderEnum.GOOGLE:
        url = (
            "wss://generativelanguage.googleapis.com/ws/"
            "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
            f"?key={CONFIG.GOOGLE_API_KEY}"
        )
        return url, {}

    if provider == ModelProviderEnum.YANDEX:
        model_uri = f"gpt://{CONFIG.YANDEX_FOLDER_ID}/{llm_model}"
        url = (
            f"wss://rest-assistant.api.cloud.yandex.net/v1/realtime/openai?model={model_uri}&temperature={temperature}"
        )
        return url, {"Authorization": f"api-key {CONFIG.YANDEX_API_KEY}"}

    url = f"wss://api.openai.com/v1/realtime?model={llm_model}&temperature={temperature}"
    return url, {"Authorization": f"Bearer {CONFIG.OPENAI_API_KEY}"}


async def send_tool_response(
    ws: Any,
    provider: ModelProviderEnum,
    tool_call_id: str,
    tool_name: str,
    output: str,
    call_id: str,
) -> None:
    if not ws or not tool_call_id:
        logger.warning(f"Call {call_id} - Cannot send tool response: missing ws or call_id")
        return

    try:
        if provider == ModelProviderEnum.GOOGLE:
            # Gemini sends one toolResponse message; OpenAI/Yandex need two
            # messages: conversation.item.create + response.create.
            msg = {
                "toolResponse": {
                    "functionResponses": [{"id": tool_call_id, "name": tool_name, "response": {"result": output}}]
                },
            }
            await ws.send(orjson.dumps(msg).decode())
        else:
            await ws.send(
                orjson.dumps(
                    {
                        "type": "conversation.item.create",
                        "item": {"type": "function_call_output", "call_id": tool_call_id, "output": output},
                    }
                ).decode()
            )
            await ws.send(orjson.dumps({"type": "response.create"}).decode())
    except Exception:
        logger.exception(f"Call {call_id} - Error sending tool response for {tool_name}")
