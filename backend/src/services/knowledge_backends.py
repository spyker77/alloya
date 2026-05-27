import asyncio
import contextlib
import logging
from typing import ClassVar, Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from src.config import CONFIG
from src.enums.knowledge import KnowledgeBackendEnum
from src.infrastructure.yandex import get_yandex_vector_store_client

logger = logging.getLogger(__name__)

# 3 min generously caps real ingests (~90s); guards against a stuck file holding the worker.
VS_INDEX_TIMEOUT_SECONDS = 180


class KnowledgeBackend(Protocol):
    async def upload_file(self, filename: str, file_data: bytes, content_type: str) -> str: ...

    async def delete_file(self, file_id: str) -> None: ...

    async def create_store(self, label: str) -> str: ...

    async def delete_store(self, vector_store_id: str) -> None: ...

    async def attach(self, vector_store_id: str, file_id: str) -> None: ...

    async def detach(self, vector_store_id: str, file_id: str) -> None: ...

    async def attached_file_ids(self, vector_store_id: str) -> set[str]: ...


class VectorStoreBackend:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.client = get_yandex_vector_store_client()

    async def upload_file(self, filename: str, file_data: bytes, content_type: str) -> str:
        file = await self.client.files.create(file=(filename, file_data, content_type), purpose="assistants")
        return file.id

    async def delete_file(self, file_id: str) -> None:
        with contextlib.suppress(Exception):
            await self.client.files.delete(file_id)

    async def create_store(self, label: str) -> str:
        store = await self.client.vector_stores.create(name=label)
        return store.id

    async def delete_store(self, vector_store_id: str) -> None:
        with contextlib.suppress(Exception):
            await self.client.vector_stores.delete(vector_store_id)

    async def attach(self, vector_store_id: str, file_id: str) -> None:
        try:
            async with asyncio.timeout(VS_INDEX_TIMEOUT_SECONDS):
                vsf = await self.client.vector_stores.files.create_and_poll(
                    vector_store_id=vector_store_id,
                    file_id=file_id,
                )
        except TimeoutError:
            raise ValueError(f"Vector Store attach timed out after {VS_INDEX_TIMEOUT_SECONDS}s") from None
        if getattr(vsf, "status", None) != "completed":
            raise ValueError(f"Vector Store attach did not complete: status={getattr(vsf, 'status', None)}")

    async def detach(self, vector_store_id: str, file_id: str) -> None:
        with contextlib.suppress(Exception):
            await self.client.vector_stores.files.delete(vector_store_id=vector_store_id, file_id=file_id)

    async def attached_file_ids(self, vector_store_id: str) -> set[str]:
        ids: set[str] = set()
        after: str | None = None
        try:
            while True:
                kwargs = {"vector_store_id": vector_store_id, "limit": 100}
                if after:
                    kwargs["after"] = after
                page = await self.client.vector_stores.files.list(**kwargs)
                ids.update(getattr(f, "id", "") for f in page.data if getattr(f, "id", ""))
                if not getattr(page, "has_more", False):
                    break
                after = page.last_id
        except Exception as e:
            logger.warning(f"vector_stores.files.list failed for {vector_store_id}: {e}")
        return ids


class FakeKnowledgeBackend:
    # Process-wide so service instances inside one test share state.
    _files: ClassVar[dict[str, tuple[str, bytes]]] = {}
    _attachments: ClassVar[dict[str, set[str]]] = {}
    _counter: ClassVar[int] = 0

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    @classmethod
    def reset(cls) -> None:
        cls._files.clear()
        cls._attachments.clear()
        cls._counter = 0

    @classmethod
    def _next_id(cls, prefix: str) -> str:
        cls._counter += 1
        return f"fake-{prefix}-{cls._counter}"

    async def upload_file(self, filename: str, file_data: bytes, content_type: str) -> str:
        file_id = self._next_id("file")
        FakeKnowledgeBackend._files[file_id] = (filename, file_data)
        return file_id

    async def delete_file(self, file_id: str) -> None:
        FakeKnowledgeBackend._files.pop(file_id, None)
        for attached in FakeKnowledgeBackend._attachments.values():
            attached.discard(file_id)

    async def create_store(self, label: str) -> str:
        store_id = self._next_id("vs")
        FakeKnowledgeBackend._attachments[store_id] = set()
        return store_id

    async def delete_store(self, vector_store_id: str) -> None:
        FakeKnowledgeBackend._attachments.pop(vector_store_id, None)

    async def attach(self, vector_store_id: str, file_id: str) -> None:
        FakeKnowledgeBackend._attachments.setdefault(vector_store_id, set()).add(file_id)

    async def detach(self, vector_store_id: str, file_id: str) -> None:
        FakeKnowledgeBackend._attachments.get(vector_store_id, set()).discard(file_id)

    async def attached_file_ids(self, vector_store_id: str) -> set[str]:
        return set(FakeKnowledgeBackend._attachments.get(vector_store_id, set()))


def get_knowledge_backend(db: AsyncSession) -> KnowledgeBackend:
    if CONFIG.KNOWLEDGE_BACKEND == KnowledgeBackendEnum.FAKE:
        return FakeKnowledgeBackend(db)
    return VectorStoreBackend(db)
