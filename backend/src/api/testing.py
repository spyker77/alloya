import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/testing", tags=["testing"])


class ToolWebhookResponse(BaseModel):
    result: dict[str, Any] | str | None = None
    error: str | None = None


_mock_responses: dict[str, ToolWebhookResponse] = {}
_request_log: list[dict[str, Any]] = []


@router.post("/tools/{tool_name}")
async def mock_tool_webhook(tool_name: str, request: Request) -> dict[str, Any]:
    # Returns configured mock response if set, otherwise echoes arguments with success.
    body = await request.json()

    _request_log.append({"tool_name": tool_name, "body": body, "headers": dict(request.headers)})
    logger.info(f"Test tool webhook received: {tool_name} with args {body.get('arguments', {})}")

    if tool_name in _mock_responses:
        response = _mock_responses[tool_name]
        if response.error:
            return {"error": response.error}
        return {"result": response.result}

    return {
        "result": {
            "status": "success",
            "tool_name": tool_name,
            "received_arguments": body.get("arguments", {}),
            "message": f"Mock response for {tool_name}",
        }
    }


@router.post("/tools/{tool_name}/configure")
async def configure_mock_response(tool_name: str, response: ToolWebhookResponse) -> dict[str, str]:
    _mock_responses[tool_name] = response
    return {"status": "configured", "tool_name": tool_name}


@router.delete("/tools/{tool_name}/configure")
async def clear_mock_response(tool_name: str) -> dict[str, str]:
    _mock_responses.pop(tool_name, None)
    return {"status": "cleared", "tool_name": tool_name}


@router.get("/tools/requests")
async def get_request_log() -> list[dict[str, Any]]:
    return _request_log


@router.delete("/tools/requests")
async def clear_request_log() -> dict[str, str]:
    _request_log.clear()
    return {"status": "cleared"}


@router.post("/tools/{tool_name}/slow")
async def slow_tool_webhook(tool_name: str, request: Request, delay: float = 5.0) -> dict[str, Any]:
    _ = await request.json()
    logger.info(f"Slow tool webhook: {tool_name}, delaying {delay}s")
    await asyncio.sleep(delay)
    return {"result": {"status": "slow_success", "delay": delay}}


@router.post("/tools/{tool_name}/error")
async def error_tool_webhook(tool_name: str, request: Request, status_code: int = 500) -> JSONResponse:
    _ = await request.json()
    logger.info(f"Error tool webhook: {tool_name}, returning {status_code}")
    return JSONResponse(status_code=status_code, content={"error": f"Simulated {status_code} error"})
