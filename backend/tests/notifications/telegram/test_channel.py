from html.parser import HTMLParser

import httpx2
import orjson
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


@pytest.mark.parametrize("word", ["Длинный результат ", "<script>&консультация</script>", "😀🦷"])
async def test_long_reports_preserve_valid_markup_and_the_details_link(monkeypatch, word):
    payload = NotificationPayload(
        event=NotificationEventEnum.NEW_CALL,
        subject="Новый звонок " + word * 500,
        body_text=word * 5000,
        link="https://alloya.ru/dashboard/calls/abc?one=1&two=2",
    )
    seen = []

    def receive(request):
        seen.append(orjson.loads(request.content))
        return httpx2.Response(200, json={"ok": True, "result": {"message_id": 1}})

    client = TelegramBotClient("test-token", "", transport=httpx2.MockTransport(receive))
    monkeypatch.setattr(telegram_channel, "TelegramBotClient", lambda **kwargs: client)
    monkeypatch.setattr("src.config.CONFIG.TELEGRAM_BOT_TOKEN", "test-token")
    assert await telegram_channel.send("999", payload)

    tags, text, links = [], [], []
    parser = HTMLParser(convert_charrefs=True)

    def start(tag, attrs):
        assert tag in {"b", "a"}
        tags.append(tag)
        if tag == "a":
            links.append(dict(attrs)["href"])

    def end(tag):
        assert tags.pop() == tag

    parser.handle_starttag = start
    parser.handle_endtag = end
    parser.handle_data = text.append
    parser.feed(seen[0]["text"])
    parser.close()
    assert tags == []
    displayed = "".join(text)
    assert len(displayed.encode("utf-16-le")) // 2 <= 4096
    assert "Полный итог — по ссылке" in displayed
    assert displayed.endswith("Открыть в аллоя")
    assert links == [payload.link]
    assert seen[0]["parse_mode"] == "HTML"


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
