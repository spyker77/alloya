from unittest.mock import AsyncMock, patch

import httpx2
import pytest

from src.infrastructure.email import send_email


def _ok_response() -> httpx2.Response:
    return httpx2.Response(
        200,
        json={"status": "success", "job_id": "test_job"},
        request=httpx2.Request("POST", "https://goapi.unisender.ru/ru/transactional/api/v1/email/send.json"),
    )


def _error_response(status_code: int) -> httpx2.Response:
    return httpx2.Response(
        status_code,
        json={"status": "error", "message": "fail"},
        request=httpx2.Request("POST", "https://goapi.unisender.ru/ru/transactional/api/v1/email/send.json"),
    )


@pytest.mark.parametrize(
    "to,reply_to,expected_recipients,expected_reply_to",
    [
        ("user@example.com", None, [{"email": "user@example.com"}], None),
        (
            ["user1@example.com", "user2@example.com"],
            None,
            [{"email": "user1@example.com"}, {"email": "user2@example.com"}],
            None,
        ),
        ("user@example.com", "support@example.com", [{"email": "user@example.com"}], "support@example.com"),
    ],
)
async def test_send_email_success(to, reply_to, expected_recipients, expected_reply_to):
    mock_post = AsyncMock(return_value=_ok_response())
    with (
        patch("src.infrastructure.email.CONFIG") as mock_config,
        patch("src.infrastructure.email.httpx2.AsyncClient") as mock_client_cls,
    ):
        mock_config.EMAIL_ENABLED = True
        mock_config.UNIONE_API_KEY = "test_key"
        mock_config.EMAIL_HELLO = "hello@alloya.ru"
        mock_client = AsyncMock()
        mock_client.post = mock_post
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client_cls.return_value = mock_client

        result = await send_email(to=to, subject="Test", html="<p>Test</p>", reply_to=reply_to)

    assert result is True
    mock_post.assert_called_once()
    call_kwargs = mock_post.call_args
    body = call_kwargs.kwargs["json"]
    assert body["message"]["recipients"] == expected_recipients
    assert body["message"]["from_email"] == "hello@alloya.ru"
    assert body["message"]["from_name"] == "аллоя"
    assert body["message"]["subject"] == "Test"
    assert body["message"]["body"]["html"] == "<p>Test</p>"
    if expected_reply_to:
        assert body["message"]["reply_to"] == expected_reply_to
    else:
        assert "reply_to" not in body["message"]


@pytest.mark.parametrize(
    "email_enabled,api_key,recipients,reason",
    [
        (False, "test_key", ["user@example.com"], "email disabled"),
        (True, "", ["user@example.com"], "no API key"),
        (True, "test_key", [], "no recipients"),
    ],
)
async def test_send_email_should_not_send(email_enabled, api_key, recipients, reason):
    with (
        patch("src.infrastructure.email.CONFIG") as mock_config,
        patch("src.infrastructure.email.httpx2.AsyncClient") as mock_client_cls,
    ):
        mock_config.EMAIL_ENABLED = email_enabled
        mock_config.UNIONE_API_KEY = api_key

        result = await send_email(to=recipients, subject="Test", html="<p>Test</p>")

    assert result is False, f"Should not send when {reason}"
    mock_client_cls.assert_not_called()


async def test_send_email_exception():
    mock_post = AsyncMock(side_effect=Exception("Unexpected"))
    with (
        patch("src.infrastructure.email.CONFIG") as mock_config,
        patch("src.infrastructure.email.httpx2.AsyncClient") as mock_client_cls,
    ):
        mock_config.EMAIL_ENABLED = True
        mock_config.UNIONE_API_KEY = "test_key"
        mock_client = AsyncMock()
        mock_client.post = mock_post
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client_cls.return_value = mock_client

        result = await send_email(to="user@example.com", subject="Test", html="<p>Test</p>")

    assert result is False


@pytest.mark.parametrize(
    "side_effects",
    [
        # HTTP 429 twice then success.
        [_error_response(429), _error_response(429), _ok_response()],
        # HTTP 500 twice then success.
        [_error_response(500), _error_response(500), _ok_response()],
        # OSError twice then success.
        [OSError("Connection refused"), OSError("Connection refused"), _ok_response()],
    ],
)
async def test_send_email_retries_on_transient_error(side_effects):
    mock_post = AsyncMock(side_effect=side_effects)
    with (
        patch("src.infrastructure.email.CONFIG") as mock_config,
        patch("src.infrastructure.email.httpx2.AsyncClient") as mock_client_cls,
        patch("src.infrastructure.email.EMAIL_MIN_WAIT", 0),
        patch("src.infrastructure.email.EMAIL_MAX_WAIT", 0),
    ):
        mock_config.EMAIL_ENABLED = True
        mock_config.UNIONE_API_KEY = "test_key"
        mock_client = AsyncMock()
        mock_client.post = mock_post
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client_cls.return_value = mock_client

        result = await send_email(to="user@example.com", subject="Test", html="<p>Test</p>")

    assert result is True
    assert mock_post.call_count == 3


async def test_send_email_does_not_retry_deterministic_client_errors():
    # 403 (bad key) won't heal — exactly one attempt, no backoff burn.
    mock_post = AsyncMock(return_value=_error_response(403))
    with (
        patch("src.infrastructure.email.CONFIG") as mock_config,
        patch("src.infrastructure.email.httpx2.AsyncClient") as mock_client_cls,
        patch("src.infrastructure.email.EMAIL_MIN_WAIT", 0),
        patch("src.infrastructure.email.EMAIL_MAX_WAIT", 0),
    ):
        mock_config.EMAIL_ENABLED = True
        mock_config.UNIONE_API_KEY = "test_key"
        mock_client = AsyncMock()
        mock_client.post = mock_post
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client_cls.return_value = mock_client

        result = await send_email(to="user@example.com", subject="Test", html="<p>Test</p>")

    assert result is False
    assert mock_post.call_count == 1


async def test_send_email_exhausts_retries_on_persistent_error():
    mock_post = AsyncMock(return_value=_error_response(429))
    with (
        patch("src.infrastructure.email.CONFIG") as mock_config,
        patch("src.infrastructure.email.httpx2.AsyncClient") as mock_client_cls,
        patch("src.infrastructure.email.EMAIL_MIN_WAIT", 0),
        patch("src.infrastructure.email.EMAIL_MAX_WAIT", 0),
    ):
        mock_config.EMAIL_ENABLED = True
        mock_config.UNIONE_API_KEY = "test_key"
        mock_client = AsyncMock()
        mock_client.post = mock_post
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client_cls.return_value = mock_client

        result = await send_email(to="user@example.com", subject="Test", html="<p>Test</p>")

    assert result is False
    assert mock_post.call_count == 3
