import logging
import re
import secrets
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

from fastapi import Depends
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.billing import TRIAL_PLAN_SLUG, BillingIntervalEnum, LegalEntityProfileStatusEnum, SubscriptionStatusEnum
from src.enums.common import CountryCodeEnum, CurrencyEnum, WorkspaceRoleEnum
from src.enums.identity import WorkspaceMembershipEventTypeEnum
from src.infrastructure.db import get_db, lock_rows
from src.models.billing import BillingPlan, LegalEntityProfile, Subscription
from src.models.user import User
from src.models.workspace import Workspace, WorkspaceInvite
from src.models.workspace_membership import WorkspaceMembership
from src.models.workspace_membership_event import WorkspaceMembershipEvent
from src.services.compliance import (
    collect_workspace_file_ids,
    collect_workspace_storage_keys,
    collect_workspace_vector_store_ids,
    lock_workspaces_for_deletion,
    purge_workspace_external_data,
)
from src.services.financial_retention import stage_financial_archive
from src.services.phone_number import PhoneNumberService
from src.utils.legal_forms import LEGAL_FORM_COUNTRY, derive_tax_id_kind
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


class MembershipError(Exception):
    pass


class CannotModifySelf(MembershipError):
    pass


class RoleAssignmentForbidden(MembershipError):
    pass


class LastOwnerError(MembershipError):
    pass


class MembershipNotFound(MembershipError):
    pass


class AlreadyHasWorkspace(MembershipError):
    pass


class WorkspaceNotFound(Exception):
    pass


class LegalFormCountryMismatch(Exception):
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

    @staticmethod
    def generate_workspace_slug(email: str) -> str:
        base = email.split("@")[0]
        slug = re.sub(r"[^a-z0-9]+", "-", base.lower()).strip("-") or "workspace"
        return f"{slug}-{secrets.token_hex(4)}"

    def _record_membership_event(
        self,
        event_type: WorkspaceMembershipEventTypeEnum,
        workspace_id: UUID,
        subject_user_id: UUID,
        actor_user_id: UUID | None,
        role: WorkspaceRoleEnum | None,
        previous_role: WorkspaceRoleEnum | None,
        invite_id: UUID | None,
        details: dict | None,
    ) -> None:
        self.db.add(
            WorkspaceMembershipEvent(
                event_type=event_type,
                workspace_id=workspace_id,
                subject_user_id=subject_user_id,
                actor_user_id=actor_user_id,
                invite_id=invite_id,
                previous_role=previous_role,
                role=role,
                details=details,
            )
        )

    async def has_created_a_workspace_before(self, user_id: UUID) -> bool:
        result = await self.db.execute(
            select(WorkspaceMembershipEvent.id)
            .where(
                WorkspaceMembershipEvent.event_type == WorkspaceMembershipEventTypeEnum.WORKSPACE_CREATED,
                WorkspaceMembershipEvent.actor_user_id == user_id,
            )
            .limit(1)
        )
        return result.scalar_one_or_none() is not None

    async def _provision_trial_subscription(self, workspace_id: UUID, trial_minutes_available: bool) -> None:
        result = await self.db.execute(
            select(BillingPlan).where(
                BillingPlan.slug == TRIAL_PLAN_SLUG,
                BillingPlan.is_current,
            )
        )
        trial_plan = result.scalar_one_or_none()
        if trial_plan is None:
            raise RuntimeError(f"Trial plan with slug {TRIAL_PLAN_SLUG!r} not found.")
        now = utcnow()
        self.db.add(
            Subscription(
                workspace_id=workspace_id,
                plan_id=trial_plan.id,
                status=SubscriptionStatusEnum.TRIALING,
                billing_anchor_day=now.day,
                billing_interval=BillingIntervalEnum.MONTHLY,
                current_period_start=now,
                usage_cycle_start=now,
                trial_granted=trial_minutes_available,
            )
        )

    async def stage_owned_workspace(
        self,
        user: User,
        name: str,
        country_code: CountryCodeEnum,
        partner_id: UUID | None,
        attribution: dict | None,
    ) -> Workspace:
        await lock_rows(self.db, select(User).where(User.id == user.id), of=User)
        if await self.list_user_memberships(user.id):
            raise AlreadyHasWorkspace()
        trial_minutes_available = not await self.has_created_a_workspace_before(user.id)

        billing_currency = {
            CountryCodeEnum.RU: CurrencyEnum.RUB,
            CountryCodeEnum.BY: CurrencyEnum.BYN,
            CountryCodeEnum.KZ: CurrencyEnum.KZT,
        }[country_code]
        workspace = Workspace(
            name=name,
            slug=self.generate_workspace_slug(user.email),
            country_code=country_code,
            billing_currency=billing_currency,
            partner_id=partner_id,
            attribution=attribution,
        )
        self.db.add(workspace)
        await self.db.flush()
        await self._add_membership(workspace.id, user.id, WorkspaceRoleEnum.OWNER)
        await self._provision_trial_subscription(workspace.id, trial_minutes_available)
        self._record_membership_event(
            WorkspaceMembershipEventTypeEnum.WORKSPACE_CREATED,
            workspace.id,
            user.id,
            user.id,
            WorkspaceRoleEnum.OWNER,
            previous_role=None,
            invite_id=None,
            details=None,
        )
        await self.db.flush()
        return workspace

    async def create_owned_workspace(
        self,
        user: User,
        name: str,
        country_code: CountryCodeEnum,
    ) -> Workspace:
        workspace = await self.stage_owned_workspace(
            user,
            name,
            country_code,
            partner_id=None,
            attribution=None,
        )
        await self.db.commit()
        return workspace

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
        try:
            workspaces = await lock_workspaces_for_deletion(self.db, [workspace_id])
            if not workspaces:
                await self.db.rollback()
                return False
            external_keys = await collect_workspace_storage_keys(self.db, workspace_id)
            vector_store_ids = await collect_workspace_vector_store_ids(self.db, workspace_id)
            yandex_file_ids = await collect_workspace_file_ids(self.db, workspace_id)
            await purge_workspace_external_data(self.db, workspace_id, external_keys, vector_store_ids, yandex_file_ids)
        except Exception:
            await self.db.rollback()
            raise
        await PhoneNumberService(self.db).release_workspace_rented_phones(workspace_id)
        await stage_financial_archive(self.db, workspaces[0], utcnow())
        await self.db.execute(delete(Workspace).where(Workspace.id == workspace_id))
        await self.db.commit()

        logger.info(f"Workspace {workspace_id} deleted")
        return True

    async def _add_membership(self, workspace_id: UUID, user_id: UUID, role: WorkspaceRoleEnum) -> WorkspaceMembership:
        membership = WorkspaceMembership(workspace_id=workspace_id, user_id=user_id, role=role, joined_at=utcnow())
        self.db.add(membership)
        await self.db.flush()
        return membership

    async def add_member(self, workspace_id: UUID, user_id: UUID, role: WorkspaceRoleEnum) -> WorkspaceMembership:
        membership = await self._add_membership(workspace_id, user_id, role)
        self._record_membership_event(
            WorkspaceMembershipEventTypeEnum.MEMBER_ADDED,
            workspace_id,
            user_id,
            None,
            role,
            previous_role=None,
            invite_id=None,
            details=None,
        )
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
        previous_role = membership.role
        membership.role = new_role
        self._record_membership_event(
            WorkspaceMembershipEventTypeEnum.ROLE_CHANGED,
            workspace_id,
            user_id,
            None,
            new_role,
            previous_role,
            invite_id=None,
            details=None,
        )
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
        self._record_membership_event(
            WorkspaceMembershipEventTypeEnum.MEMBER_REMOVED,
            workspace_id,
            user_id,
            None,
            membership.role,
            previous_role=None,
            invite_id=None,
            details=None,
        )
        await self._delete_membership_and_revoke(membership, user_id)
        await self.db.commit()
        return True

    async def _lock_owner_memberships(self, workspace_id: UUID) -> list[WorkspaceMembership]:
        result = await lock_rows(
            self.db,
            select(WorkspaceMembership).where(
                WorkspaceMembership.workspace_id == workspace_id,
                WorkspaceMembership.role == WorkspaceRoleEnum.OWNER,
            ),
        )
        return list(result.scalars().all())

    async def _delete_membership_and_revoke(self, membership: WorkspaceMembership, user_id: UUID) -> None:
        await self.db.delete(membership)
        user = (await self.db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
        if user:
            user.token_version += 1

    def stage_account_departure(self, memberships: list[WorkspaceMembership], user_id: UUID) -> None:
        for membership in memberships:
            self._record_membership_event(
                WorkspaceMembershipEventTypeEnum.ACCOUNT_DELETED,
                membership.workspace_id,
                user_id,
                user_id,
                membership.role,
                previous_role=None,
                invite_id=None,
                details=None,
            )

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
        if not actor_role.can_assign(new_role):
            raise RoleAssignmentForbidden()
        owners = await self._lock_owner_memberships(workspace_id)
        membership = await self.get_membership(target_user_id, workspace_id)
        if not membership:
            raise MembershipNotFound()
        if membership.role == WorkspaceRoleEnum.OWNER and new_role != WorkspaceRoleEnum.OWNER and len(owners) <= 1:
            raise LastOwnerError()
        previous_role = membership.role
        membership.role = new_role
        self._record_membership_event(
            WorkspaceMembershipEventTypeEnum.ROLE_CHANGED,
            workspace_id,
            target_user_id,
            actor_user_id,
            new_role,
            previous_role,
            invite_id=None,
            details=None,
        )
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
        self._record_membership_event(
            WorkspaceMembershipEventTypeEnum.MEMBER_REMOVED,
            workspace_id,
            target_user_id,
            actor_user_id,
            membership.role,
            previous_role=None,
            invite_id=None,
            details=None,
        )
        await self._delete_membership_and_revoke(membership, target_user_id)
        await self.db.commit()

    async def leave_workspace(self, workspace_id: UUID, user_id: UUID) -> None:
        owners = await self._lock_owner_memberships(workspace_id)
        membership = await self.get_membership(user_id, workspace_id)
        if not membership:
            raise MembershipNotFound()
        if membership.role == WorkspaceRoleEnum.OWNER and len(owners) <= 1:
            raise LastOwnerError()
        self._record_membership_event(
            WorkspaceMembershipEventTypeEnum.MEMBER_LEFT,
            workspace_id,
            user_id,
            user_id,
            membership.role,
            previous_role=None,
            invite_id=None,
            details=None,
        )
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

        previous_target_role = to_membership.role
        to_membership.role = WorkspaceRoleEnum.OWNER
        from_membership.role = WorkspaceRoleEnum.ADMIN
        self._record_membership_event(
            WorkspaceMembershipEventTypeEnum.OWNERSHIP_TRANSFERRED,
            workspace_id,
            to_user_id,
            from_user_id,
            WorkspaceRoleEnum.OWNER,
            previous_target_role,
            invite_id=None,
            details=None,
        )
        self._record_membership_event(
            WorkspaceMembershipEventTypeEnum.ROLE_CHANGED,
            workspace_id,
            from_user_id,
            from_user_id,
            WorkspaceRoleEnum.ADMIN,
            WorkspaceRoleEnum.OWNER,
            invite_id=None,
            details={"transferred_to_user_id": str(to_user_id)},
        )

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

        logger.info(f"Created invite {invite.id} for workspace {workspace_id}")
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

    async def stage_invite_acceptance(self, code: str, user: User) -> Workspace | None:
        await lock_rows(self.db, select(User).where(User.id == user.id), of=User)
        result = await lock_rows(
            self.db,
            select(WorkspaceInvite).where(WorkspaceInvite.code == code),
            of=WorkspaceInvite,
        )
        invite = result.scalar_one_or_none()
        if not invite:
            return None

        workspace = await self.get_workspace_by_id(invite.workspace_id)
        if workspace is None:
            return None

        if await self.get_membership(user.id, invite.workspace_id) is not None:
            return workspace

        if invite.expires_at and invite.expires_at < utcnow():
            return None

        if invite.max_uses is not None and invite.uses >= invite.max_uses:
            return None

        await self._add_membership(invite.workspace_id, user.id, invite.role)
        invite.uses += 1
        self._record_membership_event(
            WorkspaceMembershipEventTypeEnum.INVITE_ACCEPTED,
            invite.workspace_id,
            user.id,
            user.id,
            invite.role,
            previous_role=None,
            invite_id=invite.id,
            details=None,
        )
        await self.db.flush()
        return workspace

    async def accept_invite(self, code: str, user: User) -> Workspace | None:
        workspace = await self.stage_invite_acceptance(code, user)
        if workspace is None:
            return None
        await self.db.commit()
        logger.info(f"User {user.id} selected workspace {workspace.id} via invite")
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
            raise WorkspaceNotFound()

        data = dict(data)
        legal_form = data["legal_form"]
        if LEGAL_FORM_COUNTRY[legal_form] != workspace.country_code:
            raise LegalFormCountryMismatch()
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
