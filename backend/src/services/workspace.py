import logging
import secrets
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

from fastapi import Depends
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.billing import LegalEntityProfileStatusEnum
from src.enums.common import WorkspaceRoleEnum
from src.infrastructure.db import get_db
from src.models.billing import LegalEntityProfile
from src.models.user import User
from src.models.workspace import Workspace, WorkspaceInvite
from src.models.workspace_membership import WorkspaceMembership
from src.services.compliance import (
    collect_workspace_file_ids,
    collect_workspace_storage_keys,
    collect_workspace_vector_store_ids,
    purge_workspace_external_data,
)
from src.services.phone_number import PhoneNumberService
from src.utils.legal_forms import LEGAL_FORM_COUNTRY, derive_tax_id_kind
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


class MembershipError(Exception):
    """Base for guarded workspace-membership operations."""


class CannotModifySelf(MembershipError):
    pass


class RoleAssignmentForbidden(MembershipError):
    pass


class LastOwnerError(MembershipError):
    pass


class MembershipNotFound(MembershipError):
    pass


@dataclass(frozen=True)
class WorkspaceMemberView:
    user: User
    role: WorkspaceRoleEnum


class WorkspaceService:
    def __init__(self, db: AsyncSession):
        self.db = db

    @staticmethod
    def generate_invite_code() -> str:
        return secrets.token_urlsafe(16)

    async def get_workspace_by_id(self, workspace_id: UUID) -> Workspace | None:
        result = await self.db.execute(select(Workspace).where(Workspace.id == workspace_id))
        return result.scalar_one_or_none()

    async def update_workspace(self, workspace_id: UUID, name: str) -> Workspace | None:
        workspace = await self.get_workspace_by_id(workspace_id)
        if not workspace:
            return None

        workspace.name = name
        await self.db.commit()
        return workspace

    async def delete_workspace(self, workspace_id: UUID) -> bool:
        workspace = await self.get_workspace_by_id(workspace_id)
        if not workspace:
            return False

        await PhoneNumberService(self.db).release_workspace_rented_phones(workspace_id)
        await self.db.commit()

        external_keys = await collect_workspace_storage_keys(self.db, workspace_id)
        vector_store_ids = await collect_workspace_vector_store_ids(self.db, workspace_id)
        yandex_file_ids = await collect_workspace_file_ids(self.db, workspace_id)
        await self.db.execute(delete(Workspace).where(Workspace.id == workspace_id))
        await self.db.commit()
        await purge_workspace_external_data(workspace_id, external_keys, vector_store_ids, yandex_file_ids)

        logger.info(f"Workspace {workspace_id} deleted")
        return True

    async def add_member(self, workspace_id: UUID, user_id: UUID, role: WorkspaceRoleEnum) -> WorkspaceMembership:
        membership = WorkspaceMembership(workspace_id=workspace_id, user_id=user_id, role=role, joined_at=utcnow())
        self.db.add(membership)
        await self.db.flush()
        return membership

    async def get_membership(self, user_id: UUID, workspace_id: UUID) -> WorkspaceMembership | None:
        result = await self.db.execute(
            select(WorkspaceMembership).where(
                WorkspaceMembership.user_id == user_id,
                WorkspaceMembership.workspace_id == workspace_id,
            )
        )
        return result.scalar_one_or_none()

    async def list_user_memberships(self, user_id: UUID) -> list[WorkspaceMembership]:
        result = await self.db.execute(
            select(WorkspaceMembership)
            .where(WorkspaceMembership.user_id == user_id)
            .order_by(WorkspaceMembership.joined_at.asc())
        )
        return list(result.scalars().all())

    async def count_workspace_members(self, workspace_id: UUID) -> int:
        result = await self.db.execute(
            select(func.count())
            .select_from(WorkspaceMembership)
            .where(WorkspaceMembership.workspace_id == workspace_id)
        )
        return result.scalar() or 0

    async def count_owners(self, workspace_id: UUID) -> int:
        result = await self.db.execute(
            select(func.count())
            .select_from(WorkspaceMembership)
            .where(
                WorkspaceMembership.workspace_id == workspace_id,
                WorkspaceMembership.role == WorkspaceRoleEnum.OWNER,
            )
        )
        return result.scalar() or 0

    async def list_workspace_users(self, workspace_id: UUID) -> list[WorkspaceMemberView]:
        result = await self.db.execute(
            select(User, WorkspaceMembership.role)
            .join(WorkspaceMembership, WorkspaceMembership.user_id == User.id)
            .where(WorkspaceMembership.workspace_id == workspace_id)
            .order_by(User.created_at.asc())
        )
        return [WorkspaceMemberView(user=user, role=role) for user, role in result.all()]

    async def update_user_role(
        self,
        workspace_id: UUID,
        user_id: UUID,
        new_role: WorkspaceRoleEnum,
    ) -> WorkspaceMemberView | None:
        membership = await self.get_membership(user_id, workspace_id)
        if not membership:
            return None
        membership.role = new_role
        await self.db.commit()

        result = await self.db.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()
        if user is None:
            return None
        return WorkspaceMemberView(user=user, role=new_role)

    async def remove_user_from_workspace(self, workspace_id: UUID, user_id: UUID) -> bool:
        membership = await self.get_membership(user_id, workspace_id)
        if not membership:
            return False
        await self._delete_membership_and_revoke(membership, user_id)
        await self.db.commit()
        return True

    async def _lock_owner_memberships(self, workspace_id: UUID) -> list[WorkspaceMembership]:
        result = await self.db.execute(
            select(WorkspaceMembership)
            .where(
                WorkspaceMembership.workspace_id == workspace_id,
                WorkspaceMembership.role == WorkspaceRoleEnum.OWNER,
            )
            .with_for_update()
        )
        return list(result.scalars().all())

    async def _delete_membership_and_revoke(self, membership: WorkspaceMembership, user_id: UUID) -> None:
        await self.db.delete(membership)
        user = (await self.db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
        if user:
            user.token_version += 1

    async def change_member_role(
        self,
        workspace_id: UUID,
        actor_user_id: UUID,
        actor_role: WorkspaceRoleEnum,
        target_user_id: UUID,
        new_role: WorkspaceRoleEnum,
    ) -> WorkspaceMemberView:
        if target_user_id == actor_user_id:
            raise CannotModifySelf()
        if not actor_role.can_assign(new_role):  # never grant OWNER (use transfer) or above your own tier
            raise RoleAssignmentForbidden()
        owners = await self._lock_owner_memberships(workspace_id)
        membership = await self.get_membership(target_user_id, workspace_id)
        if not membership:
            raise MembershipNotFound()
        if membership.role == WorkspaceRoleEnum.OWNER and new_role != WorkspaceRoleEnum.OWNER and len(owners) <= 1:
            raise LastOwnerError()
        membership.role = new_role
        await self.db.commit()
        user = (await self.db.execute(select(User).where(User.id == target_user_id))).scalar_one_or_none()
        if user is None:
            raise MembershipNotFound()
        return WorkspaceMemberView(user=user, role=new_role)

    async def remove_member(
        self,
        workspace_id: UUID,
        actor_user_id: UUID,
        target_user_id: UUID,
    ) -> None:
        if target_user_id == actor_user_id:
            raise CannotModifySelf()
        owners = await self._lock_owner_memberships(workspace_id)
        membership = await self.get_membership(target_user_id, workspace_id)
        if not membership:
            raise MembershipNotFound()
        if membership.role == WorkspaceRoleEnum.OWNER and len(owners) <= 1:
            raise LastOwnerError()
        await self._delete_membership_and_revoke(membership, target_user_id)
        await self.db.commit()

    async def leave_workspace(self, workspace_id: UUID, user_id: UUID) -> None:
        owners = await self._lock_owner_memberships(workspace_id)
        membership = await self.get_membership(user_id, workspace_id)
        if not membership:
            raise MembershipNotFound()
        if membership.role == WorkspaceRoleEnum.OWNER and len(owners) <= 1:
            raise LastOwnerError()
        await self._delete_membership_and_revoke(membership, user_id)
        await self.db.commit()

    async def transfer_ownership(
        self,
        workspace_id: UUID,
        from_user_id: UUID,
        to_user_id: UUID,
    ) -> WorkspaceMemberView | None:
        from_membership = await self.get_membership(from_user_id, workspace_id)
        if not from_membership or from_membership.role != WorkspaceRoleEnum.OWNER:
            return None

        to_membership = await self.get_membership(to_user_id, workspace_id)
        if not to_membership:
            return None

        to_membership.role = WorkspaceRoleEnum.OWNER
        from_membership.role = WorkspaceRoleEnum.ADMIN

        await self.db.commit()

        logger.info(f"Ownership of workspace {workspace_id} transferred from {from_user_id} to {to_user_id}")
        result = await self.db.execute(select(User).where(User.id == to_user_id))
        new_owner = result.scalar_one_or_none()
        if new_owner is None:
            return None
        return WorkspaceMemberView(user=new_owner, role=WorkspaceRoleEnum.OWNER)

    async def create_invite(
        self,
        workspace_id: UUID,
        created_by_id: UUID,
        role: WorkspaceRoleEnum = WorkspaceRoleEnum.MEMBER,
        expires_in_days: int = 7,
        max_uses: int | None = None,
    ) -> WorkspaceInvite:
        expires_at = utcnow() + timedelta(days=expires_in_days)

        invite = WorkspaceInvite(
            workspace_id=workspace_id,
            code=self.generate_invite_code(),
            role=role,
            expires_at=expires_at,
            max_uses=max_uses,
            created_by_id=created_by_id,
        )
        self.db.add(invite)
        await self.db.commit()

        logger.info(f"Created invite {invite.code} for workspace {workspace_id}")
        return invite

    async def get_invite_by_code(self, code: str) -> WorkspaceInvite | None:
        result = await self.db.execute(select(WorkspaceInvite).where(WorkspaceInvite.code == code))
        return result.scalar_one_or_none()

    async def list_invites(self, workspace_id: UUID) -> list[WorkspaceInvite]:
        result = await self.db.execute(
            select(WorkspaceInvite)
            .where(WorkspaceInvite.workspace_id == workspace_id)
            .order_by(WorkspaceInvite.created_at.desc())
        )
        return list(result.scalars().all())

    async def accept_invite(self, code: str, user: User) -> Workspace | None:
        invite = await self.get_invite_by_code(code)
        if not invite:
            return None

        if invite.expires_at and invite.expires_at < utcnow():
            return None

        if invite.max_uses and invite.uses >= invite.max_uses:
            return None

        if await self.get_membership(user.id, invite.workspace_id) is not None:
            # User is already a member of this specific workspace — invite has no effect.
            return None

        await self.add_member(invite.workspace_id, user.id, invite.role)
        invite.uses += 1

        await self.db.commit()

        workspace = await self.get_workspace_by_id(invite.workspace_id)
        logger.info(f"User {user.id} joined workspace {invite.workspace_id} via invite")
        return workspace

    async def delete_invite(self, workspace_id: UUID, invite_id: UUID) -> bool:
        result = await self.db.execute(
            select(WorkspaceInvite).where(
                WorkspaceInvite.id == invite_id,
                WorkspaceInvite.workspace_id == workspace_id,
            )
        )
        invite = result.scalar_one_or_none()
        if not invite:
            return False

        await self.db.delete(invite)
        await self.db.commit()
        return True

    async def get_legal_entity_profile(self, workspace_id: UUID) -> LegalEntityProfile | None:
        result = await self.db.execute(
            select(LegalEntityProfile).where(LegalEntityProfile.workspace_id == workspace_id)
        )
        return result.scalar_one_or_none()

    async def upsert_legal_entity_profile(self, workspace_id: UUID, data: dict[str, Any]) -> LegalEntityProfile:
        workspace = await self.get_workspace_by_id(workspace_id)
        if workspace is None:
            raise ValueError("Рабочее пространство не найдено")

        data = dict(data)
        legal_form = data["legal_form"]
        if LEGAL_FORM_COUNTRY[legal_form] != workspace.country_code:
            raise ValueError("Организационно-правовая форма не соответствует стране рабочего пространства")
        data["tax_id_kind"] = derive_tax_id_kind(workspace.country_code, legal_form)

        profile = await self.get_legal_entity_profile(workspace_id)
        if profile is None:
            profile = LegalEntityProfile(workspace_id=workspace_id, **data)
            self.db.add(profile)
        else:
            for field, value in data.items():
                setattr(profile, field, value)

        await self.db.commit()
        await self.db.refresh(profile)
        return profile

    async def mark_invoice_requested(self, workspace_id: UUID) -> LegalEntityProfile | None:
        profile = await self.get_legal_entity_profile(workspace_id)
        if profile is None:
            return None

        if profile.status == LegalEntityProfileStatusEnum.DRAFT:
            profile.status = LegalEntityProfileStatusEnum.INVOICE_REQUESTED
        profile.invoice_requested_at = utcnow()
        await self.db.commit()
        await self.db.refresh(profile)
        return profile


async def get_workspace_service(db: AsyncSession = Depends(get_db)) -> WorkspaceService:
    return WorkspaceService(db)


async def get_workspace_owner(db: AsyncSession, workspace_id: UUID) -> User | None:
    result = await db.execute(
        select(User)
        .join(WorkspaceMembership, WorkspaceMembership.user_id == User.id)
        .where(
            WorkspaceMembership.workspace_id == workspace_id,
            WorkspaceMembership.role == WorkspaceRoleEnum.OWNER,
            User.is_active,
        )
    )
    return result.scalar_one_or_none()


async def get_workspace_owner_email(db: AsyncSession, workspace_id: UUID) -> str:
    owner = await get_workspace_owner(db, workspace_id)
    return owner.email if owner else ""
