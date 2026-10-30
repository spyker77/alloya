from sqlalchemy import select

from src.enums.common import WorkspaceRoleEnum
from src.enums.webhook import WebhookEndpointStatusEnum
from src.integrations.crypto import get_default_crypto
from src.models.webhook import WebhookEndpoint
from src.security.jwt import create_access_token
from src.services.webhook import WebhookService, signing_secrets
from src.services.workspace import WorkspaceService
from src.utils.time_utils import utcnow

ENDPOINT = {"url": "https://hooks.example.com/alloya", "description": "CRM"}


async def member_headers(db_session, create_test_user, owner):
    workspace_service = WorkspaceService(db_session)
    invite = await workspace_service.create_invite(
        workspace_id=owner.workspace_id,
        created_by_id=owner.user.id,
        role=WorkspaceRoleEnum.MEMBER,
    )
    member = await create_test_user()
    await workspace_service.accept_invite(invite.code, member.user)
    return {
        "Authorization": f"Bearer {create_access_token(member.user.id, member.user.token_version, owner.workspace_id)}"
    }


async def test_endpoints_require_auth(test_client):
    assert (await test_client.get("/webhooks/endpoints")).status_code == 401
    assert (await test_client.post("/webhooks/endpoints", json=ENDPOINT)).status_code == 401


async def test_the_secret_is_shown_once_at_creation_and_never_again(
    test_client,
    auth_headers,
    db_session,
    resolvable_webhook_urls,
):
    created = await test_client.post("/webhooks/endpoints", json=ENDPOINT, headers=auth_headers)

    assert created.status_code == 201
    secret = created.json()["secret"]
    assert len(secret) >= 32

    listed = await test_client.get("/webhooks/endpoints", headers=auth_headers)
    assert listed.status_code == 200
    (item,) = listed.json()["items"]
    assert item["url"] == ENDPOINT["url"]
    assert "secret" not in item
    assert "encrypted_secret" not in item

    stored = (await db_session.execute(select(WebhookEndpoint))).scalar_one()
    assert stored.encrypted_secret != secret.encode()
    assert get_default_crypto().decrypt_string(stored.encrypted_secret, version=stored.encryption_key_version) == secret


async def test_an_http_url_is_refused_before_it_can_be_stored(
    test_client,
    auth_headers,
    db_session,
    resolvable_webhook_urls,
):
    resp = await test_client.post(
        "/webhooks/endpoints",
        json={**ENDPOINT, "url": "http://hooks.example.com/x"},
        headers=auth_headers,
    )

    assert resp.status_code == 422
    assert (await db_session.execute(select(WebhookEndpoint))).scalars().all() == []


async def test_an_endpoint_aimed_at_our_own_network_is_refused_with_a_clear_error(
    test_client,
    auth_headers,
    db_session,
):
    resp = await test_client.post(
        "/webhooks/endpoints",
        json={**ENDPOINT, "url": "https://169.254.169.254/meta"},
        headers=auth_headers,
    )

    assert resp.status_code == 400
    assert (await db_session.execute(select(WebhookEndpoint))).scalars().all() == []


async def test_rotating_the_secret_issues_a_new_one_and_keeps_the_old_one_signing(
    test_client,
    auth_headers,
    db_session,
    resolvable_webhook_urls,
):
    created = await test_client.post("/webhooks/endpoints", json=ENDPOINT, headers=auth_headers)
    endpoint_id, first = created.json()["endpoint"]["id"], created.json()["secret"]

    rotated = await test_client.post(f"/webhooks/endpoints/{endpoint_id}/secret", headers=auth_headers)

    assert rotated.status_code == 200
    assert rotated.json()["secret"] != first
    stored = (await db_session.execute(select(WebhookEndpoint))).scalar_one()
    await db_session.refresh(stored)
    assert signing_secrets(stored, WebhookService(db_session).crypto) == [rotated.json()["secret"], first]
    assert stored.previous_secret_expires_at > utcnow()


async def test_disabling_and_re_enabling_clears_the_failure_streak(
    test_client,
    auth_headers,
    db_session,
    resolvable_webhook_urls,
):
    created = await test_client.post("/webhooks/endpoints", json=ENDPOINT, headers=auth_headers)
    assert created.status_code == 201, created.text
    endpoint_id = created.json()["endpoint"]["id"]
    stored = (await db_session.execute(select(WebhookEndpoint))).scalar_one()
    stored.consecutive_failures = 4
    await db_session.commit()

    disabled = await test_client.patch(
        f"/webhooks/endpoints/{endpoint_id}",
        json={"status": "disabled"},
        headers=auth_headers,
    )
    assert disabled.json()["status"] == WebhookEndpointStatusEnum.DISABLED.value

    enabled = await test_client.patch(
        f"/webhooks/endpoints/{endpoint_id}",
        json={"status": "active"},
        headers=auth_headers,
    )
    assert enabled.json()["status"] == WebhookEndpointStatusEnum.ACTIVE.value
    assert enabled.json()["consecutive_failures"] == 0


async def test_a_member_can_read_but_never_change_the_workspaces_webhooks(
    test_client,
    auth_headers,
    db_session,
    create_test_user,
    auth_headers_for,
    test_user,
    resolvable_webhook_urls,
):
    created = await test_client.post("/webhooks/endpoints", json=ENDPOINT, headers=auth_headers)
    endpoint_id = created.json()["endpoint"]["id"]
    headers = await member_headers(db_session, create_test_user, test_user)

    assert (await test_client.get("/webhooks/endpoints", headers=headers)).status_code == 200
    assert (await test_client.post("/webhooks/endpoints", json=ENDPOINT, headers=headers)).status_code == 403
    assert (
        await test_client.patch(
            f"/webhooks/endpoints/{endpoint_id}",
            json={"status": "disabled"},
            headers=headers,
        )
    ).status_code == 403
    assert (await test_client.delete(f"/webhooks/endpoints/{endpoint_id}", headers=headers)).status_code == 403


async def test_one_workspace_can_never_touch_anothers_endpoint(
    test_client,
    auth_headers,
    create_test_user,
    auth_headers_for,
    resolvable_webhook_urls,
):
    created = await test_client.post("/webhooks/endpoints", json=ENDPOINT, headers=auth_headers)
    endpoint_id = created.json()["endpoint"]["id"]
    stranger = auth_headers_for(await create_test_user())

    assert (await test_client.get("/webhooks/endpoints", headers=stranger)).json()["items"] == []
    assert (await test_client.get(f"/webhooks/endpoints/{endpoint_id}/deliveries", headers=stranger)).status_code == 404
    assert (
        await test_client.patch(
            f"/webhooks/endpoints/{endpoint_id}",
            json={"status": "disabled"},
            headers=stranger,
        )
    ).status_code == 404
    assert (await test_client.delete(f"/webhooks/endpoints/{endpoint_id}", headers=stranger)).status_code == 404


async def test_the_same_url_cannot_be_registered_twice(test_client, auth_headers, resolvable_webhook_urls):
    assert (await test_client.post("/webhooks/endpoints", json=ENDPOINT, headers=auth_headers)).status_code == 201
    second = await test_client.post("/webhooks/endpoints", json=ENDPOINT, headers=auth_headers)

    assert second.status_code == 409


async def test_deleting_an_endpoint_stops_it_being_listed(test_client, auth_headers, resolvable_webhook_urls):
    created = await test_client.post("/webhooks/endpoints", json=ENDPOINT, headers=auth_headers)
    endpoint_id = created.json()["endpoint"]["id"]

    assert (await test_client.delete(f"/webhooks/endpoints/{endpoint_id}", headers=auth_headers)).status_code == 204
    assert (await test_client.get("/webhooks/endpoints", headers=auth_headers)).json()["items"] == []
    assert (await test_client.delete(f"/webhooks/endpoints/{endpoint_id}", headers=auth_headers)).status_code == 404
