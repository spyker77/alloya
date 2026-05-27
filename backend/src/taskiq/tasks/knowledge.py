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

    try:
        async with db_context() as db:
            result = await db.execute(select(KnowledgeDocument).where(KnowledgeDocument.id == doc_id))
            doc = result.scalar_one_or_none()
            if not doc:
                return {"status": "error", "message": "Document disappeared"}
            service = KnowledgeService(db)
            assistant_ids_to_attach = await service.process_document(doc, file_data)
            doc.status = KnowledgeDocumentStatusEnum.READY

            from src.services.website_knowledge import WebsiteKnowledgeService  # circular: imports tasks

            await WebsiteKnowledgeService.sync_website_page_status(db, doc_id, KnowledgeDocumentStatusEnum.READY)
            await db.commit()

        # Fan out per-assistant attach off the worker session — Yandex create_and_poll
        # can stall ~30s and shouldn't tie up the document-processing db_context.
        for assistant_id in assistant_ids_to_attach:
            try:
                await attach_documents_to_assistant_task.kiq(str(assistant_id), [str(doc_id)])
            except Exception:
                logger.exception(f"Failed to enqueue attach for doc {doc_id} → assistant {assistant_id}")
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

    await publish_workspace_event(ws_id, LiveDocumentReadyEvent(document_id=str(doc_id), filename=original_filename))

    logger.info(f"Successfully processed document {original_filename} ({doc_id})")
    return {"status": "success"}


@broker.task
async def attach_documents_to_assistant_task(assistant_id: str, document_ids: list[str]) -> dict[str, Any]:
    from src.models.assistant import Assistant

    a_id = UUID(assistant_id)
    doc_ids = [UUID(d) for d in document_ids]
    attached = failed = 0

    async with db_context() as db:
        assistant = (await db.execute(select(Assistant).where(Assistant.id == a_id))).scalar_one_or_none()
        if assistant is None:
            return {"status": "error", "message": "Assistant not found"}
        docs = list(
            (await db.execute(select(KnowledgeDocument).where(KnowledgeDocument.id.in_(doc_ids)))).scalars().all()
        )
        service = KnowledgeService(db)
        for doc in docs:
            try:
                await service.link_document_to_assistant(assistant, doc)
                attached += 1
            except Exception as e:
                logger.warning(f"Background attach failed: doc={doc.id} assistant={a_id}: {e}")
                failed += 1

    return {"status": "success", "attached": attached, "failed": failed}


@broker.task
async def sync_knowledge_assistant_task(assistant_id: str, reason: str) -> dict[str, Any]:
    # Reconciles VS attachments against M2M edges (the source of truth). FORCE rebuilds unconditionally.
    a_id = UUID(assistant_id)
    logger.info(f"Syncing knowledge for assistant {a_id} (reason={reason})")

    async with db_context() as db:
        try:
            try:
                reason_enum = KnowledgeSyncReasonEnum(reason)
            except ValueError:
                return {"status": KnowledgeSyncStatusEnum.ERROR.value, "message": f"Unknown sync reason '{reason}'"}

            service = KnowledgeService(db)
            if reason_enum == KnowledgeSyncReasonEnum.FORCE:
                logger.warning(f"Force reindex requested for assistant {a_id}")
                result = await service.purge_assistant_index(a_id, reindex=True)
                return result.model_dump() if result else {"status": KnowledgeSyncStatusEnum.SKIPPED.value}

            result = await service.reindex_assistant_store(a_id, reason_enum)
            return result.model_dump()

        except Exception as e:
            logger.exception(f"Error syncing knowledge for assistant {a_id}")
            return {"status": KnowledgeSyncStatusEnum.ERROR.value, "message": str(e)}
