import hashlib
import logging
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import select

from src.enums.billing import CostCategoryEnum
from src.enums.knowledge import KnowledgeDocumentStatusEnum, WebsiteSourceStatusEnum
from src.infrastructure.db import db_context
from src.infrastructure.firecrawl import get_firecrawl_client
from src.infrastructure.storage import save_file
from src.models.knowledge_document import KnowledgeDocument
from src.models.website_page import WebsitePage
from src.models.website_source import WebsiteSource
from src.schemas.live_events import (
    LiveDocumentFailedEvent,
    LiveDocumentReadyEvent,
    LiveWebsiteCrawlCompleteEvent,
    LiveWebsiteCrawlFailedEvent,
    LiveWebsiteCrawlStartedEvent,
)
from src.services.cost_tracking import FIRECRAWL_COST_PER_PAGE, CostService
from src.services.live import publish_workspace_event
from src.taskiq import broker
from src.utils.cron_utils import cron_matches_now
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)
_STUCK_CRAWL_TIMEOUT_MINUTES = 30
_STUCK_PROCESSING_TIMEOUT_MINUTES = 10


@broker.task(retry_on_error=True, max_retries=2)
async def crawl_website_task(website_source_id: str) -> dict[str, Any]:
    from src.services.website_crawler import CrawlConfig, WebsiteCrawlerService  # circular: imports tasks

    source_id = UUID(website_source_id)
    logger.info(f"Starting website crawl for source {source_id}")

    async with db_context() as db:
        result = await db.execute(
            select(WebsiteSource).where(WebsiteSource.id == source_id).with_for_update(skip_locked=True)
        )
        source = result.scalar_one_or_none()

        if not source:
            logger.warning(f"Website source {source_id} not found or locked by another task")
            return {"status": "skipped", "message": "Источник не найден или заблокирован"}

        if source.status == WebsiteSourceStatusEnum.CRAWLING:
            logger.warning(f"Source {source_id} is already being crawled, skipping")
            return {"status": "skipped", "message": "Обход уже выполняется"}

        config = CrawlConfig.from_source(source)

        source.status = WebsiteSourceStatusEnum.CRAWLING
        source.error_message = None
        source.crawl_started_at = utcnow()
        await db.commit()

    await publish_workspace_event(
        config.workspace_id,
        LiveWebsiteCrawlStartedEvent(website_source_id=str(config.source_id)),
    )

    try:
        service = WebsiteCrawlerService(get_firecrawl_client())
        crawl_id = await service.start_crawl(config)

        async with db_context() as db:
            result = await db.execute(select(WebsiteSource).where(WebsiteSource.id == source_id))
            source = result.scalar_one()
            source.external_crawl_id = crawl_id
            await db.commit()

        return {"status": "started", "crawl_id": crawl_id}

    except Exception as e:
        logger.exception(f"Failed to start crawl for source {source_id}")

        try:
            async with db_context() as db:
                await WebsiteCrawlerService.finalize_failure(db, source_id, str(e))
        except Exception:
            logger.exception(f"Failed to mark source {source_id} as FAILED")

        await publish_workspace_event(
            config.workspace_id,
            LiveWebsiteCrawlFailedEvent(website_source_id=str(config.source_id), error=str(e)[:200]),
        )

        raise  # Let TaskIQ handle retry


@broker.task(retry_on_error=True, max_retries=2)
async def process_crawl_results_task(website_source_id: str, crawl_id: str | None) -> dict[str, Any]:
    # crawl_id may be None on manual retry — fall back to the value stored on the source row.
    from src.services.website_crawler import CrawlConfig, WebsiteCrawlerService  # circular: imports tasks

    source_id = UUID(website_source_id)
    logger.info(f"Processing crawl results for source {source_id} (crawl_id={crawl_id or '<from DB>'})")

    async with db_context() as db:
        result = await db.execute(select(WebsiteSource).where(WebsiteSource.id == source_id))
        source = result.scalar_one_or_none()
        if not source or source.status != WebsiteSourceStatusEnum.CRAWLING:
            logger.warning(f"Source {source_id} not found or not in CRAWLING state, skipping")
            return {"status": "skipped"}
        config = CrawlConfig.from_source(source)
        # Prefer crawl_id from webhook payload; fall back to DB (retry or manual dispatch).
        crawl_id = crawl_id or source.external_crawl_id or None

    if not crawl_id:
        logger.error(f"Source {source_id} has no crawl_id (not in payload or DB)")
        async with db_context() as db:
            await WebsiteCrawlerService.finalize_failure(db, source_id, "Missing crawl ID")
        return {"status": "error", "message": "Missing crawl ID"}

    try:
        service = WebsiteCrawlerService(get_firecrawl_client())
        crawl_result = await service.fetch_crawl_results(crawl_id, config)

        if crawl_result.total_pages_from_api > 0:
            await CostService.record_knowledge_cost(
                config.workspace_id,
                CostCategoryEnum.WEBSITE_CRAWL,
                "firecrawl",
                crawl_result.total_pages_from_api * FIRECRAWL_COST_PER_PAGE,
                detail={
                    "crawl_id": crawl_id,
                    "source_id": str(config.source_id),
                    "pages_crawled": crawl_result.total_pages_from_api,
                    "pages_kept": len(crawl_result.pages),
                },
            )

        async with db_context() as db:
            docs_to_dispatch = await service.persist_crawl_results(db, config, crawl_result)

        from src.taskiq.tasks.knowledge import process_knowledge_document_task

        for doc_id, ws_id in docs_to_dispatch:
            await process_knowledge_document_task.kiq(str(doc_id), str(ws_id))

    except Exception as e:
        logger.exception(f"Failed to process crawl results for source {source_id}")

        try:
            async with db_context() as db:
                await WebsiteCrawlerService.finalize_failure(db, source_id, str(e))
        except Exception:
            logger.exception(f"Failed to mark source {source_id} as FAILED")

        await publish_workspace_event(
            config.workspace_id,
            LiveWebsiteCrawlFailedEvent(website_source_id=str(config.source_id), error=str(e)[:200]),
        )

        raise  # let TaskIQ handle retry

    try:
        async with db_context() as db:
            await service.cleanup_stale_pages(db, config, crawl_result.seen_urls)
    except Exception:
        logger.exception(f"Failed to cleanup stale pages for source {source_id} (non-fatal)")

    try:
        async with db_context() as db:
            page_count, _workspace_id = await service.finalize_success(db, source_id)
    except Exception:
        logger.exception(f"Failed to finalize source {source_id} (non-fatal)")
        # Still return success — pages are persisted, stuck recovery will finalize later.
        return {"status": "partial", "message": "Persisted but finalize failed"}

    await publish_workspace_event(
        config.workspace_id,
        LiveWebsiteCrawlCompleteEvent(website_source_id=str(config.source_id), page_count=page_count),
    )

    return {"status": "success", "page_count": page_count}


@broker.task(retry_on_error=True, max_retries=2)
async def handle_crawl_failure_task(website_source_id: str, error: str) -> dict[str, Any]:
    from src.services.website_crawler import WebsiteCrawlerService  # circular: imports tasks

    source_id = UUID(website_source_id)
    logger.warning(f"Handling crawl failure for source {source_id}: {error}")

    async with db_context() as db:
        workspace_id = await WebsiteCrawlerService.finalize_failure(db, source_id, error)

    await publish_workspace_event(
        workspace_id,
        LiveWebsiteCrawlFailedEvent(website_source_id=website_source_id, error=error[:200]),
    )

    return {"status": "failed", "error": error}


@broker.task(retry_on_error=True, max_retries=2)
async def refresh_website_page_task(page_id: str, workspace_id: str) -> dict[str, Any]:
    from src.services.website_crawler import _MIN_WORD_COUNT, WebsiteCrawlerService  # circular: imports tasks

    ws_id = UUID(workspace_id)
    pg_id = UUID(page_id)
    logger.info(f"Refreshing website page {pg_id}")

    async with db_context() as db:
        result = await db.execute(select(WebsitePage).where(WebsitePage.id == pg_id))
        page = result.scalar_one_or_none()
        if not page:
            return {"status": "error", "message": "Страница не найдена"}

        previous_status = page.status
        page_url = page.url
        page_path = page.path
        page_content_hash = page.content_hash
        page_title = page.title
        knowledge_document_id = page.knowledge_document_id
        website_source_id_val = page.website_source_id

        page.status = KnowledgeDocumentStatusEnum.PROCESSING
        page.error_message = None
        await db.commit()

    try:
        scrape_result = await get_firecrawl_client().scrape(page_url, formats=["markdown"])

        await CostService.record_knowledge_cost(
            ws_id,
            CostCategoryEnum.WEBSITE_CRAWL,
            "firecrawl",
            FIRECRAWL_COST_PER_PAGE,
            detail={"page_url": page_url, "source_id": str(website_source_id_val)},
        )

        markdown = str(scrape_result.markdown) if scrape_result.markdown else ""
        word_count = len(markdown.split())
        title = scrape_result.metadata.title if scrape_result.metadata and scrape_result.metadata.title else None
        content_hash = hashlib.sha256(WebsiteCrawlerService._normalize_markdown(markdown).encode()).hexdigest()

    except Exception as e:
        logger.exception(f"Error scraping page {pg_id}")
        try:
            async with db_context() as db:
                result = await db.execute(select(WebsitePage).where(WebsitePage.id == pg_id))
                page = result.scalar_one_or_none()
                if page:
                    page.status = KnowledgeDocumentStatusEnum.FAILED
                    page.error_message = str(e)[:500]
                    await db.commit()
                    if knowledge_document_id:
                        await publish_workspace_event(
                            ws_id,
                            LiveDocumentFailedEvent(
                                document_id=str(knowledge_document_id), filename=page_path, error=str(e)[:200]
                            ),
                        )
        except Exception:
            logger.exception("Failed to update page status after scrape error")
        return {"status": "error", "message": str(e)}

    async with db_context() as db:
        try:
            result = await db.execute(select(WebsitePage).where(WebsitePage.id == pg_id))
            page = result.scalar_one_or_none()
            if not page:
                return {"status": "error", "message": "Page disappeared"}

            if not markdown.strip() or word_count < _MIN_WORD_COUNT:
                page.status = KnowledgeDocumentStatusEnum.FAILED
                page.error_message = "Page returned insufficient content"
                await db.commit()
                await publish_workspace_event(
                    ws_id,
                    LiveDocumentFailedEvent(
                        document_id=str(knowledge_document_id) if knowledge_document_id else "",
                        filename=page_path,
                        error="Insufficient content",
                    ),
                )
                return {"status": "error", "message": "Insufficient content"}

            if content_hash == page_content_hash and previous_status == KnowledgeDocumentStatusEnum.READY:
                page.status = KnowledgeDocumentStatusEnum.READY
                page.last_crawled_at = utcnow()
                await db.commit()
                await publish_workspace_event(
                    ws_id,
                    LiveDocumentReadyEvent(
                        document_id=str(knowledge_document_id) if knowledge_document_id else "",
                        filename=page_path,
                    ),
                )
                return {"status": "unchanged"}

            page.title = title or page_title
            page.content_hash = content_hash
            page.word_count = word_count
            page.last_crawled_at = utcnow()

            if knowledge_document_id:
                doc_result = await db.execute(
                    select(KnowledgeDocument).where(KnowledgeDocument.id == knowledge_document_id)
                )
                doc = doc_result.scalar_one_or_none()
                if doc:
                    content_bytes = markdown.encode("utf-8")
                    await save_file(doc.storage_key, content_bytes, content_type="text/markdown")
                    doc.file_size = len(content_bytes)
                    doc.status = KnowledgeDocumentStatusEnum.PROCESSING
                    await db.commit()

                    from src.taskiq.tasks.knowledge import process_knowledge_document_task

                    await process_knowledge_document_task.kiq(str(doc.id), workspace_id)
                    return {"status": "success", "page_id": page_id}

            page.status = previous_status
            await db.commit()
            return {"status": "error", "message": "No knowledge document linked"}

        except Exception as e:
            logger.exception(f"Error persisting refresh results for page {pg_id}")
            try:
                result = await db.execute(select(WebsitePage).where(WebsitePage.id == pg_id))
                page = result.scalar_one_or_none()
                if page:
                    page.status = KnowledgeDocumentStatusEnum.FAILED
                    page.error_message = str(e)[:500]
                    await db.commit()
            except Exception:
                logger.exception("Failed to update page status after error")
            return {"status": "error", "message": str(e)}


@broker.task(schedule=[{"cron": "* * * * *"}])  # every minute
async def process_recurring_website_crawls_task() -> dict[str, Any]:
    async with db_context() as db:
        try:
            now = utcnow()

            # Recover documents stuck in PROCESSING (worker crash / OOM).
            doc_cutoff = now - timedelta(minutes=_STUCK_PROCESSING_TIMEOUT_MINUTES)
            stuck_docs_result = await db.execute(
                select(KnowledgeDocument).where(
                    KnowledgeDocument.status == KnowledgeDocumentStatusEnum.PROCESSING,
                    KnowledgeDocument.updated_at < doc_cutoff,
                )
            )
            stuck_docs = list(stuck_docs_result.scalars().all())
            recovered_docs = 0
            for doc in stuck_docs:
                logger.warning(
                    "Recovering stuck document %s (updated_at %s)",
                    doc.id,
                    doc.updated_at,
                )
                doc.status = KnowledgeDocumentStatusEnum.FAILED
                doc.error_message = "Processing timed out — will retry on next crawl"

                page_result = await db.execute(select(WebsitePage).where(WebsitePage.knowledge_document_id == doc.id))
                if page := page_result.scalar_one_or_none():
                    page.status = KnowledgeDocumentStatusEnum.FAILED
                    page.error_message = "Processing timed out"

                recovered_docs += 1
            if recovered_docs:
                await db.commit()
                logger.info("Recovered %d stuck documents", recovered_docs)

            stuck_cutoff = now - timedelta(minutes=_STUCK_CRAWL_TIMEOUT_MINUTES)
            stuck_result = await db.execute(
                select(WebsiteSource).where(
                    WebsiteSource.status == WebsiteSourceStatusEnum.CRAWLING,
                    WebsiteSource.crawl_started_at.isnot(None),
                    WebsiteSource.crawl_started_at < stuck_cutoff,
                )
            )
            stuck_sources = list(stuck_result.scalars().all())
            recovered = 0
            for source in stuck_sources:
                logger.warning(
                    "Recovering stuck crawl for source %s (started at %s)",
                    source.id,
                    source.crawl_started_at,
                )
                source.status = WebsiteSourceStatusEnum.FAILED
                source.error_message = "Crawl timed out and was automatically recovered"
                source.crawl_started_at = None
                source.external_crawl_id = None
                recovered += 1
            if recovered:
                await db.commit()

            result = await db.execute(
                select(WebsiteSource).where(
                    WebsiteSource.cron_expression.isnot(None),
                    WebsiteSource.status != WebsiteSourceStatusEnum.CRAWLING,
                )
            )
            sources = list(result.scalars().all())

            triggered = 0
            for source in sources:
                if cron_matches_now(source.cron_expression, now):
                    await crawl_website_task.kiq(str(source.id))
                    triggered += 1
                    logger.info(f"Triggered recurring crawl for website source {source.id}")

            return {
                "recovered_docs": recovered_docs,
                "recovered_sources": recovered,
                "checked": len(sources),
                "triggered": triggered,
            }

        except Exception as e:
            logger.exception("Error processing recurring website crawls")
            return {"status": "error", "message": str(e)}
