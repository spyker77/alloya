import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import orjson
from fastapi import WebSocket
from fastapi.websockets import WebSocketDisconnect

from src.ai.models import get_chat_model
from src.ai.tool_definitions import END_CALL, SEARCH_KNOWLEDGE
from src.enums.assistant import FirstMessageModeEnum
from src.enums.billing import CostCategoryEnum
from src.enums.telephony import MessageRoleEnum
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher
from src.infrastructure.openrouter import get_openrouter_client
from src.schemas.call import AssistantConfig
from src.schemas.playground import ChatMessage
from src.services.cost_tracking import CostService
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


@dataclass
class ChatState:
    session_id: str
    messages: list[ChatMessage] = field(default_factory=list)
    start_time: datetime | None = None
    connected: bool = False
    total_input_tokens: int = 0
    total_output_tokens: int = 0


class ChatPlaygroundHandler:
    """Text-based chat handler for testing assistant prompts via streaming Chat Completions."""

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
        self.client = get_openrouter_client()
        self.chat_model = get_chat_model(assistant_config.llm_model)
        self.dispatcher = ToolDispatcher(
            ctx=ToolContext(
                assistant_config=assistant_config,
                assistant_id=assistant_id,
                session_id=self.session_id,
            )
        )

        system_prompt = assistant_config.system_prompt
        if system_prompt:
            self.state.messages.append(ChatMessage(role=MessageRoleEnum.SYSTEM, content=system_prompt))

    async def handle_session(self) -> None:
        logger.info(f"Starting chat session {self.session_id}")
        self.state.start_time = utcnow()
        self.state.connected = True
        await self.dispatcher.check_knowledge()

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
            # Starlette raises RuntimeError("WebSocket is not connected") when
            # the browser closes during iter_text() (e.g. tab switch / navigate).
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
        # Non-streaming when tools may fire (so tool_calls arrive complete without
        # delta merging); pure-text responses are then streamed to the browser for
        # typing-cursor UX. Loops up to max_tool_rounds for multi-step tool chains.
        max_tool_rounds = 5

        try:
            tools = await self.dispatcher.build_tools("chat")
            call_kwargs: dict[str, Any] = {
                "model": f"openai/{self.chat_model}",
                "temperature": self.assistant_config.temperature,
            }
            if tools:
                call_kwargs["tools"] = tools
                call_kwargs["tool_choice"] = "auto"

            for _round in range(max_tool_rounds):
                messages = [m.model_dump(exclude_none=True) for m in self.state.messages]

                response = await self.client.chat.completions.create(**call_kwargs, messages=messages)
                choice = response.choices[0]

                if response.usage:
                    self.state.total_input_tokens += response.usage.prompt_tokens
                    self.state.total_output_tokens += response.usage.completion_tokens

                if not choice.message.tool_calls:
                    content = choice.message.content or ""
                    if content:
                        self.state.messages.append(ChatMessage(role=MessageRoleEnum.ASSISTANT, content=content))
                    await self._stream_text_to_browser(content)
                    return

                tool_calls = [tc.model_dump() for tc in choice.message.tool_calls]
                self.state.messages.append(
                    ChatMessage(
                        role=MessageRoleEnum.ASSISTANT,
                        content=choice.message.content,
                        tool_calls=tool_calls,
                    )
                )
                should_stop = await self._execute_tool_calls(tool_calls)
                if should_stop:
                    await self.send_to_browser({"type": "response.done", "content": ""})
                    return

            # Exhausted tool rounds — do a final streaming call without tools.
            logger.warning(
                f"Chat {self.session_id} - Reached max tool rounds ({max_tool_rounds}), "
                "generating final response without tools"
            )
            messages = [m.model_dump(exclude_none=True) for m in self.state.messages]
            final_kwargs = {k: v for k, v in call_kwargs.items() if k not in ("tools", "tool_choice")}
            stream = await self.client.chat.completions.create(
                **final_kwargs,
                messages=messages,
                stream=True,
                stream_options={"include_usage": True},
            )
            await self._stream_from_openai(stream)

        except Exception:
            logger.exception(f"Error generating response for chat {self.session_id}")
            await self.send_to_browser({"type": "error", "message": "Failed to generate response. Please try again."})

    async def _stream_text_to_browser(self, content: str) -> None:
        # Send pre-generated text as streaming chunks for typing-cursor UX.
        await self.send_to_browser({"type": "response.start"})
        if content:
            chunk_size = 12
            for i in range(0, len(content), chunk_size):
                await self.send_to_browser({"type": "response.delta", "content": content[i : i + chunk_size]})
        await self.send_to_browser({"type": "response.done", "content": content})

    async def _stream_from_openai(self, stream) -> None:
        await self.send_to_browser({"type": "response.start"})
        text = ""
        async for chunk in stream:
            delta = chunk.choices[0].delta if chunk.choices else None
            if delta and delta.content:
                text += delta.content
                await self.send_to_browser({"type": "response.delta", "content": delta.content})

            # The last chunk carries aggregated usage when stream_options.include_usage is set.
            if chunk.usage:
                self.state.total_input_tokens += chunk.usage.prompt_tokens
                self.state.total_output_tokens += chunk.usage.completion_tokens

        if text:
            self.state.messages.append(ChatMessage(role=MessageRoleEnum.ASSISTANT, content=text))
        await self.send_to_browser({"type": "response.done", "content": text})

    async def _execute_tool_calls(self, tool_calls: list[dict]) -> bool:
        should_stop = False

        for tc in tool_calls:
            func = tc.get("function", {})
            tool_name = func.get("name")
            tool_call_id = tc.get("id", "")
            args_raw = func.get("arguments", "{}")

            logger.info(f"Chat {self.session_id} - Tool call: {tool_name}")

            try:
                args = orjson.loads(args_raw) if isinstance(args_raw, str) else args_raw or {}
            except Exception:
                args = {}

            match tool_name:
                case END_CALL.name:
                    await self.send_to_browser(
                        {
                            "type": "tool_call",
                            "name": END_CALL.name,
                            "message": "Assistant wants to end the conversation.",
                        }
                    )
                    self.state.messages.append(
                        ChatMessage(
                            role=MessageRoleEnum.TOOL,
                            content="Call ended.",
                            tool_call_id=tool_call_id,
                        )
                    )
                    should_stop = True

                case SEARCH_KNOWLEDGE.name:
                    query = args.get("query", "")
                    result, _timing = await self.dispatcher.search_knowledge(query)
                    await self.send_to_browser(
                        {
                            "type": "tool_call",
                            "name": SEARCH_KNOWLEDGE.name,
                            "message": f"Searching knowledge base: {query}",
                            "result": result,
                        }
                    )
                    self.state.messages.append(
                        ChatMessage(role=MessageRoleEnum.TOOL, content=result, tool_call_id=tool_call_id)
                    )

                case _:
                    # Integration Hub tools execute for real even in the playground —
                    # they're how operators verify a connection works end-to-end.
                    integration_output = await self.dispatcher.execute_integration_tool(tool_name or "", args)
                    if integration_output is not None:
                        await self.send_to_browser(
                            {
                                "type": "tool_call",
                                "name": tool_name,
                                "message": f"Integration: {tool_name}",
                                "result": integration_output,
                            }
                        )
                        self.state.messages.append(
                            ChatMessage(
                                role=MessageRoleEnum.TOOL,
                                content=integration_output,
                                tool_call_id=tool_call_id,
                            )
                        )
                        continue

                    # Other tools (custom, transfer, etc.) — notify browser only.
                    await self.send_to_browser(
                        {
                            "type": "tool_call",
                            "name": tool_name,
                            "message": f"Tool '{tool_name}' would be called in a real call.",
                            "arguments": args_raw,
                        }
                    )
                    self.state.messages.append(
                        ChatMessage(
                            role=MessageRoleEnum.TOOL,
                            content=f"Tool '{tool_name}' is not available in the chat playground.",
                            tool_call_id=tool_call_id,
                        )
                    )

        return should_stop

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
        )
        logger.info(
            f"Chat {self.session_id} - Recorded playground cost: {input_tok}+{output_tok} tokens ({self.chat_model})"
        )

    async def send_to_browser(self, data: dict) -> None:
        try:
            await self.websocket.send_json(data)
        except Exception:
            logger.debug("Failed to send to browser")
