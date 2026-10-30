from datetime import timedelta
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import jwt as pyjwt
import pytest
from sqlalchemy import select

from src.config import CONFIG
from src.enums.common import TokenTypeEnum, WorkspaceRoleEnum
from src.enums.consent import ConsentSourceEnum, ConsentTypeEnum
from src.infrastructure.db import db_context
from src.models.consent import Consent
from src.models.workspace import WorkspaceInvite
from src.security.auth import get_current_user_from_token
from src.security.jwt import create_access_token
from src.services.user import UserService
from src.services.workspace import WorkspaceService
from src.utils.time_utils import utcnow


async def test_register_success(test_client):
    user_data = {"email": "new@example.com", "password": "newpassword123", "pd_consent": True}

    response = await test_client.post("/auth/register", json=user_data)

    assert response.status_code == 201
    data = response.json()
    assert data["user"]["email"] == user_data["email"]
    assert "access_token" in data
    assert "refresh_token" in response.cookies


async def test_register_existing_user(test_client, test_user):
    user_data = {
        "email": test_user.user.email,
        "password": "newpassword123",
        "pd_consent": True,
    }

    response = await test_client.post("/auth/register", json=user_data)

    assert response.status_code == 400
    assert "не удалось завершить" in response.json()["error"]["message"].lower()


async def test_register_blocks_disposable_email(test_client):
    user_data = {
        "email": "abuse@mailinator.com",
        "password": "newpassword123",
        "pd_consent": True,
    }

    response = await test_client.post("/auth/register", json=user_data)

    assert response.status_code == 400
    assert "не удалось завершить" in response.json()["error"]["message"].lower()


async def test_register_with_valid_invite_code(test_client, create_test_user, db_session):
    owner = await create_test_user()
    workspace_service = WorkspaceService(db_session)
    invite = await workspace_service.create_invite(
        workspace_id=owner.workspace_id,
        created_by_id=owner.user.id,
        role=WorkspaceRoleEnum.MEMBER,
    )
    user_data = {
        "email": "invitee@example.com",
        "password": "newpassword123",
        "invite_code": invite.code,
        "pd_consent": True,
    }

    response = await test_client.post("/auth/register", json=user_data)

    assert response.status_code == 201
    data = response.json()
    assert data["user"]["email"] == user_data["email"]
    assert data["user"]["memberships"][0]["workspace"]["id"] == str(owner.workspace_id)
    assert data["user"]["memberships"][0]["role"] == WorkspaceRoleEnum.MEMBER.value


async def test_register_with_invalid_invite_code(test_client, db_session):
    user_data = {
        "email": "invitee-invalid@example.com",
        "password": "newpassword123",
        "invite_code": "invalid-code-12345",
        "pd_consent": True,
    }

    response = await test_client.post("/auth/register", json=user_data)

    assert response.status_code == 400
    assert "приглашение недействительно" in response.json()["error"]["message"].lower()


async def test_register_with_expired_invite_code(test_client, create_test_user, db_session):
    owner = await create_test_user()
    invite = WorkspaceInvite(
        workspace_id=owner.workspace_id,
        code="expired-invite-code",
        role=WorkspaceRoleEnum.MEMBER,
        expires_at=utcnow() - timedelta(days=1),
        created_by_id=owner.user.id,
    )
    db_session.add(invite)
    await db_session.commit()

    user_data = {
        "email": "invitee-expired@example.com",
        "password": "newpassword123",
        "invite_code": "expired-invite-code",
        "pd_consent": True,
    }

    response = await test_client.post("/auth/register", json=user_data)

    assert response.status_code == 400
    assert "приглашение недействительно" in response.json()["error"]["message"].lower()


async def test_register_with_max_uses_reached_invite(test_client, create_test_user, db_session):
    owner = await create_test_user()
    invite = WorkspaceInvite(
        workspace_id=owner.workspace_id,
        code="maxed-invite-code",
        role=WorkspaceRoleEnum.MEMBER,
        expires_at=utcnow() + timedelta(days=7),
        max_uses=1,
        uses=1,
        created_by_id=owner.user.id,
    )
    db_session.add(invite)
    await db_session.commit()

    user_data = {
        "email": "invitee-maxed@example.com",
        "password": "newpassword123",
        "invite_code": "maxed-invite-code",
        "pd_consent": True,
    }

    response = await test_client.post("/auth/register", json=user_data)

    assert response.status_code == 400
    assert "приглашение недействительно" in response.json()["error"]["message"].lower()


@pytest.mark.parametrize(
    "payload",
    [
        {"email": "no-consent@example.com", "password": "newpassword123"},
        {"email": "declined@example.com", "password": "newpassword123", "pd_consent": False},
    ],
    ids=["missing_pd_consent", "declined_pd_consent"],
)
async def test_register_requires_pd_consent(test_client, payload):
    response = await test_client.post("/auth/register", json=payload)

    assert response.status_code == 422


async def test_register_records_consents(test_client):
    user_data = {
        "email": "consent-rec@example.com",
        "password": "newpassword123",
        "pd_consent": True,
    }

    response = await test_client.post("/auth/register", json=user_data)

    assert response.status_code == 201
    user_id = UUID(response.json()["user"]["id"])

    async with db_context() as session:
        rows = (await session.execute(select(Consent).where(Consent.user_id == user_id))).scalars().all()

    by_type = {row.consent_type: row for row in rows}
    assert by_type[ConsentTypeEnum.PD_PROCESSING].granted is True
    assert by_type[ConsentTypeEnum.PD_PROCESSING].source == ConsentSourceEnum.REGISTRATION
    assert by_type[ConsentTypeEnum.MARKETING_EMAIL].granted is False


async def test_register_records_marketing_consent_when_opted_in(test_client):
    user_data = {
        "email": "marketing-yes@example.com",
        "password": "newpassword123",
        "pd_consent": True,
        "marketing_consent": True,
    }

    response = await test_client.post("/auth/register", json=user_data)

    assert response.status_code == 201
    user_id = UUID(response.json()["user"]["id"])

    async with db_context() as session:
        rows = (await session.execute(select(Consent).where(Consent.user_id == user_id))).scalars().all()

    by_type = {row.consent_type: row.granted for row in rows}
    assert by_type[ConsentTypeEnum.MARKETING_EMAIL] is True


@pytest.mark.parametrize(
    "email, password, expected_status",
    [
        (None, "testpassword123", 200),
        (None, "wrongpassword", 401),
        ("nonexistent@example.com", "testpassword123", 401),
    ],
    ids=["test-user-email", "wrong-password", "unknown-email"],
)
async def test_login(test_client, test_user, email, password, expected_status):
    response = await test_client.post(
        "/auth/login",
        json={
            "email": email or test_user.user.email,
            "password": password,
        },
    )

    assert response.status_code == expected_status
    if expected_status == 200:
        data = response.json()
        assert "access_token" in data
        assert data["user"]["email"] == test_user.user.email
        assert "refresh_token" in response.cookies
    else:
        assert "error" in response.json()


async def test_refresh_valid(test_client, refresh_cookie):
    response = await test_client.post("/auth/refresh", headers={"Cookie": f"refresh_token={refresh_cookie}"})

    assert response.status_code == 200
    data = response.json()
    assert "access_token" in data
    assert data["token_type"] == "bearer"
    assert "refresh_token" in response.cookies


async def test_refresh_returns_working_access_token(test_client, test_user, refresh_cookie):
    refresh_response = await test_client.post("/auth/refresh", headers={"Cookie": f"refresh_token={refresh_cookie}"})
    new_access_token = refresh_response.json()["access_token"]

    me_response = await test_client.get("/users/me", headers={"Authorization": f"Bearer {new_access_token}"})

    assert me_response.status_code == 200
    assert me_response.json()["email"] == test_user.user.email


async def test_refresh_no_cookie(test_client):
    response = await test_client.post("/auth/refresh")

    assert response.status_code == 401
    assert "Токен обновления не предоставлен" in response.json()["error"]["message"]


async def test_refresh_wrong_token_type(test_client, test_user):
    access_token = create_access_token(test_user.user.id, test_user.user.token_version, test_user.workspace_id)

    response = await test_client.post("/auth/refresh", headers={"Cookie": f"refresh_token={access_token}"})

    assert response.status_code == 401
    assert "Недействительный или просроченный" in response.json()["error"]["message"]


async def test_refresh_expired_token(test_client, test_user):
    expired_payload = {
        "sub": str(test_user.user.id),
        "type": TokenTypeEnum.REFRESH,
        "version": test_user.user.token_version,
        "exp": utcnow() - timedelta(seconds=1),
        "iat": utcnow() - timedelta(days=8),
    }
    expired_token = pyjwt.encode(expired_payload, CONFIG.SECRET_KEY, algorithm="HS256")

    response = await test_client.post("/auth/refresh", headers={"Cookie": f"refresh_token={expired_token}"})

    assert response.status_code == 401


@pytest.mark.parametrize("profile_password", [False, True])
async def test_refresh_revoked_version(test_client, test_user, db_session, refresh_cookie, profile_password):
    access = create_access_token(test_user.user.id, test_user.user.token_version, test_user.workspace_id)
    legacy_claims = pyjwt.decode(access, CONFIG.SECRET_KEY, algorithms=["HS256"])
    legacy_claims.pop("version", None)
    legacy_access = pyjwt.encode(legacy_claims, CONFIG.SECRET_KEY, algorithm="HS256")
    for token in (access, legacy_access):
        headers = {"Authorization": f"Bearer {token}"}
        assert (await test_client.get("/users/me", headers=headers)).status_code == 200
        assert await get_current_user_from_token(token) is not None

    password = test_user.password
    if profile_password:
        password = "Replacement-password9!"
        changed = await test_client.patch(
            "/users/me",
            json={"password": password},
            headers={"Authorization": f"Bearer {access}"},
        )
        assert changed.status_code == 200
    else:
        test_user.user.token_version += 1
        await db_session.commit()

    response = await test_client.post("/auth/refresh", headers={"Cookie": f"refresh_token={refresh_cookie}"})

    assert response.status_code == 401
    assert "отозван" in response.json()["error"]["message"].lower()

    for token in (access, legacy_access):
        headers = {"Authorization": f"Bearer {token}"}
        assert (await test_client.get("/users/me", headers=headers)).status_code == 401
        assert await get_current_user_from_token(token) is None
        switched = await test_client.post(
            "/auth/switch-workspace",
            json={"workspace_id": str(test_user.workspace_id)},
            headers=headers,
        )
        assert switched.status_code == 401
        assert "refresh_token" not in switched.cookies
        changed = await test_client.post(
            "/auth/password/change",
            json={"current_password": test_user.password, "new_password": "Replacement-password9!"},
            headers=headers,
        )
        assert changed.status_code == 401

    login = await test_client.post("/auth/login", json={"email": test_user.user.email, "password": password})
    assert login.status_code == 200
    current = login.json()["access_token"]
    assert pyjwt.decode(current, CONFIG.SECRET_KEY, algorithms=["HS256"])["version"] == test_user.user.token_version
    assert (await test_client.get("/users/me", headers={"Authorization": f"Bearer {current}"})).status_code == 200


async def test_refresh_inactive_user(test_client, test_user, db_session, refresh_cookie):
    test_user.user.is_active = False
    await db_session.commit()

    response = await test_client.post("/auth/refresh", headers={"Cookie": f"refresh_token={refresh_cookie}"})

    assert response.status_code == 401
    assert "неактивен" in response.json()["error"]["message"].lower()


async def test_logout_clears_cookie(test_client, test_user):
    login_response = await test_client.post(
        "/auth/login",
        json={"email": test_user.user.email, "password": "testpassword123"},
    )
    assert "refresh_token" in login_response.cookies

    response = await test_client.post("/auth/logout")

    assert response.status_code == 204
    set_cookie_header = response.headers.get("set-cookie", "")
    assert "refresh_token" in set_cookie_header
    assert "max-age=0" in set_cookie_header.lower() or '""' in set_cookie_header


async def test_password_change_revokes_refresh(test_client, test_user, auth_headers, refresh_cookie):
    change_response = await test_client.post(
        "/auth/password/change",
        headers=auth_headers,
        json={"current_password": "testpassword123", "new_password": "newpassword456"},
    )
    assert change_response.status_code == 204

    response = await test_client.post("/auth/refresh", headers={"Cookie": f"refresh_token={refresh_cookie}"})

    assert response.status_code == 401
    assert "отозван" in response.json()["error"]["message"].lower()


@pytest.mark.parametrize(
    "email,expect_dispatch",
    [(None, True), ("nobody-exists@example.com", False)],
    ids=["existing_email", "nonexistent_email"],
)
async def test_forgot_password(test_client, test_user, email, expect_dispatch):
    with patch("src.api.auth.send_password_reset_email_task") as mock_task:
        mock_task.kiq = AsyncMock()
        response = await test_client.post("/auth/password/forgot", json={"email": email or test_user.user.email})

    assert response.status_code == 200
    assert "если аккаунт" in response.json()["message"].lower()
    if expect_dispatch:
        mock_task.kiq.assert_awaited_once()
    else:
        mock_task.kiq.assert_not_awaited()


async def test_forgot_password_sends_the_first_letter_then_stops(test_client, test_user):
    with patch("src.api.auth.send_password_reset_email_task") as mock_task:
        mock_task.kiq = AsyncMock()
        for _ in range(6):
            await test_client.post("/auth/password/forgot", json={"email": test_user.user.email})

    assert 1 <= mock_task.kiq.await_count <= 3


async def test_forgot_password_limit_is_per_address_not_global(test_client, test_user, create_test_user):
    with patch("src.api.auth.send_password_reset_email_task") as mock_task:
        mock_task.kiq = AsyncMock()
        for _ in range(6):
            await test_client.post("/auth/password/forgot", json={"email": test_user.user.email})
        spent = mock_task.kiq.await_count

        other = await create_test_user()
        await test_client.post("/auth/password/forgot", json={"email": other.user.email})

    assert mock_task.kiq.await_count == spent + 1


async def test_forgot_password_anti_enumeration(test_client, test_user):
    with patch("src.api.auth.send_password_reset_email_task") as mock_task:
        mock_task.kiq = AsyncMock()
        resp_existing = await test_client.post("/auth/password/forgot", json={"email": test_user.user.email})
        resp_missing = await test_client.post("/auth/password/forgot", json={"email": "doesnt-exist@example.com"})

    assert resp_existing.json()["message"] == resp_missing.json()["message"]


async def test_forgot_password_invalid_email_format(test_client):
    response = await test_client.post("/auth/password/forgot", json={"email": "not-an-email"})

    assert response.status_code == 422


async def test_reset_password_full_flow(test_client, create_test_user, db_session):
    user_service = UserService(db_session)
    user = await create_test_user()
    raw_token = await user_service.create_reset_token(user.user.email)

    response = await test_client.post("/auth/password/reset", json={"token": raw_token, "password": "mynewpassword42"})

    assert response.status_code == 200
    assert "успешно" in response.json()["message"].lower()

    login_resp = await test_client.post("/auth/login", json={"email": user.user.email, "password": "mynewpassword42"})
    assert login_resp.status_code == 200

    login_old = await test_client.post("/auth/login", json={"email": user.user.email, "password": user.password})
    assert login_old.status_code == 401


async def test_reset_password_invalid_token(test_client):
    response = await test_client.post(
        "/auth/password/reset",
        json={"token": "completely-invalid", "password": "newpassword123"},
    )

    assert response.status_code == 400
    assert "недействительная или просроченная" in response.json()["error"]["message"].lower()


async def test_reset_password_reused_token(test_client, create_test_user, db_session):
    user_service = UserService(db_session)
    user = await create_test_user()
    raw_token = await user_service.create_reset_token(user.user.email)

    resp1 = await test_client.post("/auth/password/reset", json={"token": raw_token, "password": "firstnewpass123"})
    assert resp1.status_code == 200

    resp2 = await test_client.post("/auth/password/reset", json={"token": raw_token, "password": "secondnewpass123"})
    assert resp2.status_code == 400
    assert "недействительная или просроченная" in resp2.json()["error"]["message"].lower()


async def test_reset_password_session_invalidation(test_client, create_test_user, db_session):
    user_service = UserService(db_session)
    user = await create_test_user()
    original_version = user.user.token_version
    user_id = user.user.id

    login_resp = await test_client.post("/auth/login", json={"email": user.user.email, "password": user.password})
    assert login_resp.status_code == 200
    old_refresh = login_resp.cookies.get("refresh_token")
    assert old_refresh is not None

    raw_token = await user_service.create_reset_token(user.user.email)
    resp = await test_client.post("/auth/password/reset", json={"token": raw_token, "password": "afterreset456"})
    assert resp.status_code == 200

    async with db_context() as fresh_session:
        fresh_user_service = UserService(fresh_session)
        updated_user = await fresh_user_service.get_user_by_id(user_id)
    assert updated_user.token_version == original_version + 1

    refresh_resp = await test_client.post("/auth/refresh", headers={"Cookie": f"refresh_token={old_refresh}"})
    assert refresh_resp.status_code == 401
    assert "отозван" in refresh_resp.json()["error"]["message"].lower()


@pytest.mark.parametrize(
    "password,expected_status",
    [
        ("short", 422),
        ("", 422),
        ("a" * 101, 422),
        ("validpw8", 400),
    ],
    ids=["too-short", "empty", "too-long", "valid-length-invalid-token"],
)
async def test_reset_password_validation(test_client, password, expected_status):
    response = await test_client.post("/auth/password/reset", json={"token": "some-token", "password": password})

    assert response.status_code == expected_status


@pytest.mark.parametrize(
    "payload",
    [{"password": "newpassword123"}, {"token": "some-token"}],
    ids=["missing_token", "missing_password"],
)
async def test_reset_password_missing_fields(test_client, payload):
    response = await test_client.post("/auth/password/reset", json=payload)

    assert response.status_code == 422


async def test_switch_workspace_success(test_client, auth_headers, test_user, create_test_user, db_session):
    other = await create_test_user()
    workspace_service = WorkspaceService(db_session)
    await workspace_service.add_member(other.workspace_id, test_user.user.id, WorkspaceRoleEnum.MEMBER)
    await db_session.commit()

    response = await test_client.post(
        "/auth/switch-workspace",
        json={"workspace_id": str(other.workspace_id)},
        headers=auth_headers,
    )

    assert response.status_code == 200
    data = response.json()
    new_claims = pyjwt.decode(data["access_token"], CONFIG.SECRET_KEY, algorithms=["HS256"])
    assert new_claims["active_workspace_id"] == str(other.workspace_id)
    assert "refresh_token" in response.cookies


async def test_switch_workspace_not_a_member(test_client, auth_headers, create_test_user):
    stranger = await create_test_user()

    response = await test_client.post(
        "/auth/switch-workspace",
        json={"workspace_id": str(stranger.workspace_id)},
        headers=auth_headers,
    )

    assert response.status_code == 403
    assert "нет доступа" in response.json()["error"]["message"].lower()


async def test_switch_workspace_unauthenticated(test_client):
    response = await test_client.post("/auth/switch-workspace", json={"workspace_id": str(uuid4())})

    assert response.status_code == 401
