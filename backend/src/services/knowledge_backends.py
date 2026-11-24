import asyncio
import base64
import re
import shutil
import tempfile
from collections.abc import Iterable
from itertools import chain
from pathlib import Path
from typing import ClassVar, Protocol
from uuid import uuid4

import orjson
from openai import BadRequestError

from src.config import CONFIG
from src.enums.knowledge import KnowledgeBackendEnum
from src.infrastructure.yandex import get_yandex_vector_store_client

VS_INDEX_TIMEOUT_SECONDS = 180
PAGE_SIZE = 100
ALREADY_INDEXED_MESSAGE = "already indexed or being indexed"
SEARCH_SNIPPET_BUDGET = 6000
SEARCH_TERM_MIN_LENGTH = 3
SEARCH_WORD = re.compile(r"\w{4,}")
SOURCE_HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+([^\n]+)$", re.MULTILINE)


def _shared_paragraphs(excerpts: list[str]) -> str:
    paragraphs: dict[str, int] = {}
    indices = [[paragraphs.setdefault(part, len(paragraphs)) for part in text.split("\n\n")] for text in excerpts]
    return orjson.dumps({"paragraphs": list(paragraphs), "excerpts": indices}).decode()


def _matching_section(parts: Iterable[str], query: str) -> str:
    words = set(SEARCH_WORD.findall(query.casefold().replace("ё", "е")))
    best = ""
    best_score = 0
    for part in parts:
        if "```" in part or "~~~" in part:
            continue
        headings = SOURCE_HEADING.finditer(part)
        opening = next(headings, None)
        if opening is None:
            continue
        for closing in headings:
            if len(closing[1]) > len(opening[1]):
                continue
            if closing.start() - opening.start() <= SEARCH_SNIPPET_BUDGET:
                score = len(words.intersection(SEARCH_WORD.findall(opening[2].casefold().replace("ё", "е"))))
                if score > best_score and part[opening.end() : closing.start()].strip():
                    best = part[opening.start() : closing.start()].rstrip()
                    best_score = score
            opening = closing
    return best


def pack_whole_hits(hits: Iterable[str], section: str) -> str:
    packed: list[str] = []
    used = 0
    compact = ""
    for text in hits:
        if not text or text in packed:
            continue
        if packed and used + len(text) > SEARCH_SNIPPET_BUDGET:
            if len(text) > SEARCH_SNIPPET_BUDGET:
                continue
            candidate = _shared_paragraphs([*packed, text])
            if len(candidate) > SEARCH_SNIPPET_BUDGET:
                continue
            compact = candidate
        packed.append(text)
        used += len(text)
        if len(packed) == 1 and used >= SEARCH_SNIPPET_BUDGET:
            break
    if section and not any(section in text for text in packed):
        supplemented = [section, *packed]
        evidence = orjson.dumps(supplemented).decode()
        if len(evidence) > SEARCH_SNIPPET_BUDGET:
            evidence = _shared_paragraphs(supplemented)
        if len(evidence) <= SEARCH_SNIPPET_BUDGET:
            return evidence
    return compact or (orjson.dumps(packed).decode() if packed else "")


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
            if getattr(e, "status_code", None) == 404:
                return
            raise

    async def create_store(self, label: str) -> str:
        store = await self.client.vector_stores.create(name=label)
        return store.id

    async def delete_store(self, vector_store_id: str) -> None:
        try:
            await self.client.vector_stores.delete(vector_store_id)
        except Exception as e:
            if getattr(e, "status_code", None) == 404:
                return
            raise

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
        try:
            await self.client.vector_stores.files.delete(vector_store_id=vector_store_id, file_id=file_id)
        except Exception as e:
            if getattr(e, "status_code", None) == 404:
                return
            raise

    async def attached_file_ids(self, vector_store_id: str) -> set[str]:
        ids: set[str] = set()
        page = await self.client.vector_stores.files.list(vector_store_id=vector_store_id, limit=PAGE_SIZE)
        async for file in page:
            if file.id:
                ids.add(file.id)
        return ids

    async def search(self, vector_store_id: str, query: str) -> str:
        result = await self.client.vector_stores.search(vector_store_id=vector_store_id, query=query)
        parts = [[getattr(part, "text", "") or "" for part in hit.content] for hit in result.data]
        section = _matching_section(chain.from_iterable(parts), query) if len(parts) > 1 else ""
        return pack_whole_hits((" ".join(hit).strip() for hit in parts), section)


class FakeKnowledgeBackend:
    _process_dir: ClassVar[Path | None] = None

    @classmethod
    def _dir(cls) -> Path:
        if CONFIG.FAKE_KNOWLEDGE_DIR:
            root = Path(CONFIG.FAKE_KNOWLEDGE_DIR)
        else:
            if cls._process_dir is None:
                cls._process_dir = Path(tempfile.mkdtemp(prefix="fake-knowledge-"))
            root = cls._process_dir
        root.mkdir(parents=True, exist_ok=True)
        return root

    @classmethod
    def reset(cls) -> None:
        for child in cls._dir().iterdir():
            shutil.rmtree(child) if child.is_dir() else child.unlink()

    @classmethod
    def _file_path(cls, file_id: str) -> Path:
        return cls._dir() / "files" / f"{file_id}.json"

    @classmethod
    def _store_path(cls, store_id: str) -> Path:
        return cls._dir() / "stores" / f"{store_id}.json"

    @classmethod
    def _read_file(cls, file_id: str) -> tuple[str, bytes] | None:
        path = cls._file_path(file_id)
        if not path.exists():
            return None
        stored = orjson.loads(path.read_bytes())
        return stored["filename"], base64.b64decode(stored["data"])

    @classmethod
    def _read_attachments(cls, store_id: str) -> set[str]:
        path = cls._store_path(store_id)
        return set(orjson.loads(path.read_bytes())) if path.exists() else set()

    @classmethod
    def _write_attachments(cls, store_id: str, file_ids: set[str]) -> None:
        path = cls._store_path(store_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(orjson.dumps(sorted(file_ids)))

    async def upload_file(self, filename: str, file_data: bytes, content_type: str) -> str:
        file_id = f"fake-file-{uuid4().hex[:12]}"
        path = self._file_path(file_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(orjson.dumps({"filename": filename, "data": base64.b64encode(file_data).decode()}))
        return file_id

    async def delete_file(self, file_id: str) -> None:
        self._file_path(file_id).unlink(missing_ok=True)

    async def create_store(self, label: str) -> str:
        store_id = f"fake-vs-{uuid4().hex[:12]}"
        self._write_attachments(store_id, set())
        return store_id

    async def delete_store(self, vector_store_id: str) -> None:
        self._store_path(vector_store_id).unlink(missing_ok=True)

    async def attach(self, vector_store_id: str, file_id: str) -> None:
        self._write_attachments(vector_store_id, self._read_attachments(vector_store_id) | {file_id})

    async def detach(self, vector_store_id: str, file_id: str) -> None:
        self._write_attachments(vector_store_id, self._read_attachments(vector_store_id) - {file_id})

    async def attached_file_ids(self, vector_store_id: str) -> set[str]:
        return self._read_attachments(vector_store_id)

    async def search(self, vector_store_id: str, query: str) -> str:
        terms = [t for t in query.lower().split() if len(t) > SEARCH_TERM_MIN_LENGTH]
        matches: list[str] = []
        for file_id in sorted(self._read_attachments(vector_store_id)):
            stored = self._read_file(file_id)
            if stored is None:
                continue
            text = stored[1].decode("utf-8", errors="ignore")
            lowered = text.lower()
            if any(term in lowered for term in terms):
                matches.append(text)
        section = _matching_section(matches, query) if len(matches) > 1 else ""
        return pack_whole_hits(matches, section)


def get_knowledge_backend() -> KnowledgeBackend:
    if CONFIG.KNOWLEDGE_BACKEND == KnowledgeBackendEnum.FAKE:
        return FakeKnowledgeBackend()
    return VectorStoreBackend()
