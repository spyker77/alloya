import pytest
from sqlalchemy import select

from src.ai.self_improve import build_enhanced_prompt
from src.config import CONFIG
from src.enums.assistant import AgentRoleEnum, AssistantGuidelineStatusEnum
from src.models.assistant import Assistant
from src.models.assistant_guideline import AssistantGuideline
from src.models.user import User
from src.models.workspace import Workspace
from src.models.workspace_membership import WorkspaceMembership
from src.services.call import CallService
from src.services.demo import (
    DEMO_ASSISTANT_FIRST_MESSAGE,
    DEMO_ASSISTANT_NAME,
    DEMO_ASSISTANT_SYSTEM_PROMPT,
    DEMO_WORKSPACE_SLUG,
    VERTICAL_CONTEXT,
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
    assert assistant.enabled_mcp_connection_ids == []


@pytest.mark.parametrize("connection_ids", [None, ["00000000-0000-0000-0000-000000000001"]])
async def test_ensure_demo_assistant_is_idempotent(db_session, connection_ids):
    first = await ensure_demo_assistant()
    assistant = await db_session.get(Assistant, first.assistant_id)
    assistant.enabled_integration_connection_ids = connection_ids
    assistant.enabled_mcp_connection_ids = connection_ids
    await db_session.commit()
    second = await ensure_demo_assistant()

    assert first is not None
    assert second is not None
    assert first.assistant_id == second.assistant_id
    assert first.workspace_id == second.workspace_id

    await db_session.refresh(assistant)
    assert assistant.enabled_integration_connection_ids == []
    assert assistant.enabled_mcp_connection_ids == []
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


def test_get_demo_context_addendum_returns_none_for_empty():
    assert get_demo_context_addendum(None) is None
    assert get_demo_context_addendum("") is None


def test_get_demo_context_addendum_returns_none_for_unknown_slug():
    assert get_demo_context_addendum("nonexistent") is None


@pytest.mark.parametrize(
    "slug",
    [
        "missed-calls",
        "beauty",
        "clinics",
        "auto-dealers",
        "auto-repair",
        "hotels",
        "restaurants",
        "education",
        "real-estate",
        "ecommerce",
    ],
)
def test_get_demo_context_addendum_returns_content_for_known_slugs(slug):
    result = get_demo_context_addendum(slug)
    assert result is not None
    assert "## Контекст:" in result


def test_demo_verticals_supply_product_context_without_replacing_the_consultant_role():
    for addendum in VERTICAL_CONTEXT.values():
        assert "Собеседник" in addendum
        assert "алло" in addendum
        assert "Ты отвечаешь на звон" not in addendum
        assert "пообещай" not in addendum
        assert "я всё оформлю" not in addendum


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


def test_the_clinic_vertical_keeps_its_medical_boundary():
    clinics = VERTICAL_CONTEXT["clinics"]

    assert "только врач" in clinics
    assert "запис" in clinics


def test_no_vertical_promises_a_medical_or_legal_judgement():
    forbidden = ("поставим диагноз", "назначим лечение", "дозировк", "гарантируем результат")

    named = {v: [f for f in forbidden if f in text] for v, text in VERTICAL_CONTEXT.items()}

    assert not {v: hits for v, hits in named.items() if hits}
