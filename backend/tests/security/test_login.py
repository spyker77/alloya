from sqlalchemy import delete

from src.models.workspace_membership import WorkspaceMembership
from src.security.login import LoginComplete, start_login
from src.services.workspace import WorkspaceService


async def test_start_login_returns_complete_with_first_membership(db_session, test_user):
    result = await start_login(test_user.user, WorkspaceService(db_session))

    assert isinstance(result, LoginComplete)
    assert result.user.id == test_user.user.id
    assert result.active_workspace_id == test_user.workspace_id


async def test_start_login_returns_identity_session_without_memberships(db_session, test_user):
    await db_session.execute(delete(WorkspaceMembership).where(WorkspaceMembership.user_id == test_user.user.id))
    await db_session.commit()

    result = await start_login(test_user.user, WorkspaceService(db_session))

    assert result.user.id == test_user.user.id
    assert result.active_workspace_id is None
    assert result.needs_workspace is True
