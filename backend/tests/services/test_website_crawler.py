import hashlib
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import select

from src.enums.knowledge import KnowledgeDocumentStatusEnum, KnowledgeSourceTypeEnum, WebsiteSourceStatusEnum
from src.models.knowledge_document import KnowledgeDocument
from src.models.website_page import WebsitePage
from src.services.website_crawler import CrawlConfig, CrawledPage, CrawlResult, WebsiteCrawlerService

_HOME_MD = "# Welcome to Example\nThis is the home page with enough words to pass the minimum word count threshold."
_ABOUT_MD = "# About Us\nWe are Example Inc, a company that builds great products for our valued customers worldwide."
_CONTACT_MD = "# Contact Us\nYou can email us at hello@example.com or call us during business hours for any inquiries."


def _make_snapshot(*pages: tuple[str, str, str]):
    snapshot = MagicMock()
    docs = []
    for url, title, md in pages:
        doc = MagicMock()
        doc.markdown = md
        doc.metadata = MagicMock(url=url, title=title)
        docs.append(doc)
    snapshot.data = docs
    return snapshot


def _make_config(source, **overrides) -> CrawlConfig:
    return CrawlConfig(
        source_id=source.id,
        workspace_id=source.workspace_id,
        url=source.url,
        max_pages=overrides.get("max_pages", source.max_pages),
        max_depth=overrides.get("max_depth", source.max_depth),
        include_paths=overrides.get("include_paths", source.include_paths),
        exclude_paths=overrides.get("exclude_paths", source.exclude_paths),
    )


async def _run_full_crawl(service, db_session, config, crawl_id="test-job-id"):
    crawl_result = await service.fetch_crawl_results(crawl_id, config)
    docs_to_dispatch = await service.persist_crawl_results(db_session, config, crawl_result)
    await service.cleanup_stale_pages(db_session, config, crawl_result.seen_urls)
    page_count, _ = await service.finalize_success(db_session, config.source_id)
    return crawl_result, docs_to_dispatch, page_count


async def test_start_crawl_returns_crawl_id(mock_firecrawl_client):
    service = WebsiteCrawlerService(mock_firecrawl_client)
    config = CrawlConfig(
        source_id=uuid4(),
        workspace_id=uuid4(),
        url="https://example.com",
        max_pages=10,
        max_depth=2,
        include_paths=None,
        exclude_paths=None,
    )

    crawl_id = await service.start_crawl(config)

    assert crawl_id == "test-job-id"
    mock_firecrawl_client.start_crawl.assert_called_once()


async def test_start_crawl_passes_webhook_config(mock_firecrawl_client):
    service = WebsiteCrawlerService(mock_firecrawl_client)
    config = CrawlConfig(
        source_id=uuid4(),
        workspace_id=uuid4(),
        url="https://example.com",
        max_pages=10,
        max_depth=2,
        include_paths=None,
        exclude_paths=None,
    )

    await service.start_crawl(config)

    call_kwargs = mock_firecrawl_client.start_crawl.call_args.kwargs
    assert "webhook" in call_kwargs
    assert call_kwargs["url"] == "https://example.com"
    assert call_kwargs["limit"] == 10
    assert call_kwargs["max_discovery_depth"] == 2


async def test_start_crawl_uses_include_exclude_paths(mock_firecrawl_client):
    service = WebsiteCrawlerService(mock_firecrawl_client)
    config = CrawlConfig(
        source_id=uuid4(),
        workspace_id=uuid4(),
        url="https://example.com",
        max_pages=10,
        max_depth=2,
        include_paths=["/docs"],
        exclude_paths=["/blog", "/pricing"],
    )

    await service.start_crawl(config)

    call_kwargs = mock_firecrawl_client.start_crawl.call_args.kwargs
    assert "/blog" in call_kwargs["exclude_paths"]
    assert "/pricing" in call_kwargs["exclude_paths"]
    assert "/404" in call_kwargs["exclude_paths"]
    assert call_kwargs["include_paths"] == ["/docs"]


async def test_start_crawl_no_include_paths_omits_param(mock_firecrawl_client):
    service = WebsiteCrawlerService(mock_firecrawl_client)
    config = CrawlConfig(
        source_id=uuid4(),
        workspace_id=uuid4(),
        url="https://example.com",
        max_pages=10,
        max_depth=2,
        include_paths=None,
        exclude_paths=None,
    )

    await service.start_crawl(config)

    call_kwargs = mock_firecrawl_client.start_crawl.call_args.kwargs
    assert "include_paths" not in call_kwargs


async def test_fetch_crawl_results_parses_pages(mock_firecrawl_client):
    snapshot = _make_snapshot(
        ("https://example.com", "Example Home", _HOME_MD),
        ("https://example.com/about", "About Us", _ABOUT_MD),
    )
    mock_firecrawl_client.get_crawl_status = AsyncMock(return_value=snapshot)

    service = WebsiteCrawlerService(mock_firecrawl_client)
    config = CrawlConfig(
        source_id=uuid4(),
        workspace_id=uuid4(),
        url="https://example.com",
        max_pages=10,
        max_depth=2,
        include_paths=None,
        exclude_paths=None,
    )

    result = await service.fetch_crawl_results("crawl-123", config)

    assert len(result.pages) == 2
    assert len(result.seen_urls) == 2
    assert all(isinstance(p, CrawledPage) for p in result.pages)
    mock_firecrawl_client.get_crawl_status.assert_awaited_once_with("crawl-123")


async def test_fetch_crawl_results_skips_short_pages(mock_firecrawl_client):
    snapshot = _make_snapshot(
        ("https://example.com", "Home", _HOME_MD),
        ("https://example.com/empty", "Empty", ""),
        ("https://example.com/ws", "Whitespace", "   "),
        ("https://example.com/short", "Short", "# Just a heading"),
    )
    mock_firecrawl_client.get_crawl_status = AsyncMock(return_value=snapshot)

    service = WebsiteCrawlerService(mock_firecrawl_client)
    config = CrawlConfig(
        source_id=uuid4(),
        workspace_id=uuid4(),
        url="https://example.com",
        max_pages=10,
        max_depth=2,
        include_paths=None,
        exclude_paths=None,
    )

    result = await service.fetch_crawl_results("crawl-123", config)

    assert len(result.pages) == 1


async def test_persist_new_pages(db_session, test_user, mock_firecrawl_client, create_website_source):
    source = await create_website_source(max_pages=5)
    config = _make_config(source)

    crawl_result = CrawlResult(
        pages=[
            CrawledPage(
                url="https://example.com",
                title="Home",
                markdown=_HOME_MD,
                word_count=len(_HOME_MD.split()),
                content_hash=hashlib.sha256(_HOME_MD.encode()).hexdigest(),
            ),
            CrawledPage(
                url="https://example.com/about",
                title="About",
                markdown=_ABOUT_MD,
                word_count=len(_ABOUT_MD.split()),
                content_hash=hashlib.sha256(_ABOUT_MD.encode()).hexdigest(),
            ),
        ],
        seen_urls={"https://example.com/", "https://example.com/about"},
    )

    service = WebsiteCrawlerService(mock_firecrawl_client)

    with patch("src.services.website_crawler.save_file", new_callable=AsyncMock):
        docs = await service.persist_crawl_results(db_session, config, crawl_result)

    assert len(docs) == 2

    result = await db_session.execute(select(WebsitePage).where(WebsitePage.website_source_id == source.id))
    pages = result.scalars().all()
    assert len(pages) == 2
    assert all(p.status == KnowledgeDocumentStatusEnum.PROCESSING for p in pages)


async def test_persist_skips_unchanged_pages(db_session, test_user, mock_firecrawl_client, create_website_source):
    source = await create_website_source()
    config = _make_config(source)

    content_hash = hashlib.sha256(_HOME_MD.encode()).hexdigest()

    existing_page = WebsitePage(
        id=uuid4(),
        url="https://example.com/",
        path="/",
        title="Home",
        content_hash=content_hash,
        is_locked=False,
        status=KnowledgeDocumentStatusEnum.READY,
        website_source_id=source.id,
    )
    db_session.add(existing_page)
    await db_session.commit()

    crawl_result = CrawlResult(
        pages=[
            CrawledPage(
                url="https://example.com",
                title="Home",
                markdown=_HOME_MD,
                word_count=len(_HOME_MD.split()),
                content_hash=content_hash,
            )
        ],
        seen_urls={"https://example.com/"},
    )

    service = WebsiteCrawlerService(mock_firecrawl_client)

    docs = await service.persist_crawl_results(db_session, config, crawl_result)

    assert len(docs) == 0
    await db_session.refresh(existing_page)
    assert existing_page.last_crawled_at is not None


async def test_persist_updates_changed_pages(db_session, test_user, mock_firecrawl_client, create_website_source):
    source = await create_website_source()
    config = _make_config(source)

    old_hash = hashlib.sha256(_HOME_MD.encode()).hexdigest()

    doc_id = uuid4()
    doc = KnowledgeDocument(
        id=doc_id,
        filename="index.md",
        original_filename="Home",
        content_type="text/markdown",
        file_size=len(_HOME_MD.encode()),
        storage_key=f"knowledge/{test_user.workspace_id}/{doc_id}/index.md",
        workspace_id=test_user.workspace_id,
        status=KnowledgeDocumentStatusEnum.READY,
        source_type=KnowledgeSourceTypeEnum.WEBSITE,
    )
    db_session.add(doc)
    await db_session.commit()

    existing_page = WebsitePage(
        id=uuid4(),
        url="https://example.com/",
        path="/",
        title="Home",
        content_hash=old_hash,
        is_locked=False,
        status=KnowledgeDocumentStatusEnum.READY,
        website_source_id=source.id,
        knowledge_document_id=doc_id,
    )
    db_session.add(existing_page)
    await db_session.commit()

    new_content = "# Home Updated\nThis is the newly updated content that replaces the old home page with more detailed information for visitors."
    new_hash = hashlib.sha256(new_content.encode()).hexdigest()

    crawl_result = CrawlResult(
        pages=[
            CrawledPage(
                url="https://example.com",
                title="Home Updated",
                markdown=new_content,
                word_count=len(new_content.split()),
                content_hash=new_hash,
            )
        ],
        seen_urls={"https://example.com/"},
    )

    service = WebsiteCrawlerService(mock_firecrawl_client)

    with patch("src.services.website_crawler.save_file", new_callable=AsyncMock):
        docs = await service.persist_crawl_results(db_session, config, crawl_result)

    assert len(docs) == 1
    await db_session.refresh(existing_page)
    assert existing_page.title == "Home Updated"
    assert existing_page.content_hash == new_hash
    assert existing_page.status == KnowledgeDocumentStatusEnum.PROCESSING


async def test_persist_skips_locked_pages(db_session, test_user, mock_firecrawl_client, create_website_source):
    source = await create_website_source()
    config = _make_config(source)

    locked_page = WebsitePage(
        id=uuid4(),
        url="https://example.com/",
        path="/",
        title="Locked Page",
        content_hash="abc123",
        is_locked=True,
        status=KnowledgeDocumentStatusEnum.READY,
        website_source_id=source.id,
    )
    db_session.add(locked_page)
    await db_session.commit()

    crawl_result = CrawlResult(
        pages=[
            CrawledPage(
                url="https://example.com",
                title="Updated",
                markdown=_HOME_MD,
                word_count=len(_HOME_MD.split()),
                content_hash=hashlib.sha256(_HOME_MD.encode()).hexdigest(),
            )
        ],
        seen_urls={"https://example.com/"},
    )

    service = WebsiteCrawlerService(mock_firecrawl_client)

    docs = await service.persist_crawl_results(db_session, config, crawl_result)

    assert len(docs) == 0
    await db_session.refresh(locked_page)
    assert locked_page.title == "Locked Page"


async def test_persist_retries_failed_locked_pages(db_session, test_user, mock_firecrawl_client, create_website_source):
    source = await create_website_source()
    config = _make_config(source)

    doc_id = uuid4()
    doc = KnowledgeDocument(
        id=doc_id,
        filename="index.md",
        original_filename="Home",
        content_type="text/markdown",
        file_size=len(_HOME_MD.encode()),
        storage_key=f"knowledge/{test_user.workspace_id}/{doc_id}/index.md",
        workspace_id=test_user.workspace_id,
        status=KnowledgeDocumentStatusEnum.FAILED,
        source_type=KnowledgeSourceTypeEnum.WEBSITE,
    )
    db_session.add(doc)
    await db_session.commit()

    locked_failed_page = WebsitePage(
        id=uuid4(),
        url="https://example.com/",
        path="/",
        title="Locked Page",
        content_hash="abc123",
        is_locked=True,
        status=KnowledgeDocumentStatusEnum.FAILED,
        website_source_id=source.id,
        knowledge_document_id=doc_id,
    )
    db_session.add(locked_failed_page)
    await db_session.commit()

    crawl_result = CrawlResult(
        pages=[
            CrawledPage(
                url="https://example.com",
                title="Updated",
                markdown=_HOME_MD,
                word_count=len(_HOME_MD.split()),
                content_hash=hashlib.sha256(_HOME_MD.encode()).hexdigest(),
            )
        ],
        seen_urls={"https://example.com/"},
    )

    service = WebsiteCrawlerService(mock_firecrawl_client)

    docs = await service.persist_crawl_results(db_session, config, crawl_result)

    assert len(docs) == 1
    assert docs[0] == (doc_id, config.workspace_id)
    await db_session.refresh(locked_failed_page)
    assert locked_failed_page.status == KnowledgeDocumentStatusEnum.PROCESSING
    assert locked_failed_page.title == "Locked Page"  # Content NOT overwritten.


async def test_persist_retries_failed_pages_with_unchanged_content(
    db_session,
    test_user,
    mock_firecrawl_client,
    create_website_source,
):
    source = await create_website_source()
    config = _make_config(source)

    content_hash = hashlib.sha256(_HOME_MD.encode()).hexdigest()

    doc_id = uuid4()
    doc = KnowledgeDocument(
        id=doc_id,
        filename="index.md",
        original_filename="Home",
        content_type="text/markdown",
        file_size=len(_HOME_MD.encode()),
        storage_key=f"knowledge/{test_user.workspace_id}/{doc_id}/index.md",
        workspace_id=test_user.workspace_id,
        status=KnowledgeDocumentStatusEnum.FAILED,
        source_type=KnowledgeSourceTypeEnum.WEBSITE,
    )
    db_session.add(doc)
    await db_session.commit()

    failed_page = WebsitePage(
        id=uuid4(),
        url="https://example.com/",
        path="/",
        title="Home",
        content_hash=content_hash,
        is_locked=False,
        status=KnowledgeDocumentStatusEnum.FAILED,
        website_source_id=source.id,
        knowledge_document_id=doc_id,
    )
    db_session.add(failed_page)
    await db_session.commit()

    crawl_result = CrawlResult(
        pages=[
            CrawledPage(
                url="https://example.com",
                title="Home",
                markdown=_HOME_MD,
                word_count=len(_HOME_MD.split()),
                content_hash=content_hash,
            )
        ],
        seen_urls={"https://example.com/"},
    )

    service = WebsiteCrawlerService(mock_firecrawl_client)

    with patch("src.services.website_crawler.save_file", new_callable=AsyncMock):
        docs = await service.persist_crawl_results(db_session, config, crawl_result)

    assert len(docs) == 1
    await db_session.refresh(failed_page)
    assert failed_page.status == KnowledgeDocumentStatusEnum.PROCESSING


async def test_cleanup_removes_stale_pages(db_session, test_user, mock_firecrawl_client, create_website_source):
    source = await create_website_source()
    config = _make_config(source)

    doc_id = uuid4()
    doc = KnowledgeDocument(
        id=doc_id,
        filename="old-page.md",
        original_filename="Old Page",
        content_type="text/markdown",
        file_size=100,
        storage_key=f"knowledge/{test_user.workspace_id}/{doc_id}/old-page.md",
        workspace_id=test_user.workspace_id,
        status=KnowledgeDocumentStatusEnum.READY,
        source_type=KnowledgeSourceTypeEnum.WEBSITE,
    )
    db_session.add(doc)
    await db_session.commit()

    stale_page = WebsitePage(
        id=uuid4(),
        url="https://example.com/old-page",
        path="/old-page",
        title="Old Page",
        content_hash="abc",
        is_locked=False,
        status=KnowledgeDocumentStatusEnum.READY,
        website_source_id=source.id,
        knowledge_document_id=doc_id,
    )
    db_session.add(stale_page)
    await db_session.commit()
    stale_page_id = stale_page.id

    service = WebsiteCrawlerService(mock_firecrawl_client)

    with patch("src.services.knowledge.KnowledgeService.delete_document", new_callable=AsyncMock) as mock_delete:
        await service.cleanup_stale_pages(db_session, config, seen_urls=set())

    result = await db_session.execute(select(WebsitePage).where(WebsitePage.id == stale_page_id))
    assert result.scalar_one_or_none() is None
    mock_delete.assert_called_once_with(doc_id, test_user.workspace_id)


async def test_cleanup_preserves_locked_stale_pages(
    db_session,
    test_user,
    mock_firecrawl_client,
    create_website_source,
):
    source = await create_website_source()
    config = _make_config(source)

    locked_page = WebsitePage(
        id=uuid4(),
        url="https://example.com/curated",
        path="/curated",
        title="Curated Content",
        content_hash="abc123",
        is_locked=True,
        status=KnowledgeDocumentStatusEnum.READY,
        website_source_id=source.id,
    )
    db_session.add(locked_page)
    await db_session.commit()
    locked_page_id = locked_page.id

    service = WebsiteCrawlerService(mock_firecrawl_client)
    await service.cleanup_stale_pages(db_session, config, seen_urls=set())

    result = await db_session.execute(select(WebsitePage).where(WebsitePage.id == locked_page_id))
    assert result.scalar_one_or_none() is not None


async def test_finalize_success(db_session, test_user, mock_firecrawl_client, create_website_source):
    source = await create_website_source(status=WebsiteSourceStatusEnum.CRAWLING)

    page_count, _ = await WebsiteCrawlerService.finalize_success(db_session, source.id)

    await db_session.refresh(source)
    assert source.status == WebsiteSourceStatusEnum.IDLE
    assert source.crawl_started_at is None
    assert source.external_crawl_id is None
    assert source.last_crawled_at is not None
    assert page_count == 0


async def test_finalize_failure(db_session, test_user, mock_firecrawl_client, create_website_source):
    source = await create_website_source()
    source.status = WebsiteSourceStatusEnum.CRAWLING
    await db_session.commit()

    await WebsiteCrawlerService.finalize_failure(db_session, source.id, "Something broke")

    await db_session.refresh(source)
    assert source.status == WebsiteSourceStatusEnum.FAILED
    assert source.error_message == "Something broke"
    assert source.crawl_started_at is None
    assert source.external_crawl_id is None


async def test_full_crawl_pipeline(db_session, test_user, mock_firecrawl_client, create_website_source):
    source = await create_website_source(max_pages=5)
    config = _make_config(source)

    snapshot = _make_snapshot(
        ("https://example.com", "Example Home", _HOME_MD),
        ("https://example.com/about", "About Us", _ABOUT_MD),
        ("https://example.com/contact", "Contact", _CONTACT_MD),
    )
    mock_firecrawl_client.get_crawl_status = AsyncMock(return_value=snapshot)

    source.status = WebsiteSourceStatusEnum.CRAWLING
    await db_session.commit()

    service = WebsiteCrawlerService(mock_firecrawl_client)

    with patch("src.services.website_crawler.save_file", new_callable=AsyncMock):
        _, docs, page_count = await _run_full_crawl(service, db_session, config)

    assert len(docs) == 3
    assert page_count == 3

    await db_session.refresh(source)
    assert source.status == WebsiteSourceStatusEnum.IDLE
    assert source.page_count == 3
    assert source.last_crawled_at is not None

    result = await db_session.execute(select(WebsitePage).where(WebsitePage.website_source_id == source.id))
    pages = result.scalars().all()
    for page in pages:
        assert page.word_count is not None
        assert page.word_count > 0


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://example.com/page/", "https://example.com/page"),
        ("https://example.com/page#section", "https://example.com/page"),
        ("https://example.com/", "https://example.com/"),
        ("https://example.com", "https://example.com/"),
        ("https://example.com/page?utm_source=google", "https://example.com/page"),
    ],
)
async def test_normalize_url(url, expected):
    assert WebsiteCrawlerService._normalize_url(url) == expected


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://example.com/docs/api/auth", "docs_api_auth.md"),
        ("https://example.com/", "index.md"),
        ("https://example.com", "index.md"),
    ],
)
async def test_url_to_filename(url, expected):
    assert WebsiteCrawlerService._url_to_filename(url) == expected


@pytest.mark.parametrize(
    ("md_a", "md_b", "should_match"),
    [
        ("# Title\nContent here  ", "# Title\nContent here", True),
        ("# Title\n\n\n\nContent", "# Title\n\nContent", True),
        ("# Title\nContent A", "# Title\nContent B", False),
    ],
)
async def test_normalize_markdown_for_hash(md_a, md_b, should_match):
    hash_a = hashlib.sha256(WebsiteCrawlerService._normalize_markdown(md_a).encode()).hexdigest()
    hash_b = hashlib.sha256(WebsiteCrawlerService._normalize_markdown(md_b).encode()).hexdigest()
    assert (hash_a == hash_b) is should_match
