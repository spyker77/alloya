from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import selectinload

from src.enums.billing import SubscriptionStatusEnum
from src.enums.common import CountryCodeEnum, WorkspaceRoleEnum
from src.enums.telephony import CallStatusEnum, PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.models.billing import Subscription
from src.models.call import Call
from src.models.phone_number import PhoneNumber
from src.models.workspace import Workspace
from src.models.workspace_membership import WorkspaceMembership
from src.services.billing import resolve_entitlement
from src.services.compliance import ActiveCallsPreventDeletion
from src.services.workspace import (
    CannotModifySelf,
    LastOwnerError,
    MembershipNotFound,
    RoleAssignmentForbidden,
    WorkspaceService,
)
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
    assert any(u.user.id == test_user.user.id for u in users)


async def test_update_user_role(test_user, member_in_workspace, db_session):
    workspace_service = WorkspaceService(db_session)
    # Create a second user in the same workspace.
    other_user = await member_in_workspace(test_user.workspace_id, WorkspaceRoleEnum.MEMBER)

    updated = await workspace_service.update_user_role(
        test_user.workspace_id,
        other_user.user.id,
        WorkspaceRoleEnum.ADMIN,
    )

    assert updated is not None
    assert updated.role == WorkspaceRoleEnum.ADMIN


async def test_update_user_role_not_found(db_session, test_user):
    workspace_service = WorkspaceService(db_session)
    result = await workspace_service.update_user_role(test_user.workspace_id, uuid4(), WorkspaceRoleEnum.ADMIN)
    assert result is None


async def test_update_user_role_wrong_workspace(db_session, test_user, create_test_user):
    workspace_service = WorkspaceService(db_session)
    other_user = await create_test_user()
    result = await workspace_service.update_user_role(
        test_user.workspace_id,
        other_user.user.id,
        WorkspaceRoleEnum.ADMIN,
    )
    assert result is None


async def test_remove_user_from_workspace(test_user, member_in_workspace, db_session):
    workspace_service = WorkspaceService(db_session)
    # Create a second user in the same workspace.
    other_user = await member_in_workspace(test_user.workspace_id, WorkspaceRoleEnum.MEMBER)

    success = await workspace_service.remove_user_from_workspace(test_user.workspace_id, other_user.user.id)

    assert success is True
    remaining = (
        await db_session.execute(select(WorkspaceMembership).where(WorkspaceMembership.user_id == other_user.user.id))
    ).scalar_one_or_none()
    assert remaining is None


async def test_remove_user_from_workspace_not_found(db_session, test_user):
    workspace_service = WorkspaceService(db_session)
    success = await workspace_service.remove_user_from_workspace(test_user.workspace_id, uuid4())
    assert success is False


async def test_change_member_role_promotes(test_user, member_in_workspace, db_session):
    svc = WorkspaceService(db_session)
    other = await member_in_workspace(test_user.workspace_id, WorkspaceRoleEnum.MEMBER)
    member = await svc.change_member_role(
        test_user.workspace_id,
        test_user.user.id,
        WorkspaceRoleEnum.OWNER,
        other.user.id,
        WorkspaceRoleEnum.ADMIN,
    )
    assert member.role == WorkspaceRoleEnum.ADMIN


async def test_change_member_role_self_forbidden(test_user, db_session):
    svc = WorkspaceService(db_session)
    with pytest.raises(CannotModifySelf):
        await svc.change_member_role(
            test_user.workspace_id,
            test_user.user.id,
            WorkspaceRoleEnum.OWNER,
            test_user.user.id,
            WorkspaceRoleEnum.MEMBER,
        )


async def test_change_member_role_cannot_grant_owner(test_user, member_in_workspace, db_session):
    svc = WorkspaceService(db_session)
    other = await member_in_workspace(test_user.workspace_id, WorkspaceRoleEnum.MEMBER)
    with pytest.raises(RoleAssignmentForbidden):
        await svc.change_member_role(
            test_user.workspace_id, test_user.user.id, WorkspaceRoleEnum.OWNER, other.user.id, WorkspaceRoleEnum.OWNER
        )


async def test_change_member_role_not_found(test_user, db_session):
    svc = WorkspaceService(db_session)
    with pytest.raises(MembershipNotFound):
        await svc.change_member_role(
            test_user.workspace_id,
            test_user.user.id,
            WorkspaceRoleEnum.OWNER,
            uuid4(),
            WorkspaceRoleEnum.ADMIN,
        )


async def test_change_member_role_last_owner_floor(test_user, member_in_workspace, db_session):
    svc = WorkspaceService(db_session)
    actor = await member_in_workspace(test_user.workspace_id, WorkspaceRoleEnum.ADMIN)
    with pytest.raises(LastOwnerError):
        await svc.change_member_role(
            test_user.workspace_id,
            actor.user.id,
            WorkspaceRoleEnum.OWNER,
            test_user.user.id,
            WorkspaceRoleEnum.ADMIN,
        )


async def test_remove_member_ok(test_user, member_in_workspace, db_session):
    svc = WorkspaceService(db_session)
    other = await member_in_workspace(test_user.workspace_id, WorkspaceRoleEnum.MEMBER)
    await svc.remove_member(test_user.workspace_id, test_user.user.id, other.user.id)
    assert await svc.get_membership(other.user.id, test_user.workspace_id) is None


async def test_remove_member_self_forbidden(test_user, db_session):
    svc = WorkspaceService(db_session)
    with pytest.raises(CannotModifySelf):
        await svc.remove_member(test_user.workspace_id, test_user.user.id, test_user.user.id)


async def test_remove_member_last_owner(test_user, member_in_workspace, db_session):
    svc = WorkspaceService(db_session)
    actor = await member_in_workspace(test_user.workspace_id, WorkspaceRoleEnum.ADMIN)
    with pytest.raises(LastOwnerError):
        await svc.remove_member(test_user.workspace_id, actor.user.id, test_user.user.id)


async def test_leave_workspace_ok(test_user, member_in_workspace, db_session):
    svc = WorkspaceService(db_session)
    member = await member_in_workspace(test_user.workspace_id, WorkspaceRoleEnum.MEMBER)
    await svc.leave_workspace(test_user.workspace_id, member.user.id)
    assert await svc.get_membership(member.user.id, test_user.workspace_id) is None


async def test_leave_workspace_sole_owner_forbidden(test_user, db_session):
    svc = WorkspaceService(db_session)
    with pytest.raises(LastOwnerError):
        await svc.leave_workspace(test_user.workspace_id, test_user.user.id)


async def test_count_owners(db_session, test_user):
    workspace_service = WorkspaceService(db_session)
    count = await workspace_service.count_owners(test_user.workspace_id)
    assert count >= 1


async def test_create_invite(db_session, test_user):
    workspace_service = WorkspaceService(db_session)
    invite = await workspace_service.create_invite(
        workspace_id=test_user.workspace_id,
        created_by_id=test_user.user.id,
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
        created_by_id=test_user.user.id,
        role=WorkspaceRoleEnum.ADMIN,
    )

    assert invite.role == WorkspaceRoleEnum.ADMIN


async def test_get_invite_by_code(db_session, test_user):
    workspace_service = WorkspaceService(db_session)
    invite = await workspace_service.create_invite(workspace_id=test_user.workspace_id, created_by_id=test_user.user.id)
    found = await workspace_service.get_invite_by_code(invite.code)

    assert found is not None
    assert found.id == invite.id


async def test_list_invites(db_session, test_user):
    workspace_service = WorkspaceService(db_session)
    for _ in range(3):
        await workspace_service.create_invite(
            workspace_id=test_user.workspace_id,
            created_by_id=test_user.user.id,
        )

    invites = await workspace_service.list_invites(test_user.workspace_id)

    assert len(invites) >= 3


async def test_accept_invite(db_session, create_test_user):
    workspace_service = WorkspaceService(db_session)
    owner = await create_test_user()
    new_user = await create_test_user()

    # Remove new_user from their default workspace to simulate a user without a workspace.
    await db_session.execute(delete(WorkspaceMembership).where(WorkspaceMembership.user_id == new_user.user.id))
    await db_session.commit()

    invite = await workspace_service.create_invite(
        workspace_id=owner.workspace_id,
        created_by_id=owner.user.id,
        role=WorkspaceRoleEnum.MEMBER,
    )

    workspace = await workspace_service.accept_invite(invite.code, new_user.user)

    assert workspace is not None
    assert workspace.id == owner.workspace_id
    membership = (
        await db_session.execute(select(WorkspaceMembership).where(WorkspaceMembership.user_id == new_user.user.id))
    ).scalar_one()
    assert membership.workspace_id == owner.workspace_id
    assert membership.role == WorkspaceRoleEnum.MEMBER


async def test_accept_invite_increments_uses(db_session, create_test_user):
    workspace_service = WorkspaceService(db_session)
    owner = await create_test_user()
    new_user = await create_test_user()
    await db_session.execute(delete(WorkspaceMembership).where(WorkspaceMembership.user_id == new_user.user.id))
    await db_session.commit()

    invite = await workspace_service.create_invite(
        workspace_id=owner.workspace_id,
        created_by_id=owner.user.id,
    )

    await workspace_service.accept_invite(invite.code, new_user.user)
    updated_invite = await workspace_service.get_invite_by_code(invite.code)

    assert updated_invite.uses == 1


async def test_accept_invite_expired(db_session, create_test_user):
    workspace_service = WorkspaceService(db_session)
    owner = await create_test_user()
    new_user = await create_test_user()
    await db_session.execute(delete(WorkspaceMembership).where(WorkspaceMembership.user_id == new_user.user.id))
    await db_session.commit()

    invite = await workspace_service.create_invite(workspace_id=owner.workspace_id, created_by_id=owner.user.id)

    # Manually expire the invite.
    invite.expires_at = utcnow() - timedelta(days=1)
    await db_session.commit()

    result = await workspace_service.accept_invite(invite.code, new_user.user)

    assert result is None


async def test_accept_invite_max_uses_reached(db_session, create_test_user):
    workspace_service = WorkspaceService(db_session)
    owner = await create_test_user()
    new_user = await create_test_user()
    await db_session.execute(delete(WorkspaceMembership).where(WorkspaceMembership.user_id == new_user.user.id))
    await db_session.commit()

    invite = await workspace_service.create_invite(
        workspace_id=owner.workspace_id,
        created_by_id=owner.user.id,
        max_uses=1,
    )

    # Manually set uses to max.
    invite.uses = 1
    await db_session.commit()

    result = await workspace_service.accept_invite(invite.code, new_user.user)

    assert result is None


async def test_accept_invite_user_already_in_target_workspace(db_session, create_test_user):
    # A retry is idempotent and selects the same workspace without consuming a use.
    workspace_service = WorkspaceService(db_session)
    owner = await create_test_user()

    invite = await workspace_service.create_invite(
        workspace_id=owner.workspace_id,
        created_by_id=owner.user.id,
    )

    result = await workspace_service.accept_invite(invite.code, owner.user)

    assert result is not None
    assert result.id == owner.workspace_id
    assert invite.uses == 0


async def test_accept_invite_to_additional_workspace(db_session, create_test_user):
    # User already in their own workspace can join an additional workspace via invite.
    workspace_service = WorkspaceService(db_session)
    owner = await create_test_user()
    joiner = await create_test_user()  # Has their own auto-created workspace.

    invite = await workspace_service.create_invite(
        workspace_id=owner.workspace_id,
        created_by_id=owner.user.id,
        role=WorkspaceRoleEnum.MEMBER,
    )

    workspace = await workspace_service.accept_invite(invite.code, joiner.user)

    assert workspace is not None
    assert workspace.id == owner.workspace_id
    # Joiner now has memberships in BOTH workspaces.
    memberships = await workspace_service.list_user_memberships(joiner.user.id)
    assert {m.workspace_id for m in memberships} == {joiner.workspace_id, owner.workspace_id}


async def test_accept_invite_not_found(db_session, create_test_user):
    workspace_service = WorkspaceService(db_session)
    new_user = await create_test_user()
    await db_session.execute(delete(WorkspaceMembership).where(WorkspaceMembership.user_id == new_user.user.id))
    await db_session.commit()

    result = await workspace_service.accept_invite("invalid_code", new_user.user)

    assert result is None


async def test_delete_invite(db_session, test_user):
    workspace_service = WorkspaceService(db_session)
    invite = await workspace_service.create_invite(workspace_id=test_user.workspace_id, created_by_id=test_user.user.id)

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

    invite = await workspace_service.create_invite(workspace_id=owner.workspace_id, created_by_id=owner.user.id)

    success = await workspace_service.delete_invite(other_owner.workspace_id, invite.id)

    assert success is False


async def test_transfer_ownership(create_test_user, db_session, member_in_workspace):
    workspace_service = WorkspaceService(db_session)
    owner = await create_test_user()
    member = await member_in_workspace(owner.workspace_id, WorkspaceRoleEnum.MEMBER)

    new_owner = await workspace_service.transfer_ownership(owner.workspace_id, owner.user.id, member.user.id)

    assert new_owner is not None
    assert new_owner.role == WorkspaceRoleEnum.OWNER

    # Original owner should be demoted to ADMIN.
    owner_membership = (
        await db_session.execute(
            select(WorkspaceMembership).where(
                WorkspaceMembership.user_id == owner.user.id,
                WorkspaceMembership.workspace_id == owner.workspace_id,
            )
        )
    ).scalar_one()
    assert owner_membership.role == WorkspaceRoleEnum.ADMIN


async def test_transfer_ownership_to_admin(create_test_user, db_session, member_in_workspace):
    workspace_service = WorkspaceService(db_session)
    owner = await create_test_user()
    admin = await member_in_workspace(owner.workspace_id, WorkspaceRoleEnum.ADMIN)

    new_owner = await workspace_service.transfer_ownership(owner.workspace_id, owner.user.id, admin.user.id)

    assert new_owner is not None
    assert new_owner.role == WorkspaceRoleEnum.OWNER


async def test_transfer_ownership_target_not_in_workspace(db_session, create_test_user):
    workspace_service = WorkspaceService(db_session)
    owner = await create_test_user()
    outsider = await create_test_user()  # Different workspace.

    result = await workspace_service.transfer_ownership(owner.workspace_id, owner.user.id, outsider.user.id)

    assert result is None


async def test_transfer_ownership_source_not_owner(create_test_user, db_session, member_in_workspace):
    workspace_service = WorkspaceService(db_session)
    owner = await create_test_user()
    admin = await member_in_workspace(owner.workspace_id, WorkspaceRoleEnum.ADMIN)
    member = await member_in_workspace(owner.workspace_id, WorkspaceRoleEnum.MEMBER)

    # Admin tries to transfer — should fail (only owners can).
    result = await workspace_service.transfer_ownership(owner.workspace_id, admin.user.id, member.user.id)

    assert result is None


async def test_transfer_ownership_nonexistent_user(db_session, create_test_user):
    workspace_service = WorkspaceService(db_session)
    owner = await create_test_user()

    result = await workspace_service.transfer_ownership(owner.workspace_id, owner.user.id, uuid4())

    assert result is None


async def test_count_workspace_members(create_test_user, db_session, member_in_workspace):
    workspace_service = WorkspaceService(db_session)
    owner = await create_test_user()
    for _ in range(3):
        await member_in_workspace(owner.workspace_id, WorkspaceRoleEnum.MEMBER)
    await db_session.commit()

    count = await workspace_service.count_workspace_members(owner.workspace_id)

    assert count == 4  # 1 owner + 3 members


async def test_delete_workspace(create_test_user, db_session):
    workspace_service = WorkspaceService(db_session)
    owner = await create_test_user()
    workspace_id = owner.workspace_id

    # Detach user first so FK constraint doesn't block workspace deletion.
    await db_session.execute(delete(WorkspaceMembership).where(WorkspaceMembership.user_id == owner.user.id))
    await db_session.commit()

    success = await workspace_service.delete_workspace(workspace_id)

    assert success is True

    ws = await db_session.execute(select(Workspace).where(Workspace.id == workspace_id))
    assert ws.scalar_one_or_none() is None


async def test_delete_workspace_refuses_active_calls(create_test_user, create_call, db_session):
    workspace_service = WorkspaceService(db_session)
    owner = await create_test_user()
    workspace_id = owner.workspace_id
    call = await create_call(owner=owner, status=CallStatusEnum.PROCESSING)
    call_id = call.id
    await db_session.execute(delete(WorkspaceMembership).where(WorkspaceMembership.user_id == owner.user.id))
    await db_session.commit()

    with pytest.raises(ActiveCallsPreventDeletion):
        await workspace_service.delete_workspace(workspace_id)

    assert await db_session.get(Workspace, workspace_id) is not None
    assert await db_session.get(Call, call_id) is not None


async def test_delete_workspace_pools_rented_phones_before_cascade(
    db_session,
    create_test_user,
    create_phone_number,
):
    workspace_service = WorkspaceService(db_session)
    owner = await create_test_user()
    workspace_id = owner.workspace_id
    rented = await create_phone_number(
        owner=owner,
        phone_number="+74950000700",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        sip_provider_resource_id="74950000700",
        country_code="RU",
    )
    forwarding = await create_phone_number(
        owner=owner,
        phone_number="+74950000701",
        source=PhoneNumberSourceEnum.BYOC_FORWARDING,
        sip_provider_resource_id="74950000701",
        country_code="RU",
        marketed_number="+74951234701",
    )
    rented_id = rented.id
    forwarding_id = forwarding.id
    await db_session.execute(delete(WorkspaceMembership).where(WorkspaceMembership.user_id == owner.user.id))
    await db_session.commit()

    success = await workspace_service.delete_workspace(workspace_id)

    assert success is True
    # The rented DID is pooled; the forwarding receiver tombstones — neither touches the provider.
    pooled_row = (await db_session.execute(select(PhoneNumber).where(PhoneNumber.id == rented_id))).scalar_one_or_none()
    assert pooled_row is not None  # survived the workspace cascade
    assert pooled_row.status == PhoneNumberStatusEnum.POOLED
    assert pooled_row.workspace_id is None
    fwd_row = (
        await db_session.execute(select(PhoneNumber).where(PhoneNumber.id == forwarding_id))
    ).scalar_one_or_none()
    assert fwd_row is None  # RELEASED tombstone was cascaded away with the workspace


async def test_a_second_workspace_by_the_same_person_starts_with_the_trial_already_spent(db_session, create_test_user):
    owner = await create_test_user()
    service = WorkspaceService(db_session)
    first = await _subscription_of(db_session, owner.workspace_id)
    await db_session.execute(delete(WorkspaceMembership).where(WorkspaceMembership.user_id == owner.user.id))
    await db_session.commit()

    second_workspace = await service.create_owned_workspace(owner.user, "Вторая компания", CountryCodeEnum.RU)
    second = await _subscription_of(db_session, second_workspace.id)
    entitlement = await resolve_entitlement(second)

    assert first.trial_granted is True
    assert second.status == SubscriptionStatusEnum.TRIALING
    assert second.trial_granted is False
    assert second.cycle_bundle_seconds_used == 0
    assert entitlement.admits is False
    assert entitlement.blocked_i18n_key == "billing_blocked_trial_unavailable"


async def test_the_journal_remembers_who_already_created_a_workspace(db_session, create_test_user):
    owner = await create_test_user()
    stranger_id = uuid4()
    service = WorkspaceService(db_session)

    assert await service.has_created_a_workspace_before(owner.user.id) is True
    assert await service.has_created_a_workspace_before(stranger_id) is False


async def _subscription_of(db_session, workspace_id):
    return (
        await db_session.execute(
            select(Subscription)
            .options(selectinload(Subscription.plan))
            .where(Subscription.workspace_id == workspace_id)
        )
    ).scalar_one()
