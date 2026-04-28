import hashlib
import logging
import re
from dataclasses import dataclass, field
from urllib.parse import urlparse
from uuid import UUID, uuid4

from firecrawl import AsyncFirecrawl
from firecrawl.v2.types import WebhookConfig
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import CONFIG
from src.enums.knowledge import KnowledgeDocumentStatusEnum, KnowledgeSourceTypeEnum, WebsiteSourceStatusEnum
from src.infrastructure.storage import save_file
from src.models.knowledge_document import KnowledgeDocument
from src.models.website_page import WebsitePage
from src.models.website_source import WebsiteSource
from src.services.knowledge import KnowledgeService
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)
# Non-content paths excluded from crawl — waste credits and pollute RAG.
_EXCLUDE_PATHS = ["/404", "/search", "/admin", "/login", "/api"]

# Below this → redirect stubs, login walls, etc.
_MIN_WORD_COUNT = 15


@dataclass(frozen=True)
class CrawlConfig:
    source_id: UUID
    workspace_id: UUID
    url: str
    max_pages: int
    max_depth: int
    include_paths: list[str] | None
    exclude_paths: list[str] | None

    @classmethod
    def from_source(cls, source: WebsiteSource) -> "CrawlConfig":
        return cls(
            source_id=source.id,
            workspace_id=source.workspace_id,
            url=source.url,
            max_pages=source.max_pages,
            max_depth=source.max_depth,
            include_paths=source.include_paths,
            exclude_paths=source.exclude_paths,
        )


@dataclass
class CrawledPage:
    url: str
    title: str | None
    markdown: str
    word_count: int
    content_hash: str


@dataclass
class CrawlResult:
    pages: list[CrawledPage] = field(default_factory=list)
    seen_urls: set[str] = field(default_factory=set)
    total_pages_from_api: int = 0  # raw page count before filtering (provider credits consumed)


@dataclass
class _PageChange:
    crawled: CrawledPage
    is_new: bool
    existing_page: WebsitePage | None = None


class WebsiteCrawlerService:
    def __init__(self, client: AsyncFirecrawl):
        self.client = client

    async def start_crawl(self, config: CrawlConfig) -> str:
        exclude = list(set(_EXCLUDE_PATHS + (config.exclude_paths or [])))
        include = config.include_paths if config.include_paths else None

        webhook_url = f"https://{CONFIG.DOMAIN}/api/webhook/crawl"

        crawl_kwargs: dict = {
            "url": config.url,
            "limit": config.max_pages,
            "max_discovery_depth": config.max_depth,
            "scrape_options": {"formats": ["markdown"]},
            "exclude_paths": exclude,
            "ignore_query_parameters": True,
            "webhook": WebhookConfig(
                url=webhook_url,
                metadata={"source_id": str(config.source_id), "workspace_id": str(config.workspace_id)},
                events=["completed", "failed"],
            ),
        }
        if include:
            crawl_kwargs["include_paths"] = include

        response = await self.client.start_crawl(**crawl_kwargs)
        logger.info(f"Started crawl {response.id} for source {config.source_id}")
        return response.id

    async def fetch_crawl_results(self, crawl_id: str, config: CrawlConfig) -> CrawlResult:
        snapshot = await self.client.get_crawl_status(crawl_id)

        raw_data = snapshot.data or []
        result = CrawlResult(total_pages_from_api=len(raw_data))
        for doc in raw_data:
            markdown = str(doc.markdown) if doc.markdown else ""
            word_count = len(markdown.split())
            if not markdown.strip() or word_count < _MIN_WORD_COUNT:
                continue

            meta = doc.metadata
            doc_url = (meta.url if meta and meta.url else None) or config.url
            title = meta.title if meta and meta.title else None
            content_hash = hashlib.sha256(self._normalize_markdown(markdown).encode()).hexdigest()
            normalized_url = self._normalize_url(doc_url)

            result.seen_urls.add(normalized_url)
            result.pages.append(
                CrawledPage(
                    url=doc_url,
                    title=title,
                    markdown=markdown,
                    word_count=word_count,
                    content_hash=content_hash,
                )
            )

        return result

    async def persist_crawl_results(
        self,
        db: AsyncSession,
        config: CrawlConfig,
        crawl_result: CrawlResult,
    ) -> list[tuple[UUID, UUID]]:
        existing_pages = await self._load_existing_pages(db, config.source_id)

        page_changes: list[_PageChange] = []
        docs_to_dispatch_locked: list[tuple[UUID, UUID]] = []

        for page in crawl_result.pages:
            normalized_url = self._normalize_url(page.url)
            existing_page = existing_pages.get(normalized_url)

            # Locked: preserve content but retry failed processing.
            if existing_page and existing_page.is_locked:
                if existing_page.status == KnowledgeDocumentStatusEnum.FAILED and existing_page.knowledge_document_id:
                    logger.info(f"Retrying failed locked page: {page.url}")
                    existing_page.status = KnowledgeDocumentStatusEnum.PROCESSING
                    existing_page.last_crawled_at = utcnow()
                    docs_to_dispatch_locked.append((existing_page.knowledge_document_id, config.workspace_id))
                else:
                    logger.debug(f"Page is locked, skipping: {page.url}")
                continue

            # Skip unchanged pages UNLESS previous processing failed.
            if existing_page and existing_page.content_hash == page.content_hash:
                if existing_page.status != KnowledgeDocumentStatusEnum.FAILED:
                    logger.debug(f"Content unchanged for: {page.url}")
                    existing_page.last_crawled_at = utcnow()
                    continue
                logger.info(f"Retrying failed page with unchanged content: {page.url}")

            page_changes.append(_PageChange(crawled=page, is_new=existing_page is None, existing_page=existing_page))

        docs_to_dispatch: list[tuple[UUID, UUID]] = []

        for change in page_changes:
            path = urlparse(change.crawled.url).path or "/"

            if change.is_new:
                doc = self._build_knowledge_document(config.workspace_id, change.crawled)
                db.add(doc)
                await self._save_document_file(doc, change.crawled.markdown)

                page = WebsitePage(
                    id=uuid4(),
                    url=self._normalize_url(change.crawled.url),
                    path=path,
                    title=change.crawled.title,
                    content_hash=change.crawled.content_hash,
                    word_count=change.crawled.word_count,
                    status=KnowledgeDocumentStatusEnum.PROCESSING,
                    last_crawled_at=utcnow(),
                    website_source_id=config.source_id,
                    knowledge_document_id=doc.id,
                )
                db.add(page)
                docs_to_dispatch.append((doc.id, config.workspace_id))
            else:
                existing = change.existing_page
                assert existing is not None, "PageChange.is_new=False requires existing_page"
                existing.title = change.crawled.title
                existing.content_hash = change.crawled.content_hash
                existing.word_count = change.crawled.word_count
                existing.last_crawled_at = utcnow()
                existing.path = path
                existing.status = KnowledgeDocumentStatusEnum.PROCESSING

                if existing.knowledge_document_id:
                    doc = await self._get_knowledge_document(db, existing.knowledge_document_id)
                    if doc:
                        await self._save_document_file(doc, change.crawled.markdown)
                        doc.file_size = len(change.crawled.markdown.encode("utf-8"))
                        doc.status = KnowledgeDocumentStatusEnum.PROCESSING
                        docs_to_dispatch.append((doc.id, config.workspace_id))

        await db.commit()

        return docs_to_dispatch + docs_to_dispatch_locked

    async def cleanup_stale_pages(self, db: AsyncSession, config: CrawlConfig, seen_urls: set[str]) -> None:
        existing_pages = await self._load_existing_pages(db, config.source_id)
        stale_pages = [page for url, page in existing_pages.items() if url not in seen_urls and not page.is_locked]
        if not stale_pages:
            return

        knowledge_service = KnowledgeService(db)
        for page in stale_pages:
            if page.knowledge_document_id:
                await knowledge_service.delete_document(page.knowledge_document_id, config.workspace_id)
            await db.delete(page)
            logger.info(f"Removed stale page: {page.url}")

        await db.commit()

    @staticmethod
    async def finalize_success(db: AsyncSession, source_id: UUID) -> tuple[int, UUID]:
        result = await db.execute(select(WebsiteSource).where(WebsiteSource.id == source_id))
        source = result.scalar_one()

        source.status = WebsiteSourceStatusEnum.IDLE
        source.last_crawled_at = utcnow()
        source.crawl_started_at = None
        source.external_crawl_id = None

        count_result = await db.execute(
            select(func.count()).select_from(WebsitePage).where(WebsitePage.website_source_id == source.id)
        )
        source.page_count = count_result.scalar() or 0
        await db.commit()

        return source.page_count, source.workspace_id

    @staticmethod
    async def finalize_failure(db: AsyncSession, source_id: UUID, error: str) -> UUID:
        result = await db.execute(select(WebsiteSource).where(WebsiteSource.id == source_id))
        source = result.scalar_one()

        source.status = WebsiteSourceStatusEnum.FAILED
        source.error_message = error[:500]
        source.crawl_started_at = None
        source.external_crawl_id = None
        await db.commit()

        return source.workspace_id

    @staticmethod
    def _build_knowledge_document(workspace_id: UUID, page: CrawledPage) -> KnowledgeDocument:
        doc_id = uuid4()
        filename = WebsiteCrawlerService._url_to_filename(page.url)
        content_bytes = page.markdown.encode("utf-8")
        storage_key = f"knowledge/{workspace_id}/{doc_id}/{filename}"

        return KnowledgeDocument(
            id=doc_id,
            filename=filename,
            original_filename=page.title or filename,
            content_type="text/markdown",
            file_size=len(content_bytes),
            storage_key=storage_key,
            workspace_id=workspace_id,
            status=KnowledgeDocumentStatusEnum.PROCESSING,
            source_type=KnowledgeSourceTypeEnum.WEBSITE,
        )

    @staticmethod
    async def _save_document_file(doc: KnowledgeDocument, markdown: str) -> None:
        content_bytes = markdown.encode("utf-8")
        await save_file(doc.storage_key, content_bytes, content_type="text/markdown")

    @staticmethod
    async def _get_knowledge_document(db: AsyncSession, doc_id: UUID) -> KnowledgeDocument | None:
        result = await db.execute(select(KnowledgeDocument).where(KnowledgeDocument.id == doc_id))
        return result.scalar_one_or_none()

    @staticmethod
    async def _load_existing_pages(db: AsyncSession, website_source_id: UUID) -> dict[str, WebsitePage]:
        result = await db.execute(select(WebsitePage).where(WebsitePage.website_source_id == website_source_id))
        pages = result.scalars().all()
        return {WebsiteCrawlerService._normalize_url(page.url): page for page in pages}

    @staticmethod
    def _normalize_markdown(md: str) -> str:
        lines = [line.rstrip() for line in md.splitlines()]
        text = "\n".join(lines).strip()
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text

    @staticmethod
    def _normalize_url(url: str) -> str:
        parsed = urlparse(url)
        path = parsed.path.rstrip("/") or "/"
        return f"{parsed.scheme}://{parsed.netloc}{path}"

    @staticmethod
    def _url_to_filename(url: str) -> str:
        parsed = urlparse(url)
        path = parsed.path.strip("/").replace("/", "_") or "index"
        return f"{path}.md"
