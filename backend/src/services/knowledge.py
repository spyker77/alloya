import asyncio
import contextlib
import logging
from uuid import UUID, uuid4

from fastapi import Depends
from sqlalchemy import exists, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.ai.agents.kb_qualifier_agent import normalize_knowledge_text
from src.enums.compliance import ExternalObjectKindEnum
from src.enums.knowledge import (
    KnowledgeDocumentStatusEnum,
    KnowledgeSyncReasonEnum,
    KnowledgeSyncStatusEnum,
)
from src.infrastructure.db import get_db, lock_rows
from src.infrastructure.storage import delete_file, save_file
from src.models.assistant import Assistant, assistant_knowledge_documents
from src.models.knowledge_document import KnowledgeDocument
from src.schemas.knowledge import KnowledgeReindexResult
from src.services.compliance import defer_external_deletion
from src.services.knowledge_backends import KnowledgeBackend, get_knowledge_backend
from src.services.knowledge_extraction import (
    EXTRACTION_DEADLINE,
    IndexablePayload,
    extract_off_loop,
    markdown_payload,
)
from src.utils.db_utils import paginate
from src.utils.uploads import sanitize_filename

logger = logging.getLogger(__name__)

MAX_CONCURRENT_STORE_CALLS = 4
MAX_FILE_SIZE = 20 * 1024 * 1024

SUPPORTED_MIMES = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".txt": "text/plain",
    ".md": "text/markdown",
}


async def abandon_indexed_file(db: AsyncSession, file_id: str, workspace_id: UUID) -> None:
    try:
        await get_knowledge_backend().delete_file(file_id)
    except Exception as exc:
        logger.exception(f"Could not delete abandoned knowledge file {file_id}; deferring")
        await defer_external_deletion(db, ExternalObjectKindEnum.YANDEX_FILE, file_id, workspace_id, exc)
        await db.commit()


class KnowledgeDeletionError(RuntimeError):
    pass


class KnowledgeDocumentDisappeared(RuntimeError):
    pass


async def indexable_payload(filename: str, content_type: str, doc_id: UUID, file_data: bytes) -> IndexablePayload:
    original = IndexablePayload(file_data, filename, content_type)
    try:
        text = file_data.decode("utf-8")
        payload = original
    except UnicodeDecodeError, ValueError:
        try:
            async with asyncio.timeout(EXTRACTION_DEADLINE):
                extraction = await extract_off_loop(filename, file_data)
        except TimeoutError:
            logger.warning(f"Extraction of {doc_id} outlived {EXTRACTION_DEADLINE}s — indexing the original bytes")
            return original
        if extraction.text is None:
            logger.warning(f"Indexing {filename} as uploaded for {doc_id}: {extraction.outcome.value}")
            return original
        text = extraction.text
        payload = markdown_payload(filename, text)
        logger.info(
            f"Extracted {filename} to {payload.filename} for {doc_id}: {len(text)} chars ({extraction.outcome.value})"
        )
    try:
        normalized = await normalize_knowledge_text(text)
    except Exception:
        logger.exception(f"KB normalization failed for {doc_id} — indexing without it")
        return payload
    if normalized == text:
        return payload
    logger.info(f"KB normalization co-located qualifiers for {doc_id}: {len(text)} -> {len(normalized)} chars")
    return IndexablePayload(normalized.encode("utf-8"), payload.filename, payload.content_type)


class KnowledgeService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.backend: KnowledgeBackend = get_knowledge_backend()

    async def upload_document(
        self,
        workspace_id: UUID,
        filename: str,
        content_type: str,
        file_data: bytes,
    ) -> KnowledgeDocument:
        doc_id = uuid4()
        safe_name = sanitize_filename(filename)
        storage_key = f"knowledge/{workspace_id}/{doc_id}/{safe_name}"
        await save_file(storage_key, file_data, content_type)

        doc = KnowledgeDocument(
            id=doc_id,
            filename=safe_name,
            original_filename=filename,
            content_type=content_type,
            file_size=len(file_data),
            storage_key=storage_key,
            workspace_id=workspace_id,
            status=KnowledgeDocumentStatusEnum.PROCESSING,
        )
        self.db.add(doc)
        await self.db.commit()
        return doc

    async def process_document(self, doc: KnowledgeDocument, file_data: bytes) -> list[UUID]:
        if not doc.vector_store_file_id:
            payload = await indexable_payload(doc.filename, doc.content_type, doc.id, file_data)
            file_id = await self.backend.upload_file(payload.filename, payload.data, payload.content_type)
            await self.record_indexed(doc, file_id)

        return await self.linked_assistant_ids(doc)

    async def record_indexed(self, doc: KnowledgeDocument, file_id: str) -> None:
        doc_id, workspace_id = doc.id, doc.workspace_id
        try:
            await self.db.execute(
                update(KnowledgeDocument)
                .where(KnowledgeDocument.id == doc_id, KnowledgeDocument.vector_store_file_id.is_(None))
                .values(vector_store_file_id=file_id)
            )
            current = (
                await self.db.execute(
                    select(KnowledgeDocument)
                    .where(KnowledgeDocument.id == doc_id)
                    .execution_options(populate_existing=True)
                )
            ).scalar_one_or_none()
            await self.db.commit()
        except Exception:
            await self.db.rollback()
            stored_id = (
                await self.db.execute(
                    select(KnowledgeDocument.vector_store_file_id).where(KnowledgeDocument.id == doc_id)
                )
            ).scalar_one_or_none()
            await self.db.commit()
            if stored_id != file_id:
                await abandon_indexed_file(self.db, file_id, workspace_id)
            raise
        if current is None or current.vector_store_file_id != file_id:
            await abandon_indexed_file(self.db, file_id, workspace_id)
        if current is None:
            raise KnowledgeDocumentDisappeared()

    async def fail_processing(self, document_id: UUID, error: str) -> bool:
        result = await self.db.execute(
            update(KnowledgeDocument)
            .where(
                KnowledgeDocument.id == document_id,
                KnowledgeDocument.status == KnowledgeDocumentStatusEnum.PROCESSING,
            )
            .values(status=KnowledgeDocumentStatusEnum.FAILED, error_message=error[:500])
        )
        await self.db.commit()
        return result.rowcount == 1

    async def _linked_assistant_stores(self, doc: KnowledgeDocument) -> list[tuple[UUID, str | None]]:
        result = await self.db.execute(
            select(Assistant.id, Assistant.vector_store_id)
            .join(
                assistant_knowledge_documents,
                Assistant.id == assistant_knowledge_documents.c.assistant_id,
            )
            .where(assistant_knowledge_documents.c.knowledge_document_id == doc.id)
        )
        return [(row.id, row.vector_store_id) for row in result.all()]

    async def linked_assistant_ids(self, doc: KnowledgeDocument) -> list[UUID]:
        if not doc.vector_store_file_id:
            return []
        return [assistant_id for assistant_id, _ in await self._linked_assistant_stores(doc)]

    async def _ensure_assistant_store(self, assistant: Assistant) -> str:
        if assistant.vector_store_id:
            return assistant.vector_store_id

        current = (
            await lock_rows(self.db, select(Assistant.vector_store_id).where(Assistant.id == assistant.id))
        ).scalar_one()
        if current:
            assistant.vector_store_id = current
            await self.db.commit()
            return current

        store_id = await self.backend.create_store(label=f"assistant_{assistant.id}")
        try:
            assistant.vector_store_id = store_id
            await self.db.commit()
        except Exception:
            with contextlib.suppress(Exception):
                await self.backend.delete_store(store_id)
            raise
        logger.info(f"Created Yandex Vector Store {store_id} for assistant {assistant.id}")
        return store_id

    async def link_document_to_assistant(self, assistant: Assistant, doc: KnowledgeDocument) -> None:
        if not doc.vector_store_file_id:
            logger.info(f"Deferring attach: doc {doc.id} not uploaded yet (status={doc.status.value})")
            return
        store_id = await self._ensure_assistant_store(assistant)
        try:
            await self.backend.attach(store_id, doc.vector_store_file_id)
            logger.info(f"Attached doc {doc.id} to assistant {assistant.id} store {store_id}")
        except Exception as e:
            logger.warning(f"Failed to attach doc {doc.id} to assistant {assistant.id}: {e}")
            raise

    async def unlink_document_from_assistant(self, assistant: Assistant, doc: KnowledgeDocument) -> None:
        if not assistant.vector_store_id or not doc.vector_store_file_id:
            return
        await self.backend.detach(assistant.vector_store_id, doc.vector_store_file_id)
        logger.info(f"Detached doc {doc.id} from assistant {assistant.id} store {assistant.vector_store_id}")

    async def get_assistant_vector_store_id(self, assistant_id: UUID) -> str | None:
        result = await self.db.execute(select(Assistant.vector_store_id).where(Assistant.id == assistant_id))
        return result.scalar_one_or_none()

    async def assistant_has_documents(self, assistant_id: UUID) -> bool:
        result = await self.db.execute(
            select(exists().where(assistant_knowledge_documents.c.assistant_id == assistant_id))
        )
        return bool(result.scalar())

    async def reindex_assistant_store(
        self,
        assistant_id: UUID,
        reason: KnowledgeSyncReasonEnum,
    ) -> KnowledgeReindexResult:
        result = await self.db.execute(select(Assistant).where(Assistant.id == assistant_id))
        assistant = result.scalar_one_or_none()
        if assistant is None:
            return KnowledgeReindexResult(
                status=KnowledgeSyncStatusEnum.ERROR,
                processed=0,
                failed=0,
                reason=reason,
            )

        linked_docs_result = await self.db.execute(
            select(KnowledgeDocument)
            .join(
                assistant_knowledge_documents,
                KnowledgeDocument.id == assistant_knowledge_documents.c.knowledge_document_id,
            )
            .where(
                assistant_knowledge_documents.c.assistant_id == assistant_id,
                KnowledgeDocument.status == KnowledgeDocumentStatusEnum.READY,
                KnowledgeDocument.vector_store_file_id.isnot(None),
            )
            .order_by(KnowledgeDocument.created_at.asc())
        )
        docs = list(linked_docs_result.scalars().all())
        if not docs:
            return KnowledgeReindexResult(
                status=KnowledgeSyncStatusEnum.SKIPPED,
                processed=0,
                failed=0,
                reason=KnowledgeSyncReasonEnum.NO_READY_DOCS,
            )

        store_id = await self._ensure_assistant_store(assistant)
        try:
            already_attached = await self.backend.attached_file_ids(store_id)
        except Exception as e:
            logger.warning(f"Skipping reindex for assistant {assistant_id}: cannot list store {store_id}: {e}")
            return KnowledgeReindexResult(
                status=KnowledgeSyncStatusEnum.SKIPPED,
                processed=0,
                failed=0,
                reason=KnowledgeSyncReasonEnum.STORE_UNREADABLE,
            )
        pending = [d for d in docs if d.vector_store_file_id not in already_attached]
        limit = asyncio.Semaphore(MAX_CONCURRENT_STORE_CALLS)

        async def attach_one(doc: KnowledgeDocument) -> None:
            async with limit:
                await self.backend.attach(store_id, doc.vector_store_file_id)

        outcomes = await asyncio.gather(*(attach_one(d) for d in pending), return_exceptions=True)
        processed = failed = 0
        for doc, outcome in zip(pending, outcomes, strict=True):
            if isinstance(outcome, Exception):
                logger.error(f"Failed to attach doc {doc.id} to assistant {assistant_id} store", exc_info=outcome)
                failed += 1
            else:
                processed += 1

        return KnowledgeReindexResult(
            status=KnowledgeSyncStatusEnum.SUCCESS if failed == 0 else KnowledgeSyncStatusEnum.ERROR,
            processed=processed,
            failed=failed,
            reason=reason,
        )

    async def purge_assistant_index(self, assistant_id: UUID, reindex: bool) -> KnowledgeReindexResult | None:
        result = await self.db.execute(select(Assistant).where(Assistant.id == assistant_id))
        assistant = result.scalar_one_or_none()
        if assistant is None:
            return None

        if assistant.vector_store_id:
            await self.backend.delete_store(assistant.vector_store_id)
            await self.db.execute(update(Assistant).where(Assistant.id == assistant_id).values(vector_store_id=None))
            await self.db.commit()
        logger.warning(f"Purged knowledge index for assistant {assistant_id}")

        if reindex:
            return await self.reindex_assistant_store(assistant_id, KnowledgeSyncReasonEnum.FORCE)
        return None

    async def delete_document(self, doc_id: UUID, workspace_id: UUID) -> bool:
        result = await lock_rows(
            self.db,
            select(KnowledgeDocument).where(
                KnowledgeDocument.id == doc_id,
                KnowledgeDocument.workspace_id == workspace_id,
            ),
        )
        doc = result.scalar_one_or_none()
        if not doc:
            return False

        try:
            if doc.vector_store_file_id:
                stores = sorted({store for _, store in await self._linked_assistant_stores(doc) if store})
                limit = asyncio.Semaphore(MAX_CONCURRENT_STORE_CALLS)

                async def detach_one(store_id: str) -> None:
                    async with limit:
                        await self.backend.detach(store_id, doc.vector_store_file_id)

                outcomes = await asyncio.gather(*(detach_one(s) for s in stores), return_exceptions=True)
                failures = [outcome for outcome in outcomes if isinstance(outcome, BaseException)]
                if failures:
                    raise failures[0]

                await self.backend.delete_file(doc.vector_store_file_id)

            await delete_file(doc.storage_key)
        except Exception as exc:
            await self.db.rollback()
            logger.exception(f"Knowledge deletion incomplete for document {doc_id}; keeping its DB record")
            raise KnowledgeDeletionError() from exc

        await self.db.delete(doc)
        await self.db.commit()

        logger.info(f"Deleted knowledge document {doc.filename} ({doc_id})")
        return True

    async def list_documents(
        self,
        workspace_id: UUID,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[KnowledgeDocument], int]:
        query = (
            select(KnowledgeDocument)
            .where(KnowledgeDocument.workspace_id == workspace_id)
            .order_by(KnowledgeDocument.created_at.desc())
        )
        return await paginate(self.db, query, page=page, page_size=page_size)

    async def get_document_by_id(self, doc_id: UUID, workspace_id: UUID) -> KnowledgeDocument | None:
        result = await self.db.execute(
            select(KnowledgeDocument).where(
                KnowledgeDocument.id == doc_id,
                KnowledgeDocument.workspace_id == workspace_id,
            )
        )
        return result.scalar_one_or_none()


async def get_knowledge_service(db: AsyncSession = Depends(get_db)) -> KnowledgeService:
    return KnowledgeService(db)
