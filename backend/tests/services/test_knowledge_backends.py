import asyncio
from unittest.mock import MagicMock

import httpx2
import pytest
from openai import AsyncOpenAI

from src.services.knowledge_backends import FakeKnowledgeBackend, VectorStoreBackend, get_knowledge_backend


async def test_upload_file_returns_yandex_file_id(db_session, mock_vs_client):
    mock_vs_client.files.create.return_value = MagicMock(id="file-abc")

    file_id = await VectorStoreBackend(db_session).upload_file("doc.txt", b"hello", "text/plain")

    assert file_id == "file-abc"
    mock_vs_client.files.create.assert_awaited_once()


async def test_create_store_returns_id(db_session, mock_vs_client):
    mock_vs_client.vector_stores.create.return_value = MagicMock(id="vs-new")

    store_id = await VectorStoreBackend(db_session).create_store("assistant_xyz")

    assert store_id == "vs-new"
    mock_vs_client.vector_stores.create.assert_awaited_once_with(name="assistant_xyz")


async def test_attach_success(db_session, mock_vs_client):
    mock_vs_client.vector_stores.files.create_and_poll.return_value = MagicMock(status="completed")

    await VectorStoreBackend(db_session).attach("vs-1", "file-1")

    mock_vs_client.vector_stores.files.create_and_poll.assert_awaited_once_with(
        vector_store_id="vs-1", file_id="file-1"
    )


async def test_attach_raises_when_status_not_completed(db_session, mock_vs_client):
    mock_vs_client.vector_stores.files.create_and_poll.return_value = MagicMock(status="failed")

    with pytest.raises(ValueError, match="did not complete"):
        await VectorStoreBackend(db_session).attach("vs-1", "file-1")


async def test_attach_caps_with_timeout(db_session, mock_vs_client, monkeypatch):
    monkeypatch.setattr("src.services.knowledge_backends.VS_INDEX_TIMEOUT_SECONDS", 0.05)

    async def hang(**_kw):
        await asyncio.sleep(10)

    mock_vs_client.vector_stores.files.create_and_poll.side_effect = hang

    with pytest.raises(ValueError, match="timed out"):
        await VectorStoreBackend(db_session).attach("vs-1", "file-1")


async def test_detach_is_best_effort_on_failure(db_session, mock_vs_client):
    mock_vs_client.vector_stores.files.delete.side_effect = RuntimeError("yandex hiccup")

    # Must not raise — best-effort contract.
    await VectorStoreBackend(db_session).detach("vs-1", "file-1")


async def test_delete_file_is_best_effort(db_session, mock_vs_client):
    mock_vs_client.files.delete.side_effect = RuntimeError("yandex down")

    await VectorStoreBackend(db_session).delete_file("file-1")


def _vs_file(file_id: str) -> dict:
    return {
        "id": file_id,
        "object": "vector_store.file",
        "created_at": 0,
        "vector_store_id": "vs-1",
        "status": "completed",
        "usage_bytes": 1,
    }


async def test_attached_file_ids_paginates(db_session, monkeypatch):
    def handler(request: httpx2.Request) -> httpx2.Response:
        after = request.url.params.get("after")
        if after is None:
            body = {"object": "list", "data": [_vs_file("f1"), _vs_file("f2")], "has_more": True}
        else:
            assert after == "f2"
            body = {"object": "list", "data": [_vs_file("f3")], "has_more": False}
        return httpx2.Response(200, json=body)

    client = AsyncOpenAI(
        api_key="test",
        base_url="https://stub.invalid/v1",
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
    )
    monkeypatch.setattr("src.services.knowledge_backends.get_yandex_vector_store_client", lambda: client)

    result = await VectorStoreBackend(db_session).attached_file_ids("vs-1")

    assert result == {"f1", "f2", "f3"}


async def test_fake_upload_and_create_store_round_trip(db_session):
    backend = FakeKnowledgeBackend(db_session)
    f1 = await backend.upload_file("a.txt", b"hello earth", "text/plain")
    f2 = await backend.upload_file("b.txt", b"hello mars", "text/plain")
    vs1 = await backend.create_store("assistant_1")
    vs2 = await backend.create_store("assistant_2")

    # Each attach scopes the file to one store
    await backend.attach(vs1, f1)
    await backend.attach(vs2, f2)

    # Multi-store attach works — same file in two stores
    await backend.attach(vs2, f1)

    attached_vs1 = await backend.attached_file_ids(vs1)
    attached_vs2 = await backend.attached_file_ids(vs2)
    assert attached_vs1 == {f1}
    assert attached_vs2 == {f1, f2}


async def test_fake_detach_removes_only_from_target_store(db_session):
    backend = FakeKnowledgeBackend(db_session)
    f = await backend.upload_file("shared.txt", b"content", "text/plain")
    vs1 = await backend.create_store("a1")
    vs2 = await backend.create_store("a2")
    await backend.attach(vs1, f)
    await backend.attach(vs2, f)

    await backend.detach(vs1, f)

    assert await backend.attached_file_ids(vs1) == set()
    assert await backend.attached_file_ids(vs2) == {f}


async def test_fake_delete_file_auto_detaches_from_all_stores(db_session):
    backend = FakeKnowledgeBackend(db_session)
    f = await backend.upload_file("shared.txt", b"content", "text/plain")
    vs1 = await backend.create_store("a1")
    vs2 = await backend.create_store("a2")
    await backend.attach(vs1, f)
    await backend.attach(vs2, f)

    await backend.delete_file(f)

    assert await backend.attached_file_ids(vs1) == set()
    assert await backend.attached_file_ids(vs2) == set()


async def test_fake_delete_store_removes_attachments(db_session):
    backend = FakeKnowledgeBackend(db_session)
    f = await backend.upload_file("a.txt", b"hi", "text/plain")
    vs = await backend.create_store("a1")
    await backend.attach(vs, f)

    await backend.delete_store(vs)

    assert await backend.attached_file_ids(vs) == set()


async def test_get_knowledge_backend_returns_fake_under_test_config(db_session):
    # The CONFIG.KNOWLEDGE_BACKEND fixture in conftest defaults to FAKE for tests.
    backend = get_knowledge_backend(db_session)
    assert isinstance(backend, FakeKnowledgeBackend)
