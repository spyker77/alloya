from contextlib import asynccontextmanager
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import update as sa_update

from src.enums.knowledge import KnowledgeDocumentStatusEnum
from src.enums.telephony import (
    CallSessionStatusEnum,
    CallStatusEnum,
    PhoneNumberSourceEnum,
    PhoneNumberStatusEnum,
)
from src.models.assistant import assistant_knowledge_documents
from src.models.call import Call
from src.services.knowledge import KnowledgeService
from src.services.numbers import SipTestResult, UnsupportedCountryError
from src.taskiq.tasks.maintenance import (
    cleanup_stale_call_sessions_task,
    cleanup_stale_knowledge_documents_task,
    healthcheck_byoc_sip_trunks_task,
    reap_stuck_processing_calls_task,
    reconcile_assistant_vector_stores_task,
    reconcile_telephony_costs_task,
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


def _stub_manager(*results: SipTestResult):
    iterator = iter(results)

    class _M:
        async def test_byoc_sip(self, attached):
            return next(iterator)

    return _M()


async def test_healthcheck_records_results_on_each_active_byoc_row(db_session, create_phone_number, monkeypatch):
    active_a = await create_phone_number(
        phone_number="+74951230070",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id="vox-70",
    )
    active_b = await create_phone_number(
        phone_number="+74951230071",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id="vox-71",
    )
    # Excluded: non-BYOC, FAILED, BYOC without resource_id.
    await create_phone_number(
        phone_number="+74951230072",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.ACTIVE,
    )
    await create_phone_number(
        phone_number="+74951230073",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.FAILED,
        sip_provider_resource_id="vox-73",
    )
    await create_phone_number(
        phone_number="+74951230074",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id=None,
    )

    manager = _stub_manager(
        SipTestResult(succeeded=True, latency_ms=42),
        SipTestResult(succeeded=False, reason="SIP 408: Timeout"),
    )
    monkeypatch.setattr("src.taskiq.tasks.maintenance.get_number_manager", lambda _e: manager)

    result = await healthcheck_byoc_sip_trunks_task()

    assert result == {"checked": 2, "ok": 1, "failed": 1, "skipped": 0}

    await db_session.refresh(active_a)
    await db_session.refresh(active_b)
    assert active_a.last_test_result["succeeded"] is True
    assert active_b.last_test_result["succeeded"] is False
    assert "Timeout" in active_b.last_test_result["reason"]


async def test_healthcheck_does_not_auto_transition_on_failure(db_session, create_phone_number, monkeypatch):
    phone = await create_phone_number(
        phone_number="+74951230080",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id="vox-80",
    )
    manager = _stub_manager(SipTestResult(succeeded=False, reason="SIP 401"))
    monkeypatch.setattr("src.taskiq.tasks.maintenance.get_number_manager", lambda _e: manager)

    await healthcheck_byoc_sip_trunks_task()

    await db_session.refresh(phone)
    assert phone.status == PhoneNumberStatusEnum.ACTIVE
    assert phone.last_test_result["succeeded"] is False


async def test_healthcheck_provider_exception_skips_row_without_aborting_sweep(
    db_session, create_phone_number, monkeypatch
):
    await create_phone_number(
        phone_number="+74951230090",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id="vox-90",
    )
    b = await create_phone_number(
        phone_number="+74951230091",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id="vox-91",
    )

    async def flaky_test(self, attached):
        if attached.provider_resource_id == "vox-90":
            raise RuntimeError("Voximplant 503")
        return SipTestResult(succeeded=True, latency_ms=10)

    class _M:
        test_byoc_sip = flaky_test

    monkeypatch.setattr("src.taskiq.tasks.maintenance.get_number_manager", lambda _e: _M())

    result = await healthcheck_byoc_sip_trunks_task()

    assert result["checked"] == 2
    assert result["skipped"] == 1
    assert result["ok"] == 1
    await db_session.refresh(b)
    assert b.last_test_result["succeeded"] is True


async def test_healthcheck_unsupported_country_skips_row(db_session, create_phone_number, monkeypatch):
    await create_phone_number(
        phone_number="+74951230100",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id="vox-100",
    )

    def raising_factory(_e164):
        raise UnsupportedCountryError("no manager for prefix")

    monkeypatch.setattr("src.taskiq.tasks.maintenance.get_number_manager", raising_factory)

    result = await healthcheck_byoc_sip_trunks_task()
    assert result == {"checked": 1, "ok": 0, "failed": 0, "skipped": 1}


async def test_healthcheck_empty_workspace_returns_zeros(db_session, monkeypatch):
    monkeypatch.setattr(
        "src.taskiq.tasks.maintenance.get_number_manager",
        lambda _e: pytest.fail("should not be called when no rows"),
    )
    result = await healthcheck_byoc_sip_trunks_task()
    assert result == {"checked": 0, "ok": 0, "failed": 0, "skipped": 0}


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


async def test_reap_marks_abandoned_processing_call_as_error(db_session, create_call):
    call = await create_call(status=CallStatusEnum.PROCESSING)
    await _age_call(db_session, call.id, 31)

    result = await reap_stuck_processing_calls_task()

    assert result["stuck_calls_reaped"] == 1
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.ERROR
    assert call.error and "PROCESSING" in call.error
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
