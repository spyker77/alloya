import logging
from urllib.parse import urlparse
from uuid import UUID

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.knowledge import KnowledgeDocumentStatusEnum
from src.infrastructure.db import get_db
from src.infrastructure.storage import get_file, save_file
from src.models.assistant import assistant_knowledge_documents
from src.models.knowledge_document import KnowledgeDocument
from src.models.website_page import WebsitePage
from src.models.website_source import WebsiteSource
from src.schemas.website_knowledge import WebsitePageUpdate, WebsiteSourceCreate, WebsiteSourceUpdate
from src.services.knowledge import KnowledgeService
from src.taskiq.tasks.knowledge import process_knowledge_document_task
from src.utils.db_utils import paginate

logger = logging.getLogger(__name__)


class WebsiteKnowledgeService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def list_sources(
        self,
        workspace_id: UUID,
        page: int = 1,
        page_size: int = 10,
    ) -> tuple[list[WebsiteSource], int]:
        query = (
            select(WebsiteSource)
            .where(WebsiteSource.workspace_id == workspace_id)
            .order_by(WebsiteSource.created_at.desc())
        )
        return await paginate(self.db, query, page=page, page_size=page_size)

    async def get_source(self, source_id: UUID, workspace_id: UUID) -> WebsiteSource | None:
        result = await self.db.execute(
            select(WebsiteSource).where(
                WebsiteSource.id == source_id,
                WebsiteSource.workspace_id == workspace_id,
            )
        )
        return result.scalar_one_or_none()

    async def create_source(self, data: WebsiteSourceCreate, workspace_id: UUID) -> WebsiteSource:
        name = data.name
        if not name:
            parsed = urlparse(str(data.url))
            name = parsed.netloc or str(data.url)

        source = WebsiteSource(
            url=str(data.url),
            name=name,
            max_depth=data.max_depth,
            max_pages=data.max_pages,
            cron_expression=data.cron_expression,
            include_paths=data.include_paths,
            exclude_paths=data.exclude_paths,
            workspace_id=workspace_id,
        )
        self.db.add(source)
        await self.db.commit()
        return source

    async def update_source(self, source: WebsiteSource, data: WebsiteSourceUpdate) -> WebsiteSource:
        update_data = data.model_dump(exclude_unset=True)
        for key, value in update_data.items():
            setattr(source, key, value)

        await self.db.commit()
        return source

    async def delete_source(self, source: WebsiteSource) -> None:
        workspace_id = source.workspace_id

        result = await self.db.execute(select(WebsitePage).where(WebsitePage.website_source_id == source.id))
        pages = list(result.scalars().all())

        knowledge_service = KnowledgeService(self.db)
        for page in pages:
            if page.knowledge_document_id:
                await knowledge_service.delete_document(page.knowledge_document_id, workspace_id)

        # Pages cascade via DB.
        await self.db.delete(source)
        await self.db.commit()

        await KnowledgeService.invalidate_cache(workspace_id)

    @staticmethod
    async def sync_website_page_status(
        db: AsyncSession,
        knowledge_document_id: UUID,
        status: KnowledgeDocumentStatusEnum,
        error_message: str | None = None,
    ) -> None:
        result = await db.execute(select(WebsitePage).where(WebsitePage.knowledge_document_id == knowledge_document_id))
        page = result.scalar_one_or_none()
        if page:
            page.status = status
            if error_message is not None:
                page.error_message = error_message
            logger.info(f"Synced WebsitePage {page.id} status to {status.value}")

    async def list_pages(self, source_id: UUID, page: int = 1, page_size: int = 10) -> tuple[list[WebsitePage], int]:
        query = select(WebsitePage).where(WebsitePage.website_source_id == source_id).order_by(WebsitePage.path.asc())
        return await paginate(self.db, query, page=page, page_size=page_size)

    async def get_page(self, page_id: UUID, source_id: UUID) -> WebsitePage | None:
        result = await self.db.execute(
            select(WebsitePage).where(
                WebsitePage.id == page_id,
                WebsitePage.website_source_id == source_id,
            )
        )
        return result.scalar_one_or_none()

    async def get_page_content(self, page: WebsitePage) -> str | None:
        if not page.knowledge_document_id:
            return None

        doc_result = await self.db.execute(
            select(KnowledgeDocument).where(KnowledgeDocument.id == page.knowledge_document_id)
        )
        doc = doc_result.scalar_one_or_none()
        if not doc:
            return None

        file_data = await get_file(doc.storage_key)
        if not file_data:
            return None

        return file_data.decode("utf-8")

    async def update_page(self, page: WebsitePage, data: WebsitePageUpdate, workspace_id: UUID) -> WebsitePage:
        reindex_doc_id: UUID | None = None
        if data.content is not None and page.knowledge_document_id:
            doc_result = await self.db.execute(
                select(KnowledgeDocument).where(KnowledgeDocument.id == page.knowledge_document_id)
            )
            doc = doc_result.scalar_one_or_none()
            if doc:
                content_bytes = data.content.encode("utf-8")
                await save_file(doc.storage_key, content_bytes, content_type="text/markdown")
                doc.file_size = len(content_bytes)
                doc.status = KnowledgeDocumentStatusEnum.PROCESSING
                reindex_doc_id = doc.id

            # Auto-lock on manual edit.
            page.is_locked = True

        if data.is_locked is not None:
            page.is_locked = data.is_locked

        await self.db.commit()

        if reindex_doc_id:
            await process_knowledge_document_task.kiq(str(reindex_doc_id), str(workspace_id))

        return page

    async def delete_page(self, page: WebsitePage, workspace_id: UUID) -> None:
        if page.knowledge_document_id:
            knowledge_service = KnowledgeService(self.db)
            await knowledge_service.delete_document(page.knowledge_document_id, workspace_id)

        await self.db.delete(page)
        await self.db.commit()

        await KnowledgeService.invalidate_cache(workspace_id)

    async def link_all_pages_to_assistant(self, source_id: UUID, assistant_id: UUID) -> int:
        result = await self.db.execute(
            select(WebsitePage.knowledge_document_id).where(
                WebsitePage.website_source_id == source_id,
                WebsitePage.knowledge_document_id.isnot(None),
                WebsitePage.status == KnowledgeDocumentStatusEnum.READY,
            )
        )
        all_doc_ids = {row[0] for row in result.fetchall()}
        if not all_doc_ids:
            return 0

        existing = await self.db.execute(
            select(assistant_knowledge_documents.c.knowledge_document_id).where(
                assistant_knowledge_documents.c.assistant_id == assistant_id,
                assistant_knowledge_documents.c.knowledge_document_id.in_(all_doc_ids),
            )
        )
        new_doc_ids = all_doc_ids - {row[0] for row in existing.fetchall()}

        if new_doc_ids:
            await self.db.execute(
                assistant_knowledge_documents.insert(),
                [{"assistant_id": assistant_id, "knowledge_document_id": did} for did in new_doc_ids],
            )
        await self.db.commit()
        return len(new_doc_ids)

    async def unlink_all_pages_from_assistant(self, source_id: UUID, assistant_id: UUID) -> int:
        result = await self.db.execute(
            select(WebsitePage.knowledge_document_id).where(
                WebsitePage.website_source_id == source_id,
                WebsitePage.knowledge_document_id.isnot(None),
            )
        )
        doc_ids = {row[0] for row in result.fetchall()}
        if not doc_ids:
            return 0

        delete_result = await self.db.execute(
            assistant_knowledge_documents.delete().where(
                assistant_knowledge_documents.c.assistant_id == assistant_id,
                assistant_knowledge_documents.c.knowledge_document_id.in_(doc_ids),
            )
        )
        await self.db.commit()
        return delete_result.rowcount  # type: ignore[return-value]

    async def get_linked_source_ids(self, assistant_id: UUID, workspace_id: UUID) -> list[str]:
        result = await self.db.execute(
            select(WebsiteSource.id.distinct())
            .join(WebsitePage, WebsitePage.website_source_id == WebsiteSource.id)
            .join(
                assistant_knowledge_documents,
                assistant_knowledge_documents.c.knowledge_document_id == WebsitePage.knowledge_document_id,
            )
            .where(
                assistant_knowledge_documents.c.assistant_id == assistant_id,
                WebsiteSource.workspace_id == workspace_id,
            )
        )
        return [str(row[0]) for row in result.fetchall()]


async def get_website_knowledge_service(db: AsyncSession = Depends(get_db)) -> WebsiteKnowledgeService:
    return WebsiteKnowledgeService(db)
