# https://www.amocrm.ru/developers/content/crm_platform/api-reference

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

logger = logging.getLogger(__name__)


DEFAULT_TIMEOUT_SECONDS = 8.0
DEFAULT_RETRIES = 2
DEFAULT_TLD = "amocrm.ru"


class AmocrmClient:
    def __init__(
        self,
        subdomain: str,
        access_token: str,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        clean_subdomain = (subdomain or "").strip().lower()
        if not clean_subdomain:
            raise IntegrationConfigError("amoCRM subdomain is required")
        if not access_token:
            raise IntegrationConfigError("amoCRM access token is required")

        # Allow customers to paste either "acme" or "acme.amocrm.ru".
        if "." in clean_subdomain:
            host = clean_subdomain
            self._subdomain = clean_subdomain.split(".", 1)[0]
        else:
            host = f"{clean_subdomain}.{DEFAULT_TLD}"
            self._subdomain = clean_subdomain
        self._base_url = f"https://{host}/api/v4"
        self._access_token = access_token
        self._timeout = timeout
        self._transport = transport

    @property
    def subdomain(self) -> str:
        return self._subdomain

    @property
    def base_url(self) -> str:
        return self._base_url

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._access_token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    async def _request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        json: Any | None = None,
    ) -> Any:
        url = f"{self._base_url}{path}"
        last_exc: Exception | None = None
        attempts = DEFAULT_RETRIES if method.upper() == "GET" else 1
        for attempt in range(attempts):
            try:
                async with httpx.AsyncClient(
                    timeout=self._timeout,
                    transport=self._transport,
                ) as http:
                    response = await http.request(
                        method,
                        url,
                        params=params,
                        json=json,
                        headers=self._headers(),
                    )
            except httpx.TimeoutException as exc:
                last_exc = exc
                logger.warning("amocrm_timeout: method=%s path=%s attempt=%s", method, path, attempt + 1)
                continue
            except httpx.HTTPError as exc:
                last_exc = exc
                logger.warning("amocrm_http_error: method=%s path=%s err=%s", method, path, exc)
                continue

            return self._handle_response(method, path, response)

        raise IntegrationTransientError(f"amoCRM network failure for {method} {path}: {last_exc}")

    def _handle_response(self, method: str, path: str, response: httpx.Response) -> Any:
        status = response.status_code
        body_text = response.text[:500]

        if 200 <= status < 300:
            if status == 204 or not response.content:
                return None
            try:
                return response.json()
            except ValueError as exc:
                raise IntegrationTransientError(f"amoCRM returned non-JSON body: {exc}") from exc

        if status in (401, 403):
            raise IntegrationAuthError(f"amoCRM rejected credentials ({status}): {body_text}")
        if status == 404:
            raise IntegrationNotFoundError(f"amoCRM resource not found: {method} {path}")
        if status == 429:
            retry_after = _parse_retry_after(response.headers.get("Retry-After"))
            raise IntegrationRateLimitError(
                f"amoCRM rate limit hit on {method} {path}",
                retry_after_seconds=retry_after,
            )
        if 400 <= status < 500:
            raise IntegrationConfigError(f"amoCRM rejected request ({status}): {body_text}")
        raise IntegrationTransientError(f"amoCRM server error ({status}): {body_text}")

    async def get_account(self) -> dict[str, Any]:
        data = await self._request("GET", "/account")
        if not isinstance(data, dict):
            raise IntegrationConfigError("amoCRM /account response is not a dict")
        return data

    async def create_lead(self, lead: dict[str, Any]) -> int:
        data = await self._request("POST", "/leads", json=[lead])
        leads = []
        if isinstance(data, dict):
            embedded = data.get("_embedded") or {}
            leads = embedded.get("leads") or []
        if not leads:
            raise IntegrationConfigError("amoCRM POST /leads returned no leads")
        first = leads[0]
        if not isinstance(first, dict) or "id" not in first:
            raise IntegrationConfigError(f"amoCRM POST /leads returned unexpected payload: {first!r}")
        return int(first["id"])

    async def find_contact_by_query(self, query: str) -> dict[str, Any] | None:
        try:
            data = await self._request(
                "GET",
                "/contacts",
                params={"query": query, "limit": 1},
            )
        except IntegrationNotFoundError:
            return None
        # amoCRM returns 204 with empty body when there are no matches.
        if data is None:
            return None
        if not isinstance(data, dict):
            raise IntegrationConfigError(f"amoCRM GET /contacts returned unexpected payload: {data!r}")
        embedded = data.get("_embedded") or {}
        contacts = embedded.get("contacts") or []
        if not contacts:
            return None
        first = contacts[0]
        if not isinstance(first, dict):
            raise IntegrationConfigError(f"amoCRM GET /contacts returned a non-dict contact: {first!r}")
        return first


def _parse_retry_after(value: str | None) -> int | None:
    if not value:
        return None
    try:
        return max(0, int(value))
    except TypeError, ValueError:
        return None
