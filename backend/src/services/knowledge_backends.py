import asyncio
import logging
import re
from collections.abc import Iterable
from typing import ClassVar, Protocol

from openai import BadRequestError

from src.ai.models import REALTIME_TO_CHAT_MODEL
from src.ai.prompt_assembler import KB_DENIAL_PATTERN, kb_synth_prompt
from src.ai.tool_call_parsing import contains_spoken_json_object, contains_tool_result_tag, heal_excision_seam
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
MARKDOWN_NOISE_RE = re.compile(r"\*+|`+|^#{1,6}\s+|^[-•]\s+", re.MULTILINE)


def strip_spoken_markdown(text: str) -> str:
    cleaned = MARKDOWN_NOISE_RE.sub("", text)
    cleaned = re.sub(r"\s*\n+\s*", " ", cleaned)
    return heal_excision_seam(cleaned).strip()


def clean_spoken_kb_answer(text: str) -> str:
    if contains_spoken_json_object(text) or contains_tool_result_tag(text):
        return ""
    return strip_spoken_markdown(text)


FILE_SEARCH_MAX_RESULTS = 8
KB_ANSWER_DEADLINE = 6.0
KB_ANSWER_MAX_TOKENS = 500


class KbAnswer:
    def __init__(self, text: str | None, input_tokens: int = 0, output_tokens: int = 0) -> None:
        self.text = text
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens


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
    ) -> KbAnswer:
        if not query.strip() or not vector_store_id:
            return KbAnswer(None)
        model_uri = f"gpt://{CONFIG.YANDEX_FOLDER_ID}/{REALTIME_TO_CHAT_MODEL[realtime_model]}/latest"
        prompt = kb_synth_prompt(history, query)
        text = ""
        input_tokens = output_tokens = 0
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
                    stream=True,
                )
                async for event in stream:
                    kind = getattr(event, "type", "") or ""
                    if kind == "response.output_text.delta":
                        text += getattr(event, "delta", "") or ""
                    elif kind in {"response.completed", "response.incomplete"}:
                        usage = getattr(getattr(event, "response", None), "usage", None)
                        input_tokens = int(getattr(usage, "input_tokens", 0) or 0)
                        output_tokens = int(getattr(usage, "output_tokens", 0) or 0)
                    elif kind in {"response.failed", "response.error", "error"}:
                        logger.warning(f"KB answer error for {query!r}: {getattr(event, 'error', None)}")
                        return KbAnswer(None, input_tokens, output_tokens)
        except Exception:
            logger.exception(f"KB answer failed for {query!r}")
            return KbAnswer(None)
        found = clean_spoken_kb_answer(text)
        if text.strip() and not found:
            logger.warning("KB answer rejected non-speech output")
        if not found or KB_DENIAL_PATTERN.search(found):
            return KbAnswer(None, input_tokens, output_tokens)
        return KbAnswer(found, input_tokens, output_tokens)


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

    async def answer(
        self,
        vector_store_id: str,
        query: str,
        history: str,
        realtime_model: str,
        instructions: str,
    ) -> KbAnswer:
        found = await self.search(vector_store_id, query)
        if not found or KB_DENIAL_PATTERN.search(found):
            return KbAnswer(None)
        return KbAnswer(found)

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
