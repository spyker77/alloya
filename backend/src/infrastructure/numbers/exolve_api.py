import logging
from typing import Any

import httpx2
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from src.config import CONFIG
from src.services.numbers import NumberManagementError, SipAuthenticationError, SipReachabilityError

logger = logging.getLogger(__name__)

API_ROOT = "https://api.exolve.ru"
NUMBER_BASE_URL = f"{API_ROOT}/number"
BRANDED_CALL_BASE_URL = f"{API_ROOT}/branded-call"


def _is_transient_safe(exc: BaseException) -> bool:
    if isinstance(exc, httpx2.RequestError):
        return True
    return isinstance(exc, httpx2.HTTPStatusError) and exc.response.status_code >= 500


def _is_transient_unsafe(exc: BaseException) -> bool:
    return isinstance(exc, httpx2.RequestError)


class ExolveApi:
    def __init__(self, http_client: httpx2.AsyncClient, base_url: str) -> None:
        self._http_client = http_client
        self._base_url = base_url

    async def post_idempotent(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        return await self._envelope(path, body, sender=self._send_idempotent)

    async def post_non_idempotent(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        return await self._envelope(path, body, sender=self._send_non_idempotent)

    @retry(
        retry=retry_if_exception(_is_transient_safe),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=0.5, min=0.5, max=4),
        reraise=True,
    )
    async def _send_idempotent(self, path: str, body: dict[str, Any]) -> httpx2.Response:
        resp = await self._http_client.post(f"{self._base_url}/{path}", json=body, headers=self._headers())
        if resp.status_code >= 500:
            resp.raise_for_status()
        return resp

    @retry(
        retry=retry_if_exception(_is_transient_unsafe),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=0.5, min=0.5, max=4),
        reraise=True,
    )
    async def _send_non_idempotent(self, path: str, body: dict[str, Any]) -> httpx2.Response:
        return await self._http_client.post(f"{self._base_url}/{path}", json=body, headers=self._headers())

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {CONFIG.EXOLVE_API_TOKEN}"}

    async def _envelope(self, path: str, body: dict[str, Any], sender) -> dict[str, Any]:
        try:
            resp = await sender(path, body)
        except httpx2.ConnectError as e:
            raise SipReachabilityError(f"Cannot reach Exolve API: {e}") from e
        except httpx2.TimeoutException as e:
            raise SipReachabilityError(f"Exolve API timed out: {e}") from e
        except httpx2.HTTPStatusError as e:
            raise NumberManagementError(
                f"Exolve {path} server error: HTTP {e.response.status_code}",
                status_code=e.response.status_code,
            ) from e

        if resp.status_code in (401, 403):
            raise SipAuthenticationError(f"Exolve {path} auth failure: HTTP {resp.status_code}")
        if resp.status_code >= 400:
            raise NumberManagementError(
                f"Exolve {path} client error: HTTP {resp.status_code} {resp.text[:200]}",
                status_code=resp.status_code,
            )

        return resp.json() if resp.content else {}
