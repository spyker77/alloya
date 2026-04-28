from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from src.ai.agents.reflection_agent import Guideline, ReflectionResult
from src.ai.self_improve import MAX_ACTIVE_GUIDELINES
from src.enums.assistant import AssistantGuidelineStatusEnum
from src.enums.telephony import CallOutcomeEnum, SentimentEnum, SpeakerEnum
from src.models.assistant_guideline import AssistantGuideline
from src.models.message import Message
from src.taskiq.tasks.reflection import reflect_on_call_task


def _make_guideline(text: str = "Подтверди номер телефона перед завершением звонка."):
    return Guideline(
        guideline=text,
        reason="Клиент был расстроен, что номер не уточнили.",
        transcript_excerpt="Собеседник: Вы мой номер даже не записали! Ассистент: ...",
    )


async def _add_conversation(db_session, call_id):
    """Add two messages (caller + assistant) so should_reflect returns True."""
    db_session.add(
        Message(
            call_id=call_id,
            speaker=SpeakerEnum.CALLER,
            content="Здравствуйте, я хочу записаться.",
            sequence=0,
        )
    )
    db_session.add(
        Message(
            call_id=call_id,
            speaker=SpeakerEnum.ASSISTANT,
            content="Конечно, на какое время?",
            sequence=1,
        )
    )


# Happy path


async def test_reflect_creates_guidelines_on_learnable_call(db_session, test_user, create_assistant, create_call):
    assistant = await create_assistant(self_improve_enabled=True, system_prompt="Ты помощник.")
    call = await create_call(
        owner=test_user,
        assistant_id=assistant.id,
        outcome=CallOutcomeEnum.UNRESOLVED,
        outcome_summary="Клиент отказался от услуги",
        sentiment=SentimentEnum.NEGATIVE,
        sentiment_score=-0.6,
    )
    await _add_conversation(db_session, call.id)
    await db_session.commit()

    mock_result = ReflectionResult(guidelines=[_make_guideline()])
    with patch(
        "src.taskiq.tasks.reflection.run_reflection",
        new=AsyncMock(return_value=(mock_result, None)),
    ):
        result = await reflect_on_call_task(str(call.id))

    assert result["status"] == "completed"
    assert result["guidelines_created"] == 1


# Guardrails


async def test_reflect_skips_when_self_improve_disabled(db_session, test_user, create_assistant, create_call):
    assistant = await create_assistant(self_improve_enabled=False)
    call = await create_call(owner=test_user, assistant_id=assistant.id, outcome=CallOutcomeEnum.UNRESOLVED)
    await _add_conversation(db_session, call.id)
    await db_session.commit()

    result = await reflect_on_call_task(str(call.id))
    assert result["status"] == "skipped"
    assert "self_improve_disabled" in result.get("reason", "")


@pytest.mark.parametrize(
    "outcome",
    [CallOutcomeEnum.RESOLVED, CallOutcomeEnum.NO_CONNECTION, CallOutcomeEnum.ERROR],
)
async def test_reflect_skips_non_learnable_outcomes(db_session, test_user, create_assistant, create_call, outcome):
    assistant = await create_assistant(self_improve_enabled=True)
    call = await create_call(
        owner=test_user,
        assistant_id=assistant.id,
        outcome=outcome,
        sentiment=SentimentEnum.NEUTRAL,
        sentiment_score=0.0,
    )
    await _add_conversation(db_session, call.id)
    await db_session.commit()

    result = await reflect_on_call_task(str(call.id))
    assert result["status"] == "skipped"


async def test_reflect_returns_skipped_when_call_not_found(db_session):
    result = await reflect_on_call_task(str(uuid4()))
    assert result["status"] == "skipped"
    assert "call_not_found" in result.get("reason", "")


# Dedup


async def test_reflect_deduplicates_against_existing_guidelines(db_session, test_user, create_assistant, create_call):
    assistant = await create_assistant(self_improve_enabled=True, system_prompt="Ты помощник.")
    call = await create_call(
        owner=test_user,
        assistant_id=assistant.id,
        outcome=CallOutcomeEnum.UNRESOLVED,
        sentiment=SentimentEnum.NEGATIVE,
        sentiment_score=-0.5,
    )
    await _add_conversation(db_session, call.id)
    # Pre-existing guideline with the same normalized text (no trailing period).
    existing = AssistantGuideline(
        workspace_id=test_user.workspace_id,
        assistant_id=assistant.id,
        guideline="Подтверди номер телефона перед завершением звонка",
        reason="Ранее распознанный паттерн.",
        transcript_excerpt="Собеседник: ... Ассистент: ...",
        status=AssistantGuidelineStatusEnum.ACTIVE,
    )
    db_session.add(existing)
    await db_session.commit()

    mock_result = ReflectionResult(guidelines=[_make_guideline("Подтверди номер телефона перед завершением звонка.")])
    with patch(
        "src.taskiq.tasks.reflection.run_reflection",
        new=AsyncMock(return_value=(mock_result, None)),
    ):
        result = await reflect_on_call_task(str(call.id))

    assert result["status"] == "completed"
    assert result["guidelines_created"] == 0


# Capacity


async def test_reflect_skips_when_at_capacity(db_session, test_user, create_assistant, create_call):
    assistant = await create_assistant(self_improve_enabled=True)
    call = await create_call(
        owner=test_user,
        assistant_id=assistant.id,
        outcome=CallOutcomeEnum.UNRESOLVED,
        sentiment=SentimentEnum.NEGATIVE,
        sentiment_score=-0.5,
    )
    await _add_conversation(db_session, call.id)
    # Fill up to capacity with active guidelines.
    for i in range(MAX_ACTIVE_GUIDELINES):
        db_session.add(
            AssistantGuideline(
                workspace_id=test_user.workspace_id,
                assistant_id=assistant.id,
                guideline=f"Existing guideline number {i} with enough length.",
                reason="Pre-existing.",
                transcript_excerpt="Собеседник: ... Ассистент: ...",
                status=AssistantGuidelineStatusEnum.ACTIVE,
            )
        )
    await db_session.commit()

    result = await reflect_on_call_task(str(call.id))
    assert result["status"] == "skipped"
    assert "capacity" in result.get("reason", "").lower()
