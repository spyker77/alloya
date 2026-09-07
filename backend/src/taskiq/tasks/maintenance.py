import logging
from datetime import timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy import Column, String, cast, distinct, func, select, update

from src.config import CONFIG
from src.enums.knowledge import KnowledgeDocumentStatusEnum, KnowledgeSyncReasonEnum
from src.enums.telephony import (
    CallSessionStatusEnum,
    CallStatusEnum,
    EndCallReasonEnum,
)
from src.infrastructure.db import db_context
from src.models.assistant import Assistant, assistant_knowledge_documents
from src.models.call import Call
from src.models.call_session import CallSession
from src.models.knowledge_document import KnowledgeDocument
from src.services.call_session import CallSessionService
from src.services.compliance import retry_pending_external_deletions
from src.services.financial_retention import FinancialRetentionService
from src.services.knowledge import KnowledgeService
from src.services.retention import RetentionService
from src.services.telephony_cost import TelephonyCostReconciler
from src.taskiq import broker
from src.taskiq.task_guard import report_failures
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

STALE_KNOWLEDGE_DOC_THRESHOLD = timedelta(minutes=15)
STUCK_PROCESSING_CALL_THRESHOLD = timedelta(minutes=30)


@broker.task(schedule=[{"cron": "*/30 * * * *"}])
async def reconcile_assistant_vector_stores_task() -> dict[str, Any]:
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


@broker.task(schedule=[{"cron": "* * * * *"}])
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


ENUM_COLUMN_FLOOR = 61


def enum_columns() -> list[tuple[str, Column]]:
    return [
        (table.name, column)
        for table in Call.registry.metadata.tables.values()
        for column in table.columns
        if isinstance(column.type, sa.Enum) and column.type.enum_class is not None
    ]


@broker.task(schedule=[{"cron": "20 3 * * *"}])
@report_failures
async def validate_enum_storage_task() -> dict[str, Any]:
    columns = enum_columns()
    if len(columns) < ENUM_COLUMN_FLOOR:
        logger.error(f"Enum storage sweep REFUSED a verdict: saw {len(columns)} columns, expected {ENUM_COLUMN_FLOOR}+")
        return {"invalid_enum_values": [], "scanned_columns": len(columns), "verdict": "refused"}
    invalid: list[str] = []
    async with db_context() as db:
        for table_name, column in columns:
            raw = cast(column, String)
            stored = (await db.execute(select(distinct(raw)).where(column.isnot(None)))).scalars().all()
            for value in stored:
                if value in column.type.enums:
                    continue
                count = (await db.execute(select(func.count()).where(raw == value))).scalar_one()
                finding = f"{table_name}.{column.name}={value!r} ({count} rows)"
                invalid.append(finding)
                logger.error(f"Invalid enum storage breaks reads of the whole table: {finding}")
    return {"invalid_enum_values": invalid, "scanned_columns": len(columns), "verdict": "checked"}


@broker.task(schedule=[{"cron": "*/5 * * * *"}])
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
                logger.info(f"Reaped {result.rowcount} stuck PROCESSING call(s)")
            return {"stuck_calls_reaped": result.rowcount}
        except Exception as e:
            logger.exception("Error reaping stuck PROCESSING calls")
            return {"status": "error", "message": str(e)}


@broker.task(schedule=[{"cron": "* * * * *"}])
async def cleanup_stale_knowledge_documents_task() -> dict[str, Any]:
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
                logger.info(f"Reaped {result.rowcount} stale PROCESSING knowledge document(s)")
            return {"stale_docs_reaped": result.rowcount}
        except Exception as e:
            logger.exception("Error reaping stale knowledge documents")
            return {"status": "error", "message": str(e)}


@broker.task(schedule=[{"cron": "* * * * *"}])
@report_failures
async def reconcile_telephony_costs_task() -> dict[str, Any]:
    reconciler = TelephonyCostReconciler()
    return await reconciler.reconcile()


@broker.task(schedule=[{"cron": "30 3 * * *"}])
async def purge_expired_calls_task() -> dict[str, Any]:
    async with db_context() as db:
        try:
            purged = await RetentionService(db).purge_expired_calls(CONFIG.RETENTION_CALL_DAYS)
            return {"calls_purged": purged}
        except Exception as e:
            logger.exception("Error purging expired calls")
            return {"status": "error", "message": str(e)}


@broker.task(schedule=[{"cron": "45 3 * * *"}])
async def purge_demo_calls_task() -> dict[str, Any]:
    async with db_context() as db:
        try:
            purged = await RetentionService(db).purge_demo_calls()
            return {"demo_calls_purged": purged}
        except Exception as e:
            logger.exception("Error purging demo calls")
            return {"status": "error", "message": str(e)}


@broker.task(schedule=[{"cron": "0 4 * * *"}])
@report_failures
async def purge_closed_financial_archives_task() -> dict[str, Any]:
    async with db_context() as db:
        return await FinancialRetentionService(db).purge_closed_archives(utcnow())


@broker.task(schedule=[{"cron": "*/15 * * * *"}])
@report_failures
async def retry_pending_external_deletions_task() -> dict[str, Any]:
    async with db_context() as db:
        outcome = await retry_pending_external_deletions(db)
    if outcome["failed"]:
        logger.warning(f"External deletion retry: {outcome}")
    return outcome
