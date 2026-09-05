import io
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import openpyxl
import pytest
from sqlalchemy import select

from src.ai.agents.reflection_agent import ExcerptTurn, Guideline, ReflectionResult
from src.ai.self_improve import MAX_ACTIVE_GUIDELINES, ReflectionRunResult
from src.enums.assistant import AssistantGuidelineStatusEnum
from src.enums.telephony import CallOutcomeEnum, ExcerptSpeakerEnum, SentimentEnum, SpeakerEnum
from src.models.assistant_guideline import AssistantGuideline
from src.models.message import Message
from src.taskiq.tasks.reflection import MAX_KNOWLEDGE_CHARS, _knowledge_excerpt, reflect_on_call_task


def _make_guideline(text: str = "Подтверди номер телефона перед завершением звонка."):
    return Guideline(
        guideline=text,
        reason="Клиент был расстроен, что номер не уточнили.",
        excerpt_turns=[ExcerptTurn(speaker=ExcerptSpeakerEnum.CALLER, text="Вы мой номер даже не записали!")],
    )


async def _add_conversation(db_session, call_id):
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


async def test_a_handed_off_call_teaches_nobody_rather_than_teaching_the_wrong_assistant(
    db_session,
    create_assistant,
    create_call,
):
    assistant = await create_assistant(self_improve_enabled=True)
    call = await create_call(assistant_id=assistant.id)
    call.assistant_config_history = [
        {"assistant_id": str(assistant.id), "name": "Ресепшн", "config": {}},
        {"assistant_id": str(uuid4()), "name": "Ирина", "config": {}},
    ]
    await db_session.commit()

    result = await reflect_on_call_task(str(call.id))

    assert result["reason"] == "handed_off"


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

    mock_result = ReflectionRunResult(
        output=ReflectionResult(lapse="Не могу сказать, свяжитесь с нами позже.", guidelines=[_make_guideline()]),
        reflection_usage=None,
        dedup_usage=None,
    )
    with patch(
        "src.taskiq.tasks.reflection.run_reflection",
        new=AsyncMock(return_value=mock_result),
    ):
        result = await reflect_on_call_task(str(call.id))

    assert result["status"] == "completed"
    assert result["guidelines_created"] == 1
    learned = (
        await db_session.execute(select(AssistantGuideline).where(AssistantGuideline.source_call_id == call.id))
    ).scalar_one()
    assert learned.excerpt_turns == [{"speaker": "caller", "text": "Вы мой номер даже не записали!"}]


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
        excerpt_turns=[{"speaker": "caller", "text": "Вы мой номер даже не записали!"}],
        status=AssistantGuidelineStatusEnum.ACTIVE,
    )
    db_session.add(existing)
    await db_session.commit()

    mock_result = ReflectionRunResult(
        output=ReflectionResult(
            lapse="Не могу сказать, свяжитесь с нами позже.",
            guidelines=[_make_guideline("Подтверди номер телефона перед завершением звонка.")],
        ),
        reflection_usage=None,
        dedup_usage=None,
    )
    with patch(
        "src.taskiq.tasks.reflection.run_reflection",
        new=AsyncMock(return_value=mock_result),
    ):
        result = await reflect_on_call_task(str(call.id))

    assert result["status"] == "completed"
    assert result["guidelines_created"] == 0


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
                excerpt_turns=[{"speaker": "caller", "text": "Вы мой номер даже не записали!"}],
                status=AssistantGuidelineStatusEnum.ACTIVE,
            )
        )
    await db_session.commit()

    result = await reflect_on_call_task(str(call.id))
    assert result["status"] == "skipped"
    assert "capacity" in result.get("reason", "").lower()


def _price_xlsx() -> bytes:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Прайс"
    sheet.append(["Услуга", "Цена, ₽"])
    sheet.append(["Окрашивание в один тон", 4500])
    sheet.append(["Женская стрижка", 1500])
    sheet.append(["Уточнение", "краска в стоимость НЕ входит, от 1200 ₽ дополнительно за упаковку"])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


async def test_a_spreadsheet_knowledge_base_reaches_the_learner_as_facts():
    with patch("src.taskiq.tasks.reflection.get_file", AsyncMock(return_value=_price_xlsx())):
        excerpt = await _knowledge_excerpt(["knowledge/ws/doc/прайс.xlsx"])

    assert "4500" in excerpt
    assert "краска в стоимость НЕ входит" in excerpt


async def test_a_text_knowledge_base_is_unchanged_by_the_extraction_fallback():
    with patch("src.taskiq.tasks.reflection.get_file", AsyncMock(return_value="Стрижка 1500 ₽.".encode())):
        excerpt = await _knowledge_excerpt(["knowledge/ws/doc/прайс.md"])

    assert excerpt == "Стрижка 1500 ₽."


async def test_a_knowledge_file_that_cannot_be_read_contributes_nothing():
    with patch("src.taskiq.tasks.reflection.get_file", AsyncMock(return_value=b"\xff\xfe\x00broken")):
        excerpt = await _knowledge_excerpt(["knowledge/ws/doc/скан.pdf"])

    assert excerpt == ""


async def test_the_learner_never_sees_more_than_its_budget():
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    for index in range(4000):
        sheet.append([f"Услуга {index}", 1000 + index])
    buffer = io.BytesIO()
    workbook.save(buffer)

    with patch("src.taskiq.tasks.reflection.get_file", AsyncMock(return_value=buffer.getvalue())):
        excerpt = await _knowledge_excerpt(["knowledge/ws/doc/большой.xlsx"])

    assert len(excerpt) <= MAX_KNOWLEDGE_CHARS
