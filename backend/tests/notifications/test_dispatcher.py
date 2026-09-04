from uuid import uuid4

from sqlalchemy import delete, select

from src.enums.notification import (
    NotificationChannelKindEnum,
    NotificationChannelStatusEnum,
    NotificationEnrollmentEnum,
    NotificationEventEnum,
)
from src.models.user_notification_channel import UserNotificationChannel
from src.notifications.base import ChannelSpec, NotificationDeliveryError, NotificationPayload
from src.notifications.dispatcher import deliver_to_channels, resolve_active_channels
from src.notifications.registry import CHANNELS


async def _dispatch(db, user_id):
    channels = await resolve_active_channels(db, [user_id])
    return (await deliver_to_channels(channels, _payload())).get(user_id, {})


def _payload() -> NotificationPayload:
    return NotificationPayload(
        event=NotificationEventEnum.NEW_CALL,
        subject="Test",
        body_text="hello",
    )


async def _add_binding(
    db,
    user_id,
    kind: NotificationChannelKindEnum,
    status: NotificationChannelStatusEnum = NotificationChannelStatusEnum.ACTIVE,
    destination: str = "dest",
):
    binding = UserNotificationChannel(
        user_id=user_id,
        kind=kind,
        status=status,
        destination=destination,
    )
    db.add(binding)
    await db.flush()
    return binding


def _register_fake_channel(kind: NotificationChannelKindEnum, sender) -> ChannelSpec:
    spec = ChannelSpec(
        kind=kind,
        name_i18n_key=f"notifications_channel_{kind.value}_name",
        description_i18n_key=f"notifications_channel_{kind.value}_description",
        enrollment=NotificationEnrollmentEnum.NONE,
        sender=sender,
    )
    CHANNELS[kind] = spec
    return spec


async def test_dispatch_returns_empty_dict_when_no_bindings(db_session, test_user, clean_notification_registry):
    # Drop the auto-bound EMAIL row so this test really has zero bindings.
    await db_session.execute(
        delete(UserNotificationChannel).where(UserNotificationChannel.user_id == test_user.user.id)
    )
    await db_session.flush()

    results = await _dispatch(db_session, test_user.user.id)
    assert results == {}


async def test_dispatch_skips_inactive_bindings(db_session, test_user, clean_notification_registry):
    calls: list[tuple[str, NotificationPayload]] = []

    async def _sender(dest: str, payload: NotificationPayload) -> bool:
        calls.append((dest, payload))
        return True

    _register_fake_channel(NotificationChannelKindEnum.EMAIL, sender=_sender)
    # Replace the auto-bound EMAIL row with a DISABLED one so the
    # dispatcher should NOT fan out to it.
    binding = (
        await db_session.execute(
            select(UserNotificationChannel).where(UserNotificationChannel.user_id == test_user.user.id)
        )
    ).scalar_one()
    binding.status = NotificationChannelStatusEnum.DISABLED
    await db_session.flush()

    results = await _dispatch(db_session, test_user.user.id)
    assert results == {}
    assert calls == []


async def test_dispatch_calls_sender_for_active_binding(db_session, test_user, clean_notification_registry):
    calls: list[tuple[str, NotificationPayload]] = []

    async def _sender(dest: str, payload: NotificationPayload) -> bool:
        calls.append((dest, payload))
        return True

    _register_fake_channel(NotificationChannelKindEnum.EMAIL, sender=_sender)

    results = await _dispatch(db_session, test_user.user.id)

    assert results == {NotificationChannelKindEnum.EMAIL: True}
    assert len(calls) == 1
    assert calls[0][0] == test_user.user.email


async def test_dispatch_isolates_failures_per_channel(db_session, test_user, clean_notification_registry):
    async def _ok_sender(dest: str, payload: NotificationPayload) -> bool:
        return True

    async def _failing_sender(dest: str, payload: NotificationPayload) -> bool:
        raise NotificationDeliveryError("nope")

    _register_fake_channel(NotificationChannelKindEnum.EMAIL, sender=_ok_sender)
    _register_fake_channel(NotificationChannelKindEnum.TELEGRAM, sender=_failing_sender)

    await _add_binding(
        db_session,
        test_user.user.id,
        NotificationChannelKindEnum.TELEGRAM,
        destination="555",
    )

    results = await _dispatch(db_session, test_user.user.id)
    # EMAIL still succeeded even though TELEGRAM blew up.
    assert results[NotificationChannelKindEnum.EMAIL] is True
    assert results[NotificationChannelKindEnum.TELEGRAM] is False


async def test_dispatch_skips_unknown_user(db_session, clean_notification_registry):
    results = await _dispatch(db_session, uuid4())
    assert results == {}
