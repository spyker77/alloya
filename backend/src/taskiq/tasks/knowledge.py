import logging
from typing import Any
from uuid import UUID

from sqlalchemy import select

from src.enums.knowledge import KnowledgeDocumentStatusEnum, KnowledgeSyncReasonEnum, KnowledgeSyncStatusEnum
from src.infrastructure.db import db_context
from src.infrastructure.storage import get_file
from src.models.assistant import Assistant
from src.models.knowledge_document import KnowledgeDocument
from src.schemas.live_events import LiveDocumentFailedEvent, LiveDocumentReadyEvent
from src.services.knowledge import KnowledgeService, abandon_indexed_file, indexable_payload
from src.services.knowledge_backends import get_knowledge_backend
from src.services.live import publish_workspace_event
from src.taskiq import broker

logger = logging.getLogger(__name__)


@broker.task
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
        filename = doc.filename
        content_type = doc.content_type
        indexed_file_id = doc.vector_store_file_id

        if doc.status != KnowledgeDocumentStatusEnum.PROCESSING:
            logger.warning(f"Document {doc_id} is not in processing state: {doc.status}")
            return {"status": "skipped", "message": f"Document status is {doc.status}"}

    file_data = await get_file(storage_key)
    if not file_data:
        async with db_context() as db:
            await KnowledgeService(db).fail_processing(doc_id, "Файл не найден в хранилище")
        return {"status": "error", "message": "Файл не найден в хранилище"}

    uploaded_here: str | None = None
    try:
        if not indexed_file_id:
            payload = await indexable_payload(filename, content_type, doc_id, file_data)
            indexed_file_id = uploaded_here = await get_knowledge_backend().upload_file(
                payload.filename,
                payload.data,
                payload.content_type,
            )

        async with db_context() as db:
            result = await db.execute(select(KnowledgeDocument).where(KnowledgeDocument.id == doc_id))
            doc = result.scalar_one_or_none()
            if not doc:
                await db.commit()
                if uploaded_here:
                    await abandon_indexed_file(db, uploaded_here, ws_id)
                return {"status": "error", "message": "Document disappeared"}
            service = KnowledgeService(db)
            if uploaded_here:
                uploaded_here = None
                await service.record_indexed(doc, indexed_file_id)
            assistant_ids_to_attach = await service.linked_assistant_ids(doc)
            doc.status = KnowledgeDocumentStatusEnum.READY
            doc.error_message = None
            await db.commit()

        for assistant_id in assistant_ids_to_attach:
            try:
                await attach_documents_to_assistant_task.kiq(str(assistant_id), [str(doc_id)])
            except Exception:
                logger.exception(f"Failed to enqueue attach for doc {doc_id} → assistant {assistant_id}")
    except Exception as e:
        logger.exception(f"Error processing knowledge document {doc_id}")

        try:
            async with db_context() as db:
                failed = await KnowledgeService(db).fail_processing(doc_id, str(e))
                if uploaded_here:
                    await abandon_indexed_file(db, uploaded_here, ws_id)

                if failed and original_filename:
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
    a_id = UUID(assistant_id)
    doc_ids = {UUID(d) for d in document_ids}
    attached = failed = skipped = 0

    async with db_context() as db:
        assistant = (await db.execute(select(Assistant).where(Assistant.id == a_id))).scalar_one_or_none()
        if assistant is None:
            return {"status": "error", "message": "Assistant not found"}
        docs = list(
            (
                await db.execute(
                    select(KnowledgeDocument).where(
                        KnowledgeDocument.id.in_(doc_ids), KnowledgeDocument.workspace_id == assistant.workspace_id
                    )
                )
            )
            .scalars()
            .all()
        )
        skipped = len(doc_ids) - len(docs)
        await db.commit()
        service = KnowledgeService(db)
        for doc in docs:
            try:
                if await service.link_document_to_assistant(assistant, doc):
                    attached += 1
                else:
                    skipped += 1
            except Exception as e:
                logger.warning(f"Background attach failed: doc={doc.id} assistant={a_id}: {e}")
                failed += 1

    return {"status": "error" if failed else "success", "attached": attached, "failed": failed, "skipped": skipped}


@broker.task
async def sync_knowledge_assistant_task(assistant_id: str, reason: str) -> dict[str, Any]:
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
