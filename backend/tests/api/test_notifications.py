from datetime import timedelta
from uuid import UUID

from sqlalchemy import select

from src.enums.notification import NotificationChannelKindEnum, NotificationChannelStatusEnum
from src.models.user_notification_channel import UserNotificationChannel
from src.services.notification import NotificationService
from src.utils.time_utils import utcnow


async def test_list_channel_catalog_unauthenticated(test_client):
    response = await test_client.get("/notifications/channels")
    assert response.status_code == 200
    items = response.json()["items"]
    kinds = {entry["kind"] for entry in items}
    # All three channels should be in the static catalog regardless of
    # whether the workspace has any bot tokens configured.
    assert "email" in kinds
    assert "telegram" in kinds
    assert "max" in kinds


async def test_list_my_bindings_returns_auto_email(test_client, auth_headers, test_user):
    response = await test_client.get("/notifications/channels/bindings", headers=auth_headers)
    assert response.status_code == 200
    items = response.json()["items"]
    assert len(items) == 1
    entry = items[0]
    assert entry["kind"] == "email"
    assert entry["status"] == "active"
    assert entry["destination"] == test_user.user.email


async def test_start_telegram_enrollment_returns_deep_link(test_client, auth_headers, configured_telegram):
    response = await test_client.post("/notifications/channels/telegram/enroll", headers=auth_headers)
    assert response.status_code == 201
    payload = response.json()
    assert payload["bot_username"] == "alloya_test_bot"
    assert payload["deep_link"].startswith("https://t.me/alloya_test_bot?start=")
    assert payload["expires_in_seconds"] > 0


async def test_expired_enrollment_is_visible_and_retry_replaces_only_its_token(
    test_client,
    auth_headers,
    db_session,
    test_user,
    configured_telegram,
    monkeypatch,
):
    service = NotificationService(db_session)
    first = await service.start_enrollment(test_user.user.id, NotificationChannelKindEnum.TELEGRAM)
    expired_at = utcnow() + timedelta(minutes=16)
    monkeypatch.setattr("src.services.notification.utcnow", lambda: expired_at)

    response = await test_client.get("/notifications/channels/bindings", headers=auth_headers)
    binding = next(item for item in response.json()["items"] if item["kind"] == "telegram")
    assert binding["status"] == "expired"
    assert "enrollment_token" not in binding
    stored = (
        await db_session.execute(
            select(UserNotificationChannel).where(UserNotificationChannel.id == UUID(binding["id"]))
        )
    ).scalar_one()
    assert stored.status is NotificationChannelStatusEnum.PENDING

    retry = await test_client.post("/notifications/channels/telegram/enroll", headers=auth_headers)
    assert retry.status_code == 201
    assert retry.json()["deep_link"] != first.deep_link
    response = await test_client.get("/notifications/channels/bindings", headers=auth_headers)
    assert [(item["id"], item["status"]) for item in response.json()["items"] if item["kind"] == "telegram"] == [
        (binding["id"], "pending")
    ]
    assert (
        await service.complete_enrollment(
            NotificationChannelKindEnum.TELEGRAM,
            first.deep_link.split("start=")[1],
            "999888",
        )
        is None
    )


async def test_start_email_enrollment_is_rejected(test_client, auth_headers):
    response = await test_client.post("/notifications/channels/email/enroll", headers=auth_headers)
    assert response.status_code == 400
    assert response.json()["error"]["message"] == "notification_channel_no_enrollment_required"


async def test_disabling_email_is_refused_at_the_api(test_client, auth_headers, db_session, test_user):
    response = await test_client.delete("/notifications/channels/email", headers=auth_headers)
    assert response.status_code == 400
    assert response.json()["error"]["message"] == "notification_channel_cannot_be_disabled"

    service = NotificationService(db_session)
    bindings = await service.list_for_user(test_user.user.id)
    assert bindings


async def test_disable_missing_binding_returns_404(test_client, auth_headers):
    response = await test_client.delete("/notifications/channels/telegram", headers=auth_headers)
    assert response.status_code == 404


async def test_push_public_key_is_public_but_absent_until_configured(test_client, monkeypatch):
    monkeypatch.setattr("src.notifications.push.channel.CONFIG.VAPID_PUBLIC_KEY", "")
    assert (await test_client.get("/notifications/push/public-key")).status_code == 404

    monkeypatch.setattr("src.notifications.push.channel.CONFIG.VAPID_PRIVATE_KEY", "priv")
    monkeypatch.setattr("src.notifications.push.channel.CONFIG.VAPID_PUBLIC_KEY", "pub-key")
    monkeypatch.setattr("src.notifications.push.channel.CONFIG.VAPID_SUBJECT", "mailto:ops@alloya.ru")
    monkeypatch.setattr("src.api.notifications.CONFIG.VAPID_PUBLIC_KEY", "pub-key")

    response = await test_client.get("/notifications/push/public-key")

    assert response.status_code == 200
    assert response.json() == {"public_key": "pub-key"}


async def test_a_browser_saves_lists_and_removes_its_push_subscription(test_client, auth_headers, monkeypatch):
    for name, value in (
        ("VAPID_PRIVATE_KEY", "priv"),
        ("VAPID_PUBLIC_KEY", "pub"),
        ("VAPID_SUBJECT", "mailto:ops@alloya.ru"),
    ):
        monkeypatch.setattr(f"src.notifications.push.channel.CONFIG.{name}", value)
    body = {"endpoint": "https://push.example/device-1", "keys": {"p256dh": "p", "auth": "a"}, "expiration_time": None}

    assert (await test_client.put("/notifications/push/subscriptions", json=body)).status_code in (401, 403)
    saved = await test_client.put(
        "/notifications/push/subscriptions", json=body, headers={**auth_headers, "User-Agent": "Mobile Safari"}
    )
    assert saved.status_code == 204

    listed = await test_client.get("/notifications/push/subscriptions", headers=auth_headers)
    assert listed.status_code == 200
    assert [(i["endpoint"], i["user_agent"]) for i in listed.json()["items"]] == [
        ("https://push.example/device-1", "Mobile Safari")
    ]
    bindings = await test_client.get("/notifications/channels/bindings", headers=auth_headers)
    assert any(b["kind"] == "push" and b["status"] == "active" for b in bindings.json()["items"])

    removed = await test_client.request(
        "DELETE",
        "/notifications/push/subscriptions",
        json={"endpoint": "https://push.example/device-1"},
        headers=auth_headers,
    )
    assert removed.status_code == 204
    assert (await test_client.get("/notifications/push/subscriptions", headers=auth_headers)).json()["items"] == []


async def test_push_enrollment_is_browser_driven_so_the_bot_enrollment_is_refused(test_client, auth_headers):
    response = await test_client.post("/notifications/push/enroll", headers=auth_headers)
    assert response.status_code in (400, 404, 405)
    response = await test_client.post("/notifications/channels/push/enroll", headers=auth_headers)
    assert response.status_code == 400


async def test_an_http_endpoint_is_refused(test_client, auth_headers):
    body = {"endpoint": "http://push.example/insecure", "keys": {"p256dh": "p", "auth": "a"}}
    assert (
        await test_client.put("/notifications/push/subscriptions", json=body, headers=auth_headers)
    ).status_code == 422
