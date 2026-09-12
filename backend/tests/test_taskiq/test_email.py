import re
from datetime import date, datetime, timedelta
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from src.config import CONFIG
from src.enums.telephony import CallDirectionEnum, CallStatusEnum, MessageKindEnum, SpeakerEnum
from src.security.jwt import VERIFY_TOKEN_TTL
from src.taskiq.tasks.email import (
    send_contact_form_notification_task,
    send_daily_digest_task,
    send_erasure_confirmation_email_task,
    send_invitation_email_task,
    send_invoice_request_notification_task,
    send_password_reset_email_task,
    send_transcript_email_task,
    send_verification_email_task,
)
from src.utils.time_utils import current_business_time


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


async def test_transcript_email_preserves_speech_boundaries_and_hides_internal_events(
    db_session,
    create_call,
    create_message,
    mock_send_email,
):
    call = await create_call(status=CallStatusEnum.COMPLETED, assistant_config={"name": "Координатор"})
    rows = [
        (SpeakerEnum.ASSISTANT, MessageKindEnum.SPEECH, "Первая реплика"),
        (SpeakerEnum.ASSISTANT, MessageKindEnum.INTERNAL, "PRIVATE_TOOL_RECEIPT"),
        (SpeakerEnum.ASSISTANT, MessageKindEnum.WHISPER, "PRIVATE_INSTRUCTION"),
        (SpeakerEnum.SYSTEM, MessageKindEnum.HANDOFF, "Продажи"),
        (SpeakerEnum.ASSISTANT, MessageKindEnum.SPEECH, "Ответ специалиста"),
        (SpeakerEnum.OPERATOR, MessageKindEnum.SPEECH, "Ответ человека"),
    ]
    for sequence, (speaker, kind, content) in enumerate(rows):
        await create_message(call.id, speaker=speaker, kind=kind, content=content, sequence=sequence)
    await db_session.commit()

    result = await send_transcript_email_task(str(call.id), ["owner@example.com"])

    assert result["status"] == "sent"
    html = mock_send_email.call_args.kwargs["html"]
    assert "PRIVATE_TOOL_RECEIPT" not in html
    assert "PRIVATE_INSTRUCTION" not in html
    assert "Ответ человека" in html
    assert html.index("Первая реплика") < html.index("Ответ специалиста") < html.index("Ответ человека")
    assert html.count('message-role assistant"') == 2
    assert CONFIG.call_url(call.id) in html


async def test_send_transcript_email_task_reports_the_caller_on_inbound(db_session, test_user, create_call):
    assistant_config = {"workspace_id": str(test_user.workspace_id), "name": "Test Assistant", "voice": "alloy"}
    call = await create_call(
        status=CallStatusEnum.COMPLETED,
        direction=CallDirectionEnum.INCOMING,
        assistant_config=assistant_config,
    )
    await db_session.commit()

    with patch("src.taskiq.tasks.email.send_transcript_email") as mock_send:
        mock_send.return_value = True
        await send_transcript_email_task(str(call.id), ["manager@example.com"])

    # Inbound: the owner needs the number that called them, never their own DID.
    assert mock_send.call_args.kwargs["counterparty_number"] == call.outgoing_number


async def test_send_transcript_email_task_reports_the_callee_on_outbound(db_session, test_user, create_call):
    assistant_config = {"workspace_id": str(test_user.workspace_id), "name": "Test Assistant", "voice": "alloy"}
    call = await create_call(
        status=CallStatusEnum.COMPLETED,
        direction=CallDirectionEnum.OUTGOING,
        assistant_config=assistant_config,
    )
    await db_session.commit()

    with patch("src.taskiq.tasks.email.send_transcript_email") as mock_send:
        mock_send.return_value = True
        await send_transcript_email_task(str(call.id), ["manager@example.com"])

    # Outbound: the counterparty is the number we dialled.
    assert mock_send.call_args.kwargs["counterparty_number"] == call.called_number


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
    assert result["message"] == "Не удалось отправить письмо"


async def test_send_transcript_email_task_with_recording(db_session, test_user, create_call):
    assistant_config = {"workspace_id": str(test_user.workspace_id), "name": "Test Assistant", "voice": "alloy"}
    call = await create_call(with_recording=True, status=CallStatusEnum.COMPLETED, assistant_config=assistant_config)
    await db_session.commit()

    with (
        patch("src.taskiq.tasks.email.send_transcript_email") as mock_send,
        patch("src.taskiq.tasks.email.get_file_url") as mock_url,
    ):
        mock_send.return_value = True
        mock_url.return_value = "https://s3.example.com/alloya/recording.mp3?X-Amz-Signature=abc123"

        result = await send_transcript_email_task(str(call.id), ["user@example.com"])

    assert result["status"] == "sent"
    # The presigned URL is already absolute — it's passed straight through to the email.
    call_kwargs = mock_send.call_args.kwargs
    assert call_kwargs["recording_url"] == "https://s3.example.com/alloya/recording.mp3?X-Amz-Signature=abc123"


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
    "mock_return, mock_side_effect, raises",
    [
        (True, None, False),
        (False, None, True),  # send returning False must raise so the retry middleware re-attempts
        (None, RuntimeError("SMTP connection error"), True),
    ],
    ids=["success_minimal", "send_failure", "exception"],
)
async def test_send_invitation_email_task_outcomes(mock_return, mock_side_effect, raises):
    with patch("src.taskiq.tasks.email.send_invitation_email") as mock_send:
        if mock_side_effect is not None:
            mock_send.side_effect = mock_side_effect
        else:
            mock_send.return_value = mock_return

        kwargs = {
            "to_email": "user@example.com",
            "workspace_name": "Test",
            "inviter_name": "Admin",
            "role": "member",
            "invite_code": "ABC123",
        }
        if raises:
            with pytest.raises(RuntimeError):
                await send_invitation_email_task(**kwargs)
        else:
            result = await send_invitation_email_task(**kwargs)
            assert result["status"] == "sent"
            # Verify the without-expiry branch still propagates expires_at=None.
            assert mock_send.call_args.kwargs["expires_at"] is None


async def test_send_daily_digest_task_no_calls(db_session, test_user):
    result = await send_daily_digest_task(str(test_user.workspace_id), to_emails=["user@example.com"])

    assert result["status"] == "skipped"
    assert "No calls to report" in result["message"]


async def test_send_daily_digest_task_send_failure(db_session, test_user, create_call):
    with (
        patch("src.taskiq.tasks.email.send_daily_digest_email") as mock_send,
        patch("src.taskiq.tasks.email.current_business_time") as mock_now,
    ):
        mock_send.return_value = False
        mock_now.return_value = current_business_time() + timedelta(days=1)

        # Create a call (will be dated today which is mocked "yesterday").
        await create_call(status=CallStatusEnum.COMPLETED)
        await db_session.commit()

        result = await send_daily_digest_task(str(test_user.workspace_id), to_emails=["user@example.com"])

    assert result["status"] == "failed"
    mock_send.assert_awaited_once()


async def test_send_daily_digest_task_email_sent_successfully(db_session, test_user, create_call):
    with (
        patch("src.services.email.send_email", new_callable=AsyncMock) as mock_send,
        patch("src.taskiq.tasks.email.current_business_time") as mock_now,
    ):
        mock_send.return_value = True
        # Advance the LOCAL business clock one day so a call created now buckets as "yesterday";
        # deriving from the real local clock keeps the call's local date and `yesterday` in lockstep.
        mock_now.return_value = current_business_time() + timedelta(days=1)

        # Create a call dated "yesterday".
        await create_call(status=CallStatusEnum.COMPLETED, duration=120)
        await create_call(status=CallStatusEnum.ERROR)
        await db_session.commit()

        result = await send_daily_digest_task(str(test_user.workspace_id), to_emails=["manager@example.com"])

    assert result["status"] == "sent"
    assert result["recipients"] == ["manager@example.com"]
    assert result["call_count"] == 1
    mock_send.assert_called_once()
    html = mock_send.call_args.kwargs["html"]
    assert re.search(r">Звонки</td>\s*<td[^>]*>1</td>", html)
    assert "Успешные звонки" not in html
    assert re.search(r">\s*100%\s*<", html) is None


async def test_send_daily_digest_task_exception(db_session, test_user, create_call):
    with (
        patch("src.taskiq.tasks.email.send_daily_digest_email") as mock_send,
        patch("src.taskiq.tasks.email.current_business_time") as mock_now,
    ):
        mock_send.side_effect = Exception("Resend API error")
        # Advance the LOCAL business clock one day so a call created now buckets as "yesterday";
        # deriving from the real local clock keeps the call's local date and `yesterday` in lockstep.
        mock_now.return_value = current_business_time() + timedelta(days=1)

        await create_call(status=CallStatusEnum.COMPLETED, duration=60)
        await db_session.commit()

        result = await send_daily_digest_task(str(test_user.workspace_id), to_emails=["user@example.com"])

    assert result["status"] == "error"
    assert "Resend API error" in result["message"]


@pytest.mark.parametrize(
    "return_value,side_effect,raises",
    [
        (True, None, False),
        (False, None, True),  # send failure must raise → retry middleware re-attempts
        (None, RuntimeError("SMTP error"), True),
    ],
    ids=["success", "send_failure", "exception"],
)
async def test_send_password_reset_email_task(return_value, side_effect, raises):
    with patch("src.taskiq.tasks.email.send_password_reset_email", new_callable=AsyncMock) as mock_send:
        if side_effect:
            mock_send.side_effect = side_effect
        else:
            mock_send.return_value = return_value

        if raises:
            with pytest.raises(RuntimeError):
                await send_password_reset_email_task("user@example.com", "reset-token-123")
        else:
            result = await send_password_reset_email_task("user@example.com", "reset-token-123")
            assert result["status"] == "sent"


@pytest.mark.parametrize(
    "return_value,side_effect,raises",
    [
        (True, None, False),
        (False, None, True),
        (None, RuntimeError("SMTP error"), True),
    ],
    ids=["success", "send_failure", "exception"],
)
async def test_send_verification_email_task(return_value, side_effect, raises):
    with patch("src.taskiq.tasks.email.send_verification_email", new_callable=AsyncMock) as mock_send:
        if side_effect:
            mock_send.side_effect = side_effect
        else:
            mock_send.return_value = return_value

        if raises:
            with pytest.raises(RuntimeError):
                await send_verification_email_task("user@example.com", "verify-token-123")
        else:
            result = await send_verification_email_task("user@example.com", "verify-token-123")
            assert result["status"] == "sent"


async def test_the_verification_link_lands_on_the_page_that_can_read_it():
    with patch("src.taskiq.tasks.email.send_verification_email", new_callable=AsyncMock) as mock_send:
        mock_send.return_value = True

        await send_verification_email_task("user@example.com", "verify-token-123")

    url = mock_send.await_args.kwargs["verify_url"]
    assert url == f"{CONFIG.PUBLIC_BASE_URL}/verify-email?token=verify-token-123"
    assert mock_send.await_args.kwargs["expires_in_hours"] == int(VERIFY_TOKEN_TTL.total_seconds() // 3600)


@pytest.mark.parametrize(
    "return_value,side_effect,raises",
    [
        (True, None, False),
        (False, None, True),  # 152-ФЗ legal obligation: send failure must raise → retry
        (None, RuntimeError("SMTP down"), True),
    ],
    ids=["success", "send_failure", "exception"],
)
async def test_send_erasure_confirmation_email_task(return_value, side_effect, raises):
    with patch("src.taskiq.tasks.email.send_erasure_confirmation_email", new_callable=AsyncMock) as mock_send:
        if side_effect:
            mock_send.side_effect = side_effect
        else:
            mock_send.return_value = return_value

        kwargs = {
            "to_email": "admin@example.com",
            "workspace_name": "Ромашка",
            "phone_number": "+79991234567",
            "requested_by": "admin@example.com",
            "calls_deleted": 12,
            "recordings_deleted": 10,
            "recordings_deferred": 0,
            "campaigns_scrubbed": 1,
        }
        if raises:
            with pytest.raises(RuntimeError):
                await send_erasure_confirmation_email_task(**kwargs)
        else:
            result = await send_erasure_confirmation_email_task(**kwargs)
            assert result["status"] == "sent"
            mock_send.assert_awaited_once()
            sent_kwargs = mock_send.call_args.kwargs
            assert sent_kwargs["to_email"] == "admin@example.com"
            assert sent_kwargs["workspace_name"] == "Ромашка"
            assert sent_kwargs["phone_number"] == "+79991234567"
        assert kwargs["calls_deleted"] == 12
        assert kwargs["recordings_deleted"] == 10
        assert kwargs["campaigns_scrubbed"] == 1


def _invoke_invoice_request():
    return send_invoice_request_notification_task(
        workspace_id="ws-1",
        workspace_name="Ромашка",
        entity_name="ООО Акме",
        tax_id="7700000001",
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
    "invoke,delivery_fn",
    [
        (_invoke_invoice_request, "send_invoice_request_notification"),
        (_invoke_contact_form, "send_contact_form_notification"),
    ],
    ids=["invoice_request", "contact_form"],
)
async def test_ops_email_task_success(invoke, delivery_fn):
    with patch(f"src.taskiq.tasks.email.{delivery_fn}", new=AsyncMock(return_value=True)):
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
    with patch(f"src.taskiq.tasks.email.{delivery_fn}", new=AsyncMock(return_value=False)):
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
    with patch(f"src.taskiq.tasks.email.{delivery_fn}", new=AsyncMock(side_effect=RuntimeError("boom"))):
        result = await invoke()

    assert result["status"] == "error"
    assert "boom" in result["message"]


async def test_send_daily_digest_task_uses_local_day_boundaries(db_session, test_user, create_call):
    tz = ZoneInfo(CONFIG.TIMEZONE)
    target_day = date(2026, 3, 11)

    def at_local(day, hour, minute, second, microsecond=0):
        return datetime(day.year, day.month, day.day, hour, minute, second, microsecond, tzinfo=tz)

    await create_call(status=CallStatusEnum.COMPLETED, created_at=at_local(target_day, 0, 0, 0))
    await create_call(status=CallStatusEnum.COMPLETED, created_at=at_local(target_day, 23, 59, 59, 999999))
    await create_call(
        status=CallStatusEnum.COMPLETED,
        created_at=at_local(target_day - timedelta(days=1), 23, 59, 59, 999999),
    )
    await create_call(status=CallStatusEnum.COMPLETED, created_at=at_local(target_day + timedelta(days=1), 0, 0, 0))
    await db_session.commit()

    with (
        patch("src.taskiq.tasks.email.send_daily_digest_email") as mock_send,
        patch("src.taskiq.tasks.email.current_business_time") as mock_now,
    ):
        mock_send.return_value = True
        mock_now.return_value = at_local(target_day + timedelta(days=1), 9, 0, 0)

        result = await send_daily_digest_task(str(test_user.workspace_id), to_emails=["manager@example.com"])

    assert result["status"] == "sent"
    assert result["call_count"] == 2
