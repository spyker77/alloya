import base64
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx2
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy import select, update

from src.config import CONFIG
from src.enums.notification import NotificationChannelKindEnum, NotificationChannelStatusEnum, NotificationEventEnum
from src.enums.telephony import CallOutcomeEnum
from src.models.push_subscription import PushSubscription
from src.models.user_notification_channel import UserNotificationChannel
from src.notifications.base import (
    NotificationConfigError,
    NotificationDeliveryError,
    NotificationFacts,
    NotificationPayload,
)
from src.notifications.push.channel import OUTCOME_BODIES, PUSH_POLICIES, push_message, send
from src.notifications.push.encryption import decrypt_as_receiver, encrypt_for_subscription
from src.notifications.registry import CHANNELS, EVENTS
from src.services.notification import MAX_PUSH_DEVICES_PER_USER, NotificationService
from src.utils.ssrf import SafeResolvingTransport

PHONE = "+79161234567"
SUMMARY = "Иван Петров записался на балаяж в субботу"


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _browser_keys() -> tuple[str, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    p256dh = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return _b64url(p256dh), _b64url(b"0123456789abcdef")


def test_the_browser_can_decrypt_what_we_encrypt_for_it():
    receiver = ec.generate_private_key(ec.SECP256R1())
    p256dh = _b64url(
        receiver.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    )
    auth = _b64url(b"fedcba9876543210")
    plaintext = b'{"title":"\xd0\x9d\xd0\xbe\xd0\xb2\xd1\x8b\xd0\xb9"}'

    body = encrypt_for_subscription(p256dh, auth, plaintext)

    assert body[16:20] == (4096).to_bytes(4, "big")
    assert body[20] == 65
    assert decrypt_as_receiver(receiver, auth, body) == plaintext
    assert encrypt_for_subscription(p256dh, auth, plaintext) != body


def _configure_vapid(monkeypatch):
    private = ec.generate_private_key(ec.SECP256R1())
    raw = private.private_numbers().private_value.to_bytes(32, "big")
    public = private.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    monkeypatch.setattr("src.notifications.push.channel.CONFIG.VAPID_PRIVATE_KEY", _b64url(raw))
    monkeypatch.setattr("src.notifications.push.channel.CONFIG.VAPID_PUBLIC_KEY", _b64url(public))
    monkeypatch.setattr("src.notifications.push.channel.CONFIG.VAPID_SUBJECT", "mailto:ops@alloya.ru")


def _personal_payload(**overrides) -> NotificationPayload:
    facts = overrides.pop("facts", NotificationFacts(call_id=uuid4(), outcome=CallOutcomeEnum.RESOLVED.value))
    return NotificationPayload(
        event=overrides.pop("event", NotificationEventEnum.NEW_CALL),
        subject=f"Новый звонок · {PHONE}",
        body_text=f"Резюме: {SUMMARY}",
        body_html=f"<p>{SUMMARY}</p>",
        link=f"https://alloya.ru/dashboard/calls/{facts.call_id}",
        facts=facts,
        **overrides,
    )


def test_every_event_has_a_push_policy_and_every_outcome_a_wording():
    assert set(PUSH_POLICIES) == set(EVENTS)
    assert set(OUTCOME_BODIES) == set(CallOutcomeEnum)
    assert NotificationChannelKindEnum.PUSH in CHANNELS


def test_a_push_message_carries_no_personal_data_from_the_payload():
    payload = _personal_payload()

    message = push_message(payload)

    assert set(message) == {"event", "call_id", "title", "body", "url", "tag", "web_push", "notification"}
    assert message["web_push"] == 8030
    assert message["notification"] == {
        "title": message["title"],
        "body": message["body"],
        "tag": message["tag"],
        "lang": "ru",
        "navigate": f"{CONFIG.PUBLIC_BASE_URL.rstrip('/')}{message['url']}?source=push",
        "app_badge": "1",
    }
    flat = " ".join(str(v) for v in message.values())
    assert PHONE not in flat
    assert "Иван" not in flat and "балаяж" not in flat
    assert message["url"] == f"/dashboard/calls/{payload.facts.call_id}"
    assert message["body"] == OUTCOME_BODIES[CallOutcomeEnum.RESOLVED]
    partial = push_message(_personal_payload(facts=NotificationFacts(outcome=CallOutcomeEnum.PARTIAL.value)))
    assert partial["body"] == "Вопрос пока не закрыт"


def test_a_new_call_without_an_outcome_or_id_still_lands_on_the_calls_list():
    message = push_message(_personal_payload(facts=NotificationFacts()))

    assert message["url"] == "/dashboard/calls"
    assert message["body"] == PUSH_POLICIES[NotificationEventEnum.NEW_CALL].body
    assert message["tag"] == "new_call:latest"


def test_low_balance_push_does_not_claim_package_calls_stop():
    message = push_message(_personal_payload(event=NotificationEventEnum.BALANCE_LOW, facts=NotificationFacts()))

    assert message["body"] == "Пополните баланс для звонков сверх пакета и аренды номеров"
    assert message["url"] == "/dashboard/settings?tab=billing"
    assert message["notification"]["navigate"].endswith("/dashboard/settings?tab=billing&source=push")


async def test_send_refuses_without_vapid_keys(monkeypatch):
    monkeypatch.setattr("src.notifications.push.channel.CONFIG.VAPID_PRIVATE_KEY", "")

    with pytest.raises(NotificationConfigError):
        await send(str(uuid4()), _personal_payload())


async def test_send_refuses_a_destination_that_is_not_a_user_id(monkeypatch):
    _configure_vapid(monkeypatch)
    with pytest.raises(NotificationDeliveryError):
        await send("chat-42", _personal_payload())


def _mock_push_service(monkeypatch, handler) -> None:
    real_client = httpx2.AsyncClient

    def client(**kwargs):
        assert isinstance(kwargs.pop("transport", None), SafeResolvingTransport)
        return real_client(transport=httpx2.MockTransport(handler), **kwargs)

    monkeypatch.setattr("src.notifications.push.channel.httpx2.AsyncClient", client)


async def _subscribe(db, user_id, endpoint):
    p256dh, auth = _browser_keys()
    return await NotificationService(db).save_push_subscription(user_id, endpoint, p256dh, auth, "Safari iOS", None)


async def test_send_delivers_encrypted_to_every_device_and_prunes_the_gone_ones(db_session, test_user, monkeypatch):
    _configure_vapid(monkeypatch)
    live = "https://push.example/live"
    gone = "https://push.example/gone"
    await _subscribe(db_session, test_user.user.id, live)
    await _subscribe(db_session, test_user.user.id, gone)
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(410 if request.url == gone else 201)

    _mock_push_service(monkeypatch, handler)

    assert await send(str(test_user.user.id), _personal_payload()) is True

    remaining = (await db_session.execute(select(PushSubscription.endpoint))).scalars().all()
    assert remaining == [live]
    request = next(r for r in seen if r.url == live)
    assert request.headers["Content-Encoding"] == "aes128gcm"
    assert request.headers["Authorization"].startswith("vapid t=")
    assert request.headers["TTL"] == "3600"
    assert request.headers["Urgency"] == "high"
    assert SUMMARY.encode() not in request.content and PHONE.encode() not in request.content


async def test_a_rate_limited_push_service_gets_one_retry_then_the_send_reports_failure(
    db_session, test_user, monkeypatch
):
    _configure_vapid(monkeypatch)
    await _subscribe(db_session, test_user.user.id, "https://push.example/busy")
    calls = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        return httpx2.Response(429)

    _mock_push_service(monkeypatch, handler)
    monkeypatch.setattr("src.notifications.push.channel.asyncio.sleep", AsyncMock())

    assert await send(str(test_user.user.id), _personal_payload()) is False
    assert calls == 2


async def test_a_push_endpoint_pointing_at_a_private_address_is_never_contacted(db_session, test_user, monkeypatch):
    _configure_vapid(monkeypatch)
    await _subscribe(db_session, test_user.user.id, "https://127.0.0.1/push")

    assert await send(str(test_user.user.id), _personal_payload()) is False

    remaining = (await db_session.execute(select(PushSubscription.endpoint))).scalars().all()
    assert remaining == ["https://127.0.0.1/push"]


async def test_one_device_with_an_unusable_key_does_not_stop_the_others(db_session, test_user, monkeypatch):
    _configure_vapid(monkeypatch)
    broken = "https://push.example/broken"
    healthy = "https://push.example/healthy"
    await _subscribe(db_session, test_user.user.id, broken)
    await _subscribe(db_session, test_user.user.id, healthy)
    await db_session.execute(
        update(PushSubscription).where(PushSubscription.endpoint == broken).values(p256dh="not-a-key")
    )
    await db_session.commit()
    reached: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        reached.append(str(request.url))
        return httpx2.Response(201)

    _mock_push_service(monkeypatch, handler)

    assert await send(str(test_user.user.id), _personal_payload()) is True
    assert reached == [healthy]


async def test_a_user_keeps_only_the_newest_devices_up_to_the_cap(db_session, test_user):
    for i in range(MAX_PUSH_DEVICES_PER_USER + 2):
        await _subscribe(db_session, test_user.user.id, f"https://push.example/device-{i}")

    endpoints = (
        (
            await db_session.execute(
                select(PushSubscription.endpoint)
                .where(PushSubscription.user_id == test_user.user.id)
                .order_by(PushSubscription.created_at)
            )
        )
        .scalars()
        .all()
    )
    assert len(endpoints) == MAX_PUSH_DEVICES_PER_USER
    assert endpoints[-1] == f"https://push.example/device-{MAX_PUSH_DEVICES_PER_USER + 1}"


async def test_saving_a_subscription_turns_the_channel_on_and_removing_the_last_one_turns_it_off(db_session, test_user):
    service = NotificationService(db_session)
    user_id = test_user.user.id

    await _subscribe(db_session, user_id, "https://push.example/a")
    await _subscribe(db_session, user_id, "https://push.example/b")
    binding = (
        await db_session.execute(
            select(UserNotificationChannel).where(
                UserNotificationChannel.user_id == user_id,
                UserNotificationChannel.kind == NotificationChannelKindEnum.PUSH,
            )
        )
    ).scalar_one()
    assert binding.status == NotificationChannelStatusEnum.ACTIVE
    assert binding.destination == str(user_id)

    assert await service.remove_push_subscription(user_id, "https://push.example/a") is True
    assert await service.remove_push_subscription(user_id, "https://push.example/missing") is False
    assert len(await service.list_push_subscriptions(user_id)) == 1
    assert await service.remove_push_subscription(user_id, "https://push.example/b") is True
    assert (
        await db_session.execute(
            select(UserNotificationChannel).where(
                UserNotificationChannel.user_id == user_id,
                UserNotificationChannel.kind == NotificationChannelKindEnum.PUSH,
            )
        )
    ).scalar_one_or_none() is None


async def test_a_device_handed_to_another_account_moves_with_it(db_session, test_user, create_test_user):
    other = await create_test_user()
    await _subscribe(db_session, test_user.user.id, "https://push.example/shared")

    await _subscribe(db_session, other.user.id, "https://push.example/shared")

    owner = (
        await db_session.execute(
            select(PushSubscription.user_id).where(PushSubscription.endpoint == "https://push.example/shared")
        )
    ).scalar_one()
    assert owner == other.user.id
    assert await NotificationService(db_session).list_push_subscriptions(test_user.user.id) == []


async def test_disabling_push_drops_every_device(db_session, test_user):
    await _subscribe(db_session, test_user.user.id, "https://push.example/a")
    service = NotificationService(db_session)

    assert await service.disable_channel(test_user.user.id, NotificationChannelKindEnum.PUSH) is True

    assert await service.list_push_subscriptions(test_user.user.id) == []
