import asyncio
import hashlib
import logging
import time
from dataclasses import dataclass
from uuid import NAMESPACE_OID, UUID, uuid4, uuid5

import orjson
from fastapi import Depends
from langchain_text_splitters import RecursiveCharacterTextSplitter
from qdrant_client.http.exceptions import UnexpectedResponse
from qdrant_client.models import (
    Distance,
    Document,
    FieldCondition,
    Filter,
    FilterSelector,
    Fusion,
    FusionQuery,
    HnswConfigDiff,
    MatchValue,
    Modifier,
    OptimizersConfigDiff,
    PayloadSchemaType,
    PointStruct,
    Prefetch,
    ScalarQuantization,
    ScalarQuantizationConfig,
    ScalarType,
    SparseVectorParams,
    VectorParams,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.ai.embeddings import DEFAULT_BATCH_SIZE, create_embedding
from src.ai.models import DEFAULT_EMBEDDING_MODEL
from src.enums.billing import CostCategoryEnum
from src.enums.knowledge import (
    EmbeddingModeEnum,
    KnowledgeDocumentStatusEnum,
    KnowledgeSourceTypeEnum,
    KnowledgeSyncReasonEnum,
    KnowledgeSyncStatusEnum,
)
from src.infrastructure.db import get_db
from src.infrastructure.qdrant import get_qdrant_client
from src.infrastructure.redis import redis_context
from src.infrastructure.storage import delete_file, get_file, save_file
from src.models.assistant import assistant_knowledge_documents
from src.models.knowledge_document import KnowledgeDocument
from src.schemas.knowledge import KnowledgeReindexResult
from src.services.cost_tracking import CostService
from src.services.document_extraction import ExtractionResult, extract_mistral_ocr
from src.utils.db_utils import paginate

logger = logging.getLogger(__name__)
MAX_FILE_SIZE = 20 * 1024 * 1024  # 20MB
EMBEDDING_DIMENSION = 1536

DENSE_VECTOR_NAME = "dense"
SPARSE_VECTOR_NAME = "sparse"
BM25_MODEL = "Qdrant/bm25"

CHUNK_SIZE = 1000
CHUNK_OVERLAP = 200

HYBRID_PREFETCH_LIMIT = 20


KNOWLEDGE_CACHE_KEY = "workspace:{workspace_id}:has_knowledge"
KNOWLEDGE_CACHE_TTL = 5 * 60  # 5 minutes

KNOWLEDGE_SYNC_CHECK_KEY = "workspace:{workspace_id}:knowledge_sync_check"
KNOWLEDGE_SYNC_CHECK_TTL = 15 * 60  # 15 minutes

QUERY_EMBEDDING_CACHE_KEY = "query_emb:{model}:{query_hash}"
QUERY_EMBEDDING_CACHE_TTL = 60 * 60  # 1 hour

SUPPORTED_MIMES = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".txt": "text/plain",
    ".md": "text/markdown",
}


@dataclass(frozen=True, slots=True)
class SearchResult:
    text: str
    filename: str
    score: float
    chunk_index: int
    document_id: str


@dataclass(frozen=True, slots=True)
class SearchOutcome:
    results: list[SearchResult]
    embedding_tokens: int  # 0 on cache hit
    embedding_ms: float | None = None  # time for embedding generation
    qdrant_ms: float | None = None  # time for Qdrant query
    total_ms: float | None = None  # total search time


class KnowledgeService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.qdrant = get_qdrant_client()

    @staticmethod
    def resolve_content_type(browser_mime: str | None, filename: str | None) -> str | None:
        # Prefers the browser-supplied MIME but falls back to the extension.
        if browser_mime in SUPPORTED_MIMES.values():
            return browser_mime
        if filename and "." in filename:
            return SUPPORTED_MIMES.get(f".{filename.rsplit('.', 1)[-1].lower()}")
        return None

    @staticmethod
    def generate_chunk_id(document_id: UUID, chunk_index: int) -> str:
        # UUID v5 → deterministic Qdrant point ID, enabling idempotent upserts.
        return str(uuid5(NAMESPACE_OID, f"{document_id}_{chunk_index}"))

    async def upload_document(
        self,
        workspace_id: UUID,
        filename: str,
        content_type: str,
        file_data: bytes,
    ) -> KnowledgeDocument:
        doc_id = uuid4()
        storage_key = f"knowledge/{workspace_id}/{doc_id}/{filename}"
        await save_file(storage_key, file_data, content_type)

        doc = KnowledgeDocument(
            id=doc_id,
            filename=filename,
            original_filename=filename,
            content_type=content_type,
            file_size=len(file_data),
            storage_key=storage_key,
            workspace_id=workspace_id,
            status=KnowledgeDocumentStatusEnum.PROCESSING,
        )
        self.db.add(doc)
        await self.db.commit()

        # Lazy import to avoid circular dependency with tasks.py.
        from src.taskiq.tasks.knowledge import process_knowledge_document_task

        await process_knowledge_document_task.kiq(str(doc.id), str(workspace_id))
        logger.info(f"Dispatched background processing for document {doc.id}")

        return doc

    async def process_document(self, doc: KnowledgeDocument, file_data: bytes) -> int:
        extraction = await self._extract_text(file_data, doc.content_type)
        if not extraction.text.strip():
            raise ValueError("Не удалось извлечь текстовое содержимое из документа")

        if extraction.cost_usd > 0:
            await CostService.record_knowledge_cost(
                doc.workspace_id,
                CostCategoryEnum.DOCUMENT_EXTRACTION,
                extraction.provider,
                extraction.cost_usd,
                detail={"document_id": str(doc.id), "pages": extraction.pages, "content_type": doc.content_type},
            )

        chunks = await asyncio.to_thread(self._chunk_text, extraction.text)
        if not chunks:
            raise ValueError("После обработки документ не содержит фрагментов")

        collection_name = f"workspace_{doc.workspace_id}"
        await self._ensure_collection(collection_name)

        embedding = await create_embedding(
            chunks,
            model=None,
            mode=EmbeddingModeEnum.DOCUMENT,
            dimension=None,
            batch_size=DEFAULT_BATCH_SIZE,
        )
        # Collection is provisioned at EMBEDDING_DIMENSION — mismatched vectors
        # would be rejected by Qdrant with an opaque error; fail loudly here.
        if embedding.dimension != EMBEDDING_DIMENSION:
            raise ValueError(
                f"Embedding dimension mismatch: got {embedding.dimension}d from {embedding.model}, "
                f"collection expects {EMBEDDING_DIMENSION}d"
            )

        points = [
            PointStruct(
                id=self.generate_chunk_id(doc.id, i),
                vector={
                    DENSE_VECTOR_NAME: embedding.vectors[i],
                    SPARSE_VECTOR_NAME: Document(text=chunks[i], model=BM25_MODEL),
                },
                payload={
                    "document_id": str(doc.id),
                    "filename": doc.filename,
                    "content_type": doc.content_type,
                    "chunk_index": i,
                    "chunk_total": len(chunks),
                    "text": chunks[i],
                    # Attribution for safe multi-model collections: filter search
                    # to same-model vectors once we start mixing providers.
                    "embedding_model": embedding.model,
                },
            )
            for i in range(len(chunks))
        ]

        await self.qdrant.upsert(collection_name=collection_name, points=points)

        if embedding.total_tokens > 0:
            await CostService.record_chat_completion(
                doc.workspace_id,
                None,
                CostCategoryEnum.EMBEDDING,
                embedding.model,
                embedding.total_tokens,
                extra_detail={"document_id": str(doc.id), "chunks": len(chunks)},
            )

        logger.info(f"Indexed {len(chunks)} chunks for document {doc.filename} ({doc.id})")
        return len(chunks)

    async def _get_query_embedding_cached(self, query: str) -> tuple[list[float], int]:
        # Cache key is scoped by model so a later switch (e.g. OpenAI → Yandex)
        # won't collide with stale entries from the previous provider.
        normalized = query.strip().lower()
        query_hash = hashlib.sha256(normalized.encode()).hexdigest()[:16]
        cache_key = QUERY_EMBEDDING_CACHE_KEY.format(model=DEFAULT_EMBEDDING_MODEL, query_hash=query_hash)

        try:
            async with redis_context() as redis:
                cached = await redis.get(cache_key)
                if cached:
                    logger.debug(f"Query embedding cache hit for: {query[:50]}...")
                    return orjson.loads(cached), 0
        except Exception:
            logger.warning("Redis cache read failed")

        embedding = await create_embedding(
            query,
            model=None,
            mode=EmbeddingModeEnum.QUERY,
            dimension=None,
            batch_size=DEFAULT_BATCH_SIZE,
        )
        vector = embedding.vectors[0]

        try:
            async with redis_context() as redis:
                await redis.set(cache_key, orjson.dumps(vector), ex=QUERY_EMBEDDING_CACHE_TTL)
        except Exception:
            logger.warning("Redis cache write failed")

        return vector, embedding.total_tokens

    async def _extract_text(self, file_data: bytes, content_type: str) -> ExtractionResult:
        match content_type:
            case "application/pdf" | "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
                return await extract_mistral_ocr(file_data, content_type)
            case "text/plain" | "text/markdown":
                return ExtractionResult(text=file_data.decode("utf-8"))
            case _:
                raise ValueError(f"Неподдерживаемый тип содержимого: {content_type}")

    def _chunk_text(self, text: str, chunk_size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> list[str]:
        splitter = RecursiveCharacterTextSplitter(
            chunk_size=chunk_size,
            chunk_overlap=overlap,
            length_function=len,
            separators=["\n\n", "\n", ". ", "! ", "? ", "; ", ", ", " ", ""],
        )
        return splitter.split_text(text)

    async def _ensure_collection(self, collection_name: str) -> None:
        collections = await self.qdrant.get_collections()
        existing = [c.name for c in collections.collections]

        if collection_name in existing:
            return

        created = False
        try:
            await self.qdrant.create_collection(
                collection_name=collection_name,
                vectors_config={
                    DENSE_VECTOR_NAME: VectorParams(size=EMBEDDING_DIMENSION, distance=Distance.COSINE),
                },
                sparse_vectors_config={
                    SPARSE_VECTOR_NAME: SparseVectorParams(modifier=Modifier.IDF),
                },
                quantization_config=ScalarQuantization(
                    scalar=ScalarQuantizationConfig(
                        type=ScalarType.INT8,
                        quantile=0.99,
                        always_ram=True,
                    )
                ),
                hnsw_config=HnswConfigDiff(m=16, ef_construct=100),
                optimizers_config=OptimizersConfigDiff(indexing_threshold=5000),
            )
            created = True
        except UnexpectedResponse as exc:
            if exc.status_code != 409:
                raise
            logger.debug(f"Collection {collection_name} created by concurrent task")

        await self.qdrant.create_payload_index(
            collection_name=collection_name,
            field_name="document_id",
            field_schema=PayloadSchemaType.KEYWORD,
        )
        if created:
            logger.info(
                f"Created hybrid Qdrant collection ({DEFAULT_EMBEDDING_MODEL}, {EMBEDDING_DIMENSION}d): {collection_name}"
            )

    async def _get_assistant_document_ids(self, assistant_id: UUID) -> list[str]:
        result = await self.db.execute(
            select(assistant_knowledge_documents.c.knowledge_document_id).where(
                assistant_knowledge_documents.c.assistant_id == assistant_id,
            )
        )
        return [str(doc_id) for doc_id in result.scalars().all()]

    async def assistant_has_documents(self, assistant_id: UUID) -> bool:
        result = await self.db.execute(
            select(func.count())
            .select_from(assistant_knowledge_documents)
            .where(assistant_knowledge_documents.c.assistant_id == assistant_id)
        )
        count = result.scalar() or 0
        return count > 0

    async def search(
        self,
        workspace_id: UUID,
        query: str,
        limit: int = 3,
        assistant_id: UUID | None = None,
    ) -> SearchOutcome:
        collection_name = f"workspace_{workspace_id}"
        empty = SearchOutcome(results=[], embedding_tokens=0)

        # Track embedding cost incurred before the Qdrant query so it survives search failures.
        embedding_tokens: int = 0
        t_start = time.monotonic()
        embedding_ms: float | None = None
        qdrant_ms: float | None = None

        try:
            search_filter = None
            if assistant_id:
                doc_ids = await self._get_assistant_document_ids(assistant_id)
                if not doc_ids:
                    logger.debug(f"No knowledge documents assigned to assistant {assistant_id}")
                    return empty
                search_filter = Filter(
                    should=[FieldCondition(key="document_id", match=MatchValue(value=doc_id)) for doc_id in doc_ids]
                )

            t_emb = time.monotonic()
            query_embedding, embedding_tokens = await self._get_query_embedding_cached(query)
            embedding_ms = (time.monotonic() - t_emb) * 1000.0

            # Hybrid: dense (semantic) + sparse (BM25) fused via RRF; no per-branch threshold.
            t_qdr = time.monotonic()
            response = await self.qdrant.query_points(
                collection_name=collection_name,
                prefetch=[
                    Prefetch(
                        query=Document(text=query, model=BM25_MODEL),
                        using=SPARSE_VECTOR_NAME,
                        limit=HYBRID_PREFETCH_LIMIT,
                        filter=search_filter,
                    ),
                    Prefetch(
                        query=query_embedding,
                        using=DENSE_VECTOR_NAME,
                        limit=HYBRID_PREFETCH_LIMIT,
                        filter=search_filter,
                    ),
                ],
                query=FusionQuery(fusion=Fusion.RRF),
                limit=limit,
                with_payload=True,
            )
            qdrant_ms = (time.monotonic() - t_qdr) * 1000.0

            points = response.points
            if points:
                scores = [r.score for r in points]
                logger.debug(f"Knowledge hybrid search scores: {scores}")

            results = [
                SearchResult(
                    text=r.payload["text"],
                    filename=r.payload["filename"],
                    score=r.score,
                    chunk_index=r.payload["chunk_index"],
                    document_id=r.payload["document_id"],
                )
                for r in points
                if r.payload
            ]
            if not results:
                await self._schedule_sync_check(workspace_id, reason=KnowledgeSyncReasonEnum.EMPTY_SEARCH)

            total_ms = (time.monotonic() - t_start) * 1000.0
            return SearchOutcome(
                results=results,
                embedding_tokens=embedding_tokens,
                embedding_ms=round(embedding_ms, 1),
                qdrant_ms=round(qdrant_ms, 1),
                total_ms=round(total_ms, 1),
            )

        except Exception as e:
            error_str = str(e).lower()
            if "not found" in error_str or "doesn't exist" in error_str:
                logger.debug(f"No knowledge collection for workspace {workspace_id}")
                await self._schedule_sync_check(workspace_id, reason=KnowledgeSyncReasonEnum.COLLECTION_MISSING)
            else:
                logger.warning(f"Knowledge search failed for workspace {workspace_id}")

            # Preserve already-incurred embedding cost on failure so the caller can still record it.
            total_ms = (time.monotonic() - t_start) * 1000.0
            return SearchOutcome(
                results=[],
                embedding_tokens=embedding_tokens,
                embedding_ms=round(embedding_ms, 1) if embedding_ms is not None else None,
                qdrant_ms=round(qdrant_ms, 1) if qdrant_ms is not None else None,
                total_ms=round(total_ms, 1),
            )

    async def has_documents(self, workspace_id: UUID) -> bool:
        result = await self.db.execute(
            select(func.count())
            .select_from(KnowledgeDocument)
            .where(
                KnowledgeDocument.workspace_id == workspace_id,
                KnowledgeDocument.status == KnowledgeDocumentStatusEnum.READY,
            )
        )
        count = result.scalar() or 0
        return count > 0

    async def reindex_workspace_documents(
        self,
        workspace_id: UUID,
        reason: KnowledgeSyncReasonEnum,
    ) -> KnowledgeReindexResult:
        result = await self.db.execute(
            select(KnowledgeDocument)
            .where(
                KnowledgeDocument.workspace_id == workspace_id,
                KnowledgeDocument.status == KnowledgeDocumentStatusEnum.READY,
            )
            .order_by(KnowledgeDocument.created_at.asc())
        )
        docs = list(result.scalars().all())
        if not docs:
            return KnowledgeReindexResult(
                status=KnowledgeSyncStatusEnum.SKIPPED,
                processed=0,
                failed=0,
                reason=reason,
            )

        processed = 0
        failed = 0

        for doc in docs:
            file_data = await get_file(doc.storage_key)
            if not file_data:
                doc.status = KnowledgeDocumentStatusEnum.FAILED
                doc.error_message = "Файл не найден в хранилище"
                failed += 1
                continue

            try:
                chunk_count = await self.process_document(doc, file_data)
                doc.chunk_count = chunk_count
                doc.status = KnowledgeDocumentStatusEnum.READY
                processed += 1
            except Exception as e:
                logger.exception(f"Error reindexing knowledge document {doc.id}")
                doc.status = KnowledgeDocumentStatusEnum.FAILED
                doc.error_message = str(e)[:500]
                failed += 1

        await self.db.commit()
        await KnowledgeService.invalidate_cache(workspace_id)

        logger.info(
            f"Reindexed knowledge workspace {workspace_id}: processed={processed}, failed={failed}, reason={reason}"
        )
        return KnowledgeReindexResult(
            status=KnowledgeSyncStatusEnum.SUCCESS,
            processed=processed,
            failed=failed,
            reason=reason,
        )

    async def reindex_missing_documents(
        self,
        workspace_id: UUID,
        reason: KnowledgeSyncReasonEnum,
    ) -> KnowledgeReindexResult:
        result = await self.db.execute(
            select(KnowledgeDocument)
            .where(
                KnowledgeDocument.workspace_id == workspace_id,
                KnowledgeDocument.status == KnowledgeDocumentStatusEnum.READY,
            )
            .order_by(KnowledgeDocument.created_at.asc())
        )
        docs = list(result.scalars().all())
        if not docs:
            return KnowledgeReindexResult(
                status=KnowledgeSyncStatusEnum.SKIPPED,
                processed=0,
                failed=0,
                reason=KnowledgeSyncReasonEnum.NO_READY_DOCS,
            )

        collection_name = f"workspace_{workspace_id}"
        processed = 0
        failed = 0

        indexed_doc_ids = await self._get_indexed_document_ids(collection_name, [doc.id for doc in docs])

        for doc in docs:
            if str(doc.id) in indexed_doc_ids:
                continue

            file_data = await get_file(doc.storage_key)
            if not file_data:
                doc.status = KnowledgeDocumentStatusEnum.FAILED
                doc.error_message = "Файл не найден в хранилище"
                failed += 1
                continue

            try:
                chunk_count = await self.process_document(doc, file_data)
                doc.chunk_count = chunk_count
                doc.status = KnowledgeDocumentStatusEnum.READY
                processed += 1
            except Exception as e:
                logger.exception(f"Error reindexing knowledge document {doc.id}")
                doc.status = KnowledgeDocumentStatusEnum.FAILED
                doc.error_message = str(e)[:500]
                failed += 1

        await self.db.commit()
        await KnowledgeService.invalidate_cache(workspace_id)

        if processed == 0 and failed == 0:
            return KnowledgeReindexResult(
                status=KnowledgeSyncStatusEnum.SKIPPED,
                processed=0,
                failed=0,
                reason=reason,
            )

        return KnowledgeReindexResult(
            status=KnowledgeSyncStatusEnum.SUCCESS,
            processed=processed,
            failed=failed,
            reason=reason,
        )

    async def _get_indexed_document_ids(self, collection_name: str, document_ids: list[UUID]) -> set[str]:
        if not document_ids:
            return set()

        try:
            points, _ = await self.qdrant.scroll(
                collection_name=collection_name,
                scroll_filter=Filter(
                    should=[
                        FieldCondition(key="document_id", match=MatchValue(value=str(doc_id)))
                        for doc_id in document_ids
                    ]
                ),
                limit=len(document_ids),  # one point per doc is enough
                with_payload=["document_id"],
                with_vectors=False,
            )
            return {p.payload["document_id"] for p in points if p.payload}
        except Exception:
            # Collection may not exist yet — treat all as missing.
            return set()

    async def _schedule_sync_check(self, workspace_id: UUID, reason: KnowledgeSyncReasonEnum) -> None:
        if not await self.has_documents(workspace_id):
            return

        cache_key = KNOWLEDGE_SYNC_CHECK_KEY.format(workspace_id=workspace_id)
        try:
            async with redis_context() as redis:
                scheduled = await redis.set(cache_key, reason.value, ex=KNOWLEDGE_SYNC_CHECK_TTL, nx=True)
            if not scheduled:
                return
        except Exception:
            logger.warning("Failed to schedule knowledge sync check")
            return

        try:
            # Lazy import to avoid circular dependency with tasks.py.
            from src.taskiq.tasks.knowledge import sync_knowledge_workspace_task

            await sync_knowledge_workspace_task.kiq(str(workspace_id), reason.value)
            logger.info(f"Queued knowledge sync check for workspace {workspace_id} (reason={reason})")
        except Exception:
            logger.warning("Failed to enqueue knowledge sync check")

    async def delete_document(self, doc_id: UUID, workspace_id: UUID) -> bool:
        result = await self.db.execute(
            select(KnowledgeDocument).where(
                KnowledgeDocument.id == doc_id,
                KnowledgeDocument.workspace_id == workspace_id,
            )
        )
        doc = result.scalar_one_or_none()
        if not doc:
            return False

        collection_name = f"workspace_{workspace_id}"
        try:
            await self.qdrant.delete(
                collection_name=collection_name,
                points_selector=FilterSelector(
                    filter=Filter(must=[FieldCondition(key="document_id", match=MatchValue(value=str(doc_id)))])
                ),
            )
        except Exception:
            logger.warning(f"Failed to delete vectors for document {doc_id}")

        try:
            await delete_file(doc.storage_key)
        except Exception:
            logger.warning("Failed to delete file from storage")

        await self.db.delete(doc)
        await self.db.commit()

        logger.info(f"Deleted knowledge document {doc.filename} ({doc_id})")
        return True

    async def list_documents(
        self,
        workspace_id: UUID,
        page: int = 1,
        page_size: int = 50,
        source_type: KnowledgeSourceTypeEnum | None = None,
    ) -> tuple[list[KnowledgeDocument], int]:
        filters = [KnowledgeDocument.workspace_id == workspace_id]
        if source_type is not None:
            filters.append(KnowledgeDocument.source_type == source_type)

        query = select(KnowledgeDocument).where(*filters).order_by(KnowledgeDocument.created_at.desc())
        return await paginate(self.db, query, page=page, page_size=page_size)

    async def get_document_by_id(self, doc_id: UUID, workspace_id: UUID) -> KnowledgeDocument | None:
        result = await self.db.execute(
            select(KnowledgeDocument).where(
                KnowledgeDocument.id == doc_id,
                KnowledgeDocument.workspace_id == workspace_id,
            )
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def invalidate_cache(workspace_id: UUID) -> None:
        cache_key = KNOWLEDGE_CACHE_KEY.format(workspace_id=workspace_id)
        try:
            async with redis_context() as redis:
                await redis.delete(cache_key)
            logger.debug(f"Invalidated knowledge cache for workspace {workspace_id}")
        except Exception:
            logger.warning("Failed to invalidate knowledge cache")


async def get_knowledge_service(db: AsyncSession = Depends(get_db)) -> KnowledgeService:
    return KnowledgeService(db)
