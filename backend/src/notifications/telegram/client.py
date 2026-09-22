import logging
from typing import Any

import httpx2

from src.notifications.base import NotificationAuthError, NotificationConfigError, NotificationDeliveryError

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 8.0
TELEGRAM_API_BASE = "https://api.telegram.org"
TELEGRAM_TEXT_LENGTH = 4096


class TelegramBotClient:
    def __init__(
        self,
        bot_token: str,
        proxy_url: str,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        if not bot_token:
            raise NotificationConfigError("Telegram bot token is required")
        try:
            proxy = httpx2.Proxy(proxy_url) if proxy_url else None
        except ValueError, httpx2.InvalidURL:
            raise NotificationConfigError("Invalid Telegram proxy address") from None
        if proxy is not None and (
            proxy.url.scheme not in ("http", "https")
            or not proxy.url.host
            or proxy.url.path != "/"
            or proxy.url.query
            or proxy.url.fragment
        ):
            raise NotificationConfigError("Telegram proxy must be an HTTP(S) origin")
        self._bot_token = bot_token
        self._proxy = proxy
        self._timeout = timeout
        self._transport = transport

    @property
    def base_url(self) -> str:
        return f"{TELEGRAM_API_BASE}/bot{self._bot_token}"

    async def _call(self, method: str, payload: dict[str, Any] | None = None) -> Any:
        url = f"{self.base_url}/{method}"
        try:
            async with httpx2.AsyncClient(
                timeout=self._timeout,
                transport=self._transport,
                proxy=self._proxy,
                trust_env=False,
            ) as http:
                response = await http.post(url, json=payload or {})
        except httpx2.HTTPError as e:
            raise NotificationDeliveryError(f"Telegram network failure for {method}: {type(e).__name__}") from None

        return self._handle_response(method, response)

    def _handle_response(self, method: str, response: httpx2.Response) -> Any:
        status = response.status_code
        body_text = response.text[:500]
        try:
            payload: Any = response.json()
        except ValueError:
            payload = None

        if 200 <= status < 300:
            if isinstance(payload, dict) and payload.get("ok") is True:
                return payload.get("result")
            description = (
                str(payload.get("description")) if isinstance(payload, dict) else f"unexpected payload: {body_text}"
            )
            raise NotificationDeliveryError(f"Telegram {method} returned not-ok: {description}")

        if status in (401, 404):
            raise NotificationAuthError(f"Telegram rejected token ({status}): {body_text}")
        if status == 403:
            raise NotificationDeliveryError(f"Telegram bot blocked or chat unavailable (403): {body_text}")
        if status == 429:
            raise NotificationDeliveryError(f"Telegram rate limit hit (429): {body_text}")
        if 400 <= status < 500:
            raise NotificationConfigError(f"Telegram rejected request ({status}): {body_text}")
        raise NotificationDeliveryError(f"Telegram server error ({status}): {body_text}")

    async def get_me(self) -> dict[str, Any]:
        result = await self._call("getMe")
        if not isinstance(result, dict):
            raise NotificationConfigError("Telegram getMe returned unexpected payload")
        return result

    async def get_webhook_info(self) -> dict[str, Any]:
        result = await self._call("getWebhookInfo")
        if not isinstance(result, dict):
            raise NotificationConfigError("Telegram getWebhookInfo returned unexpected payload")
        return result

    async def set_webhook(self, url: str, secret_token: str) -> None:
        result = await self._call(
            "setWebhook",
            {"url": url, "secret_token": secret_token, "allowed_updates": ["message"], "drop_pending_updates": False},
        )
        if result is not True:
            raise NotificationConfigError("Telegram setWebhook did not confirm registration")

    async def send_message(
        self,
        chat_id: str,
        text: str,
        parse_mode: str | None = "HTML",
        disable_web_page_preview: bool = True,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text[:TELEGRAM_TEXT_LENGTH],
            "disable_web_page_preview": disable_web_page_preview,
        }
        if parse_mode:
            body["parse_mode"] = parse_mode
        result = await self._call("sendMessage", body)
        if not isinstance(result, dict):
            raise NotificationDeliveryError("Telegram sendMessage returned unexpected payload")
        return result
