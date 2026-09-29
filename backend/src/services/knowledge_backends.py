import asyncio
import base64
import logging
import re
import shutil
import tempfile
import time
import unicodedata
from collections.abc import Iterable
from pathlib import Path
from typing import ClassVar, Protocol
from uuid import uuid4

import orjson
from openai import BadRequestError

from src.ai.models import REALTIME_TO_CHAT_MODEL
from src.ai.prompt_assembler import KB_DENIAL_PATTERN, kb_synth_prompt
from src.ai.tool_call_parsing import (
    contains_spoken_json_object,
    contains_tool_result_tag,
    has_speakable_content,
    heal_excision_seam,
)
from src.config import CONFIG
from src.enums.knowledge import KnowledgeBackendEnum
from src.infrastructure.yandex import get_yandex_vector_store_client

logger = logging.getLogger(__name__)

VS_INDEX_TIMEOUT_SECONDS = 180
PAGE_SIZE = 100
ALREADY_INDEXED_MESSAGE = "already indexed or being indexed"
SEARCH_SNIPPET_BUDGET = 6000
SEARCH_TERM_MIN_LENGTH = 3
MARKDOWN_NOISE_RE = re.compile(r"\*+|`+|^#{1,6}\s+|^[-•]\s+", re.MULTILINE)
MARKDOWN_AUTOLINK_RE = re.compile(r"<(https?://[^\s<>]+)>")


def strip_spoken_markdown(text: str) -> str:
    cleaned = MARKDOWN_AUTOLINK_RE.sub(r"\1", text)
    cleaned = MARKDOWN_NOISE_RE.sub("", cleaned)
    cleaned = re.sub(r"\s*\n+\s*", " ", cleaned)
    return heal_excision_seam(cleaned).strip()


NOTHING_FOUND_RENDERINGS = re.compile(
    r"""^[\s\(\[«"'“„<]*(?:пустая\s+строка|пустой\s+ответ|пусто|нет\s+ответа|ничего\s+не\s+найдено|
    ничего|empty(?:\s+string)?|none|null|n/a|—|-)?[\s\)\]»"'”“<>.]*$""",
    re.IGNORECASE | re.VERBOSE,
)


def clean_spoken_kb_answer(text: str) -> str:
    text = "".join(char for char in text if unicodedata.category(char) != "Cf")
    if contains_spoken_json_object(text) or contains_tool_result_tag(text):
        return ""
    spoken = strip_spoken_markdown(text)
    if not has_speakable_content(spoken) or NOTHING_FOUND_RENDERINGS.match(spoken):
        return ""
    return spoken


FIRST_SENTENCE_STREAMING_RE = re.compile(r"^\s*(.+?[.!?…])(?=\s)", re.DOTALL)


class KbAnswerProgress:
    def __init__(self) -> None:
        self.first_delta_at: float | None = None
        self.first_sentence: asyncio.Future[str | None] = asyncio.get_running_loop().create_future()
        self.text = ""

    def note_delta(self, delta: str) -> None:
        if not delta:
            return
        self.text += delta
        if self.first_delta_at is None:
            self.first_delta_at = time.monotonic()
        if not self.first_sentence.done():
            sentence = FIRST_SENTENCE_STREAMING_RE.match(self.text)
            if sentence is not None:
                self.first_sentence.set_result(sentence.group(1))

    def finish(self) -> None:
        if not self.first_sentence.done():
            self.first_sentence.set_result(None)


FILE_SEARCH_MAX_RESULTS = 8
KB_ANSWER_DEADLINE = 6.0
KB_ANSWER_MAX_TOKENS = 500
KB_ANSWER_REASONING_EFFORT = "none"


class KbAnswer:
    def __init__(self, text: str | None, input_tokens: int = 0, output_tokens: int = 0) -> None:
        self.text = text
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens


def finished_kb_answer(text: str, input_tokens: int, output_tokens: int) -> KbAnswer:
    found = clean_spoken_kb_answer(text)
    if text.strip() and not found:
        logger.warning("KB answer rejected non-speech output")
    if not found or KB_DENIAL_PATTERN.search(found):
        return KbAnswer(None, input_tokens, output_tokens)
    return KbAnswer(found, input_tokens, output_tokens)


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

    async def answer(
        self,
        vector_store_id: str,
        query: str,
        history: str,
        realtime_model: str,
        instructions: str,
        progress: KbAnswerProgress,
    ) -> KbAnswer: ...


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
        return pack_whole_hits(
            " ".join((getattr(part, "text", "") or "") for part in hit.content).strip() for hit in result.data
        )

    async def answer(
        self,
        vector_store_id: str,
        query: str,
        history: str,
        realtime_model: str,
        instructions: str,
        progress: KbAnswerProgress,
    ) -> KbAnswer:
        if not query.strip() or not vector_store_id:
            progress.finish()
            return KbAnswer(None)
        model_uri = f"gpt://{CONFIG.YANDEX_FOLDER_ID}/{REALTIME_TO_CHAT_MODEL[realtime_model]}/latest"
        prompt = kb_synth_prompt(history, query)
        text = ""
        input_tokens = output_tokens = 0
        completed = False
        try:
            async with asyncio.timeout(KB_ANSWER_DEADLINE):
                stream = await self.client.responses.create(
                    model=model_uri,
                    instructions=instructions,
                    input=[{"role": "user", "content": prompt}],
                    tools=[
                        {
                            "type": "file_search",
                            "vector_store_ids": [vector_store_id],
                            "max_num_results": FILE_SEARCH_MAX_RESULTS,
                        }
                    ],
                    tool_choice={"type": "file_search"},
                    max_output_tokens=KB_ANSWER_MAX_TOKENS,
                    reasoning={"effort": KB_ANSWER_REASONING_EFFORT},
                    stream=True,
                )
                async with stream:
                    async for event in stream:
                        kind = getattr(event, "type", "") or ""
                        usage = getattr(getattr(event, "response", None), "usage", None)
                        if usage is not None:
                            input_tokens = int(getattr(usage, "input_tokens", 0) or 0)
                            output_tokens = int(getattr(usage, "output_tokens", 0) or 0)
                        if kind == "response.output_text.delta":
                            delta = getattr(event, "delta", "") or ""
                            text += delta
                            progress.note_delta(delta)
                        elif kind == "response.completed":
                            completed = True
                            break
                        elif kind in {"response.incomplete", "response.failed", "response.error", "error"}:
                            logger.warning(f"KB answer did not complete: {kind}")
                            break
        except Exception:
            logger.exception(f"KB answer failed for {query!r}")
            return KbAnswer(None, input_tokens, output_tokens)
        finally:
            progress.finish()
        if not completed:
            return KbAnswer(None, input_tokens, output_tokens)
        return finished_kb_answer(text, input_tokens, output_tokens)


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

    async def answer(
        self,
        vector_store_id: str,
        query: str,
        history: str,
        realtime_model: str,
        instructions: str,
        progress: KbAnswerProgress,
    ) -> KbAnswer:
        found = await self.search(vector_store_id, query)
        if not found or KB_DENIAL_PATTERN.search(found):
            progress.finish()
            return KbAnswer(None)
        progress.note_delta(found)
        progress.finish()
        return finished_kb_answer(found, 0, 0)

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
        return pack_whole_hits(matches)


def get_knowledge_backend() -> KnowledgeBackend:
    if CONFIG.KNOWLEDGE_BACKEND == KnowledgeBackendEnum.FAKE:
        return FakeKnowledgeBackend()
    return VectorStoreBackend()
