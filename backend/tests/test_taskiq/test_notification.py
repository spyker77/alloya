from uuid import uuid4

import pytest

from src.enums.common import CurrencyEnum, TaskSkipReasonEnum, WorkspaceRoleEnum
from src.enums.notification import (
    NotificationCategoryEnum,
    NotificationChannelKindEnum,
    NotificationChannelStatusEnum,
    NotificationEnrollmentEnum,
    NotificationEventEnum,
)
from src.enums.telephony import CallDirectionEnum, CallStatusEnum, SentimentEnum
from src.models.user_notification_channel import UserNotificationChannel
from src.models.workspace import Workspace
from src.notifications.base import ChannelSpec, NotificationPayload
from src.notifications.registry import CHANNELS, EVENTS
from src.taskiq.tasks.notification import _format_duration, dispatch_notification_task, notify_workspace_new_call_task

ACTIVITY = NotificationCategoryEnum.ACTIVITY


def _register_fake_channel(kind: NotificationChannelKindEnum, sender) -> ChannelSpec:
    # Direct assignment is safe because the ``clean_notification_registry``
    # fixture snapshots ``CHANNELS`` and restores it on teardown.
    spec = ChannelSpec(
        kind=kind,
        name_i18n_key=f"notifications_channel_{kind.value}_name",
        description_i18n_key=f"notifications_channel_{kind.value}_description",
        enrollment=NotificationEnrollmentEnum.NONE,
        sender=sender,
    )
    CHANNELS[kind] = spec
    return spec


async def _bind_channel(
    db,
    user_id,
    kind: NotificationChannelKindEnum,
    destination: str,
    status: NotificationChannelStatusEnum = NotificationChannelStatusEnum.ACTIVE,
) -> UserNotificationChannel:
    binding = UserNotificationChannel(
        user_id=user_id,
        kind=kind,
        status=status,
        destination=destination,
    )
    db.add(binding)
    await db.flush()
    return binding


async def test_dispatch_notification_task_happy_path(db_session, test_user, clean_notification_registry):
    sent: list[tuple[str, NotificationPayload]] = []

    async def _sender(dest: str, payload: NotificationPayload) -> bool:
        sent.append((dest, payload))
        return True

    _register_fake_channel(NotificationChannelKindEnum.EMAIL, sender=_sender)
    await db_session.commit()

    result = await dispatch_notification_task(
        user_id=str(test_user.user.id),
        event=NotificationEventEnum.NEW_CALL.value,
        subject="Subject",
        body_text="Body text",
        body_html="<p>Body text</p>",
        link="https://example.com/calls/42",
    )

    assert result["status"] == "sent"
    assert result["results"] == {NotificationChannelKindEnum.EMAIL.value: True}
    assert len(sent) == 1
    dest, payload = sent[0]
    assert dest == test_user.user.email
    assert payload.subject == "Subject"
    assert payload.body_text == "Body text"
    assert payload.body_html == "<p>Body text</p>"
    assert payload.link == "https://example.com/calls/42"
    assert payload.event is NotificationEventEnum.NEW_CALL


async def test_an_activity_event_with_no_channel_is_a_quiet_skip(db_session, clean_notification_registry):
    result = await dispatch_notification_task(
        user_id=str(uuid4()),
        event=NotificationEventEnum.NEW_CALL.value,
        subject="s",
        body_text="b",
    )

    assert result["status"] == "skipped"
    assert result["reason"] == TaskSkipReasonEnum.NO_CHANNELS


async def test_a_transactional_event_with_no_channel_is_reported_undelivered(
    db_session,
    clean_notification_registry,
):
    result = await dispatch_notification_task(
        user_id=str(uuid4()),
        event=NotificationEventEnum.BILLING_CANCELLED.value,
        subject="s",
        body_text="b",
    )

    assert result["status"] == "undelivered"
    assert result["reason"] == TaskSkipReasonEnum.NO_CHANNELS


def test_every_notification_event_declares_a_category():
    undeclared = [e.value for e in NotificationEventEnum if e not in EVENTS]

    assert undeclared == []


MUST_REACH_THE_CUSTOMER_IMMEDIATELY = {
    NotificationEventEnum.BILLING_INVOICE_ISSUED,
    NotificationEventEnum.BILLING_RENEWED,
    NotificationEventEnum.BILLING_PAST_DUE,
    NotificationEventEnum.BILLING_CANCELLED,
    NotificationEventEnum.BALANCE_LOW,
    NotificationEventEnum.PARTNER_TIER_PROMOTED,
    NotificationEventEnum.PHONE_SUSPENDED,
    NotificationEventEnum.PHONE_RELEASED,
}


def test_no_transactional_event_is_ever_batchable():
    undigestible = {event for event, spec in EVENTS.items() if not spec.digestible}

    assert undigestible == MUST_REACH_THE_CUSTOMER_IMMEDIATELY


async def test_dispatch_notification_task_invalid_user_id(db_session, clean_notification_registry):
    result = await dispatch_notification_task(
        user_id="not-a-uuid",
        event=NotificationEventEnum.NEW_CALL.value,
        subject="s",
        body_text="b",
    )

    assert result["status"] == "error"
    assert "message" in result


async def test_dispatch_notification_task_invalid_event(db_session, test_user, clean_notification_registry):
    result = await dispatch_notification_task(
        user_id=str(test_user.user.id),
        event="not_a_real_event",
        subject="s",
        body_text="b",
    )

    assert result["status"] == "error"
    assert "message" in result


async def test_dispatch_notification_task_isolates_channel_failure(db_session, test_user, clean_notification_registry):
    async def _ok_sender(dest: str, payload: NotificationPayload) -> bool:
        return True

    async def _boom_sender(dest: str, payload: NotificationPayload) -> bool:
        raise RuntimeError("upstream down")

    _register_fake_channel(NotificationChannelKindEnum.EMAIL, sender=_ok_sender)
    _register_fake_channel(NotificationChannelKindEnum.TELEGRAM, sender=_boom_sender)

    await _bind_channel(db_session, test_user.user.id, NotificationChannelKindEnum.TELEGRAM, destination="555")
    await db_session.commit()

    result = await dispatch_notification_task(
        user_id=str(test_user.user.id),
        event=NotificationEventEnum.NEW_CALL.value,
        subject="s",
        body_text="b",
    )

    assert result["status"] == "sent"
    # EMAIL still succeeds even though TELEGRAM blew up — dispatcher must
    # NOT treat one channel's outage as a task-level failure.
    assert result["results"][NotificationChannelKindEnum.EMAIL.value] is True
    assert result["results"][NotificationChannelKindEnum.TELEGRAM.value] is False


async def _make_workspace_call(create_call, summary: str, sentiment: SentimentEnum, duration: int):
    return await create_call(
        direction=CallDirectionEnum.INCOMING,
        status=CallStatusEnum.COMPLETED,
        called_number="+74950000000",  # inbound: our DID
        outgoing_number="+79990001122",  # inbound: the caller — the number the owner needs
        duration=duration,
        summary=summary,
        sentiment=sentiment,
        currency=CurrencyEnum.RUB,
    )


async def test_notify_workspace_new_call_task_fans_out_to_every_member(
    db_session,
    test_user,
    member_in_workspace,
    create_call,
    clean_notification_registry,
):
    seen: list[tuple[str, NotificationPayload]] = []

    async def _sender(dest: str, payload: NotificationPayload) -> bool:
        seen.append((dest, payload))
        return True

    _register_fake_channel(NotificationChannelKindEnum.EMAIL, sender=_sender)

    second = await member_in_workspace(test_user.workspace_id, WorkspaceRoleEnum.MEMBER)

    call = await _make_workspace_call(create_call, "Call summary", SentimentEnum.POSITIVE, 90)
    await db_session.commit()

    result = await notify_workspace_new_call_task(str(call.id))

    assert result["status"] == "sent"
    # Both workspace members got the fan-out.
    assert str(test_user.user.id) in result["results"]
    assert str(second.user.id) in result["results"]
    assert result["results"][str(test_user.user.id)] == {NotificationChannelKindEnum.EMAIL.value: True}
    assert result["results"][str(second.user.id)] == {NotificationChannelKindEnum.EMAIL.value: True}

    # Payload shape assertions on whatever message the sender saw.
    assert len(seen) == 2
    _, payload = seen[0]
    assert payload.event is NotificationEventEnum.NEW_CALL
    assert "+79990001122" in payload.subject
    assert "Длительность: 1 мин 30 сек" in payload.body_text
    assert "Настроение: Позитивное" in payload.body_text
    assert "Резюме: Call summary" in payload.body_text
    # link is derived from CONFIG.PUBLIC_BASE_URL, which is always set.
    assert payload.link is not None
    assert str(call.id) in payload.link


async def test_notify_workspace_new_call_task_renders_placeholders_when_fields_missing(
    db_session,
    test_user,
    create_call,
    clean_notification_registry,
):
    seen: list[NotificationPayload] = []

    async def _sender(dest: str, payload: NotificationPayload) -> bool:
        seen.append(payload)
        return True

    _register_fake_channel(NotificationChannelKindEnum.EMAIL, sender=_sender)

    call = await create_call(
        direction=CallDirectionEnum.INCOMING,
        status=CallStatusEnum.ERROR,
        duration=0,  # exercises ``not seconds -> "0 сек"`` branch of _format_duration
        summary=None,
        sentiment=None,
        currency=CurrencyEnum.RUB,
    )
    await db_session.commit()

    result = await notify_workspace_new_call_task(str(call.id))

    assert result["status"] == "sent"
    assert len(seen) == 1
    payload = seen[0]
    assert "Длительность: 0 сек" in payload.body_text
    assert "Настроение: —" in payload.body_text
    assert "Резюме: —" in payload.body_text


async def test_notify_workspace_new_call_task_invalid_id(db_session, clean_notification_registry):
    result = await notify_workspace_new_call_task("not-a-uuid")

    assert result["status"] == "error"
    assert "message" in result


async def test_notify_workspace_new_call_task_call_not_found(db_session, clean_notification_registry):
    # Well-formed but unknown UUID — must short-circuit with CALL_NOT_FOUND.
    result = await notify_workspace_new_call_task(str(uuid4()))

    assert result["status"] == "error"
    assert result["reason"] == TaskSkipReasonEnum.CALL_NOT_FOUND


async def test_notify_workspace_new_call_task_no_members(
    db_session,
    create_call,
    clean_notification_registry,
):
    other_workspace = Workspace(name="Empty", slug=f"empty-{uuid4().hex[:8]}")
    db_session.add(other_workspace)
    await db_session.flush()

    # Create a call directly in the empty workspace (no members).
    call = await create_call()
    call.workspace_id = other_workspace.id
    await db_session.commit()

    result = await notify_workspace_new_call_task(str(call.id))

    assert result["status"] == "skipped"
    assert result["reason"] == TaskSkipReasonEnum.NO_MEMBERS


async def test_notify_workspace_new_call_task_link_uses_public_base_url(
    db_session,
    test_user,
    create_call,
    clean_notification_registry,
    monkeypatch,
):
    seen: list[NotificationPayload] = []

    async def _sender(dest: str, payload: NotificationPayload) -> bool:
        seen.append(payload)
        return True

    _register_fake_channel(NotificationChannelKindEnum.EMAIL, sender=_sender)
    monkeypatch.setattr("src.config.CONFIG.PUBLIC_BASE_URL", "https://app.alloya.ru")

    call = await _make_workspace_call(create_call, "Call summary", SentimentEnum.POSITIVE, 90)
    await db_session.commit()

    await notify_workspace_new_call_task(str(call.id))

    assert len(seen) == 1
    assert seen[0].link == f"https://app.alloya.ru/dashboard/calls/{call.id}"


@pytest.mark.parametrize(
    "seconds,expected",
    [
        (None, "0 сек"),
        (0, "0 сек"),
        (1, "1 сек"),
        (30, "30 сек"),
        (59, "59 сек"),
        (60, "1 мин 0 сек"),
        (90, "1 мин 30 сек"),
        (3600, "60 мин 0 сек"),
        (3661, "61 мин 1 сек"),
    ],
    ids=[
        "none",
        "zero",
        "one_second",
        "thirty_seconds",
        "just_under_a_minute",
        "exactly_one_minute",
        "one_minute_thirty",
        "one_hour",
        "one_hour_one_second",
    ],
)
def test_format_duration(seconds, expected):
    assert _format_duration(seconds) == expected
