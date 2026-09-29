import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

import orjson
import websockets
from websockets.asyncio.client import ClientConnection

from src.ai.prompt_assembler import fence_tool_result
from src.ai.tool_call_parsing import is_unoffered_tool_error
from src.enums.integration import IntegrationOutcomeStatusEnum
from src.enums.telephony import MessageContentTypeEnum, MessageKindEnum, MessageRoleEnum, SpeakerEnum
from src.handlers.call_helpers.constants import REALTIME_WS
from src.handlers.call_helpers.messages import MessageInput
from src.integrations.base import IntegrationOutcome

logger = logging.getLogger(__name__)

WHISPER_PREFIX = "[УКАЗАНИЕ СУПЕРВАЙЗЕРА — не от собеседника, учти это в следующем ответе]:"
CONTEXT_PREFIX = "[КОНТЕКСТ — не от собеседника]:"
DIRECTIVE_ITEM_PREFIX = "directive_"
EMPTY_TEXT_MARKER = "Empty text"
ILLEGAL_COMMAND_MARKER = "illegal command"
RECOVERABLE_ERROR_MARKERS = ("WAITING_FOR_TOOL_RESULT", EMPTY_TEXT_MARKER, ILLEGAL_COMMAND_MARKER)
TRANSIENT_STATUS_PATTERN = re.compile(r"(?:^|[\s:])(5[0-9]{2})\s*:")


def _error_text(error: Any) -> str:
    return str(error.get("message") if isinstance(error, dict) and error.get("message") else error)


def is_recoverable_provider_error(error: Any) -> bool:
    text = _error_text(error)
    return is_unoffered_tool_error(text) or any(marker in text for marker in RECOVERABLE_ERROR_MARKERS)


def is_transient_server_error(error: Any) -> bool:
    if isinstance(error, dict) and error.get("type") == "server_error" and error.get("code") == "internal_error":
        return True
    text = _error_text(error)
    if "server_error" not in text and "Runtime error" not in text:
        return isinstance(error, dict) and error.get("type") == "server_error" and _has_transient_status(text)
    return _has_transient_status(text)


def _has_transient_status(text: str) -> bool:
    return bool(TRANSIENT_STATUS_PATTERN.search(text))


def recoverable_error_should_reprompt(error: Any) -> bool:
    return EMPTY_TEXT_MARKER in _error_text(error)


def _is_transient_connect_error(e: Exception) -> bool:
    if isinstance(e, TimeoutError):
        return False
    if isinstance(e, websockets.exceptions.InvalidStatus):
        return e.response.status_code == 429 or e.response.status_code >= 500
    return isinstance(e, OSError)


async def connect_realtime_ws(ws_url: str, ws_headers: dict) -> ClientConnection:
    for attempt in range(1, REALTIME_WS.CONNECT_ATTEMPTS + 1):
        try:
            return await websockets.connect(
                ws_url,
                additional_headers=ws_headers,
                open_timeout=REALTIME_WS.OPEN_TIMEOUT,
                ping_interval=REALTIME_WS.PING_INTERVAL,
                ping_timeout=REALTIME_WS.PING_TIMEOUT,
                close_timeout=REALTIME_WS.CLOSE_TIMEOUT,
                max_size=None,
            )
        except Exception as e:
            if attempt == REALTIME_WS.CONNECT_ATTEMPTS or not _is_transient_connect_error(e):
                raise
            logger.warning(f"Realtime session open failed (attempt {attempt}/{REALTIME_WS.CONNECT_ATTEMPTS}): {e}")
            await asyncio.sleep(REALTIME_WS.CONNECT_RETRY_BACKOFF * attempt)
    raise RuntimeError("unreachable")


BLOCKED_ACTION_INSTRUCTIONS = (
    "Действие во внешней системе НЕ выполнено. Скажи собеседнику прямо, что сделать это сейчас не получилось, "
    "и объясни причину из результата инструмента. НЕ говори, что запись создана, изменена, перенесена или "
    "отменена. Не вызывай инструменты в этом ответе и не повторяй это действие."
)


UNKNOWN_ACTION_INSTRUCTIONS = (
    "Результат запроса не подтверждён: действие могло выполниться. Скажи об этом прямо, не утверждай ни успех, "
    "ни отказ. Не повторяй действие и не вызывай инструменты в этом ответе. Предложи проверить результат с сотрудником."
)
ACCEPTED_ACTION_INSTRUCTIONS = (
    "Запрос принят внешней системой, но его выполнение ещё не подтверждено. Сообщи именно это: не называй "
    "запись, заказ или изменение завершённым. Не повторяй действие и не вызывай инструменты в этом ответе."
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


def replayed_conversation(
    rows: Sequence[MessageInput],
    whispers: Sequence[StandingWhisper],
    assistant_text_type: MessageContentTypeEnum,
    replies_before: int,
) -> list[dict]:
    due = sorted(whispers, key=lambda whisper: whisper.after_rows)
    items: list[dict] = []
    for index, row in enumerate(rows):
        while due and due[0].after_rows <= index:
            items.append(context_item(f"{WHISPER_PREFIX} {due.pop(0).text}"))
        item = replayed_row(row, assistant_text_type, index < replies_before)
        if item is not None:
            items.append(item)
    items.extend(context_item(f"{WHISPER_PREFIX} {whisper.text}") for whisper in due)
    return items


def replayed_row(row: MessageInput, assistant_text_type: MessageContentTypeEnum, reply_kept: bool) -> dict | None:
    if not row.content:
        return None
    match row.speaker, row.kind:
        case SpeakerEnum.CALLER, _:
            return conversation_message(MessageRoleEnum.USER, MessageContentTypeEnum.INPUT_TEXT, row.content)
        case SpeakerEnum.ASSISTANT, _:
            return (
                conversation_message(MessageRoleEnum.ASSISTANT, assistant_text_type, row.content)
                if reply_kept
                else None
            )
        case SpeakerEnum.SYSTEM, MessageKindEnum.WHISPER:
            return context_item(f"{WHISPER_PREFIX} {row.content}")
        case _:
            return None


@dataclass(frozen=True)
class ReplyContext:
    evidence: str | None
    directive: str | None
    request: dict


def split_reply_context(command: dict) -> ReplyContext:
    response = command.get("response") or {}
    if command.get("type") != "response.create" or not {"evidence", "instructions"} & response.keys():
        return ReplyContext(None, None, command)
    kept = {key: value for key, value in response.items() if key not in ("evidence", "instructions")}
    bare = {key: value for key, value in command.items() if key != "response"}
    request = {**bare, "response": kept} if kept else bare
    return ReplyContext(response.get("evidence"), response.get("instructions"), request)


def directive_item(directive: str, item_id: str) -> dict:
    return {
        "type": "conversation.item.create",
        "item": {
            "id": item_id,
            "type": "message",
            "role": MessageRoleEnum.USER,
            "content": [{"type": MessageContentTypeEnum.INPUT_TEXT, "text": f"{WHISPER_PREFIX} {directive}"}],
        },
    }


def withdraw_directive(item_id: str) -> dict:
    return {"type": "conversation.item.delete", "item_id": item_id}


async def send_tool_response(
    ws: Any,
    tool_call_id: str,
    tool_name: str,
    outcome: IntegrationOutcome,
    label: str,
    is_current: Callable[[], bool],
    send_directive: Callable[[Any, str], Awaitable[bool]],
    request_reply: Callable[[Any, dict], Awaitable[bool]],
) -> bool:
    if not ws or not tool_call_id:
        logger.warning(f"{label} - Cannot send tool response: missing ws or call_id")
        return False

    try:
        if not is_current():
            return False
        await ws.send(
            orjson.dumps(
                {
                    "type": "conversation.item.create",
                    "item": {
                        "type": "function_call_output",
                        "call_id": tool_call_id,
                        "output": fence_tool_result(
                            orjson.dumps({"status": outcome.status, "result": outcome.text}).decode()
                        ),
                    },
                }
            ).decode()
        )
        context = split_reply_context(tool_outcome_command(outcome))
        if context.directive is not None:
            if not is_current():
                return False
            if not await send_directive(ws, context.directive):
                logger.warning(f"{label} - the outcome rule for {tool_name} was not sent; its reply is not requested")
                return False
        if not is_current():
            return False
        return await request_reply(ws, context.request)
    except Exception:
        logger.exception(f"{label} - Error sending tool response for {tool_name}")
        return False


def trigger_response() -> dict:
    return {"type": "response.create"}
