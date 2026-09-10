import logging
import re
from typing import Any
from urllib.parse import urlparse

import httpx2

from src.integrations.base import (
    IntegrationAuthError,
    IntegrationConfigError,
    IntegrationNotFoundError,
    IntegrationOutcomeUnknownError,
    IntegrationRateLimitError,
    IntegrationTransientError,
    require_write_receipt_id,
)
from src.utils.ssrf import SafeResolvingTransport, UnsafeUrlError

logger = logging.getLogger(__name__)


DEFAULT_TIMEOUT_SECONDS = 8.0
DEFAULT_RETRIES = 2
WEBHOOK_PATH_RE = re.compile(r"/rest/(?P<user_id>\d+)/(?P<code>[A-Za-z0-9]+)/?$")
AUTH_ERROR_CODES = frozenset({"INVALID_CREDENTIALS", "WRONG_AUTH_TYPE", "EXPIRED_TOKEN", "OAUTH"})
RATE_LIMIT_ERROR_CODES = frozenset({"QUERY_LIMIT_EXCEEDED", "OPERATION_TIME_LIMIT"})
NOT_FOUND_ERROR_CODES = frozenset({"NOT_FOUND", "ERROR_NOT_FOUND"})
WRITE_METHODS = frozenset({"crm.lead.add", "crm.activity.add"})


class Bitrix24WebhookCredentials:
    __slots__ = ("base_url", "portal", "user_id", "webhook_code")

    def __init__(self, portal: str, user_id: str, webhook_code: str, base_url: str) -> None:
        self.portal = portal
        self.user_id = user_id
        self.webhook_code = webhook_code
        self.base_url = base_url

    @classmethod
    def parse(cls, url: str) -> Bitrix24WebhookCredentials:
        if not url:
            raise IntegrationConfigError("Bitrix24 webhook URL is required")
        cleaned = url.strip()
        parsed = urlparse(cleaned)
        if parsed.scheme != "https":
            raise IntegrationConfigError("Bitrix24 webhook URL must use https://")
        if not parsed.netloc:
            raise IntegrationConfigError("Bitrix24 webhook URL is missing a portal hostname")
        match = WEBHOOK_PATH_RE.search(parsed.path)
        if not match:
            raise IntegrationConfigError(
                "Bitrix24 webhook URL must end with /rest/<user_id>/<code>/ — "
                "self-hosted portals on your own domain are supported"
            )
        portal = parsed.netloc.split(":")[0].lower()
        user_id = match.group("user_id")
        code = match.group("code")
        base = f"{parsed.scheme}://{parsed.netloc}/rest/{user_id}/{code}"
        return cls(portal=portal, user_id=user_id, webhook_code=code, base_url=base)


class Bitrix24Client:
    def __init__(
        self,
        webhook_url: str,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._creds = Bitrix24WebhookCredentials.parse(webhook_url)
        self._timeout = timeout
        self._transport = transport

    @property
    def portal(self) -> str:
        return self._creds.portal

    @property
    def user_id(self) -> str:
        return self._creds.user_id

    async def call(self, method: str, payload: dict[str, Any] | None = None) -> Any:
        url = f"{self._creds.base_url}/{method}.json"

        last_exc: Exception | None = None
        attempts = DEFAULT_RETRIES if payload is None else 1
        for attempt in range(attempts):
            try:
                async with httpx2.AsyncClient(
                    timeout=self._timeout,
                    transport=self._transport or SafeResolvingTransport(),
                ) as http:
                    response = await http.post(url, json=payload or {})
            except UnsafeUrlError as e:
                raise IntegrationConfigError(f"Bitrix24 URL is not allowed: {e}") from e
            except httpx2.TimeoutException as e:
                last_exc = e
                logger.warning(f"bitrix24_timeout: method={method} attempt={attempt + 1}")
                continue
            except httpx2.HTTPError as e:
                last_exc = e
                logger.warning(f"bitrix24_http_error: method={method} err={e}")
                continue

            return self._handle_response(method, response)

        raise IntegrationTransientError(f"Bitrix24 network failure for {method}: {last_exc}")

    def _handle_response(self, method: str, response: httpx2.Response) -> Any:
        status = response.status_code
        body_text = response.text[:500]
        try:
            payload: Any = response.json()
        except ValueError:
            payload = None

        if isinstance(payload, dict) and ("error" in payload or "error_description" in payload):
            error_code = str(payload.get("error") or "")
            description = str(payload.get("error_description") or "") or error_code or "Bitrix24 error"
            self._raise_for_error(method, error_code, description, status)

        if 200 <= status < 300:
            if not isinstance(payload, dict) or "result" not in payload:
                if method in WRITE_METHODS:
                    raise IntegrationOutcomeUnknownError("Bitrix24 write returned an invalid response envelope")
                raise IntegrationTransientError("Bitrix24 returned an invalid response envelope")
            return payload["result"]

        if status in (401, 403):
            raise IntegrationAuthError(f"Bitrix24 rejected the webhook ({status}): {body_text}")
        if status == 404:
            raise IntegrationAuthError(f"Bitrix24 webhook not found (404): {body_text}")
        if status == 429:
            raise IntegrationRateLimitError("Bitrix24 rate limit hit", retry_after_seconds=None)
        if 400 <= status < 500:
            raise IntegrationConfigError(f"Bitrix24 rejected request ({status}): {body_text}")
        raise IntegrationTransientError(f"Bitrix24 server error ({status}): {body_text}")

    @staticmethod
    def _raise_for_error(method: str, code: str, description: str, status: int) -> None:
        normalized = code.upper()
        if normalized in AUTH_ERROR_CODES:
            raise IntegrationAuthError(f"Bitrix24 auth error during {method}: {description}")
        if normalized in RATE_LIMIT_ERROR_CODES:
            raise IntegrationRateLimitError(f"Bitrix24 rate limit during {method}: {description}")
        if normalized in NOT_FOUND_ERROR_CODES:
            raise IntegrationNotFoundError(f"Bitrix24 entity not found during {method}: {description}")
        if status in (401, 403):
            raise IntegrationAuthError(f"Bitrix24 rejected the webhook ({status}): {description}")
        if status >= 500:
            raise IntegrationTransientError(f"Bitrix24 server error during {method} ({status}): {description}")
        raise IntegrationConfigError(f"Bitrix24 rejected {method}: {description}")

    async def get_current_user(self) -> dict[str, Any]:
        data = await self.call("user.current")
        if not isinstance(data, dict):
            raise IntegrationConfigError("Bitrix24 user.current returned unexpected payload")
        return data

    async def get_lead_fields(self) -> dict[str, Any]:
        data = await self.call("crm.lead.fields")
        if not isinstance(data, dict) or not data:
            raise IntegrationConfigError("Bitrix24 CRM fields are unavailable")
        return data

    async def add_lead(self, fields: dict[str, Any]) -> int:
        result = await self.call("crm.lead.add", {"fields": fields})
        return require_write_receipt_id(result, "Bitrix24 crm.lead.add")

    async def find_contact_by_phone(self, phone: str) -> dict[str, Any] | None:
        result = await self.call(
            "crm.duplicate.findbycomm",
            {"type": "PHONE", "values": [phone], "entity_type": "CONTACT"},
        )
        if result == []:
            return None
        if not isinstance(result, dict):
            raise IntegrationTransientError("Bitrix24 returned an invalid duplicate lookup")
        contact_ids = result.get("CONTACT") if isinstance(result, dict) else None
        if not contact_ids:
            return None
        contact_id = contact_ids[0]
        contact = await self.call("crm.contact.get", {"id": contact_id})
        if not isinstance(contact, dict) or not contact.get("ID"):
            raise IntegrationTransientError("Bitrix24 returned an invalid contact")
        return contact

    async def find_duplicates_by_phone(self, phone: str) -> dict[str, list[Any]]:
        result = await self.call("crm.duplicate.findbycomm", {"type": "PHONE", "values": [phone]})
        if result == []:
            return {}
        if not isinstance(result, dict):
            raise IntegrationTransientError("Bitrix24 returned an invalid duplicate lookup")
        return {key: value for key, value in result.items() if isinstance(value, list)}

    async def add_call_activity(self, fields: dict[str, Any]) -> int:
        result = await self.call("crm.activity.add", {"fields": fields})
        return require_write_receipt_id(result, "Bitrix24 crm.activity.add")
