import asyncio
import logging
from typing import Any

import orjson
import websockets
from websockets.asyncio.client import ClientConnection

from src.ai.prompt_assembler import fence_tool_result
from src.ai.tool_call_parsing import is_unoffered_tool_error
from src.handlers.call_helpers.constants import REALTIME_WS

logger = logging.getLogger(__name__)

# Yandex realtime transiently rejects an empty model turn with "INVALID_ARGUMENT: Empty text" — a benign
# server-side hiccup, not a protocol failure; dropping the turn and continuing beats hard-killing the session.
EMPTY_TEXT_MARKER = "Empty text"  # an empty model turn produced nothing → re-prompt for a real answer
RECOVERABLE_ERROR_MARKERS = ("WAITING_FOR_TOOL_RESULT", EMPTY_TEXT_MARKER)
GREETING_INSTRUCTION_PREFIX = "Скажи дословно следующее и больше ничего:\n\n"


def _error_text(error: Any) -> str:
    return str(error.get("message") if isinstance(error, dict) and error.get("message") else error)


def is_recoverable_provider_error(error: Any) -> bool:
    text = _error_text(error)
    return is_unoffered_tool_error(text) or any(marker in text for marker in RECOVERABLE_ERROR_MARKERS)


def recoverable_error_should_reprompt(error: Any) -> bool:
    return EMPTY_TEXT_MARKER in _error_text(error)


def _is_transient_connect_error(e: Exception) -> bool:
    if isinstance(e, TimeoutError):
        return False  # a full OPEN_TIMEOUT stall is not a blip — fail fast, the carrier leg is live and billing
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
                max_size=None,  # realtime audio frames can exceed the 1 MB default → 1009 kills the session
            )
        except Exception as e:
            if attempt == REALTIME_WS.CONNECT_ATTEMPTS or not _is_transient_connect_error(e):
                raise
            logger.warning(f"Realtime session open failed (attempt {attempt}/{REALTIME_WS.CONNECT_ATTEMPTS}): {e}")
            await asyncio.sleep(REALTIME_WS.CONNECT_RETRY_BACKOFF * attempt)
    raise RuntimeError("unreachable")


async def send_tool_response(
    ws: Any,
    tool_call_id: str,
    tool_name: str,
    output: str,
    call_id: str,
) -> None:
    if not ws or not tool_call_id:
        logger.warning(f"Call {call_id} - Cannot send tool response: missing ws or call_id")
        return

    try:
        await ws.send(
            orjson.dumps(
                {
                    "type": "conversation.item.create",
                    "item": {
                        "type": "function_call_output",
                        "call_id": tool_call_id,
                        "output": fence_tool_result(output),
                    },
                }
            ).decode()
        )
        await ws.send(orjson.dumps({"type": "response.create"}).decode())
    except Exception:
        logger.exception(f"Call {call_id} - Error sending tool response for {tool_name}")


def greeting_response_create(message: str) -> dict:
    return {"type": "response.create", "response": {"instructions": f"{GREETING_INSTRUCTION_PREFIX}{message}"}}
