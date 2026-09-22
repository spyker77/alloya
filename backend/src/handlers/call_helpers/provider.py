import asyncio
import logging
import re
from collections.abc import Callable
from typing import Any

import orjson
import websockets
from websockets.asyncio.client import ClientConnection

from src.ai.prompt_assembler import fence_tool_result, with_tool_capabilities
from src.ai.tool_call_parsing import is_unoffered_tool_error
from src.enums.integration import IntegrationOutcomeStatusEnum
from src.handlers.call_helpers.constants import REALTIME_WS
from src.handlers.call_helpers.tool_classification import ToolClassification
from src.integrations.base import IntegrationOutcome

logger = logging.getLogger(__name__)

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


def with_response_policy(command: dict, system_message: str, tools: ToolClassification) -> dict:
    response = command.get("response") or {}
    if command.get("type") != "response.create" or "instructions" not in response:
        return command
    policy = with_tool_capabilities(system_message, bool(tools.writes))
    return {
        **command,
        "response": {**response, "instructions": f"{policy}\n\n{response['instructions']}".strip()},
    }


async def send_tool_response(
    ws: Any,
    tool_call_id: str,
    tool_name: str,
    outcome: IntegrationOutcome,
    call_id: str,
    is_current: Callable[[], bool],
    system_message: str,
    tools: ToolClassification,
) -> None:
    if not ws or not tool_call_id:
        logger.warning(f"Call {call_id} - Cannot send tool response: missing ws or call_id")
        return

    try:
        if not is_current():
            return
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
        if not is_current():
            return
        command = with_response_policy(tool_outcome_command(outcome), system_message, tools)
        await ws.send(orjson.dumps(command).decode())
    except Exception:
        logger.exception(f"Call {call_id} - Error sending tool response for {tool_name}")


def trigger_response() -> dict:
    return {"type": "response.create"}
