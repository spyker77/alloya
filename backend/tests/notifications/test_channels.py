import httpx2
import pytest

from src.enums.notification import NotificationEventEnum
from src.notifications.base import (
    NotificationConfigError,
    NotificationDeliveryError,
    NotificationPayload,
)
from src.notifications.email import channel as email_channel
from src.notifications.email.channel import send as email_send
from src.notifications.max import channel as max_channel
from src.notifications.max.channel import _render_html as max_render_html
from src.notifications.max.channel import send as max_send
from src.notifications.max.client import MaxBotClient
from src.notifications.telegram import channel as telegram_channel
from src.notifications.telegram.channel import _render_html as telegram_render_html
from src.notifications.telegram.channel import send as telegram_send
from src.notifications.telegram.client import TelegramBotClient
from src.services.email import render_notification_email


def _payload(**overrides) -> NotificationPayload:
    return NotificationPayload(
        event=NotificationEventEnum.NEW_CALL,
        subject="Новый звонок",
        body_text="Длительность: 1 мин",
        link="https://alloya.ru/dashboard/calls/abc",
        **overrides,
    )


def test_email_fallback_html_renders_subject_and_link():
    html = render_notification_email("Новый звонок", "hello\nworld", "https://alloya.ru/x")
    assert "<h1>Новый звонок</h1>" in html
    assert "hello<br>world" in html
    assert 'href="https://alloya.ru/x"' in html


def test_email_fallback_escapes_content_without_requiring_a_link():
    html = render_notification_email("<b>Тема</b>", "<img src=x onerror=alert(1)>\nСледующая строка", None)
    assert "<b>Тема</b>" not in html
    assert "&lt;b&gt;Тема&lt;/b&gt;" in html
    assert "<img src=x" not in html
    assert "<br>Следующая строка" in html
    assert 'class="cta-button"' not in html


async def test_email_send_raises_when_destination_blank():
    with pytest.raises(NotificationDeliveryError):
        await email_send("", _payload())


async def test_email_send_invokes_infrastructure(monkeypatch):
    seen: dict = {}

    async def _fake_send_email(to: str, subject: str, html: str) -> bool:
        seen["to"] = to
        seen["subject"] = subject
        seen["html"] = html
        return True

    monkeypatch.setattr(email_channel, "send_email", _fake_send_email)

    ok = await email_channel.send("user@example.com", _payload())
    assert ok is True
    assert seen["to"] == "user@example.com"
    assert seen["subject"] == "Новый звонок"
    assert "Длительность: 1 мин" in seen["html"]
    assert "Политика конфиденциальности" in seen["html"]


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


def test_max_render_html_includes_subject_and_body():
    html = max_render_html(_payload())
    assert "<b>Новый звонок</b>" in html
    assert "Длительность: 1 мин" in html


async def test_max_send_raises_when_destination_blank():
    with pytest.raises(NotificationDeliveryError):
        await max_send("", _payload())


async def test_max_send_raises_when_token_missing(monkeypatch):
    monkeypatch.setattr("src.config.CONFIG.MAX_BOT_TOKEN", "")
    with pytest.raises(NotificationConfigError):
        await max_send("42", _payload())


async def test_max_send_calls_bot_api(monkeypatch):
    monkeypatch.setattr("src.config.CONFIG.MAX_BOT_TOKEN", "test-token")

    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["url"] = str(request.url)
        seen["body"] = request.content
        seen["auth"] = request.headers.get("authorization")
        return httpx2.Response(200, json={"message": {"id": "abc"}})

    real_init = MaxBotClient.__init__

    def patched_init(self, bot_token, timeout=8.0, transport=None):
        real_init(self, bot_token, timeout=timeout, transport=httpx2.MockTransport(handler))

    monkeypatch.setattr(MaxBotClient, "__init__", patched_init)

    ok = await max_channel.send("42", _payload())
    assert ok is True
    assert "/messages" in seen["url"]
    assert "user_id=42" in seen["url"]
    assert seen["auth"] == "test-token"
    assert b"inline_keyboard" in seen["body"]
