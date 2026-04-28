# https://help.retailcrm.pro/Developers/ApiVersion5

import logging
from typing import Any

import httpx
import orjson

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
DEFAULT_TLD = "retailcrm.ru"
SUPPORTED_TLDS = ("retailcrm.ru", "retailcrm.pro", "retailcrm.es")


class RetailcrmClient:
    def __init__(
        self,
        subdomain: str,
        api_key: str,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        clean_subdomain = (subdomain or "").strip().lower()
        if not clean_subdomain:
            raise IntegrationConfigError("retailCRM subdomain is required")
        if not api_key:
            raise IntegrationConfigError("retailCRM api_key is required")

        # Allow customers to paste either "acme" or "acme.retailcrm.ru".
        if "." in clean_subdomain:
            if not any(clean_subdomain.endswith(tld) for tld in SUPPORTED_TLDS):
                raise IntegrationConfigError("retailCRM host must end with retailcrm.ru, retailcrm.pro or retailcrm.es")
            host = clean_subdomain
            self._subdomain = clean_subdomain.split(".", 1)[0]
        else:
            host = f"{clean_subdomain}.{DEFAULT_TLD}"
            self._subdomain = clean_subdomain
        self._base_url = f"https://{host}/api/v5"
        self._api_key = api_key
        self._timeout = timeout
        self._transport = transport

    @property
    def subdomain(self) -> str:
        return self._subdomain

    @property
    def base_url(self) -> str:
        return self._base_url

    async def _request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
    ) -> Any:
        # retailCRM auth is a query parameter, and POSTs use form-encoded bodies
        # where structured fields are JSON-serialized ("customer", "order", etc.).
        url = f"{self._base_url}{path}"
        query: dict[str, Any] = {"apiKey": self._api_key}
        if params:
            query.update(params)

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
                        params=query,
                        data=data,
                    )
            except httpx.TimeoutException as exc:
                last_exc = exc
                logger.warning("retailcrm_timeout: method=%s path=%s attempt=%s", method, path, attempt + 1)
                continue
            except httpx.HTTPError as exc:
                last_exc = exc
                logger.warning("retailcrm_http_error: method=%s path=%s err=%s", method, path, exc)
                continue

            return self._handle_response(method, path, response)

        raise IntegrationTransientError(f"retailCRM network failure for {method} {path}: {last_exc}")

    def _handle_response(self, method: str, path: str, response: httpx.Response) -> Any:
        status = response.status_code
        body_text = response.text[:500]

        try:
            payload: Any = response.json()
        except ValueError:
            payload = None

        if 200 <= status < 300:
            if isinstance(payload, dict) and payload.get("success") is False:
                # retailCRM returns 200 with {"success": false, "errorMsg": "..."} for
                # validation failures. Normalise to a config error.
                error_msg = str(payload.get("errorMsg") or "retailCRM rejected request")
                raise IntegrationConfigError(f"retailCRM {method} {path}: {error_msg}")
            return payload

        if status in (401, 403):
            raise IntegrationAuthError(f"retailCRM rejected credentials ({status}): {body_text}")
        if status == 404:
            raise IntegrationNotFoundError(f"retailCRM resource not found: {method} {path}")
        if status == 503:
            # retailCRM signals throttling with 503 Service Temporarily Unavailable.
            retry_after = _parse_retry_after(response.headers.get("Retry-After"))
            raise IntegrationRateLimitError("retailCRM rate limit hit", retry_after_seconds=retry_after)
        if 400 <= status < 500:
            raise IntegrationConfigError(f"retailCRM rejected request ({status}): {body_text}")
        raise IntegrationTransientError(f"retailCRM server error ({status}): {body_text}")

    async def get_credentials(self) -> dict[str, Any]:
        data = await self._request("GET", "/credentials")
        if not isinstance(data, dict):
            raise IntegrationConfigError("retailCRM /credentials response is not a dict")
        return data

    async def list_sites(self) -> list[dict[str, Any]]:
        data = await self._request("GET", "/reference/sites")
        if not isinstance(data, dict):
            return []
        sites = data.get("sites") or {}
        if isinstance(sites, dict):
            return [v for v in sites.values() if isinstance(v, dict)]
        return []

    async def find_customer_by_phone(self, phone: str) -> dict[str, Any] | None:
        try:
            data = await self._request(
                "GET",
                "/customers",
                params={"filter[name]": phone, "limit": 1},
            )
        except IntegrationNotFoundError:
            return None
        if not isinstance(data, dict):
            return None
        customers = data.get("customers") or []
        if not customers:
            return None
        first = customers[0]
        return first if isinstance(first, dict) else None

    async def create_order(self, order: dict[str, Any], site: str | None = None) -> int:
        # retailCRM wraps POST bodies in form fields: "order" is JSON-encoded.
        body: dict[str, Any] = {"order": orjson.dumps(order).decode()}
        if site:
            body["site"] = site
        data = await self._request("POST", "/orders/create", data=body)
        if not isinstance(data, dict):
            raise IntegrationConfigError("retailCRM /orders/create returned unexpected payload")
        order_id = data.get("id")
        if order_id is None:
            raise IntegrationConfigError(f"retailCRM /orders/create missing id: {data!r}")
        return int(order_id)

    async def create_customer_task(self, task: dict[str, Any]) -> int:
        body = {"task": orjson.dumps(task).decode()}
        data = await self._request("POST", "/tasks/create", data=body)
        if not isinstance(data, dict):
            raise IntegrationConfigError("retailCRM /tasks/create returned unexpected payload")
        task_id = data.get("id")
        if task_id is None:
            raise IntegrationConfigError(f"retailCRM /tasks/create missing id: {data!r}")
        return int(task_id)


def _parse_retry_after(value: str | None) -> int | None:
    if not value:
        return None
    try:
        return max(0, int(value))
    except TypeError, ValueError:
        return None
