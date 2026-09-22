from src.enums.notification import NotificationChannelKindEnum, NotificationChannelStatusEnum
from src.services.notification import NotificationService


async def test_telegram_webhook_rejects_missing_header(test_client, configured_telegram):
    response = await test_client.post(
        "/webhook/notifications/telegram",
        json={},
    )
    assert response.status_code == 403


async def test_telegram_webhook_rejects_wrong_header(test_client, configured_telegram):
    response = await test_client.post(
        "/webhook/notifications/telegram",
        json={},
        headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"},
    )
    assert response.status_code == 403


async def test_telegram_webhook_completes_enrollment(test_client, db_session, test_user, configured_telegram):
    service = NotificationService(db_session)
    enrollment = await service.start_enrollment(test_user.user.id, NotificationChannelKindEnum.TELEGRAM)
    token = enrollment.deep_link.split("start=")[-1]

    response = await test_client.post(
        "/webhook/notifications/telegram",
        json={
            "update_id": 1,
            "message": {
                "message_id": 1,
                "chat": {"id": 999888, "type": "private"},
                "text": f"/start {token}",
            },
        },
        headers={"X-Telegram-Bot-Api-Secret-Token": "telegram-webhook-secret"},
    )
    assert response.status_code == 200

    bindings = await service.list_for_user(test_user.user.id)
    telegram_binding = next(b for b in bindings if b.kind == NotificationChannelKindEnum.TELEGRAM)
    assert telegram_binding.status == NotificationChannelStatusEnum.ACTIVE
    assert telegram_binding.destination == "999888"


async def test_telegram_webhook_acks_non_start_messages(test_client, configured_telegram):
    response = await test_client.post(
        "/webhook/notifications/telegram",
        json={
            "update_id": 2,
            "message": {
                "message_id": 1,
                "chat": {"id": 1, "type": "private"},
                "text": "hello, what can you do?",
            },
        },
        headers={"X-Telegram-Bot-Api-Secret-Token": "telegram-webhook-secret"},
    )
    assert response.status_code == 200


async def test_telegram_enrollment_ignores_group_edited_and_malformed_updates(
    test_client,
    db_session,
    test_user,
    configured_telegram,
):
    service = NotificationService(db_session)
    enrollment = await service.start_enrollment(test_user.user.id, NotificationChannelKindEnum.TELEGRAM)
    token = enrollment.deep_link.split("start=")[1]
    message = {"chat": {"id": 123, "type": "private"}, "text": f"/start {token}"}
    for update in (
        [],
        {"message": []},
        {"message": {**message, "chat": None}},
        {"message": {**message, "chat": {"id": -123, "type": "group"}}},
        {"message": {**message, "chat": {"id": True, "type": "private"}}},
        {"message": {**message, "text": {"untrusted": token}}},
        {"edited_message": message},
    ):
        response = await test_client.post(
            "/webhook/notifications/telegram",
            json=update,
            headers={"X-Telegram-Bot-Api-Secret-Token": "telegram-webhook-secret"},
        )
        assert response.status_code == 200
        binding = next(
            b for b in await service.list_for_user(test_user.user.id) if b.kind is NotificationChannelKindEnum.TELEGRAM
        )
        assert binding.status is NotificationChannelStatusEnum.PENDING
        assert binding.destination == ""


async def test_max_webhook_rejects_missing_header(test_client, configured_max):
    response = await test_client.post("/webhook/notifications/max", json={})
    assert response.status_code == 403


async def test_max_webhook_rejects_wrong_secret(test_client, configured_max):
    response = await test_client.post("/webhook/notifications/max", json={}, headers={"X-Max-Bot-Api-Secret": "wrong"})
    assert response.status_code == 403


async def test_max_webhook_completes_enrollment(test_client, db_session, test_user, configured_max):
    service = NotificationService(db_session)
    enrollment = await service.start_enrollment(test_user.user.id, NotificationChannelKindEnum.MAX)
    token = enrollment.deep_link.split("start=")[-1]

    response = await test_client.post(
        "/webhook/notifications/max",
        json={
            "update_type": "message_created",
            "message": {
                "sender": {"user_id": 12345, "name": "Test"},
                "body": {"text": f"/start {token}"},
            },
        },
        headers={"X-Max-Bot-Api-Secret": "max-webhook-secret"},
    )
    assert response.status_code == 200

    bindings = await service.list_for_user(test_user.user.id)
    max_binding = next(b for b in bindings if b.kind == NotificationChannelKindEnum.MAX)
    assert max_binding.status == NotificationChannelStatusEnum.ACTIVE
    assert max_binding.destination == "12345"


async def test_max_webhook_acks_unknown_token_silently(test_client, configured_max):
    response = await test_client.post(
        "/webhook/notifications/max",
        json={
            "update_type": "message_created",
            "message": {
                "sender": {"user_id": 12345},
                "body": {"text": "/start nope"},
            },
        },
        headers={"X-Max-Bot-Api-Secret": "max-webhook-secret"},
    )
    assert response.status_code == 200
