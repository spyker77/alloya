import asyncio
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import delete, func, select, text

from src.ai.self_improve import build_enhanced_prompt
from src.config import CONFIG
from src.enums.assistant import AgentRoleEnum, AssistantGuidelineStatusEnum, BuiltinToolEnum
from src.infrastructure.db import async_session_maker
from src.models.assistant import Assistant
from src.models.assistant_guideline import AssistantGuideline
from src.models.user import User
from src.models.workspace import Workspace
from src.models.workspace_membership import WorkspaceMembership
from src.security.password import get_password_hash, verify_password
from src.services.call import CallService
from src.services.demo import (
    DEMO_ASSISTANT_FIRST_MESSAGE,
    DEMO_ASSISTANT_NAME,
    DEMO_ASSISTANT_SYSTEM_PROMPT,
    DEMO_WORKSPACE_SLUG,
    DemoAssistantInfo,
    ensure_demo_assistant,
)
from src.services.workspace import WorkspaceService


@pytest.mark.parametrize("existing", [False, True])
async def test_concurrent_demo_bootstrap_repairs_one_membership(committed_billing_database, monkeypatch, existing):
    original = None
    if existing:
        demo = await ensure_demo_assistant()
        async with async_session_maker() as db:
            owner = await db.scalar(select(User).where(User.email == CONFIG.EMAIL_DEMO))
            original = owner.id, owner.password_hash, owner.token_version
            await db.execute(delete(WorkspaceMembership).where(WorkspaceMembership.workspace_id == demo.workspace_id))
            await db.commit()

    entered, competing, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    add_member = WorkspaceService.add_member
    holder_pid = None

    async def held_add(service, *args, **kwargs):
        nonlocal holder_pid
        if entered.is_set():
            competing.set()
        else:
            holder_pid = await service.db.scalar(select(func.pg_backend_pid()))
            entered.set()
        await release.wait()
        return await add_member(service, *args, **kwargs)

    monkeypatch.setattr(WorkspaceService, "add_member", held_add)
    attempts = [asyncio.create_task(ensure_demo_assistant())]
    try:
        await asyncio.wait_for(entered.wait(), 5)
        attempts.append(asyncio.create_task(ensure_demo_assistant()))
        async with async_session_maker() as observer, asyncio.timeout(5):
            while not competing.is_set() and not await observer.scalar(
                text(
                    "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE NOT granted AND :holder = ANY(pg_blocking_pids(pid)))"
                ),
                {"holder": holder_pid},
            ):
                await asyncio.sleep(0.01)
        release.set()
        results = await asyncio.wait_for(asyncio.gather(*attempts, return_exceptions=True), 5)
        assert all(isinstance(result, DemoAssistantInfo) for result in results), results
        assert results[0] == results[1]
    finally:
        release.set()
        for task in attempts:
            if not task.done():
                task.cancel()
        await asyncio.gather(*attempts, return_exceptions=True)

    async with async_session_maker() as db:
        members = list((await db.scalars(select(WorkspaceMembership))).all())
        assert len(members) == 1 and members[0].workspace_id == results[0].workspace_id
        owner = await db.get(User, members[0].user_id)
        assert owner.email == CONFIG.EMAIL_DEMO
        if original:
            assert (owner.id, owner.password_hash, owner.token_version) == original
        assert await db.scalar(select(func.count()).select_from(Workspace)) == 1
        assert await db.scalar(select(func.count()).select_from(Assistant)) == 1


async def test_ensure_demo_assistant_creates_from_scratch(db_session):
    result = await ensure_demo_assistant()

    assert result is not None
    assert isinstance(result, DemoAssistantInfo)
    assert result.assistant_id
    assert result.workspace_id

    ws = (await db_session.execute(select(Workspace).where(Workspace.slug == DEMO_WORKSPACE_SLUG))).scalar_one()
    assert ws.name == "Demo Workspace"

    membership = (
        await db_session.execute(
            select(WorkspaceMembership)
            .join(User, User.id == WorkspaceMembership.user_id)
            .where(User.email == CONFIG.EMAIL_DEMO)
        )
    ).scalar_one()
    assert membership.workspace_id == ws.id
    user = await db_session.get(User, membership.user_id)
    assert verify_password("DemoPass0+", user.password_hash)

    assistant = (
        await db_session.execute(
            select(Assistant).where(
                Assistant.workspace_id == ws.id,
                Assistant.name == DEMO_ASSISTANT_NAME,
            )
        )
    ).scalar_one()
    assert assistant.recording_enabled is False
    assert assistant.system_prompt == DEMO_ASSISTANT_SYSTEM_PROMPT
    assert assistant.role_type == AgentRoleEnum.SUPPORT_AGENT
    assert assistant.enabled_integration_connection_ids == []
    assert assistant.enabled_builtin_tools == []
    assert assistant.enabled_mcp_connection_ids == []


@pytest.mark.parametrize("connection_ids", [None, ["00000000-0000-0000-0000-000000000001"]])
@pytest.mark.parametrize("password", ["DemoPass0+", "Changed-owner-password9!"])
async def test_ensure_demo_assistant_is_idempotent(db_session, connection_ids, password):
    first = await ensure_demo_assistant()
    assistant = await db_session.get(Assistant, first.assistant_id)
    assistant.enabled_integration_connection_ids = connection_ids
    assistant.enabled_builtin_tools = [BuiltinToolEnum.TRANSFER]
    assistant.enabled_mcp_connection_ids = connection_ids
    assistant.recording_enabled = True
    user = await db_session.scalar(select(User).where(User.email == CONFIG.EMAIL_DEMO))
    user.password_hash = get_password_hash(password)
    version = user.token_version
    await db_session.commit()
    second = await ensure_demo_assistant()

    assert first is not None
    assert second is not None
    assert first.assistant_id == second.assistant_id
    assert first.workspace_id == second.workspace_id

    await db_session.refresh(assistant)
    assert assistant.enabled_integration_connection_ids == []
    assert assistant.enabled_builtin_tools == []
    assert assistant.enabled_mcp_connection_ids == []
    assert assistant.recording_enabled is False
    await db_session.refresh(user)
    assert verify_password(password, user.password_hash)
    assert user.token_version == version
    password_hash = user.password_hash
    await ensure_demo_assistant()
    await db_session.refresh(user)
    assert user.password_hash == password_hash
    assert user.token_version == version
    config = await CallService(db_session).load_assistant_config(second.assistant_id, second.workspace_id)
    assert config is not None
    assert config.enabled_integration_connection_ids == []
    assert config.enabled_mcp_connection_ids == []

    count = len(
        (await db_session.execute(select(Workspace).where(Workspace.slug == DEMO_WORKSPACE_SLUG))).scalars().all()
    )
    assert count == 1


async def test_ensure_demo_assistant_recovers_existing_workspace(db_session):
    first = await ensure_demo_assistant()
    assert first is not None

    second = await ensure_demo_assistant()

    assert second is not None
    assert second.workspace_id == first.workspace_id

    workspaces = (
        (await db_session.execute(select(Workspace).where(Workspace.slug == DEMO_WORKSPACE_SLUG))).scalars().all()
    )
    assert len(workspaces) == 1


async def test_demo_bootstrap_cannot_hide_a_failed_security_reconciliation(db_session, monkeypatch):
    demo = await ensure_demo_assistant()
    assistant = await db_session.get(Assistant, demo.assistant_id)
    assistant.recording_enabled = True
    await db_session.commit()
    monkeypatch.setattr(
        "src.services.demo.rebuild_learning_prompts",
        AsyncMock(side_effect=RuntimeError("Reconciliation failed")),
    )

    with pytest.raises(RuntimeError, match="Reconciliation failed"):
        await ensure_demo_assistant()

    await db_session.refresh(assistant)
    assert assistant.recording_enabled is True


async def test_demo_assistant_greets_with_the_branded_line(db_session):
    info = await ensure_demo_assistant()
    assistant = await db_session.get(Assistant, info.assistant_id)

    assert assistant.first_message == DEMO_ASSISTANT_FIRST_MESSAGE


@pytest.mark.parametrize(
    "guideline_status", [None, AssistantGuidelineStatusEnum.ACTIVE, AssistantGuidelineStatusEnum.REVERTED]
)
async def test_demo_assistant_instructions_and_greeting_self_heal_on_boot(db_session, guideline_status):
    info = await ensure_demo_assistant()
    assistant = await db_session.get(Assistant, info.assistant_id)
    assistant.first_message = "Здравствуйте! Вы разговариваете с ИИ-ассистентом."
    assistant.system_prompt = "Устаревшие инструкции демо"
    assistant.enhanced_system_prompt = "Устаревшие эффективные инструкции демо"
    guideline = "Для стоматологии используй примеры приёма входящих звонков"
    if guideline_status is not None:
        db_session.add(
            AssistantGuideline(
                workspace_id=info.workspace_id,
                assistant_id=info.assistant_id,
                guideline=guideline,
                reason="Контекст бизнеса",
                excerpt_turns=[],
                status=guideline_status,
            )
        )
    await db_session.commit()

    await ensure_demo_assistant()

    await db_session.refresh(assistant)
    assert assistant.first_message == DEMO_ASSISTANT_FIRST_MESSAGE
    assert assistant.system_prompt == DEMO_ASSISTANT_SYSTEM_PROMPT
    headings = [line for line in assistant.system_prompt.splitlines() if line.startswith("## ")]
    assert headings == [
        "## Роль",
        "## Общение",
        "## Ответы о продукте",
        "## Ограничения демо",
        "## Следующий шаг",
    ]
    config = await CallService(db_session).load_assistant_config(info.assistant_id, info.workspace_id)
    assert config is not None
    active_guidelines = [guideline] if guideline_status == AssistantGuidelineStatusEnum.ACTIVE else []
    expected = build_enhanced_prompt(DEMO_ASSISTANT_SYSTEM_PROMPT, active_guidelines)
    assert assistant.enhanced_system_prompt == (expected if active_guidelines else None)
    assert config.raw_system_prompt == expected
    assert DEMO_ASSISTANT_SYSTEM_PROMPT in config.system_prompt
    for pronunciation in (
        "MCP — «эм-си-пи»",
        "CRM — «си-ар-эм»",
        "API — «эй-пи-ай»",
        "SIP — «сип»",
        "amoCRM — «амо си-ар-эм»",
        "OpenClaw — «оупен кло»",
        "YCLIENTS — «вайклиентс»",
        "iiko — «айко»",
        "retailCRM — «ритейл си-ар-эм»",
        "Bnovo — «Биново»",
        "VS Code — «ви эс код»",
        "AI Studio — «эй-ай студио»",
        "Agent Atelier — «эйджент ателье»",
        "CLI — «си-эл-ай»",
        "Exolve — «Эксолв»",
        "CSAT — «си-сэт»",
        "SLA — «эс-эл-эй»",
        "CSV — «си-эс-ви»",
        "DOCX — «докс»",
        "XLSX — «икс-эл-эс-икс»",
        "AES — «эй-и-эс»",
        "UTM — «ю-ти-эм»",
        "CTO — «си-ти-оу»",
    ):
        assert pronunciation in config.raw_system_prompt
    assert "Идентификаторы, адреса и аргументы инструментов не меняй" in config.raw_system_prompt
    assert "В тексте для озвучивания пиши названия так" in config.raw_system_prompt
    assert "Не исправляй по этому списку имена и слова собеседника" in config.raw_system_prompt
    assert config.enabled_integration_connection_ids == []
    assert config.enabled_mcp_connection_ids == []
