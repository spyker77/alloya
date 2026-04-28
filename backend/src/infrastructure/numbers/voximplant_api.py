import logging
from typing import Any

import httpx
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from src.config import CONFIG
from src.services.numbers import NumberManagementError, SipAuthenticationError, SipReachabilityError

logger = logging.getLogger(__name__)

_BASE_URL = "https://api.voximplant.com/platform_api"


def _is_transient_safe(exc: BaseException) -> bool:
    # Transport errors (DNS, TCP reset, timeout) and 5xx — used for
    # idempotent reads and idempotent mutations (DELETE-style endpoints
    # that swallow "already gone" responses).
    if isinstance(exc, httpx.RequestError):
        return True
    return isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code >= 500


def _is_transient_unsafe(exc: BaseException) -> bool:
    # Transport errors only — for non-idempotent writes where a 5xx might
    # mean the server already processed the request and a retry would
    # create a duplicate. Voximplant has no idempotency keys.
    return isinstance(exc, httpx.RequestError)


class VoximplantApi:
    """Shared HTTP envelope, retry, and error mapping for the Voximplant
    Platform API. Higher-level managers (numbers, rentals, calls) call
    ``post_idempotent`` for safe reads / DELETE-style mutations and
    ``post_non_idempotent`` for create-style writes."""

    def __init__(self, http_client: httpx.AsyncClient) -> None:
        self._http_client = http_client

    async def post_idempotent(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        return await self._envelope(action, params, sender=self._send_idempotent)

    async def post_non_idempotent(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        return await self._envelope(action, params, sender=self._send_non_idempotent)

    @retry(
        retry=retry_if_exception(_is_transient_safe),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=0.5, min=0.5, max=4),
        reraise=True,
    )
    async def _send_idempotent(self, action: str, form: dict[str, str]) -> httpx.Response:
        resp = await self._http_client.post(f"{_BASE_URL}/{action}", data=form)
        if resp.status_code >= 500:
            resp.raise_for_status()  # tenacity retries
        return resp

    @retry(
        retry=retry_if_exception(_is_transient_unsafe),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=0.5, min=0.5, max=4),
        reraise=True,
    )
    async def _send_non_idempotent(self, action: str, form: dict[str, str]) -> httpx.Response:
        return await self._http_client.post(f"{_BASE_URL}/{action}", data=form)

    async def _envelope(self, action: str, params: dict[str, Any], *, sender) -> dict[str, Any]:
        form = {
            "account_id": CONFIG.VOXIMPLANT_ACCOUNT_ID,
            "api_key": CONFIG.VOXIMPLANT_API_KEY_ID,
            **{k: str(v) for k, v in params.items()},
        }
        try:
            resp = await sender(action, form)
        except httpx.ConnectError as e:
            raise SipReachabilityError(f"Cannot reach Voximplant API: {e}") from e
        except httpx.TimeoutException as e:
            raise SipReachabilityError(f"Voximplant API timed out: {e}") from e
        except httpx.HTTPStatusError as e:
            raise NumberManagementError(f"Voximplant {action} server error: HTTP {e.response.status_code}") from e

        if resp.status_code >= 400:
            raise NumberManagementError(f"Voximplant {action} client error: HTTP {resp.status_code} {resp.text[:200]}")

        data = resp.json()
        # Voximplant returns 200 OK with ``error: { code, msg }`` for
        # application-level failures.
        error = data.get("error")
        if error:
            code = error.get("code")
            msg = error.get("msg") or "Voximplant returned an error"
            if code in (401, 403):
                raise SipAuthenticationError(f"Voximplant {action} auth failure (code {code}): {msg}")
            raise NumberManagementError(f"Voximplant {action} failed (code {code}): {msg}")

        logger.info("Voximplant %s OK", action)
        return data
