import logging
import secrets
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
from src.utils.legal_forms import LEGAL_FORM_COUNTRY, derive_tax_id_kind
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


class WorkspaceService:
    def __init__(self, db: AsyncSession):
        self.db = db

    @staticmethod
    def generate_invite_code() -> str:
        return secrets.token_urlsafe(16)

    async def get_workspace_by_id(self, workspace_id: UUID) -> Workspace | None:
        result = await self.db.execute(select(Workspace).where(Workspace.id == workspace_id))
        return result.scalar_one_or_none()

    async def count_workspace_members(self, workspace_id: UUID) -> int:
        result = await self.db.execute(select(func.count()).select_from(User).where(User.workspace_id == workspace_id))
        return result.scalar() or 0

    async def delete_workspace(self, workspace_id: UUID) -> bool:
        workspace = await self.get_workspace_by_id(workspace_id)
        if not workspace:
            return False

        await self.db.execute(delete(Workspace).where(Workspace.id == workspace_id))
        await self.db.commit()

        logger.info(f"Workspace {workspace_id} deleted")
        return True

    async def transfer_ownership(self, workspace_id: UUID, from_user_id: UUID, to_user_id: UUID) -> User | None:
        # Source demoted to ADMIN to retain management access. Target must be in same workspace.
        from_result = await self.db.execute(
            select(User).where(User.id == from_user_id, User.workspace_id == workspace_id)
        )
        from_user = from_result.scalar_one_or_none()
        if not from_user or from_user.workspace_role != WorkspaceRoleEnum.OWNER:
            return None

        to_result = await self.db.execute(select(User).where(User.id == to_user_id, User.workspace_id == workspace_id))
        to_user = to_result.scalar_one_or_none()
        if not to_user:
            return None

        to_user.workspace_role = WorkspaceRoleEnum.OWNER
        from_user.workspace_role = WorkspaceRoleEnum.ADMIN

        await self.db.commit()

        logger.info(f"Ownership of workspace {workspace_id} transferred from {from_user_id} to {to_user_id}")
        return to_user

    async def update_workspace(self, workspace_id: UUID, name: str) -> Workspace | None:
        workspace = await self.get_workspace_by_id(workspace_id)
        if not workspace:
            return None

        workspace.name = name
        await self.db.commit()
        return workspace

    async def list_workspace_users(self, workspace_id: UUID) -> list[User]:
        result = await self.db.execute(
            select(User)
            .where(
                User.workspace_id == workspace_id,
            )
            .order_by(User.created_at.asc())
        )
        return list(result.scalars().all())

    async def update_user_role(self, workspace_id: UUID, user_id: UUID, new_role: WorkspaceRoleEnum) -> User | None:
        result = await self.db.execute(select(User).where(User.id == user_id, User.workspace_id == workspace_id))
        user = result.scalar_one_or_none()
        if not user:
            return None
        user.workspace_role = new_role
        await self.db.commit()
        return user

    async def remove_user_from_workspace(self, workspace_id: UUID, user_id: UUID) -> bool:
        result = await self.db.execute(select(User).where(User.id == user_id, User.workspace_id == workspace_id))
        user = result.scalar_one_or_none()
        if not user:
            return False

        user.workspace_id = None
        user.workspace_role = WorkspaceRoleEnum.MEMBER
        await self.db.commit()
        return True

    async def count_owners(self, workspace_id: UUID) -> int:
        result = await self.db.execute(
            select(func.count())
            .select_from(User)
            .where(
                User.workspace_id == workspace_id,
                User.workspace_role == WorkspaceRoleEnum.OWNER,
            )
        )
        return result.scalar() or 0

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

        if user.workspace_id:
            return None

        user.workspace_id = invite.workspace_id
        user.workspace_role = invite.role

        invite.uses += 1

        await self.db.commit()

        workspace = await self.get_workspace_by_id(invite.workspace_id)
        logger.info(f"User {user.id} joined workspace {invite.workspace_id} via invite")
        return workspace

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


async def get_workspace_service(db: AsyncSession = Depends(get_db)) -> WorkspaceService:
    return WorkspaceService(db)


async def get_workspace_owner(db: AsyncSession, workspace_id: UUID) -> User | None:
    result = await db.execute(
        select(User).where(
            User.workspace_id == workspace_id,
            User.workspace_role == WorkspaceRoleEnum.OWNER,
            User.is_active,
        )
    )
    return result.scalar_one_or_none()


async def get_workspace_owner_email(db: AsyncSession, workspace_id: UUID) -> str:
    owner = await get_workspace_owner(db, workspace_id)
    return owner.email if owner else ""
