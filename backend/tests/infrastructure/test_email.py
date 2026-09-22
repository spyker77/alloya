import asyncio
import logging
from email.header import decode_header, make_header
from email.utils import parseaddr
from unittest.mock import AsyncMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from src import logging_config
from src.enums.telephony import CallStatusEnum, MessageKindEnum, SpeakerEnum
from src.infrastructure import email
from src.services.call import CallService
from src.taskiq.tasks.email import (
    send_password_reset_email_task,
    send_transcript_email_task,
    send_verification_email_task,
)


@pytest.fixture
async def postbox_server(monkeypatch):
    state = {
        "requests": [],
        "responses": [(200, {"MessageId": "postbox-test-message"})],
        "received": asyncio.Event(),
        "release": None,
    }

    async def receive(request):
        state["requests"].append({"body": await request.json(), "headers": dict(request.headers)})
        state["received"].set()
        if state["release"] is not None:
            await state["release"].wait()
        status, body = state["responses"][min(len(state["requests"]) - 1, len(state["responses"]) - 1)]
        if status == 0:
            request.transport.close()
            return web.Response()
        return web.json_response(body, status=status)

    app = web.Application()
    app.router.add_post("/v2/email/outbound-emails", receive)
    async with TestServer(app) as server:
        monkeypatch.setattr(email.CONFIG, "EMAIL_ENABLED", True)
        monkeypatch.setattr(email.CONFIG, "POSTBOX_ACCESS_KEY", "postbox-test-access")
        monkeypatch.setattr(email.CONFIG, "POSTBOX_SECRET_KEY", "postbox-test-secret")
        monkeypatch.setattr(email.CONFIG, "POSTBOX_ENDPOINT", str(server.make_url("/")).rstrip("/"))
        monkeypatch.setattr(email.CONFIG, "POSTBOX_REGION", "ru-central1")
        monkeypatch.setattr(email.CONFIG, "EMAIL_DOMAIN", "alloya.ru")
        yield state


@pytest.mark.parametrize(
    "recipients,reply_to,destination",
    [
        ("owner@example.com", None, {"ToAddresses": ["owner@example.com"]}),
        (
            ["owner@example.com", "manager@example.com"],
            "support@example.com",
            {"BccAddresses": ["owner@example.com", "manager@example.com"]},
        ),
        (["owner@example.com", "owner@example.com"], None, {"ToAddresses": ["owner@example.com"]}),
    ],
)
async def test_send_email_signed_request_preserves_content_and_recipient_privacy(
    postbox_server,
    recipients,
    reply_to,
    destination,
    caplog,
):
    caplog.set_level(logging.INFO, logger=email.__name__)
    subject = "Звонок от Анны"
    html = "<p>Здравствуйте, Анна! Запись на 12:30</p>"

    assert await email.send_email(recipients, subject, html, reply_to) is True

    assert len(postbox_server["requests"]) == 1
    wire = postbox_server["requests"][0]
    body = wire["body"]
    display_name, sender = parseaddr(body["FromEmailAddress"])
    assert str(make_header(decode_header(display_name))) == "аллоя"
    assert sender == "hello@alloya.ru"
    assert body["Destination"] == destination
    assert body["Content"]["Simple"] == {
        "Subject": {"Data": subject, "Charset": "UTF-8"},
        "Body": {"Html": {"Data": html, "Charset": "UTF-8"}},
    }
    if reply_to is None:
        assert "ReplyToAddresses" not in body
    else:
        assert body["ReplyToAddresses"] == [reply_to]
    authorization = wire["headers"]["Authorization"]
    assert authorization.startswith("AWS4-HMAC-SHA256 Credential=postbox-test-access/")
    assert "/ru-central1/ses/aws4_request" in authorization
    assert "X-Amz-Date" in wire["headers"]
    assert "postbox-test-secret" not in str(wire)
    assert "Email accepted by Postbox" in caplog.text
    assert "postbox-test-message" in caplog.text
    for private in ("Анна", subject, html, "owner@example.com", "manager@example.com", "postbox-test-secret"):
        assert private not in caplog.text


@pytest.mark.parametrize(
    "enabled,access_key,secret_key,recipients",
    [
        (False, "access", "secret", ["owner@example.com"]),
        (True, "", "secret", ["owner@example.com"]),
        (True, "access", "", ["owner@example.com"]),
        (True, "access", "secret", []),
    ],
)
async def test_send_email_without_configuration_or_recipients_never_creates_a_client(
    monkeypatch,
    enabled,
    access_key,
    secret_key,
    recipients,
):
    monkeypatch.setattr(email.CONFIG, "EMAIL_ENABLED", enabled)
    monkeypatch.setattr(email.CONFIG, "POSTBOX_ACCESS_KEY", access_key)
    monkeypatch.setattr(email.CONFIG, "POSTBOX_SECRET_KEY", secret_key)
    with patch.object(email, "get_session") as session:
        assert await email.send_email(recipients, "Проверка", "<p>Проверка</p>") is False
    session.assert_not_called()


@pytest.mark.parametrize(
    "status,code,recovers,expected_attempts",
    [
        (429, "TooManyRequestsException", True, 3),
        (503, "ServiceUnavailableException", True, 3),
        (0, "ConnectionClosed", True, 3),
        (403, "AccessDeniedException", True, 1),
        (400, "BadRequestException", True, 1),
        (400, "MessageRejected", True, 1),
        (429, "TooManyRequestsException", False, 3),
    ],
)
async def test_send_email_retries_only_transient_rejections(
    postbox_server, status, code, recovers, expected_attempts, caplog
):
    rejected = (status, {"Code": code, "message": "Rejected owner@example.com: Анна"})
    postbox_server["responses"] = [rejected, rejected]
    if recovers:
        postbox_server["responses"].append((200, {"MessageId": "postbox-retried-message"}))

    result = await email.send_email("owner@example.com", "Анна", "<p>Личные данные</p>")

    assert result is (recovers and expected_attempts == 3)
    assert len(postbox_server["requests"]) == expected_attempts
    assert all(item["body"] == postbox_server["requests"][0]["body"] for item in postbox_server["requests"])
    assert "owner@example.com" not in caplog.text
    assert "Анна" not in caplog.text


async def test_send_email_missing_receipt_is_not_success_and_is_not_resubmitted(postbox_server, caplog):
    postbox_server["responses"] = [(200, {})]

    assert await email.send_email("owner@example.com", "Проверка", "<p>Проверка</p>") is False
    assert len(postbox_server["requests"]) == 1
    assert "Postbox returned no message ID" in caplog.text


async def test_send_email_client_setup_failure_is_reported_without_private_data(postbox_server, caplog):
    with patch.object(email, "get_session", side_effect=RuntimeError("owner@example.com secret-key")):
        assert await email.send_email("owner@example.com", "Проверка", "<p>Проверка</p>") is False

    assert postbox_server["requests"] == []
    assert "RuntimeError" in caplog.text
    assert "owner@example.com" not in caplog.text
    assert "secret-key" not in caplog.text


async def test_send_email_cancellation_propagates_without_resubmitting(postbox_server):
    postbox_server["release"] = asyncio.Event()
    task = asyncio.create_task(email.send_email("owner@example.com", "Проверка", "<p>Проверка</p>"))
    try:
        await asyncio.wait_for(postbox_server["received"].wait(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(postbox_server["requests"]) == 1
    finally:
        postbox_server["release"].set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_send_email_read_timeout_is_bounded_and_reported(postbox_server, monkeypatch, caplog):
    postbox_server["release"] = asyncio.Event()
    monkeypatch.setattr(
        email, "EMAIL_CLIENT_CONFIG", email.EMAIL_CLIENT_CONFIG.merge(email.AioConfig(read_timeout=0.05))
    )
    try:
        with patch("aiobotocore.endpoint.AioEndpoint._sleep", new_callable=AsyncMock):
            assert await email.send_email("owner@example.com", "Проверка", "<p>Проверка</p>") is False
        assert len(postbox_server["requests"]) == 3
        assert "ReadTimeoutError" in caplog.text
    finally:
        postbox_server["release"].set()


@pytest.mark.parametrize(
    "task,link",
    [
        (send_verification_email_task, "/verify-email?token=postbox-test-token"),
        (send_password_reset_email_task, "/password/reset?token=postbox-test-token"),
    ],
)
@pytest.mark.parametrize("accepted", [True, False])
async def test_auth_email_task_renders_and_submits_through_the_real_sender(postbox_server, task, link, accepted):
    if not accepted:
        postbox_server["responses"] = [(400, {"Code": "MailFromDomainNotVerifiedException", "message": "Unverified"})]
        with pytest.raises(RuntimeError, match="email failed"):
            await task("owner@example.com", "postbox-test-token")
    else:
        assert await task("owner@example.com", "postbox-test-token") == {"status": "sent"}

    assert len(postbox_server["requests"]) == 1
    body = postbox_server["requests"][0]["body"]
    assert body["Destination"] == {"ToAddresses": ["owner@example.com"]}
    html = body["Content"]["Simple"]["Body"]["Html"]["Data"]
    assert f'href="{email.CONFIG.PUBLIC_BASE_URL}{link}"' in html
    assert email.CONFIG.PRIVACY_URL in html


@pytest.mark.parametrize("accepted", [True, False])
async def test_call_report_delivers_all_saved_recipients_through_the_real_sender(
    postbox_server,
    db_session,
    test_user,
    create_assistant,
    create_call,
    create_message,
    accepted,
):
    recipients = ["reception@example.com", "manager@example.com"]
    assistant = await create_assistant(transcript_email_recipients=recipients)
    config = await CallService(db_session).load_assistant_config(assistant.id, test_user.workspace_id)
    assert config.transcript_email_recipients == recipients
    call = await create_call(
        assistant_id=assistant.id,
        status=CallStatusEnum.COMPLETED,
        assistant_config=config.model_dump(mode="json"),
        summary="Проверка отправки нескольким получателям",
    )
    for sequence, kind, content in (
        (0, MessageKindEnum.SPEECH, "Первая реплика <script>alert('untrusted')</script>"),
        (1, MessageKindEnum.WHISPER, "PRIVATE_INSTRUCTION"),
        (2, MessageKindEnum.SPEECH, "Ответ специалиста"),
    ):
        await create_message(call.id, speaker=SpeakerEnum.ASSISTANT, kind=kind, content=content, sequence=sequence)
    await db_session.commit()
    if not accepted:
        postbox_server["responses"] = [(400, {"Code": "BadRequestException", "message": "Invalid destination"})]

    result = await send_transcript_email_task(str(call.id), config.transcript_email_recipients)

    assert result["status"] == ("sent" if accepted else "failed")
    assert len(postbox_server["requests"]) == 1
    wire = postbox_server["requests"][0]
    assert wire["body"]["Destination"] == {"BccAddresses": recipients}
    assert wire["headers"]["Authorization"].startswith("AWS4-HMAC-SHA256 ")
    html = wire["body"]["Content"]["Simple"]["Body"]["Html"]["Data"]
    assert "Проверка отправки нескольким получателям" in html
    assert html.index("Первая реплика") < html.index("Ответ специалиста")
    assert "&lt;script&gt;" in html and "<script>" not in html
    assert "PRIVATE_INSTRUCTION" not in html
    assert email.CONFIG.call_url(call.id) in html
    assert all(recipient not in html for recipient in recipients)


async def test_debug_logging_does_not_expose_auth_email_contents(postbox_server, monkeypatch, capsys):
    monkeypatch.setattr(logging_config, "_logging_configured", False)
    monkeypatch.setattr(logging_config, "_add_otlp_log_export", lambda: None)
    root = logging.getLogger()
    handlers = root.handlers[:]
    access = logging.getLogger("uvicorn.access")
    filters = access.filters[:]
    levels = {
        name: logging.getLogger(name).level
        for name in ("", "uvicorn.access", "fastapi", "sqlalchemy.engine", *logging_config.HTTP_CLIENT_LOGGERS)
    }
    try:
        logging_config.setup_logging("DEBUG")
        assert await send_verification_email_task("owner@example.com", "private-verification-token") == {
            "status": "sent"
        }
        wire = postbox_server["requests"][0]["body"]
        assert "private-verification-token" in wire["Content"]["Simple"]["Body"]["Html"]["Data"]
        captured = capsys.readouterr().out
        assert "Email accepted by Postbox" in captured
        for private in ("owner@example.com", "private-verification-token", "postbox-test-secret"):
            assert private not in captured
    finally:
        root.handlers = handlers
        access.filters = filters
        for name, level in levels.items():
            logging.getLogger(name).setLevel(level)
