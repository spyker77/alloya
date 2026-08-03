import httpx2
import orjson
import pytest

from src.notifications.base import (
    NotificationAuthError,
    NotificationConfigError,
    NotificationDeliveryError,
)
from src.notifications.max.client import MaxBotClient


def _ok(body) -> httpx2.Response:
    return httpx2.Response(200, json=body)


def _http_status(status: int, body: dict | None = None) -> httpx2.Response:
    return httpx2.Response(status, json=body or {})


def test_constructor_rejects_empty_token():
    with pytest.raises(NotificationConfigError):
        MaxBotClient("")


async def test_send_message_to_user_uses_bare_authorization_header():
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["query"] = dict(request.url.params)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = request.content
        return _ok({"message": {"id": "abc"}})

    client = MaxBotClient("secret-token", transport=httpx2.MockTransport(handler))
    result = await client.send_message_to_user(user_id="42", text="привет")

    assert seen["method"] == "POST"
    assert seen["path"] == "/messages"
    # MAX uses the bare token, NOT a Bearer token — verifying that the
    # client doesn't accidentally prepend "Bearer".
    assert seen["auth"] == "secret-token"
    assert seen["query"]["user_id"] == "42"
    assert "привет".encode() in seen["body"]
    assert result["message"]["id"] == "abc"


async def test_send_message_truncates_to_4000_chars():
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["body"] = request.content
        return _ok({"message": {}})

    client = MaxBotClient("token", transport=httpx2.MockTransport(handler))
    long_text = "x" * 5000
    await client.send_message_to_user(user_id="1", text=long_text)
    # The text field should be truncated to exactly 4000 chars even though
    # the caller supplied 5000.
    body = orjson.loads(seen["body"])
    assert len(body["text"]) == 4000
    assert body["text"] == "x" * 4000


async def test_send_message_with_link_attaches_inline_keyboard():
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["body"] = request.content
        return _ok({"message": {}})

    client = MaxBotClient("token", transport=httpx2.MockTransport(handler))
    await client.send_message_to_user(
        user_id="1",
        text="hello",
        link_url="https://alloya.ru/dashboard",
        link_label="Открыть",
    )
    assert b"inline_keyboard" in seen["body"]
    assert b"https://alloya.ru/dashboard" in seen["body"]


async def test_get_me_returns_dict():
    def handler(_: httpx2.Request) -> httpx2.Response:
        return _ok({"user_id": 5, "name": "Alloya", "is_bot": True})

    client = MaxBotClient("token", transport=httpx2.MockTransport(handler))
    me = await client.get_me()
    assert me["user_id"] == 5


@pytest.mark.parametrize(
    "status,expected_exc",
    [
        (401, NotificationAuthError),
        (403, NotificationAuthError),
        (404, NotificationDeliveryError),
        (429, NotificationDeliveryError),
        (400, NotificationConfigError),
        (500, NotificationDeliveryError),
    ],
)
async def test_http_error_mapping(status, expected_exc):
    client = MaxBotClient(
        "token",
        transport=httpx2.MockTransport(lambda r: _http_status(status, {"error": "boom"})),
    )
    with pytest.raises(expected_exc):
        await client.send_message_to_user(user_id="1", text="hi")
