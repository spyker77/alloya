import hashlib
from contextlib import asynccontextmanager
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import select

from src.enums.knowledge import KnowledgeDocumentStatusEnum, WebsiteSourceStatusEnum
from src.infrastructure.storage import save_file
from src.models.website_source import WebsiteSource
from src.services.website_crawler import WebsiteCrawlerService
from src.taskiq.tasks.website import (
    crawl_website_task,
    handle_crawl_failure_task,
    process_crawl_results_task,
    process_recurring_website_crawls_task,
    refresh_website_page_task,
)
from src.utils.time_utils import utcnow


async def test_crawl_website_task_already_crawling(db_session, test_user, create_website_source):
    source = await create_website_source(status=WebsiteSourceStatusEnum.CRAWLING)

    result = await crawl_website_task(str(source.id))

    assert result["status"] == "skipped"
    assert "Обход уже выполняется" in result["message"]


async def test_crawl_website_task_starts_and_returns(
    db_session,
    test_user,
    create_website_source,
    mock_crawler_service,
    mock_firecrawl_client,
):
    source = await create_website_source()
    source_id = source.id

    mock_cls, mock_instance = mock_crawler_service(source.workspace_id)
    mock_instance.start_crawl = AsyncMock(return_value="fc-crawl-123")

    with (
        patch("src.services.website_crawler.WebsiteCrawlerService", mock_cls),
        patch("src.taskiq.tasks.website.publish_workspace_event", new_callable=AsyncMock),
    ):
        result = await crawl_website_task(str(source_id))

    assert result["status"] == "started"
    assert result["crawl_id"] == "fc-crawl-123"

    # Verify crawl_id was stored in the DB.
    await db_session.rollback()
    db_result = await db_session.execute(select(WebsiteSource).where(WebsiteSource.id == source_id))
    source = db_result.scalar_one()
    assert source.external_crawl_id == "fc-crawl-123"
    assert source.status == WebsiteSourceStatusEnum.CRAWLING


async def test_crawl_website_task_error_sets_failed(
    db_session,
    test_user,
    create_website_source,
    mock_crawler_service,
    mock_firecrawl_client,
):
    source = await create_website_source()
    source_id = source.id

    mock_cls, mock_instance = mock_crawler_service(source.workspace_id)
    mock_instance.start_crawl = AsyncMock(side_effect=RuntimeError("Firecrawl API error"))

    with (
        patch("src.services.website_crawler.WebsiteCrawlerService", mock_cls),
        patch("src.taskiq.tasks.website.publish_workspace_event", new_callable=AsyncMock),
        pytest.raises(RuntimeError, match="Firecrawl API error"),
    ):
        await crawl_website_task(str(source_id))

    # The task uses separate DB sessions, so we must re-read from DB to see the changes.
    await db_session.rollback()
    result = await db_session.execute(select(WebsiteSource).where(WebsiteSource.id == source_id))
    source = result.scalar_one()
    assert source.status == WebsiteSourceStatusEnum.FAILED
    assert "Firecrawl API error" in source.error_message


async def test_process_crawl_results_task_success(
    db_session,
    test_user,
    create_website_source,
    mock_crawler_service,
    mock_firecrawl_client,
):
    source = await create_website_source(status=WebsiteSourceStatusEnum.CRAWLING)
    source.external_crawl_id = "fc-crawl-456"
    await db_session.commit()

    doc_id, ws_id = uuid4(), source.workspace_id
    mock_cls, mock_instance = mock_crawler_service(source.workspace_id, page_count=3)
    mock_instance.persist_crawl_results = AsyncMock(return_value=[(doc_id, ws_id)])

    with (
        patch("src.services.website_crawler.WebsiteCrawlerService", mock_cls),
        patch("src.taskiq.tasks.website.publish_workspace_event", new_callable=AsyncMock),
        patch("src.taskiq.tasks.knowledge.process_knowledge_document_task") as mock_doc_task,
    ):
        mock_doc_task.kiq = AsyncMock()
        result = await process_crawl_results_task(str(source.id), "fc-crawl-456")

    assert result["status"] == "success"
    assert result["page_count"] == 3
    mock_doc_task.kiq.assert_called_once_with(str(doc_id), str(ws_id))


async def test_process_crawl_results_task_crawl_id_from_db(
    db_session,
    test_user,
    create_website_source,
    mock_crawler_service,
    mock_firecrawl_client,
):
    source = await create_website_source(status=WebsiteSourceStatusEnum.CRAWLING)
    source.external_crawl_id = "fc-from-db"
    await db_session.commit()

    mock_cls, mock_instance = mock_crawler_service(source.workspace_id, page_count=0)

    with (
        patch("src.services.website_crawler.WebsiteCrawlerService", mock_cls),
        patch("src.taskiq.tasks.website.publish_workspace_event", new_callable=AsyncMock),
        patch("src.taskiq.tasks.knowledge.process_knowledge_document_task") as mock_doc_task,
    ):
        mock_doc_task.kiq = AsyncMock()
        # Missing crawl_id — should fall back to DB value.
        result = await process_crawl_results_task(str(source.id), None)

    assert result["status"] == "success"
    mock_instance.fetch_crawl_results.assert_called_once()
    assert mock_instance.fetch_crawl_results.call_args[0][0] == "fc-from-db"


async def test_process_crawl_results_task_skips_non_crawling(db_session, test_user, create_website_source):
    source = await create_website_source(status=WebsiteSourceStatusEnum.IDLE)

    result = await process_crawl_results_task(str(source.id), "fc-123")

    assert result["status"] == "skipped"


async def test_process_crawl_results_task_missing_crawl_id(db_session, test_user, create_website_source):
    source = await create_website_source(status=WebsiteSourceStatusEnum.CRAWLING)

    result = await process_crawl_results_task(str(source.id), None)

    assert result["status"] == "error"
    assert "Missing crawl ID" in result["message"]


async def test_process_crawl_results_task_error_sets_failed(
    db_session,
    test_user,
    create_website_source,
    mock_crawler_service,
    mock_firecrawl_client,
):
    source = await create_website_source(status=WebsiteSourceStatusEnum.CRAWLING)
    source_id = source.id
    await db_session.commit()

    mock_cls, mock_instance = mock_crawler_service(source.workspace_id)
    mock_instance.fetch_crawl_results = AsyncMock(side_effect=RuntimeError("API timeout"))

    with (
        patch("src.services.website_crawler.WebsiteCrawlerService", mock_cls),
        patch("src.taskiq.tasks.website.publish_workspace_event", new_callable=AsyncMock),
        pytest.raises(RuntimeError, match="API timeout"),
    ):
        await process_crawl_results_task(str(source_id), "fc-crawl-789")

    # Task uses separate db_context() sessions — rollback + expunge to see committed changes.
    await db_session.rollback()
    db_session.expire_all()
    result = await db_session.execute(select(WebsiteSource).where(WebsiteSource.id == source_id))
    source = result.scalar_one()
    assert source.status == WebsiteSourceStatusEnum.FAILED
    assert "API timeout" in source.error_message


async def test_handle_crawl_failure_task(db_session, test_user, create_website_source):
    source = await create_website_source(status=WebsiteSourceStatusEnum.CRAWLING)
    source_id = source.id

    with patch("src.taskiq.tasks.website.publish_workspace_event", new_callable=AsyncMock):
        result = await handle_crawl_failure_task(str(source_id), "Crawl timed out on Firecrawl side")

    assert result["status"] == "failed"

    await db_session.rollback()
    db_result = await db_session.execute(select(WebsiteSource).where(WebsiteSource.id == source_id))
    source = db_result.scalar_one()
    assert source.status == WebsiteSourceStatusEnum.FAILED
    assert "Crawl timed out" in source.error_message


async def test_refresh_website_page_task_insufficient_content(
    db_session,
    test_user,
    create_website_source,
    create_website_page,
    mock_firecrawl_client,
):
    source = await create_website_source()
    page = await create_website_page(source)

    scrape_result = MagicMock()
    scrape_result.markdown = "too short"
    scrape_result.metadata = None
    mock_firecrawl_client.scrape = AsyncMock(return_value=scrape_result)

    with patch("src.taskiq.tasks.website.publish_workspace_event", new_callable=AsyncMock):
        result = await refresh_website_page_task(str(page.id), str(test_user.workspace_id))

    assert result["status"] == "error"
    assert "Insufficient content" in result["message"]


async def test_refresh_website_page_task_unchanged_content(
    db_session,
    test_user,
    create_website_source,
    create_website_page,
    create_knowledge_document,
    mock_firecrawl_client,
):
    source = await create_website_source()
    content = "This is enough content to pass the minimum word count filter for testing purposes in the crawler."

    doc = await create_knowledge_document(status=KnowledgeDocumentStatusEnum.READY, chunk_count=5)

    content_hash = hashlib.sha256(WebsiteCrawlerService._normalize_markdown(content).encode()).hexdigest()
    page = await create_website_page(
        source,
        content_hash=content_hash,
        knowledge_document_id=doc.id,
        status=KnowledgeDocumentStatusEnum.READY,
    )

    scrape_result = MagicMock()
    scrape_result.markdown = content
    meta = MagicMock()
    meta.title = "Test"
    scrape_result.metadata = meta
    mock_firecrawl_client.scrape = AsyncMock(return_value=scrape_result)

    result = await refresh_website_page_task(str(page.id), str(test_user.workspace_id))

    assert result["status"] == "unchanged"


async def test_refresh_website_page_task_success_reprocesses(
    db_session,
    test_user,
    create_website_source,
    create_website_page,
    create_knowledge_document,
    mock_firecrawl_client,
):
    source = await create_website_source()
    doc = await create_knowledge_document(status=KnowledgeDocumentStatusEnum.READY, chunk_count=5)
    await save_file(doc.storage_key, b"old content", content_type="text/markdown")
    page = await create_website_page(source, knowledge_document_id=doc.id, content_hash="old-hash")

    new_content = "Brand new content that is long enough to pass the minimum word count filter for testing purposes."

    scrape_result = MagicMock()
    scrape_result.markdown = new_content
    meta = MagicMock()
    meta.title = "Updated Page"
    scrape_result.metadata = meta
    mock_firecrawl_client.scrape = AsyncMock(return_value=scrape_result)

    with patch("src.taskiq.tasks.knowledge.process_knowledge_document_task") as mock_task:
        mock_task.kiq = AsyncMock()

        result = await refresh_website_page_task(str(page.id), str(test_user.workspace_id))

    assert result["status"] == "success"
    mock_task.kiq.assert_called_once_with(str(doc.id), str(test_user.workspace_id))


async def test_refresh_website_page_task_no_knowledge_doc(
    db_session,
    test_user,
    create_website_source,
    create_website_page,
    mock_firecrawl_client,
):
    source = await create_website_source()
    page = await create_website_page(source, knowledge_document_id=None, content_hash="old-hash")

    new_content = "Brand new content that is long enough to pass the minimum word count filter for testing purposes."

    scrape_result = MagicMock()
    scrape_result.markdown = new_content
    meta = MagicMock()
    meta.title = "Page"
    scrape_result.metadata = meta
    mock_firecrawl_client.scrape = AsyncMock(return_value=scrape_result)

    result = await refresh_website_page_task(str(page.id), str(test_user.workspace_id))

    assert result["status"] == "error"
    assert "No knowledge document linked" in result["message"]


async def test_refresh_website_page_task_exception_updates_status(
    db_session,
    test_user,
    create_website_source,
    create_website_page,
    create_knowledge_document,
    mock_firecrawl_client,
):
    source = await create_website_source()
    doc = await create_knowledge_document(status=KnowledgeDocumentStatusEnum.READY, chunk_count=1)
    page = await create_website_page(source, knowledge_document_id=doc.id)

    mock_firecrawl_client.scrape = AsyncMock(side_effect=Exception("Network error"))

    with patch("src.taskiq.tasks.website.publish_workspace_event", new_callable=AsyncMock):
        result = await refresh_website_page_task(str(page.id), str(test_user.workspace_id))

    assert result["status"] == "error"
    assert "Network error" in result["message"]


async def test_process_recurring_website_crawls_task_no_sources(db_session):
    result = await process_recurring_website_crawls_task()

    assert result["recovered_docs"] == 0
    assert result["recovered_sources"] == 0
    assert result["checked"] == 0
    assert result["triggered"] == 0


@pytest.mark.parametrize(
    "cron_matches,expected_triggered",
    [(True, 1), (False, 0)],
    ids=["triggers_matching", "skips_non_matching"],
)
async def test_process_recurring_website_crawls_task_cron_match(
    db_session,
    test_user,
    create_website_source,
    cron_matches,
    expected_triggered,
):
    await create_website_source(cron_expression="* * * * *")

    with (
        patch("src.taskiq.tasks.website.cron_matches_now", return_value=cron_matches),
        patch("src.taskiq.tasks.website.crawl_website_task") as mock_task,
    ):
        mock_task.kiq = AsyncMock()

        result = await process_recurring_website_crawls_task()

    assert result["checked"] == 1
    assert result["triggered"] == expected_triggered
    assert mock_task.kiq.call_count == expected_triggered


async def test_process_recurring_website_crawls_task_skips_crawling(db_session, test_user, create_website_source):
    await create_website_source(cron_expression="* * * * *", status=WebsiteSourceStatusEnum.CRAWLING)

    with (
        patch("src.taskiq.tasks.website.cron_matches_now", return_value=True),
        patch("src.taskiq.tasks.website.crawl_website_task") as mock_task,
    ):
        mock_task.kiq = AsyncMock()

        result = await process_recurring_website_crawls_task()

    assert result.get("checked", result.get("processed", 0)) == 0
    mock_task.kiq.assert_not_called()


async def test_process_recurring_website_crawls_recovers_stuck_docs(
    db_session,
    test_user,
    create_knowledge_document,
    create_website_source,
    create_website_page,
):
    # Create a document stuck in PROCESSING with old updated_at.
    doc = await create_knowledge_document(status=KnowledgeDocumentStatusEnum.PROCESSING)
    # Set updated_at to 45 minutes ago (beyond the 30-minute threshold).
    old_time = utcnow() - timedelta(minutes=45)
    doc.updated_at = old_time
    await db_session.commit()

    # Create a linked website page also in PROCESSING.
    source = await create_website_source()
    page = await create_website_page(
        source,
        knowledge_document_id=doc.id,
        status=KnowledgeDocumentStatusEnum.PROCESSING,
    )

    await db_session.rollback()

    result = await process_recurring_website_crawls_task()

    assert result["recovered_docs"] == 1

    await db_session.rollback()
    await db_session.refresh(doc)
    await db_session.refresh(page)

    assert doc.status == KnowledgeDocumentStatusEnum.FAILED
    assert "timed out" in doc.error_message
    assert page.status == KnowledgeDocumentStatusEnum.FAILED


async def test_process_recurring_website_crawls_recovers_stuck_sources(
    db_session,
    test_user,
    create_website_source,
):
    # Create a source stuck in CRAWLING with crawl_started_at 60 minutes ago (beyond 45-min threshold).
    source = await create_website_source(status=WebsiteSourceStatusEnum.CRAWLING)
    source.crawl_started_at = utcnow() - timedelta(minutes=60)
    source.external_crawl_id = "fc-stuck-id"
    await db_session.commit()

    await db_session.rollback()

    result = await process_recurring_website_crawls_task()

    assert result["recovered_sources"] >= 1

    await db_session.rollback()
    await db_session.refresh(source)

    assert source.status == WebsiteSourceStatusEnum.FAILED
    assert "timed out" in source.error_message
    assert source.crawl_started_at is None
    assert source.external_crawl_id is None


async def test_process_recurring_website_crawls_does_not_recover_recent_docs(
    db_session,
    test_user,
    create_knowledge_document,
):
    doc = await create_knowledge_document(status=KnowledgeDocumentStatusEnum.PROCESSING)
    # updated_at is "now" by default — well within the 30-minute window.
    await db_session.rollback()

    result = await process_recurring_website_crawls_task()

    assert result["recovered_docs"] == 0

    await db_session.rollback()
    await db_session.refresh(doc)

    assert doc.status == KnowledgeDocumentStatusEnum.PROCESSING


async def test_process_recurring_website_crawls_task_exception(db_session):
    @asynccontextmanager
    async def _failing_ctx():
        mock_db = AsyncMock()
        mock_db.execute = AsyncMock(side_effect=Exception("DB error"))
        yield mock_db

    with patch("src.taskiq.tasks.website.db_context", side_effect=lambda: _failing_ctx()):
        result = await process_recurring_website_crawls_task()

    assert result["status"] == "error"
    assert "DB error" in result["message"]
