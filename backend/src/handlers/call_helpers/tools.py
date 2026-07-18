import logging

import orjson

from src.ai.tool_definitions import (
    END_CALL,
    TRANSFER_TO_HUMAN,
)
from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers.messages import MessageBuilder
from src.handlers.call_helpers.provider import send_tool_response
from src.handlers.call_helpers.state import HangupMode
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher, tool_names_from_realtime_tools

logger = logging.getLogger(__name__)


class CallToolsExecutor:
    def __init__(self, call_handler):
        self.handler = call_handler
        self.dispatcher: ToolDispatcher | None = None
        self.tool_names: frozenset[str] = frozenset()  # names of the last-built tools (for leak recovery)

    def _ensure_dispatcher(self) -> ToolDispatcher:
        # Needs call record which may not exist at __init__.
        if self.dispatcher is None:
            self.dispatcher = ToolDispatcher(
                ctx=ToolContext(
                    assistant_config=self.handler.assistant_config,
                    assistant_id=self.handler.active_assistant_id,
                    session_id=str(self.handler.call_id),
                )
            )
        return self.dispatcher

    async def build_tools_list(self) -> list:
        tools = await self._ensure_dispatcher().build_tools("realtime")
        self.tool_names = tool_names_from_realtime_tools(tools)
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

            if name == TRANSFER_TO_HUMAN.name:
                if args.get("phone_number"):
                    logger.warning(
                        f"Call {self.handler.call_id} - Transfer tool called with phone_number override; ignoring."
                    )
                phone_number = self.handler.assistant_config.forward_phone_number
                if phone_number:
                    logger.info(f"Call {self.handler.call_id} - *** TRANSFER requested ***")
                    await self.execute_transfer(phone_number)
                else:
                    logger.warning(
                        f"Call {self.handler.call_id} - Transfer requested but no forward phone number configured"
                    )
                    await self.handler.update_call_messages(
                        MessageBuilder.transfer_failed_message("Номер для переадресации не настроен.")
                    )
                return

            # Integration Hub tools dispatch before falling through to custom HTTP tools.
            tool_call_id = item.get("call_id") or item.get("id")
            integration_output = await self._ensure_dispatcher().execute_integration_tool(name or "", args)
            if integration_output is not None:
                logger.info(f"Call {self.handler.call_id} - *** INTEGRATION TOOL: {name} ***")
                await self.handler.update_call_messages(
                    MessageBuilder.tool_result_message(name or "integration", integration_output)
                )
                await self._send_tool_response(tool_call_id, name, integration_output)
                return

            mcp_output = await self._ensure_dispatcher().execute_mcp_tool(name or "", args)
            if mcp_output is not None:
                logger.info(f"Call {self.handler.call_id} - *** MCP TOOL: {name} ***")
                await self.handler.update_call_messages(MessageBuilder.tool_result_message(name or "mcp", mcp_output))
                await self._send_tool_response(tool_call_id, name, mcp_output)
                return

            await self._handle_custom_tool(name, tool_call_id, args)

        except Exception:
            logger.exception(f"Error handling tool call for call {self.handler.call_id}")

    async def execute_transfer(self, phone_number: str):
        try:
            if not phone_number.startswith("+"):
                logger.warning(f"Call {self.handler.call_id} - Transfer number should be E.164 format")

            await self.handler.update_call_messages(MessageBuilder.transfer_message(phone_number))

            if self.handler.call.call_sid:
                success = await self.handler.telephony_control.transfer_call(self.handler.call.call_sid, phone_number)

                if success:
                    logger.info(f"Call {self.handler.call_id} - Initiated transfer")
                    await self.handler.enter_monitor_mode()
                else:
                    logger.error(f"Call {self.handler.call_id} - Transfer failed")
                    await self.handler.update_call_messages(
                        MessageBuilder.transfer_failed_message("Перевод не выполнен")
                    )
            else:
                logger.error(f"Call {self.handler.call_id} - Cannot transfer: no call_sid")
                await self.handler.update_call_messages(
                    MessageBuilder.transfer_failed_message("Перевод недоступен для этого звонка")
                )

        except Exception as e:
            logger.exception(f"Error transferring call {self.handler.call_id}")
            await self.handler.update_call_messages(MessageBuilder.transfer_failed_message(str(e)))

    async def _handle_custom_tool(self, name: str, tool_call_id: str | None, args: dict):
        dispatcher = self._ensure_dispatcher()

        result = await dispatcher.execute_custom_tool(name, tool_call_id or "", args)

        if result is None:
            logger.info(f"Call {self.handler.call_id} - Custom tool '{name}' has no server configured")
            await self._send_tool_response(
                tool_call_id,
                name,
                orjson.dumps({"status": "not_configured", "message": "Tool webhook not configured."}).decode(),
            )
            return

        await self.handler.update_call_messages(
            MessageBuilder.tool_result_message(name, result.output if result.success else f"Error: {result.error}")
        )

        await self._send_tool_response(tool_call_id, name, result.output)

    async def _send_tool_response(self, tool_call_id: str | None, tool_name: str, output: str):
        await send_tool_response(
            ws=self.handler.provider_ws,
            tool_call_id=tool_call_id or "",
            tool_name=tool_name,
            output=output,
            call_id=str(self.handler.call_id),
        )
