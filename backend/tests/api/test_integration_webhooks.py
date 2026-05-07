from uuid import uuid4

from sqlalchemy import select

from src.enums.integration import IntegrationAuthTypeEnum, IntegrationProviderEnum, IntegrationStatusEnum
from src.models.integration import IntegrationConnection

PARTNER_TOKEN = "test-partner-token"
SALON_ID = 12345


async def _create_yclients_connection(
    db_session,
    workspace_id,
    *,
    salon_id: int = SALON_ID,
    status: IntegrationStatusEnum = IntegrationStatusEnum.ACTIVE,
):
    row = IntegrationConnection(
        id=uuid4(),
        workspace_id=workspace_id,
        provider=IntegrationProviderEnum.YCLIENTS,
        display_name="Test Salon",
        external_account_id=str(salon_id),
        external_account_name="Test Salon",
        auth_type=IntegrationAuthTypeEnum.MARKETPLACE_INSTALL,
        encrypted_credentials=b"\x00",
        encryption_key_version=1,
        config={"company_id": salon_id},
        status=status,
    )
    db_session.add(row)
    await db_session.commit()
    return row


async def test_yclients_webhook_uninstall_deletes_connection(
    test_client, db_session, test_user, monkeypatch, integration_crypto_keys
):
    monkeypatch.setattr("src.config.CONFIG.YCLIENTS_PARTNER_TOKEN", PARTNER_TOKEN)
    await _create_yclients_connection(db_session, test_user.workspace_id)

    response = await test_client.post(
        "/webhook/integrations/yclients",
        json={
            "salon_id": SALON_ID,
            "application_id": 7777,
            "event": "uninstall",
            "partner_token": PARTNER_TOKEN,
        },
    )
    assert response.status_code == 200

    remaining = (
        (
            await db_session.execute(
                select(IntegrationConnection).where(IntegrationConnection.workspace_id == test_user.workspace_id)
            )
        )
        .scalars()
        .all()
    )
    assert remaining == []


async def test_yclients_webhook_freeze_marks_needs_reauth(
    test_client, db_session, test_user, monkeypatch, integration_crypto_keys
):
    monkeypatch.setattr("src.config.CONFIG.YCLIENTS_PARTNER_TOKEN", PARTNER_TOKEN)
    conn = await _create_yclients_connection(db_session, test_user.workspace_id)

    response = await test_client.post(
        "/webhook/integrations/yclients",
        json={
            "salon_id": SALON_ID,
            "application_id": 7777,
            "event": "freeze",
            "partner_token": PARTNER_TOKEN,
        },
    )
    assert response.status_code == 200

    await db_session.refresh(conn)
    assert conn.status == IntegrationStatusEnum.NEEDS_REAUTH
    assert conn.last_error == "frozen by YCLIENTS"


async def test_yclients_webhook_rejects_wrong_partner_token(test_client, monkeypatch):
    monkeypatch.setattr("src.config.CONFIG.YCLIENTS_PARTNER_TOKEN", PARTNER_TOKEN)
    response = await test_client.post(
        "/webhook/integrations/yclients",
        json={
            "salon_id": SALON_ID,
            "application_id": 7777,
            "event": "uninstall",
            "partner_token": "not-our-token",
        },
    )
    assert response.status_code == 403


async def test_yclients_webhook_rejects_missing_partner_token(test_client, monkeypatch):
    monkeypatch.setattr("src.config.CONFIG.YCLIENTS_PARTNER_TOKEN", PARTNER_TOKEN)
    response = await test_client.post(
        "/webhook/integrations/yclients",
        json={
            "salon_id": SALON_ID,
            "application_id": 7777,
            "event": "uninstall",
        },
    )
    assert response.status_code == 403


async def test_yclients_webhook_rejects_when_partner_token_unconfigured(test_client, monkeypatch):
    # Even a sender presenting an empty string must be rejected if we have no
    # configured token to compare against — fail-closed.
    monkeypatch.setattr("src.config.CONFIG.YCLIENTS_PARTNER_TOKEN", "")
    response = await test_client.post(
        "/webhook/integrations/yclients",
        json={
            "salon_id": SALON_ID,
            "application_id": 7777,
            "event": "uninstall",
            "partner_token": "",
        },
    )
    assert response.status_code == 403


async def test_yclients_webhook_orphan_event_acks_with_200(test_client, monkeypatch):
    # Webhook for a salon we don't track — ack so YCLIENTS stops retrying.
    monkeypatch.setattr("src.config.CONFIG.YCLIENTS_PARTNER_TOKEN", PARTNER_TOKEN)
    response = await test_client.post(
        "/webhook/integrations/yclients",
        json={
            "salon_id": 99999999,
            "application_id": 7777,
            "event": "uninstall",
            "partner_token": PARTNER_TOKEN,
        },
    )
    assert response.status_code == 200


async def test_yclients_webhook_unknown_event_acks_with_200(
    test_client, db_session, test_user, monkeypatch, integration_crypto_keys
):
    # Connection is preserved (no state change) but we ack to avoid retries.
    monkeypatch.setattr("src.config.CONFIG.YCLIENTS_PARTNER_TOKEN", PARTNER_TOKEN)
    conn = await _create_yclients_connection(db_session, test_user.workspace_id)
    response = await test_client.post(
        "/webhook/integrations/yclients",
        json={
            "salon_id": SALON_ID,
            "application_id": 7777,
            "event": "future_event_we_do_not_handle_yet",
            "partner_token": PARTNER_TOKEN,
        },
    )
    assert response.status_code == 200
    await db_session.refresh(conn)
    assert conn.status == IntegrationStatusEnum.ACTIVE


async def test_yclients_webhook_rejects_missing_salon_or_event(test_client, monkeypatch):
    monkeypatch.setattr("src.config.CONFIG.YCLIENTS_PARTNER_TOKEN", PARTNER_TOKEN)
    response = await test_client.post(
        "/webhook/integrations/yclients",
        json={"partner_token": PARTNER_TOKEN, "application_id": 7777},
    )
    assert response.status_code == 400


async def test_yclients_webhook_rejects_non_numeric_salon_id(test_client, monkeypatch):
    monkeypatch.setattr("src.config.CONFIG.YCLIENTS_PARTNER_TOKEN", PARTNER_TOKEN)
    response = await test_client.post(
        "/webhook/integrations/yclients",
        json={
            "salon_id": "not-a-number",
            "application_id": 7777,
            "event": "uninstall",
            "partner_token": PARTNER_TOKEN,
        },
    )
    assert response.status_code == 400
