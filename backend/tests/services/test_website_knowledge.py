from uuid import uuid4

from sqlalchemy import select

from src.enums.knowledge import KnowledgeDocumentStatusEnum, KnowledgeSourceTypeEnum
from src.models.assistant import assistant_knowledge_documents
from src.models.website_page import WebsitePage
from src.services.website_knowledge import WebsiteKnowledgeService


async def test_delete_source_deletes_page_documents(
    db_session,
    create_website_source,
    create_website_page,
    create_knowledge_document,
):
    source = await create_website_source()
    doc = await create_knowledge_document(source_type=KnowledgeSourceTypeEnum.WEBSITE)
    await create_website_page(source, knowledge_document_id=doc.id)

    service = WebsiteKnowledgeService(db_session)
    await service.delete_source(source)

    # Source and its pages should be deleted.
    result = await db_session.execute(select(WebsitePage).where(WebsitePage.website_source_id == source.id))
    assert result.scalars().all() == []


async def test_sync_website_page_status_updates_page(
    db_session,
    create_website_source,
    create_website_page,
    create_knowledge_document,
):
    source = await create_website_source()
    doc = await create_knowledge_document(status=KnowledgeDocumentStatusEnum.PROCESSING, chunk_count=0)
    page = await create_website_page(
        source,
        knowledge_document_id=doc.id,
        status=KnowledgeDocumentStatusEnum.PROCESSING,
    )

    await WebsiteKnowledgeService.sync_website_page_status(db_session, doc.id, KnowledgeDocumentStatusEnum.READY)
    await db_session.commit()

    await db_session.refresh(page)
    assert page.status == KnowledgeDocumentStatusEnum.READY


async def test_sync_website_page_status_with_error_message(
    db_session,
    create_website_source,
    create_website_page,
    create_knowledge_document,
):
    source = await create_website_source()
    doc = await create_knowledge_document(status=KnowledgeDocumentStatusEnum.PROCESSING, chunk_count=0)
    page = await create_website_page(
        source,
        knowledge_document_id=doc.id,
        status=KnowledgeDocumentStatusEnum.PROCESSING,
    )

    await WebsiteKnowledgeService.sync_website_page_status(
        db_session,
        doc.id,
        KnowledgeDocumentStatusEnum.FAILED,
        error_message="Embedding failed",
    )
    await db_session.commit()

    await db_session.refresh(page)
    assert page.status == KnowledgeDocumentStatusEnum.FAILED
    assert page.error_message == "Embedding failed"


async def test_sync_website_page_status_no_matching_page(db_session):
    # Should not raise — just a no-op.
    await WebsiteKnowledgeService.sync_website_page_status(db_session, uuid4(), KnowledgeDocumentStatusEnum.READY)


async def test_get_page_content_no_document(db_session, create_website_source, create_website_page):
    source = await create_website_source()
    page = await create_website_page(source, knowledge_document_id=None)

    service = WebsiteKnowledgeService(db_session)
    content = await service.get_page_content(page)

    assert content is None


async def test_get_page_content_file_not_found(
    db_session,
    create_website_source,
    create_website_page,
    create_knowledge_document,
):
    source = await create_website_source()
    doc = await create_knowledge_document(
        source_type=KnowledgeSourceTypeEnum.WEBSITE,
        storage_key=f"knowledge/{uuid4()}/nonexistent.md",
    )
    page = await create_website_page(source, knowledge_document_id=doc.id)

    service = WebsiteKnowledgeService(db_session)
    content = await service.get_page_content(page)

    assert content is None


async def test_delete_page_with_knowledge_document(
    db_session,
    test_user,
    create_website_source,
    create_website_page,
    create_knowledge_document,
):
    source = await create_website_source()
    doc = await create_knowledge_document(source_type=KnowledgeSourceTypeEnum.WEBSITE)
    page = await create_website_page(source, knowledge_document_id=doc.id)

    service = WebsiteKnowledgeService(db_session)
    await service.delete_page(page, test_user.workspace_id)

    result = await db_session.execute(select(WebsitePage).where(WebsitePage.id == page.id))
    assert result.scalar_one_or_none() is None


async def test_link_all_pages_no_ready_pages(
    db_session,
    create_website_source,
    create_website_page,
    test_assistant,
):
    source = await create_website_source()
    await create_website_page(source, status=KnowledgeDocumentStatusEnum.PROCESSING, knowledge_document_id=None)

    service = WebsiteKnowledgeService(db_session)
    linked = await service.link_all_pages_to_assistant(source.id, test_assistant.id)

    assert linked == 0


async def test_unlink_all_pages_from_assistant(
    db_session,
    create_website_source,
    create_website_page,
    create_knowledge_document,
    test_assistant,
):
    source = await create_website_source()
    doc = await create_knowledge_document(source_type=KnowledgeSourceTypeEnum.WEBSITE)
    await create_website_page(source, knowledge_document_id=doc.id)

    # First link the page, then unlink.
    service = WebsiteKnowledgeService(db_session)
    await service.link_all_pages_to_assistant(source.id, test_assistant.id)

    # Verify link exists.
    result = await db_session.execute(
        select(assistant_knowledge_documents).where(
            assistant_knowledge_documents.c.assistant_id == test_assistant.id,
            assistant_knowledge_documents.c.knowledge_document_id == doc.id,
        )
    )
    assert result.fetchone() is not None

    # Unlink.
    unlinked = await service.unlink_all_pages_from_assistant(source.id, test_assistant.id)
    assert unlinked == 1

    # Verify link removed.
    result = await db_session.execute(
        select(assistant_knowledge_documents).where(
            assistant_knowledge_documents.c.assistant_id == test_assistant.id,
            assistant_knowledge_documents.c.knowledge_document_id == doc.id,
        )
    )
    assert result.fetchone() is None


async def test_unlink_all_pages_no_links(
    db_session,
    create_website_source,
    create_website_page,
    create_knowledge_document,
    test_assistant,
):
    source = await create_website_source()
    doc = await create_knowledge_document(source_type=KnowledgeSourceTypeEnum.WEBSITE)
    await create_website_page(source, knowledge_document_id=doc.id)

    service = WebsiteKnowledgeService(db_session)
    unlinked = await service.unlink_all_pages_from_assistant(source.id, test_assistant.id)
    assert unlinked == 0


async def test_unlink_all_pages_empty_source(db_session, create_website_source, test_assistant):
    source = await create_website_source()

    service = WebsiteKnowledgeService(db_session)
    unlinked = await service.unlink_all_pages_from_assistant(source.id, test_assistant.id)
    assert unlinked == 0


async def test_get_linked_source_ids(
    db_session,
    test_user,
    create_website_source,
    create_website_page,
    create_knowledge_document,
    test_assistant,
):
    source1 = await create_website_source(url="https://example1.com", name="Example 1")
    source2 = await create_website_source(url="https://example2.com", name="Example 2")

    doc1 = await create_knowledge_document(source_type=KnowledgeSourceTypeEnum.WEBSITE)
    await create_website_page(source1, knowledge_document_id=doc1.id)

    doc2 = await create_knowledge_document(source_type=KnowledgeSourceTypeEnum.WEBSITE)
    await create_website_page(source2, knowledge_document_id=doc2.id)

    service = WebsiteKnowledgeService(db_session)

    # Link only source1.
    await service.link_all_pages_to_assistant(source1.id, test_assistant.id)

    linked_ids = await service.get_linked_source_ids(test_assistant.id, test_user.workspace_id)
    assert len(linked_ids) == 1
    assert str(source1.id) in linked_ids
    assert str(source2.id) not in linked_ids


async def test_get_linked_source_ids_none_linked(db_session, test_user, create_website_source, test_assistant):
    await create_website_source()

    service = WebsiteKnowledgeService(db_session)
    linked_ids = await service.get_linked_source_ids(test_assistant.id, test_user.workspace_id)
    assert linked_ids == []


async def test_get_linked_source_ids_ignores_other_workspace(
    db_session,
    test_user,
    create_test_user,
    create_website_source,
    create_website_page,
    create_knowledge_document,
    test_assistant,
):
    other_user = await create_test_user()

    # Create a source in another workspace and link it.
    source = await create_website_source(owner=other_user, url="https://other.com", name="Other")
    doc = await create_knowledge_document(owner=other_user, source_type=KnowledgeSourceTypeEnum.WEBSITE)
    await create_website_page(source, knowledge_document_id=doc.id)

    service = WebsiteKnowledgeService(db_session)
    await service.link_all_pages_to_assistant(source.id, test_assistant.id)

    # Query with test_user's workspace — should not see the other workspace's source.
    linked_ids = await service.get_linked_source_ids(test_assistant.id, test_user.workspace_id)
    assert linked_ids == []
