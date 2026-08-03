import logging
from typing import Any

import httpx2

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
DEFAULT_BASE_URL = "https://api-ru.iiko.services/api/1"

TOKEN_CACHE_PROVIDER = "iiko"
TOKEN_CACHE_TTL_SECONDS = 50 * 60  # provider TTL is 1h; 10min headroom for skew/in-flight

RETRY_PATHS = ("/access_token", "/organizations")
CONSENT_STATUS_UNKNOWN = 0


class IikoCloudClient:
    def __init__(
        self,
        api_login: str,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        clean_login = (api_login or "").strip()
        if not clean_login:
            raise IntegrationConfigError("iiko apiLogin is required")
        self._api_login = clean_login
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._transport = transport
        self._access_token: str | None = None

    @property
    def base_url(self) -> str:
        return self._base_url

    @property
    def access_token(self) -> str | None:
        return self._access_token

    async def _ensure_token(self) -> str:
        if self._access_token:
            return self._access_token
        cached = await get_cached_token(TOKEN_CACHE_PROVIDER, self._api_login)
        if cached:
            self._access_token = cached
            return cached
        data = await self._raw_post("/access_token", body={"apiLogin": self._api_login}, with_auth=False)
        if not isinstance(data, dict) or not data.get("token"):
            raise IntegrationAuthError(f"iiko /access_token returned no token: {data!r}")
        token = str(data["token"])
        self._access_token = token
        await cache_token(TOKEN_CACHE_PROVIDER, self._api_login, token, TOKEN_CACHE_TTL_SECONDS)
        return token

    async def _drop_token_caches(self) -> None:
        self._access_token = None
        await invalidate_cached_token(TOKEN_CACHE_PROVIDER, self._api_login)

    def _headers(self, token: str | None) -> dict[str, str]:
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    async def _raw_post(self, path: str, body: dict[str, Any] | None = None, with_auth: bool = True) -> Any:
        url = f"{self._base_url}{path}"
        token = await self._ensure_token() if with_auth else None

        last_exc: Exception | None = None
        attempts = DEFAULT_RETRIES if path in RETRY_PATHS else 1
        for attempt in range(attempts):
            try:
                async with httpx2.AsyncClient(timeout=self._timeout, transport=self._transport) as http:
                    response = await http.post(url, json=body or {}, headers=self._headers(token))
            except httpx2.TimeoutException as e:
                last_exc = e
                logger.warning(f"iiko_timeout: path={path} attempt={attempt + 1}")
                continue
            except httpx2.HTTPError as e:
                last_exc = e
                logger.warning(f"iiko_http_error: path={path} err={e}")
                continue

            if response.status_code == 408 and attempt + 1 < attempts:
                last_exc = IntegrationTransientError(f"iiko upstream timeout on POST {path}")
                logger.warning(f"iiko_upstream_timeout: path={path} attempt={attempt + 1}")
                continue

            try:
                return self._handle_response(path, response)
            except IntegrationAuthError:
                await self._drop_token_caches()
                raise

        raise IntegrationTransientError(f"iiko network failure for POST {path}: {last_exc}")

    def _handle_response(self, path: str, response: httpx2.Response) -> Any:
        status = response.status_code
        body_text = response.text[:500]

        if 200 <= status < 300:
            if status == 204 or not response.content:
                return None
            try:
                return response.json()
            except ValueError as e:
                raise IntegrationTransientError(f"iiko returned non-JSON body: {e}") from e

        if status in (401, 403):
            self._access_token = None  # async caller (_raw_post) drops the Redis cache
            raise IntegrationAuthError(f"iiko rejected credentials ({status}): {body_text}")
        if status == 404:
            raise IntegrationNotFoundError(f"iiko resource not found: POST {path}")
        if status == 408:
            raise IntegrationTransientError(f"iiko upstream timeout ({status}): {body_text}")
        if status == 429:
            retry_after = _parse_retry_after(response.headers.get("Retry-After"))
            raise IntegrationRateLimitError("iiko rate limit hit", retry_after_seconds=retry_after)
        if 400 <= status < 500:
            raise IntegrationConfigError(f"iiko rejected request ({status}): {body_text}")
        raise IntegrationTransientError(f"iiko server error ({status}): {body_text}")

    async def list_organizations(self) -> list[dict[str, Any]]:
        data = await self._raw_post(
            "/organizations",
            body={"organizationIds": None, "returnAdditionalInfo": False, "includeDisabled": False},
        )
        if not isinstance(data, dict):
            return []
        organizations = data.get("organizations") or []
        return [o for o in organizations if isinstance(o, dict)]

    async def find_customer_by_phone(self, organization_id: str, phone: str) -> dict[str, Any] | None:
        try:
            data = await self._raw_post(
                "/loyalty/iiko/customer/info",
                body={"organizationId": organization_id, "type": "phone", "phone": phone},
            )
        except IntegrationNotFoundError:
            return None
        if not isinstance(data, dict):
            return None
        # iiko returns the customer fields at the top level of the response.
        # An empty/missing id means no match — normalise to None.
        if not data.get("id"):
            return None
        return data

    async def create_or_update_customer(
        self,
        organization_id: str,
        phone: str,
        name: str | None,
        surname: str | None,
        is_new_guest: bool,
        customer_id: str | None,
    ) -> str:
        body: dict[str, Any] = {"organizationId": organization_id, "phone": phone}
        if customer_id:
            body["id"] = customer_id
        if name:
            body["name"] = name
        if surname:
            body["surName"] = surname
        if is_new_guest:
            body["consentStatus"] = CONSENT_STATUS_UNKNOWN
            body["shouldReceiveLoyaltyInfo"] = False
            body["shouldReceivePromoActionsInfo"] = False
        data = await self._raw_post("/loyalty/iiko/customer/create_or_update", body=body)
        if not isinstance(data, dict):
            raise IntegrationConfigError("iiko create_or_update returned unexpected payload")
        customer_id = data.get("id")
        if not customer_id:
            raise IntegrationConfigError(f"iiko create_or_update missing id: {data!r}")
        return str(customer_id)

    async def list_terminal_groups(self, organization_id: str) -> list[str]:
        data = await self._raw_post("/terminal_groups", body={"organizationIds": [organization_id]})
        return [
            str(group["id"])
            for item in (data or {}).get("terminalGroups") or []
            for group in (item or {}).get("items") or []
            if isinstance(group, dict) and group.get("id")
        ]

    async def list_restaurant_sections(self, terminal_group_ids: list[str]) -> list[dict[str, Any]]:
        data = await self._raw_post(
            "/reserve/available_restaurant_sections",
            body={"terminalGroupIds": terminal_group_ids, "returnSchema": False},
        )
        sections = (data or {}).get("restaurantSections") or []
        return [s for s in sections if isinstance(s, dict)]

    async def sections_workload(self, section_ids: list[str], date_from: str, date_to: str) -> list[dict[str, Any]]:
        data = await self._raw_post(
            "/reserve/restaurant_sections_workload",
            body={"restaurantSectionIds": section_ids, "dateFrom": date_from, "dateTo": date_to},
        )
        reserves = (data or {}).get("reserves") or []
        return [r for r in reserves if isinstance(r, dict)]

    async def create_reserve(self, body: dict[str, Any]) -> dict[str, Any]:
        data = await self._raw_post("/reserve/create", body=body)
        info = (data or {}).get("reserveInfo")
        if not isinstance(info, dict):
            raise IntegrationConfigError(f"iiko reserve/create returned no reserveInfo: {data!r}")
        return info


def _parse_retry_after(value: str | None) -> int | None:
    if not value:
        return None
    try:
        return max(0, int(value))
    except TypeError, ValueError:
        return None
