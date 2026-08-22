import logging

import orjson

from src.enums.telephony import MessageRoleEnum
from src.handlers.call_helpers.messages import MessageBuilder

logger = logging.getLogger(__name__)

DTMF_INPUT_PREFIX = "Собеседник ввёл с клавиатуры телефона:"
DTMF_CONFIRM_STEER = "Повтори введённые цифры вслух для подтверждения и продолжай разговор."
DTMF_TERMINATION_CHAR = "#"
DTMF_INTERDIGIT_FLUSH_SECONDS = 4.0
DTMF_MAX_BUFFERED_DIGITS = 32


class CallDTMFHandler:
    def __init__(self, call_handler):
        self.handler = call_handler
        self.buffer: list[str] = []
        self.last_digit_at = 0.0

    async def handle_digit(self, digit: str, provider_ws) -> None:
        try:
            if not digit:
                return
            if not self.buffer:
                await self.handler._cp_discard_queued_playback()
                if self.handler.turn.response_in_flight:
                    self.handler.turn.condemn_response = True
            self.handler._cp_mark_activity()
            self.last_digit_at = self.handler.clock.now()

            if digit == DTMF_TERMINATION_CHAR:
                await self._flush_buffer(provider_ws)
            else:
                self.buffer.append(digit)
                if len(self.buffer) >= DTMF_MAX_BUFFERED_DIGITS:
                    await self._flush_buffer(provider_ws)

        except Exception:
            logger.exception(f"Error handling DTMF for call {self.handler.call_id}")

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

        dtmf_input = "".join(self.buffer)
        self.buffer.clear()
        logger.info(f"Call {self.handler.call_id} - DTMF input completed ({len(dtmf_input)} digits)")

        # A keypad entry IS a caller turn: it owes a reply, and the control plane must classify it like speech.
        await self.handler.update_call_messages(MessageBuilder.dtmf_input_message(dtmf_input))
        self.handler._cp_on_caller_turn()
        self.handler._launch_control_decision(list(self.handler.state.messages))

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
            await provider_ws.send(orjson.dumps(conversation_item).decode())
            await provider_ws.send(orjson.dumps({"type": "response.create"}).decode())
