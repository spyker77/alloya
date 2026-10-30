import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest
from pydantic_ai.models.test import TestModel
from sqlalchemy import Select, func, select, update

from src.ai.agents.reflection_agent import Guideline, ReflectionResult
from src.ai.agents.specialty_agent import specialty_agent
from src.ai.self_improve import build_enhanced_prompt, normalize_guideline
from src.enums.assistant import (
    AssistantGuidelineStatusEnum,
    BuiltinToolEnum,
    FirstMessageModeEnum,
    YandexAmpluaEnum,
    YandexVoiceEnum,
)
from src.enums.telephony import CallStatusEnum, SentimentEnum
from src.infrastructure.db import db_context
from src.models.assistant import Assistant, assistant_knowledge_documents
from src.models.assistant_guideline import AssistantGuideline
from src.models.call import Call
from src.models.knowledge_document import KnowledgeDocument
from src.schemas.assistant import AssistantCreate, AssistantUpdate
from src.services.assistant import AssistantService
from src.services.call import CallService
from src.services.compliance import ComplianceService
from src.services.knowledge import KnowledgeService
from src.services.knowledge_backends import FakeKnowledgeBackend
from src.services.retention import RetentionService
from src.utils.time_utils import utcnow


async def test_get_assistant_by_id(db_session, create_assistant, test_user):
    assistant_service = AssistantService(db_session)
    assistant = await create_assistant()

    result = await assistant_service.get_assistant_by_id(assistant.id, test_user.workspace_id)

    assert result is not None
    assert result.id == assistant.id
    assert result.name == assistant.name


async def test_get_assistant_by_id_not_found(db_session, test_user):
    assistant_service = AssistantService(db_session)
    result = await assistant_service.get_assistant_by_id(uuid4(), test_user.workspace_id)

    assert result is None


async def test_get_assistant_by_id_wrong_user(db_session, create_assistant, create_test_user):
    assistant_service = AssistantService(db_session)
    user1 = await create_test_user()
    user2 = await create_test_user()
    assistant = await create_assistant(owner=user1)

    result = await assistant_service.get_assistant_by_id(assistant.id, user2.workspace_id)

    assert result is None


async def test_create_assistant(db_session, assistant_create_factory, test_user):
    assistant_service = AssistantService(db_session)
    data = assistant_create_factory(
        voice=YandexVoiceEnum.VERA,
        first_message="Hello!",
        first_message_mode="assistant-speaks-first",
    )

    assistant = await assistant_service.create_assistant(data, test_user.workspace_id)

    assert assistant.id is not None
    assert assistant.workspace_id == test_user.workspace_id
    assert assistant.name == data.name
    assert assistant.system_prompt == data.system_prompt
    assert assistant.voice == data.voice
    assert assistant.first_message == "Hello!"
    assert assistant.first_message_mode == "assistant-speaks-first"


async def test_update_assistant(db_session, create_assistant, test_user):
    assistant_service = AssistantService(db_session)
    assistant = await create_assistant(name="Original")
    update_data = AssistantUpdate(name="Updated", voice=YandexVoiceEnum.VERA)

    updated = await assistant_service.update_assistant(assistant.id, update_data, test_user.workspace_id)

    assert updated is not None
    assert updated.name == "Updated"
    assert updated.voice == YandexVoiceEnum.VERA


async def test_update_assistant_not_found(db_session, test_user):
    assistant_service = AssistantService(db_session)
    update_data = AssistantUpdate(name="Updated")

    updated = await assistant_service.update_assistant(uuid4(), update_data, test_user.workspace_id)

    assert updated is None


async def test_derived_scope_survives_save_update_clone_and_team_projection(
    db_session,
    create_assistant,
    create_team,
    test_user,
):
    coordinator = await create_assistant(name="Координатор")
    initial_scope = "Ошибки входа и настройка приложения"
    initial_prompt = "Помогай при ошибках входа и настройке приложения. Тарифы не продавай."
    with specialty_agent.override(model=TestModel(custom_output_args={"specialty": initial_scope})):
        member = await create_assistant(name="Поддержка", system_prompt=initial_prompt, description="Общая поддержка")
    await create_team(member_ids=[coordinator.id, member.id], entry_assistant_id=coordinator.id)
    service = AssistantService(db_session)
    await db_session.refresh(member)
    config = await CallService(db_session).load_assistant_config(coordinator.id, test_user.workspace_id)
    assert member.specialty == initial_scope
    assert config.teammates[0].assistant_id == member.id
    assert config.teammates[0].covers == initial_scope

    changed_scope = "Счета и сверка оплаты подписки"
    changed_prompt = "Отвечай за счета и сверку оплаты подписки. Ошибки входа ведёт другой сотрудник."
    with specialty_agent.override(model=TestModel(custom_output_args={"specialty": changed_scope})):
        await service.update_assistant(member.id, AssistantUpdate(system_prompt=changed_prompt), test_user.workspace_id)
    await db_session.refresh(member)
    config = await CallService(db_session).load_assistant_config(coordinator.id, test_user.workspace_id)
    assert member.specialty == changed_scope
    assert member.system_prompt == changed_prompt
    assert config.teammates[0].covers == changed_scope

    with patch.object(
        specialty_agent,
        "run",
        new=AsyncMock(side_effect=AssertionError("unexpected derivation")),
    ) as run:
        await service.update_assistant(
            member.id,
            AssistantUpdate(system_prompt=changed_prompt, description="Счета клиента"),
            test_user.workspace_id,
        )
        clone = await service.clone_assistant(member.id, test_user.workspace_id)
    run.assert_not_awaited()
    await db_session.refresh(clone)
    assert clone.specialty == changed_scope

    with patch.object(specialty_agent, "run", new=AsyncMock(side_effect=TimeoutError())):
        await service.update_assistant(
            member.id,
            AssistantUpdate(system_prompt="Отвечай за вопросы по доставке заказов"),
            test_user.workspace_id,
        )
    await db_session.refresh(member)
    config = await CallService(db_session).load_assistant_config(coordinator.id, test_user.workspace_id)
    assert member.specialty is None
    assert config.teammates[0].specialty is None
    assert config.teammates[0].covers == "Счета клиента"


async def test_update_assistant_wrong_user(db_session, create_assistant, create_test_user):
    assistant_service = AssistantService(db_session)
    user1 = await create_test_user()
    user2 = await create_test_user()
    assistant = await create_assistant(owner=user1)
    update_data = AssistantUpdate(name="Hacked")

    updated = await assistant_service.update_assistant(assistant.id, update_data, user2.workspace_id)

    assert updated is None


async def test_delete_assistant(db_session, create_assistant, test_user):
    assistant_service = AssistantService(db_session)
    assistant = await create_assistant()

    deleted = await assistant_service.delete_assistant(assistant.id, test_user.workspace_id)

    assert deleted is True

    result = await assistant_service.get_assistant_by_id(assistant.id, test_user.workspace_id)
    assert result is None


async def test_delete_assistant_not_found(db_session, test_user):
    assistant_service = AssistantService(db_session)
    deleted = await assistant_service.delete_assistant(uuid4(), test_user.workspace_id)

    assert deleted is False


async def test_delete_assistant_wrong_user(db_session, create_assistant, create_test_user):
    assistant_service = AssistantService(db_session)
    user1 = await create_test_user()
    user2 = await create_test_user()
    assistant = await create_assistant(owner=user1)

    deleted = await assistant_service.delete_assistant(assistant.id, user2.workspace_id)

    assert deleted is False

    result = await assistant_service.get_assistant_by_id(assistant.id, user1.workspace_id)
    assert result is not None


async def test_list_assistants(db_session, create_assistant, test_user):
    assistant_service = AssistantService(db_session)
    for _ in range(5):
        await create_assistant()

    assistants, total = await assistant_service.list_assistants(test_user.workspace_id, page=1, page_size=3)

    assert len(assistants) == 3
    assert total >= 5


async def test_list_assistants_pagination(db_session, create_assistant, test_user):
    assistant_service = AssistantService(db_session)
    for _ in range(5):
        await create_assistant()

    page1, total = await assistant_service.list_assistants(test_user.workspace_id, page=1, page_size=3)
    page2, _ = await assistant_service.list_assistants(test_user.workspace_id, page=2, page_size=3)

    assert len(page1) == 3
    assert len(page2) == 2
    assert total == 5

    page1_ids = {a.id for a in page1}
    page2_ids = {a.id for a in page2}
    assert len(page1_ids.intersection(page2_ids)) == 0


async def test_list_assistants_user_isolation(db_session, create_assistant, create_test_user):
    assistant_service = AssistantService(db_session)
    user1 = await create_test_user()
    user2 = await create_test_user()

    for _ in range(3):
        await create_assistant(owner=user1)
    for _ in range(2):
        await create_assistant(owner=user2)

    _, user1_total = await assistant_service.list_assistants(user1.workspace_id)
    _, user2_total = await assistant_service.list_assistants(user2.workspace_id)

    assert user1_total == 3
    assert user2_total == 2


async def test_list_assistants_filter_by_search(db_session, create_assistant, test_user):
    assistant_service = AssistantService(db_session)
    await create_assistant(name="Alpha Bot")
    await create_assistant(name="Beta Agent")
    await create_assistant(name="Gamma Bot")

    results, total = await assistant_service.list_assistants(test_user.workspace_id, search="Bot")

    assert total == 2
    assert len(results) == 2
    names = {a.name for a in results}
    assert "Alpha Bot" in names
    assert "Gamma Bot" in names


async def test_list_assistants_filter_by_voice(db_session, create_assistant, test_user):
    assistant_service = AssistantService(db_session)
    await create_assistant(voice="sofia")
    await create_assistant(voice="vera")
    await create_assistant(voice="sofia")

    results, total = await assistant_service.list_assistants(test_user.workspace_id, voice="sofia")

    assert total == 2
    assert all(a.voice == "sofia" for a in results)


async def test_list_assistants_filter_combined(db_session, create_assistant, test_user):
    assistant_service = AssistantService(db_session)
    await create_assistant(name="Sales Bot", voice="sofia")
    await create_assistant(name="Support Bot", voice="vera")
    await create_assistant(name="Sales Agent", voice="sofia")

    results, total = await assistant_service.list_assistants(test_user.workspace_id, search="Sales", voice="sofia")

    assert total == 2
    assert all("Sales" in a.name and a.voice == "sofia" for a in results)


async def test_check_name_exists(db_session, create_assistant, test_user):
    assistant_service = AssistantService(db_session)
    name = f"Unique {uuid4()}"
    await create_assistant(name=name)

    exists = await assistant_service.check_name_exists(name, test_user.workspace_id, exclude_assistant_id=None)
    assert exists is True

    exists = await assistant_service.check_name_exists("Nonexistent", test_user.workspace_id, exclude_assistant_id=None)
    assert exists is False


async def test_check_name_exists_with_exclusion(db_session, create_assistant, test_user):
    assistant_service = AssistantService(db_session)
    name = f"Test {uuid4()}"
    assistant = await create_assistant(name=name)

    exists = await assistant_service.check_name_exists(name, test_user.workspace_id, exclude_assistant_id=assistant.id)
    assert exists is False

    exists = await assistant_service.check_name_exists(name, test_user.workspace_id, exclude_assistant_id=None)
    assert exists is True


async def test_check_name_exists_user_isolation(db_session, create_assistant, create_test_user):
    assistant_service = AssistantService(db_session)
    user1 = await create_test_user()
    user2 = await create_test_user()
    name = "Same Name"
    await create_assistant(name=name, owner=user1)

    exists_for_user1 = await assistant_service.check_name_exists(name, user1.workspace_id, exclude_assistant_id=None)
    exists_for_user2 = await assistant_service.check_name_exists(name, user2.workspace_id, exclude_assistant_id=None)

    assert exists_for_user1 is True
    assert exists_for_user2 is False


async def test_create_assistant_coerces_integration_allowlist_uuids(test_user, db_session):
    assistant_service = AssistantService(db_session)
    connection_id = uuid4()
    data = AssistantCreate(
        name="Integration Allowlist Bot",
        system_prompt="You are a test bot.",
        voice=YandexVoiceEnum.VERA,
        first_message_mode=FirstMessageModeEnum.USER_SPEAKS_FIRST,
        recording_enabled=True,
        recording_consent_message="This call is recorded.",
        enabled_integration_connection_ids=[connection_id],
    )

    assistant = await assistant_service.create_assistant(data, test_user.workspace_id)

    assert assistant is not None
    assert assistant.enabled_integration_connection_ids == [str(connection_id)]
    assert all(isinstance(cid, str) for cid in assistant.enabled_integration_connection_ids)


async def test_update_assistant_coerces_integration_allowlist_uuids(test_user, db_session):
    assistant_service = AssistantService(db_session)
    data = AssistantCreate(
        name="Update Allowlist Bot",
        system_prompt="You are a test bot.",
        voice=YandexVoiceEnum.VERA,
        first_message_mode=FirstMessageModeEnum.USER_SPEAKS_FIRST,
        recording_enabled=True,
        recording_consent_message="This call is recorded.",
    )
    assistant = await assistant_service.create_assistant(data, test_user.workspace_id)
    assert assistant.enabled_integration_connection_ids is None

    connection_ids = [uuid4(), uuid4()]
    update_data = AssistantUpdate(enabled_integration_connection_ids=connection_ids)
    updated = await assistant_service.update_assistant(assistant.id, update_data, test_user.workspace_id)

    assert updated is not None
    assert updated.enabled_integration_connection_ids == [str(cid) for cid in connection_ids]
    assert all(isinstance(cid, str) for cid in updated.enabled_integration_connection_ids)


async def test_update_assistant_clears_integration_allowlist(test_user, db_session):
    assistant_service = AssistantService(db_session)
    data = AssistantCreate(
        name="Clear Allowlist Bot",
        system_prompt="You are a test bot.",
        voice=YandexVoiceEnum.VERA,
        first_message_mode=FirstMessageModeEnum.USER_SPEAKS_FIRST,
        recording_enabled=True,
        recording_consent_message="This call is recorded.",
        enabled_integration_connection_ids=[uuid4()],
    )
    assistant = await assistant_service.create_assistant(data, test_user.workspace_id)
    assert assistant.enabled_integration_connection_ids is not None

    update_data = AssistantUpdate(enabled_integration_connection_ids=[])
    updated = await assistant_service.update_assistant(assistant.id, update_data, test_user.workspace_id)

    assert updated is not None
    assert updated.enabled_integration_connection_ids == []


async def test_clone_assistant(db_session, create_assistant, test_user):
    assistant_service = AssistantService(db_session)
    source = await create_assistant(
        voice=YandexVoiceEnum.VERA,
        first_message="Hello!",
        first_message_mode="assistant-speaks-first",
    )

    clone = await assistant_service.clone_assistant(source.id, test_user.workspace_id)

    assert clone is not None
    assert clone.id != source.id
    assert clone.name == f"{source.name} (clone)"
    assert clone.system_prompt == source.system_prompt
    assert clone.voice == source.voice
    assert clone.first_message == "Hello!"
    assert clone.workspace_id == test_user.workspace_id


@pytest.mark.parametrize("integration_ids", [None, [], [uuid4()]], ids=["all", "none", "selected"])
@pytest.mark.parametrize("mcp_ids", [None, [], [uuid4()]], ids=["all", "none", "selected"])
async def test_clone_assistant_preserves_connection_allowlists(
    db_session,
    create_assistant,
    test_user,
    integration_ids,
    mcp_ids,
):
    source = await create_assistant(
        enabled_integration_connection_ids=integration_ids,
        enabled_mcp_connection_ids=mcp_ids,
    )

    clone = await AssistantService(db_session).clone_assistant(source.id, test_user.workspace_id)
    await db_session.refresh(clone)

    expected_integration_ids = None if integration_ids is None else [str(cid) for cid in integration_ids]
    expected_mcp_ids = None if mcp_ids is None else [str(cid) for cid in mcp_ids]
    assert clone.enabled_integration_connection_ids == expected_integration_ids
    assert clone.enabled_mcp_connection_ids == expected_mcp_ids
    await db_session.refresh(source)
    assert source.enabled_integration_connection_ids == expected_integration_ids
    assert source.enabled_mcp_connection_ids == expected_mcp_ids


@pytest.mark.parametrize(
    "field_name",
    [
        "enabled_builtin_tools",
        "transcript_email_recipients",
        "enabled_integration_connection_ids",
        "enabled_mcp_connection_ids",
    ],
)
async def test_staged_clone_list_edits_do_not_change_source(db_session, create_assistant, test_user, field_name):
    source = await create_assistant(
        enabled_builtin_tools=[BuiltinToolEnum.TRANSFER],
        forward_phone_number="+79991234567",
        transcript_email_recipients=["owner@example.com"],
        enabled_integration_connection_ids=[uuid4()],
        enabled_mcp_connection_ids=[uuid4()],
    )
    original = list(getattr(source, field_name))

    clone = await AssistantService(db_session).stage_clone_assistant(source.id, test_user.workspace_id)
    getattr(clone, field_name).clear()

    assert getattr(source, field_name) == original


@pytest.mark.parametrize("operation", ["create", "update", "clone"])
async def test_knowledge_enqueue_observes_committed_assistant_and_links(
    committed_billing_assistant,
    committed_assistant_documents,
    assistant_create_factory,
    monkeypatch,
    operation,
):
    source = committed_billing_assistant
    document = committed_assistant_documents[0]
    observed = []

    async def consume_enqueue(assistant_id, document_ids):
        async with db_context() as worker:
            assistant = await worker.get(Assistant, UUID(assistant_id))
            linked_ids = set(
                await worker.scalars(
                    select(assistant_knowledge_documents.c.knowledge_document_id).where(
                        assistant_knowledge_documents.c.assistant_id == UUID(assistant_id)
                    )
                )
            )
            observed.append((assistant_id, assistant is not None, linked_ids, document_ids))

    monkeypatch.setattr("src.services.assistant.attach_documents_to_assistant_task.kiq", consume_enqueue)
    async with db_context() as db:
        service = AssistantService(db)
        if operation == "clone":
            loaded = await service.get_assistant_by_id(source.id, source.workspace_id)
            loaded.knowledge_documents = [await db.get(KnowledgeDocument, document.id)]
            await db.commit()
            result = await service.clone_assistant(source.id, source.workspace_id)
        elif operation == "create":
            result = await service.create_assistant(
                assistant_create_factory(knowledge_document_ids=[document.id]),
                source.workspace_id,
            )
        else:
            result = await service.update_assistant(
                source.id,
                AssistantUpdate(knowledge_document_ids=[document.id]),
                source.workspace_id,
            )

    assert observed == [(str(result.id), True, {document.id}, [str(document.id)])]


async def test_clone_assistant_name_collision(db_session, create_assistant, test_user):
    assistant_service = AssistantService(db_session)
    source = await create_assistant(name="Bot")
    await create_assistant(name="Bot (clone)")

    clone = await assistant_service.clone_assistant(source.id, test_user.workspace_id)

    assert clone is not None
    assert clone.name == "Bot (clone 2)"


async def test_clone_assistant_not_found(db_session, test_user):
    assistant_service = AssistantService(db_session)
    result = await assistant_service.clone_assistant(uuid4(), test_user.workspace_id)

    assert result is None


async def test_get_leaderboard_empty_workspace(db_session, test_user):
    assistant_service = AssistantService(db_session)
    result = await assistant_service.get_leaderboard(test_user.workspace_id, days=0)

    assert result.total_assistants == 0
    assert result.total_calls == 0
    assert result.top_performer is None
    assert result.fastest_resolver is None
    assert result.most_cost_effective is None
    assert result.busiest is None
    assert result.needs_attention is None


async def test_get_leaderboard_no_calls(db_session, create_assistant, test_user):
    assistant_service = AssistantService(db_session)
    await create_assistant(name="Assistant 1")
    await create_assistant(name="Assistant 2")

    result = await assistant_service.get_leaderboard(test_user.workspace_id, days=0)

    assert result.total_assistants == 2
    assert result.total_calls == 0
    assert result.top_performer is None


async def test_get_leaderboard_top_performer(create_assistant, create_call, test_user, db_session):
    assistant_service = AssistantService(db_session)
    good_assistant = await create_assistant(name="Good Assistant")
    bad_assistant = await create_assistant(name="Bad Assistant")

    for _ in range(4):
        await create_call(assistant_id=good_assistant.id, status=CallStatusEnum.COMPLETED)
    await create_call(assistant_id=good_assistant.id, status=CallStatusEnum.ERROR)

    for _ in range(2):
        await create_call(assistant_id=bad_assistant.id, status=CallStatusEnum.COMPLETED)
    for _ in range(2):
        await create_call(assistant_id=bad_assistant.id, status=CallStatusEnum.ERROR)

    await db_session.commit()

    result = await assistant_service.get_leaderboard(test_user.workspace_id, days=0)

    assert result.top_performer is not None
    assert result.top_performer.assistant_id == good_assistant.id
    assert result.top_performer.assistant_name == "Good Assistant"
    assert "80" in result.top_performer.formatted_value


async def test_get_leaderboard_fastest_resolver(create_assistant, create_call, test_user, db_session):
    assistant_service = AssistantService(db_session)
    fast_assistant = await create_assistant(name="Fast Assistant")
    slow_assistant = await create_assistant(name="Slow Assistant")

    for _ in range(3):
        await create_call(assistant_id=fast_assistant.id, status=CallStatusEnum.COMPLETED, duration=30)

    for _ in range(3):
        await create_call(assistant_id=slow_assistant.id, status=CallStatusEnum.COMPLETED, duration=120)

    await db_session.commit()

    result = await assistant_service.get_leaderboard(test_user.workspace_id, days=0)

    assert result.fastest_resolver is not None
    assert result.fastest_resolver.assistant_id == fast_assistant.id
    assert result.fastest_resolver.assistant_name == "Fast Assistant"
    assert "30с" in result.fastest_resolver.formatted_value


async def test_get_leaderboard_most_cost_effective(create_assistant, create_call, test_user, db_session):
    assistant_service = AssistantService(db_session)
    cheap_assistant = await create_assistant(name="Cheap Assistant")
    expensive_assistant = await create_assistant(name="Expensive Assistant")

    for _ in range(3):
        await create_call(assistant_id=cheap_assistant.id, status=CallStatusEnum.COMPLETED, billed_cost=500)

    for _ in range(3):
        await create_call(assistant_id=expensive_assistant.id, status=CallStatusEnum.COMPLETED, billed_cost=5000)

    await db_session.commit()

    result = await assistant_service.get_leaderboard(test_user.workspace_id, days=0)

    assert result.most_cost_effective is not None
    assert result.most_cost_effective.assistant_id == cheap_assistant.id
    assert result.most_cost_effective.assistant_name == "Cheap Assistant"
    assert "5,00 ₽" in result.most_cost_effective.formatted_value


async def test_get_leaderboard_busiest(create_assistant, create_call, test_user, db_session):
    assistant_service = AssistantService(db_session)
    busy_assistant = await create_assistant(name="Busy Assistant")
    quiet_assistant = await create_assistant(name="Quiet Assistant")

    for _ in range(10):
        await create_call(assistant_id=busy_assistant.id, status=CallStatusEnum.COMPLETED)

    for _ in range(2):
        await create_call(assistant_id=quiet_assistant.id, status=CallStatusEnum.COMPLETED)

    await db_session.commit()

    result = await assistant_service.get_leaderboard(test_user.workspace_id, days=0)

    assert result.busiest is not None
    assert result.busiest.assistant_id == busy_assistant.id
    assert result.busiest.assistant_name == "Busy Assistant"
    assert "10 звонков" in result.busiest.formatted_value


async def test_get_leaderboard_needs_attention_low_success(create_assistant, create_call, test_user, db_session):
    assistant_service = AssistantService(db_session)
    bad_assistant = await create_assistant(name="Struggling Assistant")

    for _ in range(2):
        await create_call(assistant_id=bad_assistant.id, status=CallStatusEnum.COMPLETED)
    for _ in range(3):
        await create_call(assistant_id=bad_assistant.id, status=CallStatusEnum.ERROR)

    await db_session.commit()

    result = await assistant_service.get_leaderboard(test_user.workspace_id, days=0)

    assert result.needs_attention is not None
    assert result.needs_attention.assistant_id == bad_assistant.id
    assert "40" in result.needs_attention.formatted_value


async def test_get_leaderboard_needs_attention_high_negative_sentiment(
    create_assistant,
    create_call,
    test_user,
    db_session,
):
    assistant_service = AssistantService(db_session)
    negative_assistant = await create_assistant(name="Negative Feedback Assistant")

    for _ in range(3):
        await create_call(
            assistant_id=negative_assistant.id,
            status=CallStatusEnum.COMPLETED,
            sentiment=SentimentEnum.POSITIVE,
        )
    for _ in range(2):
        await create_call(
            assistant_id=negative_assistant.id,
            status=CallStatusEnum.COMPLETED,
            sentiment=SentimentEnum.NEGATIVE,
        )

    await db_session.commit()

    result = await assistant_service.get_leaderboard(test_user.workspace_id, days=0)

    assert result.needs_attention is not None
    assert result.needs_attention.assistant_id == negative_assistant.id


async def test_get_leaderboard_with_period_filter(create_assistant, create_call, test_user, db_session):
    assistant_service = AssistantService(db_session)
    assistant = await create_assistant(name="Filtered Assistant")

    for _ in range(3):
        await create_call(assistant_id=assistant.id, status=CallStatusEnum.COMPLETED)

    await db_session.commit()

    result_all = await assistant_service.get_leaderboard(test_user.workspace_id, days=0)
    assert result_all.total_calls == 3

    result_7d = await assistant_service.get_leaderboard(test_user.workspace_id, days=7)
    assert result_7d.total_calls == 3


async def test_get_leaderboard_min_calls_threshold(create_assistant, create_call, test_user, db_session):
    assistant_service = AssistantService(db_session)
    few_calls_assistant = await create_assistant(name="Few Calls")
    many_calls_assistant = await create_assistant(name="Many Calls")

    for _ in range(2):
        await create_call(assistant_id=few_calls_assistant.id, status=CallStatusEnum.COMPLETED)

    for _ in range(3):
        await create_call(assistant_id=many_calls_assistant.id, status=CallStatusEnum.COMPLETED)
    await create_call(assistant_id=many_calls_assistant.id, status=CallStatusEnum.ERROR)

    await db_session.commit()

    result = await assistant_service.get_leaderboard(test_user.workspace_id, days=0)

    assert result.top_performer is not None
    assert result.top_performer.assistant_id == many_calls_assistant.id


async def test_get_leaderboard_workspace_isolation(create_assistant, create_call, create_test_user, db_session):
    assistant_service = AssistantService(db_session)
    user1 = await create_test_user()
    user2 = await create_test_user()

    assistant1 = await create_assistant(owner=user1, name="User1 Assistant")
    assistant2 = await create_assistant(owner=user2, name="User2 Assistant")

    for _ in range(5):
        await create_call(owner=user1, assistant_id=assistant1.id, status=CallStatusEnum.COMPLETED)
    for _ in range(3):
        await create_call(owner=user2, assistant_id=assistant2.id, status=CallStatusEnum.COMPLETED)

    await db_session.commit()

    result1 = await assistant_service.get_leaderboard(user1.workspace_id, days=0)
    result2 = await assistant_service.get_leaderboard(user2.workspace_id, days=0)

    assert result1.total_assistants == 1
    assert result1.total_calls == 5
    assert result2.total_assistants == 1
    assert result2.total_calls == 3


async def test_get_leaderboard_duration_formatting(create_assistant, create_call, test_user, db_session):
    assistant_service = AssistantService(db_session)
    fast_assistant = await create_assistant(name="Fast")
    medium_assistant = await create_assistant(name="Medium")

    for _ in range(3):
        await create_call(assistant_id=fast_assistant.id, status=CallStatusEnum.COMPLETED, duration=45)

    for _ in range(3):
        await create_call(assistant_id=medium_assistant.id, status=CallStatusEnum.COMPLETED, duration=90)

    await db_session.commit()

    result = await assistant_service.get_leaderboard(test_user.workspace_id, days=0)

    assert result.fastest_resolver is not None
    assert result.fastest_resolver.assistant_id == fast_assistant.id
    assert "45с" in result.fastest_resolver.formatted_value


async def test_sync_knowledge_documents_assigns_docs(
    db_session,
    test_user,
    create_assistant,
    create_knowledge_document,
):
    assistant_service = AssistantService(db_session)
    assistant = await create_assistant()
    doc = await create_knowledge_document()

    await assistant_service._sync_knowledge_documents(assistant, [doc.id], test_user.workspace_id)

    assert len(assistant.knowledge_documents) == 1
    assert assistant.knowledge_documents[0].id == doc.id


async def test_sync_knowledge_documents_clears_on_empty(
    db_session,
    test_user,
    create_assistant,
    create_knowledge_document,
):
    assistant_service = AssistantService(db_session)
    assistant = await create_assistant()
    doc = await create_knowledge_document()

    await assistant_service._sync_knowledge_documents(assistant, [doc.id], test_user.workspace_id)
    assert len(assistant.knowledge_documents) == 1

    await assistant_service._sync_knowledge_documents(assistant, [], test_user.workspace_id)
    assert assistant.knowledge_documents == []


async def test_update_system_prompt_clears_enhanced_prompt(db_session, create_assistant, test_user):
    assistant_service = AssistantService(db_session)
    assistant = await create_assistant()

    assistant.enhanced_system_prompt = "Enhanced version of the prompt."
    assistant.self_improve_enabled = True
    await db_session.commit()

    update_data = AssistantUpdate(system_prompt="New system prompt.")
    updated = await assistant_service.update_assistant(assistant.id, update_data, test_user.workspace_id)

    assert updated is not None
    assert updated.system_prompt == "New system prompt."
    assert updated.enhanced_system_prompt is None


async def test_disabling_self_improve_preserves_enhanced_prompt(db_session, create_assistant, test_user):
    assistant_service = AssistantService(db_session)
    assistant = await create_assistant()

    assistant.enhanced_system_prompt = "Enhanced version."
    assistant.self_improve_enabled = True
    await db_session.commit()

    update_data = AssistantUpdate(self_improve_enabled=False)
    updated = await assistant_service.update_assistant(assistant.id, update_data, test_user.workspace_id)

    assert updated is not None
    assert updated.self_improve_enabled is False
    assert updated.enhanced_system_prompt == "Enhanced version."


async def test_unrelated_update_preserves_enhanced_prompt(db_session, create_assistant, test_user):
    assistant_service = AssistantService(db_session)
    assistant = await create_assistant()

    assistant.enhanced_system_prompt = "Enhanced version."
    assistant.self_improve_enabled = True
    await db_session.commit()

    update_data = AssistantUpdate(name="New Name")
    updated = await assistant_service.update_assistant(assistant.id, update_data, test_user.workspace_id)

    assert updated is not None
    assert updated.name == "New Name"
    assert updated.enhanced_system_prompt == "Enhanced version."


async def test_delete_assistant_drops_yandex_vector_store(
    db_session,
    create_assistant,
    create_knowledge_document,
    test_user,
):
    knowledge_service = KnowledgeService(db_session)
    doc = await create_knowledge_document(content_type="text/plain")
    file_id = await knowledge_service.backend.upload_file(doc.filename, b"content", doc.content_type)
    await knowledge_service.record_indexed(doc, file_id)
    assistant = await create_assistant()
    await db_session.execute(
        assistant_knowledge_documents.insert().values(assistant_id=assistant.id, knowledge_document_id=doc.id)
    )
    await knowledge_service.link_document_to_assistant(assistant, doc)
    store_id = assistant.vector_store_id
    assert store_id is not None
    assert FakeKnowledgeBackend._store_path(store_id).exists()

    assistant_service = AssistantService(db_session)
    await assistant_service.delete_assistant(assistant.id, test_user.workspace_id)

    assert not FakeKnowledgeBackend._store_path(store_id).exists()


async def test_update_knowledge_documents_enqueues_attach_task_and_commits_m2m(
    db_session,
    create_assistant,
    create_knowledge_document,
    test_user,
):
    knowledge_service = KnowledgeService(db_session)
    doc = await create_knowledge_document(content_type="text/plain")
    file_id = await knowledge_service.backend.upload_file(doc.filename, b"content", doc.content_type)
    await knowledge_service.record_indexed(doc, file_id)
    assistant = await create_assistant()
    await db_session.commit()

    assistant_service = AssistantService(db_session)
    mock_task = MagicMock()
    mock_task.kiq = AsyncMock()
    with patch("src.services.assistant.attach_documents_to_assistant_task", mock_task):
        await assistant_service.update_assistant(
            assistant.id,
            AssistantUpdate(knowledge_document_ids=[doc.id]),
            test_user.workspace_id,
        )

    await db_session.refresh(assistant, attribute_names=["knowledge_documents"])
    assert doc.id in {d.id for d in assistant.knowledge_documents}
    mock_task.kiq.assert_awaited_once_with(str(assistant.id), [str(doc.id)])


async def test_update_knowledge_documents_does_not_fail_if_kiq_errors(
    db_session,
    create_assistant,
    create_knowledge_document,
    test_user,
    caplog,
):
    knowledge_service = KnowledgeService(db_session)
    doc = await create_knowledge_document(content_type="text/plain")
    file_id = await knowledge_service.backend.upload_file(doc.filename, b"content", doc.content_type)
    await knowledge_service.record_indexed(doc, file_id)
    assistant = await create_assistant()
    await db_session.commit()

    assistant_service = AssistantService(db_session)
    mock_task = MagicMock()
    mock_task.kiq = AsyncMock(side_effect=RuntimeError("broker down"))
    with (
        patch("src.services.assistant.attach_documents_to_assistant_task", mock_task),
        caplog.at_level("WARNING"),
    ):
        await assistant_service.update_assistant(
            assistant.id,
            AssistantUpdate(knowledge_document_ids=[doc.id]),
            test_user.workspace_id,
        )

    await db_session.refresh(assistant, attribute_names=["knowledge_documents"])
    assert doc.id in {d.id for d in assistant.knowledge_documents}
    assert any("Failed to enqueue attach task" in r.message for r in caplog.records)


async def test_clone_assistant_does_not_inherit_source_vector_store_id(db_session, create_assistant, test_user):
    source = await create_assistant()
    source.vector_store_id = "fake-vs-source-stub"
    await db_session.commit()

    assistant_service = AssistantService(db_session)
    clone = await assistant_service.clone_assistant(source.id, test_user.workspace_id)

    assert clone is not None
    assert clone.id != source.id
    assert clone.vector_store_id is None


async def test_update_assistant_returns_none_when_the_row_vanishes_mid_update(db_session, create_assistant, test_user):
    service = AssistantService(db_session)
    assistant = await create_assistant(name="Doomed")

    original = service.get_assistant_by_id
    calls = {"n": 0}

    async def vanishing(assistant_id, workspace_id):
        calls["n"] += 1
        return None if calls["n"] > 1 else await original(assistant_id, workspace_id)

    service.get_assistant_by_id = vanishing

    update = AssistantUpdate(name="Renamed", knowledge_document_ids=[])

    assert await service.update_assistant(assistant.id, update, test_user.workspace_id) is None


async def test_a_partial_patch_cannot_strip_the_recording_consent_line(db_session, create_assistant, test_user):
    service = AssistantService(db_session)
    assistant = await create_assistant(recording_enabled=True, recording_consent_message="Звонок записывается")

    with pytest.raises(ValueError):
        await service.update_assistant(
            assistant.id,
            AssistantUpdate(recording_consent_message=None),
            test_user.workspace_id,
        )

    await db_session.refresh(assistant)
    assert assistant.recording_consent_message == "Звонок записывается"


async def test_a_partial_patch_cannot_silence_an_assistant_that_speaks_first(db_session, create_assistant, test_user):
    service = AssistantService(db_session)
    assistant = await create_assistant(
        first_message_mode=FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST,
        first_message="Здравствуйте!",
    )

    with pytest.raises(ValueError):
        await service.update_assistant(assistant.id, AssistantUpdate(first_message=None), test_user.workspace_id)


async def test_changing_one_half_of_a_pair_is_a_legal_patch(db_session, create_assistant, test_user):
    service = AssistantService(db_session)
    assistant = await create_assistant(
        first_message_mode=FirstMessageModeEnum.USER_SPEAKS_FIRST,
        first_message="Здравствуйте!",
    )

    updated = await service.update_assistant(
        assistant.id,
        AssistantUpdate(first_message_mode=FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST),
        test_user.workspace_id,
    )

    assert updated is not None
    assert updated.first_message_mode == FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST


async def test_enabling_transfer_without_any_number_is_rejected(db_session, create_assistant, test_user):
    service = AssistantService(db_session)
    assistant = await create_assistant(forward_phone_number=None)

    with pytest.raises(ValueError):
        await service.update_assistant(
            assistant.id,
            AssistantUpdate(enabled_builtin_tools=["transfer"]),
            test_user.workspace_id,
        )


async def test_enabling_transfer_against_a_stored_number_is_allowed(db_session, create_assistant, test_user):
    service = AssistantService(db_session)
    assistant = await create_assistant(forward_phone_number="+79991234567")

    updated = await service.update_assistant(
        assistant.id,
        AssistantUpdate(enabled_builtin_tools=["transfer"]),
        test_user.workspace_id,
    )

    assert updated is not None
    assert "transfer" in updated.enabled_builtin_tools


async def test_an_incompatible_voice_amplua_pair_is_rejected(db_session, create_assistant, test_user):
    service = AssistantService(db_session)
    assistant = await create_assistant()

    with pytest.raises(ValueError):
        await service.update_assistant(
            assistant.id,
            AssistantUpdate(voice=YandexVoiceEnum.SOFIA, amplua=YandexAmpluaEnum.FORMAL),
            test_user.workspace_id,
        )


async def test_changing_only_the_voice_is_judged_against_the_stored_amplua(db_session, create_assistant, test_user):
    service = AssistantService(db_session)
    assistant = await create_assistant(voice=YandexVoiceEnum.DENIS, amplua=YandexAmpluaEnum.FORMAL)

    with pytest.raises(ValueError):
        await service.update_assistant(
            assistant.id,
            AssistantUpdate(voice=YandexVoiceEnum.SOFIA),
            test_user.workspace_id,
        )

    updated = await service.update_assistant(
        assistant.id,
        AssistantUpdate(voice=YandexVoiceEnum.IRINA),
        test_user.workspace_id,
    )
    assert updated is not None
    assert updated.voice == YandexVoiceEnum.IRINA


async def test_an_update_cannot_smuggle_a_voice_the_deployed_model_does_not_serve(
    db_session,
    create_assistant,
    test_user,
):
    assistant_service = AssistantService(db_session)
    assistant = await create_assistant()

    with pytest.raises(ValueError, match="недоступен"):
        await assistant_service.update_assistant(
            assistant.id,
            AssistantUpdate(voice="alloy", amplua="neutral"),
            test_user.workspace_id,
        )

    refreshed = await assistant_service.get_assistant_by_id(assistant.id, test_user.workspace_id)
    assert refreshed.voice == "sofia"


@pytest.mark.parametrize("phone_erasure", [False, True])
@pytest.mark.parametrize("learning_first", [False, True])
async def test_source_erasure_serializes_learning_and_removes_complete_guidelines(
    committed_learning_calls,
    monkeypatch,
    phone_erasure,
    learning_first,
):
    calls, transcript = committed_learning_calls
    source, kept_source, old_source = calls[:3]
    phone = "+79991230000"
    private_text = "Паспорт собеседника 1234 567890"
    candidate_text = "Не повторяй паспорт собеседника 1234 567890"
    kept_text = "Объясняй непонятный вопрос иначе"
    legacy_text = "Дождись ответа на вопрос"
    assert normalize_guideline(candidate_text) not in {
        normalize_guideline(text) for text in (private_text, kept_text, legacy_text)
    }
    async with db_context() as db:
        await db.execute(
            update(Call)
            .where(Call.id.in_([source.id, old_source.id]))
            .values(
                called_number=phone,
                status=CallStatusEnum.COMPLETED,
                created_at=utcnow() - timedelta(days=400),
            )
        )
        assistant = await db.get(Assistant, source.assistant_id)
        other = Assistant(
            workspace_id=source.workspace_id,
            name="Другой получатель рекомендации",
            system_prompt="Помоги собеседнику",
            voice=assistant.voice,
            first_message_mode=assistant.first_message_mode,
            recording_enabled=False,
            enhanced_system_prompt=build_enhanced_prompt("Помоги собеседнику", [private_text]),
        )
        db.add(other)
        await db.flush()
        for assistant_id, status in (
            (assistant.id, AssistantGuidelineStatusEnum.ACTIVE),
            (assistant.id, AssistantGuidelineStatusEnum.REVERTED),
            (other.id, AssistantGuidelineStatusEnum.ACTIVE),
        ):
            db.add(
                AssistantGuideline(
                    workspace_id=source.workspace_id,
                    assistant_id=assistant_id,
                    source_call_id=old_source.id,
                    guideline=private_text,
                    reason=private_text,
                    excerpt_turns=[{"speaker": "caller", "text": private_text}],
                    status=status,
                )
            )
        for call_id, text in ((kept_source.id, kept_text), (None, legacy_text)):
            db.add(
                AssistantGuideline(
                    workspace_id=source.workspace_id,
                    assistant_id=assistant.id,
                    source_call_id=call_id,
                    guideline=text,
                    reason="Сохранённый урок",
                    excerpt_turns=[],
                    status=AssistantGuidelineStatusEnum.ACTIVE,
                )
            )
        assistant.enhanced_system_prompt = build_enhanced_prompt(
            assistant.system_prompt, [private_text, kept_text, legacy_text]
        )
        await db.commit()
        other_id = other.id

    reflection = ReflectionResult(
        lapse_turn=2,
        guidelines=[Guideline(guideline=candidate_text, reason=private_text, excerpt_turn_indices=[1, 2])],
    )
    held, release, waiting = asyncio.Event(), asyncio.Event(), asyncio.Event()
    pids = {}

    async def run(learning):
        async with db_context() as db:
            if learning:
                await db.get(Assistant, source.assistant_id)
            execute = db.execute
            intercepted = False

            async def workspace_barrier(statement, *args, **kwargs):
                nonlocal intercepted
                is_lock = (
                    not intercepted
                    and isinstance(statement, Select)
                    and statement._for_update_arg is not None
                    and any(column.table.name == "workspaces" for column in statement.selected_columns)
                )
                if is_lock:
                    intercepted = True
                    pids[learning] = (await execute(select(func.pg_backend_pid()))).scalar_one()
                    if learning != learning_first:
                        waiting.set()
                result = await execute(statement, *args, **kwargs)
                if is_lock and learning == learning_first:
                    held.set()
                    await release.wait()
                return result

            monkeypatch.setattr(db, "execute", workspace_barrier)
            if learning:
                return await AssistantService(db).apply_guidelines(
                    source.assistant_id,
                    source.workspace_id,
                    source.id,
                    reflection,
                    transcript,
                )
            if phone_erasure:
                return (await ComplianceService(db).erase_by_phone(phone, source.workspace_id)).calls_deleted
            return await RetentionService(db).purge_calls_before(utcnow() - timedelta(days=365), source.workspace_id)

    async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
        first = tasks.create_task(run(learning_first))
        try:
            await held.wait()
            second = tasks.create_task(run(not learning_first))
            await waiting.wait()
            assert pids[True] != pids[False]
            async with db_context() as observer:
                while pids[learning_first] not in await observer.scalar(
                    select(func.pg_blocking_pids(pids[not learning_first]))
                ):
                    await asyncio.sleep(0.01)
            assert not second.done()
        finally:
            release.set()
    learned = first.result() if learning_first else second.result()
    erased = second.result() if learning_first else first.result()
    assert learned == (1 if learning_first else 0)
    assert erased == 2
    async with db_context() as db:
        assert await db.scalar(select(Call.id).where(Call.id.in_([source.id, old_source.id]))) is None
        assert await db.get(Call, kept_source.id) is not None
        remaining = list(
            await db.scalars(select(AssistantGuideline).where(AssistantGuideline.workspace_id == source.workspace_id))
        )
        assert {(row.source_call_id, row.guideline) for row in remaining} == {
            (kept_source.id, kept_text),
            (None, legacy_text),
        }
        assert len(remaining) == 2
        assistant = await db.get(Assistant, source.assistant_id)
        expected = build_enhanced_prompt(
            assistant.system_prompt,
            [row.guideline for row in sorted(remaining, key=lambda row: (row.created_at, row.id))],
        )
        assert assistant.enhanced_system_prompt == expected
        assert private_text not in expected
        config = await CallService(db).load_assistant_config(assistant.id, assistant.workspace_id)
        assert config.raw_system_prompt == expected
        other = await db.get(Assistant, other_id)
        assert other.enhanced_system_prompt is None
        config = await CallService(db).load_assistant_config(other.id, other.workspace_id)
        assert config.raw_system_prompt == other.system_prompt
