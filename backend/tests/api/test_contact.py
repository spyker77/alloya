import time
from unittest.mock import AsyncMock, patch

from sqlalchemy import select

from src.enums.consent import ConsentSourceEnum, ConsentTypeEnum
from src.infrastructure.db import db_context
from src.models.consent import Consent

_VALID_PAYLOAD = {
    "name": "Иван Петров",
    "email": "ivan@example.ru",
    "message": "Здравствуйте! Хочу узнать про тарифы.",
    "pd_consent": True,
}


async def test_submit_contact_form_queues_notification(test_client):
    with patch("src.api.contact.send_contact_form_notification_task") as mock_task:
        mock_task.kiq = AsyncMock()

        response = await test_client.post("/contact", json=_VALID_PAYLOAD)

        assert response.status_code == 200
        assert response.json() == {"status": "ok"}

        mock_task.kiq.assert_called_once()
        call_kwargs = mock_task.kiq.call_args.kwargs
        assert call_kwargs["sender_name"] == "Иван Петров"
        assert call_kwargs["sender_email"] == "ivan@example.ru"
        assert call_kwargs["message"] == "Здравствуйте! Хочу узнать про тарифы."


async def test_submit_contact_form_strips_whitespace(test_client):
    with patch("src.api.contact.send_contact_form_notification_task") as mock_task:
        mock_task.kiq = AsyncMock()

        payload = {
            "name": "  Иван  ",
            "email": "ivan@example.ru",
            "message": "  тестовое сообщение  ",
            "pd_consent": True,
        }
        response = await test_client.post("/contact", json=payload)

        assert response.status_code == 200
        call_kwargs = mock_task.kiq.call_args.kwargs
        assert call_kwargs["sender_name"] == "Иван"
        assert call_kwargs["message"] == "тестовое сообщение"


async def test_submit_contact_form_honeypot_silently_dropped(test_client):
    with patch("src.api.contact.send_contact_form_notification_task") as mock_task:
        mock_task.kiq = AsyncMock()

        payload = {**_VALID_PAYLOAD, "fax_number": "https://spam.example.com"}
        response = await test_client.post("/contact", json=payload)

        assert response.status_code == 200
        assert response.json() == {"status": "ok"}
        mock_task.kiq.assert_not_called()


async def test_submit_contact_form_submit_timing_silently_dropped(test_client):
    with patch("src.api.contact.send_contact_form_notification_task") as mock_task:
        mock_task.kiq = AsyncMock()

        now_ms = int(time.time() * 1000)
        payload = {**_VALID_PAYLOAD, "rendered_at_ms": now_ms - 100}  # 100ms after render
        response = await test_client.post("/contact", json=payload)

        assert response.status_code == 200
        assert response.json() == {"status": "ok"}
        mock_task.kiq.assert_not_called()


async def test_submit_contact_form_submit_timing_accepts_human_delay(test_client):
    with patch("src.api.contact.send_contact_form_notification_task") as mock_task:
        mock_task.kiq = AsyncMock()

        now_ms = int(time.time() * 1000)
        payload = {**_VALID_PAYLOAD, "rendered_at_ms": now_ms - 10_000}  # 10s after render
        response = await test_client.post("/contact", json=payload)

        assert response.status_code == 200
        mock_task.kiq.assert_called_once()


async def test_submit_contact_form_rejects_invalid_email(test_client):
    with patch("src.api.contact.send_contact_form_notification_task") as mock_task:
        mock_task.kiq = AsyncMock()

        payload = {**_VALID_PAYLOAD, "email": "not-an-email"}
        response = await test_client.post("/contact", json=payload)

        assert response.status_code == 422
        mock_task.kiq.assert_not_called()


async def test_submit_contact_form_rejects_missing_fields(test_client):
    response = await test_client.post("/contact", json={"name": "only name"})
    assert response.status_code == 422


async def test_submit_contact_form_rejects_oversized_message(test_client):
    payload = {**_VALID_PAYLOAD, "message": "x" * 5001}
    response = await test_client.post("/contact", json=payload)
    assert response.status_code == 422


async def test_submit_contact_form_requires_pd_consent(test_client):
    with patch("src.api.contact.send_contact_form_notification_task") as mock_task:
        mock_task.kiq = AsyncMock()

        payload = {k: v for k, v in _VALID_PAYLOAD.items() if k != "pd_consent"}
        response = await test_client.post("/contact", json=payload)

        assert response.status_code == 422
        mock_task.kiq.assert_not_called()


async def test_submit_contact_form_records_consent(test_client):
    with patch("src.api.contact.send_contact_form_notification_task") as mock_task:
        mock_task.kiq = AsyncMock()

        payload = {**_VALID_PAYLOAD, "email": "consent-contact@example.ru"}
        response = await test_client.post("/contact", json=payload)

        assert response.status_code == 200

    async with db_context() as session:
        rows = (
            (await session.execute(select(Consent).where(Consent.subject_email == "consent-contact@example.ru")))
            .scalars()
            .all()
        )
    assert len(rows) == 1
    assert rows[0].consent_type == ConsentTypeEnum.PD_PROCESSING
    assert rows[0].source == ConsentSourceEnum.CONTACT_FORM
    assert rows[0].granted is True
    assert rows[0].user_id is None
