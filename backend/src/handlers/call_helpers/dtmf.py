import logging

import orjson

from src.enums.telephony import MessageRoleEnum
from src.handlers.call_helpers.constants import DTMF
from src.handlers.call_helpers.messages import MessageBuilder

logger = logging.getLogger(__name__)


class CallDTMFHandler:
    def __init__(self, call_handler):
        self.handler = call_handler
        self.buffer: list[str] = []

    async def handle_digit(self, digit: str, provider_ws) -> None:
        try:
            if not digit:
                return

            logger.debug(f"Call {self.handler.call_id} - DTMF digit received")

            if digit == DTMF.TERMINATION_CHAR:
                await self._flush_buffer(provider_ws)
            else:
                self.buffer.append(digit)
                logger.debug(f"Call {self.handler.call_id} - DTMF buffer: {len(self.buffer)} digits")

        except Exception:
            logger.exception(f"Error handling DTMF for call {self.handler.call_id}")

    async def _flush_buffer(self, provider_ws) -> None:
        if not self.buffer:
            return

        dtmf_input = "".join(self.buffer)
        logger.info(f"Call {self.handler.call_id} - DTMF input completed ({len(dtmf_input)} digits)")

        await self.handler.update_call_messages(MessageBuilder.dtmf_input_message(dtmf_input))

        if provider_ws and provider_ws.state.name == "OPEN":
            conversation_item = {
                "type": "conversation.item.create",
                "item": {
                    "type": "message",
                    "role": MessageRoleEnum.USER,
                    "content": [
                        {
                            "type": "input_text",
                            "text": f"The user provided the following input via phone keypad: {dtmf_input}",
                        }
                    ],
                },
            }
            await provider_ws.send(orjson.dumps(conversation_item).decode())
            await provider_ws.send(orjson.dumps({"type": "response.create"}).decode())

        self.buffer.clear()
