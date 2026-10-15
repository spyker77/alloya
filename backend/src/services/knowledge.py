import asyncio
import logging
from dataclasses import dataclass
from uuid import UUID, uuid4

from fastapi import Depends
from sqlalchemy import Row, delete, exists, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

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
from src.models.pending_external_deletion import PendingExternalDeletion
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
MAX_ATTACHMENT_RECONCILIATIONS = 4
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


@dataclass(frozen=True)
class KnowledgeAttachmentTarget:
    assistant_id: UUID
    document_id: UUID
    workspace_id: UUID
    store_id: str
    file_id: str


async def indexable_payload(filename: str, content_type: str, doc_id: UUID, file_data: bytes) -> IndexablePayload:
    original = IndexablePayload(file_data, filename, content_type)
    if content_type == SUPPORTED_MIMES[".pdf"]:
        return original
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
        self._state_lock = asyncio.Lock()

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
            await self.db.commit()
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

    async def _retire_store(self, assistant_id: UUID, workspace_id: UUID, store_id: str, error: Exception) -> None:
        async with self._state_lock:
            await self.db.execute(
                update(Assistant)
                .where(
                    Assistant.id == assistant_id,
                    Assistant.workspace_id == workspace_id,
                    Assistant.vector_store_id == store_id,
                )
                .values(vector_store_id=None)
            )
            await defer_external_deletion(self.db, ExternalObjectKindEnum.VECTOR_STORE, store_id, workspace_id, error)
            await self.db.commit()

    async def delete_retired_store(self, store_id: str, workspace_id: UUID) -> None:
        try:
            await self.backend.delete_store(store_id)
        except Exception as exc:
            async with self._state_lock:
                await defer_external_deletion(self.db, ExternalObjectKindEnum.VECTOR_STORE, store_id, workspace_id, exc)
                await self.db.commit()
            raise KnowledgeDeletionError() from exc
        async with self._state_lock:
            await self.db.execute(
                delete(PendingExternalDeletion).where(
                    PendingExternalDeletion.kind == ExternalObjectKindEnum.VECTOR_STORE,
                    PendingExternalDeletion.reference == store_id,
                )
            )
            await self.db.commit()

    async def _ensure_assistant_store(self, assistant: Assistant) -> str | None:
        assistant_id, workspace_id = assistant.id, assistant.workspace_id
        current = await self.get_assistant_vector_store_id(assistant_id)
        await self.db.commit()
        if current:
            set_committed_value(assistant, "vector_store_id", current)
            return current

        store_id = await self.backend.create_store(label=f"assistant_{assistant_id}")
        eligible = exists(
            select(assistant_knowledge_documents.c.assistant_id)
            .join(KnowledgeDocument, KnowledgeDocument.id == assistant_knowledge_documents.c.knowledge_document_id)
            .where(
                assistant_knowledge_documents.c.assistant_id == assistant_id,
                KnowledgeDocument.workspace_id == workspace_id,
                KnowledgeDocument.status == KnowledgeDocumentStatusEnum.READY,
                KnowledgeDocument.vector_store_file_id.isnot(None),
            )
        )
        try:
            await self.db.execute(
                update(Assistant)
                .where(
                    Assistant.id == assistant_id,
                    Assistant.workspace_id == workspace_id,
                    Assistant.vector_store_id.is_(None),
                    eligible,
                )
                .values(vector_store_id=store_id)
            )
            current = await self.get_assistant_vector_store_id(assistant_id)
            await self.db.commit()
        except Exception:
            await self.db.rollback()
            current = await self.get_assistant_vector_store_id(assistant_id)
            await self.db.commit()
            if current != store_id:
                await self.delete_retired_store(store_id, workspace_id)
            raise
        if current != store_id:
            await self.delete_retired_store(store_id, workspace_id)
        set_committed_value(assistant, "vector_store_id", current)
        return current

    async def _selected_attachment(
        self,
        assistant_id: UUID,
        document_id: UUID,
        workspace_id: UUID,
    ) -> Row[tuple[str | None, str]] | None:
        async with self._state_lock:
            row = (
                await self.db.execute(
                    select(Assistant.vector_store_id, KnowledgeDocument.vector_store_file_id)
                    .select_from(Assistant)
                    .join(assistant_knowledge_documents, assistant_knowledge_documents.c.assistant_id == Assistant.id)
                    .join(
                        KnowledgeDocument, KnowledgeDocument.id == assistant_knowledge_documents.c.knowledge_document_id
                    )
                    .where(
                        Assistant.id == assistant_id,
                        Assistant.workspace_id == workspace_id,
                        KnowledgeDocument.id == document_id,
                        KnowledgeDocument.workspace_id == workspace_id,
                        KnowledgeDocument.status == KnowledgeDocumentStatusEnum.READY,
                        KnowledgeDocument.vector_store_file_id.isnot(None),
                    )
                )
            ).one_or_none()
            await self.db.commit()
            return row

    async def _attachment_selected(self, target: KnowledgeAttachmentTarget) -> bool:
        row = await self._selected_attachment(target.assistant_id, target.document_id, target.workspace_id)
        return row is not None and row.vector_store_id == target.store_id and row.vector_store_file_id == target.file_id

    async def reconcile_attachment(self, target: KnowledgeAttachmentTarget) -> bool:
        try:
            desired = await self._attachment_selected(target)
            for _ in range(MAX_ATTACHMENT_RECONCILIATIONS):
                if desired:
                    await self.backend.attach(target.store_id, target.file_id)
                else:
                    await self.backend.detach(target.store_id, target.file_id)
                current = await self._attachment_selected(target)
                if current == desired:
                    return current
                desired = current
            raise KnowledgeDeletionError()
        except Exception as exc:
            await self._retire_store(target.assistant_id, target.workspace_id, target.store_id, exc)
            raise KnowledgeDeletionError() from exc

    async def link_document_to_assistant(self, assistant: Assistant, doc: KnowledgeDocument) -> bool:
        assistant_id, document_id, workspace_id = assistant.id, doc.id, assistant.workspace_id
        row = await self._selected_attachment(assistant_id, document_id, workspace_id)
        if row is None:
            return False
        if not row.vector_store_id:
            await self._ensure_assistant_store(assistant)
            row = await self._selected_attachment(assistant_id, document_id, workspace_id)
        if row is None or not row.vector_store_id:
            return False
        set_committed_value(assistant, "vector_store_id", row.vector_store_id)
        return await self.reconcile_attachment(
            KnowledgeAttachmentTarget(
                assistant_id,
                document_id,
                workspace_id,
                row.vector_store_id,
                row.vector_store_file_id,
            )
        )

    async def unlink_document_from_assistant(self, assistant: Assistant, doc: KnowledgeDocument) -> bool:
        if not assistant.vector_store_id or not doc.vector_store_file_id:
            return False
        target = KnowledgeAttachmentTarget(
            assistant.id,
            doc.id,
            assistant.workspace_id,
            assistant.vector_store_id,
            doc.vector_store_file_id,
        )
        await self.db.commit()
        return await self.reconcile_attachment(target)

    async def reconcile_removed_documents(
        self,
        assistant_id: UUID,
        workspace_id: UUID,
        document_ids: list[UUID],
        prior_targets: list[KnowledgeAttachmentTarget],
    ) -> None:
        targets = set(prior_targets)
        rows = await self.db.execute(
            select(Assistant.vector_store_id, KnowledgeDocument.id, KnowledgeDocument.vector_store_file_id)
            .select_from(Assistant)
            .join(KnowledgeDocument, KnowledgeDocument.workspace_id == Assistant.workspace_id)
            .where(
                Assistant.id == assistant_id,
                Assistant.workspace_id == workspace_id,
                KnowledgeDocument.id.in_(document_ids),
                Assistant.vector_store_id.isnot(None),
                KnowledgeDocument.vector_store_file_id.isnot(None),
            )
        )
        targets.update(
            KnowledgeAttachmentTarget(assistant_id, row.id, workspace_id, row.vector_store_id, row.vector_store_file_id)
            for row in rows
        )
        await self.db.commit()
        failed = False
        for target in targets:
            try:
                await self.reconcile_attachment(target)
            except KnowledgeDeletionError:
                logger.exception(
                    f"Knowledge removal incomplete for assistant {assistant_id}, document {target.document_id}"
                )
                failed = True
        if failed:
            raise KnowledgeDeletionError()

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
            await self.db.commit()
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
            await self.db.commit()
            return KnowledgeReindexResult(
                status=KnowledgeSyncStatusEnum.SKIPPED,
                processed=0,
                failed=0,
                reason=KnowledgeSyncReasonEnum.NO_READY_DOCS,
            )

        store_id = await self._ensure_assistant_store(assistant)
        if store_id is None:
            return KnowledgeReindexResult(
                status=KnowledgeSyncStatusEnum.SKIPPED,
                processed=0,
                failed=0,
                reason=KnowledgeSyncReasonEnum.NO_READY_DOCS,
            )
        targets = [
            KnowledgeAttachmentTarget(assistant_id, doc.id, assistant.workspace_id, store_id, doc.vector_store_file_id)
            for doc in docs
        ]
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
        pending = [target for target in targets if target.file_id not in already_attached]
        limit = asyncio.Semaphore(MAX_CONCURRENT_STORE_CALLS)

        async def attach_one(target: KnowledgeAttachmentTarget) -> bool:
            async with limit:
                return await self.reconcile_attachment(target)

        outcomes = await asyncio.gather(*(attach_one(d) for d in pending), return_exceptions=True)
        processed = failed = 0
        for target, outcome in zip(pending, outcomes, strict=True):
            if isinstance(outcome, BaseException):
                logger.error(
                    f"Failed to attach doc {target.document_id} to assistant {assistant_id} store", exc_info=outcome
                )
                failed += 1
            elif outcome:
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
            await self.db.commit()
            return None

        workspace_id = assistant.workspace_id
        store_id = await self.get_assistant_vector_store_id(assistant_id)
        await self.db.commit()
        if store_id:
            await self._retire_store(assistant_id, workspace_id, store_id, KnowledgeDeletionError())
            await self.delete_retired_store(store_id, workspace_id)
        logger.warning(f"Purged knowledge index for assistant {assistant_id}")

        if reindex:
            return await self.reindex_assistant_store(assistant_id, KnowledgeSyncReasonEnum.FORCE)
        return None

    async def delete_document(self, doc_id: UUID, workspace_id: UUID) -> bool:
        found = False
        try:
            for _ in range(MAX_ATTACHMENT_RECONCILIATIONS):
                row = (
                    await lock_rows(
                        self.db,
                        select(KnowledgeDocument.vector_store_file_id, KnowledgeDocument.storage_key).where(
                            KnowledgeDocument.id == doc_id,
                            KnowledgeDocument.workspace_id == workspace_id,
                        ),
                    )
                ).one_or_none()
                if row is None:
                    await self.db.commit()
                    return found
                found = True
                file_id, storage_key = row
                stores = list(
                    (
                        await self.db.execute(
                            select(Assistant.id, Assistant.vector_store_id)
                            .join(
                                assistant_knowledge_documents,
                                Assistant.id == assistant_knowledge_documents.c.assistant_id,
                            )
                            .where(assistant_knowledge_documents.c.knowledge_document_id == doc_id)
                        )
                    ).all()
                )
                await self.db.execute(
                    delete(assistant_knowledge_documents).where(
                        assistant_knowledge_documents.c.knowledge_document_id == doc_id
                    )
                )
                await self.db.commit()
                failed = False
                for assistant_id, store_id in stores:
                    targets = (
                        [KnowledgeAttachmentTarget(assistant_id, doc_id, workspace_id, store_id, file_id)]
                        if store_id and file_id
                        else []
                    )
                    try:
                        await self.reconcile_removed_documents(assistant_id, workspace_id, [doc_id], targets)
                    except KnowledgeDeletionError:
                        failed = True
                if failed:
                    raise KnowledgeDeletionError()
                if file_id:
                    await self.backend.delete_file(file_id)
                await delete_file(storage_key)
                current = (
                    await lock_rows(
                        self.db,
                        select(KnowledgeDocument.vector_store_file_id).where(
                            KnowledgeDocument.id == doc_id, KnowledgeDocument.workspace_id == workspace_id
                        ),
                    )
                ).one_or_none()
                linked = await self.db.scalar(
                    select(exists().where(assistant_knowledge_documents.c.knowledge_document_id == doc_id))
                )
                if current is None:
                    await self.db.commit()
                    return True
                if current.vector_store_file_id == file_id and not linked:
                    await self.db.execute(delete(KnowledgeDocument).where(KnowledgeDocument.id == doc_id))
                    await self.db.commit()
                    logger.info(f"Deleted knowledge document {doc_id}")
                    return True
                await self.db.commit()
            raise KnowledgeDeletionError()
        except Exception as exc:
            await self.db.rollback()
            logger.exception(f"Knowledge deletion incomplete for document {doc_id}; keeping its DB record")
            raise KnowledgeDeletionError() from exc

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
