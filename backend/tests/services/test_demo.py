import pytest
from sqlalchemy import select

from src.enums.assistant import AgentRoleEnum
from src.enums.common import LanguageEnum
from src.models.assistant import Assistant
from src.models.user import User
from src.models.workspace import Workspace
from src.services.demo import (
    DEMO_ASSISTANT_NAME,
    DEMO_USER_EMAIL,
    DEMO_WORKSPACE_SLUG,
    DemoAssistantInfo,
    ensure_demo_assistant,
    get_demo_context_addendum,
)


async def test_ensure_demo_assistant_creates_from_scratch(db_session):
    result = await ensure_demo_assistant()

    assert result is not None
    assert isinstance(result, DemoAssistantInfo)
    assert result.assistant_id
    assert result.workspace_id

    # Verify records were created.
    ws = (await db_session.execute(select(Workspace).where(Workspace.slug == DEMO_WORKSPACE_SLUG))).scalar_one()
    assert ws.name == "Demo Workspace"

    user = (await db_session.execute(select(User).where(User.email == DEMO_USER_EMAIL))).scalar_one()
    assert user.workspace_id == ws.id

    assistant = (
        await db_session.execute(
            select(Assistant).where(
                Assistant.workspace_id == ws.id,
                Assistant.name == DEMO_ASSISTANT_NAME,
            )
        )
    ).scalar_one()
    assert assistant.language == LanguageEnum.RU
    assert assistant.max_duration_seconds == 180
    assert assistant.recording_enabled is False
    assert assistant.role_type == AgentRoleEnum.SUPPORT_AGENT


async def test_ensure_demo_assistant_is_idempotent(db_session):
    first = await ensure_demo_assistant()
    second = await ensure_demo_assistant()

    assert first is not None
    assert second is not None
    assert first.assistant_id == second.assistant_id
    assert first.workspace_id == second.workspace_id

    # Only one workspace with demo slug.
    count = len(
        (await db_session.execute(select(Workspace).where(Workspace.slug == DEMO_WORKSPACE_SLUG))).scalars().all()
    )
    assert count == 1


async def test_ensure_demo_assistant_recovers_existing_workspace(db_session):
    # Tests the recovery path: when the demo workspace already exists,
    # ``ensure_demo_assistant`` reuses it instead of creating a duplicate.
    # First call seeds (or recovers from the dev DB's lifespan-seeded row);
    # the second call must return an assistant tied to the same workspace.
    first = await ensure_demo_assistant()
    assert first is not None

    second = await ensure_demo_assistant()

    assert second is not None
    assert second.workspace_id == first.workspace_id

    workspaces = (
        (await db_session.execute(select(Workspace).where(Workspace.slug == DEMO_WORKSPACE_SLUG))).scalars().all()
    )
    assert len(workspaces) == 1, "second ensure must not create a duplicate workspace"


def test_get_demo_context_addendum_returns_none_for_empty():
    assert get_demo_context_addendum(None) is None
    assert get_demo_context_addendum("") is None


def test_get_demo_context_addendum_returns_none_for_unknown_slug():
    assert get_demo_context_addendum("nonexistent") is None


@pytest.mark.parametrize(
    "slug",
    [
        "kliniki",
        "masterskie",
        "nedvizhimost",
        "oteli",
        "strakhovanie",
        "nalogovye",
        "roznitsa",
        "avtosalony",
        "energetika",
    ],
)
def test_get_demo_context_addendum_returns_content_for_known_slugs(slug):
    result = get_demo_context_addendum(slug)
    assert result is not None
    assert "## Контекст:" in result
