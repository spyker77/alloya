from dataclasses import dataclass
from uuid import UUID

from fastapi import HTTPException, status

from src.models.user import User
from src.services.workspace import WorkspaceService


@dataclass(frozen=True)
class LoginComplete:
    user: User
    active_workspace_id: UUID | None

    @property
    def needs_workspace(self) -> bool:
        return self.active_workspace_id is None


async def start_login(
    user: User,
    workspace_service: WorkspaceService,
    workspace_id: UUID | None = None,
) -> LoginComplete:
    memberships = await workspace_service.list_user_memberships(user.id)
    if not memberships:
        if workspace_id is not None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="У вас нет доступа к этому рабочему пространству",
            )
        return LoginComplete(user=user, active_workspace_id=None)

    if workspace_id is None:
        return LoginComplete(user=user, active_workspace_id=memberships[0].workspace_id)

    target = next((m for m in memberships if m.workspace_id == workspace_id), None)
    if target is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="У вас нет доступа к этому рабочему пространству",
        )
    return LoginComplete(user=user, active_workspace_id=target.workspace_id)


async def resume_login(
    user: User,
    workspace_service: WorkspaceService,
    preferred_workspace_id: UUID | None,
) -> LoginComplete:
    memberships = await workspace_service.list_user_memberships(user.id)
    if preferred_workspace_id is not None:
        target = next((m for m in memberships if m.workspace_id == preferred_workspace_id), None)
        if target is not None:
            return LoginComplete(user=user, active_workspace_id=target.workspace_id)
    if memberships:
        return LoginComplete(user=user, active_workspace_id=memberships[0].workspace_id)
    return LoginComplete(user=user, active_workspace_id=None)
