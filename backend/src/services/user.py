import logging
import secrets
from dataclasses import dataclass
from uuid import UUID

from fastapi import Depends
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.enums.common import CountryCodeEnum, WorkspaceRoleEnum
from src.enums.consent import ConsentSourceEnum, ConsentTypeEnum
from src.enums.notification import NotificationChannelKindEnum, NotificationChannelStatusEnum
from src.infrastructure.db import get_db
from src.models.consent import Consent
from src.models.user import User
from src.models.user_notification_channel import UserNotificationChannel
from src.models.workspace import Workspace
from src.models.workspace_membership import WorkspaceMembership
from src.schemas.attribution import WorkspaceAttribution
from src.schemas.user import UserUpdate
from src.security.jwt import create_reset_token, create_verify_token, decode_reset_token, decode_verify_token
from src.security.password import get_password_hash, verify_password
from src.services.compliance import (
    ActiveCallsPreventDeletion,
    WorkspaceStorageKeys,
    collect_workspace_file_ids,
    collect_workspace_storage_keys,
    collect_workspace_vector_store_ids,
    lock_workspaces_for_deletion,
    purge_workspace_external_data,
)
from src.services.consent import CURRENT_CONSENT_VERSION
from src.services.partner import start_starter_bonus_window
from src.services.phone_number import PhoneNumberService
from src.services.workspace import LastOwnerError, WorkspaceService
from src.utils.db_utils import paginate
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

DUMMY_PASSWORD_HASH = get_password_hash(secrets.token_urlsafe(32))


@dataclass(frozen=True)
class AccountDeletionResult:
    workspace_deleted: bool


class InvalidWorkspaceInvite(Exception):
    pass


class UserService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_user_by_id(self, user_id: UUID) -> User | None:
        result = await self.db.execute(select(User).where(User.id == user_id))
        return result.scalar_one_or_none()

    async def get_user_by_id_with_memberships(self, user_id: UUID) -> User | None:
        result = await self.db.execute(
            select(User)
            .options(selectinload(User.memberships).selectinload(WorkspaceMembership.workspace))
            .where(User.id == user_id)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def list_notification_channels(self, user_id: UUID) -> list[UserNotificationChannel]:
        result = await self.db.execute(
            select(UserNotificationChannel)
            .where(UserNotificationChannel.user_id == user_id)
            .order_by(UserNotificationChannel.kind)
        )
        return list(result.scalars().all())

    async def get_user_by_email(self, email: str) -> User | None:
        result = await self.db.execute(select(User).where(User.email == email))
        return result.scalar_one_or_none()

    async def _resolve_referral(self, code: str) -> UUID | None:
        result = await self.db.execute(select(Workspace.id).where(Workspace.referral_code == code))
        return result.scalar_one_or_none()

    async def create_user(
        self,
        email: str,
        password: str,
        name: str | None = None,
        invite_code: str | None = None,
        marketing_consent: bool | None = None,
        referral_code: str | None = None,
        attribution: WorkspaceAttribution | None = None,
    ) -> User:
        password_hash = get_password_hash(password)

        user = User(
            email=email,
            password_hash=password_hash,
            name=name,
        )
        self.db.add(user)
        await self.db.flush()

        workspace_service = WorkspaceService(self.db)
        if invite_code:
            workspace = await workspace_service.stage_invite_acceptance(invite_code, user)
            if workspace is None:
                raise InvalidWorkspaceInvite()
            logger.info(f"User registering through invite for workspace {workspace.id}")
        else:
            partner_id = await self._resolve_referral(referral_code) if referral_code else None
            if partner_id is not None:
                await start_starter_bonus_window(self.db, partner_id)
            await workspace_service.stage_owned_workspace(
                user,
                f"Рабочее пространство {email.split('@')[0]}",
                CountryCodeEnum.RU,
                partner_id,
                attribution.model_dump(mode="json", exclude_none=True) if attribution else None,
            )

        # Auto-bind EMAIL channel; TELEGRAM/MAX bindings are opt-in via enrollment.
        self.db.add(
            UserNotificationChannel(
                user_id=user.id,
                kind=NotificationChannelKindEnum.EMAIL,
                status=NotificationChannelStatusEnum.ACTIVE,
                destination=email,
                verified_at=None,  # nothing has been verified yet; the 152-ФЗ export must not claim otherwise
            )
        )

        # None = internal/test create (skip consent); bool = registration opt-in, committed below.
        if marketing_consent is not None:
            for consent_type, granted in (
                (ConsentTypeEnum.PD_PROCESSING, True),
                (ConsentTypeEnum.MARKETING_EMAIL, marketing_consent),
            ):
                self.db.add(
                    Consent(
                        consent_type=consent_type,
                        granted=granted,
                        source=ConsentSourceEnum.REGISTRATION,
                        policy_version=CURRENT_CONSENT_VERSION,
                        user_id=user.id,
                    )
                )

        await self.db.commit()
        user = await self.get_user_by_id_with_memberships(user.id)
        assert user is not None  # just-created
        logger.info(f"User {user.id} created")
        return user

    async def authenticate_user(self, email: str, password: str) -> User | None:
        result = await self.db.execute(
            select(User)
            .options(selectinload(User.memberships).selectinload(WorkspaceMembership.workspace))
            .where(User.email == email)
            .execution_options(populate_existing=True)
        )
        user = result.scalar_one_or_none()
        if not user:
            # Run a throwaway verify to equalize timing with the user-exists path,
            # so an attacker can't distinguish registered emails by response time.
            verify_password(password, DUMMY_PASSWORD_HASH)
            return None

        if not verify_password(password, user.password_hash):
            return None

        if not user.is_active:
            return None

        user.last_login_at = utcnow()
        await self.db.commit()

        return user

    async def update_user(self, user_id: UUID, data: UserUpdate) -> User | None:
        user = await self.get_user_by_id(user_id)
        if not user:
            return None

        update_data = data.model_dump(exclude_unset=True)

        new_email = update_data.get("email")
        if new_email is not None and new_email != user.email:
            update_data["email_verified_at"] = None

        if "password" in update_data:
            update_data["password_hash"] = get_password_hash(update_data.pop("password"))

        if update_data:
            await self.db.execute(update(User).where(User.id == user_id).values(**update_data))
            await self.db.commit()

        # Always return with memberships loaded — caller serializes to UserResponse.
        user = await self.get_user_by_id_with_memberships(user_id)
        logger.info(f"User {user_id} has been updated")
        return user

    async def update_user_fields(self, user: User, **fields) -> User:
        for field, value in fields.items():
            setattr(user, field, value)

        await self.db.commit()
        return user

    async def delete_user(self, user_id: UUID) -> AccountDeletionResult | None:
        user = await self.get_user_by_id(user_id)
        if not user:
            return None

        memberships = list(
            (
                await self.db.execute(
                    select(WorkspaceMembership)
                    .where(WorkspaceMembership.user_id == user_id)
                    .order_by(WorkspaceMembership.joined_at, WorkspaceMembership.id)
                )
            )
            .scalars()
            .all()
        )

        if not memberships:
            await self.db.delete(user)
            await self.db.commit()
            logger.info(f"User {user_id} deleted (no workspace)")
            return AccountDeletionResult(workspace_deleted=False)

        workspaces_to_delete: list[UUID] = []
        for membership in memberships:
            if membership.role != WorkspaceRoleEnum.OWNER:
                continue
            owner_count = await self._count_owners(membership.workspace_id)
            member_count = await self._count_workspace_members(membership.workspace_id)
            if owner_count <= 1 and member_count > 1:
                raise LastOwnerError()
            if owner_count <= 1:
                workspaces_to_delete.append(membership.workspace_id)

        try:
            workspaces = await lock_workspaces_for_deletion(self.db, workspaces_to_delete)
        except ActiveCallsPreventDeletion:
            await self.db.rollback()
            raise

        external_cleanup: list[tuple[UUID, WorkspaceStorageKeys, list[str], list[str]]] = []
        phone_service = PhoneNumberService(self.db)
        for workspace in workspaces:
            workspace_id = workspace.id
            external_cleanup.append(
                (
                    workspace_id,
                    await collect_workspace_storage_keys(self.db, workspace_id),
                    await collect_workspace_vector_store_ids(self.db, workspace_id),
                    await collect_workspace_file_ids(self.db, workspace_id),
                )
            )

        try:
            for workspace_id, external_keys, vector_store_ids, yandex_file_ids in external_cleanup:
                await purge_workspace_external_data(workspace_id, external_keys, vector_store_ids, yandex_file_ids)
        except Exception:
            await self.db.rollback()
            raise

        for workspace_id in workspaces_to_delete:
            await phone_service.release_workspace_rented_phones(workspace_id)
        WorkspaceService(self.db).stage_account_departure(memberships, user_id)
        await self.db.delete(user)
        for workspace in workspaces:
            await self.db.delete(workspace)
        await self.db.commit()

        logger.info(
            f"User {user_id} deleted across {len(memberships)} memberships; "
            f"deleted {len(workspaces)} solo-owned workspaces"
        )
        return AccountDeletionResult(workspace_deleted=bool(workspaces))

    async def _count_owners(self, workspace_id: UUID) -> int:
        result = await self.db.execute(
            select(func.count())
            .select_from(WorkspaceMembership)
            .where(
                WorkspaceMembership.workspace_id == workspace_id,
                WorkspaceMembership.role == WorkspaceRoleEnum.OWNER,
            )
        )
        return result.scalar() or 0

    async def _count_workspace_members(self, workspace_id: UUID) -> int:
        result = await self.db.execute(
            select(func.count())
            .select_from(WorkspaceMembership)
            .where(WorkspaceMembership.workspace_id == workspace_id)
        )
        return result.scalar() or 0

    async def deactivate_user(self, user_id: UUID) -> User | None:
        user = await self.get_user_by_id(user_id)
        if not user:
            return None

        user.is_active = False
        await self.db.commit()

        logger.info(f"User {user_id} has been deactivated")
        return user

    async def reactivate_user(self, user_id: UUID) -> User | None:
        user = await self.get_user_by_id(user_id)
        if not user:
            return None

        user.is_active = True
        await self.db.commit()

        logger.info(f"User {user_id} has been reactivated")
        return user

    async def list_users(self, page: int = 1, page_size: int = 10) -> tuple[list[User], int]:
        return await paginate(self.db, select(User), page=page, page_size=page_size)

    async def verify_and_update_password(self, user_id: UUID, current_password: str, new_password: str) -> bool:
        user = await self.get_user_by_id(user_id)
        if not user:
            return False

        if not verify_password(current_password, user.password_hash):
            return False

        user.password_hash = get_password_hash(new_password)
        user.token_version += 1
        await self.db.commit()

        logger.info(f"User {user_id} changed password, refresh tokens revoked")
        return True

    async def check_email_exists(self, email: str, exclude_user_id: UUID | None = None) -> bool:
        query = select(User).where(User.email == email)
        if exclude_user_id:
            query = query.where(User.id != exclude_user_id)

        result = await self.db.execute(query)
        return result.scalar_one_or_none() is not None

    async def admin_reset_password(self, user_id: UUID, new_password: str) -> bool:
        user = await self.get_user_by_id(user_id)
        if not user:
            return False

        user.password_hash = get_password_hash(new_password)
        user.token_version += 1
        await self.db.commit()

        logger.info(f"Admin reset password for user {user_id}, refresh tokens revoked")
        return True

    def create_verification_token(self, user: User) -> str:
        return create_verify_token(user.id, user.email)

    async def verified_email_for_token(self, raw_token: str) -> str | None:
        claims = decode_verify_token(raw_token)
        if claims is None:
            return None
        user = await self.get_user_by_id(claims.user_id)
        if not user or not user.is_active or user.email != claims.email:
            return None
        return user.email

    async def confirm_email(self, raw_token: str) -> User | None:
        claims = decode_verify_token(raw_token)
        if claims is None:
            logger.warning("Invalid or expired verification token used")
            return None

        user = await self.get_user_by_id(claims.user_id)
        if not user or not user.is_active or user.email != claims.email:
            logger.warning("Verification token no longer matches its account")
            return None
        if user.email_verified_at is None:
            user.email_verified_at = utcnow()
            await self.db.commit()
            logger.info(f"Email verified for user {user.id}")
        return user

    async def create_reset_token(self, email: str) -> str | None:
        user = await self.get_user_by_email(email)
        if not user or not user.is_active:
            # Caller MUST NOT reveal whether the user exists.
            return None

        logger.info(f"Password reset token created for user {user.id}")
        return create_reset_token(user.id, user.token_version)

    async def reset_password_with_token(self, raw_token: str, new_password: str) -> bool:
        claims = decode_reset_token(raw_token)
        if claims is None:
            logger.warning("Invalid or expired password reset token used")
            return False

        user = await self.get_user_by_id(claims.user_id)
        if not user or not user.is_active or user.token_version != claims.token_version:
            logger.warning("Invalid or expired password reset token used")
            return False

        success = await self.admin_reset_password(user.id, new_password)
        if success:
            logger.info(f"Password reset completed for user {user.id}")
        return success


async def get_user_service(db: AsyncSession = Depends(get_db)) -> UserService:
    return UserService(db)
