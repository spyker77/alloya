import pytest

from src.enums.notification import NotificationEventEnum
from src.notifications.base import (
    NotificationDeliveryError,
    NotificationPayload,
)
from src.notifications.email import channel as email_channel
from src.notifications.email.channel import send as email_send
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
