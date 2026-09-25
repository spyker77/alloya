import httpx2
import pytest

from src.enums.notification import NotificationEventEnum
from src.notifications.base import (
    NotificationConfigError,
    NotificationDeliveryError,
    NotificationPayload,
)
from src.notifications.telegram import channel as telegram_channel
from src.notifications.telegram.channel import _render_html as telegram_render_html
from src.notifications.telegram.channel import send as telegram_send
from src.notifications.telegram.client import TelegramBotClient


def _payload(**overrides) -> NotificationPayload:
    return NotificationPayload(
        event=NotificationEventEnum.NEW_CALL,
        subject="Новый звонок",
        body_text="Длительность: 1 мин",
        link="https://alloya.ru/dashboard/calls/abc",
        **overrides,
    )


def test_telegram_render_html_includes_subject_body_and_link():
    html = telegram_render_html(_payload())
    assert "<b>Новый звонок</b>" in html
    assert "Длительность: 1 мин" in html
    assert 'href="https://alloya.ru/dashboard/calls/abc"' in html


async def test_telegram_send_raises_when_destination_blank():
    with pytest.raises(NotificationDeliveryError):
        await telegram_send("", _payload())


async def test_telegram_send_raises_when_token_missing(monkeypatch):
    monkeypatch.setattr("src.config.CONFIG.TELEGRAM_BOT_TOKEN", "")
    with pytest.raises(NotificationConfigError):
        await telegram_send("999", _payload())


async def test_telegram_send_calls_bot_api(monkeypatch):
    monkeypatch.setattr("src.config.CONFIG.TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setattr("src.config.CONFIG.TELEGRAM_PROXY_URL", "https://egress.example:8443")

    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["url"] = str(request.url)
        seen["body"] = request.content
        return httpx2.Response(200, json={"ok": True, "result": {"message_id": 1}})

    real_init = TelegramBotClient.__init__

    def patched_init(self, bot_token, proxy_url):
        assert proxy_url == "https://egress.example:8443"
        real_init(self, bot_token, "", transport=httpx2.MockTransport(handler))

    monkeypatch.setattr(TelegramBotClient, "__init__", patched_init)

    ok = await telegram_channel.send("999", _payload())
    assert ok is True
    assert "/sendMessage" in seen["url"]
    assert (
        b"\\u041d\\u043e\\u0432\\u044b\\u0439 \\u0437\\u0432\\u043e\\u043d\\u043e\\u043a" in seen["body"]
        or "Новый звонок".encode() in seen["body"]
    )
