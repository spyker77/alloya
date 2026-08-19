import asyncio
import logging
from collections.abc import Iterable
from typing import ClassVar, Protocol

from openai import BadRequestError

from src.config import CONFIG
from src.enums.knowledge import KnowledgeBackendEnum
from src.infrastructure.yandex import get_yandex_vector_store_client

logger = logging.getLogger(__name__)

# 3 min generously caps real ingests (~90s); guards against a stuck file holding the worker.
VS_INDEX_TIMEOUT_SECONDS = 180
PAGE_SIZE = 100
ALREADY_INDEXED_MESSAGE = "already indexed or being indexed"
SEARCH_SNIPPET_BUDGET = 6000
SEARCH_TERM_MIN_LENGTH = 3


def pack_whole_hits(hits: Iterable[str]) -> str:
    packed: list[str] = []
    used = 0
    for text in hits:
        if not text:
            continue
        if packed and used + len(text) > SEARCH_SNIPPET_BUDGET:
            break
        packed.append(text)
        used += len(text)
    return "\n\n".join(packed)


class KnowledgeBackend(Protocol):
    async def upload_file(self, filename: str, file_data: bytes, content_type: str) -> str: ...

    async def delete_file(self, file_id: str) -> None: ...

    async def create_store(self, label: str) -> str: ...

    async def delete_store(self, vector_store_id: str) -> None: ...

    async def attach(self, vector_store_id: str, file_id: str) -> None: ...

    async def detach(self, vector_store_id: str, file_id: str) -> None: ...

    async def attached_file_ids(self, vector_store_id: str) -> set[str]: ...

    async def search(self, vector_store_id: str, query: str) -> str: ...


class VectorStoreBackend:
    def __init__(self) -> None:
        self.client = get_yandex_vector_store_client()

    async def upload_file(self, filename: str, file_data: bytes, content_type: str) -> str:
        file = await self.client.files.create(file=(filename, file_data, content_type), purpose="assistants")
        return file.id

    async def delete_file(self, file_id: str) -> None:
        try:
            await self.client.files.delete(file_id)
        except Exception as e:
            logger.warning(f"files.delete failed for {file_id}: {e}")

    async def create_store(self, label: str) -> str:
        store = await self.client.vector_stores.create(name=label)
        return store.id

    async def delete_store(self, vector_store_id: str) -> None:
        try:
            await self.client.vector_stores.delete(vector_store_id)
        except Exception as e:
            logger.warning(f"vector_stores.delete failed for {vector_store_id}: {e}")

    async def attach(self, vector_store_id: str, file_id: str) -> None:
        try:
            async with asyncio.timeout(VS_INDEX_TIMEOUT_SECONDS):
                vsf = await self.client.vector_stores.files.create_and_poll(
                    vector_store_id=vector_store_id,
                    file_id=file_id,
                )
        except TimeoutError:
            raise ValueError(f"Vector Store attach timed out after {VS_INDEX_TIMEOUT_SECONDS}s") from None
        except BadRequestError as e:
            if ALREADY_INDEXED_MESSAGE in str(e):
                return
            raise
        if getattr(vsf, "status", None) != "completed":
            raise ValueError(f"Vector Store attach did not complete: status={getattr(vsf, 'status', None)}")

    async def detach(self, vector_store_id: str, file_id: str) -> None:
        await self.client.vector_stores.files.delete(vector_store_id=vector_store_id, file_id=file_id)

    async def attached_file_ids(self, vector_store_id: str) -> set[str]:
        ids: set[str] = set()
        page = await self.client.vector_stores.files.list(vector_store_id=vector_store_id, limit=PAGE_SIZE)
        async for file in page:
            if file.id:
                ids.add(file.id)
        return ids

    async def search(self, vector_store_id: str, query: str) -> str:
        result = await self.client.vector_stores.search(vector_store_id=vector_store_id, query=query)
        return pack_whole_hits(
            " ".join((getattr(part, "text", "") or "") for part in hit.content).strip() for hit in result.data
        )


class FakeKnowledgeBackend:
    # Process-wide so service instances inside one test share state.
    _files: ClassVar[dict[str, tuple[str, bytes]]] = {}
    _attachments: ClassVar[dict[str, set[str]]] = {}
    _counter: ClassVar[int] = 0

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

    async def search(self, vector_store_id: str, query: str) -> str:
        terms = [t for t in query.lower().split() if len(t) > SEARCH_TERM_MIN_LENGTH]
        matches: list[str] = []
        for file_id in sorted(FakeKnowledgeBackend._attachments.get(vector_store_id, set())):
            stored = FakeKnowledgeBackend._files.get(file_id)
            if stored is None:
                continue
            text = stored[1].decode("utf-8", errors="ignore")
            lowered = text.lower()
            if any(term in lowered for term in terms):
                matches.append(text)
        return pack_whole_hits(matches)


def get_knowledge_backend() -> KnowledgeBackend:
    if CONFIG.KNOWLEDGE_BACKEND == KnowledgeBackendEnum.FAKE:
        return FakeKnowledgeBackend()
    return VectorStoreBackend()
