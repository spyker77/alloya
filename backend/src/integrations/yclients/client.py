# https://developers.yclients.com/ru/

import logging
from typing import Any

import httpx2

from src.integrations.base import (
    IntegrationAuthError,
    IntegrationBusinessError,
    IntegrationConfigError,
    IntegrationNotFoundError,
    IntegrationRateLimitError,
    IntegrationTransientError,
)

logger = logging.getLogger(__name__)


# Booking endpoints sit under /api/v1/...; marketplace partner endpoints sit at root /marketplace/...
# Methods below pass the full path including the /api/v1 prefix where required.
YCLIENTS_BASE_URL = "https://api.yclients.com"
YCLIENTS_ACCEPT = "application/vnd.yclients.v2+json"
DEFAULT_TIMEOUT_SECONDS = 8.0
DEFAULT_RETRIES = 2


class YclientsClient:
    def __init__(
        self,
        user_token: str,
        partner_token: str | None = None,
        company_id: int | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        if not user_token and not partner_token:
            raise IntegrationConfigError("YCLIENTS requires at least a partner_token or user_token")
        self._user_token = user_token or ""
        self._partner_token = partner_token or None
        self._company_id = company_id
        self._timeout = timeout
        self._transport = transport

    def _headers(self) -> dict[str, str]:
        # Auth combinations: partner+user (full integration), partner-only
        # (install/status/uninstall), user-only (personal API token).
        if self._partner_token and self._user_token:
            auth = f"Bearer {self._partner_token}, User {self._user_token}"
        elif self._partner_token:
            auth = f"Bearer {self._partner_token}"
        else:
            auth = f"Bearer {self._user_token}"
        return {"Accept": YCLIENTS_ACCEPT, "Authorization": auth, "Content-Type": "application/json"}

    async def _request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> Any:
        url = f"{YCLIENTS_BASE_URL}{path}"
        headers = self._headers()

        last_exc: Exception | None = None
        attempts = DEFAULT_RETRIES if method.upper() == "GET" else 1
        for attempt in range(attempts):
            try:
                async with httpx2.AsyncClient(timeout=self._timeout, transport=self._transport) as http:
                    response = await http.request(method, url, params=params, json=json, headers=headers)
            except httpx2.TimeoutException as e:
                last_exc = e
                logger.warning(f"yclients_timeout: method={method} path={path} attempt={attempt + 1}")
                continue
            except httpx2.HTTPError as e:
                last_exc = e
                logger.warning(f"yclients_http_error: method={method} path={path} err={e}")
                continue

            return self._handle_response(method, path, response)

        raise IntegrationTransientError(f"YCLIENTS network failure for {method} {path}: {last_exc}")

    def _handle_response(self, method: str, path: str, response: httpx2.Response) -> Any:
        status = response.status_code
        if 200 <= status < 300:
            if status == 204 or not response.content:
                return None  # DELETE /api/v1/record/... documents "204 No Content"
            try:
                payload = response.json()
            except ValueError as e:
                raise IntegrationTransientError(f"YCLIENTS returned non-JSON body: {e}") from e
            # YCLIENTS responses are wrapped in {"success": bool, "data": ..., "meta": ...}
            if isinstance(payload, dict) and "success" in payload:
                if not payload.get("success", True):
                    meta = payload.get("meta") or {}
                    message = meta.get("message") or "YCLIENTS request rejected"
                    raise IntegrationConfigError(str(message))
                return payload.get("data")
            return payload

        body_text = response.text[:500]
        business = _business_error(response)
        if business is not None:
            raise IntegrationBusinessError(business)
        if status in (401, 403):
            raise IntegrationAuthError(f"YCLIENTS rejected credentials ({status}): {body_text}")
        if status == 404:
            raise IntegrationNotFoundError(f"YCLIENTS resource not found: {method} {path}")
        if status == 429:
            retry_after = _parse_retry_after(response.headers.get("Retry-After"))
            raise IntegrationRateLimitError(
                f"YCLIENTS rate limit hit on {method} {path}",
                retry_after_seconds=retry_after,
            )
        if 400 <= status < 500:
            raise IntegrationConfigError(f"YCLIENTS rejected request ({status}): {body_text}")
        raise IntegrationTransientError(f"YCLIENTS server error ({status}): {body_text}")

    async def get_company(self, company_id: int) -> dict[str, Any]:
        data = await self._request("GET", f"/api/v1/company/{company_id}/")
        if not isinstance(data, dict):
            raise IntegrationConfigError("YCLIENTS company response is not a dict")
        return data

    async def install_application(
        self,
        salon_id: int,
        application_id: int,
        api_key: str | None = None,
        webhook_urls: list[str] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"salon_id": salon_id, "application_id": application_id}
        if api_key:
            body["api_key"] = api_key
        if webhook_urls:
            body["webhook_urls"] = list(webhook_urls)
        data = await self._request("POST", "/marketplace/partner/callback", json=body)
        return data if isinstance(data, dict) else {}

    async def get_integration_status(self, salon_id: int, application_id: int) -> dict[str, Any]:
        data = await self._request("GET", f"/marketplace/salon/{salon_id}/application/{application_id}")
        return data if isinstance(data, dict) else {}

    async def uninstall_application(self, salon_id: int, application_id: int) -> None:
        await self._request("POST", f"/marketplace/salon/{salon_id}/application/{application_id}/uninstall")

    async def list_services(self, company_id: int | None = None, staff_id: int | None = None) -> list[dict[str, Any]]:
        # /api/v1/book_services returns {categories: [...], services: [...]} — we want services[].
        cid = company_id or self._company_id
        if cid is None:
            raise IntegrationConfigError("company_id is required to list services")
        params: dict[str, Any] = {}
        if staff_id is not None:
            params["staff_id"] = staff_id
        data = await self._request("GET", f"/api/v1/book_services/{cid}", params or None)
        if isinstance(data, dict):
            return _ensure_list(data.get("services"))
        return _ensure_list(data)

    async def list_book_times(
        self,
        date: str,
        service_ids: list[int],
        staff_id: int | None = None,
        company_id: int | None = None,
    ) -> list[dict[str, Any]]:
        cid = company_id or self._company_id
        if cid is None:
            raise IntegrationConfigError("company_id is required to list booking times")
        params: dict[str, Any] = {"service_ids[]": service_ids, "date": date}
        if staff_id is not None:
            params["staff_id"] = staff_id
        data = await self._request("GET", f"/api/v1/book_times/{cid}/{staff_id or 0}/{date}", params)
        return _ensure_list(data)

    async def find_client_by_phone(self, phone: str, company_id: int | None = None) -> dict[str, Any] | None:
        cid = company_id or self._company_id
        if cid is None:
            raise IntegrationConfigError("company_id is required to find a client")
        digits = phone.lstrip("+").strip()
        data = await self._request("GET", f"/api/v1/clients/{cid}", {"phone": digits, "count": 50})
        for client in _ensure_list(data):
            if not isinstance(client, dict):
                continue
            stored = str(client.get("phone") or "").lstrip("+")
            if stored and digits and stored[-10:] == digits[-10:]:
                return client
        return None

    async def list_client_records(
        self,
        client_id: int,
        start_date: str,
        company_id: int | None = None,
    ) -> list[dict[str, Any]]:
        cid = company_id or self._company_id
        if cid is None:
            raise IntegrationConfigError("company_id is required to list records")
        params = {"client_id": client_id, "start_date": start_date, "count": 50}
        return _ensure_list(await self._request("GET", f"/api/v1/records/{cid}", params))

    async def reschedule_record(
        self,
        record_id: int,
        when: str,
        comment: str | None = None,
        company_id: int | None = None,
    ) -> dict[str, Any]:
        cid = company_id or self._company_id
        if cid is None:
            raise IntegrationConfigError("company_id is required to reschedule a record")
        body: dict[str, Any] = {"datetime": when}
        if comment:
            body["comment"] = comment
        data = await self._request("PUT", f"/api/v1/book_record/{cid}/{record_id}", json=body)
        return dict(data) if isinstance(data, dict) else {}

    async def delete_record(self, record_id: int, company_id: int | None = None) -> None:
        cid = company_id or self._company_id
        if cid is None:
            raise IntegrationConfigError("company_id is required to delete a record")
        await self._request("DELETE", f"/api/v1/record/{cid}/{record_id}")

    async def book_record(
        self,
        phone: str,
        fullname: str,
        email: str | None,
        appointments: list[dict[str, Any]],
        company_id: int | None = None,
    ) -> dict[str, Any]:
        cid = company_id or self._company_id
        if cid is None:
            raise IntegrationConfigError("company_id is required to book a record")
        body: dict[str, Any] = {"phone": phone.lstrip("+").strip(), "fullname": fullname, "appointments": appointments}
        clean_email = (email or "").strip()
        if clean_email:
            body["email"] = clean_email
        data = await self._request("POST", f"/api/v1/book_record/{cid}", json=body)
        if isinstance(data, list) and data:
            return dict(data[0])
        if isinstance(data, dict):
            return data
        raise IntegrationConfigError("YCLIENTS book_record returned unexpected payload")


# code → what the assistant should tell the caller. Only codes the vendor documents as needing handling.
YCLIENTS_BUSINESS_ERRORS = {
    431: "Номер телефона в неверном формате.",
    432: "Код подтверждения из СМС неверный.",
    433: "Это время уже заняли — предложи другое свободное время.",
    434: "Этот номер в чёрном списке салона, запись невозможна.",
    435: "Не указано имя клиента.",
    436: "На это время нет свободных мастеров. Предложи другое время.",
    437: "Выбранные записи пересекаются по времени.",
}


def _business_error(response: httpx2.Response) -> str | None:
    try:
        payload = response.json()
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
    code = meta.get("code", payload.get("code"))
    try:
        code = int(code)
    except TypeError, ValueError:
        return None
    return YCLIENTS_BUSINESS_ERRORS.get(code)


def _parse_retry_after(value: str | None) -> int | None:
    if not value:
        return None
    try:
        return max(0, int(value))
    except TypeError, ValueError:
        return None


def _ensure_list(data: Any) -> list[dict[str, Any]]:
    if data is None:
        return []
    if isinstance(data, list):
        return [dict(item) for item in data if isinstance(item, dict)]
    return []
