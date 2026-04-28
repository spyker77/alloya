import logging
from dataclasses import dataclass

from src.ai.models import DEFAULT_EMBEDDING_MODEL, MODEL_REGISTRY
from src.enums.assistant import ModelProviderEnum
from src.enums.knowledge import EmbeddingModeEnum
from src.infrastructure.openrouter import get_openrouter_client

logger = logging.getLogger(__name__)

DEFAULT_EMBEDDING_DIMENSION = 1536
DEFAULT_BATCH_SIZE = 20

_EMBEDDING_MODELS: frozenset[str] = frozenset(
    {
        "text-embedding-3-small",
        "text-search-doc",
        "text-search-query",
    }
)


class UnsupportedProviderError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class EmbeddingResult:
    vectors: list[list[float]]
    model: str
    provider: ModelProviderEnum
    mode: EmbeddingModeEnum
    total_tokens: int
    dimension: int


async def create_embedding(
    texts: str | list[str],
    model: str | None,
    mode: EmbeddingModeEnum,
    dimension: int | None,
    batch_size: int,
) -> EmbeddingResult:
    # Yandex uses `mode` to pick text-search-doc vs text-search-query; OpenAI treats it as metadata.
    model_id = model if model is not None else DEFAULT_EMBEDDING_MODEL
    if model_id not in MODEL_REGISTRY:
        raise KeyError(f"Unknown model '{model_id}'. Available: {sorted(MODEL_REGISTRY)}")
    if model_id not in _EMBEDDING_MODELS:
        raise ValueError(
            f"Model '{model_id}' is not a registered embedding model. Embedding models: {sorted(_EMBEDDING_MODELS)}"
        )

    spec = MODEL_REGISTRY[model_id]
    target_dim = dimension if dimension is not None else DEFAULT_EMBEDDING_DIMENSION

    batch = [texts] if isinstance(texts, str) else list(texts)

    if not batch:
        return EmbeddingResult(
            vectors=[],
            model=model_id,
            provider=spec.provider,
            mode=mode,
            total_tokens=0,
            dimension=target_dim,
        )

    match spec.provider:
        case ModelProviderEnum.OPENAI:
            vectors, total_tokens = await _embed_via_openrouter(
                batch,
                model_id,
                target_dim,
                batch_size,
            )
        case ModelProviderEnum.YANDEX:
            raise UnsupportedProviderError(
                f"Yandex embeddings not yet wired up (model={model_id}, mode={mode}). "
                "This is a planned follow-up; see src/ai/embeddings.py."
            )
        case _:
            raise UnsupportedProviderError(
                f"Provider '{spec.provider}' has no embedding implementation (model={model_id})."
            )

    return EmbeddingResult(
        vectors=vectors,
        model=model_id,
        provider=spec.provider,
        mode=mode,
        total_tokens=total_tokens,
        dimension=target_dim,
    )


async def _embed_via_openrouter(
    texts: list[str],
    model: str,
    dimension: int,
    batch_size: int,
) -> tuple[list[list[float]], int]:
    client = get_openrouter_client()
    vectors: list[list[float]] = []
    total_tokens = 0

    for start in range(0, len(texts), batch_size):
        chunk = texts[start : start + batch_size]
        response = await client.embeddings.create(
            model=f"openai/{model}",
            input=chunk,
            dimensions=dimension,
        )
        vectors.extend(item.embedding for item in response.data)
        total_tokens += response.usage.prompt_tokens

    return vectors, total_tokens
