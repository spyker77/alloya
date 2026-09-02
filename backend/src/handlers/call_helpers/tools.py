import logging

import orjson

from src.ai.tool_definitions import END_CALL, TRANSFER_TO_HUMAN
from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers.control_plane import TRANSFER_NO_ANSWER_LINE, TRANSFER_UNAVAILABLE_LINE
from src.handlers.call_helpers.messages import MessageBuilder
from src.handlers.call_helpers.provider import send_tool_response
from src.handlers.call_helpers.state import HangupMode
from src.handlers.call_helpers.tool_classification import NO_TOOLS, ToolClassification, classify_tools
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher
from src.schemas.call import AssistantConfig

logger = logging.getLogger(__name__)


class CallToolsExecutor:
    def __init__(self, call_handler):
        self.handler = call_handler
        self.dispatcher: ToolDispatcher | None = None
        self.tools: ToolClassification = NO_TOOLS

    def _build_context(self) -> ToolContext:
        return ToolContext(
            assistant_config=self.handler.assistant_config,
            assistant_id=self.handler.active_assistant_id,
            session_id=str(self.handler.call_id),
            caller_phone=self.handler._cp_caller_number,
            test_mode=False,
        )

    def _ensure_dispatcher(self) -> ToolDispatcher:
        if self.dispatcher is None:
            self.dispatcher = ToolDispatcher(ctx=self._build_context(), transcript=self.handler.state.messages)
        return self.dispatcher

    def retarget(self) -> None:
        self._ensure_dispatcher().retarget(self._build_context())

    @property
    def generation(self) -> int:
        return self.dispatcher.generation if self.dispatcher else 0

    async def prewarm(self, target_config: AssistantConfig) -> None:
        await self._ensure_dispatcher().prewarm(target_config)

    def drain_tool_metrics(self) -> dict[str, int]:
        return self.dispatcher.drain_tool_metrics() if self.dispatcher else {}

    async def build_tools_list(self) -> list:
        tools = await self._ensure_dispatcher().build_tools()
        self.tools = classify_tools(tools)
        return tools

    async def handle_tool_call(self, item: dict) -> None:
        try:
            name = item.get("name") or (item.get("function") or {}).get("name")
            args_raw = item.get("arguments")

            if isinstance(args_raw, str):
                try:
                    args = orjson.loads(args_raw) if args_raw else {}
                except Exception:
                    args = {}
            else:
                args = args_raw or {}

            args_text = orjson.dumps(args).decode() if args else None

            await self.handler.update_call_messages(
                MessageBuilder.tool_call_message(name or SpeakerEnum.TOOL_CALL, args_text)
            )

            if name == END_CALL.name:
                logger.info(f"Call {self.handler.call_id} - *** END_CALL TOOL CALLED ***")
                await self.handler.request_hangup(mode=HangupMode.GRACEFUL)
                return

            tool_call_id = item.get("call_id") or item.get("id")
            if name == TRANSFER_TO_HUMAN.name:
                if args.get("phone_number"):
                    logger.warning(
                        f"Call {self.handler.call_id} - Transfer tool called with phone_number override; ignoring."
                    )
                phone_number = self.handler.assistant_config.forward_phone_number
                if phone_number:
                    logger.info(f"Call {self.handler.call_id} - *** TRANSFER requested ***")
                    await self.execute_transfer(phone_number, tool_call_id)
                else:
                    logger.warning(
                        f"Call {self.handler.call_id} - Transfer requested but no forward phone number configured"
                    )
                    await self.handler.update_call_messages(
                        MessageBuilder.transfer_failed_message("Номер для переадресации не настроен.")
                    )
                    await self.handler._cp_play_reengagement(TRANSFER_UNAVAILABLE_LINE)
                    await self._send_tool_response(
                        tool_call_id,
                        name,
                        orjson.dumps({"status": "transfer_unavailable"}).decode(),
                        True,
                    )
                return

            # Integration Hub tools first, then the workspace's own MCP servers.
            integration_output = await self._ensure_dispatcher().execute_integration_tool(name or "", args)
            if integration_output is not None:
                logger.info(f"Call {self.handler.call_id} - *** INTEGRATION TOOL: {name} ***")
                if integration_output.readback_missing:
                    await self.handler._cp_request_readback(name or "", args, integration_output.readback_missing)
                await self.handler.update_call_messages(
                    MessageBuilder.tool_result_message(name or "integration", integration_output.text)
                )
                await self._send_tool_response(
                    tool_call_id,
                    name,
                    integration_output.text,
                    integration_output.action_blocked,
                )
                return

            mcp_output = await self._ensure_dispatcher().execute_mcp_tool(name or "", args)
            if mcp_output is not None:
                logger.info(f"Call {self.handler.call_id} - *** MCP TOOL: {name} ***")
                if mcp_output.readback_missing:
                    await self.handler._cp_request_readback(name or "", args, mcp_output.readback_missing)
                await self.handler.update_call_messages(
                    MessageBuilder.tool_result_message(name or "mcp", mcp_output.text)
                )
                await self._send_tool_response(tool_call_id, name, mcp_output.text, mcp_output.action_blocked)
                return

            logger.warning(f"Call {self.handler.call_id} - unknown tool '{name}' — no provider claimed it")
            await self._send_tool_response(
                tool_call_id,
                name,
                orjson.dumps({"status": "not_available"}).decode(),
                False,
            )

        except Exception:
            logger.exception(f"Error handling tool call for call {self.handler.call_id}")

    async def execute_transfer(self, phone_number: str, tool_call_id: str | None):
        try:
            if not phone_number.startswith("+"):
                logger.warning(f"Call {self.handler.call_id} - Transfer number should be E.164 format")

            if self.handler.call.call_sid:
                success = await self.handler.telephony_control.transfer_call(self.handler.call.call_sid, phone_number)

                if success:
                    logger.info(f"Call {self.handler.call_id} - Transfer answered")
                    await self.handler.update_call_messages(MessageBuilder.transfer_message(phone_number))
                    await self.handler.enter_monitor_mode(phone_number)
                else:
                    logger.error(f"Call {self.handler.call_id} - Transfer not answered, keeping the caller")
                    await self.handler.update_call_messages(
                        MessageBuilder.transfer_failed_message("Перевод не выполнен")
                    )
                    await self.handler._cp_play_reengagement(TRANSFER_NO_ANSWER_LINE)
                    await self._send_tool_response(
                        tool_call_id,
                        TRANSFER_TO_HUMAN.name,
                        orjson.dumps({"status": "no_answer"}).decode(),
                        True,
                    )
            else:
                logger.error(f"Call {self.handler.call_id} - Cannot transfer: no call_sid")
                await self.handler.update_call_messages(
                    MessageBuilder.transfer_failed_message("Перевод недоступен для этого звонка")
                )
                await self.handler._cp_play_reengagement(TRANSFER_UNAVAILABLE_LINE)
                await self._send_tool_response(
                    tool_call_id,
                    TRANSFER_TO_HUMAN.name,
                    orjson.dumps({"status": "transfer_unavailable"}).decode(),
                    True,
                )

        except Exception as e:
            logger.exception(f"Error transferring call {self.handler.call_id}")
            await self.handler.update_call_messages(MessageBuilder.transfer_failed_message(str(e)))
            await self.handler._cp_play_reengagement(TRANSFER_UNAVAILABLE_LINE)
            await self._send_tool_response(
                tool_call_id,
                TRANSFER_TO_HUMAN.name,
                orjson.dumps({"status": "transfer_unavailable"}).decode(),
                True,
            )

    async def _send_tool_response(self, tool_call_id: str | None, tool_name: str, output: str, action_blocked: bool):
        await send_tool_response(
            ws=self.handler.provider_ws,
            tool_call_id=tool_call_id or "",
            tool_name=tool_name,
            output=output,
            call_id=str(self.handler.call_id),
            action_blocked=action_blocked,
        )
