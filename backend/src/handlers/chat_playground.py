import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import orjson
from fastapi import WebSocket
from fastapi.websockets import WebSocketDisconnect
from openai import APIConnectionError, APITimeoutError, InternalServerError

from src.ai.models import get_chat_model
from src.ai.prompt_assembler import (
    EMPTY_TURN_FALLBACK,
    TRANSFER_LIMIT_MESSAGE,
    PromptModeEnum,
    assemble_system_prompt,
    fence_tool_result,
    prepend_handoff_preamble,
)
from src.ai.tool_call_parsing import (
    RecoverableToolError,
    contains_inline_tool_call,
    extract_inline_tool_calls,
    extract_realtime_tool_leak,
    is_unoffered_tool_error,
    strip_code_fences,
    visible_prefix_len,
)
from src.ai.tool_definitions import END_CALL, TRANSFER_TO_ASSISTANT_NAME
from src.config import CONFIG
from src.enums.assistant import FirstMessageModeEnum
from src.enums.billing import CostCategoryEnum
from src.enums.telephony import MessageRoleEnum
from src.handlers.call_helpers.constants import MAX_TRANSFERS_PER_CALL
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher
from src.infrastructure.db import db_context
from src.infrastructure.yandex import get_yandex_vector_store_client
from src.schemas.call import AssistantConfig
from src.schemas.playground import ChatMessage
from src.services.call import CallService
from src.services.cost_tracking import CostService
from src.utils.time_utils import current_business_time, utcnow

logger = logging.getLogger(__name__)

MAX_TOOL_ROUNDS = 5

# Yandex SDK runs with max_retries=0 (latency cap), so a single transient blip would otherwise
# surface as a user-facing "Failed to generate response". Retry the turn at the app level for
# clearly-transient errors — but only before any output has streamed, to avoid double-emitting.
MAX_TURN_RETRIES = 2
RETRY_BASE_DELAY = 0.5
RETRYABLE_ERRORS = (APITimeoutError, APIConnectionError, InternalServerError)


@dataclass
class ChatState:
    session_id: str
    messages: list[ChatMessage] = field(default_factory=list)
    start_time: datetime | None = None
    connected: bool = False
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    total_cached_tokens: int = 0
    transfer_count: int = 0


class ChatPlaygroundHandler:
    def __init__(
        self,
        websocket: WebSocket,
        assistant_config: AssistantConfig,
        user_id: UUID,
        assistant_id: UUID,
    ) -> None:
        self.session_id = str(uuid4())
        self.websocket = websocket
        self.assistant_config = assistant_config
        self.user_id = user_id
        self.assistant_id = assistant_id
        self.state = ChatState(session_id=self.session_id)
        self.client = get_yandex_vector_store_client()
        self.chat_model = get_chat_model(assistant_config.llm_model)
        self.model_uri = f"gpt://{CONFIG.YANDEX_FOLDER_ID}/{self.chat_model}/latest"
        self.dispatcher = ToolDispatcher(
            ctx=ToolContext(
                assistant_config=assistant_config,
                assistant_id=assistant_id,
                session_id=self.session_id,
            )
        )
        self._system_instructions: str = ""
        self._streamed_this_turn = False
        self._pending_handoff = False

    async def handle_session(self) -> None:
        logger.info(f"Starting chat session {self.session_id}")
        self.state.start_time = utcnow()
        self.state.connected = True
        await self.dispatcher.check_knowledge()

        self._system_instructions = assemble_system_prompt(
            user_prompt=self.assistant_config.raw_system_prompt or "",
            enabled_builtin_tools=self.assistant_config.enabled_builtin_tools,
            has_knowledge_base=self.dispatcher.file_search_available,
            custom_tools=self.assistant_config.tools,
            mode=PromptModeEnum.TEXT,
            voice=self.assistant_config.voice,
            team_members=[{"name": t.name, "description": t.description} for t in self.assistant_config.teammates],
            now=current_business_time(),
        )
        if self._system_instructions:
            self.state.messages.append(ChatMessage(role=MessageRoleEnum.SYSTEM, content=self._system_instructions))

        try:
            await self.send_to_browser({"type": "session.started", "session_id": self.session_id})

            if (
                self.assistant_config.first_message_mode == FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST
                and self.assistant_config.first_message
            ):
                await self._send_assistant_message(self.assistant_config.first_message)

            async for message in self.websocket.iter_text():
                data = orjson.loads(message)
                event_type = data.get("type")

                if event_type == "message":
                    await self._handle_user_message(data.get("content", ""))

                elif event_type == "end":
                    logger.info(f"Chat session {self.session_id} ended by user")
                    break

        except WebSocketDisconnect:
            logger.info(f"Browser disconnected from chat {self.session_id}")
        except RuntimeError:
            # Starlette raises this when the browser closes during iter_text().
            logger.info(f"Browser connection closed for chat {self.session_id}")
        except Exception:
            logger.exception(f"Error in chat session {self.session_id}")
            await self.send_to_browser({"type": "error", "message": "An unexpected error occurred. Please try again."})
        finally:
            self.state.connected = False
            await self._record_session_cost()
            logger.info(f"Chat session {self.session_id} ended")

    async def _handle_user_message(self, content: str) -> None:
        if not content.strip():
            return

        self.state.messages.append(ChatMessage(role=MessageRoleEnum.USER, content=content))
        await self.send_to_browser({"type": "message.received", "role": MessageRoleEnum.USER, "content": content})
        await self._generate_response()

    async def _generate_response(self) -> None:
        try:
            tools = await self.dispatcher.build_tools("responses", include_twilio_tools=True)
            conv_input = self._build_responses_input()

            for _round in range(MAX_TOOL_ROUNDS):
                try:
                    assistant_text, function_calls = await self._stream_turn_with_retry(conv_input, tools=tools or None)
                except RecoverableToolError:
                    logger.warning(f"Chat {self.session_id} - model called an unoffered tool; retrying tool-free")
                    assistant_text, _ = await self._stream_turn_with_retry(conv_input, tools=None, tool_choice="none")
                    assistant_text = assistant_text or EMPTY_TURN_FALLBACK
                    self.state.messages.append(ChatMessage(role=MessageRoleEnum.ASSISTANT, content=assistant_text))
                    await self.send_to_browser({"type": "response.done", "content": assistant_text})
                    return

                if function_calls:
                    for fc in function_calls:
                        conv_input.append(
                            {
                                "type": "function_call",
                                "call_id": getattr(fc, "call_id", None) or getattr(fc, "id", "") or "",
                                "name": getattr(fc, "name", "") or "",
                                "arguments": getattr(fc, "arguments", "") or "{}",
                            }
                        )
                    outputs, stop = await self._dispatch_function_calls(function_calls)
                    conv_input.extend(outputs)
                    if stop:
                        await self.send_to_browser({"type": "response.done", "content": ""})
                        return
                    if self._pending_handoff:
                        self._pending_handoff = False
                        tools = await self.dispatcher.build_tools("responses", include_twilio_tools=True)
                    continue

                if not assistant_text:
                    assistant_text, _ = await self._stream_turn_with_retry(conv_input, tools=None, tool_choice="none")
                assistant_text = assistant_text or EMPTY_TURN_FALLBACK
                self.state.messages.append(ChatMessage(role=MessageRoleEnum.ASSISTANT, content=assistant_text))
                await self.send_to_browser({"type": "response.done", "content": assistant_text})
                return

            # Tool-loop budget exhausted — final call without tools to force a text answer.
            logger.warning(
                f"Chat {self.session_id} - Reached max tool rounds ({MAX_TOOL_ROUNDS}), "
                "generating final response without tools"
            )
            assistant_text, _ = await self._stream_turn_with_retry(conv_input, tools=None)
            assistant_text = assistant_text or EMPTY_TURN_FALLBACK
            self.state.messages.append(ChatMessage(role=MessageRoleEnum.ASSISTANT, content=assistant_text))
            await self.send_to_browser({"type": "response.done", "content": assistant_text})

        except Exception:
            logger.exception(f"Error generating response for chat {self.session_id}")
            await self.send_to_browser({"type": "error", "message": "Failed to generate response. Please try again."})

    async def _stream_turn_with_retry(
        self,
        conv_input: list[dict],
        tools: list[dict] | None,
        tool_choice: str | None = None,
    ) -> tuple[str, list[Any]]:
        for attempt in range(MAX_TURN_RETRIES):
            self._streamed_this_turn = False
            try:
                return await self._stream_one_turn(conv_input, tools=tools, tool_choice=tool_choice)
            except RETRYABLE_ERRORS as e:
                if self._streamed_this_turn:
                    raise
                delay = RETRY_BASE_DELAY * (2**attempt)
                logger.warning(
                    f"Chat {self.session_id} - transient API error ({type(e).__name__}), "
                    f"retry {attempt + 1}/{MAX_TURN_RETRIES} in {delay:.1f}s"
                )
                await asyncio.sleep(delay)
        self._streamed_this_turn = False
        return await self._stream_one_turn(conv_input, tools=tools, tool_choice=tool_choice)

    async def _stream_one_turn(
        self,
        conv_input: list[dict],
        tools: list[dict] | None,
        tool_choice: str | None = None,
    ) -> tuple[str, list[Any]]:
        kwargs: dict[str, Any] = {
            "model": self.model_uri,
            "instructions": self._system_instructions,
            "input": conv_input,
            "stream": True,
        }
        if tools:
            kwargs["tools"] = tools
        if tool_choice is not None:
            kwargs["tool_choice"] = tool_choice

        text_buffer = ""
        sent_len = 0  # chars of the marker-free visible prefix already forwarded to the browser
        function_calls: list[Any] = []
        announced_start = False

        stream = await self.client.responses.create(**kwargs)
        async for event in stream:
            event_type = getattr(event, "type", None)

            if event_type == "response.output_text.delta":
                delta = getattr(event, "delta", "") or ""
                if not delta:
                    continue
                text_buffer += delta
                visible = visible_prefix_len(text_buffer)
                if visible > sent_len:
                    if not announced_start:
                        await self.send_to_browser({"type": "response.start"})
                        announced_start = True
                        self._streamed_this_turn = True
                    await self.send_to_browser({"type": "response.delta", "content": text_buffer[sent_len:visible]})
                    sent_len = visible

            elif event_type == "response.output_item.done":
                item = getattr(event, "item", None)
                if item is not None and getattr(item, "type", None) in {"function_call", "tool_call"}:
                    function_calls.append(item)

            elif event_type == "response.completed":
                # Yandex bundles file_citation annotations in the completed payload only.
                resp = getattr(event, "response", None)
                self._record_usage(resp)
                await self._forward_citations(resp)

            elif event_type == "response.incomplete":
                # Truncated (max_output_tokens / content_filter) — log why; partial is still forwarded.
                resp = getattr(event, "response", None)
                reason = getattr(getattr(resp, "incomplete_details", None), "reason", "unknown")
                logger.warning(f"Chat {self.session_id} - response incomplete (reason={reason})")
                self._record_usage(resp)
                await self._forward_citations(resp)

            elif event_type in {"response.failed", "response.error", "error"}:
                err = getattr(event, "error", None) or getattr(event, "message", "unknown")
                if is_unoffered_tool_error(str(err)):
                    raise RecoverableToolError(str(err))
                raise RuntimeError(f"Responses API error: {err}")

        if not function_calls and contains_inline_tool_call(text_buffer):
            logger.info(f"Chat {self.session_id} - INLINE tool-call format detected (model={self.chat_model})")
            text_buffer, inline_calls = extract_inline_tool_calls(text_buffer)
            function_calls.extend(inline_calls)

        if not function_calls:
            known = frozenset(t["name"] for t in (tools or []) if t.get("name"))
            text_buffer, leaked = extract_realtime_tool_leak(text_buffer, known)
            if leaked is not None:
                logger.info(f"Chat {self.session_id} - recovered narrated tool call: {leaked.name}")
                function_calls.append(leaked)

        # Drop any leaked ```...``` tool-call narration (e.g. ```file_search```) before it's shown/stored.
        text_buffer = strip_code_fences(text_buffer)
        return text_buffer, function_calls

    async def _forward_citations(self, resp: Any) -> None:
        # De-dupe by (filename, file_id) — model often cites same chunk repeatedly.
        if resp is None:
            return
        seen: set[tuple[str, str]] = set()
        for item in getattr(resp, "output", None) or []:
            for c in getattr(item, "content", None) or []:
                for ann in getattr(c, "annotations", None) or []:
                    if getattr(ann, "type", "") != "file_citation":
                        continue
                    key = (getattr(ann, "filename", "") or "", getattr(ann, "file_id", "") or "")
                    if key in seen or key == ("", ""):
                        continue
                    seen.add(key)
                    await self.send_to_browser({"type": "citation", "filename": key[0], "file_id": key[1]})

    async def _dispatch_function_calls(self, calls: list[Any]) -> tuple[list[dict], bool]:
        outputs: list[dict] = []
        stop = False

        for fc in calls:
            tool_name = getattr(fc, "name", "") or ""
            call_id = getattr(fc, "call_id", None) or getattr(fc, "id", None) or ""
            args_raw = getattr(fc, "arguments", "") or "{}"

            logger.info(f"Chat {self.session_id} - Tool call: {tool_name}")

            try:
                args = orjson.loads(args_raw) if isinstance(args_raw, str) else (args_raw or {})
            except Exception:
                args = {}

            output_text = await self._execute_tool(tool_name, call_id, args, args_raw)
            if tool_name == END_CALL.name:
                stop = True

            self.state.messages.append(
                ChatMessage(role=MessageRoleEnum.TOOL, content=output_text, tool_call_id=call_id)
            )
            outputs.append(
                {
                    "type": "function_call_output",
                    "call_id": call_id,
                    "output": fence_tool_result(output_text),
                }
            )

        return outputs, stop

    async def _execute_tool(self, name: str, call_id: str, args: dict, args_raw: Any) -> str:
        match name:
            case END_CALL.name:
                await self.send_to_browser(
                    {"type": "tool_call", "name": END_CALL.name, "message": "Assistant wants to end the conversation."}
                )
                return "Call ended."

            case _ if name == TRANSFER_TO_ASSISTANT_NAME:
                return await self._handle_assistant_handoff(args)

            case _:
                integration_output = await self.dispatcher.execute_integration_tool(name, args)
                if integration_output is not None:
                    await self.send_to_browser(
                        {
                            "type": "tool_call",
                            "name": name,
                            "message": f"Integration: {name}",
                            "result": integration_output,
                        }
                    )
                    return integration_output

                custom = await self.dispatcher.execute_custom_tool(name, call_id, args)
                if custom is not None:
                    await self.send_to_browser(
                        {
                            "type": "tool_call",
                            "name": name,
                            "message": f"Executing tool: {name}",
                            "result": custom.output,
                        }
                    )
                    return custom.output

                await self.send_to_browser(
                    {
                        "type": "tool_call",
                        "name": name,
                        "message": f"Tool '{name}' would be called in a real call.",
                        "arguments": args_raw if isinstance(args_raw, str) else orjson.dumps(args_raw).decode(),
                    }
                )
                return f"Tool '{name}' is not available in the chat playground."

    async def _handle_assistant_handoff(self, args: dict) -> str:
        target_name = (args.get("target") or "").strip()
        teammate = next(
            (
                t
                for t in self.assistant_config.teammates
                if t.name == target_name and t.assistant_id != self.assistant_id
            ),
            None,
        )
        if teammate is None:
            return "Не удалось перевести: такого специалиста нет в команде."
        if self.state.transfer_count >= MAX_TRANSFERS_PER_CALL:
            return TRANSFER_LIMIT_MESSAGE

        async with db_context() as db:
            target_config = await CallService(db).load_assistant_config(
                teammate.assistant_id, self.assistant_config.workspace_id
            )
        if target_config is None or target_config.team_id != self.assistant_config.team_id:
            return "Этот специалист сейчас недоступен."

        await self._swap_active_assistant(target_config)
        self.state.transfer_count += 1
        self._pending_handoff = True
        await self.send_to_browser({"type": "handoff", "assistant": target_config.name})
        return f"Разговор передан специалисту: {target_config.name}."

    async def _swap_active_assistant(self, target_config: AssistantConfig) -> None:
        self.assistant_config = target_config
        self.assistant_id = target_config.assistant_id
        self.chat_model = get_chat_model(target_config.llm_model)
        self.model_uri = f"gpt://{CONFIG.YANDEX_FOLDER_ID}/{self.chat_model}/latest"
        self.dispatcher = ToolDispatcher(
            ctx=ToolContext(
                assistant_config=target_config,
                assistant_id=target_config.assistant_id,
                session_id=self.session_id,
            )
        )
        await self.dispatcher.check_knowledge()
        base_instructions = assemble_system_prompt(
            user_prompt=target_config.raw_system_prompt or "",
            enabled_builtin_tools=target_config.enabled_builtin_tools,
            has_knowledge_base=self.dispatcher.file_search_available,
            custom_tools=target_config.tools,
            mode=PromptModeEnum.TEXT,
            voice=target_config.voice,
            team_members=[{"name": t.name, "description": t.description} for t in target_config.teammates],
            now=current_business_time(),
        )
        self._system_instructions = prepend_handoff_preamble(base_instructions)

    def _build_responses_input(self) -> list[dict]:
        # Historical tool round-trips don't need replay; assistant text reflects them.
        items: list[dict] = []
        for msg in self.state.messages:
            if msg.role == MessageRoleEnum.USER:
                items.append({"role": "user", "content": msg.content or ""})
            elif msg.role == MessageRoleEnum.ASSISTANT and msg.content:
                items.append({"role": "assistant", "content": msg.content})
        return items

    def _record_usage(self, resp: Any) -> None:
        usage = getattr(resp, "usage", None)
        if not usage:
            return
        # Tolerate legacy prompt_tokens/completion_tokens vocabulary (SDK drift).
        input_tok = getattr(usage, "input_tokens", None)
        if input_tok is None:
            input_tok = getattr(usage, "prompt_tokens", 0)
        output_tok = getattr(usage, "output_tokens", None)
        if output_tok is None:
            output_tok = getattr(usage, "completion_tokens", 0)
        details = getattr(usage, "input_tokens_details", None) or getattr(usage, "prompt_tokens_details", None)
        self.state.total_input_tokens += input_tok or 0
        self.state.total_output_tokens += output_tok or 0
        self.state.total_cached_tokens += getattr(details, "cached_tokens", 0) or 0

    async def _send_assistant_message(self, content: str) -> None:
        self.state.messages.append(ChatMessage(role=MessageRoleEnum.ASSISTANT, content=content))
        await self.send_to_browser({"type": "response.start"})
        await self.send_to_browser({"type": "response.delta", "content": content})
        await self.send_to_browser({"type": "response.done", "content": content})

    async def _record_session_cost(self) -> None:
        input_tok = self.state.total_input_tokens
        output_tok = self.state.total_output_tokens

        if input_tok == 0 and output_tok == 0:
            return

        await CostService.record_chat_completion(
            self.assistant_config.workspace_id,
            None,  # no call record for playground sessions
            CostCategoryEnum.PLAYGROUND,
            self.chat_model,
            input_tok,
            output_tok,
            cached_tokens=self.state.total_cached_tokens,
        )
        logger.info(
            f"Chat {self.session_id} - Recorded playground cost: {input_tok}+{output_tok} tokens ({self.chat_model})"
        )

    async def send_to_browser(self, data: dict) -> None:
        try:
            await self.websocket.send_json(data)
        except Exception as e:
            logger.warning(f"Failed to send to chat browser (session={self.session_id}): {e}")
