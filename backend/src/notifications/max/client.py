# https://dev.max.ru/docs-api

import logging
from typing import Any

import httpx

from src.notifications.base import (
    NotificationAuthError,
    NotificationConfigError,
    NotificationDeliveryError,
)

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 8.0
MAX_API_BASE = "https://platform-api.max.ru"
# 4000 char limit — truncate rather than drop the whole delivery.
MAX_TEXT_LENGTH = 4000


class MaxBotClient:
    # Auth header is the bare token, NOT `Bearer <token>` (401 otherwise).
    # user_id is the platform-internal numeric id captured at enrollment, not the display handle.
    def __init__(
        self,
        bot_token: str,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not bot_token:
            raise NotificationConfigError("MAX bot token is required")
        self._bot_token = bot_token
        self._timeout = timeout
        self._transport = transport

    @property
    def base_url(self) -> str:
        return MAX_API_BASE

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": self._bot_token,
            "Content-Type": "application/json",
        }

    async def _request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        url = f"{self.base_url}{path}"
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout,
                transport=self._transport,
                headers=self._headers(),
            ) as http:
                response = await http.request(method, url, params=params, json=json_body)
        except httpx.HTTPError as exc:
            raise NotificationDeliveryError(f"MAX network failure for {method} {path}: {exc}") from exc

        return self._handle_response(method, path, response)

    def _handle_response(self, method: str, path: str, response: httpx.Response) -> Any:
        status = response.status_code
        body_text = response.text[:500]
        try:
            payload: Any = response.json()
        except ValueError:
            payload = None

        if 200 <= status < 300:
            return payload

        if status in (401, 403):
            raise NotificationAuthError(f"MAX rejected token ({status}) on {method} {path}: {body_text}")
        if status == 404:
            raise NotificationDeliveryError(f"MAX destination not found ({status}) on {method} {path}: {body_text}")
        if status == 429:
            raise NotificationDeliveryError(f"MAX rate limit hit (429) on {method} {path}: {body_text}")
        if 400 <= status < 500:
            raise NotificationConfigError(f"MAX rejected request ({status}) on {method} {path}: {body_text}")
        raise NotificationDeliveryError(f"MAX server error ({status}) on {method} {path}: {body_text}")

    async def get_me(self) -> dict[str, Any]:
        result = await self._request("GET", "/me")
        if not isinstance(result, dict):
            raise NotificationConfigError("MAX /me returned unexpected payload")
        return result

    async def send_message_to_user(
        self,
        user_id: str,
        text: str,
        link_url: str | None = None,
        link_label: str | None = None,
        format_type: str = "html",
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "text": text[:MAX_TEXT_LENGTH],
            "format": format_type,
        }
        if link_url:
            body["attachments"] = [
                {
                    "type": "inline_keyboard",
                    "payload": {
                        "buttons": [
                            [
                                {
                                    "type": "link",
                                    "text": link_label or "Открыть",
                                    "url": link_url,
                                }
                            ]
                        ]
                    },
                }
            ]
        result = await self._request(
            "POST",
            "/messages",
            params={"user_id": user_id},
            json_body=body,
        )
        if not isinstance(result, dict):
            raise NotificationDeliveryError("MAX /messages returned unexpected payload")
        return result
