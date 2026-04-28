from uuid import uuid4

from sqlalchemy import delete, select

from src.enums.notification import (
    NotificationChannelKindEnum,
    NotificationChannelStatusEnum,
    NotificationEventEnum,
)
from src.models.user_notification_channel import UserNotificationChannel
from src.notifications.base import (
    ChannelSpec,
    NotificationDeliveryError,
    NotificationPayload,
)
from src.notifications.dispatcher import dispatch_to_user
from src.notifications.registry import CHANNELS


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


def _register_fake_channel(
    kind: NotificationChannelKindEnum,
    sender,
) -> ChannelSpec:
    # Tests rely on the ``clean_notification_registry`` fixture to snapshot
    # and restore ``CHANNELS`` around each test, so direct assignment here
    # is safe — the production catalog is put back on teardown.
    spec = ChannelSpec(
        kind=kind,
        name_i18n_key=f"notifications_channel_{kind.value}_name",
        description_i18n_key=f"notifications_channel_{kind.value}_description",
        requires_enrollment=False,
        sender=sender,
    )
    CHANNELS[kind] = spec
    return spec


async def test_dispatch_returns_empty_dict_when_no_bindings(db_session, test_user, clean_notification_registry):
    # Drop the auto-bound EMAIL row so this test really has zero bindings.
    await db_session.execute(delete(UserNotificationChannel).where(UserNotificationChannel.user_id == test_user.id))
    await db_session.flush()

    results = await dispatch_to_user(db_session, test_user.id, _payload())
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
        await db_session.execute(select(UserNotificationChannel).where(UserNotificationChannel.user_id == test_user.id))
    ).scalar_one()
    binding.status = NotificationChannelStatusEnum.DISABLED
    await db_session.flush()

    results = await dispatch_to_user(db_session, test_user.id, _payload())
    assert results == {}
    assert calls == []


async def test_dispatch_calls_sender_for_active_binding(db_session, test_user, clean_notification_registry):
    calls: list[tuple[str, NotificationPayload]] = []

    async def _sender(dest: str, payload: NotificationPayload) -> bool:
        calls.append((dest, payload))
        return True

    _register_fake_channel(NotificationChannelKindEnum.EMAIL, sender=_sender)

    results = await dispatch_to_user(db_session, test_user.id, _payload())

    assert results == {NotificationChannelKindEnum.EMAIL: True}
    assert len(calls) == 1
    assert calls[0][0] == test_user.email


async def test_dispatch_isolates_failures_per_channel(db_session, test_user, clean_notification_registry):
    async def _ok_sender(dest: str, payload: NotificationPayload) -> bool:
        return True

    async def _failing_sender(dest: str, payload: NotificationPayload) -> bool:
        raise NotificationDeliveryError("nope")

    _register_fake_channel(NotificationChannelKindEnum.EMAIL, sender=_ok_sender)
    _register_fake_channel(NotificationChannelKindEnum.TELEGRAM, sender=_failing_sender)

    await _add_binding(
        db_session,
        test_user.id,
        NotificationChannelKindEnum.TELEGRAM,
        destination="555",
    )

    results = await dispatch_to_user(db_session, test_user.id, _payload())
    # EMAIL still succeeded even though TELEGRAM blew up.
    assert results[NotificationChannelKindEnum.EMAIL] is True
    assert results[NotificationChannelKindEnum.TELEGRAM] is False


async def test_dispatch_filters_by_only_kinds(db_session, test_user, clean_notification_registry):
    seen_kinds: list[NotificationChannelKindEnum] = []

    async def _sender_email(dest: str, payload: NotificationPayload) -> bool:
        seen_kinds.append(NotificationChannelKindEnum.EMAIL)
        return True

    async def _sender_telegram(dest: str, payload: NotificationPayload) -> bool:
        seen_kinds.append(NotificationChannelKindEnum.TELEGRAM)
        return True

    _register_fake_channel(NotificationChannelKindEnum.EMAIL, sender=_sender_email)
    _register_fake_channel(NotificationChannelKindEnum.TELEGRAM, sender=_sender_telegram)
    await _add_binding(
        db_session,
        test_user.id,
        NotificationChannelKindEnum.TELEGRAM,
        destination="555",
    )

    await dispatch_to_user(
        db_session,
        test_user.id,
        _payload(),
        only_kinds=[NotificationChannelKindEnum.TELEGRAM],
    )
    assert seen_kinds == [NotificationChannelKindEnum.TELEGRAM]


async def test_dispatch_skips_unknown_user(db_session, clean_notification_registry):
    results = await dispatch_to_user(db_session, uuid4(), _payload())
    assert results == {}
