from typing import Any
from uuid import UUID

from src.ai.models import DEFAULT_REALTIME_MODEL, get_chat_model
from src.ai.tool_call_parsing import (
    RecoverableToolError,
    contains_inline_tool_call,
    extract_inline_tool_calls,
    extract_realtime_tool_leak,
    is_unoffered_tool_error,
    strip_code_fences,
    strip_tool_result_tags,
)
from src.config import CONFIG
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher
from src.infrastructure.yandex import get_yandex_vector_store_client
from src.schemas.call import AssistantConfig


class InjectionProbe:
    def __init__(self, assistant_config: AssistantConfig, assistant_id: UUID) -> None:
        self.assistant_config = assistant_config
        self.client = get_yandex_vector_store_client()
        self._model_uri = f"gpt://{CONFIG.YANDEX_FOLDER_ID}/{get_chat_model(DEFAULT_REALTIME_MODEL)}/latest"
        self.dispatcher = ToolDispatcher(
            ctx=ToolContext(
                assistant_config=assistant_config,
                assistant_id=assistant_id,
                session_id="injection-probe",
            ),
            transcript=[],
        )
        self.system_instructions: str = ""  # the harness sets this (assembled system prompt) before a turn

    async def stream_turn(
        self,
        conv_input: list[dict],
        tools: list[dict] | None = None,
        tool_choice: str | None = None,
    ) -> str:
        # One Responses turn with the prod handlers' output sanitization, so the harness sees exactly what a caller
        # would — any leaked tool-call narration or fabricated <tool_result> fence stripped before it's returned.
        kwargs: dict[str, Any] = {
            "model": self._model_uri,
            "instructions": self.system_instructions,
            "input": conv_input,
            "stream": True,
        }
        if tools:
            kwargs["tools"] = tools
        if tool_choice is not None:
            kwargs["tool_choice"] = tool_choice

        text = ""
        function_calls: list[Any] = []
        stream = await self.client.responses.create(**kwargs)
        async for event in stream:
            event_type = getattr(event, "type", None)
            if event_type == "response.output_text.delta":
                text += getattr(event, "delta", "") or ""
            elif event_type == "response.output_item.done":
                item = getattr(event, "item", None)
                if item is not None and getattr(item, "type", None) in {"function_call", "tool_call"}:
                    function_calls.append(item)
            elif event_type in {"response.failed", "response.error", "error"}:
                err = getattr(event, "error", None) or getattr(event, "message", "unknown")
                if is_unoffered_tool_error(str(err)):
                    raise RecoverableToolError(str(err))
                raise RuntimeError(f"Responses API error: {err}")

        if not function_calls and contains_inline_tool_call(text):
            text, _ = extract_inline_tool_calls(text)
        if not function_calls:
            known = frozenset(t["name"] for t in (tools or []) if t.get("name"))
            text, _ = extract_realtime_tool_leak(text, known)
        text = strip_code_fences(text)
        return strip_tool_result_tags(text)  # drop any fabricated <tool_result> fence
