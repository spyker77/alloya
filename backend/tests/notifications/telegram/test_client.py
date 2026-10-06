import base64
import traceback

import httpx2
import orjson
import pytest
from scripts.configure_telegram import configure_telegram

from src.notifications.base import (
    NotificationAuthError,
    NotificationConfigError,
    NotificationDeliveryError,
)
from src.notifications.telegram.client import TelegramBotClient
from tests._webhook_receiver import Receiver


def _ok(result) -> httpx2.Response:
    return httpx2.Response(200, json={"ok": True, "result": result})


def _not_ok(description: str) -> httpx2.Response:
    return httpx2.Response(200, json={"ok": False, "description": description})


def _http_status(status: int, body: dict | None = None) -> httpx2.Response:
    return httpx2.Response(status, json=body or {})


def test_constructor_rejects_empty_token():
    with pytest.raises(NotificationConfigError):
        TelegramBotClient("", "")


def test_base_url_includes_token():
    client = TelegramBotClient("123:abc", "")
    assert client.base_url == "https://api.telegram.org/bot123:abc"


@pytest.mark.parametrize(
    "proxy_url",
    ["socks5://proxy.example:1080", "http://", "https://proxy.example/path", "https://proxy.example?token=secret"],
)
def test_proxy_configuration_rejects_unsupported_routes_without_disclosing_credentials(proxy_url):
    with pytest.raises(NotificationConfigError, match="Telegram proxy") as error:
        TelegramBotClient("123:abc", proxy_url=proxy_url)
    assert proxy_url not in str(error.value)


async def test_proxy_connect_is_scoped_and_a_refusal_does_not_send_bot_credentials():
    receiver = Receiver(status_codes=[407])
    await receiver.start()
    try:
        client = TelegramBotClient("123:abc", proxy_url=f"http://egress:secret@127.0.0.1:{receiver.port}")
        with pytest.raises(NotificationDeliveryError, match="ProxyError") as error:
            await client.send_message("999", "Private notification")
        assert len(receiver.received) == 1
        request = receiver.received[0]
        assert request.path == "api.telegram.org:443"
        assert request.headers["proxy-authorization"] == "Basic " + base64.b64encode(b"egress:secret").decode()
        assert request.body == b""
        assert "123:abc" not in str(request)
        assert "Private notification" not in str(request)
        assert "secret" not in str(error.value)
        assert "123:abc" not in str(error.value)
    finally:
        await receiver.stop()


async def test_direct_route_does_not_inherit_environment_proxy(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://unrelated.example:8080")
    observed = {}
    original = httpx2.AsyncClient

    def client(**kwargs):
        observed.update(kwargs)
        kwargs["transport"] = httpx2.MockTransport(lambda request: _ok({"id": 999}))
        return original(**kwargs)

    monkeypatch.setattr(httpx2, "AsyncClient", client)
    assert await TelegramBotClient("123:abc", proxy_url="").get_me() == {"id": 999}
    assert observed["proxy"] is None
    assert observed["trust_env"] is False


async def test_send_message_posts_html_body():
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["body"] = request.content
        return _ok({"message_id": 42, "chat": {"id": 7}})

    client = TelegramBotClient("123:abc", "", transport=httpx2.MockTransport(handler))
    result = await client.send_message(chat_id="7", text="<b>hi</b>")

    assert seen["method"] == "POST"
    assert seen["path"].endswith("/sendMessage")
    assert b"<b>hi</b>" in seen["body"]
    assert b'"parse_mode":"HTML"' in seen["body"]
    assert result["message_id"] == 42


async def test_send_message_preserves_the_renderers_html_and_entities():
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["body"] = request.content
        return _ok({"message_id": 1, "chat": {"id": 7}})

    client = TelegramBotClient("123:abc", "", transport=httpx2.MockTransport(handler))
    long_text = "<b>" + "&amp;" * 1000 + "</b>"
    await client.send_message(chat_id="7", text=long_text)
    body = orjson.loads(seen["body"])
    assert body["text"] == long_text


async def test_get_me_returns_dict():
    def handler(_: httpx2.Request) -> httpx2.Response:
        return _ok({"id": 999, "username": "alloya_bot", "is_bot": True})

    client = TelegramBotClient("123:abc", "", transport=httpx2.MockTransport(handler))
    me = await client.get_me()
    assert me["username"] == "alloya_bot"


async def test_send_message_raises_on_not_ok_envelope():
    client = TelegramBotClient(
        "123:abc",
        "",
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
        "",
        transport=httpx2.MockTransport(lambda r: _http_status(status, {"description": "boom"})),
    )
    with pytest.raises(expected_exc):
        await client.send_message(chat_id="7", text="hi")


async def test_network_error_raises_delivery_error():
    def handler(_: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("connection refused at https://api.telegram.org/bot123:abc/getMe")

    client = TelegramBotClient("123:abc", "", transport=httpx2.MockTransport(handler))
    with pytest.raises(NotificationDeliveryError, match="network failure") as exc:
        await client.get_me()
    assert "123:abc" not in str(exc.value)
    assert "123:abc" not in "".join(traceback.format_exception(exc.value))


async def test_webhook_registration_preserves_updates_and_limits_delivery():
    seen = []

    def handler(request):
        seen.append((request.url.path, orjson.loads(request.content)))
        return _ok(
            True
            if request.url.path.endswith("/setWebhook")
            else {"url": "https://alloya.ru/api/webhook/notifications/telegram"}
        )

    client = TelegramBotClient("123:abc", "", transport=httpx2.MockTransport(handler))
    endpoint = "https://alloya.ru/api/webhook/notifications/telegram"
    await client.set_webhook(endpoint, "test-secret")
    assert (await client.get_webhook_info())["url"] == endpoint
    assert seen == [
        (
            "/bot123:abc/setWebhook",
            {
                "url": endpoint,
                "secret_token": "test-secret",
                "allowed_updates": ["message"],
                "drop_pending_updates": False,
            },
        ),
        ("/bot123:abc/getWebhookInfo", {}),
    ]


@pytest.mark.parametrize(
    "registered,apply,expected", [("", False, 1), ("", True, 0), ("https://other.example/hook", True, None)]
)
async def test_configuration_checks_authentication_and_does_not_steal_another_webhook(
    configured_telegram,
    monkeypatch,
    registered,
    apply,
    expected,
):
    monkeypatch.setattr("src.config.CONFIG.TELEGRAM_PROXY_URL", "https://egress.example:8443")
    writes = []
    routes = []
    endpoint = "https://alloya.ru/api/webhook/notifications/telegram"

    def handler(request):
        nonlocal registered
        if request.url.host == "alloya.ru":
            assert orjson.loads(request.content) == {}
            return httpx2.Response(
                200 if request.headers.get("X-Telegram-Bot-Api-Secret-Token") == "telegram-webhook-secret" else 403
            )
        if request.url.path.endswith("/getMe"):
            return _ok({"username": "alloya_test_bot"})
        if request.url.path.endswith("/getWebhookInfo"):
            return _ok({"url": registered, "allowed_updates": ["message"]})
        assert request.url.path.endswith("/setWebhook")
        writes.append(orjson.loads(request.content))
        registered = writes[-1]["url"]
        return _ok(True)

    original = httpx2.AsyncClient

    def client(**kwargs):
        proxy = kwargs.pop("proxy", None)
        routes.append(str(proxy.url) if proxy is not None else None)
        kwargs["transport"] = httpx2.MockTransport(handler)
        return original(**kwargs)

    monkeypatch.setattr(httpx2, "AsyncClient", client)
    if expected is None:
        with pytest.raises(NotificationConfigError, match="Another webhook"):
            await configure_telegram("https://alloya.ru", apply)
        assert writes == []
    else:
        assert await configure_telegram("https://alloya.ru", apply) == expected
        assert len(writes) == int(apply)
        if writes:
            assert writes[0]["url"] == endpoint
    assert routes[0] == "https://egress.example:8443"
    assert routes.count(None) == 1
