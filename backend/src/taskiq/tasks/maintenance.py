import logging
from datetime import timedelta
from typing import Any

from sqlalchemy import select, update

from src.config import CONFIG
from src.enums.knowledge import KnowledgeDocumentStatusEnum, KnowledgeSyncReasonEnum
from src.enums.telephony import (
    CallSessionStatusEnum,
    CallStatusEnum,
    EndCallReasonEnum,
    PhoneNumberSourceEnum,
    PhoneNumberStatusEnum,
)
from src.infrastructure.db import db_context
from src.infrastructure.numbers.factory import get_number_manager
from src.models.assistant import Assistant, assistant_knowledge_documents
from src.models.call import Call
from src.models.call_session import CallSession
from src.models.knowledge_document import KnowledgeDocument
from src.models.phone_number import PhoneNumber
from src.services.call_session import CallSessionService
from src.services.knowledge import KnowledgeService
from src.services.numbers import AttachedSipTrunk
from src.services.retention import RetentionService
from src.services.telephony_cost import TelephonyCostReconciler
from src.taskiq import broker
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

STALE_KNOWLEDGE_DOC_THRESHOLD = timedelta(minutes=15)
STUCK_PROCESSING_CALL_THRESHOLD = timedelta(minutes=30)


@broker.task(schedule=[{"cron": "*/30 * * * *"}])  # every 30 minutes
async def reconcile_assistant_vector_stores_task() -> dict[str, Any]:
    # Repairs missing-attach drift; Yandex auto-detaches on file delete so detach-side is skipped.
    stats = {"assistants_checked": 0, "assistants_repaired": 0, "files_attached": 0, "failed": 0}

    async with db_context() as db:
        result = await db.execute(
            select(Assistant.id)
            .join(assistant_knowledge_documents, Assistant.id == assistant_knowledge_documents.c.assistant_id)
            .distinct()
        )
        assistant_ids = [row[0] for row in result.all()]

    for aid in assistant_ids:
        async with db_context() as db:
            try:
                service = KnowledgeService(db)
                stats["assistants_checked"] += 1
                # reindex no-ops when in sync; cheaper than per-doc precheck.
                outcome = await service.reindex_assistant_store(aid, KnowledgeSyncReasonEnum.SYNC_MISMATCH)
            except Exception:
                logger.exception(f"Drift reconcile failed for assistant {aid}")
                stats["failed"] += 1
                continue
            if outcome.processed:
                stats["assistants_repaired"] += 1
                stats["files_attached"] += outcome.processed

    if stats["assistants_repaired"]:
        logger.info(f"Assistant VS drift reconcile: {stats}")
    return stats


@broker.task(schedule=[{"cron": "* * * * *"}])  # every minute
async def cleanup_stale_call_sessions_task() -> dict[str, Any]:
    async with db_context() as db:
        try:
            session_service = CallSessionService(db)
            stale_count = await session_service.cleanup_stale_sessions()

            if stale_count > 0:
                logger.info(f"Marked {stale_count} call sessions as stale")

            return {"stale_sessions_cleaned": stale_count}

        except Exception as e:
            logger.exception("Error cleaning up stale call sessions")
            return {"status": "error", "message": str(e)}


@broker.task(schedule=[{"cron": "*/5 * * * *"}])  # every 5 minutes
async def reap_stuck_processing_calls_task() -> dict[str, Any]:
    cutoff = utcnow() - STUCK_PROCESSING_CALL_THRESHOLD
    has_live_session = (
        select(CallSession.id)
        .where(
            CallSession.call_id == Call.id,
            CallSession.status.in_([CallSessionStatusEnum.CONNECTING, CallSessionStatusEnum.ACTIVE]),
        )
        .exists()
    )
    async with db_context() as db:
        try:
            result = await db.execute(
                update(Call)
                .where(
                    Call.status == CallStatusEnum.PROCESSING,
                    Call.updated_at < cutoff,
                    ~has_live_session,
                )
                .values(
                    status=CallStatusEnum.ERROR,
                    error="Reaped: stuck in PROCESSING with no active session (worker crash or telephony never connected)",
                    ended_at=utcnow(),
                    end_call_reason=EndCallReasonEnum.UNKNOWN,
                )
            )
            await db.commit()
            if result.rowcount:
                logger.warning(f"Reaped {result.rowcount} stuck PROCESSING call(s)")
            return {"stuck_calls_reaped": result.rowcount}
        except Exception as e:
            logger.exception("Error reaping stuck PROCESSING calls")
            return {"status": "error", "message": str(e)}


@broker.task(schedule=[{"cron": "* * * * *"}])  # every minute
async def cleanup_stale_knowledge_documents_task() -> dict[str, Any]:
    # Only reap NULL file_id rows; populated means upload succeeded and retry can finish indexing.
    cutoff = utcnow() - STALE_KNOWLEDGE_DOC_THRESHOLD
    async with db_context() as db:
        try:
            result = await db.execute(
                update(KnowledgeDocument)
                .where(
                    KnowledgeDocument.status == KnowledgeDocumentStatusEnum.PROCESSING,
                    KnowledgeDocument.created_at < cutoff,
                    KnowledgeDocument.vector_store_file_id.is_(None),
                )
                .values(
                    status=KnowledgeDocumentStatusEnum.FAILED,
                    error_message="Ingest timed out — worker crashed mid-processing",
                )
            )
            await db.commit()
            if result.rowcount:
                logger.warning(f"Reaped {result.rowcount} stale PROCESSING knowledge document(s)")
            return {"stale_docs_reaped": result.rowcount}
        except Exception as e:
            logger.exception("Error reaping stale knowledge documents")
            return {"status": "error", "message": str(e)}


@broker.task(schedule=[{"cron": "* * * * *"}])  # every minute
async def reconcile_telephony_costs_task() -> dict[str, Any]:
    try:
        reconciler = TelephonyCostReconciler()
        return await reconciler.reconcile()
    except Exception as e:
        logger.exception("Error reconciling telephony costs")
        return {"status": "error", "message": str(e)}


@broker.task(schedule=[{"cron": "17 6 * * *"}])  # daily at 06:17 UTC
async def healthcheck_byoc_sip_trunks_task() -> dict[str, Any]:
    stats = {"checked": 0, "ok": 0, "failed": 0, "skipped": 0}

    async with db_context() as db:
        rows = await db.execute(
            select(PhoneNumber)
            .where(
                PhoneNumber.source == PhoneNumberSourceEnum.BYOC_SIP,
                PhoneNumber.status == PhoneNumberStatusEnum.ACTIVE,
                PhoneNumber.sip_provider_resource_id.is_not(None),
            )
            .order_by(PhoneNumber.created_at)
        )
        phones = list(rows.scalars().all())

        for phone in phones:
            stats["checked"] += 1
            try:
                manager = get_number_manager(phone.phone_number)
            except Exception as e:
                logger.warning(f"BYOC healthcheck: cannot resolve manager for {phone.id}: {e}")
                stats["skipped"] += 1
                continue

            try:
                result = await manager.test_byoc_sip(
                    AttachedSipTrunk(provider_resource_id=phone.sip_provider_resource_id or "")
                )
            except Exception as e:
                logger.warning(f"BYOC healthcheck: provider call failed for {phone.id}: {e}")
                stats["skipped"] += 1
                continue

            phone.last_test_at = utcnow()
            phone.last_test_result = {
                "succeeded": result.succeeded,
                "reason": result.reason,
                "latency_ms": result.latency_ms,
            }
            if result.succeeded:
                stats["ok"] += 1
            else:
                stats["failed"] += 1
                logger.warning(
                    f"BYOC healthcheck: phone {phone.id} reports failed registration: {result.reason}",
                )

        await db.commit()

    if stats["checked"]:
        logger.info(f"BYOC SIP healthcheck: {stats}")
    return stats


@broker.task(schedule=[{"cron": "30 3 * * *"}])  # daily at 03:30 UTC
async def purge_expired_calls_task() -> dict[str, Any]:
    async with db_context() as db:
        try:
            purged = await RetentionService(db).purge_expired_calls(CONFIG.RETENTION_CALL_DAYS)
            return {"calls_purged": purged}
        except Exception as e:
            logger.exception("Error purging expired calls")
            return {"status": "error", "message": str(e)}
