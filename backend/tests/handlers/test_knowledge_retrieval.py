from types import SimpleNamespace

from src.handlers.call_helpers.knowledge_retrieval import retrieve_kb_answer


def _ev(type_: str, **kw) -> SimpleNamespace:
    return SimpleNamespace(type=type_, **kw)


def _client_streaming(events: list) -> SimpleNamespace:
    async def _create(**_kwargs):
        async def gen():
            for e in events:
                yield e

        return gen()

    return SimpleNamespace(responses=SimpleNamespace(create=_create))


def _patch_client(monkeypatch, client) -> None:
    monkeypatch.setattr("src.handlers.call_helpers.knowledge_retrieval.get_yandex_vector_store_client", lambda: client)


async def test_retrieve_accumulates_text_and_captures_usage(monkeypatch):
    _patch_client(
        monkeypatch,
        _client_streaming(
            [
                _ev("response.output_text.delta", delta="Данные хранятся "),
                _ev("response.output_text.delta", delta="в России."),
                _ev(
                    "response.completed",
                    response=SimpleNamespace(usage=SimpleNamespace(input_tokens=12, output_tokens=5)),
                ),
            ]
        ),
    )
    result = await retrieve_kb_answer("где хранятся данные", "vs-1", "speech-realtime-260528")

    assert result.answer == "Данные хранятся в России."
    assert (result.input_tokens, result.output_tokens) == (12, 5)  # usage → cost tracking must not silently break


async def test_retrieve_error_event_returns_none(monkeypatch):
    _patch_client(
        monkeypatch,
        _client_streaming(
            [
                _ev("response.output_text.delta", delta="частичный"),
                _ev("response.failed", error="boom"),
            ]
        ),
    )
    result = await retrieve_kb_answer("q", "vs-1", "m")

    assert result.answer is None  # a failed retrieval must not speak a half-answer


async def test_retrieve_empty_answer_returns_none(monkeypatch):
    _patch_client(monkeypatch, _client_streaming([_ev("response.completed", response=SimpleNamespace(usage=None))]))
    result = await retrieve_kb_answer("q", "vs-1", "m")

    assert result.answer is None  # no text → None so the caller falls back, never speaks an empty line


async def test_retrieve_client_exception_returns_none(monkeypatch):
    def _raising_client():
        async def _create(**_kwargs):
            raise RuntimeError("network down")

        return SimpleNamespace(responses=SimpleNamespace(create=_create))

    monkeypatch.setattr("src.handlers.call_helpers.knowledge_retrieval.get_yandex_vector_store_client", _raising_client)
    result = await retrieve_kb_answer("q", "vs-1", "m")

    assert result.answer is None  # a transient failure degrades to the spoken fallback, never crashes the turn


async def test_retrieve_skips_when_no_query_or_store():
    assert (await retrieve_kb_answer("   ", "vs-1", "m")).answer is None
    assert (await retrieve_kb_answer("q", "", "m")).answer is None
