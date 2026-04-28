from uuid import uuid4

import pytest

from src.enums.assistant import AssistantGuidelineStatusEnum
from src.models.assistant_guideline import AssistantGuideline
from src.services.assistant_guideline import AssistantGuidelineService, _normalize


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("hello world", "hello world"),
        ("  Hello World  ", "hello world"),
        ("Hello World.", "hello world"),
        ("Hello World...", "hello world"),
        ("Подтверди номер телефона.", "подтверди номер телефона"),
        ("", ""),
        ("   ", ""),
    ],
)
def test_normalize_strips_case_whitespace_and_trailing_periods(raw, expected):
    assert _normalize(raw) == expected


async def _seed_guideline(db_session, assistant, test_user, **overrides):
    data = {
        "workspace_id": test_user.workspace_id,
        "assistant_id": assistant.id,
        "source_call_id": None,
        "guideline": "Подтверди номер телефона, прежде чем завершить звонок.",
        "reason": "Caller asked for callback but we never confirmed the number.",
        "transcript_excerpt": "— Я перезвоню вам.\n— Хорошо, спасибо!",
        "status": AssistantGuidelineStatusEnum.ACTIVE,
    }
    data.update(overrides)
    record = AssistantGuideline(**data)
    db_session.add(record)
    await db_session.flush()
    return record


async def test_list_active_filters_by_status(test_assistant, test_user, db_session):
    await _seed_guideline(db_session, test_assistant, test_user, guideline="A")
    await _seed_guideline(
        db_session, test_assistant, test_user, guideline="B", status=AssistantGuidelineStatusEnum.REVERTED
    )
    await _seed_guideline(
        db_session, test_assistant, test_user, guideline="C", status=AssistantGuidelineStatusEnum.PENDING
    )
    await db_session.commit()

    service = AssistantGuidelineService(db_session)
    active = await service.list_active(test_assistant.id, test_user.workspace_id)

    assert [g.guideline for g in active] == ["A"]


async def test_list_active_orders_by_created_at(test_assistant, test_user, db_session):
    first = await _seed_guideline(db_session, test_assistant, test_user, guideline="first")
    second = await _seed_guideline(db_session, test_assistant, test_user, guideline="second")
    await db_session.commit()

    service = AssistantGuidelineService(db_session)
    active = await service.list_active(test_assistant.id, test_user.workspace_id)

    assert [g.id for g in active] == [first.id, second.id]


async def test_list_active_scopes_to_workspace_and_assistant(test_assistant, test_user, create_assistant, db_session):
    other_assistant = await create_assistant(name="Other")
    await _seed_guideline(db_session, test_assistant, test_user, guideline="mine")
    await _seed_guideline(db_session, other_assistant, test_user, guideline="not mine")
    await db_session.commit()

    service = AssistantGuidelineService(db_session)
    active = await service.list_active(test_assistant.id, test_user.workspace_id)

    assert [g.guideline for g in active] == ["mine"]


async def test_count_active_ignores_non_active(test_assistant, test_user, db_session):
    await _seed_guideline(db_session, test_assistant, test_user, guideline="A")
    await _seed_guideline(db_session, test_assistant, test_user, guideline="B")
    await _seed_guideline(
        db_session, test_assistant, test_user, guideline="C", status=AssistantGuidelineStatusEnum.REVERTED
    )
    await db_session.commit()

    service = AssistantGuidelineService(db_session)
    count = await service.count_active(test_assistant.id, test_user.workspace_id)

    assert count == 2


async def test_count_active_zero_when_none(test_assistant, test_user, db_session):
    service = AssistantGuidelineService(db_session)
    count = await service.count_active(test_assistant.id, test_user.workspace_id)
    assert count == 0


async def test_create_guideline_persists_all_fields(test_assistant, test_call, test_user, db_session):
    await db_session.commit()

    service = AssistantGuidelineService(db_session)
    record = await service.create_guideline(
        workspace_id=test_user.workspace_id,
        assistant_id=test_assistant.id,
        source_call_id=test_call.id,
        guideline="Always greet the caller by name when available.",
        reason="Assistant skipped the greeting in 3/10 reflected calls.",
        transcript_excerpt="[greeting]",
    )

    assert record.id is not None
    assert record.status == AssistantGuidelineStatusEnum.ACTIVE
    assert record.source_call_id == test_call.id
    assert record.workspace_id == test_user.workspace_id
    assert record.assistant_id == test_assistant.id
    assert record.guideline == "Always greet the caller by name when available."
    assert record.reason.startswith("Assistant skipped")


@pytest.mark.parametrize(
    "existing,candidate,is_dupe",
    [
        # Exact match.
        ("Подтверди номер телефона.", "Подтверди номер телефона.", True),
        # Case only.
        ("Подтверди номер телефона.", "ПОДТВЕРДИ НОМЕР ТЕЛЕФОНА.", True),
        # Trailing whitespace + multiple periods.
        ("Подтверди номер телефона.", "  Подтверди номер телефона...  ", True),
        # Distinct guideline.
        ("Подтверди номер телефона.", "Всегда приветствуй клиента по имени.", False),
        # Candidate that normalizes to empty is never a dupe.
        ("Подтверди номер телефона.", "   ", False),
        ("Подтверди номер телефона.", "", False),
    ],
)
async def test_exists_normalized_dedup(existing, candidate, is_dupe, test_assistant, test_user, db_session):
    await _seed_guideline(db_session, test_assistant, test_user, guideline=existing)
    await db_session.commit()

    service = AssistantGuidelineService(db_session)
    assert await service.exists_normalized(test_assistant.id, test_user.workspace_id, candidate) is is_dupe


async def test_exists_normalized_ignores_reverted(test_assistant, test_user, db_session):
    await _seed_guideline(
        db_session,
        test_assistant,
        test_user,
        guideline="Old learning that was rolled back.",
        status=AssistantGuidelineStatusEnum.REVERTED,
    )
    await db_session.commit()

    service = AssistantGuidelineService(db_session)
    assert not await service.exists_normalized(
        test_assistant.id, test_user.workspace_id, "Old learning that was rolled back."
    )


async def test_exists_normalized_scoped_to_assistant(test_assistant, test_user, create_assistant, db_session):
    other_assistant = await create_assistant(name="Other")
    await _seed_guideline(db_session, other_assistant, test_user, guideline="Shared phrase.")
    await db_session.commit()

    service = AssistantGuidelineService(db_session)
    # Not a dupe in ``test_assistant`` scope even though it exists for another assistant.
    assert not await service.exists_normalized(test_assistant.id, test_user.workspace_id, "Shared phrase.")
    # Is a dupe in its own assistant's scope.
    assert await service.exists_normalized(other_assistant.id, test_user.workspace_id, "Shared phrase.")


async def test_exists_normalized_false_when_no_rows(test_assistant, test_user, db_session):
    service = AssistantGuidelineService(db_session)
    assert not await service.exists_normalized(test_assistant.id, test_user.workspace_id, "Anything.")


async def test_exists_normalized_respects_workspace(test_assistant, test_user, db_session):
    await _seed_guideline(db_session, test_assistant, test_user, guideline="Scoped phrase.")
    await db_session.commit()

    service = AssistantGuidelineService(db_session)
    # Different workspace — even with matching assistant id, no dupe.
    other_workspace = uuid4()
    assert not await service.exists_normalized(test_assistant.id, other_workspace, "Scoped phrase.")
