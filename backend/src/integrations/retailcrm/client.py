import logging
from typing import Any

import httpx2
import orjson

from src.integrations.base import (
    VENDOR_TIMEOUT_SECONDS,
    IntegrationAuthError,
    IntegrationConfigError,
    IntegrationNotFoundError,
    IntegrationOutcomeUnknownError,
    IntegrationRateLimitError,
    IntegrationTransientError,
    parse_retry_after,
    phone_identity_digits,
    require_write_receipt_id,
    vendor_host,
)

logger = logging.getLogger(__name__)


DEFAULT_RETRIES = 2
DEFAULT_TLD = "retailcrm.ru"
ORDERS_PAGE_SIZE = 20
SUPPORTED_TLDS = ("retailcrm.ru", "retailcrm.pro", "retailcrm.es")
API_V5 = "/api/v5"
CREDENTIALS_PATH = "/api/credentials"
PAGE_LIMIT = 20
LOOKUP_MAX_PAGES = 5


class RetailcrmClient:
    def __init__(
        self,
        subdomain: str,
        api_key: str,
        timeout: float = VENDOR_TIMEOUT_SECONDS,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        api_key = api_key.strip()
        if not api_key:
            raise IntegrationConfigError("retailCRM api_key is required")

        host, self._subdomain = vendor_host(subdomain, SUPPORTED_TLDS, "retailCRM")
        self._base_url = f"https://{host}"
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
        url = f"{self._base_url}{path}"
        query: dict[str, Any] = {"apiKey": self._api_key}
        if params:
            query.update(params)

        last_exc: Exception | None = None
        attempts = DEFAULT_RETRIES if method.upper() == "GET" else 1
        for attempt in range(attempts):
            try:
                async with httpx2.AsyncClient(timeout=self._timeout, transport=self._transport) as http:
                    response = await http.request(method, url, params=query, data=data)
            except httpx2.TimeoutException as e:
                last_exc = e
                logger.warning(f"retailcrm_timeout: method={method} path={path} attempt={attempt + 1}")
                continue
            except httpx2.HTTPError as e:
                last_exc = e
                logger.warning(f"retailcrm_http_error: method={method} path={path} err={e}")
                continue

            return self._handle_response(method, path, response)

        raise IntegrationTransientError(f"retailCRM network failure for {method} {path}: {last_exc}")

    def _handle_response(self, method: str, path: str, response: httpx2.Response) -> Any:
        status = response.status_code
        body_text = response.text[:500]

        try:
            payload: Any = response.json()
        except ValueError:
            payload = None

        if 200 <= status < 300:
            if not isinstance(payload, dict) or not isinstance(payload.get("success"), bool):
                if method != "GET":
                    raise IntegrationOutcomeUnknownError("retailCRM write returned an invalid response envelope")
                raise IntegrationTransientError("retailCRM returned an invalid response envelope")
            if isinstance(payload, dict) and payload.get("success") is False:
                error_msg = str(payload.get("errorMsg") or "retailCRM rejected request")
                raise IntegrationConfigError(f"retailCRM {method} {path}: {error_msg}")
            return payload

        if status in (401, 403):
            raise IntegrationAuthError(f"retailCRM rejected credentials ({status}): {body_text}")
        if status == 404:
            raise IntegrationNotFoundError(f"retailCRM resource not found: {method} {path}")
        if status == 503:
            retry_after = parse_retry_after(response.headers.get("Retry-After"))
            raise IntegrationRateLimitError("retailCRM rate limit hit", retry_after_seconds=retry_after)
        if 400 <= status < 500:
            raise IntegrationConfigError(f"retailCRM rejected request ({status}): {body_text}")
        raise IntegrationTransientError(f"retailCRM server error ({status}): {body_text}")

    async def get_credentials(self) -> dict[str, Any]:
        data = await self._request("GET", CREDENTIALS_PATH)
        if not isinstance(data, dict):
            raise IntegrationConfigError("retailCRM /credentials response is not a dict")
        return data

    async def list_sites(self) -> list[dict[str, Any]]:
        data = await self._request("GET", f"{API_V5}/reference/sites")
        if not isinstance(data, dict):
            return []
        sites = data.get("sites") or {}
        if isinstance(sites, dict):
            return [v for v in sites.values() if isinstance(v, dict)]
        return []

    async def list_manager_users(self) -> list[dict[str, Any]]:
        params = {"filter[isManager]": "1", "filter[active]": "1", "limit": PAGE_LIMIT}
        data = await self._request("GET", f"{API_V5}/users", params=params)
        if not isinstance(data, dict):
            return []
        users = data.get("users")
        if not isinstance(users, list):
            raise IntegrationTransientError("retailCRM returned no users collection")
        _require_complete_page(data, len(users))
        return [user for user in users if isinstance(user, dict)]

    async def list_status_names(self) -> dict[str, str]:
        data = await self._request("GET", f"{API_V5}/reference/statuses")
        statuses = (data or {}).get("statuses") or {}
        if not isinstance(statuses, dict):
            return {}
        return {
            str(code): str(row.get("name") or code)
            for code, row in statuses.items()
            if isinstance(row, dict) and row.get("active", True)
        }

    async def list_orders(self, filters: dict[str, Any]) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": ORDERS_PAGE_SIZE, **filters}
        data = await self._request("GET", f"{API_V5}/orders", params=params)
        orders = data.get("orders")
        if not isinstance(orders, list):
            raise IntegrationTransientError("retailCRM returned no orders collection")
        _require_complete_page(data, len(orders))
        return [o for o in orders if isinstance(o, dict)]

    async def find_customer_by_phone(self, phone: str, site: str) -> dict[str, Any] | None:
        needle = normalise_phone(phone)
        if not needle:
            return None
        found = None
        for page in range(1, LOOKUP_MAX_PAGES + 1):
            params = {"filter[name]": phone, "filter[sites][]": site, "limit": PAGE_LIMIT, "page": page}
            data = await self._request("GET", f"{API_V5}/customers", params=params)
            customers = data.get("customers")
            if not isinstance(customers, list):
                raise IntegrationTransientError("retailCRM returned no customers collection")
            for customer in customers:
                if not isinstance(customer, dict):
                    raise IntegrationTransientError("retailCRM returned an invalid customer")
                if any(phones_match(number, needle) for number in customer_phone_digits(customer)):
                    if found is not None and found.get("id") != customer.get("id"):
                        raise IntegrationConfigError("retailCRM phone matches multiple customers")
                    found = customer
            pagination = data.get("pagination") or {}
            total_pages = pagination.get("totalPageCount")
            if total_pages is not None:
                if type(total_pages) is not int or total_pages < 0:
                    raise IntegrationTransientError("retailCRM returned invalid pagination")
                if page >= total_pages:
                    return found
            elif len(customers) < PAGE_LIMIT:
                return found
        raise IntegrationConfigError("retailCRM customer lookup is incomplete; narrow the search")

    async def create_order(self, order: dict[str, Any], site: str | None = None) -> int:
        body: dict[str, Any] = {"order": orjson.dumps(order).decode()}
        if site:
            body["site"] = site
        data = await self._request("POST", f"{API_V5}/orders/create", data=body)
        if not isinstance(data, dict):
            raise IntegrationOutcomeUnknownError("retailCRM write returned no order receipt")
        return require_write_receipt_id(data.get("id"), "retailCRM order")

    async def create_customer_task(self, task: dict[str, Any]) -> int:
        body = {"task": orjson.dumps(task).decode()}
        data = await self._request("POST", f"{API_V5}/tasks/create", data=body)
        if not isinstance(data, dict):
            raise IntegrationOutcomeUnknownError("retailCRM write returned no task receipt")
        return require_write_receipt_id(data.get("id"), "retailCRM task")


def normalise_phone(phone: str) -> str:
    return phone_identity_digits(phone or "")


def customer_phone_digits(customer: dict[str, Any]) -> list[str]:
    raw = customer.get("phones")
    if not isinstance(raw, list):
        return []
    return [normalise_phone(str(entry.get("number") or "")) for entry in raw if isinstance(entry, dict)]


def phones_match(left: str, right: str) -> bool:
    return 10 <= len(left) <= 15 and left == right


def _require_complete_page(data: dict[str, Any], count: int) -> None:
    pagination = data.get("pagination") or {}
    pages = pagination.get("totalPageCount")
    if pages is not None:
        if type(pages) is not int or pages < 0:
            raise IntegrationTransientError("retailCRM returned invalid pagination")
        if pages <= 1:
            return
    elif count < PAGE_LIMIT:
        return
    raise IntegrationConfigError("retailCRM lookup is incomplete; select a narrower account scope")
