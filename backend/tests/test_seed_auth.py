from unittest.mock import AsyncMock, Mock

import pytest
from scripts import seed
from sqlalchemy import select

from src.config import CONFIG
from src.enums.common import EnvironmentEnum, WorkspaceRoleEnum
from src.models.assistant import Assistant
from src.models.phone_number import PhoneNumber
from src.models.user import User
from src.models.workspace_membership import WorkspaceMembership
from src.security.password import get_password_hash
from src.services.demo import ensure_demo_assistant


@pytest.mark.parametrize("boot_first", [True, False])
async def test_boot_seed_login_preserves_the_public_demo_and_existing_phone_links(
    db_session,
    test_client,
    create_test_user,
    monkeypatch,
    boot_first,
):
    monkeypatch.setattr(CONFIG, "EMAIL_DOMAIN", f"seed-{int(boot_first)}.example.com")
    previous_qa = await create_test_user(email="qa@example.com")
    previous_qa = previous_qa.user
    previous_qa_hash = previous_qa.password_hash
    if boot_first:
        await ensure_demo_assistant()
    owner, workspace_id = await seed.ensure_demo_user(db_session)
    password_hash = owner.password_hash
    demo = await ensure_demo_assistant()
    assert await db_session.scalar(select(User.id).where(User.email == CONFIG.EMAIL_DEMO)) == owner.id
    assistant = await db_session.get(Assistant, demo.assistant_id)
    phones = await seed.seed_phone_numbers(db_session, demo.workspace_id, [assistant])
    links = {phone.id: (phone.workspace_id, phone.assistant_id) for phone in phones}

    await seed.seed_phone_numbers(db_session, workspace_id, [])
    await ensure_demo_assistant()
    again, same_workspace_id = await seed.ensure_demo_user(db_session)
    assert (again.id, same_workspace_id) == (owner.id, workspace_id)
    await db_session.refresh(owner)
    assert owner.password_hash == password_hash
    assert {
        phone.id: (phone.workspace_id, phone.assistant_id)
        for phone in (await db_session.scalars(select(PhoneNumber))).all()
    } == links

    response = await test_client.post("/auth/login", json={"email": CONFIG.EMAIL_DEMO, "password": "DemoPass0+"})
    assert response.status_code == 200
    assert response.json()["active_workspace_id"] == str(workspace_id)
    switched = await test_client.post(
        "/auth/switch-workspace",
        headers={"Authorization": f"Bearer {response.json()['access_token']}"},
        json={"workspace_id": str(demo.workspace_id)},
    )
    assert switched.status_code == 200
    canonical = await test_client.get(
        f"/assistants/{demo.assistant_id}",
        headers={"Authorization": f"Bearer {switched.json()['access_token']}"},
    )
    assert canonical.status_code == 200 and canonical.json()["id"] == str(demo.assistant_id)
    memberships = list(
        (await db_session.scalars(select(WorkspaceMembership).where(WorkspaceMembership.user_id == owner.id))).all()
    )
    assert {row.workspace_id: row.role for row in memberships} == {
        workspace_id: WorkspaceRoleEnum.OWNER,
        demo.workspace_id: WorkspaceRoleEnum.OWNER,
    }
    await db_session.refresh(previous_qa)
    assert previous_qa.email == "qa@example.com" and previous_qa.password_hash == previous_qa_hash


async def test_reseeding_preserves_a_deliberately_changed_demo_password(db_session, test_client):
    demo_user, workspace_id = await seed.ensure_demo_user(db_session)
    demo_user.password_hash = get_password_hash("ChangedDemoPassword9!")
    demo_user.token_version += 1
    await db_session.commit()
    password_hash, version = demo_user.password_hash, demo_user.token_version

    for _ in range(2):
        same, selected = await seed.ensure_demo_user(db_session)
        assert (same.id, selected) == (demo_user.id, workspace_id)
    await db_session.refresh(demo_user)
    assert (demo_user.password_hash, demo_user.token_version) == (password_hash, version)
    response = await test_client.post(
        "/auth/login",
        json={"email": CONFIG.EMAIL_DEMO, "password": "ChangedDemoPassword9!"},
    )
    assert response.status_code == 200 and response.json()["active_workspace_id"] == str(workspace_id)


async def test_seed_refuses_production_before_io(monkeypatch):
    monkeypatch.setattr(CONFIG, "ENVIRONMENT", EnvironmentEnum.PROD)
    storage, session_factory, execute = AsyncMock(), Mock(), AsyncMock()
    monkeypatch.setattr(seed, "init_storage", storage)
    monkeypatch.setattr(seed, "async_session_maker", session_factory)
    with pytest.raises(RuntimeError, match="production"):
        await seed.seed_database()
    with pytest.raises(RuntimeError, match="production"):
        await seed.ensure_demo_user(Mock(execute=execute))
    storage.assert_not_awaited()
    session_factory.assert_not_called()
    execute.assert_not_awaited()
