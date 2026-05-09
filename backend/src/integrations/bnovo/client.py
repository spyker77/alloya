import logging
from typing import Any

import httpx

from src.integrations.base import (
    IntegrationAuthError,
    IntegrationConfigError,
    IntegrationNotFoundError,
    IntegrationRateLimitError,
    IntegrationTransientError,
)
from src.integrations.token_cache import cache_token, get_cached_token, invalidate_cached_token

logger = logging.getLogger(__name__)


DEFAULT_TIMEOUT_SECONDS = 8.0
DEFAULT_RETRIES = 2
DEFAULT_BASE_URL = "https://api.pms.bnovo.ru"

TOKEN_CACHE_PROVIDER = "bnovo"
TOKEN_CACHE_TTL_SECONDS = 23 * 60 * 60  # provider TTL is 24h; 1h headroom for skew/in-flight


class BnovoClient:
    def __init__(
        self,
        account_id: int,
        api_password: str,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not account_id:
            raise IntegrationConfigError("Bnovo account id is required")
        if not api_password:
            raise IntegrationConfigError("Bnovo api password is required")
        self._account_id = int(account_id)
        self._api_password = api_password
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._transport = transport
        self._access_token: str | None = None

    @property
    def base_url(self) -> str:
        return self._base_url

    @property
    def account_id(self) -> int:
        return self._account_id

    @property
    def access_token(self) -> str | None:
        return self._access_token

    @property
    def _cache_credential(self) -> str:
        return f"{self._account_id}:{self._api_password}"

    async def _ensure_token(self) -> str:
        if self._access_token:
            return self._access_token
        cached = await get_cached_token(TOKEN_CACHE_PROVIDER, self._cache_credential)
        if cached:
            self._access_token = cached
            return cached
        async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as http:
            try:
                response = await http.post(
                    f"{self._base_url}/api/v1/auth",
                    json={"id": self._account_id, "password": self._api_password},
                    headers={"Accept": "application/json", "Content-Type": "application/json"},
                )
            except httpx.HTTPError as e:
                raise IntegrationTransientError(f"Bnovo auth network failure: {e}") from e

        if response.status_code in (401, 403, 404):
            raise IntegrationAuthError(f"Bnovo rejected credentials ({response.status_code}): {response.text[:300]}")
        if response.status_code == 429:
            retry_after = _parse_retry_after(response.headers.get("Retry-After"))
            raise IntegrationRateLimitError("Bnovo auth rate limit hit", retry_after_seconds=retry_after)
        if response.status_code >= 500:
            raise IntegrationTransientError(f"Bnovo auth server error ({response.status_code}): {response.text[:300]}")
        if response.status_code >= 400:
            raise IntegrationConfigError(f"Bnovo auth rejected request ({response.status_code}): {response.text[:300]}")

        try:
            payload = response.json()
        except ValueError as e:
            raise IntegrationTransientError(f"Bnovo auth returned non-JSON body: {e}") from e

        data = payload.get("data") if isinstance(payload, dict) else None
        token = data.get("access_token") if isinstance(data, dict) else None
        if not token:
            raise IntegrationAuthError(f"Bnovo /auth response missing access_token: {payload!r}")
        self._access_token = str(token)
        await cache_token(TOKEN_CACHE_PROVIDER, self._cache_credential, self._access_token, TOKEN_CACHE_TTL_SECONDS)
        return self._access_token

    async def _drop_token_caches(self) -> None:
        self._access_token = None
        await invalidate_cached_token(TOKEN_CACHE_PROVIDER, self._cache_credential)

    def _headers(self, token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}", "Accept": "application/json"}

    async def _request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        json_body: Any | None = None,
    ) -> Any:
        token = await self._ensure_token()
        url = f"{self._base_url}{path}"

        last_exc: Exception | None = None
        attempts = DEFAULT_RETRIES if method.upper() == "GET" else 1
        for attempt in range(attempts):
            try:
                async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as http:
                    response = await http.request(
                        method,
                        url,
                        params=params,
                        json=json_body,
                        headers=self._headers(token),
                    )
            except httpx.TimeoutException as e:
                last_exc = e
                logger.warning(f"bnovo_timeout: method={method} path={path} attempt={attempt + 1}")
                continue
            except httpx.HTTPError as e:
                last_exc = e
                logger.warning(f"bnovo_http_error: method={method} path={path} err={e}")
                continue

            try:
                return self._handle_response(method, path, response)
            except IntegrationAuthError:
                await self._drop_token_caches()
                raise

        raise IntegrationTransientError(f"Bnovo network failure for {method} {path}: {last_exc}")

    def _handle_response(self, method: str, path: str, response: httpx.Response) -> Any:
        status = response.status_code
        body_text = response.text[:500]

        if 200 <= status < 300:
            if status == 204 or not response.content:
                return None
            try:
                return response.json()
            except ValueError as e:
                raise IntegrationTransientError(f"Bnovo returned non-JSON body: {e}") from e

        if status in (401, 403):
            # Token may have expired mid-call: drop the cache so the next
            # method on this instance re-authenticates against /auth.
            self._access_token = None
            raise IntegrationAuthError(f"Bnovo rejected credentials ({status}): {body_text}")
        if status == 404:
            raise IntegrationNotFoundError(f"Bnovo resource not found: {method} {path}")
        if status == 429:
            retry_after = _parse_retry_after(response.headers.get("Retry-After"))
            raise IntegrationRateLimitError("Bnovo rate limit hit", retry_after_seconds=retry_after)
        if 400 <= status < 500:
            raise IntegrationConfigError(f"Bnovo rejected request ({status}): {body_text}")
        raise IntegrationTransientError(f"Bnovo server error ({status}): {body_text}")

    async def list_bookings(
        self,
        date_from: str,
        date_to: str,
        data_type: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"date_from": date_from, "date_to": date_to, "limit": limit, "offset": offset}
        if data_type:
            params["data_type"] = data_type
        data = await self._request("GET", "/api/v1/bookings", params=params)
        if not isinstance(data, dict):
            return {"bookings": [], "meta": {}}
        envelope = data.get("data") or {}
        return envelope if isinstance(envelope, dict) else {"bookings": [], "meta": {}}

    async def list_room_type_availability(self, date_from: str, date_to: str) -> dict[str, Any]:
        data = await self._request(
            "GET",
            "/api/v1/availability/roomtypes",
            params={"date_from": date_from, "date_to": date_to},
        )
        if not isinstance(data, dict):
            return {}
        envelope = data.get("data") or {}
        return envelope if isinstance(envelope, dict) else {}

    async def list_room_types(self, limit: int = 30, offset: int = 0) -> list[dict[str, Any]]:
        data = await self._request("GET", "/api/v1/roomtypes", params={"limit": limit, "offset": offset})
        if not isinstance(data, dict):
            return []
        envelope = data.get("data") or {}
        if not isinstance(envelope, dict):
            return []
        room_types = envelope.get("room_types") or []
        return [rt for rt in room_types if isinstance(rt, dict)]


def _parse_retry_after(value: str | None) -> int | None:
    if not value:
        return None
    try:
        return max(0, int(value))
    except TypeError, ValueError:
        return None
