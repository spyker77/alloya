import logging
from collections.abc import Callable

import orjson

from src.handlers.call_helpers.lines import TRANSFER_FAILED_LINE, SpokenLineEnum
from src.handlers.call_helpers.messages import MessageBuilder
from src.handlers.call_helpers.provider import send_tool_response
from src.handlers.call_helpers.response_output import ResponsePurposeEnum
from src.handlers.call_helpers.state import HeardSourceEnum
from src.handlers.call_helpers.tool_classification import NO_TOOLS, ToolClassification, classify_tools
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher
from src.integrations.base import IntegrationOutcome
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
            caller_direction=self.handler.call.direction,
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

    async def handle_tool_call(self, item: dict, origin_is_current: Callable[[], bool]) -> None:
        try:
            dispatcher = self._ensure_dispatcher()
            generation = dispatcher.generation
            ws = self.handler.provider_ws

            def is_current() -> bool:
                return (
                    dispatcher is self.dispatcher
                    and generation == dispatcher.generation
                    and ws is self.handler.provider_ws
                    and origin_is_current()
                )

            name = item.get("name") or (item.get("function") or {}).get("name")
            args_raw = item.get("arguments")

            if isinstance(args_raw, str):
                try:
                    args = orjson.loads(args_raw) if args_raw else {}
                except Exception:
                    args = None
            else:
                args = args_raw or {}

            tool_call_id = item.get("call_id") or item.get("id")
            outcome = await self.handler._cp_dispatch_off_band_tool(name or "", args, generation, is_current)
            if outcome is not None:
                if not is_current():
                    return
                if outcome.readback_missing:
                    await self.handler._cp_request_readback(name or "", args, outcome.readback_missing)
                await self._send_tool_response(tool_call_id, name, outcome, is_current)
                return

            if not is_current():
                return
            logger.warning(f"Call {self.handler.call_id} - unknown tool '{name}' — no provider claimed it")
            await self._send_tool_response(
                tool_call_id,
                name,
                IntegrationOutcome.blocked(orjson.dumps({"status": "not_available"}).decode()),
                is_current,
            )

        except Exception:
            logger.exception(f"Error handling tool call for call {self.handler.call_id}")

    async def execute_transfer(self, phone_number: str):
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
                    logger.error(f"Call {self.handler.call_id} - Transfer failed, keeping the caller")
                    await self.handler.update_call_messages(
                        MessageBuilder.transfer_failed_message("Перевод не выполнен")
                    )
                    await self.handler._cp_play_reengagement(
                        TRANSFER_FAILED_LINE,
                        HeardSourceEnum.NOTICE,
                        ResponsePurposeEnum.CONTROL,
                    )
            else:
                logger.error(f"Call {self.handler.call_id} - Cannot transfer: no call_sid")
                await self.handler.update_call_messages(
                    MessageBuilder.transfer_failed_message("Перевод недоступен для этого звонка")
                )
                await self.handler._cp_play_reengagement(
                    self.handler._cp_spoken_line(SpokenLineEnum.TRANSFER_UNAVAILABLE),
                    HeardSourceEnum.NOTICE,
                    ResponsePurposeEnum.CONTROL,
                )

        except Exception:
            logger.exception(f"Error transferring call {self.handler.call_id}")
            await self.handler.update_call_messages(
                MessageBuilder.transfer_failed_message("Не удалось выполнить перевод из-за технической ошибки")
            )
            await self.handler._cp_play_reengagement(
                self.handler._cp_spoken_line(SpokenLineEnum.TRANSFER_UNAVAILABLE),
                HeardSourceEnum.NOTICE,
                ResponsePurposeEnum.CONTROL,
            )

    async def _send_tool_response(
        self,
        tool_call_id: str | None,
        tool_name: str,
        outcome: IntegrationOutcome,
        is_current: Callable[[], bool],
    ):
        await send_tool_response(
            ws=self.handler.provider_ws,
            tool_call_id=tool_call_id or "",
            tool_name=tool_name,
            outcome=outcome,
            call_id=str(self.handler.call_id),
            is_current=is_current,
            system_message=self.handler._cp_session_policy(self.handler.system_message),
            tools=self.handler._cp_tools,
        )
