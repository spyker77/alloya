import argparse
import asyncio
import json
import os
from datetime import timedelta

from sqlalchemy import delete, select

from src.enums.common import WorkspaceRoleEnum
from src.infrastructure.db import async_session_maker, engine
from src.models.user import User
from src.models.workspace import Workspace, WorkspaceInvite
from src.models.workspace_membership import WorkspaceMembership
from src.services.user import UserService
from src.utils.time_utils import utcnow
from tests.manual._helper import DEFAULT_EMAIL

FIXTURE_EMAIL = "identity-e2e@example.com"
ZERO_MEMBERSHIP_EMAIL = "identity-zero-e2e@example.com"
FIXTURE_PASSWORD = "IdentityE2EPass0+"
VALID_INVITE_CODE = "identity-e2e-valid"
EXPIRED_INVITE_CODE = "identity-e2e-expired"


async def _cleanup() -> None:
    async with async_session_maker() as session:
        await session.execute(
            delete(WorkspaceInvite).where(WorkspaceInvite.code.in_([VALID_INVITE_CODE, EXPIRED_INVITE_CODE]))
        )
        users = list(
            (await session.execute(select(User).where(User.email.in_([FIXTURE_EMAIL, ZERO_MEMBERSHIP_EMAIL]))))
            .scalars()
            .all()
        )
        await session.commit()
        for user in users:
            result = await UserService(session).delete_user(user.id)
            if result is None:
                raise RuntimeError(f"Could not clean identity fixture user {user.id}")


async def _setup() -> dict[str, str]:
    await _cleanup()
    async with async_session_maker() as session:
        demo_user = (await session.execute(select(User).where(User.email == DEFAULT_EMAIL))).scalar_one_or_none()
        if demo_user is None:
            raise RuntimeError("QA user is missing; run `make seed` before `make e2e-identity`.")
        demo_workspace_id = (
            await session.execute(
                select(WorkspaceMembership.workspace_id)
                .where(
                    WorkspaceMembership.user_id == demo_user.id,
                    WorkspaceMembership.role == WorkspaceRoleEnum.OWNER,
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if demo_workspace_id is None:
            raise RuntimeError("Demo user has no owned workspace; rerun `make seed`.")

        user_service = UserService(session)
        await user_service.create_user(email=FIXTURE_EMAIL, password=FIXTURE_PASSWORD)
        zero_user = await user_service.create_user(email=ZERO_MEMBERSHIP_EMAIL, password=FIXTURE_PASSWORD)
        zero_workspace_ids = select(WorkspaceMembership.workspace_id).where(WorkspaceMembership.user_id == zero_user.id)
        await session.execute(delete(Workspace).where(Workspace.id.in_(zero_workspace_ids)))

        now = utcnow()
        session.add_all(
            [
                WorkspaceInvite(
                    workspace_id=demo_workspace_id,
                    code=VALID_INVITE_CODE,
                    role=WorkspaceRoleEnum.MEMBER,
                    expires_at=now + timedelta(days=1),
                    max_uses=1,
                    created_by_id=demo_user.id,
                ),
                WorkspaceInvite(
                    workspace_id=demo_workspace_id,
                    code=EXPIRED_INVITE_CODE,
                    role=WorkspaceRoleEnum.MEMBER,
                    expires_at=now - timedelta(seconds=1),
                    created_by_id=demo_user.id,
                ),
            ]
        )
        await session.commit()

    return {
        "email": FIXTURE_EMAIL,
        "zero_membership_email": ZERO_MEMBERSHIP_EMAIL,
        "password": FIXTURE_PASSWORD,
        "valid_invite": VALID_INVITE_CODE,
        "expired_invite": EXPIRED_INVITE_CODE,
        "base_url": os.environ.get("IDENTITY_E2E_BASE_URL", "http://localhost"),
    }


async def _main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("setup", "cleanup"))
    args = parser.parse_args()
    try:
        if args.action == "setup":
            print(json.dumps(await _setup(), separators=(",", ":")))
        else:
            await _cleanup()
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(_main())
