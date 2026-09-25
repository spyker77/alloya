import httpx2
import pytest

from src.enums.notification import NotificationEventEnum
from src.notifications.base import (
    NotificationConfigError,
    NotificationDeliveryError,
    NotificationPayload,
)
from src.notifications.max import channel as max_channel
from src.notifications.max.channel import _render_html as max_render_html
from src.notifications.max.channel import send as max_send
from src.notifications.max.client import MaxBotClient


def _payload(**overrides) -> NotificationPayload:
    return NotificationPayload(
        event=NotificationEventEnum.NEW_CALL,
        subject="Новый звонок",
        body_text="Длительность: 1 мин",
        link="https://alloya.ru/dashboard/calls/abc",
        **overrides,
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
