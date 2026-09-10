from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from src.enums.assistant import BuiltinToolEnum, FirstMessageModeEnum, YandexAmpluaEnum, YandexVoiceEnum
from src.enums.telephony import CallStatusEnum, SentimentEnum
from src.infrastructure.db import db_context
from src.models.assistant import Assistant, assistant_knowledge_documents
from src.models.knowledge_document import KnowledgeDocument
from src.schemas.assistant import AssistantCreate, AssistantUpdate
from src.services.assistant import AssistantService
from src.services.knowledge import KnowledgeService
from src.services.knowledge_backends import FakeKnowledgeBackend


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
        voice=YandexVoiceEnum.DASHA,
        first_message="Hello!",
        first_message_mode="assistant-speaks-first",
    )

    assistant = await assistant_service.create_assistant(data, test_user.workspace_id)

    # Assert ALL fields are set correctly.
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
    update_data = AssistantUpdate(name="Updated", voice=YandexVoiceEnum.DASHA)

    updated = await assistant_service.update_assistant(assistant.id, update_data, test_user.workspace_id)

    assert updated is not None
    assert updated.name == "Updated"
    assert updated.voice == YandexVoiceEnum.DASHA


async def test_update_assistant_not_found(db_session, test_user):
    assistant_service = AssistantService(db_session)
    update_data = AssistantUpdate(name="Updated")

    updated = await assistant_service.update_assistant(uuid4(), update_data, test_user.workspace_id)

    assert updated is None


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
    await create_assistant(voice="marina")
    await create_assistant(voice="dasha")
    await create_assistant(voice="marina")

    results, total = await assistant_service.list_assistants(test_user.workspace_id, voice="marina")

    assert total == 2
    assert all(a.voice == "marina" for a in results)


async def test_list_assistants_filter_combined(db_session, create_assistant, test_user):
    assistant_service = AssistantService(db_session)
    await create_assistant(name="Sales Bot", voice="marina")
    await create_assistant(name="Support Bot", voice="dasha")
    await create_assistant(name="Sales Agent", voice="marina")

    results, total = await assistant_service.list_assistants(test_user.workspace_id, search="Sales", voice="marina")

    assert total == 2
    assert all("Sales" in a.name and a.voice == "marina" for a in results)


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
        voice=YandexVoiceEnum.DASHA,
        first_message_mode=FirstMessageModeEnum.USER_SPEAKS_FIRST,
        recording_enabled=True,
        recording_consent_message="This call is recorded.",
        enabled_integration_connection_ids=[connection_id],
    )

    assistant = await assistant_service.create_assistant(data, test_user.workspace_id)

    assert assistant is not None
    assert assistant.enabled_integration_connection_ids == [str(connection_id)]
    # Every element must be a plain string — no UUID objects leaking into JSONB.
    assert all(isinstance(cid, str) for cid in assistant.enabled_integration_connection_ids)


async def test_update_assistant_coerces_integration_allowlist_uuids(test_user, db_session):
    assistant_service = AssistantService(db_session)
    data = AssistantCreate(
        name="Update Allowlist Bot",
        system_prompt="You are a test bot.",
        voice=YandexVoiceEnum.DASHA,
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
        voice=YandexVoiceEnum.DASHA,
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
        voice=YandexVoiceEnum.DASHA,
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

    # Good assistant: 4 completed, 1 error = 80% success rate.
    for _ in range(4):
        await create_call(assistant_id=good_assistant.id, status=CallStatusEnum.COMPLETED)
    await create_call(assistant_id=good_assistant.id, status=CallStatusEnum.ERROR)

    # Bad assistant: 2 completed, 2 error = 50% success rate.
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

    # Fast assistant: avg 30 seconds.
    for _ in range(3):
        await create_call(assistant_id=fast_assistant.id, status=CallStatusEnum.COMPLETED, duration=30)

    # Slow assistant: avg 120 seconds.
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

    # Cheap assistant: avg 500 kopecks (= 5.00 ₽) per call.
    for _ in range(3):
        await create_call(assistant_id=cheap_assistant.id, status=CallStatusEnum.COMPLETED, billed_cost=500)

    # Expensive assistant: avg 5000 kopecks (= 50.00 ₽) per call.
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

    # Busy assistant: 10 calls.
    for _ in range(10):
        await create_call(assistant_id=busy_assistant.id, status=CallStatusEnum.COMPLETED)

    # Quiet assistant: 2 calls.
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

    # 2 completed, 3 errors = 40% success rate.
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

    # 5 calls with 2 negative sentiments = 40% negative ratio.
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

    # Should be flagged due to high negative sentiment even with 100% completion.
    assert result.needs_attention is not None
    assert result.needs_attention.assistant_id == negative_assistant.id


async def test_get_leaderboard_with_period_filter(create_assistant, create_call, test_user, db_session):
    assistant_service = AssistantService(db_session)
    assistant = await create_assistant(name="Filtered Assistant")

    # Create 3 recent calls (within 7 days).
    for _ in range(3):
        await create_call(assistant_id=assistant.id, status=CallStatusEnum.COMPLETED)

    await db_session.commit()

    # All time should include all calls.
    result_all = await assistant_service.get_leaderboard(test_user.workspace_id, days=0)
    assert result_all.total_calls == 3

    # 7 days should include recent calls.
    result_7d = await assistant_service.get_leaderboard(test_user.workspace_id, days=7)
    assert result_7d.total_calls == 3


async def test_get_leaderboard_min_calls_threshold(create_assistant, create_call, test_user, db_session):
    assistant_service = AssistantService(db_session)
    few_calls_assistant = await create_assistant(name="Few Calls")
    many_calls_assistant = await create_assistant(name="Many Calls")

    # Few calls assistant: 2 calls (below threshold), 100% success.
    for _ in range(2):
        await create_call(assistant_id=few_calls_assistant.id, status=CallStatusEnum.COMPLETED)

    # Many calls assistant: 4 calls, 75% success.
    for _ in range(3):
        await create_call(assistant_id=many_calls_assistant.id, status=CallStatusEnum.COMPLETED)
    await create_call(assistant_id=many_calls_assistant.id, status=CallStatusEnum.ERROR)

    await db_session.commit()

    result = await assistant_service.get_leaderboard(test_user.workspace_id, days=0)

    # Top performer should be many_calls_assistant (75%) not few_calls_assistant (100% but only 2 calls).
    assert result.top_performer is not None
    assert result.top_performer.assistant_id == many_calls_assistant.id


async def test_get_leaderboard_workspace_isolation(create_assistant, create_call, create_test_user, db_session):
    assistant_service = AssistantService(db_session)
    user1 = await create_test_user()
    user2 = await create_test_user()

    assistant1 = await create_assistant(owner=user1, name="User1 Assistant")
    assistant2 = await create_assistant(owner=user2, name="User2 Assistant")

    # Create calls for each workspace.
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

    # Fast: 45 seconds average.
    for _ in range(3):
        await create_call(assistant_id=fast_assistant.id, status=CallStatusEnum.COMPLETED, duration=45)

    # Medium: 90 seconds (1m 30s) average.
    for _ in range(3):
        await create_call(assistant_id=medium_assistant.id, status=CallStatusEnum.COMPLETED, duration=90)

    await db_session.commit()

    result = await assistant_service.get_leaderboard(test_user.workspace_id, days=0)

    # Fastest should be the 45s one.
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

    # First assign, then clear.
    await assistant_service._sync_knowledge_documents(assistant, [doc.id], test_user.workspace_id)
    assert len(assistant.knowledge_documents) == 1

    await assistant_service._sync_knowledge_documents(assistant, [], test_user.workspace_id)
    assert assistant.knowledge_documents == []


async def test_update_system_prompt_clears_enhanced_prompt(db_session, create_assistant, test_user):
    assistant_service = AssistantService(db_session)
    assistant = await create_assistant()

    # Simulate an existing enhanced prompt.
    assistant.enhanced_system_prompt = "Enhanced version of the prompt."
    assistant.self_improve_enabled = True
    await db_session.commit()

    # Update system_prompt → should clear enhanced_system_prompt.
    update_data = AssistantUpdate(system_prompt="New system prompt.")
    updated = await assistant_service.update_assistant(assistant.id, update_data, test_user.workspace_id)

    assert updated is not None
    assert updated.system_prompt == "New system prompt."
    assert updated.enhanced_system_prompt is None


async def test_disabling_self_improve_preserves_enhanced_prompt(db_session, create_assistant, test_user):
    assistant_service = AssistantService(db_session)
    assistant = await create_assistant()

    # Simulate an existing enhanced prompt.
    assistant.enhanced_system_prompt = "Enhanced version."
    assistant.self_improve_enabled = True
    await db_session.commit()

    # Disable self-improve → should keep enhanced_system_prompt (freeze, not reset).
    update_data = AssistantUpdate(self_improve_enabled=False)
    updated = await assistant_service.update_assistant(assistant.id, update_data, test_user.workspace_id)

    assert updated is not None
    assert updated.self_improve_enabled is False
    assert updated.enhanced_system_prompt == "Enhanced version."


async def test_unrelated_update_preserves_enhanced_prompt(db_session, create_assistant, test_user):
    assistant_service = AssistantService(db_session)
    assistant = await create_assistant()

    # Simulate an existing enhanced prompt.
    assistant.enhanced_system_prompt = "Enhanced version."
    assistant.self_improve_enabled = True
    await db_session.commit()

    # Update only name → enhanced_system_prompt should survive.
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
    await knowledge_service.process_document(doc, b"content")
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

    # The store should be gone from the fake backend's state, mirroring Yandex delete_store().
    assert not FakeKnowledgeBackend._store_path(store_id).exists()


async def test_update_knowledge_documents_enqueues_attach_task_and_commits_m2m(
    db_session,
    create_assistant,
    create_knowledge_document,
    test_user,
):
    # Adds are deferred to background task so PATCH /assistants returns fast.
    # M2M edge must commit synchronously; attach task picks it up asynchronously.
    knowledge_service = KnowledgeService(db_session)
    doc = await create_knowledge_document(content_type="text/plain")
    await knowledge_service.process_document(doc, b"content")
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
    # If the broker is unreachable, PATCH /assistants must still succeed —
    # M2M commits, reconciler repairs the missed attach on the next 30-min sweep.
    knowledge_service = KnowledgeService(db_session)
    doc = await create_knowledge_document(content_type="text/plain")
    await knowledge_service.process_document(doc, b"content")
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
    # Pre-populate source.vector_store_id to ensure the clone path doesn't accidentally copy it.
    source.vector_store_id = "fake-vs-source-stub"
    await db_session.commit()

    assistant_service = AssistantService(db_session)
    clone = await assistant_service.clone_assistant(source.id, test_user.workspace_id)

    assert clone is not None
    assert clone.id != source.id
    # Without linked docs, the clone gets no store (lazy creation only on first attach).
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
            AssistantUpdate(voice=YandexVoiceEnum.JULIA, amplua=YandexAmpluaEnum.EVIL),
            test_user.workspace_id,
        )


async def test_changing_only_the_voice_is_judged_against_the_stored_amplua(db_session, create_assistant, test_user):
    service = AssistantService(db_session)
    assistant = await create_assistant(voice=YandexVoiceEnum.JANE, amplua=YandexAmpluaEnum.EVIL)

    with pytest.raises(ValueError):
        await service.update_assistant(
            assistant.id,
            AssistantUpdate(voice=YandexVoiceEnum.JULIA),
            test_user.workspace_id,
        )

    updated = await service.update_assistant(
        assistant.id,
        AssistantUpdate(voice=YandexVoiceEnum.OMAZH),
        test_user.workspace_id,
    )
    assert updated is not None
    assert updated.voice == YandexVoiceEnum.OMAZH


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
    assert refreshed.voice == "marina"
