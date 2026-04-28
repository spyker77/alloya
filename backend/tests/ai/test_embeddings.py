from unittest.mock import AsyncMock, MagicMock

import pytest

from src.ai.embeddings import (
    DEFAULT_BATCH_SIZE,
    DEFAULT_EMBEDDING_DIMENSION,
    EmbeddingResult,
    UnsupportedProviderError,
    create_embedding,
)
from src.enums.assistant import ModelProviderEnum
from src.enums.knowledge import EmbeddingModeEnum


def _fake_embedding_response(count: int, dim: int, tokens_per: int):
    data = [MagicMock(embedding=[0.1] * dim) for _ in range(count)]
    usage = MagicMock(prompt_tokens=count * tokens_per)
    response = MagicMock()
    response.data = data
    response.usage = usage
    return response


# create_embedding — basic shapes


async def test_single_string_returns_single_vector(mock_openai_client):
    mock_openai_client.embeddings.create = AsyncMock(
        return_value=_fake_embedding_response(1, DEFAULT_EMBEDDING_DIMENSION, 10)
    )

    result = await create_embedding(
        "hello world",
        model=None,
        mode=EmbeddingModeEnum.DOCUMENT,
        dimension=None,
        batch_size=DEFAULT_BATCH_SIZE,
    )

    assert isinstance(result, EmbeddingResult)
    assert len(result.vectors) == 1
    assert len(result.vectors[0]) == DEFAULT_EMBEDDING_DIMENSION
    assert result.model == "text-embedding-3-small"
    assert result.provider == ModelProviderEnum.OPENAI
    assert result.mode == EmbeddingModeEnum.DOCUMENT
    assert result.total_tokens == 10
    assert result.dimension == DEFAULT_EMBEDDING_DIMENSION


async def test_list_of_strings_returns_matching_vector_count(mock_openai_client):
    mock_openai_client.embeddings.create = AsyncMock(
        return_value=_fake_embedding_response(3, DEFAULT_EMBEDDING_DIMENSION, 10)
    )

    result = await create_embedding(
        ["a", "b", "c"],
        model=None,
        mode=EmbeddingModeEnum.DOCUMENT,
        dimension=None,
        batch_size=DEFAULT_BATCH_SIZE,
    )

    assert len(result.vectors) == 3
    assert result.total_tokens == 30


async def test_empty_list_short_circuits_without_api_call(mock_openai_client):
    mock_openai_client.embeddings.create = AsyncMock(
        return_value=_fake_embedding_response(0, DEFAULT_EMBEDDING_DIMENSION, 10)
    )

    result = await create_embedding(
        [],
        model=None,
        mode=EmbeddingModeEnum.DOCUMENT,
        dimension=None,
        batch_size=DEFAULT_BATCH_SIZE,
    )

    # No vectors, zero tokens, and critically — we didn't hit the API.
    assert result.vectors == []
    assert result.total_tokens == 0
    assert result.model == "text-embedding-3-small"
    assert result.provider == ModelProviderEnum.OPENAI
    mock_openai_client.embeddings.create.assert_not_called()


async def test_mode_query_is_recorded_on_result(mock_openai_client):
    mock_openai_client.embeddings.create = AsyncMock(
        return_value=_fake_embedding_response(1, DEFAULT_EMBEDDING_DIMENSION, 10)
    )

    result = await create_embedding(
        "what is the plan?",
        model=None,
        mode=EmbeddingModeEnum.QUERY,
        dimension=None,
        batch_size=DEFAULT_BATCH_SIZE,
    )

    assert result.mode == EmbeddingModeEnum.QUERY
    # For OpenAI, mode is metadata-only — same model regardless of mode.
    assert result.model == "text-embedding-3-small"


# create_embedding — batching


async def test_batching_splits_input_across_multiple_api_calls(mock_openai_client):
    call_inputs: list[list[str]] = []

    async def capture_and_respond(**kwargs):
        call_inputs.append(list(kwargs["input"]))
        return _fake_embedding_response(len(kwargs["input"]), DEFAULT_EMBEDDING_DIMENSION, 10)

    mock_openai_client.embeddings.create = AsyncMock(side_effect=capture_and_respond)

    # 25 with batch_size=20 → 2 calls: 20 + 5.
    texts = [f"chunk-{i}" for i in range(25)]
    result = await create_embedding(
        texts,
        model=None,
        mode=EmbeddingModeEnum.DOCUMENT,
        dimension=None,
        batch_size=20,
    )

    assert len(call_inputs) == 2
    assert len(call_inputs[0]) == 20
    assert len(call_inputs[1]) == 5
    assert len(result.vectors) == 25
    # Token usage accumulates across batches (10 per text × 25 = 250).
    assert result.total_tokens == 250


async def test_batch_size_smaller_than_input_count(mock_openai_client):
    call_count = 0

    async def counting_response(**kwargs):
        nonlocal call_count
        call_count += 1
        return _fake_embedding_response(len(kwargs["input"]), DEFAULT_EMBEDDING_DIMENSION, 10)

    mock_openai_client.embeddings.create = AsyncMock(side_effect=counting_response)

    result = await create_embedding(
        ["a", "b", "c", "d"],
        model=None,
        mode=EmbeddingModeEnum.DOCUMENT,
        dimension=None,
        batch_size=2,
    )

    assert call_count == 2
    assert len(result.vectors) == 4


async def test_single_batch_when_input_fits(mock_openai_client):
    mock_openai_client.embeddings.create = AsyncMock(
        return_value=_fake_embedding_response(5, DEFAULT_EMBEDDING_DIMENSION, 10)
    )

    await create_embedding(
        [f"t{i}" for i in range(5)],
        model=None,
        mode=EmbeddingModeEnum.DOCUMENT,
        dimension=None,
        batch_size=20,
    )

    assert mock_openai_client.embeddings.create.call_count == 1


# create_embedding — dimension handling


async def test_dimension_override_forwarded_to_openai(mock_openai_client):
    mock_openai_client.embeddings.create = AsyncMock(return_value=_fake_embedding_response(1, 512, 10))

    result = await create_embedding(
        "hi",
        model=None,
        mode=EmbeddingModeEnum.DOCUMENT,
        dimension=512,
        batch_size=DEFAULT_BATCH_SIZE,
    )

    # Verify the override reached the SDK call.
    kwargs = mock_openai_client.embeddings.create.call_args.kwargs
    assert kwargs["dimensions"] == 512
    assert result.dimension == 512


async def test_default_dimension_is_1536(mock_openai_client):
    mock_openai_client.embeddings.create = AsyncMock(
        return_value=_fake_embedding_response(1, DEFAULT_EMBEDDING_DIMENSION, 10)
    )

    await create_embedding(
        "hi",
        model=None,
        mode=EmbeddingModeEnum.DOCUMENT,
        dimension=None,
        batch_size=DEFAULT_BATCH_SIZE,
    )

    kwargs = mock_openai_client.embeddings.create.call_args.kwargs
    assert kwargs["dimensions"] == DEFAULT_EMBEDDING_DIMENSION


# create_embedding — error paths


async def test_unknown_model_raises_key_error(mock_openai_client):
    with pytest.raises(KeyError, match="Unknown model"):
        await create_embedding(
            "hi",
            model="nonexistent-model",
            mode=EmbeddingModeEnum.DOCUMENT,
            dimension=None,
            batch_size=DEFAULT_BATCH_SIZE,
        )


async def test_non_embedding_model_raises_value_error(mock_openai_client):
    # gpt-5.4 exists in MODEL_REGISTRY but is a chat model, not an embedding one.
    with pytest.raises(ValueError, match="not a registered embedding model"):
        await create_embedding(
            "hi",
            model="gpt-5.4",
            mode=EmbeddingModeEnum.DOCUMENT,
            dimension=None,
            batch_size=DEFAULT_BATCH_SIZE,
        )


async def test_yandex_provider_raises_unsupported(mock_openai_client):
    # text-search-doc is registered (Yandex), but the path isn't wired up yet.
    with pytest.raises(UnsupportedProviderError, match="Yandex embeddings not yet wired"):
        await create_embedding(
            "hi",
            model="text-search-doc",
            mode=EmbeddingModeEnum.DOCUMENT,
            dimension=None,
            batch_size=DEFAULT_BATCH_SIZE,
        )


async def test_yandex_query_model_also_raises_unsupported(mock_openai_client):
    with pytest.raises(UnsupportedProviderError):
        await create_embedding(
            "what plan?",
            model="text-search-query",
            mode=EmbeddingModeEnum.QUERY,
            dimension=None,
            batch_size=DEFAULT_BATCH_SIZE,
        )


# Model/provider metadata


async def test_result_provider_matches_registry(mock_openai_client):
    mock_openai_client.embeddings.create = AsyncMock(
        return_value=_fake_embedding_response(1, DEFAULT_EMBEDDING_DIMENSION, 10)
    )

    result = await create_embedding(
        "hi",
        model="text-embedding-3-small",
        mode=EmbeddingModeEnum.DOCUMENT,
        dimension=None,
        batch_size=DEFAULT_BATCH_SIZE,
    )

    assert result.provider == ModelProviderEnum.OPENAI
    assert result.model == "text-embedding-3-small"
