from dataclasses import dataclass
from uuid import UUID

from fastapi import HTTPException, status

from src.models.user import User
from src.services.workspace import WorkspaceService


@dataclass(frozen=True)
class LoginComplete:
    user: User
    active_workspace_id: UUID


async def start_login(
    user: User,
    workspace_service: WorkspaceService,
    workspace_id: UUID | None = None,
) -> LoginComplete:
    memberships = await workspace_service.list_user_memberships(user.id)
    if not memberships:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Пользователь не состоит ни в одном рабочем пространстве",
        )

    if workspace_id is None:
        return LoginComplete(user=user, active_workspace_id=memberships[0].workspace_id)

    target = next((m for m in memberships if m.workspace_id == workspace_id), None)
    if target is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="У вас нет доступа к этому рабочему пространству",
        )
    return LoginComplete(user=user, active_workspace_id=target.workspace_id)
