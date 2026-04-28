import logging
from typing import Any
from uuid import UUID

from sqlalchemy import select

from src.enums.knowledge import KnowledgeDocumentStatusEnum, KnowledgeSyncReasonEnum, KnowledgeSyncStatusEnum
from src.infrastructure.db import db_context
from src.infrastructure.storage import get_file
from src.models.knowledge_document import KnowledgeDocument
from src.schemas.live_events import LiveDocumentFailedEvent, LiveDocumentReadyEvent
from src.services.knowledge import KnowledgeService
from src.services.live import publish_workspace_event
from src.taskiq import broker

logger = logging.getLogger(__name__)


@broker.task(retry_on_error=True, max_retries=2)
async def process_knowledge_document_task(document_id: str, workspace_id: str) -> dict[str, Any]:
    doc_id = UUID(document_id)
    ws_id = UUID(workspace_id)
    logger.info(f"Processing knowledge document {doc_id}")

    async with db_context() as db:
        result = await db.execute(select(KnowledgeDocument).where(KnowledgeDocument.id == doc_id))
        doc = result.scalar_one_or_none()

        if not doc:
            logger.error(f"Knowledge document {doc_id} not found")
            return {"status": "error", "message": "Документ не найден"}

        original_filename = doc.original_filename
        storage_key = doc.storage_key

        if doc.status != KnowledgeDocumentStatusEnum.PROCESSING:
            logger.warning(f"Document {doc_id} is not in processing state: {doc.status}")
            return {"status": "skipped", "message": f"Document status is {doc.status}"}

    file_data = await get_file(storage_key)
    if not file_data:
        async with db_context() as db:
            result = await db.execute(select(KnowledgeDocument).where(KnowledgeDocument.id == doc_id))
            doc = result.scalar_one_or_none()
            if doc:
                doc.status = KnowledgeDocumentStatusEnum.FAILED
                doc.error_message = "Файл не найден в хранилище"
                await db.commit()
        return {"status": "error", "message": "Файл не найден в хранилище"}

    # Reload with attached session for the service.
    async with db_context() as db:
        result = await db.execute(select(KnowledgeDocument).where(KnowledgeDocument.id == doc_id))
        doc = result.scalar_one_or_none()
        if not doc:
            return {"status": "error", "message": "Document disappeared"}
        service = KnowledgeService(db)

    try:
        chunk_count = await service.process_document(doc, file_data)
    except Exception as e:
        logger.exception(f"Error processing knowledge document {doc_id}")

        try:
            async with db_context() as db:
                result = await db.execute(select(KnowledgeDocument).where(KnowledgeDocument.id == doc_id))
                doc = result.scalar_one_or_none()
                if doc:
                    doc.status = KnowledgeDocumentStatusEnum.FAILED
                    doc.error_message = str(e)[:500]

                from src.services.website_knowledge import WebsiteKnowledgeService  # circular: imports tasks

                await WebsiteKnowledgeService.sync_website_page_status(
                    db,
                    doc_id,
                    KnowledgeDocumentStatusEnum.FAILED,
                    error_message=str(e)[:200],
                )
                await db.commit()

                if original_filename:
                    await publish_workspace_event(
                        ws_id,
                        LiveDocumentFailedEvent(
                            document_id=str(doc_id),
                            filename=original_filename,
                            error=str(e)[:200],
                        ),
                    )
        except Exception:
            logger.exception("Failed to update document status")

        return {"status": "error", "message": str(e)}

    async with db_context() as db:
        result = await db.execute(select(KnowledgeDocument).where(KnowledgeDocument.id == doc_id))
        doc = result.scalar_one_or_none()
        if doc:
            doc.chunk_count = chunk_count
            doc.status = KnowledgeDocumentStatusEnum.READY

        from src.services.website_knowledge import WebsiteKnowledgeService  # circular: imports tasks

        await WebsiteKnowledgeService.sync_website_page_status(db, doc_id, KnowledgeDocumentStatusEnum.READY)
        await db.commit()

    await KnowledgeService.invalidate_cache(ws_id)

    await publish_workspace_event(ws_id, LiveDocumentReadyEvent(document_id=str(doc_id), filename=original_filename))

    logger.info(f"Successfully processed document {original_filename} ({doc_id})")
    return {"status": "success", "chunk_count": chunk_count}


@broker.task
async def sync_knowledge_workspace_task(workspace_id: str, reason: str) -> dict[str, Any]:
    ws_id = UUID(workspace_id)
    logger.info(f"Syncing knowledge workspace {ws_id} (reason={reason})")

    async with db_context() as db:
        try:
            try:
                reason_enum = KnowledgeSyncReasonEnum(reason)
            except ValueError:
                return {"status": KnowledgeSyncStatusEnum.ERROR.value, "message": f"Unknown sync reason '{reason}'"}

            service = KnowledgeService(db)
            if reason_enum == KnowledgeSyncReasonEnum.FORCE:
                logger.warning(f"Force reindex requested for workspace {ws_id}")
                result = await service.reindex_workspace_documents(ws_id, reason_enum)
                return result.model_dump()

            collection_name = f"workspace_{ws_id}"

            try:
                await service.qdrant.get_collection(collection_name)
            except Exception as e:
                error_str = str(e).lower()
                if "not found" in error_str or "doesn't exist" in error_str:
                    logger.warning(f"Knowledge collection missing for workspace {ws_id}; triggering full reindex")
                    result = await service.reindex_workspace_documents(
                        ws_id,
                        KnowledgeSyncReasonEnum.COLLECTION_MISSING,
                    )
                    return result.model_dump()
                else:
                    logger.warning(f"Knowledge sync check failed for workspace {ws_id}")
                    return {"status": KnowledgeSyncStatusEnum.ERROR.value, "message": str(e)}

            # Missing-only mode: reindex only docs with zero points in Qdrant.
            # Enhancement: switch to per-doc count comparison or scheduled full diff for higher accuracy.
            result = await service.reindex_missing_documents(ws_id, reason_enum)
            return result.model_dump()

        except Exception as e:
            logger.exception(f"Error syncing knowledge workspace {ws_id}")
            return {"status": KnowledgeSyncStatusEnum.ERROR.value, "message": str(e)}
