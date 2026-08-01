from src.services.notification import NotificationService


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
    assert bindings, "the user was left with no way to be notified"


async def test_disable_missing_binding_returns_404(test_client, auth_headers):
    response = await test_client.delete("/notifications/channels/telegram", headers=auth_headers)
    assert response.status_code == 404
