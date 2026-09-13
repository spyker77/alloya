from contextlib import asynccontextmanager
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import text as sa_text
from sqlalchemy import update as sa_update

from src.enums.compliance import ExternalObjectKindEnum
from src.enums.knowledge import KnowledgeDocumentStatusEnum
from src.enums.telephony import (
    CallSessionStatusEnum,
    CallStatusEnum,
    EndCallReasonEnum,
)
from src.models.assistant import assistant_knowledge_documents
from src.models.call import Call
from src.models.pending_external_deletion import PendingExternalDeletion
from src.services.call import CALL_NEVER_CONNECTED
from src.services.call_session import STALE_THRESHOLD_SECONDS
from src.services.compliance import EXTERNAL_DELETION_ALERT_AFTER_ATTEMPTS
from src.services.knowledge import KnowledgeService
from src.taskiq.tasks.maintenance import (
    ENUM_COLUMN_FLOOR,
    cleanup_stale_call_sessions_task,
    cleanup_stale_knowledge_documents_task,
    enum_columns,
    reap_stuck_processing_calls_task,
    reconcile_assistant_vector_stores_task,
    reconcile_telephony_costs_task,
    retry_pending_external_deletions_task,
    validate_enum_storage_task,
)
from src.utils.time_utils import utcnow


@pytest.mark.parametrize("stale_count", [0, 3], ids=["none_stale", "some_stale"])
async def test_cleanup_stale_call_sessions_task_success(db_session, stale_count):
    with patch("src.taskiq.tasks.maintenance.CallSessionService") as mock_service_class:
        mock_service = MagicMock()
        mock_service.cleanup_stale_sessions = AsyncMock(return_value=stale_count)
        mock_service_class.return_value = mock_service

        result = await cleanup_stale_call_sessions_task()

    assert result["stale_sessions_cleaned"] == stale_count


async def test_cleanup_stale_call_sessions_task_exception(db_session):
    with patch("src.taskiq.tasks.maintenance.CallSessionService") as mock_service_class:
        mock_service = MagicMock()
        mock_service.cleanup_stale_sessions = AsyncMock(side_effect=Exception("DB timeout"))
        mock_service_class.return_value = mock_service

        result = await cleanup_stale_call_sessions_task()

    assert result["status"] == "error"
    assert "DB timeout" in result["message"]


@pytest.mark.parametrize(
    "return_value,side_effect,expected",
    [
        ({"reconciled": 5}, None, {"reconciled": 5}),
        (None, Exception("Telephony API down"), {"status": "error"}),
    ],
    ids=["success", "exception"],
)
async def test_reconcile_telephony_costs_task(return_value, side_effect, expected):
    with patch("src.taskiq.tasks.maintenance.TelephonyCostReconciler") as mock_cls:
        mock_reconciler = MagicMock()
        if side_effect:
            mock_reconciler.reconcile = AsyncMock(side_effect=side_effect)
        else:
            mock_reconciler.reconcile = AsyncMock(return_value=return_value)
        mock_cls.return_value = mock_reconciler

        result = await reconcile_telephony_costs_task()

    if side_effect:
        assert result["status"] == "error"
        assert str(side_effect) in result["message"]
    else:
        assert result == expected


async def test_cleanup_stale_knowledge_documents_reaps_old_processing(db_session, create_knowledge_document):
    # Doc stuck in PROCESSING past the threshold with NULL file_id should be marked FAILED.
    doc = await create_knowledge_document(content_type="text/plain", status=KnowledgeDocumentStatusEnum.PROCESSING)
    doc.created_at = utcnow() - timedelta(minutes=30)
    doc.vector_store_file_id = None
    await db_session.commit()

    result = await cleanup_stale_knowledge_documents_task()

    assert result["stale_docs_reaped"] == 1
    await db_session.refresh(doc)
    assert doc.status == KnowledgeDocumentStatusEnum.FAILED
    assert doc.error_message and "timed out" in doc.error_message


async def test_cleanup_stale_skips_recent_processing(db_session, create_knowledge_document):
    # Recently-created PROCESSING doc should be left alone (still in flight).
    doc = await create_knowledge_document(content_type="text/plain", status=KnowledgeDocumentStatusEnum.PROCESSING)
    await db_session.commit()

    result = await cleanup_stale_knowledge_documents_task()

    assert result["stale_docs_reaped"] == 0
    await db_session.refresh(doc)
    assert doc.status == KnowledgeDocumentStatusEnum.PROCESSING


async def test_cleanup_stale_skips_processing_with_file_id(db_session, create_knowledge_document):
    # If the upload phase committed a file_id, retry can complete the index — don't reap.
    doc = await create_knowledge_document(content_type="text/plain", status=KnowledgeDocumentStatusEnum.PROCESSING)
    doc.created_at = utcnow() - timedelta(minutes=30)
    doc.vector_store_file_id = "file-uploaded-but-not-indexed"
    await db_session.commit()

    result = await cleanup_stale_knowledge_documents_task()

    assert result["stale_docs_reaped"] == 0
    await db_session.refresh(doc)
    assert doc.status == KnowledgeDocumentStatusEnum.PROCESSING


async def _age_call(db_session, call_id, minutes):
    await db_session.execute(
        sa_update(Call).where(Call.id == call_id).values(updated_at=utcnow() - timedelta(minutes=minutes))
    )
    await db_session.commit()


async def test_enum_validator_reports_a_value_the_orm_cannot_read(db_session, create_call):
    call = await create_call(status=CallStatusEnum.COMPLETED)
    await db_session.execute(
        sa_text("UPDATE calls SET end_call_reason = 'silence_timeout' WHERE id = :id"),
        {"id": str(call.id)},
    )
    await db_session.commit()

    result = await validate_enum_storage_task()

    assert any("calls.end_call_reason='silence_timeout' (1 rows)" in f for f in result["invalid_enum_values"])

    await db_session.execute(
        sa_text("UPDATE calls SET end_call_reason = 'SILENCE_TIMEOUT' WHERE id = :id"),
        {"id": str(call.id)},
    )
    await db_session.commit()


async def test_enum_validator_refuses_a_verdict_when_its_population_shrinks(monkeypatch, db_session):
    monkeypatch.setattr("src.taskiq.tasks.maintenance.enum_columns", lambda: [])

    result = await validate_enum_storage_task()

    assert result["verdict"] == "refused"
    assert result["scanned_columns"] == 0


async def test_enum_validator_actually_scans_the_whole_schema():
    scanned = enum_columns()

    assert len(scanned) >= ENUM_COLUMN_FLOOR
    assert {"calls", "call_sessions"} <= {table for table, _ in scanned}


async def test_enum_validator_is_silent_on_healthy_storage(db_session, create_call):
    await create_call(status=CallStatusEnum.COMPLETED)
    await db_session.commit()

    result = await validate_enum_storage_task()

    assert result["invalid_enum_values"] == []


async def test_reap_marks_abandoned_processing_call_as_error(db_session, create_call):
    call = await create_call(status=CallStatusEnum.PROCESSING)
    await _age_call(db_session, call.id, 31)

    result = await reap_stuck_processing_calls_task()

    assert result["stuck_calls_reaped"] == 1
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.ERROR
    assert call.error == CALL_NEVER_CONNECTED
    assert call.ended_at is not None


async def test_reap_skips_recent_processing_call(db_session, create_call):
    call = await create_call(status=CallStatusEnum.PROCESSING)

    result = await reap_stuck_processing_calls_task()

    assert result["stuck_calls_reaped"] == 0
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.PROCESSING


async def test_reap_never_touches_a_live_call_with_active_session(
    db_session,
    create_call,
    create_phone_number,
    create_call_session,
):
    phone = await create_phone_number(phone_number="+74950000001")
    call = await create_call(status=CallStatusEnum.PROCESSING)
    await create_call_session(
        call_id=call.id,
        phone_number_id=phone.id,
        workspace_id=call.workspace_id,
        status=CallSessionStatusEnum.ACTIVE,
    )
    await db_session.commit()
    await _age_call(db_session, call.id, 120)

    result = await reap_stuck_processing_calls_task()

    assert result["stuck_calls_reaped"] == 0
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.PROCESSING


async def test_reap_ignores_terminal_calls(db_session, create_call):
    call = await create_call(status=CallStatusEnum.COMPLETED)
    await _age_call(db_session, call.id, 120)

    result = await reap_stuck_processing_calls_task()

    assert result["stuck_calls_reaped"] == 0
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.COMPLETED


async def test_reconcile_attaches_missing_files_when_link_errored_earlier(
    db_session,
    create_assistant,
    create_knowledge_document,
):
    service = KnowledgeService(db_session)
    doc = await create_knowledge_document(status=KnowledgeDocumentStatusEnum.READY, content_type="text/plain")
    await service.process_document(doc, b"content")
    assistant = await create_assistant()
    # Simulate silent-failure state: M2M wired but Yandex never attached.
    await db_session.execute(
        assistant_knowledge_documents.insert().values(assistant_id=assistant.id, knowledge_document_id=doc.id)
    )
    await db_session.commit()
    assert assistant.vector_store_id is None

    @asynccontextmanager
    async def _scope():
        yield db_session

    with patch("src.taskiq.tasks.maintenance.db_context", side_effect=_scope):
        result = await reconcile_assistant_vector_stores_task()

    assert result["assistants_repaired"] == 1
    assert result["files_attached"] == 1
    await db_session.refresh(assistant)
    assert assistant.vector_store_id is not None


async def test_stale_session_task_terminalizes_a_wedged_call_long_before_the_reaper(
    db_session,
    create_call,
    create_phone_number,
    create_call_session,
    test_user,
):
    phone = await create_phone_number()
    call = await create_call(status=CallStatusEnum.PROCESSING, phone_number_id=phone.id, started_at=None)
    await create_call_session(
        call_id=call.id,
        phone_number_id=phone.id,
        workspace_id=test_user.workspace_id,
        last_heartbeat_at=utcnow() - timedelta(seconds=STALE_THRESHOLD_SECONDS + 10),
    )
    await db_session.commit()

    assert (await reap_stuck_processing_calls_task())["stuck_calls_reaped"] == 0

    result = await cleanup_stale_call_sessions_task()

    assert result["stale_sessions_cleaned"] == 1
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.ERROR
    assert call.end_call_reason == EndCallReasonEnum.HEARTBEAT_TIMEOUT


async def test_stale_session_task_keeps_the_duration_of_a_call_that_did_connect(
    db_session,
    create_call,
    create_phone_number,
    create_call_session,
    test_user,
):
    phone = await create_phone_number()
    call = await create_call(
        status=CallStatusEnum.PROCESSING,
        phone_number_id=phone.id,
        started_at=utcnow() - timedelta(seconds=180),
    )
    await create_call_session(
        call_id=call.id,
        phone_number_id=phone.id,
        workspace_id=test_user.workspace_id,
        last_heartbeat_at=utcnow() - timedelta(seconds=STALE_THRESHOLD_SECONDS + 10),
    )
    await db_session.commit()

    await cleanup_stale_call_sessions_task()

    await db_session.refresh(call)
    assert call.status == CallStatusEnum.COMPLETED
    assert 178 <= call.duration <= 185


async def _queued(db_session, reference, attempts=1, due=True, **overrides):
    row = PendingExternalDeletion(
        kind=ExternalObjectKindEnum.STORAGE_OBJECT,
        reference=reference,
        workspace_id=uuid4(),
        attempts=attempts,
        last_error="storage unavailable",
        next_attempt_at=utcnow() - timedelta(minutes=1) if due else utcnow() + timedelta(hours=1),
        **overrides,
    )
    db_session.add(row)
    await db_session.commit()
    return row.id


async def test_a_queued_deletion_that_now_succeeds_leaves_the_queue(db_session, monkeypatch):
    row_id = await _queued(db_session, "recordings/gone.mp3")
    monkeypatch.setattr("src.services.compliance.delete_file", AsyncMock(return_value=True))

    result = await retry_pending_external_deletions_task()

    assert result == {"due": 1, "finished": 1, "failed": 0, "alerted": 0}
    assert await db_session.get(PendingExternalDeletion, row_id) is None


async def test_a_queued_deletion_that_fails_again_backs_off_without_alerting_early(db_session, monkeypatch):
    row_id = await _queued(db_session, "recordings/stuck.mp3", attempts=2)
    monkeypatch.setattr("src.services.compliance.delete_file", AsyncMock(side_effect=RuntimeError("still down")))

    result = await retry_pending_external_deletions_task()

    row = await db_session.get(PendingExternalDeletion, row_id)
    await db_session.refresh(row)
    assert result["failed"] == 1 and result["alerted"] == 0
    assert row.attempts == 3
    assert row.last_error == "still down"
    assert timedelta(minutes=55) < row.next_attempt_at - utcnow() <= timedelta(minutes=60)
    assert row.alerted_at is None


async def test_a_deletion_stuck_for_many_attempts_alerts_ops_exactly_once(db_session, monkeypatch, mock_send_email):
    row_id = await _queued(db_session, "vs-stuck", attempts=EXTERNAL_DELETION_ALERT_AFTER_ATTEMPTS - 1)
    monkeypatch.setattr("src.services.compliance.delete_file", AsyncMock(side_effect=RuntimeError("forbidden")))

    first = await retry_pending_external_deletions_task()
    row = await db_session.get(PendingExternalDeletion, row_id)
    await db_session.refresh(row)
    row.next_attempt_at = utcnow() - timedelta(minutes=1)
    await db_session.commit()
    second = await retry_pending_external_deletions_task()

    assert (first["alerted"], second["alerted"]) == (1, 0)
    assert mock_send_email.await_count == 1
    assert "Не удалось удалить внешние данные" in mock_send_email.await_args.kwargs["subject"]
    html = mock_send_email.await_args.kwargs["html"]
    assert html.count('class="card"') == 1
    assert "vs-stuck" in html and "forbidden" in html
    await db_session.refresh(row)
    assert row.alerted_at is not None


async def test_a_deletion_not_yet_due_is_left_alone(db_session, monkeypatch):
    await _queued(db_session, "recordings/later.mp3", due=False)
    delete = AsyncMock(return_value=True)
    monkeypatch.setattr("src.services.compliance.delete_file", delete)

    result = await retry_pending_external_deletions_task()

    assert result["due"] == 0
    delete.assert_not_awaited()
