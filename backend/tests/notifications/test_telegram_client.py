import httpx2
import orjson
import pytest

from src.notifications.base import (
    NotificationAuthError,
    NotificationConfigError,
    NotificationDeliveryError,
)
from src.notifications.telegram.client import TelegramBotClient


def _ok(result) -> httpx2.Response:
    return httpx2.Response(200, json={"ok": True, "result": result})


def _not_ok(description: str) -> httpx2.Response:
    return httpx2.Response(200, json={"ok": False, "description": description})


def _http_status(status: int, body: dict | None = None) -> httpx2.Response:
    return httpx2.Response(status, json=body or {})


def test_constructor_rejects_empty_token():
    with pytest.raises(NotificationConfigError):
        TelegramBotClient("")


def test_base_url_includes_token():
    client = TelegramBotClient("123:abc")
    assert client.base_url == "https://api.telegram.org/bot123:abc"


async def test_send_message_posts_html_body():
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["body"] = request.content
        return _ok({"message_id": 42, "chat": {"id": 7}})

    client = TelegramBotClient("123:abc", transport=httpx2.MockTransport(handler))
    result = await client.send_message(chat_id="7", text="<b>hi</b>")

    assert seen["method"] == "POST"
    assert seen["path"].endswith("/sendMessage")
    assert b"<b>hi</b>" in seen["body"]
    assert b'"parse_mode":"HTML"' in seen["body"]
    assert result["message_id"] == 42


async def test_send_message_truncates_to_4096_chars():
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["body"] = request.content
        return _ok({"message_id": 1, "chat": {"id": 7}})

    client = TelegramBotClient("123:abc", transport=httpx2.MockTransport(handler))
    long_text = "x" * 5000
    await client.send_message(chat_id="7", text=long_text)
    body = orjson.loads(seen["body"])
    assert len(body["text"]) == 4096
    assert body["text"] == "x" * 4096


async def test_get_me_returns_dict():
    def handler(_: httpx2.Request) -> httpx2.Response:
        return _ok({"id": 999, "username": "alloya_bot", "is_bot": True})

    client = TelegramBotClient("123:abc", transport=httpx2.MockTransport(handler))
    me = await client.get_me()
    assert me["username"] == "alloya_bot"


async def test_send_message_raises_on_not_ok_envelope():
    client = TelegramBotClient(
        "123:abc",
        transport=httpx2.MockTransport(lambda r: _not_ok("Bad Request: chat not found")),
    )
    with pytest.raises(NotificationDeliveryError, match="chat not found"):
        await client.send_message(chat_id="7", text="hi")


@pytest.mark.parametrize(
    "status,expected_exc",
    [
        (401, NotificationAuthError),
        (404, NotificationAuthError),
        (403, NotificationDeliveryError),
        (429, NotificationDeliveryError),
        (400, NotificationConfigError),
        (500, NotificationDeliveryError),
    ],
)
async def test_http_error_mapping(status, expected_exc):
    client = TelegramBotClient(
        "123:abc",
        transport=httpx2.MockTransport(lambda r: _http_status(status, {"description": "boom"})),
    )
    with pytest.raises(expected_exc):
        await client.send_message(chat_id="7", text="hi")


async def test_network_error_raises_delivery_error():
    def handler(_: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("connection refused")

    client = TelegramBotClient("123:abc", transport=httpx2.MockTransport(handler))
    with pytest.raises(NotificationDeliveryError, match="network failure"):
        await client.get_me()
