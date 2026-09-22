import asyncio
from datetime import timedelta
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from src.enums.notification import NotificationChannelKindEnum, NotificationChannelStatusEnum
from src.infrastructure.db import async_session_maker
from src.models.user import User
from src.models.user_notification_channel import UserNotificationChannel
from src.services.notification import ENROLLMENT_TOKEN_TTL, NotificationService
from src.utils.time_utils import utcnow


async def _get_binding(db, user_id, kind):
    return (
        await db.execute(
            select(UserNotificationChannel).where(
                UserNotificationChannel.user_id == user_id,
                UserNotificationChannel.kind == kind,
            )
        )
    ).scalar_one_or_none()


async def test_user_creation_auto_binds_email_channel(db_session, test_user):
    binding = await _get_binding(db_session, test_user.user.id, NotificationChannelKindEnum.EMAIL)
    assert binding is not None
    assert binding.status == NotificationChannelStatusEnum.ACTIVE
    assert binding.destination == test_user.user.email
    assert binding.verified_at is None


async def test_list_for_user_returns_all_bindings(db_session, test_user):
    service = NotificationService(db_session)
    bindings = await service.list_for_user(test_user.user.id)
    assert len(bindings) == 1
    assert bindings[0].kind == NotificationChannelKindEnum.EMAIL


async def test_start_enrollment_creates_pending_telegram_binding(db_session, test_user, configured_telegram):
    service = NotificationService(db_session)
    result = await service.start_enrollment(test_user.user.id, NotificationChannelKindEnum.TELEGRAM)

    assert result.bot_username == "alloya_test_bot"
    assert "alloya_test_bot" in result.deep_link
    assert result.deep_link.startswith("https://t.me/")
    assert result.expires_in_seconds == int(ENROLLMENT_TOKEN_TTL.total_seconds())

    binding = await _get_binding(db_session, test_user.user.id, NotificationChannelKindEnum.TELEGRAM)
    assert binding is not None
    assert binding.status == NotificationChannelStatusEnum.PENDING
    assert binding.enrollment_token is not None
    assert binding.enrollment_token in result.deep_link
    assert binding.destination == ""


async def test_start_enrollment_replaces_existing_token(db_session, test_user, configured_telegram):
    service = NotificationService(db_session)
    first = await service.start_enrollment(test_user.user.id, NotificationChannelKindEnum.TELEGRAM)
    second = await service.start_enrollment(test_user.user.id, NotificationChannelKindEnum.TELEGRAM)

    assert first.deep_link != second.deep_link
    bindings = await service.list_for_user(test_user.user.id)
    telegram_bindings = [b for b in bindings if b.kind == NotificationChannelKindEnum.TELEGRAM]
    # Re-enrolling MUST be idempotent at the row level.
    assert len(telegram_bindings) == 1


async def test_start_enrollment_rejects_email_kind(db_session, test_user):
    service = NotificationService(db_session)
    with pytest.raises(HTTPException) as excinfo:
        await service.start_enrollment(test_user.user.id, NotificationChannelKindEnum.EMAIL)
    assert excinfo.value.status_code == 400
    assert excinfo.value.detail == "notification_channel_no_enrollment_required"


@pytest.mark.parametrize("setting", ["TELEGRAM_BOT_USERNAME", "TELEGRAM_BOT_TOKEN", "TELEGRAM_WEBHOOK_SECRET"])
async def test_start_enrollment_rejects_unconfigured_bot(
    db_session,
    test_user,
    configured_telegram,
    monkeypatch,
    setting,
):
    monkeypatch.setattr(f"src.config.CONFIG.{setting}", "")
    service = NotificationService(db_session)
    with pytest.raises(HTTPException) as excinfo:
        await service.start_enrollment(test_user.user.id, NotificationChannelKindEnum.TELEGRAM)
    assert excinfo.value.status_code == 503


async def test_complete_enrollment_marks_binding_active(db_session, test_user, configured_telegram):
    service = NotificationService(db_session)
    await service.start_enrollment(test_user.user.id, NotificationChannelKindEnum.TELEGRAM)
    token = (await _get_binding(db_session, test_user.user.id, NotificationChannelKindEnum.TELEGRAM)).enrollment_token
    assert token is not None

    binding = await service.complete_enrollment(
        kind=NotificationChannelKindEnum.TELEGRAM,
        token=token,
        destination="999888",
    )

    assert binding is not None
    assert binding.status == NotificationChannelStatusEnum.ACTIVE
    assert binding.destination == "999888"
    assert binding.enrollment_token is None
    assert binding.verified_at is not None


async def test_complete_enrollment_rejects_unknown_token(db_session):
    service = NotificationService(db_session)
    result = await service.complete_enrollment(
        kind=NotificationChannelKindEnum.TELEGRAM,
        token="bogus",
        destination="999888",
    )
    assert result is None


async def test_complete_enrollment_rejects_expired_token(db_session, test_user, configured_telegram):
    service = NotificationService(db_session)
    await service.start_enrollment(test_user.user.id, NotificationChannelKindEnum.TELEGRAM)
    binding = await _get_binding(db_session, test_user.user.id, NotificationChannelKindEnum.TELEGRAM)
    token = binding.enrollment_token
    # Backdate the expiry so the next call sees it as stale.
    binding.enrollment_token_expires_at = utcnow() - timedelta(minutes=1)
    await db_session.flush()

    result = await service.complete_enrollment(
        kind=NotificationChannelKindEnum.TELEGRAM,
        token=token,
        destination="999888",
    )
    assert result is None


async def test_enrollment_expires_at_its_deadline(db_session, test_user, configured_telegram, monkeypatch):
    service = NotificationService(db_session)
    await service.start_enrollment(test_user.user.id, NotificationChannelKindEnum.TELEGRAM)
    binding = await _get_binding(db_session, test_user.user.id, NotificationChannelKindEnum.TELEGRAM)
    monkeypatch.setattr("src.services.notification.utcnow", lambda: binding.enrollment_token_expires_at)

    assert (
        await service.complete_enrollment(NotificationChannelKindEnum.TELEGRAM, binding.enrollment_token, "999888")
        is None
    )
    await db_session.refresh(binding)
    assert binding.status is NotificationChannelStatusEnum.PENDING
    assert binding.destination == ""


@pytest.mark.parametrize("token,destination", [("", "999"), ("tok", "")])
async def test_complete_enrollment_rejects_blank_args(db_session, token, destination):
    service = NotificationService(db_session)
    result = await service.complete_enrollment(
        kind=NotificationChannelKindEnum.TELEGRAM,
        token=token,
        destination=destination,
    )
    assert result is None


async def test_email_cannot_be_disabled_because_nothing_could_bring_it_back(db_session, test_user):
    service = NotificationService(db_session)

    with pytest.raises(HTTPException) as exc:
        await service.disable_channel(test_user.user.id, NotificationChannelKindEnum.EMAIL)

    assert exc.value.status_code == 400
    binding = await _get_binding(db_session, test_user.user.id, NotificationChannelKindEnum.EMAIL)
    assert binding is not None


async def test_disable_channel_returns_false_for_missing(db_session, test_user):
    service = NotificationService(db_session)
    deleted = await service.disable_channel(test_user.user.id, NotificationChannelKindEnum.TELEGRAM)
    assert deleted is False


async def test_concurrent_enrollments_and_delivery_have_one_binding_and_one_winner(
    committed_billing_database,
    configured_telegram,
):
    async with async_session_maker() as db:
        user = User(email=f"notification-{uuid4().hex}@example.com", password_hash="unused")
        db.add(user)
        await db.commit()
        user_id = user.id

    async def start():
        async with async_session_maker() as db:
            return await NotificationService(db).start_enrollment(user_id, NotificationChannelKindEnum.TELEGRAM)

    attempts = await asyncio.gather(start(), start())
    async with async_session_maker() as db:
        bindings = list(
            (
                await db.execute(select(UserNotificationChannel).where(UserNotificationChannel.user_id == user_id))
            ).scalars()
        )
        assert len(bindings) == 1
        token = bindings[0].enrollment_token
        stale_token = next(
            result.deep_link.split("start=")[1] for result in attempts if not result.deep_link.endswith(token)
        )
        service = NotificationService(db)
        assert await service.complete_enrollment(NotificationChannelKindEnum.TELEGRAM, stale_token, "100") is None

    async def complete(destination):
        async with async_session_maker() as db:
            return await NotificationService(db).complete_enrollment(
                NotificationChannelKindEnum.TELEGRAM,
                token,
                destination,
            )

    results = await asyncio.gather(complete("101"), complete("102"))
    winners = [result for result in results if result is not None]
    assert len(winners) == 1
    async with async_session_maker() as db:
        binding = await _get_binding(db, user_id, NotificationChannelKindEnum.TELEGRAM)
        assert binding.status is NotificationChannelStatusEnum.ACTIVE
        assert binding.destination == winners[0].destination
        assert binding.enrollment_token is None
        service = NotificationService(db)
        assert await service.complete_enrollment(NotificationChannelKindEnum.TELEGRAM, token, "103") is None
        retry = await service.start_enrollment(user_id, NotificationChannelKindEnum.TELEGRAM)
        await service.disable_channel(user_id, NotificationChannelKindEnum.TELEGRAM)
        assert (
            await service.complete_enrollment(
                NotificationChannelKindEnum.TELEGRAM,
                retry.deep_link.split("start=")[1],
                "104",
            )
            is None
        )
        assert await service.list_for_user(user_id) == []
