# https://apidocs.bitrix24.com/

import logging
import re
from typing import Any
from urllib.parse import urlparse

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

_WEBHOOK_PATH_RE = re.compile(r"/rest/(?P<user_id>\d+)/(?P<code>[A-Za-z0-9]+)/?$")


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
        if parsed.scheme not in ("https", "http"):
            raise IntegrationConfigError("Bitrix24 webhook URL must include https://")
        if not parsed.netloc:
            raise IntegrationConfigError("Bitrix24 webhook URL is missing a portal hostname")
        match = _WEBHOOK_PATH_RE.search(parsed.path)
        if not match:
            raise IntegrationConfigError(
                "Bitrix24 webhook URL must look like https://<portal>.bitrix24.<tld>/rest/<user_id>/<code>/"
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
        transport: httpx.AsyncBaseTransport | None = None,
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
                async with httpx.AsyncClient(
                    timeout=self._timeout,
                    transport=self._transport,
                ) as http:
                    response = await http.post(url, json=payload or {})
            except httpx.TimeoutException as exc:
                last_exc = exc
                logger.warning(f"bitrix24_timeout: method={method} attempt={attempt + 1}")
                continue
            except httpx.HTTPError as exc:
                last_exc = exc
                logger.warning(f"bitrix24_http_error: method={method} err={exc}")
                continue

            return self._handle_response(method, response)

        raise IntegrationTransientError(f"Bitrix24 network failure for {method}: {last_exc}")

    def _handle_response(self, method: str, response: httpx.Response) -> Any:
        status = response.status_code
        body_text = response.text[:500]
        try:
            payload: Any = response.json()
        except ValueError:
            payload = None

        if 200 <= status < 300:
            if isinstance(payload, dict) and "error" in payload:
                # Bitrix24 returns 200 with an error envelope for bad input; map the
                # canonical codes so the dispatcher reacts appropriately.
                error_code = str(payload.get("error") or "")
                description = str(payload.get("error_description") or error_code or "Bitrix24 error")
                self._raise_for_error(method, error_code, description)
            return payload.get("result") if isinstance(payload, dict) else payload

        if status in (401, 403):
            raise IntegrationAuthError(f"Bitrix24 rejected the webhook ({status}): {body_text}")
        if status == 404:
            # 404 from Bitrix typically means the webhook URL was deleted — auth, not entity.
            raise IntegrationAuthError(f"Bitrix24 webhook not found (404): {body_text}")
        if status == 429:
            raise IntegrationRateLimitError("Bitrix24 rate limit hit", retry_after_seconds=None)
        if 400 <= status < 500:
            raise IntegrationConfigError(f"Bitrix24 rejected request ({status}): {body_text}")
        raise IntegrationTransientError(f"Bitrix24 server error ({status}): {body_text}")

    @staticmethod
    def _raise_for_error(method: str, code: str, description: str) -> None:
        normalized = code.upper()
        if normalized in {"INVALID_CREDENTIALS", "WRONG_AUTH_TYPE", "EXPIRED_TOKEN", "OAUTH"}:
            raise IntegrationAuthError(f"Bitrix24 auth error during {method}: {description}")
        if normalized == "QUERY_LIMIT_EXCEEDED":
            raise IntegrationRateLimitError(f"Bitrix24 rate limit during {method}: {description}")
        if normalized in {"NOT_FOUND", "ERROR_NOT_FOUND"}:
            raise IntegrationNotFoundError(f"Bitrix24 entity not found during {method}: {description}")
        raise IntegrationConfigError(f"Bitrix24 rejected {method}: {description}")

    async def get_current_user(self) -> dict[str, Any]:
        data = await self.call("user.current")
        if not isinstance(data, dict):
            raise IntegrationConfigError("Bitrix24 user.current returned unexpected payload")
        return data

    async def add_lead(self, fields: dict[str, Any]) -> int:
        result = await self.call("crm.lead.add", {"fields": fields})
        if isinstance(result, int):
            return result
        if isinstance(result, str) and result.isdigit():
            return int(result)
        raise IntegrationConfigError(f"Bitrix24 crm.lead.add returned unexpected result: {result!r}")

    async def find_contact_by_phone(self, phone: str) -> dict[str, Any] | None:
        # crm.contact.list filters PHONE/EMAIL only by EXACT match, so format mismatches
        # ("+7..." vs "8..." vs digits-only) silently miss. crm.duplicate.findbycomm is
        # the documented phone-search path and normalises on the server.
        result = await self.call(
            "crm.duplicate.findbycomm",
            {"type": "PHONE", "values": [phone], "entity_type": "CONTACT"},
        )
        contact_ids = result.get("CONTACT") if isinstance(result, dict) else None
        if not contact_ids:
            return None
        contact_id = contact_ids[0]
        contact = await self.call("crm.contact.get", {"id": contact_id})
        return contact if isinstance(contact, dict) else None

    async def add_call_activity(self, fields: dict[str, Any]) -> int:
        result = await self.call("crm.activity.add", {"fields": fields})
        if isinstance(result, int):
            return result
        if isinstance(result, str) and result.isdigit():
            return int(result)
        raise IntegrationConfigError(f"Bitrix24 crm.activity.add returned unexpected result: {result!r}")
