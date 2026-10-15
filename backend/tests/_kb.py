import asyncio
import time
from uuid import UUID

from sqlalchemy import select

from src.config import CONFIG
from src.enums.knowledge import KnowledgeBackendEnum
from src.infrastructure.db import db_context
from src.models.knowledge_document import KnowledgeDocument
from src.services.knowledge import KnowledgeService
from src.services.knowledge_backends import VectorStoreBackend


async def require_attached_kb(assistant_id: UUID | str, doc_id: UUID | str, timeout: float = 90.0) -> None:
    if CONFIG.KNOWLEDGE_BACKEND is not KnowledgeBackendEnum.VECTOR_STORE and not CONFIG.FAKE_KNOWLEDGE_DIR:
        raise RuntimeError(
            f"a knowledge-backed test needs the REAL vector store; got {CONFIG.KNOWLEDGE_BACKEND}. The fake "
            "backend hands out store ids Yandex has never heard of, so file_search finds nothing and the model "
            "honestly answers «не подскажу» — a fixture miss that reads exactly like a KB defect."
        )
    assistant_uuid = UUID(str(assistant_id))
    doc_uuid = UUID(str(doc_id))
    deadline = time.monotonic() + timeout
    file_id = store_id = None
    while time.monotonic() < deadline:
        async with db_context() as db:
            ks = KnowledgeService(db)
            file_id = (
                await db.execute(select(KnowledgeDocument.vector_store_file_id).where(KnowledgeDocument.id == doc_uuid))
            ).scalar_one_or_none()
            store_id = await ks.get_assistant_vector_store_id(assistant_uuid)
            backend = ks.backend
        if file_id and store_id and file_id in await backend.attached_file_ids(store_id):
            if not isinstance(backend, VectorStoreBackend):
                return
            indexed = await backend.client.vector_stores.files.retrieve(file_id, vector_store_id=store_id)
            if indexed.status == "completed":
                return
            if indexed.status in ("failed", "cancelled"):
                raise RuntimeError(f"knowledge document {doc_uuid} index {indexed.status}; refusing to run")
        await asyncio.sleep(2.0)

    raise RuntimeError(
        f"knowledge document {doc_uuid} is NOT indexed for assistant {assistant_uuid} after {timeout:.0f}s "
        f"(file={file_id} store={store_id}). Refusing to run: the assistant would answer from invention, and a "
        "green result would be indistinguishable from a real one."
    )
