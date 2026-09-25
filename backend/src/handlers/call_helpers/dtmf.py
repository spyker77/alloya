import logging

import orjson

from src.enums.telephony import MessageRoleEnum, TurnPlacementEnum
from src.handlers.call_helpers.messages import MessageBuilder

logger = logging.getLogger(__name__)

DTMF_INPUT_PREFIX = "Собеседник ввёл с клавиатуры телефона:"
DTMF_CONFIRM_STEER = "Повтори введённые цифры вслух для подтверждения и продолжай разговор."
DTMF_TERMINATION_CHAR = "#"
DTMF_INTERDIGIT_FLUSH_SECONDS = 4.0
DTMF_MAX_BUFFERED_DIGITS = 32
DTMF_CONFIRMING_DIGIT = 2


class CallDTMFHandler:
    def __init__(self, call_handler):
        self.handler = call_handler
        self.buffer: list[str] = []
        self.last_digit_at = 0.0
        self.floor_taken = False

    async def handle_digit(self, digit: str, provider_ws) -> None:
        try:
            if not digit or self.handler.state.monitoring or self.handler._cp_call_over:
                return
            terminating = digit == DTMF_TERMINATION_CHAR
            if terminating and not self.buffer:
                return
            self.handler._cp_mark_activity()
            self.last_digit_at = self.handler.clock.now()
            if terminating:
                await self._take_the_floor()
                await self._flush_buffer(provider_ws)
                return
            self.buffer.append(digit)
            if len(self.buffer) == DTMF_CONFIRMING_DIGIT:
                await self._take_the_floor()
            if len(self.buffer) >= DTMF_MAX_BUFFERED_DIGITS:
                await self._flush_buffer(provider_ws)

        except Exception:
            logger.exception(f"Error handling DTMF for call {self.handler.call_id}")

    async def _take_the_floor(self) -> None:
        if self.floor_taken:
            return
        self.floor_taken = True
        self.handler._cp_on_caller_speech()
        if self.handler.turn.response_in_flight:
            self.handler.turn.condemn_response = True
        await self.handler._cp_supersede_playback()

    async def tick(self, provider_ws) -> None:
        if not self.buffer:
            return
        if self.handler.clock.now() - self.last_digit_at < DTMF_INTERDIGIT_FLUSH_SECONDS:
            return
        try:
            await self._flush_buffer(provider_ws)
        except Exception:
            logger.exception(f"Error flushing DTMF for call {self.handler.call_id}")

    async def _flush_buffer(self, provider_ws) -> None:
        if not self.buffer:
            return
        if not self.floor_taken:
            logger.info(
                f"Call {self.handler.call_id} - lone keypress {self.buffer[0]!r} ignored as an accidental touch"
            )
            self.buffer.clear()
            return

        dtmf_input = "".join(self.buffer)
        self.buffer.clear()
        self.floor_taken = False
        logger.info(f"Call {self.handler.call_id} - DTMF input completed ({len(dtmf_input)} digits)")

        await self.handler.update_call_messages(MessageBuilder.dtmf_input_message(dtmf_input))
        self.handler._cp_on_caller_turn()
        self.handler._launch_control_decision(list(self.handler.state.messages), TurnPlacementEnum.NEW_TURN)

        if provider_ws and provider_ws.state.name == "OPEN":
            conversation_item = {
                "type": "conversation.item.create",
                "item": {
                    "type": "message",
                    "role": MessageRoleEnum.USER,
                    "content": [
                        {
                            "type": "input_text",
                            "text": f"{DTMF_INPUT_PREFIX} {dtmf_input}. {DTMF_CONFIRM_STEER}",
                        }
                    ],
                },
            }
            async with self.handler._cp_sending():
                await self.handler._cp_withdraw_directives(provider_ws)
                await provider_ws.send(orjson.dumps(conversation_item).decode())
                await self.handler._cp_send_provider_sequence(provider_ws, {"type": "response.create"})
