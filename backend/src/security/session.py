from uuid import UUID

from fastapi import Response

from src.models.user import User
from src.security.jwt import create_access_token, create_refresh_token, set_refresh_cookie


def rotate_user_session(response: Response, user: User, active_workspace_id: UUID | None) -> str:
    access_token = create_access_token(user.id, user.token_version, active_workspace_id)
    refresh_token = create_refresh_token(user.id, user.token_version, active_workspace_id)
    set_refresh_cookie(response, refresh_token)
    return access_token
