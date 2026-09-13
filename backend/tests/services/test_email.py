from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from src.config import CONFIG
from src.enums.compliance import ExternalObjectKindEnum
from src.enums.telephony import MessageKindEnum, SentimentEnum, SpeakerEnum
from src.models.pending_external_deletion import PendingExternalDeletion
from src.services.email import (
    _format_duration,
    _format_ru_datetime,
    send_contact_form_notification,
    send_daily_digest_email,
    send_erasure_confirmation_email,
    send_fraud_alert_email,
    send_invitation_email,
    send_invoice_issued_email,
    send_invoice_request_notification,
    send_stuck_external_deletions_email,
    send_transcript_email,
    send_verification_email,
)
from src.utils.time_utils import utcnow


@pytest.mark.parametrize(
    "sender,fields,expected",
    [
        (
            send_invoice_request_notification,
            {
                "workspace_id": "workspace-ops",
                "workspace_name": "<script>untrusted</script>",
                "entity_name": "ООО «Проверка»",
                "tax_id": "1234567890",
                "contact_email": "accounts@example.com",
                "requester_email": "owner@example.com",
            },
            ("workspace-ops", "ООО «Проверка»", "1234567890", "accounts@example.com", "owner@example.com"),
        ),
        (
            send_contact_form_notification,
            {
                "sender_name": "Анна",
                "sender_email": "contact@example.com",
                "message": "<script>untrusted</script>\nВторая строка",
            },
            ("Анна", 'href="mailto:contact@example.com"', "<br>Вторая строка"),
        ),
        (
            send_fraud_alert_email,
            {
                "call_id": "call-ops",
                "workspace_id": "workspace-ops",
                "severity": "high",
                "categories": ["risk_signal", "<script>untrusted</script>"],
                "evidence": "<script>untrusted</script>\nЦитата",
                "dashboard_url": "https://alloya.example/dashboard/calls/call-ops",
            },
            (
                "call-ops",
                "workspace-ops",
                "high",
                "risk_signal",
                "Цитата",
                'href="https://alloya.example/dashboard/calls/call-ops"',
            ),
        ),
        (
            send_stuck_external_deletions_email,
            {
                "rows": [
                    PendingExternalDeletion(
                        kind=ExternalObjectKindEnum.STORAGE_OBJECT,
                        reference="recordings/<script>untrusted</script>",
                        workspace_id=None,
                        attempts=6,
                        last_error="<script>untrusted</script>",
                    )
                ],
            },
            ("storage_object", "recordings/", "6", "—"),
        ),
    ],
    ids=["invoice-request", "contact-form", "fraud-alert", "external-deletions"],
)
async def test_operational_emails_deliver_the_brand_frame_and_preserve_submission_outcome(
    sender,
    fields,
    expected,
    mock_send_email,
    monkeypatch,
):
    monkeypatch.setattr(CONFIG, "PUBLIC_LEGAL_ENTITY_NAME", "ООО «Отправитель»")
    for accepted in (True, False):
        mock_send_email.reset_mock()
        mock_send_email.return_value = accepted
        assert await sender(to_email="ops@example.com", **fields) is accepted
        mock_send_email.assert_awaited_once()
        delivery = mock_send_email.call_args.kwargs
        assert delivery["to"] == "ops@example.com"
        assert delivery["subject"].startswith("[аллоя ops]")
        html = delivery["html"]
        assert html.count('<html lang="ru"') == 1
        assert html.count('class="card"') == 1
        assert f'src="{CONFIG.BRAND_MARK_URL}"' in html
        assert "&lt;script&gt;untrusted&lt;/script&gt;" in html
        assert "<script>" not in html
        assert CONFIG.PUBLIC_LEGAL_ENTITY_NAME not in html
        for value in expected:
            assert value in html


async def test_send_transcript_email_success(mock_send_email):
    call_id = uuid4()
    messages = [
        {"kind": MessageKindEnum.SPEECH, "speaker": SpeakerEnum.CALLER, "content": "Hello"},
        {"kind": MessageKindEnum.SPEECH, "speaker": SpeakerEnum.ASSISTANT, "content": "Hi there!"},
    ]

    result = await send_transcript_email(
        to_emails=["user@example.com"],
        call_id=call_id,
        assistant_name="Test Assistant",
        direction="incoming",
        counterparty_number="+1234567890",
        duration=120,
        call_date=datetime(2026, 1, 11, 10, 0, 0, tzinfo=UTC),
        summary="Call went well",
        sentiment=SentimentEnum.POSITIVE,
        messages=messages,
        recording_url="https://example.com/recording.mp3",
    )

    assert result is True
    mock_send_email.assert_called_once()
    call_kwargs = mock_send_email.call_args.kwargs
    assert call_kwargs["to"] == ["user@example.com"]
    assert "Детали звонка" in call_kwargs["subject"]
    assert "+1234567890" in call_kwargs["subject"]
    assert "2 мин" in call_kwargs["subject"]
    assert "Test Assistant" in call_kwargs["html"]
    assert "Hello" in call_kwargs["html"]
    assert "Hi there!" in call_kwargs["html"]


async def test_send_transcript_email_no_recipients(mock_send_email):
    result = await send_transcript_email(
        to_emails=[],
        call_id=uuid4(),
        assistant_name="Test",
        direction="incoming",
        counterparty_number="+1234567890",
        duration=60,
        call_date=utcnow(),
        summary=None,
        sentiment=None,
        messages=[],
    )

    assert result is False
    mock_send_email.assert_not_called()


@pytest.mark.parametrize(
    "sentiment",
    [SentimentEnum.NEUTRAL, SentimentEnum.NEGATIVE, None],
    ids=["neutral", "negative", "none"],
)
async def test_send_transcript_email_sentiment_variations(sentiment, mock_send_email):
    result = await send_transcript_email(
        to_emails=["user@example.com"],
        call_id=uuid4(),
        assistant_name="Test",
        direction="outgoing",
        counterparty_number="+1234567890",
        duration=30,
        call_date=utcnow(),
        summary=None,
        sentiment=sentiment,
        messages=[],
    )

    assert result is True
    call_kwargs = mock_send_email.call_args.kwargs
    assert call_kwargs["subject"] == "Детали звонка: +1234567890 (30 с) · аллоя"


async def test_send_invitation_email_success(mock_send_email):
    expires_at = utcnow() + timedelta(days=7)

    result = await send_invitation_email(
        to_email="newuser@example.com",
        workspace_name="Test Workspace",
        inviter_name="Иван Петров",
        role="member",
        invite_code="ABC123",
        invite_url="https://example.com/join/ABC123",
        expires_at=expires_at,
        max_uses=5,
    )

    assert result is True
    mock_send_email.assert_called_once()
    call_kwargs = mock_send_email.call_args.kwargs
    assert call_kwargs["to"] == "newuser@example.com"
    assert call_kwargs["subject"] == "Приглашение в команду · Test Workspace · аллоя"
    assert "Test Workspace" in call_kwargs["html"]
    assert "Ваша роль — участник." in call_kwargs["html"]
    assert "Иван Петров" in call_kwargs["html"]
    assert "ABC123" in call_kwargs["html"]
    assert "https://example.com/join/ABC123" in call_kwargs["html"]


async def test_send_invitation_email_no_expiry(mock_send_email):
    result = await send_invitation_email(
        to_email="newuser@example.com",
        workspace_name="Test Workspace",
        inviter_name="Иван Петров",
        role="admin",
        invite_code="XYZ789",
        invite_url="https://example.com/join/XYZ789",
        expires_at=None,
        max_uses=None,
    )

    assert result is True
    mock_send_email.assert_called_once()


async def test_send_daily_digest_email_success(mock_send_email):
    calls = [
        {
            "phone_number": "+1234567890",
            "assistant_name": "Support Bot",
            "time": "10:00 AM",
            "duration": 120,
        },
        {
            "phone_number": "+0987654321",
            "assistant_name": "Sales Bot",
            "time": "2:30 PM",
            "duration": 180,
        },
    ]

    result = await send_daily_digest_email(
        to_emails=["manager@example.com", "admin@example.com"],
        workspace_name="Test Workspace",
        date_range="January 11, 2026",
        total_calls=25,
        total_duration=3600,
        avg_duration=144,
        sentiment_positive=15,
        sentiment_neutral=8,
        sentiment_negative=2,
        calls=calls,
        dashboard_url="https://example.com/dashboard",
    )

    assert result is True
    mock_send_email.assert_called_once()
    call_kwargs = mock_send_email.call_args.kwargs
    assert call_kwargs["to"] == ["manager@example.com", "admin@example.com"]
    assert "Дневная сводка" in call_kwargs["subject"]
    assert "25 звонков" in call_kwargs["subject"]
    assert "+1234567890" in call_kwargs["html"]
    assert "Support Bot" in call_kwargs["html"]


async def test_send_daily_digest_email_no_recipients(mock_send_email):
    result = await send_daily_digest_email(
        to_emails=[],
        workspace_name="Test",
        date_range="Today",
        total_calls=0,
        total_duration=0,
        avg_duration=0,
        sentiment_positive=0,
        sentiment_neutral=0,
        sentiment_negative=0,
        calls=[],
        dashboard_url="https://example.com/dashboard",
    )

    assert result is False
    mock_send_email.assert_not_called()


def test_format_duration_seconds():
    assert _format_duration(30) == "30 с"
    assert _format_duration(59) == "59 с"
    assert _format_duration(0) == "0 с"


def test_format_duration_minutes():
    assert _format_duration(60) == "1 мин"
    assert _format_duration(120) == "2 мин"
    assert _format_duration(125) == "2 мин 5 с"
    assert _format_duration(3600) == "60 мин"
    assert _format_duration(3665) == "61 мин 5 с"


def test_format_ru_datetime_localizes_to_edge_tz():
    dt = datetime(2026, 7, 15, 15, 0, tzinfo=UTC)
    assert "18:00" in _format_ru_datetime(dt, "Europe/Moscow")
    assert "15:00" in _format_ru_datetime(dt, "UTC")


async def test_transcript_filters_out_tool_and_system_messages(mock_send_email):
    messages = [
        {"kind": MessageKindEnum.SPEECH, "speaker": SpeakerEnum.ASSISTANT, "content": "Hello, how can I help?"},
        {"kind": MessageKindEnum.SPEECH, "speaker": SpeakerEnum.CALLER, "content": "I need help with my order"},
        {"kind": MessageKindEnum.SPEECH, "speaker": SpeakerEnum.TOOL_CALL, "content": "end_call"},
        {"kind": MessageKindEnum.SPEECH, "speaker": SpeakerEnum.SYSTEM, "content": "Запрошено завершение звонка ИИ"},
        {"kind": MessageKindEnum.SPEECH, "speaker": SpeakerEnum.ASSISTANT, "content": "Goodbye!"},
        {"kind": MessageKindEnum.SPEECH, "speaker": SpeakerEnum.SYSTEM, "content": "Звонок завершён"},
    ]

    await send_transcript_email(
        to_emails=["user@example.com"],
        call_id=uuid4(),
        assistant_name="Test",
        direction="outgoing",
        counterparty_number="+1234567890",
        duration=60,
        call_date=utcnow(),
        summary=None,
        sentiment=None,
        messages=messages,
    )

    html = mock_send_email.call_args.kwargs["html"]

    # Should include conversation messages.
    assert "Hello, how can I help?" in html
    assert "I need help with my order" in html
    assert "Goodbye!" in html

    # Should NOT include tool/system messages.
    assert "end_call" not in html
    assert "Запрошено завершение звонка" not in html
    assert "Звонок завершён" not in html

    # Should NOT show "Tool" or "System" as message roles.
    assert 'message-role">Tool<' not in html
    assert 'message-role">System<' not in html


async def test_transcript_merges_consecutive_same_speaker_messages(mock_send_email):
    messages = [
        {"kind": MessageKindEnum.SPEECH, "speaker": SpeakerEnum.ASSISTANT, "content": "Здравствуй!"},
        {"kind": MessageKindEnum.SPEECH, "speaker": SpeakerEnum.CALLER, "content": "Hi, this is Emma."},
        {
            "kind": MessageKindEnum.SPEECH,
            "speaker": SpeakerEnum.CALLER,
            "content": "I can only help with utility services.",
        },
        {
            "kind": MessageKindEnum.SPEECH,
            "speaker": SpeakerEnum.CALLER,
            "content": "Is there anything I can help with?",
        },
        {"kind": MessageKindEnum.SPEECH, "speaker": SpeakerEnum.ASSISTANT, "content": "Thank you, goodbye!"},
    ]

    await send_transcript_email(
        to_emails=["user@example.com"],
        call_id=uuid4(),
        assistant_name="Test",
        direction="outgoing",
        counterparty_number="+1234567890",
        duration=60,
        call_date=utcnow(),
        summary=None,
        sentiment=None,
        messages=messages,
    )

    html = mock_send_email.call_args.kwargs["html"]

    # Count message-role divs with Customer label - should be 1 (merged).
    # Use message-role class to avoid matching other occurrences in template.
    customer_count = html.count('message-role user">Клиент<')
    assert customer_count == 1

    # Count message-role divs with Assistant label - should be 2.
    assistant_count = html.count('message-role assistant">Ассистент<')
    assert assistant_count == 2

    # All content should still be present (check for substrings that are not HTML-escaped).
    assert "this is Emma" in html
    assert "utility services" in html
    assert "anything I can help" in html


async def test_transcript_preserves_line_breaks_in_merged_messages(mock_send_email):
    messages = [
        {"kind": MessageKindEnum.SPEECH, "speaker": SpeakerEnum.CALLER, "content": "First message"},
        {"kind": MessageKindEnum.SPEECH, "speaker": SpeakerEnum.CALLER, "content": "Second message"},
    ]

    await send_transcript_email(
        to_emails=["user@example.com"],
        call_id=uuid4(),
        assistant_name="Test",
        direction="outgoing",
        counterparty_number="+1234567890",
        duration=60,
        call_date=utcnow(),
        summary=None,
        sentiment=None,
        messages=messages,
    )

    html = mock_send_email.call_args.kwargs["html"]

    # Both messages should be in the transcript section.
    assert "First message" in html
    assert "Second message" in html

    # Should be merged into a single Customer entry.
    customer_count = html.count('message-role user">Клиент<')
    assert customer_count == 1

    # Line breaks should be converted to <br> for proper HTML rendering in merged content.
    # The merged content will have \n\n between messages, rendered as <br>.
    assert "<br>" in html


async def test_transcript_handles_empty_content_messages(mock_send_email):
    messages = [
        {"kind": MessageKindEnum.SPEECH, "speaker": SpeakerEnum.ASSISTANT, "content": "Hello!"},
        {"kind": MessageKindEnum.SPEECH, "speaker": SpeakerEnum.CALLER, "content": ""},  # empty
        {"kind": MessageKindEnum.SPEECH, "speaker": SpeakerEnum.CALLER, "content": "   "},  # whitespace only
        {"kind": MessageKindEnum.SPEECH, "speaker": SpeakerEnum.CALLER, "content": "Actual message"},
    ]

    await send_transcript_email(
        to_emails=["user@example.com"],
        call_id=uuid4(),
        assistant_name="Test",
        direction="outgoing",
        counterparty_number="+1234567890",
        duration=60,
        call_date=utcnow(),
        summary=None,
        sentiment=None,
        messages=messages,
    )

    html = mock_send_email.call_args.kwargs["html"]

    # Should have content.
    assert "Hello!" in html
    assert "Actual message" in html

    # Customer message-role should appear only once (empty messages filtered).
    customer_count = html.count('message-role user">Клиент<')
    assert customer_count == 1


async def test_transcript_escapes_html_in_content(mock_send_email):
    messages = [
        {"kind": MessageKindEnum.SPEECH, "speaker": SpeakerEnum.CALLER, "content": "<script>alert('xss')</script>"},
        {"kind": MessageKindEnum.SPEECH, "speaker": SpeakerEnum.ASSISTANT, "content": "Normal response"},
    ]

    await send_transcript_email(
        to_emails=["user@example.com"],
        call_id=uuid4(),
        assistant_name="Test",
        direction="outgoing",
        counterparty_number="+1234567890",
        duration=60,
        call_date=utcnow(),
        summary=None,
        sentiment=None,
        messages=messages,
    )

    html = mock_send_email.call_args.kwargs["html"]

    # Script tags should be escaped, not rendered as HTML.
    assert "<script>" not in html
    assert "&lt;script&gt;" in html or "script" not in html.lower()


async def test_send_erasure_confirmation_email_success(mock_send_email):
    result = await send_erasure_confirmation_email(
        to_email="admin@example.com",
        workspace_name="Test Workspace",
        phone_number="+7917012345",
        requested_by="admin@example.com",
        calls_deleted=5,
        recordings_deleted=3,
        recordings_deferred=0,
        campaigns_scrubbed=1,
    )

    assert result is True
    mock_send_email.assert_called_once()
    call_kwargs = mock_send_email.call_args.kwargs
    assert call_kwargs["to"] == "admin@example.com"
    assert "Удаление данных" in call_kwargs["subject"]
    assert "Test Workspace" in call_kwargs["subject"]
    html = call_kwargs["html"]
    assert "+7917012345" in html
    assert "Test Workspace" in html
    assert "152-ФЗ" in html


async def test_send_invoice_issued_email_success(mock_send_email):
    result = await send_invoice_issued_email(
        to_email="billing@romashka.ru",
        workspace_name="Ромашка",
        entity_name="ООО «Ромашка»",
        invoice_number="TB-2026-000123",
    )

    assert result is True
    mock_send_email.assert_called_once()
    call_kwargs = mock_send_email.call_args.kwargs
    assert call_kwargs["to"] == "billing@romashka.ru"
    assert "TB-2026-000123" in call_kwargs["subject"]
    assert "аллоя" in call_kwargs["subject"]
    html = call_kwargs["html"]
    assert "TB-2026-000123" in html
    assert "ООО «Ромашка»" in html
    assert "Ромашка" in html


async def test_send_invoice_issued_email_escapes_html_injection(mock_send_email):
    # Customer-controlled fields must be HTML-escaped so a hostile entity
    # name can't inject a <script> tag into the notification.
    await send_invoice_issued_email(
        to_email="billing@example.com",
        workspace_name="<script>alert('xss')</script>",
        entity_name="ООО «<b>Zalgo</b>»",
        invoice_number="TB-2026-000001",
    )

    html = mock_send_email.call_args.kwargs["html"]
    assert "<script>" not in html
    assert "&lt;script&gt;" in html
    assert "<b>Zalgo</b>" not in html
    assert "&lt;b&gt;Zalgo&lt;/b&gt;" in html


async def test_send_erasure_confirmation_email_minimal(mock_send_email):
    result = await send_erasure_confirmation_email(
        to_email="admin@example.com",
        workspace_name="My Workspace",
        phone_number="+1234567890",
        requested_by="admin@example.com",
        calls_deleted=0,
        recordings_deleted=0,
        recordings_deferred=0,
    )

    assert result is True
    mock_send_email.assert_called_once()
    html = mock_send_email.call_args.kwargs["html"]
    assert "My Workspace" in html
    assert "Политика конфиденциальности" in html


async def test_deferred_recordings_are_not_reported_as_completed_erasure(mock_send_email):
    await send_erasure_confirmation_email(
        to_email="owner@example.com",
        workspace_name="Тест",
        phone_number="+70000000000",
        requested_by="owner@example.com",
        calls_deleted=2,
        recordings_deleted=1,
        recordings_deferred=1,
    )

    delivery = mock_send_email.call_args.kwargs
    assert "выполнено" not in delivery["subject"]
    assert "<h1>Удаление данных выполнено</h1>" not in delivery["html"]
    assert "очереди" in delivery["html"]


async def test_send_invoice_request_notification_renders_all_fields(mock_send_email):
    workspace_id = str(uuid4())
    result = await send_invoice_request_notification(
        to_email="support@alloya.ru",
        workspace_id=workspace_id,
        workspace_name="Ромашка",
        entity_name="ООО «Ромашка»",
        tax_id="7712345678",
        contact_email="buh@romashka.ru",
        requester_email="owner@romashka.ru",
    )

    assert result is True
    mock_send_email.assert_called_once()
    call_kwargs = mock_send_email.call_args.kwargs
    assert call_kwargs["to"] == "support@alloya.ru"
    assert "Запрос счёта" in call_kwargs["subject"]
    assert "Ромашка" in call_kwargs["subject"]
    html = call_kwargs["html"]
    for expected in (workspace_id, "Ромашка", "ООО «Ромашка»", "7712345678", "buh@romashka.ru", "owner@romashka.ru"):
        assert expected in html


async def test_send_invoice_request_notification_escapes_html_injection(mock_send_email):
    await send_invoice_request_notification(
        to_email="support@alloya.ru",
        workspace_id="w-1",
        workspace_name="OK",
        entity_name="<script>bad()</script>",
        tax_id="<img src=x>",
        contact_email="a@b.com",
        requester_email="c@d.com",
    )

    html = mock_send_email.call_args.kwargs["html"]
    assert "<script>bad()</script>" not in html
    assert "&lt;script&gt;" in html
    assert "<img src=x>" not in html


async def test_send_verification_email_renders_the_letter(mock_send_email, monkeypatch):
    monkeypatch.setattr(CONFIG, "PUBLIC_LEGAL_ENTITY_NAME", "ООО «Отправитель»")
    result = await send_verification_email(
        to_email="owner@example.com",
        verify_url="https://alloya.ru/verify-email?token=abc123",
        expires_in_hours=48,
    )

    assert result is True
    call_kwargs = mock_send_email.call_args.kwargs
    assert call_kwargs["to"] == "owner@example.com"
    assert call_kwargs["subject"] == "Подтвердите почту · аллоя"
    html = call_kwargs["html"]
    assert 'href="https://alloya.ru/verify-email?token=abc123"' in html
    assert "48 часов" in html
    assert CONFIG.PUBLIC_LEGAL_ENTITY_NAME not in html
    assert CONFIG.PRIVACY_URL in html


async def test_send_contact_form_notification_renders_sender_and_message(mock_send_email):
    result = await send_contact_form_notification(
        to_email="support@alloya.ru",
        sender_name="Анна Петрова",
        sender_email="jane@example.com",
        message="Line one.\nLine two.",
    )

    assert result is True
    call_kwargs = mock_send_email.call_args.kwargs
    assert call_kwargs["to"] == "support@alloya.ru"
    assert "Анна Петрова" in call_kwargs["subject"]
    html = call_kwargs["html"]
    assert "Анна Петрова" in html
    assert "jane@example.com" in html
    # Newlines must be converted to <br>, not left as raw \n.
    assert "Line one.<br>Line two." in html
    # ``mailto:`` quick-reply link.
    assert 'href="mailto:jane@example.com"' in html


async def test_send_contact_form_notification_escapes_html_in_body(mock_send_email):
    await send_contact_form_notification(
        to_email="support@alloya.ru",
        sender_name="<b>Mallory</b>",
        sender_email="m@evil.com",
        message="<script>alert('xss')</script>\nsecond line",
    )

    html = mock_send_email.call_args.kwargs["html"]
    assert "<script>alert" not in html
    assert "&lt;script&gt;" in html
    assert "<b>Mallory</b>" not in html
    # Escaped body still gets its newline turned into <br>.
    assert "<br>second line" in html
