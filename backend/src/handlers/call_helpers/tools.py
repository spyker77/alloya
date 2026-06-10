import logging

import orjson

from src.ai.prompt_assembler import TRANSFER_LIMIT_MESSAGE
from src.ai.tool_definitions import (
    END_CALL,
    SCHEDULE_CALLBACK,
    SEND_NOTIFICATION_EMAIL,
    TRANSFER_TO_ASSISTANT_NAME,
    TRANSFER_TO_HUMAN,
)
from src.enums.campaign import ScheduleTypeEnum
from src.enums.telephony import CallDirectionEnum, CallStatusEnum, SpeakerEnum
from src.handlers.call_helpers.constants import MAX_TRANSFERS_PER_CALL
from src.handlers.call_helpers.messages import MessageBuilder
from src.handlers.call_helpers.provider import send_tool_response
from src.handlers.call_helpers.state import ClosingKind, PendingClosing
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher, tool_names_from_realtime_tools
from src.infrastructure.db import db_context
from src.models.call import Call
from src.services.call import CallService
from src.taskiq.tasks.email import send_notification_email_task
from src.utils.time_utils import from_iso, utcnow

logger = logging.getLogger(__name__)


FAREWELL_INSTRUCTION = (
    "Скажи короткое тёплое прощание (например: «Спасибо за звонок. Всего доброго!») и больше ничего. "
    "Не вызывай никаких инструментов."
)
TRANSFER_HOLD_INSTRUCTION = (
    "Скажи коротко, что соединяешь собеседника с оператором, и попроси оставаться на линии. "
    "Не вызывай никаких инструментов."
)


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
        tools = await self._ensure_dispatcher().build_tools("realtime", include_twilio_tools=True)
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
                await self.handler.arm_closing(FAREWELL_INSTRUCTION, PendingClosing(kind=ClosingKind.HANGUP))
                return

            if name == TRANSFER_TO_HUMAN.name:
                if args.get("phone_number"):
                    logger.warning(
                        f"Call {self.handler.call_id} - Transfer tool called with phone_number override; ignoring."
                    )
                phone_number = self.handler.assistant_config.forward_phone_number
                if phone_number:
                    logger.info(f"Call {self.handler.call_id} - *** TRANSFER requested ***")
                    await self.handler.arm_closing(
                        TRANSFER_HOLD_INSTRUCTION,
                        PendingClosing(
                            kind=ClosingKind.TRANSFER,
                            phone=phone_number,
                        ),
                    )
                else:
                    logger.warning(
                        f"Call {self.handler.call_id} - Transfer requested but no forward phone number configured"
                    )
                    await self.handler.update_call_messages(
                        MessageBuilder.transfer_failed_message("Номер для переадресации не настроен.")
                    )
                return

            if name == TRANSFER_TO_ASSISTANT_NAME:
                tool_call_id = item.get("call_id") or item.get("id")
                output = await self._handle_assistant_handoff(args)
                await self.handler.update_call_messages(MessageBuilder.tool_result_message(name, output))
                await self._send_tool_response(tool_call_id, name, output)
                return

            if name == SCHEDULE_CALLBACK.name:
                callback_dt = args.get("datetime")
                if callback_dt:
                    logger.info(f"Call {self.handler.call_id} - *** SCHEDULE_CALLBACK: {callback_dt} ***")
                    tool_call_id = item.get("call_id") or item.get("id")
                    output = await self._handle_schedule_callback(callback_dt, args.get("notes"))
                    await self.handler.update_call_messages(MessageBuilder.tool_result_message(name, output))
                    await self._send_tool_response(tool_call_id, name, output)
                return

            if name == SEND_NOTIFICATION_EMAIL.name:
                to_email = args.get("to")
                subject = args.get("subject")
                body = args.get("body")
                if to_email and subject and body:
                    logger.info(f"Call {self.handler.call_id} - *** SEND_NOTIFICATION_EMAIL to {to_email} ***")
                    tool_call_id = item.get("call_id") or item.get("id")
                    output = await self._handle_send_notification_email(to_email, subject, body)
                    await self.handler.update_call_messages(MessageBuilder.tool_result_message(name, output))
                    await self._send_tool_response(tool_call_id, name, output)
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
                    await self.handler.request_hangup()
                else:
                    logger.error(f"Call {self.handler.call_id} - Transfer failed")
                    await self.handler.update_call_messages(
                        MessageBuilder.transfer_failed_message("Перевод не выполнен")
                    )
            else:
                logger.error(f"Call {self.handler.call_id} - Cannot transfer: no call_sid")

        except Exception as e:
            logger.exception(f"Error transferring call {self.handler.call_id}")
            await self.handler.update_call_messages(MessageBuilder.transfer_failed_message(str(e)))

    async def _handle_assistant_handoff(self, args: dict) -> str:
        handler = self.handler
        target_name = (args.get("target") or "").strip()
        teammate = next(
            (
                t
                for t in handler.assistant_config.teammates
                if t.name == target_name and t.assistant_id != handler.active_assistant_id
            ),
            None,
        )
        if teammate is None:
            return "Не удалось перевести: такого специалиста нет в команде."
        if handler.transfer_count >= MAX_TRANSFERS_PER_CALL:
            return TRANSFER_LIMIT_MESSAGE

        async with db_context() as db:
            target_config = await CallService(db).load_assistant_config(
                teammate.assistant_id, handler.assistant_config.workspace_id
            )
        if target_config is None or target_config.team_id != handler.assistant_config.team_id:
            return "Этот специалист сейчас недоступен."

        await handler.swap_active_assistant(target_config)
        handler.transfer_count += 1
        logger.info(f"Call {handler.call_id} - *** TRANSFER_TO_ASSISTANT -> {target_config.name} ***")
        return f"Разговор передан специалисту: {target_config.name}."

    async def _handle_schedule_callback(self, callback_datetime_str: str, notes: str | None) -> str:
        # Mirrors OutcomeRouter._action_schedule_callback, but triggered in-call
        # by the AI rather than post-call by the outcome router.
        try:
            try:
                callback_dt = from_iso(callback_datetime_str)
            except ValueError:
                return f"Неверный формат даты и времени: {callback_datetime_str}. Используйте формат ISO 8601."

            if callback_dt <= utcnow():
                return "Время обратного звонка должно быть в будущем."

            call = self.handler.call

            # Inbound: swap numbers so the follow-up dials the original caller.
            if call.direction == CallDirectionEnum.INCOMING:
                called_number = call.outgoing_number
                outgoing_number = call.called_number
            else:
                called_number = call.called_number
                outgoing_number = call.outgoing_number

            # Propagate notes via call_variables (never mutate the parent's in place).
            variables = dict(call.call_variables or {})
            if notes:
                variables["callback_notes"] = notes

            async with db_context() as db:
                callback_call = Call(
                    direction=CallDirectionEnum.OUTGOING,
                    called_number=called_number,
                    outgoing_number=outgoing_number,
                    workspace_id=call.workspace_id,
                    assistant_id=call.assistant_id,
                    team_id=call.team_id,
                    assistant_config=call.assistant_config,
                    campaign_id=call.campaign_id,
                    call_variables=variables,
                    parent_call_id=call.id,
                    retry_count=0,
                    phone_number_id=call.phone_number_id,
                    schedule_type=ScheduleTypeEnum.SCHEDULED,
                    scheduled_at=callback_dt,
                    status=CallStatusEnum.SCHEDULED,
                    currency=call.currency,
                )
                db.add(callback_call)
                await db.commit()

            formatted = callback_dt.strftime("%Y-%m-%d %H:%M")
            logger.info(f"Call {self.handler.call_id} - Callback scheduled for {formatted}")
            return f"Обратный звонок успешно запланирован на {formatted}."

        except Exception as e:
            logger.exception(f"Call {self.handler.call_id} - Failed to schedule callback")
            return f"Не удалось запланировать обратный звонок: {e}"

    async def _handle_send_notification_email(self, to: str, subject: str, body: str) -> str:
        # Non-blocking: enqueues via TaskIQ so the caller experiences no silence during delivery.
        try:
            await send_notification_email_task.kiq(to, subject, body)
            logger.info(f"Call {self.handler.call_id} - Notification email queued for {to}")
            return f"Письмо скоро будет отправлено на {to}."

        except Exception as e:
            logger.exception(f"Call {self.handler.call_id} - Failed to queue notification email")
            return f"Не удалось отправить письмо: {e}"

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
