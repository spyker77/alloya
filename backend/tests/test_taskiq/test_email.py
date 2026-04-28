from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest

from src.enums.telephony import CallStatusEnum
from src.taskiq.tasks.email import (
    send_contact_form_notification_task,
    send_daily_digest_task,
    send_erasure_confirmation_email_task,
    send_invitation_email_task,
    send_invoice_request_notification_task,
    send_notification_email_task,
    send_password_reset_email_task,
    send_transcript_email_task,
)


async def test_send_transcript_email_task_success(db_session, test_user, create_call):
    assistant_config = {"workspace_id": str(test_user.workspace_id), "name": "Test Assistant", "voice": "alloy"}
    call = await create_call(
        status=CallStatusEnum.COMPLETED,
        duration=120,
        summary="Test call summary",
        assistant_config=assistant_config,
    )
    await db_session.commit()

    with patch("src.taskiq.tasks.email.send_transcript_email") as mock_send:
        mock_send.return_value = True

        result = await send_transcript_email_task(str(call.id), ["manager@example.com", "admin@example.com"])

    assert result["status"] == "sent"
    assert result["recipients"] == ["manager@example.com", "admin@example.com"]
    mock_send.assert_called_once()


async def test_send_transcript_email_task_no_emails_configured(db_session, create_call):
    assistant_config = {"name": "Test Assistant", "voice": "alloy"}
    call = await create_call(status=CallStatusEnum.COMPLETED, assistant_config=assistant_config)
    await db_session.commit()

    with patch("src.taskiq.tasks.email.send_transcript_email") as mock_send:
        result = await send_transcript_email_task(str(call.id), [])

    assert result["status"] == "skipped"
    assert "Получатели не настроены" in result["message"]
    mock_send.assert_not_called()


async def test_send_transcript_email_task_send_failure(db_session, test_user, create_call):
    assistant_config = {"workspace_id": str(test_user.workspace_id), "name": "Test Assistant", "voice": "alloy"}
    call = await create_call(status=CallStatusEnum.COMPLETED, assistant_config=assistant_config)
    await db_session.commit()

    with patch("src.taskiq.tasks.email.send_transcript_email") as mock_send:
        mock_send.return_value = False

        result = await send_transcript_email_task(str(call.id), ["user@example.com"])

    assert result["status"] == "failed"
    assert "Не удалось отправить email" in result["message"]


async def test_send_transcript_email_task_with_recording(db_session, test_user, create_call):
    assistant_config = {"workspace_id": str(test_user.workspace_id), "name": "Test Assistant", "voice": "alloy"}
    call = await create_call(with_recording=True, status=CallStatusEnum.COMPLETED, assistant_config=assistant_config)
    await db_session.commit()

    with (
        patch("src.taskiq.tasks.email.send_transcript_email") as mock_send,
        patch("src.taskiq.tasks.email.get_file_url") as mock_url,
    ):
        mock_send.return_value = True
        mock_url.return_value = "/storage/alloya/recording.mp3?X-Amz-Signature=abc123"

        result = await send_transcript_email_task(str(call.id), ["user@example.com"])

    assert result["status"] == "sent"
    # Verify recording_url was converted to an absolute URL for the email.
    call_kwargs = mock_send.call_args.kwargs
    recording_url = call_kwargs["recording_url"]
    assert recording_url.startswith("http"), f"Email recording URL must be absolute, got: {recording_url}"
    assert "/storage/alloya/recording.mp3" in recording_url
    assert "X-Amz-Signature=abc123" in recording_url


async def test_send_transcript_email_task_exception(db_session, test_user, create_call):
    call = await create_call(
        status=CallStatusEnum.COMPLETED,
        assistant_config={"workspace_id": str(test_user.workspace_id), "name": "Test", "voice": "alloy"},
    )
    await db_session.commit()

    with patch("src.taskiq.tasks.email.send_transcript_email") as mock_send:
        mock_send.side_effect = Exception("SMTP server unreachable")

        result = await send_transcript_email_task(str(call.id), ["user@example.com"])

    assert result["status"] == "error"
    assert "SMTP server unreachable" in result["message"]


async def test_send_invitation_email_task_success():
    with patch("src.taskiq.tasks.email.send_invitation_email") as mock_send:
        mock_send.return_value = True

        result = await send_invitation_email_task(
            to_email="newuser@example.com",
            workspace_name="Test Workspace",
            inviter_name="Иван Петров",
            role="member",
            invite_code="ABC123XYZ",
            expires_at_iso="2026-01-18T00:00:00",
            max_uses=5,
        )

    assert result["status"] == "sent"
    mock_send.assert_called_once()

    # Verify all parameters were passed correctly.
    call_kwargs = mock_send.call_args.kwargs
    assert call_kwargs["to_email"] == "newuser@example.com"
    assert call_kwargs["workspace_name"] == "Test Workspace"
    assert call_kwargs["inviter_name"] == "Иван Петров"
    assert call_kwargs["role"] == "member"
    assert call_kwargs["invite_code"] == "ABC123XYZ"
    assert call_kwargs["max_uses"] == 5


@pytest.mark.parametrize(
    "mock_return, mock_side_effect, expected_status, expected_message_fragment",
    [
        (True, None, "sent", None),
        (False, None, "failed", "Не удалось отправить email"),
        (None, Exception("SMTP connection error"), "error", "SMTP connection error"),
    ],
    ids=["success_minimal", "send_failure", "exception"],
)
async def test_send_invitation_email_task_outcomes(
    mock_return, mock_side_effect, expected_status, expected_message_fragment
):
    with patch("src.taskiq.tasks.email.send_invitation_email") as mock_send:
        if mock_side_effect is not None:
            mock_send.side_effect = mock_side_effect
        else:
            mock_send.return_value = mock_return

        result = await send_invitation_email_task(
            to_email="user@example.com",
            workspace_name="Test",
            inviter_name="Admin",
            role="member",
            invite_code="ABC123",
        )

    assert result["status"] == expected_status
    if expected_status == "sent":
        # Verify the without-expiry branch still propagates expires_at=None.
        assert mock_send.call_args.kwargs["expires_at"] is None
    if expected_message_fragment is not None:
        assert expected_message_fragment in result["message"]


async def test_send_daily_digest_task_no_calls(db_session, test_user):
    # Don't create any calls, so digest should skip.
    result = await send_daily_digest_task(str(test_user.workspace_id), to_emails=["user@example.com"])

    assert result["status"] == "skipped"
    assert "No calls to report" in result["message"]


async def test_send_daily_digest_task_send_failure(db_session, test_user, create_call):
    # We need to mock the date to make the call appear as "yesterday".
    with (
        patch("src.taskiq.tasks.email.send_daily_digest_email") as mock_send,
        patch("src.taskiq.tasks.email.utcnow") as mock_utcnow,
    ):
        mock_send.return_value = False
        # Make today() return tomorrow so our call appears as yesterday.
        mock_utcnow.return_value = datetime.now(UTC) + timedelta(days=1)

        # Create a call (will be dated today which is mocked "yesterday").
        await create_call(status=CallStatusEnum.COMPLETED)
        await db_session.commit()

        result = await send_daily_digest_task(str(test_user.workspace_id), to_emails=["user@example.com"])

    assert result["status"] in ["failed", "skipped"]


async def test_send_daily_digest_task_email_sent_successfully(db_session, test_user, create_call):
    # Mock date to make call appear as yesterday.
    with (
        patch("src.taskiq.tasks.email.send_daily_digest_email") as mock_send,
        patch("src.taskiq.tasks.email.utcnow") as mock_utcnow,
    ):
        mock_send.return_value = True
        mock_utcnow.return_value = datetime.now(UTC) + timedelta(days=1)

        # Create a call dated "yesterday".
        await create_call(status=CallStatusEnum.COMPLETED, duration=120)
        await db_session.commit()

        result = await send_daily_digest_task(str(test_user.workspace_id), to_emails=["manager@example.com"])

    assert result["status"] == "sent"
    assert result["recipients"] == ["manager@example.com"]
    assert result["call_count"] > 0
    mock_send.assert_called_once()


async def test_send_daily_digest_task_exception(db_session, test_user, create_call):
    with (
        patch("src.taskiq.tasks.email.send_daily_digest_email") as mock_send,
        patch("src.taskiq.tasks.email.utcnow") as mock_utcnow,
    ):
        mock_send.side_effect = Exception("Resend API error")
        mock_utcnow.return_value = datetime.now(UTC) + timedelta(days=1)

        await create_call(status=CallStatusEnum.COMPLETED, duration=60)
        await db_session.commit()

        result = await send_daily_digest_task(str(test_user.workspace_id), to_emails=["user@example.com"])

    assert result["status"] == "error"
    assert "Resend API error" in result["message"]


@pytest.mark.parametrize(
    "return_value,side_effect,expected_status,expected_message",
    [
        (True, None, "sent", None),
        (False, None, "failed", None),
        (None, Exception("SMTP error"), "error", "SMTP error"),
    ],
    ids=["success", "send_failure", "exception"],
)
async def test_send_password_reset_email_task(return_value, side_effect, expected_status, expected_message):
    with patch("src.taskiq.tasks.email.send_password_reset_email", new_callable=AsyncMock) as mock_send:
        if side_effect:
            mock_send.side_effect = side_effect
        else:
            mock_send.return_value = return_value

        result = await send_password_reset_email_task("user@example.com", "reset-token-123")

    assert result["status"] == expected_status
    if expected_message:
        assert expected_message in result["message"]


@pytest.mark.parametrize(
    "return_value,side_effect,expected_status,expected_message",
    [
        (True, None, "sent", None),
        (False, None, "failed", None),
        (None, Exception("SMTP down"), "error", "SMTP down"),
    ],
    ids=["success", "send_failure", "exception"],
)
async def test_send_erasure_confirmation_email_task(return_value, side_effect, expected_status, expected_message):
    with patch("src.taskiq.tasks.email.send_erasure_confirmation_email", new_callable=AsyncMock) as mock_send:
        if side_effect:
            mock_send.side_effect = side_effect
        else:
            mock_send.return_value = return_value

        result = await send_erasure_confirmation_email_task(
            to_email="admin@example.com",
            workspace_name="Ромашка",
            phone_number="+79991234567",
            requested_by="admin@example.com",
            calls_deleted=12,
            recordings_deleted=10,
            campaigns_scrubbed=1,
        )

    assert result["status"] == expected_status
    if expected_message:
        assert expected_message in result["message"]

    # Happy path + failed path both call the delivery function with full payload.
    if side_effect is None:
        mock_send.assert_awaited_once()
        kwargs = mock_send.call_args.kwargs
        assert kwargs["to_email"] == "admin@example.com"
        assert kwargs["workspace_name"] == "Ромашка"
        assert kwargs["phone_number"] == "+79991234567"
        assert kwargs["calls_deleted"] == 12
        assert kwargs["recordings_deleted"] == 10
        assert kwargs["campaigns_scrubbed"] == 1


# send_notification_email_task — lightweight transactional email composed by
# the AI during a call (e.g. booking confirmation, price details). Non-blocking
# from the call handler's perspective — this task does the actual SMTP-less
# delivery via infrastructure.email.send_email.
async def test_send_notification_email_task_success():
    with patch("src.infrastructure.email.send_email", new=AsyncMock(return_value=True)) as mock_send:
        result = await send_notification_email_task(
            "client@example.com",
            "Подтверждение записи",
            "Ваш визит запланирован на 17 апреля в 15:00.",
        )

    assert result["status"] == "sent"
    assert result["to"] == "client@example.com"
    mock_send.assert_called_once()
    call_kwargs = mock_send.call_args.kwargs
    assert call_kwargs["to"] == "client@example.com"
    assert call_kwargs["subject"] == "Подтверждение записи"
    # Body text is wrapped in minimal HTML before delivery.
    assert "Ваш визит запланирован" in call_kwargs["html"]


async def test_send_notification_email_task_delivery_failed():
    with patch("src.infrastructure.email.send_email", new=AsyncMock(return_value=False)):
        result = await send_notification_email_task("client@example.com", "Subj", "Body")

    assert result["status"] == "failed"
    assert result["to"] == "client@example.com"


async def test_send_notification_email_task_exception_returns_error():
    with patch("src.infrastructure.email.send_email", new=AsyncMock(side_effect=RuntimeError("SMTP down"))):
        result = await send_notification_email_task("client@example.com", "Subj", "Body")

    assert result["status"] == "error"
    assert "SMTP down" in result["message"]


# Ops-email tasks (invoice_request_notification + contact_form_notification)
# share the same four-branch structure: skipped when OPS_NOTIFICATION_EMAIL is
# not configured, sent/failed from the delivery function, error on exception.
# One parametrized test covers both tasks × all branches.
def _invoke_invoice_request():
    return send_invoice_request_notification_task(
        workspace_id="ws-1",
        workspace_name="Ромашка",
        entity_name="ООО Акме",
        inn="7700000001",
        contact_email="ops@acme.ru",
        requester_email="user@acme.ru",
    )


def _invoke_contact_form():
    return send_contact_form_notification_task(
        sender_name="Иван Петров",
        sender_email="ivan@example.ru",
        message="Интересует интеграция с Bitrix24.",
    )


@pytest.mark.parametrize(
    "invoke",
    [_invoke_invoice_request, _invoke_contact_form],
    ids=["invoice_request", "contact_form"],
)
async def test_ops_email_task_skipped_when_config_missing(invoke):
    with patch("src.taskiq.tasks.email.CONFIG.OPS_NOTIFICATION_EMAIL", ""):
        result = await invoke()

    assert result["status"] == "skipped"
    assert "OPS_NOTIFICATION_EMAIL" in result["message"]


@pytest.mark.parametrize(
    "invoke,delivery_fn",
    [
        (_invoke_invoice_request, "send_invoice_request_notification"),
        (_invoke_contact_form, "send_contact_form_notification"),
    ],
    ids=["invoice_request", "contact_form"],
)
async def test_ops_email_task_success(invoke, delivery_fn):
    with (
        patch("src.taskiq.tasks.email.CONFIG.OPS_NOTIFICATION_EMAIL", "ops@alloya.ru"),
        patch(f"src.taskiq.tasks.email.{delivery_fn}", new=AsyncMock(return_value=True)),
    ):
        result = await invoke()

    assert result["status"] == "sent"


@pytest.mark.parametrize(
    "invoke,delivery_fn",
    [
        (_invoke_invoice_request, "send_invoice_request_notification"),
        (_invoke_contact_form, "send_contact_form_notification"),
    ],
    ids=["invoice_request", "contact_form"],
)
async def test_ops_email_task_delivery_failure(invoke, delivery_fn):
    with (
        patch("src.taskiq.tasks.email.CONFIG.OPS_NOTIFICATION_EMAIL", "ops@alloya.ru"),
        patch(f"src.taskiq.tasks.email.{delivery_fn}", new=AsyncMock(return_value=False)),
    ):
        result = await invoke()

    assert result["status"] == "failed"


@pytest.mark.parametrize(
    "invoke,delivery_fn",
    [
        (_invoke_invoice_request, "send_invoice_request_notification"),
        (_invoke_contact_form, "send_contact_form_notification"),
    ],
    ids=["invoice_request", "contact_form"],
)
async def test_ops_email_task_exception_returns_error(invoke, delivery_fn):
    with (
        patch("src.taskiq.tasks.email.CONFIG.OPS_NOTIFICATION_EMAIL", "ops@alloya.ru"),
        patch(f"src.taskiq.tasks.email.{delivery_fn}", new=AsyncMock(side_effect=RuntimeError("boom"))),
    ):
        result = await invoke()

    assert result["status"] == "error"
    assert "boom" in result["message"]
