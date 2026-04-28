from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from src.enums.common import WorkspaceRoleEnum
from src.enums.knowledge import KnowledgeDocumentStatusEnum, KnowledgeSourceTypeEnum, WebsiteSourceStatusEnum
from src.models.knowledge_document import KnowledgeDocument
from src.security.jwt import create_access_token


async def test_list_sources_empty(test_client, auth_headers):
    response = await test_client.get("/knowledge/websites", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["items"] == []
    assert data["total"] == 0
    assert data["page"] == 1
    assert data["page_size"] == 10


async def test_list_sources_returns_items(test_client, auth_headers, db_session, test_user, create_website_source):
    await create_website_source(name="Site A")
    await create_website_source(name="Site B", url="https://other.com")

    response = await test_client.get("/knowledge/websites", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 2
    assert data["page"] == 1
    assert data["page_size"] == 10
    names = {item["name"] for item in data["items"]}
    assert names == {"Site A", "Site B"}


async def test_list_sources_workspace_isolation(test_client, create_test_user, db_session, create_website_source):
    user1 = await create_test_user()
    user2 = await create_test_user()

    await create_website_source(owner=user1, name="User1 Site")
    await create_website_source(owner=user2, name="User2 Site")

    headers1 = {"Authorization": f"Bearer {create_access_token(user1.id)}"}
    headers2 = {"Authorization": f"Bearer {create_access_token(user2.id)}"}

    resp1 = await test_client.get("/knowledge/websites", headers=headers1)
    resp2 = await test_client.get("/knowledge/websites", headers=headers2)

    assert resp1.json()["total"] == 1
    assert resp1.json()["items"][0]["name"] == "User1 Site"
    assert resp2.json()["total"] == 1
    assert resp2.json()["items"][0]["name"] == "User2 Site"


async def test_list_sources_pagination(test_client, auth_headers, db_session, test_user, create_website_source):
    for i in range(3):
        await create_website_source(name=f"Site {i}", url=f"https://site{i}.com")

    response = await test_client.get("/knowledge/websites?page=1&page_size=2", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 3
    assert data["page"] == 1
    assert data["page_size"] == 2
    assert len(data["items"]) == 2

    response = await test_client.get("/knowledge/websites?page=2&page_size=2", headers=auth_headers)

    data = response.json()
    assert data["total"] == 3
    assert data["page"] == 2
    assert len(data["items"]) == 1


async def test_create_source_success(test_client, auth_headers):
    with patch("src.api.website_knowledge.crawl_website_task") as mock_task:
        mock_task.kiq = AsyncMock()

        response = await test_client.post(
            "/knowledge/websites",
            json={"url": "https://example.com", "name": "My Site"},
            headers=auth_headers,
        )

        assert response.status_code == 201
        data = response.json()
        assert data["url"].rstrip("/") == "https://example.com"
        assert data["name"] == "My Site"
        assert data["status"] == "idle"
        assert data["max_depth"] == 3
        assert data["max_pages"] == 100
        mock_task.kiq.assert_called_once()


async def test_create_source_with_options(test_client, auth_headers):
    with patch("src.api.website_knowledge.crawl_website_task") as mock_task:
        mock_task.kiq = AsyncMock()

        response = await test_client.post(
            "/knowledge/websites",
            json={
                "url": "https://example.com",
                "max_depth": 3,
                "max_pages": 100,
                "cron_expression": "0 3 * * 0",
            },
            headers=auth_headers,
        )

        assert response.status_code == 201
        data = response.json()
        assert data["max_depth"] == 3
        assert data["max_pages"] == 100
        assert data["cron_expression"] == "0 3 * * 0"


async def test_create_source_with_paths(test_client, auth_headers):
    with patch("src.api.website_knowledge.crawl_website_task") as mock_task:
        mock_task.kiq = AsyncMock()

        response = await test_client.post(
            "/knowledge/websites",
            json={
                "url": "https://example.com",
                "include_paths": ["/docs", "/api"],
                "exclude_paths": ["/blog"],
            },
            headers=auth_headers,
        )

        assert response.status_code == 201
        data = response.json()
        assert data["include_paths"] == ["/docs", "/api"]
        assert data["exclude_paths"] == ["/blog"]


async def test_update_source_paths(test_client, auth_headers, db_session, test_user, create_website_source):
    source = await create_website_source()

    response = await test_client.patch(
        f"/knowledge/websites/{source.id}",
        json={"include_paths": ["/docs"], "exclude_paths": ["/admin"]},
        headers=auth_headers,
    )

    assert response.status_code == 200
    data = response.json()
    assert data["include_paths"] == ["/docs"]
    assert data["exclude_paths"] == ["/admin"]


async def test_page_response_includes_word_count(
    test_client,
    auth_headers,
    db_session,
    test_user,
    create_website_source,
    create_website_page,
):
    source = await create_website_source()
    await create_website_page(source, word_count=250)

    response = await test_client.get(f"/knowledge/websites/{source.id}/pages", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["items"][0]["word_count"] == 250


async def test_create_source_defaults_name_to_domain(test_client, auth_headers):
    with patch("src.api.website_knowledge.crawl_website_task") as mock_task:
        mock_task.kiq = AsyncMock()

        response = await test_client.post(
            "/knowledge/websites",
            json={"url": "https://www.example.com/docs"},
            headers=auth_headers,
        )

        assert response.status_code == 201
        # Name defaults to the URL domain or is set by service.
        data = response.json()
        assert data["name"]  # not empty


async def test_create_source_unauthenticated(test_client):
    response = await test_client.post("/knowledge/websites", json={"url": "https://example.com"})
    assert response.status_code == 401


async def test_create_source_member_forbidden(test_client, create_auth_headers):
    member_headers = await create_auth_headers(workspace_role=WorkspaceRoleEnum.MEMBER)

    response = await test_client.post(
        "/knowledge/websites",
        json={"url": "https://example.com"},
        headers=member_headers,
    )
    assert response.status_code == 403


async def test_get_source_success(test_client, auth_headers, db_session, test_user, create_website_source):
    source = await create_website_source(name="Test Site")

    response = await test_client.get(f"/knowledge/websites/{source.id}", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["id"] == str(source.id)
    assert data["name"] == "Test Site"


async def test_update_source_success(test_client, auth_headers, db_session, test_user, create_website_source):
    source = await create_website_source()

    response = await test_client.patch(
        f"/knowledge/websites/{source.id}",
        json={"name": "Updated Name", "max_depth": 4},
        headers=auth_headers,
    )

    assert response.status_code == 200
    data = response.json()
    assert data["name"] == "Updated Name"
    assert data["max_depth"] == 4


async def test_update_source_member_forbidden(
    test_client,
    create_auth_headers,
    db_session,
    create_test_user,
    create_website_source,
):
    user = await create_test_user()
    source = await create_website_source(owner=user)
    member_headers = await create_auth_headers(workspace_role=WorkspaceRoleEnum.MEMBER)

    response = await test_client.patch(
        f"/knowledge/websites/{source.id}",
        json={"name": "Nope"},
        headers=member_headers,
    )
    assert response.status_code == 403


async def test_delete_source_success(test_client, auth_headers, db_session, test_user, create_website_source):
    source = await create_website_source()

    response = await test_client.delete(f"/knowledge/websites/{source.id}", headers=auth_headers)
    assert response.status_code == 204

    response = await test_client.get(f"/knowledge/websites/{source.id}", headers=auth_headers)
    assert response.status_code == 404


async def test_trigger_crawl_success(test_client, auth_headers, db_session, test_user, create_website_source):
    source = await create_website_source()

    with patch("src.api.website_knowledge.crawl_website_task") as mock_task:
        mock_task.kiq = AsyncMock()

        response = await test_client.post(f"/knowledge/websites/{source.id}/crawl", headers=auth_headers)

        assert response.status_code == 202
        mock_task.kiq.assert_called_once_with(str(source.id))


async def test_trigger_crawl_returns_409_when_already_crawling(
    test_client,
    auth_headers,
    db_session,
    test_user,
    create_website_source,
):
    source = await create_website_source(status=WebsiteSourceStatusEnum.CRAWLING)

    with patch("src.api.website_knowledge.crawl_website_task") as mock_task:
        mock_task.kiq = AsyncMock()

        response = await test_client.post(f"/knowledge/websites/{source.id}/crawl", headers=auth_headers)

        assert response.status_code == 409
        assert "уже выполняется" in response.json()["error"]["message"].lower()
        mock_task.kiq.assert_not_called()


async def test_list_pages_empty(test_client, auth_headers, db_session, test_user, create_website_source):
    source = await create_website_source()

    response = await test_client.get(f"/knowledge/websites/{source.id}/pages", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["items"] == []
    assert data["total"] == 0
    assert data["page"] == 1
    assert data["page_size"] == 10


async def test_list_pages_returns_items(
    test_client,
    auth_headers,
    db_session,
    test_user,
    create_website_source,
    create_website_page,
):
    source = await create_website_source()
    await create_website_page(source, title="Page 1", path="/page1")
    await create_website_page(source, title="Page 2", path="/page2")

    response = await test_client.get(f"/knowledge/websites/{source.id}/pages", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 2
    assert data["page"] == 1
    assert data["page_size"] == 10


async def test_list_pages_pagination(
    test_client,
    auth_headers,
    db_session,
    test_user,
    create_website_source,
    create_website_page,
):
    source = await create_website_source()
    for i in range(3):
        await create_website_page(source, title=f"Page {i}", path=f"/page{i}")

    response = await test_client.get(f"/knowledge/websites/{source.id}/pages?page=1&page_size=2", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 3
    assert data["page"] == 1
    assert data["page_size"] == 2
    assert len(data["items"]) == 2

    response = await test_client.get(f"/knowledge/websites/{source.id}/pages?page=2&page_size=2", headers=auth_headers)

    data = response.json()
    assert data["total"] == 3
    assert data["page"] == 2
    assert len(data["items"]) == 1


async def test_get_page_success(
    test_client,
    auth_headers,
    db_session,
    test_user,
    create_website_source,
    create_website_page,
):
    source = await create_website_source()
    page = await create_website_page(source, title="My Page")

    response = await test_client.get(f"/knowledge/websites/{source.id}/pages/{page.id}", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["id"] == str(page.id)
    assert data["title"] == "My Page"


async def test_update_page_lock(
    test_client,
    auth_headers,
    db_session,
    test_user,
    create_website_source,
    create_website_page,
):
    source = await create_website_source()
    page = await create_website_page(source, is_locked=False)

    response = await test_client.patch(
        f"/knowledge/websites/{source.id}/pages/{page.id}",
        json={"is_locked": True},
        headers=auth_headers,
    )

    assert response.status_code == 200
    data = response.json()
    assert data["is_locked"] is True


async def test_update_page_content_with_reprocessing(
    test_client,
    auth_headers,
    db_session,
    test_user,
    create_website_source,
    create_website_page,
):
    source = await create_website_source()
    page = await create_website_page(source)

    doc = KnowledgeDocument(
        filename="page.md",
        original_filename="Page",
        content_type="text/markdown",
        file_size=100,
        storage_key=f"knowledge/{test_user.workspace_id}/{uuid4()}/page.md",
        status=KnowledgeDocumentStatusEnum.READY,
        workspace_id=test_user.workspace_id,
        source_type=KnowledgeSourceTypeEnum.WEBSITE,
    )
    db_session.add(doc)
    await db_session.commit()
    await db_session.refresh(doc)

    # Link page to doc.
    page.knowledge_document_id = doc.id
    await db_session.commit()

    with (
        patch("src.services.website_knowledge.process_knowledge_document_task") as mock_task,
        patch("src.services.website_knowledge.save_file", new_callable=AsyncMock),
        patch("src.services.website_knowledge.get_file", new_callable=AsyncMock, return_value=b"# Updated Content"),
    ):
        mock_task.kiq = AsyncMock()

        response = await test_client.patch(
            f"/knowledge/websites/{source.id}/pages/{page.id}",
            json={"content": "# Updated Content"},
            headers=auth_headers,
        )

        assert response.status_code == 200
        data = response.json()
        assert data["is_locked"] is True  # auto-locked after content edit
        mock_task.kiq.assert_called_once()


async def test_delete_page_success(
    test_client,
    auth_headers,
    db_session,
    test_user,
    create_website_source,
    create_website_page,
):
    source = await create_website_source()
    page = await create_website_page(source)

    response = await test_client.delete(f"/knowledge/websites/{source.id}/pages/{page.id}", headers=auth_headers)
    assert response.status_code == 204

    response = await test_client.get(f"/knowledge/websites/{source.id}/pages/{page.id}", headers=auth_headers)
    assert response.status_code == 404


async def test_link_assistant_success(
    test_client,
    auth_headers,
    db_session,
    test_user,
    test_assistant,
    create_website_source,
    create_website_page,
):
    source = await create_website_source()

    doc = KnowledgeDocument(
        filename="page.md",
        original_filename="Page",
        content_type="text/markdown",
        file_size=100,
        storage_key=f"knowledge/{test_user.workspace_id}/{uuid4()}/page.md",
        status=KnowledgeDocumentStatusEnum.READY,
        workspace_id=test_user.workspace_id,
        source_type=KnowledgeSourceTypeEnum.WEBSITE,
    )
    db_session.add(doc)
    await db_session.commit()
    await db_session.refresh(doc)

    await create_website_page(source, knowledge_document_id=doc.id)

    response = await test_client.post(
        f"/knowledge/websites/{source.id}/link-assistant",
        json={"assistant_id": str(test_assistant.id)},
        headers=auth_headers,
    )

    assert response.status_code == 200
    data = response.json()
    assert data["linked"] >= 1


async def test_refresh_page_success(
    test_client,
    auth_headers,
    db_session,
    test_user,
    create_website_source,
    create_website_page,
):
    source = await create_website_source()
    page = await create_website_page(source)

    with patch("src.api.website_knowledge.refresh_website_page_task") as mock_task:
        mock_task.kiq = AsyncMock()

        response = await test_client.post(
            f"/knowledge/websites/{source.id}/pages/{page.id}/refresh",
            headers=auth_headers,
        )

        assert response.status_code == 202
        mock_task.kiq.assert_called_once_with(str(page.id), str(test_user.workspace_id))


async def test_refresh_page_already_processing(
    test_client,
    auth_headers,
    db_session,
    test_user,
    create_website_source,
    create_website_page,
):
    source = await create_website_source()
    page = await create_website_page(source, status=KnowledgeDocumentStatusEnum.PROCESSING)

    response = await test_client.post(
        f"/knowledge/websites/{source.id}/pages/{page.id}/refresh",
        headers=auth_headers,
    )

    assert response.status_code == 409


async def test_unlink_assistant_success(
    test_client,
    auth_headers,
    db_session,
    test_user,
    test_assistant,
    create_website_source,
    create_website_page,
):
    source = await create_website_source()

    doc = KnowledgeDocument(
        filename="page.md",
        original_filename="Page",
        content_type="text/markdown",
        file_size=100,
        storage_key=f"knowledge/{test_user.workspace_id}/{uuid4()}/page.md",
        status=KnowledgeDocumentStatusEnum.READY,
        workspace_id=test_user.workspace_id,
        source_type=KnowledgeSourceTypeEnum.WEBSITE,
    )
    db_session.add(doc)
    await db_session.commit()
    await db_session.refresh(doc)

    await create_website_page(source, knowledge_document_id=doc.id)

    # Link first, then unlink.
    await test_client.post(
        f"/knowledge/websites/{source.id}/link-assistant",
        json={"assistant_id": str(test_assistant.id)},
        headers=auth_headers,
    )

    response = await test_client.post(
        f"/knowledge/websites/{source.id}/unlink-assistant",
        json={"assistant_id": str(test_assistant.id)},
        headers=auth_headers,
    )

    assert response.status_code == 200
    data = response.json()
    assert "linked" in data


@pytest.mark.parametrize(
    "method, path, json_body",
    [
        ("GET", "/knowledge/websites/{sid}", None),
        ("PATCH", "/knowledge/websites/{sid}", {"name": "Whatever"}),
        ("DELETE", "/knowledge/websites/{sid}", None),
        ("POST", "/knowledge/websites/{sid}/crawl", None),
        ("GET", "/knowledge/websites/{sid}/pages", None),
        ("POST", "/knowledge/websites/{sid}/link-assistant", {"assistant_id": str(uuid4())}),
        ("POST", "/knowledge/websites/{sid}/unlink-assistant", {"assistant_id": str(uuid4())}),
        ("GET", "/knowledge/websites/{sid}/pages/{pid}", None),
        ("PATCH", "/knowledge/websites/{sid}/pages/{pid}", {"is_locked": True}),
        ("POST", "/knowledge/websites/{sid}/pages/{pid}/refresh", None),
        ("DELETE", "/knowledge/websites/{sid}/pages/{pid}", None),
    ],
    ids=[
        "get-source",
        "update-source",
        "delete-source",
        "crawl",
        "list-pages",
        "link-assistant",
        "unlink-assistant",
        "get-page",
        "update-page",
        "refresh-page",
        "delete-page",
    ],
)
async def test_not_found(test_client, auth_headers, method, path, json_body):
    url = path.format(sid=uuid4(), pid=uuid4())
    kwargs = {"headers": auth_headers}
    if json_body:
        kwargs["json"] = json_body

    response = await getattr(test_client, method.lower())(url, **kwargs)
    assert response.status_code == 404
