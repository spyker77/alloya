from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select

import src.security.jwt as jwt_module
from src.enums.common import WorkspaceRoleEnum
from src.enums.identity import WorkspaceMembershipEventTypeEnum
from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.models.phone_number import PhoneNumber
from src.models.user import User
from src.models.workspace import Workspace
from src.models.workspace_membership import WorkspaceMembership
from src.models.workspace_membership_event import WorkspaceMembershipEvent
from src.schemas.user import UserUpdate
from src.security.jwt import RESET_TOKEN_TTL, create_access_token, create_refresh_token, decode_reset_token
from src.services.compliance import RentalInFlightPreventsDeletion
from src.services.email import send_password_reset_email
from src.services.user import UserService
from src.services.workspace import LastOwnerError, WorkspaceService


async def test_get_user_by_id(db_session, test_user):
    user_service = UserService(db_session)
    user = await user_service.get_user_by_id(test_user.user.id)

    assert user is not None
    assert user.id == test_user.user.id
    assert user.email == test_user.user.email


async def test_get_user_by_email(db_session, test_user):
    user_service = UserService(db_session)
    user = await user_service.get_user_by_email(test_user.user.email)

    assert user is not None
    assert user.id == test_user.user.id


@pytest.mark.parametrize(
    "method,lookup_value",
    [
        ("get_user_by_id", lambda: uuid4()),
        ("get_user_by_email", lambda: "nonexistent@example.com"),
    ],
    ids=["by_id", "by_email"],
)
async def test_get_user_not_found(db_session, method, lookup_value):
    user_service = UserService(db_session)
    result = await getattr(user_service, method)(lookup_value())

    assert result is None


async def test_create_user(db_session):
    user_service = UserService(db_session)
    email = f"new-{uuid4()}@example.com"

    user = await user_service.create_user(email=email, password="password123")

    assert user.id is not None
    assert user.email == email
    assert user.password_hash != "password123"
    assert user.memberships[0].role == WorkspaceRoleEnum.OWNER
    assert user.memberships[0].workspace_id is not None
    assert user.memberships[0].workspace.name == f"Рабочее пространство {email.split('@')[0]}"
    assert user.is_active is True


@pytest.mark.parametrize(
    "password_input,is_active,expected",
    [
        ("testpassword123", True, True),
        ("wrongpassword", True, False),
        ("testpassword123", False, False),
    ],
)
async def test_authenticate_user(create_test_user, db_session, password_input, is_active, expected):
    user_service = UserService(db_session)
    user = await create_test_user(is_active=is_active)

    result = await user_service.authenticate_user(user.user.email, password_input)

    assert (result is not None) is expected


async def test_authenticate_user_not_found(db_session):
    user_service = UserService(db_session)
    result = await user_service.authenticate_user("missing@example.com", "irrelevant")

    assert result is None


@pytest.mark.parametrize(
    "current_password,new_password,expected",
    [
        ("testpassword123", "newpass123", True),
        ("wrongpassword", "newpass123", False),
    ],
)
async def test_verify_and_update_password(create_test_user, db_session, current_password, new_password, expected):
    user_service = UserService(db_session)
    user = await create_test_user()

    success = await user_service.verify_and_update_password(user.user.id, current_password, new_password)

    assert success is expected


async def test_verify_and_update_password_user_missing(db_session):
    user_service = UserService(db_session)
    success = await user_service.verify_and_update_password(UUID(int=1), "irrelevant", "newpass")

    assert success is False


async def test_update_user_password_hashes(db_session, create_test_user):
    user_service = UserService(db_session)
    user = await create_test_user()
    old_hash = user.user.password_hash

    updated = await user_service.update_user(user.user.id, UserUpdate(password="newsecurepassword!"))

    assert updated is not None
    assert updated.password_hash != old_hash


async def test_update_user_fields(db_session, test_user):
    user_service = UserService(db_session)
    updated_user = await user_service.update_user_fields(test_user.user, is_active=False)

    assert updated_user.is_active is False


async def test_update_user_not_found(db_session):
    user_service = UserService(db_session)
    result = await user_service.update_user(UUID(int=1), UserUpdate(email="missing@example.com"))

    assert result is None


async def test_delete_user(db_session, test_user):
    user_service = UserService(db_session)
    result = await user_service.delete_user(test_user.user.id)

    assert result is not None

    user = await user_service.get_user_by_id(test_user.user.id)
    assert user is None


async def test_delete_user_not_found(db_session):
    user_service = UserService(db_session)
    result = await user_service.delete_user(uuid4())

    assert result is None


async def test_deactivate_user(db_session, test_user):
    user_service = UserService(db_session)
    deactivated_user = await user_service.deactivate_user(test_user.user.id)

    assert deactivated_user is not None
    assert deactivated_user.is_active is False


async def test_reactivate_user(db_session, test_user):
    user_service = UserService(db_session)
    await user_service.deactivate_user(test_user.user.id)

    reactivated_user = await user_service.reactivate_user(test_user.user.id)

    assert reactivated_user is not None
    assert reactivated_user.is_active is True


@pytest.mark.parametrize(
    "method,expected_result",
    [
        ("deactivate_user", None),
        ("reactivate_user", None),
    ],
)
async def test_activation_operations_user_not_found(db_session, method, expected_result):
    user_service = UserService(db_session)
    result = await getattr(user_service, method)(uuid4())

    assert result == expected_result


async def test_list_users(db_session, create_test_user):
    user_service = UserService(db_session)
    for _ in range(5):
        await create_test_user()

    users, total = await user_service.list_users(page=1, page_size=3)

    assert len(users) == 3
    assert total >= 5


async def test_list_users_pagination(db_session, create_test_user):
    await db_session.execute(delete(User))
    await db_session.flush()

    user_service = UserService(db_session)
    for _ in range(5):
        await create_test_user()

    page1_users, _ = await user_service.list_users(page=1, page_size=3)
    page2_users, _ = await user_service.list_users(page=2, page_size=3)

    assert len(page1_users) == 3
    assert len(page2_users) == 2

    page1_ids = {u.id for u in page1_users}
    page2_ids = {u.id for u in page2_users}
    assert len(page1_ids.intersection(page2_ids)) == 0


async def test_check_email_exists(db_session, test_user):
    user_service = UserService(db_session)
    exists = await user_service.check_email_exists(test_user.user.email)
    assert exists is True

    exists = await user_service.check_email_exists("nonexistent@example.com")
    assert exists is False


async def test_check_email_exists_with_exclusion(db_session, test_user, create_test_user):
    user_service = UserService(db_session)
    other_user = await create_test_user()

    exists = await user_service.check_email_exists(test_user.user.email, exclude_user_id=test_user.user.id)
    assert exists is False

    exists = await user_service.check_email_exists(test_user.user.email, exclude_user_id=other_user.user.id)
    assert exists is True


async def test_admin_reset_password(db_session, test_user):
    user_service = UserService(db_session)
    new_password = "newadminpassword123"

    success = await user_service.admin_reset_password(test_user.user.id, new_password)

    assert success is True

    authenticated = await user_service.authenticate_user(test_user.user.email, new_password)
    assert authenticated is not None
    assert authenticated.id == test_user.user.id


async def test_admin_reset_password_user_not_found(db_session):
    user_service = UserService(db_session)
    success = await user_service.admin_reset_password(uuid4(), "newpassword123")

    assert success is False


async def test_delete_solo_owner_no_members_deletes_workspace(db_session, create_test_user):
    user_service = UserService(db_session)
    user = await create_test_user()
    workspace_id = user.workspace_id

    result = await user_service.delete_user(user.user.id)

    assert result is not None
    assert result.workspace_deleted is True

    assert await user_service.get_user_by_id(user.user.id) is None

    ws = await db_session.execute(select(Workspace).where(Workspace.id == workspace_id))
    assert ws.scalar_one_or_none() is None


async def test_delete_solo_owner_pools_rented_phones_before_cascade(
    db_session,
    create_test_user,
    create_phone_number,
):
    user_service = UserService(db_session)
    user = await create_test_user()
    workspace_id = user.workspace_id
    rented = await create_phone_number(
        owner=user,
        phone_number="+74950000701",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        sip_provider_resource_id="74950000701",
        country_code="RU",
    )

    result = await user_service.delete_user(user.user.id)

    assert result is not None
    assert result.workspace_deleted is True
    rows = (
        (await db_session.execute(select(PhoneNumber).where(PhoneNumber.workspace_id == workspace_id))).scalars().all()
    )
    assert rows == []
    pooled = (await db_session.execute(select(PhoneNumber).where(PhoneNumber.id == rented.id))).scalar_one()
    assert pooled.status == PhoneNumberStatusEnum.POOLED
    assert pooled.workspace_id is None


async def test_deleting_the_account_waits_for_a_number_still_being_connected(
    db_session,
    create_test_user,
    create_phone_number,
):
    user = await create_test_user()
    connecting = await create_phone_number(
        owner=user,
        phone_number="+74950000702",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.PROVISIONING,
        country_code="RU",
    )
    connecting_id = connecting.id

    with pytest.raises(RentalInFlightPreventsDeletion):
        await UserService(db_session).delete_user(user.user.id)

    assert await db_session.get(Workspace, user.workspace_id) is not None
    assert await db_session.get(PhoneNumber, connecting_id) is not None


async def test_delete_co_owner_retains_workspace(db_session, create_test_user, member_in_workspace):
    user_service = UserService(db_session)
    owner1 = await create_test_user()
    await member_in_workspace(owner1.workspace_id, WorkspaceRoleEnum.OWNER)

    workspace_id = owner1.workspace_id

    result = await user_service.delete_user(owner1.user.id)

    assert result is not None
    assert result.workspace_deleted is False

    assert await user_service.get_user_by_id(owner1.user.id) is None

    ws = await db_session.execute(select(Workspace).where(Workspace.id == workspace_id))
    assert ws.scalar_one_or_none() is not None


async def test_delete_multi_workspace_user_deletes_owned_workspace_and_keeps_joined_workspace(
    db_session,
    create_test_user,
):
    user_service = UserService(db_session)
    workspace_service = WorkspaceService(db_session)
    user = await create_test_user()
    joined_owner = await create_test_user()
    owned_workspace_id = user.workspace_id
    joined_workspace_id = joined_owner.workspace_id
    await workspace_service.add_member(joined_workspace_id, user.user.id, WorkspaceRoleEnum.MEMBER)
    await db_session.commit()

    result = await user_service.delete_user(user.user.id)

    assert result is not None
    assert result.workspace_deleted is True
    assert await user_service.get_user_by_id(user.user.id) is None
    assert await workspace_service.get_workspace_by_id(owned_workspace_id) is None
    assert await workspace_service.get_workspace_by_id(joined_workspace_id) is not None
    events = (
        await db_session.execute(
            select(WorkspaceMembershipEvent).where(
                WorkspaceMembershipEvent.event_type == WorkspaceMembershipEventTypeEnum.ACCOUNT_DELETED,
                WorkspaceMembershipEvent.subject_user_id == user.user.id,
            )
        )
    ).scalars()
    assert {event.workspace_id for event in events} == {owned_workspace_id, joined_workspace_id}


async def test_delete_last_owner_with_members_blocked(db_session, create_test_user, member_in_workspace):
    user_service = UserService(db_session)
    owner = await create_test_user()
    await member_in_workspace(owner.workspace_id, WorkspaceRoleEnum.MEMBER)

    with pytest.raises(LastOwnerError):
        await user_service.delete_user(owner.user.id)

    assert await user_service.get_user_by_id(owner.user.id) is not None


async def test_delete_non_owner_retains_workspace(db_session, create_test_user, member_in_workspace):
    user_service = UserService(db_session)
    owner = await create_test_user()
    member = await member_in_workspace(owner.workspace_id, WorkspaceRoleEnum.MEMBER)

    workspace_id = owner.workspace_id

    result = await user_service.delete_user(member.user.id)

    assert result is not None
    assert result.workspace_deleted is False

    assert await user_service.get_user_by_id(member.user.id) is None

    ws = await db_session.execute(select(Workspace).where(Workspace.id == workspace_id))
    assert ws.scalar_one_or_none() is not None

    assert await user_service.get_user_by_id(owner.user.id) is not None


async def test_delete_user_without_workspace(db_session, create_test_user):
    user_service = UserService(db_session)
    user = await create_test_user()
    await db_session.execute(delete(WorkspaceMembership).where(WorkspaceMembership.user_id == user.user.id))
    await db_session.commit()

    result = await user_service.delete_user(user.user.id)

    assert result is not None
    assert result.workspace_deleted is False
    assert await user_service.get_user_by_id(user.user.id) is None


async def test_delete_admin_retains_workspace(db_session, create_test_user, member_in_workspace):
    user_service = UserService(db_session)
    owner = await create_test_user()
    admin = await member_in_workspace(owner.workspace_id, WorkspaceRoleEnum.ADMIN)

    result = await user_service.delete_user(admin.user.id)

    assert result is not None
    assert result.workspace_deleted is False
    assert await user_service.get_user_by_id(admin.user.id) is None
    assert await user_service.get_user_by_id(owner.user.id) is not None


async def test_delete_viewer_retains_workspace(db_session, create_test_user, member_in_workspace):
    user_service = UserService(db_session)
    owner = await create_test_user()
    viewer = await member_in_workspace(owner.workspace_id, WorkspaceRoleEnum.VIEWER)

    result = await user_service.delete_user(viewer.user.id)

    assert result is not None
    assert result.workspace_deleted is False


async def test_delete_last_owner_with_multiple_roles_blocked(db_session, create_test_user, member_in_workspace):
    user_service = UserService(db_session)
    owner = await create_test_user()
    await member_in_workspace(owner.workspace_id, WorkspaceRoleEnum.ADMIN)
    await member_in_workspace(owner.workspace_id, WorkspaceRoleEnum.MEMBER)

    with pytest.raises(LastOwnerError):
        await user_service.delete_user(owner.user.id)


async def test_create_reset_token_for_existing_user(db_session, create_test_user):
    user_service = UserService(db_session)
    user = await create_test_user()

    raw_token = await user_service.create_reset_token(user.user.email)

    claims = decode_reset_token(raw_token)
    assert claims is not None
    assert claims.user_id == user.user.id
    assert claims.token_version == user.user.token_version


async def test_create_reset_token_nonexistent_user(db_session):
    user_service = UserService(db_session)
    raw_token = await user_service.create_reset_token("nobody@example.com")

    assert raw_token is None


async def test_create_reset_token_inactive_user(db_session, create_test_user):
    user_service = UserService(db_session)
    user = await create_test_user(is_active=False)

    raw_token = await user_service.create_reset_token(user.user.email)

    assert raw_token is None


async def test_reset_token_is_single_use_because_the_version_bumps(db_session, create_test_user):
    user_service = UserService(db_session)
    user = await create_test_user()
    raw_token = await user_service.create_reset_token(user.user.email)

    first = await user_service.reset_password_with_token(raw_token, "brandnewpassword99")
    second = await user_service.reset_password_with_token(raw_token, "anotherpassword11")

    assert first is True
    assert second is False


async def test_a_password_change_kills_outstanding_reset_links(db_session, create_test_user):
    user_service = UserService(db_session)
    user = await create_test_user()
    raw_token = await user_service.create_reset_token(user.user.email)
    await user_service.verify_and_update_password(user.user.id, user.password, "manuallychanged77")

    assert await user_service.reset_password_with_token(raw_token, "attackerpassword1") is False


async def test_an_access_token_is_not_a_reset_token(db_session, create_test_user):
    user_service = UserService(db_session)
    user = await create_test_user()
    disguised = create_access_token(user.user.id, user.workspace_id)

    assert decode_reset_token(disguised) is None
    assert await user_service.reset_password_with_token(disguised, "newpassword123") is False


async def test_a_refresh_token_is_not_a_reset_token(db_session, create_test_user):
    user_service = UserService(db_session)
    user = await create_test_user()
    disguised = create_refresh_token(user.user.id, user.user.token_version, user.workspace_id)

    assert decode_reset_token(disguised) is None
    assert await user_service.reset_password_with_token(disguised, "newpassword123") is False


async def test_an_expired_reset_token_is_rejected(db_session, create_test_user, monkeypatch):

    user_service = UserService(db_session)
    user = await create_test_user()
    monkeypatch.setattr(jwt_module, "RESET_TOKEN_TTL", -RESET_TOKEN_TTL)
    raw_token = await user_service.create_reset_token(user.user.email)

    assert decode_reset_token(raw_token) is None
    assert await user_service.reset_password_with_token(raw_token, "newpassword123") is False


async def test_a_tampered_reset_token_is_rejected(db_session, create_test_user):
    user_service = UserService(db_session)
    user = await create_test_user()
    raw_token = await user_service.create_reset_token(user.user.email)
    tampered = raw_token[:-2] + ("AA" if not raw_token.endswith("AA") else "BB")

    assert await user_service.reset_password_with_token(tampered, "newpassword123") is False


async def test_reset_password_full_flow(db_session, create_test_user):
    user_service = UserService(db_session)
    user = await create_test_user()
    raw_token = await user_service.create_reset_token(user.user.email)

    success = await user_service.reset_password_with_token(raw_token, "brandnewpassword99")

    assert success is True

    authed = await user_service.authenticate_user(user.user.email, "brandnewpassword99")
    assert authed is not None
    assert authed.id == user.user.id

    old_authed = await user_service.authenticate_user(user.user.email, user.password)
    assert old_authed is None


async def test_reset_password_invalid_token(db_session):
    user_service = UserService(db_session)
    success = await user_service.reset_password_with_token("bogus-token", "newpassword123")

    assert success is False


async def test_reset_password_increments_token_version(db_session, create_test_user):
    user_service = UserService(db_session)
    user = await create_test_user()
    original_version = user.user.token_version
    raw_token = await user_service.create_reset_token(user.user.email)

    await user_service.reset_password_with_token(raw_token, "newpassword999")

    updated_user = await user_service.get_user_by_id(user.user.id)
    assert updated_user.token_version == original_version + 1


async def test_send_password_reset_email_uses_correct_template():
    with patch("src.services.email.send_email") as mock_send:
        mock_send.return_value = True

        result = await send_password_reset_email(
            to_email="user@example.com",
            reset_url="https://alloya.ru/password/reset?token=abc123",
            expires_in_minutes=30,
        )

    assert result is True
    mock_send.assert_called_once()
    call_kwargs = mock_send.call_args.kwargs
    assert call_kwargs["to"] == "user@example.com"
    assert call_kwargs["subject"] == "Сброс пароля · аллоя"
    assert "https://alloya.ru/password/reset?token=abc123" in call_kwargs["html"]
    assert "30" in call_kwargs["html"]
