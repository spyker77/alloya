from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.enums.knowledge import KnowledgeBackendEnum
from src.services.knowledge_backends import VectorStoreBackend
from tests import _kb


@pytest.mark.parametrize("terminal", ["completed", "failed", "cancelled"])
async def test_visible_attachment_does_not_start_a_call_before_index_completion(
    db_session,
    fresh_session_db,
    create_assistant,
    create_knowledge_document,
    monkeypatch,
    terminal,
):
    assistant = await create_assistant()
    assistant.vector_store_id = "fvt-store-qa"
    await db_session.commit()
    document = await create_knowledge_document(vector_store_file_id="fvt-file-qa")
    backend = VectorStoreBackend()
    retrieve = AsyncMock(side_effect=[SimpleNamespace(status="in_progress"), SimpleNamespace(status=terminal)])
    monkeypatch.setattr(backend, "attached_file_ids", AsyncMock(return_value={"fvt-file-qa"}))
    monkeypatch.setattr(backend.client.vector_stores.files, "retrieve", retrieve)
    monkeypatch.setattr("src.services.knowledge.get_knowledge_backend", lambda: backend)
    monkeypatch.setattr(_kb.CONFIG, "KNOWLEDGE_BACKEND", KnowledgeBackendEnum.VECTOR_STORE)
    monkeypatch.setattr(_kb.asyncio, "sleep", AsyncMock())

    if terminal == "completed":
        await _kb.require_attached_kb(assistant.id, document.id)
    else:
        with pytest.raises(RuntimeError, match="index"):
            await _kb.require_attached_kb(assistant.id, document.id)

    assert retrieve.await_count == 2
    for call in retrieve.await_args_list:
        assert call.args == ("fvt-file-qa",)
        assert call.kwargs == {"vector_store_id": "fvt-store-qa"}
