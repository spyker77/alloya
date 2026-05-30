import asyncio
import hashlib
import hmac
import logging
from dataclasses import dataclass
from typing import Any

import httpx
import orjson
from tenacity import AsyncRetrying, RetryError, retry_if_exception_type, stop_after_attempt, wait_random_exponential

from src.config import CONFIG
from src.schemas.tool import CustomToolDefinition, ToolExecutionRequest, ToolServer
from src.utils.ssrf import UnsafeUrlError, assert_safe_url
from src.utils.time_utils import utcnow, utcnow_iso

logger = logging.getLogger(__name__)

TOOL_EXECUTION_MAX_RETRIES = 2  # fewer retries than webhooks since this is real-time
TOOL_DEFAULT_TIMEOUT = 10.0
TOOL_MIN_WAIT = 0.5
TOOL_MAX_WAIT = 2.0


@dataclass(frozen=True)
class ToolExecutionResult:
    success: bool
    output: str  # JSON string to return to OpenAI
    attempts: int
    status_code: int | None = None
    error: str | None = None
    latency_ms: float | None = None


class CustomToolService:
    def __init__(self, secret_key: str | None = None):
        self.secret_key = secret_key or CONFIG.SECRET_KEY

    def compute_signature(self, payload: dict[str, Any]) -> str:
        payload_bytes = orjson.dumps(payload, option=orjson.OPT_SORT_KEYS)
        signature = hmac.new(self.secret_key.encode(), payload_bytes, hashlib.sha256).hexdigest()
        return f"sha256={signature}"

    @staticmethod
    def parse_tool_definition(tool_dict: dict[str, Any]) -> CustomToolDefinition | None:
        try:
            tool = CustomToolDefinition.model_validate(tool_dict)
            if tool.server is None:
                return None
            return tool
        except Exception as e:
            logger.warning(f"Failed to parse tool definition: {e}")
            return None

    @staticmethod
    def find_tool_config(tool_name: str, tools: list[dict[str, Any]]) -> CustomToolDefinition | None:
        for tool_dict in tools:
            if tool_dict.get("type") == "function":
                func = tool_dict.get("function", {})
                if func.get("name") == tool_name:
                    return CustomToolService.parse_tool_definition(tool_dict)
        return None

    async def execute(
        self,
        tool_name: str,
        tool_call_id: str,
        arguments: dict[str, Any],
        server: ToolServer,
        call_id: str,
    ) -> ToolExecutionResult:
        # SSRF guard: a user-supplied webhook URL must be public https (no internal/metadata targets).
        try:
            await asyncio.to_thread(assert_safe_url, server.url)
        except UnsafeUrlError as e:
            logger.warning(f"Tool {tool_name} blocked — unsafe URL for call {call_id}: {e}")
            return ToolExecutionResult(
                success=False,
                output=orjson.dumps({"error": "Tool URL is not allowed"}).decode(),
                attempts=0,
                error=str(e),
            )

        request_payload = ToolExecutionRequest(
            call_id=call_id,
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            arguments=arguments,
            timestamp=utcnow_iso(),
        )
        payload_dict = request_payload.model_dump()
        signature = self.compute_signature(payload_dict)

        headers = {
            "Content-Type": "application/json",
            "User-Agent": "Alloya-Tool/1.0",
            "X-Tool-Signature": signature,
            **server.headers,
        }

        attempts = 0
        last_status_code = None
        last_error = None
        start_time = utcnow()

        try:
            async with httpx.AsyncClient(timeout=server.timeout_seconds) as client:
                async for attempt in AsyncRetrying(
                    stop=stop_after_attempt(TOOL_EXECUTION_MAX_RETRIES),
                    wait=wait_random_exponential(min=TOOL_MIN_WAIT, max=TOOL_MAX_WAIT),
                    retry=retry_if_exception_type((httpx.TimeoutException, httpx.RequestError)),
                    reraise=True,
                ):
                    with attempt:
                        attempts = attempt.retry_state.attempt_number

                        response = await client.post(server.url, json=payload_dict, headers=headers)
                        last_status_code = response.status_code

                        latency_ms = (utcnow() - start_time).total_seconds() * 1000

                        if response.status_code >= 400:
                            last_error = f"HTTP {response.status_code}"
                            if response.status_code < 500:
                                # 4xx — don't retry.
                                logger.warning(
                                    f"Tool {tool_name} rejected (status={response.status_code}) for call {call_id}"
                                )
                                return ToolExecutionResult(
                                    success=False,
                                    output=orjson.dumps(
                                        {"error": f"Tool server error: {response.status_code}"}
                                    ).decode(),
                                    attempts=attempts,
                                    status_code=response.status_code,
                                    error=last_error,
                                    latency_ms=latency_ms,
                                )
                            # 5xx — retry.
                            raise httpx.RequestError(f"Server error: {response.status_code}")

                        try:
                            response_data = response.json()
                            result = response_data.get("result", response_data)
                            error = response_data.get("error")

                            if error:
                                logger.warning(f"Tool {tool_name} returned error for call {call_id}: {error}")
                                return ToolExecutionResult(
                                    success=False,
                                    output=orjson.dumps({"error": error}).decode(),
                                    attempts=attempts,
                                    status_code=response.status_code,
                                    error=error,
                                    latency_ms=latency_ms,
                                )

                            output = orjson.dumps(result).decode() if isinstance(result, dict) else str(result)

                            logger.info(
                                f"Tool {tool_name} executed successfully for call {call_id} (latency={latency_ms:.0f}ms)"
                            )
                            return ToolExecutionResult(
                                success=True,
                                output=output,
                                attempts=attempts,
                                status_code=response.status_code,
                                latency_ms=latency_ms,
                            )

                        except orjson.JSONDecodeError:
                            output = response.text
                            logger.info(
                                f"Tool {tool_name} returned non-JSON response for call {call_id} "
                                f"(latency={latency_ms:.0f}ms)"
                            )
                            return ToolExecutionResult(
                                success=True,
                                output=output,
                                attempts=attempts,
                                status_code=response.status_code,
                                latency_ms=latency_ms,
                            )

        except RetryError:
            latency_ms = (utcnow() - start_time).total_seconds() * 1000
            last_error = f"Max retries exceeded after {attempts} attempts"
            logger.error(f"Tool {tool_name} failed after {attempts} attempts for call {call_id}")
        except httpx.TimeoutException:
            latency_ms = (utcnow() - start_time).total_seconds() * 1000
            last_error = f"Timeout after {server.timeout_seconds}s"
            logger.error(f"Tool {tool_name} timed out for call {call_id}")
        except httpx.RequestError as e:
            latency_ms = (utcnow() - start_time).total_seconds() * 1000
            last_error = str(e)
            logger.exception(f"Tool {tool_name} request error for call {call_id}")

        return ToolExecutionResult(
            success=False,
            output=orjson.dumps({"error": last_error or "Unknown error"}).decode(),
            attempts=attempts,
            status_code=last_status_code,
            error=last_error,
            latency_ms=latency_ms,
        )


def get_custom_tool_service() -> CustomToolService:
    return CustomToolService()
