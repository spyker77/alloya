import asyncio
from unittest.mock import MagicMock

import httpx2
import pytest
from openai import AsyncOpenAI, BadRequestError

from src.config import CONFIG
from src.services.knowledge_backends import (
    SEARCH_SNIPPET_BUDGET,
    FakeKnowledgeBackend,
    KbAnswerProgress,
    VectorStoreBackend,
    clean_spoken_kb_answer,
    get_knowledge_backend,
    pack_whole_hits,
    strip_spoken_markdown,
)
from tests.services._knowledge_contract import CONTRACT


async def test_upload_file_returns_yandex_file_id(mock_vs_client):
    mock_vs_client.files.create.return_value = MagicMock(id="file-abc")

    file_id = await VectorStoreBackend().upload_file("doc.txt", b"hello", "text/plain")

    assert file_id == "file-abc"
    mock_vs_client.files.create.assert_awaited_once()


async def test_create_store_returns_id(mock_vs_client):
    mock_vs_client.vector_stores.create.return_value = MagicMock(id="vs-new")

    store_id = await VectorStoreBackend().create_store("assistant_xyz")

    assert store_id == "vs-new"
    mock_vs_client.vector_stores.create.assert_awaited_once_with(name="assistant_xyz")


async def test_attach_success(mock_vs_client):
    mock_vs_client.vector_stores.files.create_and_poll.return_value = MagicMock(status="completed")

    await VectorStoreBackend().attach("vs-1", "file-1")

    mock_vs_client.vector_stores.files.create_and_poll.assert_awaited_once_with(
        vector_store_id="vs-1",
        file_id="file-1",
    )


async def test_attach_treats_already_indexed_as_success(mock_vs_client):
    yandex_said = (
        "Error code: 400 - {'traceId': '8565faa6340aa49b8992fc8a61ed68d2', "
        "'path': '/v1/vector_stores/fvtopsh2ljlb3hogr7rc/files', 'error': 'Bad Request', "
        "'message': 'Files with ids [fvt44ks279ojifmvunq3] are already indexed or being indexed', "
        "'timestamp': '2026-08-11T17:30:00.351+00:00', 'status': 400}"
    )
    response = httpx2.Response(400, request=httpx2.Request("POST", "https://example.test/files"))
    mock_vs_client.vector_stores.files.create_and_poll.side_effect = BadRequestError(
        yandex_said,
        response=response,
        body=None,
    )

    await VectorStoreBackend().attach("vs-1", "file-1")


async def test_attach_still_raises_on_any_other_bad_request(mock_vs_client):
    response = httpx2.Response(400, request=httpx2.Request("POST", "https://example.test/files"))
    mock_vs_client.vector_stores.files.create_and_poll.side_effect = BadRequestError(
        "Error code: 400 - vector store not found",
        response=response,
        body=None,
    )

    with pytest.raises(BadRequestError):
        await VectorStoreBackend().attach("vs-1", "file-1")


async def test_attach_raises_when_status_not_completed(mock_vs_client):
    mock_vs_client.vector_stores.files.create_and_poll.return_value = MagicMock(status="failed")

    with pytest.raises(ValueError, match="did not complete"):
        await VectorStoreBackend().attach("vs-1", "file-1")


async def test_attach_caps_with_timeout(db_session, mock_vs_client, monkeypatch):
    monkeypatch.setattr("src.services.knowledge_backends.VS_INDEX_TIMEOUT_SECONDS", 0.05)

    async def hang(**_kw):
        await asyncio.sleep(10)

    mock_vs_client.vector_stores.files.create_and_poll.side_effect = hang

    with pytest.raises(ValueError, match="timed out"):
        await VectorStoreBackend().attach("vs-1", "file-1")


async def test_detach_reports_failure_rather_than_swallowing_it(mock_vs_client):
    mock_vs_client.vector_stores.files.delete.side_effect = RuntimeError("yandex hiccup")

    with pytest.raises(RuntimeError):
        await VectorStoreBackend().detach("vs-1", "file-1")


async def test_delete_file_propagates_provider_failure(mock_vs_client):
    mock_vs_client.files.delete.side_effect = RuntimeError("yandex down")

    with pytest.raises(RuntimeError, match="yandex down"):
        await VectorStoreBackend().delete_file("file-1")


def _vs_file(file_id: str) -> dict:
    return {
        "id": file_id,
        "object": "vector_store.file",
        "created_at": 0,
        "vector_store_id": "vs-1",
        "status": "completed",
        "usage_bytes": 1,
    }


async def test_attached_file_ids_paginates(db_session, monkeypatch):
    def handler(request: httpx2.Request) -> httpx2.Response:
        after = request.url.params.get("after")
        if after is None:
            body = {"object": "list", "data": [_vs_file("f1"), _vs_file("f2")], "has_more": True}
        else:
            assert after == "f2"
            body = {"object": "list", "data": [_vs_file("f3")], "has_more": False}
        return httpx2.Response(200, json=body)

    client = AsyncOpenAI(
        api_key="test",
        base_url="https://stub.invalid/v1",
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
    )
    monkeypatch.setattr("src.services.knowledge_backends.get_yandex_vector_store_client", lambda: client)

    result = await VectorStoreBackend().attached_file_ids("vs-1")

    assert result == {"f1", "f2", "f3"}


async def test_fake_upload_and_create_store_round_trip():
    backend = FakeKnowledgeBackend()
    f1 = await backend.upload_file("a.txt", b"hello earth", "text/plain")
    f2 = await backend.upload_file("b.txt", b"hello mars", "text/plain")
    vs1 = await backend.create_store("assistant_1")
    vs2 = await backend.create_store("assistant_2")

    await backend.attach(vs1, f1)
    await backend.attach(vs2, f2)

    await backend.attach(vs2, f1)

    attached_vs1 = await backend.attached_file_ids(vs1)
    attached_vs2 = await backend.attached_file_ids(vs2)
    assert attached_vs1 == {f1}
    assert attached_vs2 == {f1, f2}


async def test_fake_detach_removes_only_from_target_store():
    backend = FakeKnowledgeBackend()
    f = await backend.upload_file("shared.txt", b"content", "text/plain")
    vs1 = await backend.create_store("a1")
    vs2 = await backend.create_store("a2")
    await backend.attach(vs1, f)
    await backend.attach(vs2, f)

    await backend.detach(vs1, f)

    assert await backend.attached_file_ids(vs1) == set()
    assert await backend.attached_file_ids(vs2) == {f}


async def test_fake_delete_file_leaves_attachments_exactly_as_the_real_service_does():
    backend = FakeKnowledgeBackend()
    f = await backend.upload_file("shared.txt", b"content", "text/plain")
    vs1 = await backend.create_store("a1")
    vs2 = await backend.create_store("a2")
    await backend.attach(vs1, f)
    await backend.attach(vs2, f)

    await backend.delete_file(f)

    assert await backend.attached_file_ids(vs1) == {f}
    assert await backend.attached_file_ids(vs2) == {f}


@pytest.mark.parametrize("check", CONTRACT, ids=lambda c: c.__name__)
async def test_the_fake_honours_the_backend_contract(db_session, check):
    await check(FakeKnowledgeBackend())


async def test_fake_delete_store_removes_attachments():
    backend = FakeKnowledgeBackend()
    f = await backend.upload_file("a.txt", b"hi", "text/plain")
    vs = await backend.create_store("a1")
    await backend.attach(vs, f)

    await backend.delete_store(vs)

    assert await backend.attached_file_ids(vs) == set()


async def test_get_knowledge_backend_returns_fake_under_test_config(db_session):
    backend = get_knowledge_backend()
    assert isinstance(backend, FakeKnowledgeBackend)


async def test_search_keeps_the_top_hit_whole_when_it_alone_fills_the_budget():
    fact = "Росток — 9 900 ₽ в месяц"
    chunk = ("а" * SEARCH_SNIPPET_BUDGET) + fact

    assert fact in pack_whole_hits([chunk])


async def test_search_stops_at_the_budget_instead_of_cutting_a_later_hit():
    first = "б" * (SEARCH_SNIPPET_BUDGET - 10)
    second = "в" * 100

    packed = pack_whole_hits([first, second])

    assert packed == first


async def test_the_fake_search_only_returns_files_attached_to_that_store():
    backend = FakeKnowledgeBackend()
    priced = await backend.upload_file("p.md", "тариф Росток 9 900 ₽".encode(), "text/markdown")
    other = await backend.upload_file("o.md", "часы работы с 9 до 18".encode(), "text/markdown")
    mine = await backend.create_store("mine")
    theirs = await backend.create_store("theirs")
    await backend.attach(mine, priced)
    await backend.attach(theirs, other)

    assert "9 900" in await backend.search(mine, "сколько стоит тариф")
    assert await backend.search(theirs, "сколько стоит тариф") == ""


async def test_answer_never_returns_a_denial_as_though_it_were_an_answer():
    backend = FakeKnowledgeBackend()
    store = await backend.create_store("denial-store")
    file_id = await backend.upload_file(
        "kb.md",
        "В базе данных нет информации о том, сколько мастеров работает.".encode(),
        "text/markdown",
    )
    await backend.attach(store, file_id)

    answer = await backend.answer(
        store,
        "сколько мастеров работает",
        "",
        "yandex-realtime",
        "Ты ассистент.",
        KbAnswerProgress(),
    )

    assert answer.text is None


async def test_answer_returns_real_content_unchanged():
    backend = FakeKnowledgeBackend()
    store = await backend.create_store("real-store")
    file_id = await backend.upload_file("kb.md", "Женская стрижка стоит 1500 рублей.".encode(), "text/markdown")
    await backend.attach(store, file_id)

    answer = await backend.answer(
        store,
        "стрижка стоит сколько",
        "",
        "yandex-realtime",
        "Ты ассистент.",
        KbAnswerProgress(),
    )

    assert answer.text is not None
    assert "1500" in answer.text


PRICE_LIST = (
    "# Прайс-лист салона\n\n"
    "## Услуги и цены\n"
    "Женская стрижка — 1500 рублей. Мужская стрижка — 1200 рублей.\n"
    "Окрашивание в один тон — 4000 рублей, длительность 90 минут.\n"
)


async def test_the_fake_answer_is_spoken_clean_and_continues_its_own_first_sentence():
    backend = FakeKnowledgeBackend()
    store = await backend.create_store("markdown-store")
    file_id = await backend.upload_file("price.md", PRICE_LIST.encode(), "text/markdown")
    await backend.attach(store, file_id)
    progress = KbAnswerProgress()

    answer = await backend.answer(
        store,
        "сколько стоит окрашивание",
        "",
        "yandex-realtime",
        "Ты ассистент.",
        progress,
    )

    assert answer.text == clean_spoken_kb_answer(progress.text)
    assert answer.text.startswith(clean_spoken_kb_answer(progress.first_sentence.result()))
    assert "4000" in answer.text


def test_the_founders_markdown_tariff_answer_is_spoken_clean():
    live = (
        "У нас три тарифа: * **«Росток»** — для малого бизнеса, 9 900 рублей в месяц. * **«Дерево»** — 29 900 рублей."
    )

    assert strip_spoken_markdown(live) == (
        "У нас три тарифа: «Росток» — для малого бизнеса, 9 900 рублей в месяц. «Дерево» — 29 900 рублей."
    )


def test_bullet_lists_and_headers_flatten_into_speech():
    text = "Тарифы:\n- «Росток» — 9 900 ₽\n- «Дерево» — 29 900 ₽\n# Итог\nЗвоните!"

    cleaned = strip_spoken_markdown(text)

    assert "\n" not in cleaned
    assert "*" not in cleaned
    assert "#" not in cleaned
    assert "«Росток» — 9 900 ₽" in cleaned


def test_plain_speech_survives_the_markdown_strip():
    text = "Стрижка стоит 2 500 рублей — приходите к 14:00, адрес: Тверская, 12."

    assert strip_spoken_markdown(text) == text


def test_spoken_autolinks_keep_the_exact_address_without_angle_brackets():
    assert strip_spoken_markdown("Адрес: <https://alloya.ru/mcp>.") == "Адрес: https://alloya.ru/mcp."
    assert strip_spoken_markdown("<https://example.test/a?q=x&mode=1#docs>") == "https://example.test/a?q=x&mode=1#docs"
    assert strip_spoken_markdown("x < 3 и y > 2") == "x < 3 и y > 2"


@pytest.mark.parametrize(
    "text",
    [
        '```\n{"role":"assistant","message":"Ответ","arguments":{}}\n```',
        "<tool_result>скрытый результат</tool_result>",
    ],
)
def test_off_band_answers_fail_closed_on_protocol_machinery(text):
    assert clean_spoken_kb_answer(text) == ""


@pytest.mark.parametrize(
    "rendering",
    [
        "(пустая строка)",
        "Пустая строка.",
        "«пусто»",
        '""',
        "—",
        "Ничего не найдено.",
        "null",
        "",
        "   ",
        "[пустой ответ]",
        "\n\u200b",
        "\u200b\u200c\u200d\u2060\ufeff",
        "\u2066\u2069",
        "\u0301\ufe0f",
        "…",
        "🙂",
        "\u200b(пу\u200bстая строка)\ufeff",
    ],
)
def test_a_rendering_of_nothing_found_is_not_an_answer(rendering):
    assert clean_spoken_kb_answer(rendering) == ""


@pytest.mark.parametrize(
    "answer",
    [
        "Пусто бывает по понедельникам — в остальные дни запись открыта с девяти.",
        "Ничего не найдено по этому адресу, но филиал на Ленина работает до восьми.",
        "Женская стрижка — восемьсот рублей.",
        "0",
        "15:30",
        "Приём ведёт И\u0306ван.",
    ],
)
def test_a_real_answer_that_merely_mentions_emptiness_is_kept(answer):
    assert clean_spoken_kb_answer(answer) == answer


def test_invisible_formatting_does_not_change_a_real_answer():
    assert clean_spoken_kb_answer("\ufeffПриём стоит 2\u2060300 ₽.\u200b") == "Приём стоит 2300 ₽."
    assert clean_spoken_kb_answer("2\u202f300 ₽") == "2 300 ₽"


def test_invisible_formatting_cannot_disguise_protocol_machinery():
    assert clean_spoken_kb_answer("<tool_\u200bresult>скрытый результат</tool_result>") == ""


@pytest.mark.parametrize(
    "deltas, expected",
    [
        (["\n", "\u200b"], None),
        (["\u2066", "…", "\u2069"], None),
        (["0"], "0"),
        (["Приём стоит ", "2\u2060300 ₽.\u200b"], "Приём стоит 2300 ₽."),
    ],
)
async def test_answer_validation_preserves_usage_and_search_contract(kb_answer_server, deltas, expected):
    requests, closed = kb_answer_server(deltas, "response.completed", False)

    answer = await VectorStoreBackend().answer(
        "vs-1",
        "Сколько стоит приём?",
        "",
        CONFIG.REALTIME_MODEL,
        "Правила",
        KbAnswerProgress(),
    )

    assert answer.text == expected
    assert (answer.input_tokens, answer.output_tokens) == (41, 7)
    assert len(requests) == 1
    assert requests[0]["tool_choice"] == {"type": "file_search"}
    assert requests[0]["tools"][0]["vector_store_ids"] == ["vs-1"]
    assert closed == [True]


async def test_the_managed_answer_turns_reasoning_off(kb_answer_server):
    requests, _closed = kb_answer_server(["Приём стоит 2300 рублей."], "response.completed", False)

    await VectorStoreBackend().answer(
        "vs-1",
        "Сколько стоит приём?",
        "",
        CONFIG.REALTIME_MODEL,
        "Правила",
        KbAnswerProgress(),
    )

    assert requests[0]["reasoning"] == {"effort": "none"}


@pytest.mark.parametrize("terminal", ["response.completed", "response.incomplete", "response.failed", None])
async def test_only_a_completed_managed_answer_can_reach_synthesis(kb_answer_server, terminal):
    requests, closed = kb_answer_server(["Приём стоит 2300 рублей"], terminal, False)

    answer = await VectorStoreBackend().answer(
        "vs-1",
        "Сколько стоит?",
        "",
        CONFIG.REALTIME_MODEL,
        "Правила",
        KbAnswerProgress(),
    )

    assert answer.text == ("Приём стоит 2300 рублей" if terminal == "response.completed" else None)
    assert (answer.input_tokens, answer.output_tokens) == ((41, 7) if terminal else (0, 0))
    assert len(requests) == 1
    assert closed == [True]


@pytest.mark.parametrize("terminal", ["response.completed", None])
async def test_managed_answer_closes_its_stream_at_completion_or_deadline(kb_answer_server, monkeypatch, terminal):
    requests, closed = kb_answer_server(["Цена — 2300 рублей"], terminal, True)
    monkeypatch.setattr("src.services.knowledge_backends.KB_ANSWER_DEADLINE", 1.0)

    answer = await VectorStoreBackend().answer(
        "vs-1",
        "Сколько стоит?",
        "",
        CONFIG.REALTIME_MODEL,
        "Правила",
        KbAnswerProgress(),
    )

    assert answer.text == ("Цена — 2300 рублей" if terminal else None)
    assert (answer.input_tokens, answer.output_tokens) == ((41, 7) if terminal else (0, 0))
    assert len(requests) == 1
    assert closed == [True]


async def test_answer_progress_resolves_the_first_sentence_across_deltas_and_only_once():
    progress = KbAnswerProgress()

    progress.note_delta("Балаяж стоит шесть")
    assert not progress.first_sentence.done()
    progress.note_delta(" тысяч рублей.")
    assert not progress.first_sentence.done()
    progress.note_delta(" Занимает три часа.")

    assert progress.first_sentence.result() == "Балаяж стоит шесть тысяч рублей."
    assert progress.first_delta_at is not None
    progress.finish()
    assert progress.first_sentence.result() == "Балаяж стоит шесть тысяч рублей."


async def test_answer_progress_without_a_sentence_boundary_finishes_as_none():
    progress = KbAnswerProgress()

    progress.note_delta("Стоимость 1500 рублей")
    progress.finish()

    assert progress.first_sentence.result() is None


async def test_a_single_sentence_answer_has_no_first_part_when_the_stream_ends():
    progress = KbAnswerProgress()

    progress.note_delta("Балаяж стоит шесть тысяч рублей.")
    assert not progress.first_sentence.done()
    progress.finish()

    assert progress.first_sentence.result() is None


async def test_a_decimal_point_does_not_end_the_first_sentence():
    progress = KbAnswerProgress()

    progress.note_delta("Версия 2.5 выходит в мае. Дальше")

    assert progress.first_sentence.result() == "Версия 2.5 выходит в мае."
