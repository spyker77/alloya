import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import orjson

from src.ai.prompt_assembler import fence_tool_result
from src.enums.integration import IntegrationOutcomeStatusEnum
from src.enums.telephony import MessageContentTypeEnum, MessageRoleEnum
from src.integrations.base import IntegrationOutcome

logger = logging.getLogger(__name__)

WHISPER_PREFIX = "[УКАЗАНИЕ СУПЕРВАЙЗЕРА — не от собеседника, учти это в следующем ответе]:"
CONTEXT_PREFIX = "[КОНТЕКСТ — не от собеседника]:"
DIRECTIVE_ITEM_PREFIX = "directive_"


def provider_event(raw: str | bytes | dict) -> dict:
    return raw if isinstance(raw, dict) else orjson.loads(raw)


BLOCKED_ACTION_INSTRUCTIONS = (
    "Действие во внешней системе НЕ выполнено. Скажи собеседнику прямо, что сделать это сейчас не получилось, "
    "и объясни причину из результата инструмента. НЕ говори, что запись создана, изменена, перенесена или "
    "отменена. Не вызывай инструменты в этом ответе и не повторяй это действие."
)


UNCONFIRMED_FOLLOW_UP_INSTRUCTIONS = (
    "Сообщи только известный сейчас статус. Не утверждай, что проверка идёт или подтверждение придёт позже, "
    "и не обещай проверить или сообщить результат без отдельного подтверждённого действия именно "
    "для такой проверки или связи."
)
UNKNOWN_ACTION_INSTRUCTIONS = (
    "Результат запроса не подтверждён: действие могло выполниться. Скажи об этом прямо, не утверждай ни успех, "
    "ни отказ. Не повторяй действие и не вызывай инструменты в этом ответе. "
    "Перевод человеку предлагай только если он доступен в этом звонке. "
    "Неизвестный результат сам по себе не запускает фоновую проверку или уведомление. "
    f"{UNCONFIRMED_FOLLOW_UP_INSTRUCTIONS}"
)
ACCEPTED_ACTION_INSTRUCTIONS = (
    "Запрос принят внешней системой, но его выполнение ещё не подтверждено. Сообщи именно это: не называй "
    "запись, заказ или изменение завершённым. Не повторяй действие и не вызывай инструменты в этом ответе. "
    "Принятие запроса само по себе не запускает фоновую проверку или уведомление. "
    f"{UNCONFIRMED_FOLLOW_UP_INSTRUCTIONS}"
)
READBACK_ACTION_INSTRUCTIONS = (
    "Действие ещё не выполнено: нужно подтвердить данные с собеседником. Повтори нужные данные и спроси, "
    "всё ли верно. Не вызывай инструменты в этом ответе. После нового подтверждения собеседника можно повторить запрос."
)


def tool_outcome_command(outcome: IntegrationOutcome) -> dict:
    instructions = {
        IntegrationOutcomeStatusEnum.READ: None,
        IntegrationOutcomeStatusEnum.CONFIRMED: None,
        IntegrationOutcomeStatusEnum.ACCEPTED: ACCEPTED_ACTION_INSTRUCTIONS,
        IntegrationOutcomeStatusEnum.DECLINED: BLOCKED_ACTION_INSTRUCTIONS,
        IntegrationOutcomeStatusEnum.UNKNOWN: UNKNOWN_ACTION_INSTRUCTIONS,
        IntegrationOutcomeStatusEnum.BLOCKED: BLOCKED_ACTION_INSTRUCTIONS,
        IntegrationOutcomeStatusEnum.READBACK_REQUIRED: READBACK_ACTION_INSTRUCTIONS,
    }[outcome.status]
    if instructions is None:
        return trigger_response()
    return {"type": "response.create", "response": {"tool_choice": "none", "instructions": instructions}}


def conversation_message(role: MessageRoleEnum, content_type: MessageContentTypeEnum, text: str) -> dict:
    return {
        "type": "conversation.item.create",
        "item": {"type": "message", "role": role, "content": [{"type": content_type, "text": text}]},
    }


def context_item(text: str) -> dict:
    return conversation_message(MessageRoleEnum.USER, MessageContentTypeEnum.INPUT_TEXT, text)


@dataclass(frozen=True)
class StandingWhisper:
    text: str
    after_rows: int
    caller_turn: int


async def send_tool_response(
    ws: Any,
    tool_call_id: str,
    tool_name: str,
    outcome: IntegrationOutcome,
    label: str,
    is_current: Callable[[], bool],
    send_item: Callable[[Any, dict], Awaitable[bool]],
    request_reply: Callable[[Any, dict], Awaitable[bool]],
) -> bool:
    if not ws or not tool_call_id:
        logger.warning(f"{label} - Cannot send tool response: missing ws or call_id")
        return False

    try:
        if not is_current():
            return False
        if not await send_item(
            ws,
            {
                "type": "conversation.item.create",
                "item": {
                    "type": "function_call_output",
                    "call_id": tool_call_id,
                    "output": fence_tool_result(
                        orjson.dumps({"status": outcome.status, "result": outcome.text}).decode()
                    ),
                },
            },
        ):
            logger.warning(f"{label} - the result for {tool_name} was not sent; its reply is not requested")
            return False
        if not is_current():
            return False
        return await request_reply(ws, tool_outcome_command(outcome))
    except Exception:
        logger.exception(f"{label} - Error sending tool response for {tool_name}")
        return False


def trigger_response() -> dict:
    return {"type": "response.create"}
