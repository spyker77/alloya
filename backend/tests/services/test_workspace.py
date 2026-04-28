from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from src.enums.common import WorkspaceRoleEnum
from src.models.workspace import Workspace
from src.services.workspace import WorkspaceService
from src.utils.time_utils import utcnow


async def test_get_workspace_by_id(db_session, test_user):
    workspace_service = WorkspaceService(db_session)
    workspace = await workspace_service.get_workspace_by_id(test_user.workspace_id)

    assert workspace is not None
    assert workspace.id == test_user.workspace_id


@pytest.mark.parametrize(
    "method, args, expected",
    [
        ("get_workspace_by_id", lambda: (uuid4(),), None),
        ("update_workspace", lambda: (uuid4(), "New Name"), None),
        ("delete_workspace", lambda: (uuid4(),), False),
        ("get_invite_by_code", lambda: ("nonexistent_code",), None),
    ],
    ids=["get-workspace", "update-workspace", "delete-workspace", "get-invite-by-code"],
)
async def test_not_found(db_session, method, args, expected):
    workspace_service = WorkspaceService(db_session)
    result = await getattr(workspace_service, method)(*args())
    assert result is expected


async def test_update_workspace(db_session, test_user):
    workspace_service = WorkspaceService(db_session)
    new_name = "Updated Workspace Name"
    workspace = await workspace_service.update_workspace(test_user.workspace_id, new_name)

    assert workspace is not None
    assert workspace.name == new_name


async def test_list_workspace_users(db_session, test_user):
    workspace_service = WorkspaceService(db_session)
    users = await workspace_service.list_workspace_users(test_user.workspace_id)

    assert len(users) >= 1
    assert any(u.id == test_user.id for u in users)


async def test_update_user_role(test_user, create_test_user, db_session):
    workspace_service = WorkspaceService(db_session)
    # Create a second user in the same workspace.
    other_user = await create_test_user()
    other_user.workspace_id = test_user.workspace_id
    other_user.workspace_role = WorkspaceRoleEnum.MEMBER
    await db_session.commit()

    updated = await workspace_service.update_user_role(test_user.workspace_id, other_user.id, WorkspaceRoleEnum.ADMIN)

    assert updated is not None
    assert updated.workspace_role == WorkspaceRoleEnum.ADMIN


async def test_update_user_role_not_found(db_session, test_user):
    workspace_service = WorkspaceService(db_session)
    result = await workspace_service.update_user_role(test_user.workspace_id, uuid4(), WorkspaceRoleEnum.ADMIN)
    assert result is None


async def test_update_user_role_wrong_workspace(db_session, test_user, create_test_user):
    workspace_service = WorkspaceService(db_session)
    other_user = await create_test_user()
    result = await workspace_service.update_user_role(test_user.workspace_id, other_user.id, WorkspaceRoleEnum.ADMIN)
    assert result is None


async def test_remove_user_from_workspace(test_user, create_test_user, db_session):
    workspace_service = WorkspaceService(db_session)
    # Create a second user in the same workspace.
    other_user = await create_test_user()
    other_user.workspace_id = test_user.workspace_id
    other_user.workspace_role = WorkspaceRoleEnum.MEMBER
    await db_session.commit()

    success = await workspace_service.remove_user_from_workspace(test_user.workspace_id, other_user.id)

    assert success is True
    await db_session.refresh(other_user)
    assert other_user.workspace_id is None
    assert other_user.workspace_role == WorkspaceRoleEnum.MEMBER


async def test_remove_user_from_workspace_not_found(db_session, test_user):
    workspace_service = WorkspaceService(db_session)
    success = await workspace_service.remove_user_from_workspace(test_user.workspace_id, uuid4())
    assert success is False


async def test_count_owners(db_session, test_user):
    workspace_service = WorkspaceService(db_session)
    count = await workspace_service.count_owners(test_user.workspace_id)
    assert count >= 1


async def test_create_invite(db_session, test_user):
    workspace_service = WorkspaceService(db_session)
    invite = await workspace_service.create_invite(
        workspace_id=test_user.workspace_id,
        created_by_id=test_user.id,
        role=WorkspaceRoleEnum.MEMBER,
        expires_in_days=7,
        max_uses=10,
    )

    assert invite is not None
    assert invite.workspace_id == test_user.workspace_id
    assert invite.role == WorkspaceRoleEnum.MEMBER
    assert invite.max_uses == 10
    assert invite.uses == 0
    assert invite.expires_at is not None
    assert len(invite.code) > 0


async def test_create_invite_with_admin_role(db_session, test_user):
    workspace_service = WorkspaceService(db_session)
    invite = await workspace_service.create_invite(
        workspace_id=test_user.workspace_id,
        created_by_id=test_user.id,
        role=WorkspaceRoleEnum.ADMIN,
    )

    assert invite.role == WorkspaceRoleEnum.ADMIN


async def test_get_invite_by_code(db_session, test_user):
    workspace_service = WorkspaceService(db_session)
    invite = await workspace_service.create_invite(workspace_id=test_user.workspace_id, created_by_id=test_user.id)
    found = await workspace_service.get_invite_by_code(invite.code)

    assert found is not None
    assert found.id == invite.id


async def test_list_invites(db_session, test_user):
    workspace_service = WorkspaceService(db_session)
    for _ in range(3):
        await workspace_service.create_invite(
            workspace_id=test_user.workspace_id,
            created_by_id=test_user.id,
        )

    invites = await workspace_service.list_invites(test_user.workspace_id)

    assert len(invites) >= 3


async def test_accept_invite(db_session, create_test_user):
    workspace_service = WorkspaceService(db_session)
    owner = await create_test_user()
    new_user = await create_test_user()

    # Remove new_user from their default workspace to simulate a user without a workspace.
    new_user.workspace_id = None
    new_user.workspace_role = WorkspaceRoleEnum.MEMBER

    invite = await workspace_service.create_invite(
        workspace_id=owner.workspace_id,
        created_by_id=owner.id,
        role=WorkspaceRoleEnum.MEMBER,
    )

    workspace = await workspace_service.accept_invite(invite.code, new_user)

    assert workspace is not None
    assert workspace.id == owner.workspace_id
    assert new_user.workspace_id == owner.workspace_id
    assert new_user.workspace_role == WorkspaceRoleEnum.MEMBER


async def test_accept_invite_increments_uses(db_session, create_test_user):
    workspace_service = WorkspaceService(db_session)
    owner = await create_test_user()
    new_user = await create_test_user()
    new_user.workspace_id = None

    invite = await workspace_service.create_invite(
        workspace_id=owner.workspace_id,
        created_by_id=owner.id,
    )

    await workspace_service.accept_invite(invite.code, new_user)
    updated_invite = await workspace_service.get_invite_by_code(invite.code)

    assert updated_invite.uses == 1


async def test_accept_invite_expired(db_session, create_test_user):
    workspace_service = WorkspaceService(db_session)
    owner = await create_test_user()
    new_user = await create_test_user()
    new_user.workspace_id = None

    invite = await workspace_service.create_invite(workspace_id=owner.workspace_id, created_by_id=owner.id)

    # Manually expire the invite.
    invite.expires_at = utcnow() - timedelta(days=1)
    await db_session.commit()

    result = await workspace_service.accept_invite(invite.code, new_user)

    assert result is None


async def test_accept_invite_max_uses_reached(db_session, create_test_user):
    workspace_service = WorkspaceService(db_session)
    owner = await create_test_user()
    new_user = await create_test_user()
    new_user.workspace_id = None

    invite = await workspace_service.create_invite(
        workspace_id=owner.workspace_id,
        created_by_id=owner.id,
        max_uses=1,
    )

    # Manually set uses to max.
    invite.uses = 1
    await db_session.commit()

    result = await workspace_service.accept_invite(invite.code, new_user)

    assert result is None


async def test_accept_invite_user_already_in_workspace(db_session, create_test_user):
    workspace_service = WorkspaceService(db_session)
    owner = await create_test_user()
    user_with_workspace = await create_test_user()  # Already has a workspace.

    invite = await workspace_service.create_invite(
        workspace_id=owner.workspace_id,
        created_by_id=owner.id,
    )

    result = await workspace_service.accept_invite(invite.code, user_with_workspace)

    assert result is None


async def test_accept_invite_not_found(db_session, create_test_user):
    workspace_service = WorkspaceService(db_session)
    new_user = await create_test_user()
    new_user.workspace_id = None

    result = await workspace_service.accept_invite("invalid_code", new_user)

    assert result is None


async def test_delete_invite(db_session, test_user):
    workspace_service = WorkspaceService(db_session)
    invite = await workspace_service.create_invite(workspace_id=test_user.workspace_id, created_by_id=test_user.id)

    success = await workspace_service.delete_invite(test_user.workspace_id, invite.id)

    assert success is True

    found = await workspace_service.get_invite_by_code(invite.code)
    assert found is None


async def test_delete_invite_not_found(db_session, test_user):
    workspace_service = WorkspaceService(db_session)
    success = await workspace_service.delete_invite(test_user.workspace_id, uuid4())

    assert success is False


async def test_delete_invite_wrong_workspace(db_session, create_test_user):
    workspace_service = WorkspaceService(db_session)
    owner = await create_test_user()
    other_owner = await create_test_user()

    invite = await workspace_service.create_invite(workspace_id=owner.workspace_id, created_by_id=owner.id)

    success = await workspace_service.delete_invite(other_owner.workspace_id, invite.id)

    assert success is False


async def test_transfer_ownership(create_test_user, db_session):
    workspace_service = WorkspaceService(db_session)
    owner = await create_test_user()
    member = await create_test_user()
    member.workspace_id = owner.workspace_id
    member.workspace_role = WorkspaceRoleEnum.MEMBER
    await db_session.commit()

    new_owner = await workspace_service.transfer_ownership(owner.workspace_id, owner.id, member.id)

    assert new_owner is not None
    assert new_owner.workspace_role == WorkspaceRoleEnum.OWNER

    # Original owner should be demoted to ADMIN.
    await db_session.refresh(owner)
    assert owner.workspace_role == WorkspaceRoleEnum.ADMIN


async def test_transfer_ownership_to_admin(create_test_user, db_session):
    workspace_service = WorkspaceService(db_session)
    owner = await create_test_user()
    admin = await create_test_user()
    admin.workspace_id = owner.workspace_id
    admin.workspace_role = WorkspaceRoleEnum.ADMIN
    await db_session.commit()

    new_owner = await workspace_service.transfer_ownership(owner.workspace_id, owner.id, admin.id)

    assert new_owner is not None
    assert new_owner.workspace_role == WorkspaceRoleEnum.OWNER


async def test_transfer_ownership_target_not_in_workspace(db_session, create_test_user):
    workspace_service = WorkspaceService(db_session)
    owner = await create_test_user()
    outsider = await create_test_user()  # Different workspace.

    result = await workspace_service.transfer_ownership(owner.workspace_id, owner.id, outsider.id)

    assert result is None


async def test_transfer_ownership_source_not_owner(create_test_user, db_session):
    workspace_service = WorkspaceService(db_session)
    owner = await create_test_user()
    admin = await create_test_user()
    admin.workspace_id = owner.workspace_id
    admin.workspace_role = WorkspaceRoleEnum.ADMIN
    await db_session.commit()

    member = await create_test_user()
    member.workspace_id = owner.workspace_id
    member.workspace_role = WorkspaceRoleEnum.MEMBER
    await db_session.commit()

    # Admin tries to transfer — should fail (only owners can).
    result = await workspace_service.transfer_ownership(owner.workspace_id, admin.id, member.id)

    assert result is None


async def test_transfer_ownership_nonexistent_user(db_session, create_test_user):
    workspace_service = WorkspaceService(db_session)
    owner = await create_test_user()

    result = await workspace_service.transfer_ownership(owner.workspace_id, owner.id, uuid4())

    assert result is None


async def test_count_workspace_members(create_test_user, db_session):
    workspace_service = WorkspaceService(db_session)
    owner = await create_test_user()
    for _ in range(3):
        member = await create_test_user()
        member.workspace_id = owner.workspace_id
        member.workspace_role = WorkspaceRoleEnum.MEMBER
    await db_session.commit()

    count = await workspace_service.count_workspace_members(owner.workspace_id)

    assert count == 4  # 1 owner + 3 members


async def test_delete_workspace(create_test_user, db_session):
    workspace_service = WorkspaceService(db_session)
    owner = await create_test_user()
    workspace_id = owner.workspace_id

    # Detach user first so FK constraint doesn't block workspace deletion.
    owner.workspace_id = None
    await db_session.commit()

    success = await workspace_service.delete_workspace(workspace_id)

    assert success is True

    ws = await db_session.execute(select(Workspace).where(Workspace.id == workspace_id))
    assert ws.scalar_one_or_none() is None
