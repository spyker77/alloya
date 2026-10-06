from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from src.enums.common import CurrencyEnum
from src.enums.telephony import CallDirectionEnum, CallStatusEnum, MessageKindEnum, SentimentEnum, SpeakerEnum
from src.models.call import Call
from src.models.message import Message
from src.services import call as call_service
from src.services.call import CallSearchTimeout, CallService


async def _add_message(db, call_id, content, offset=None, seq=0):
    db.add(
        Message(
            call_id=call_id,
            content=content,
            speaker=SpeakerEnum.ASSISTANT,
            sequence=seq,
            audio_offset_ms=offset,
        )
    )
    await db.commit()


async def _search(db, ws, q, **kw):
    return await CallService(db).list_calls_for_workspace(ws, search=q, **kw)


async def test_summary_match_returns_highlighted_snippet(db_session, test_user, create_call):
    call = await create_call(summary="Клиент запросил возврат предоплаты за отменённую запись.")
    calls, total = await _search(db_session, test_user.workspace_id, "возврат")
    assert total == 1
    assert calls[0].id == call.id
    assert calls[0].match.field == "summary"
    assert "<em>" in calls[0].match.snippet and "возврат" in calls[0].match.snippet.lower()


async def test_transcript_match_carries_audio_offset(db_session, test_user, create_call, create_message):
    call = await create_call(summary=None, outcome_summary=None)
    await _add_message(db_session, call.id, "Я хочу оформить возврат денег за заказ", offset=84210, seq=1)
    await create_message(
        call.id,
        kind=MessageKindEnum.INTERNAL,
        speaker=SpeakerEnum.SYSTEM,
        content="возврат возврат возврат секретныйкрокодил",
        sequence=0,
        audio_offset_ms=0,
    )
    await db_session.commit()
    calls, total = await _search(db_session, test_user.workspace_id, "возврат")
    assert total == 1
    assert calls[0].match.field == "transcript"
    assert calls[0].match.audio_offset_ms == 84210
    assert "<em>" in calls[0].match.snippet
    assert "секретныйкрокодил" not in calls[0].match.snippet
    hidden, total = await _search(db_session, test_user.workspace_id, "секретныйкрокодил")
    assert hidden == [] and total == 0


async def test_phone_match_has_no_snippet(db_session, test_user, create_call):
    call = await create_call(called_number="+79991234567", summary="нерелевантно")
    calls, _ = await _search(db_session, test_user.workspace_id, "+7999")
    matched = next(c for c in calls if c.id == call.id)
    assert matched.match.field == "phone"
    assert matched.match.snippet is None


@pytest.mark.parametrize("q", ["возврат & (", "'; DROP TABLE calls;--", ":*!|()<>", "a & b | c", '"unclosed', "& | !"])
async def test_tsquery_injection_is_safe(db_session, test_user, create_call, q):
    await create_call(summary="Клиент запросил возврат")
    _, total = await _search(db_session, test_user.workspace_id, q)
    assert isinstance(total, int) and total >= 0


async def test_workspace_isolation(db_session, test_user, create_call, create_test_user):
    other = await create_test_user()
    await create_call(owner=other, summary="секретный возврат клиента другого рабочего пространства")
    _, total = await _search(db_session, test_user.workspace_id, "возврат")
    assert total == 0


async def test_null_summary_and_no_messages_no_crash(db_session, test_user, create_call):
    await create_call(summary=None, outcome_summary=None)
    _, total = await _search(db_session, test_user.workspace_id, "возврат")
    assert total == 0


async def test_pagination_stable_on_rank_ties(db_session, test_user, create_call):
    for _ in range(5):
        await create_call(summary="Клиент запросил возврат")
    p1, _ = await _search(db_session, test_user.workspace_id, "возврат", page=1, page_size=2)
    p2, _ = await _search(db_session, test_user.workspace_id, "возврат", page=2, page_size=2)
    ids = [c.id for c in p1] + [c.id for c in p2]
    assert len(set(ids)) == len(ids)


async def test_outcome_summary_only_match_still_highlights(db_session, test_user, create_call):
    await create_call(summary="Обычная сводка без термина", outcome_summary="Клиент оформил возврат предоплаты")
    calls, total = await _search(db_session, test_user.workspace_id, "возврат")
    assert total == 1
    assert calls[0].match.field == "summary"
    assert "<em>" in calls[0].match.snippet


async def test_stopwords_only_query_returns_empty(db_session, test_user, create_call):
    await create_call(summary="Клиент запросил возврат")
    _, total = await _search(db_session, test_user.workspace_id, "и в на")
    assert total == 0


async def test_stemming_matches_inflected_form(db_session, test_user, create_call):
    await create_call(summary="Оформлены возвраты за прошлые заказы")
    _, total = await _search(db_session, test_user.workspace_id, "возврат")
    assert total == 1


async def test_empty_search_browses_with_no_match(db_session, test_user, create_call):
    await create_call(summary="что угодно")
    calls, total = await _search(db_session, test_user.workspace_id, "   ")
    assert total == 1
    assert calls[0].match is None


async def test_search_composes_with_sentiment_filter(db_session, test_user, create_call):
    await create_call(summary="возврат денег", sentiment=SentimentEnum.NEGATIVE)
    await create_call(summary="возврат денег", sentiment=SentimentEnum.POSITIVE)
    _, total = await _search(db_session, test_user.workspace_id, "возврат", sentiment=SentimentEnum.NEGATIVE)
    assert total == 1


async def test_summary_outranks_passing_transcript_mention(db_session, test_user, create_call):
    topical = await create_call(summary="Возврат предоплаты: клиент оформил возврат заказа")
    passing = await create_call(summary=None, outcome_summary=None)
    await _add_message(db_session, passing.id, "нет, возврат мне не нужен, всё устроило", seq=1)
    calls, _ = await _search(db_session, test_user.workspace_id, "возврат")
    assert calls[0].id == topical.id


async def test_yo_normalization_matches_summary(db_session, test_user, create_call):
    await create_call(summary="Клиент записан на приём к специалисту")
    calls, total = await _search(db_session, test_user.workspace_id, "прием")
    assert total == 1
    assert "<em>" in calls[0].match.snippet


async def test_yo_normalization_matches_transcript(db_session, test_user, create_call):
    call = await create_call(summary=None, outcome_summary=None)
    await _add_message(db_session, call.id, "Запишите меня на приём, пожалуйста", seq=1)
    _, total = await _search(db_session, test_user.workspace_id, "прием")
    assert total == 1


async def test_assistant_name_match(db_session, test_user, create_call):
    call = await create_call(assistant_config={"name": "Дмитрий из отдела продаж"}, summary="нерелевантная сводка")
    calls, _ = await _search(db_session, test_user.workspace_id, "Дмитрий")
    matched = next(c for c in calls if c.id == call.id)
    assert matched.match.field == "assistant"
    assert matched.match.snippet is None


async def test_content_match_outranks_assistant_field(db_session, test_user, create_call):
    await create_call(assistant_config={"name": "Возвратный отдел"}, summary="Клиент оформил возврат заказа")
    calls, total = await _search(db_session, test_user.workspace_id, "возврат")
    assert total == 1
    assert calls[0].match.field == "summary"


async def test_prefix_matches_half_typed_word(db_session, test_user, create_call):
    await create_call(summary="Клиент оформил возврат заказа")
    calls, total = await _search(db_session, test_user.workspace_id, "возвр")
    assert total == 1
    assert "<em>" in calls[0].match.snippet


async def test_prefix_applies_only_to_last_word(db_session, test_user, create_call):
    await create_call(summary="Клиент запросил возврат предоплаты")
    _, both = await _search(db_session, test_user.workspace_id, "возврат предопл")
    assert both == 1
    _, missing = await _search(db_session, test_user.workspace_id, "возврат отсутству")
    assert missing == 0


CORPUS_START = datetime(2026, 1, 1, tzinfo=UTC)
CORPUS_NOISE = 60
CORPUS_GROUPS = {
    "summary_and_transcript": 8,
    "summary_only": 12,
    "transcript_dense": 12,
    "transcript_thin": 12,
    "assistant_only": 8,
}
CORPUS_MATCHING = sum(CORPUS_GROUPS.values())
CORPUS_OTHER_WORKSPACE = 15


def _corpus_call(workspace_id, index, summary, assistant_name):
    return Call(
        direction=CallDirectionEnum.OUTGOING,
        called_number="+79001112233",
        outgoing_number="+79004445566",
        status=CallStatusEnum.COMPLETED,
        workspace_id=workspace_id,
        currency=CurrencyEnum.RUB,
        duration=60,
        assistant_config={"name": assistant_name},
        summary=summary,
        created_at=CORPUS_START + timedelta(minutes=index),
    )


async def _seed_corpus(db_session, test_user, create_test_user):
    other = await create_test_user()
    ws = test_user.workspace_id
    groups: dict[str, list] = {name: [] for name in CORPUS_GROUPS}
    transcripts: list[tuple[Call, list[tuple[str, int]]]] = []
    index = 0

    for _ in range(CORPUS_NOISE):
        call = _corpus_call(ws, index, "Клиент уточнял график работы магазина", "Ассистент продаж")
        transcripts.append((call, [("Подскажите, когда вы работаете в выходные", 1000)] * 3))
        index += 1

    for name, count in CORPUS_GROUPS.items():
        for _ in range(count):
            if name == "summary_and_transcript":
                call = _corpus_call(ws, index, "Клиент запросил возврат предоплаты", "Ассистент продаж")
                msgs = [("Оформите возврат, пожалуйста", 42000)]
            elif name == "summary_only":
                call = _corpus_call(ws, index, "Клиент запросил возврат предоплаты", "Ассистент продаж")
                msgs = [("Спасибо, всё понятно, до свидания", 1000)]
            elif name == "transcript_dense":
                call = _corpus_call(ws, index, "Клиент уточнял график работы магазина", "Ассистент продаж")
                msgs = [("возврат по заявке", 5000), ("возврат возврат возврат оформите заявку", 77000)]
            elif name == "transcript_thin":
                call = _corpus_call(ws, index, "Клиент уточнял график работы магазина", "Ассистент продаж")
                msgs = [(f"нужен возврат по пункту {n}", 1000 * (n + 1)) for n in range(5)]
            else:
                call = _corpus_call(ws, index, "Клиент уточнял график работы магазина", "Отдел возвратов")
                msgs = [("Спасибо, всё понятно, до свидания", 1000)]
            groups[name].append(call)
            transcripts.append((call, msgs))
            index += 1

    for _ in range(CORPUS_OTHER_WORKSPACE):
        call = _corpus_call(other.workspace_id, index, "Чужой возврат предоплаты", "Отдел возвратов")
        transcripts.append((call, [("возврат возврат возврат чужого клиента", 5000)]))
        index += 1

    db_session.add_all([call for call, _ in transcripts])
    await db_session.flush()
    for call, msgs in transcripts:
        for sequence, (content, offset) in enumerate(msgs):
            db_session.add(
                Message(
                    call_id=call.id,
                    content=content,
                    speaker=SpeakerEnum.CALLER,
                    sequence=sequence,
                    audio_offset_ms=offset,
                )
            )
    await db_session.commit()
    return {name: [call.id for call in calls] for name, calls in groups.items()}


async def _all_pages(db, ws, term, page_size):
    ids: list = []
    page = 1
    while True:
        calls, total = await _search(db, ws, term, page=page, page_size=page_size)
        if not calls:
            return ids, total
        ids.extend(call.id for call in calls)
        page += 1


async def _ordered_bands(db, ws):
    calls, total = await _search(db, ws, "возврат", page=1, page_size=CORPUS_MATCHING)
    ids = [c.id for c in calls]
    bands, cursor = {}, 0
    for name, size in CORPUS_GROUPS.items():
        bands[name] = ids[cursor : cursor + size]
        cursor += size
    return calls, total, bands


async def test_corpus_ranks_in_ladder_order(db_session, test_user, create_test_user):
    corpus = await _seed_corpus(db_session, test_user, create_test_user)
    _, total, bands = await _ordered_bands(db_session, test_user.workspace_id)
    assert total == CORPUS_MATCHING
    for name, band in bands.items():
        assert sorted(band, key=str) == sorted(corpus[name], key=str)


async def test_within_a_rank_tie_the_newest_call_leads(db_session, test_user, create_test_user):
    corpus = await _seed_corpus(db_session, test_user, create_test_user)
    _, _, bands = await _ordered_bands(db_session, test_user.workspace_id)
    assert bands["summary_only"] == list(reversed(corpus["summary_only"]))


async def test_transcript_rank_is_max_not_sum(db_session, test_user, create_test_user):
    corpus = await _seed_corpus(db_session, test_user, create_test_user)
    _, _, bands = await _ordered_bands(db_session, test_user.workspace_id)
    assert bands["transcript_dense"] == list(reversed(corpus["transcript_dense"]))
    assert bands["transcript_thin"] == list(reversed(corpus["transcript_thin"]))


async def test_best_message_is_the_densest_one(db_session, test_user, create_test_user):
    await _seed_corpus(db_session, test_user, create_test_user)
    calls, _, bands = await _ordered_bands(db_session, test_user.workspace_id)
    dense = {c.id: c for c in calls if c.id in set(bands["transcript_dense"])}
    assert {c.match.audio_offset_ms for c in dense.values()} == {77000}
    assert {c.match.field for c in dense.values()} == {"transcript"}
    thin = {c.id: c for c in calls if c.id in set(bands["transcript_thin"])}
    assert {c.match.audio_offset_ms for c in thin.values()} == {1000}


async def test_total_counts_calls_not_matching_messages(db_session, test_user, create_test_user):
    await _seed_corpus(db_session, test_user, create_test_user)
    _, total = await _search(db_session, test_user.workspace_id, "возврат", page=1, page_size=10)
    assert total == CORPUS_MATCHING


async def test_pages_partition_the_result_set(db_session, test_user, create_test_user):
    await _seed_corpus(db_session, test_user, create_test_user)
    ids, _ = await _all_pages(db_session, test_user.workspace_id, "возврат", 7)
    assert len(set(ids)) == CORPUS_MATCHING
    whole, _ = await _search(db_session, test_user.workspace_id, "возврат", page=1, page_size=CORPUS_MATCHING)
    assert ids == [c.id for c in whole]


async def test_page_past_the_end_still_reports_the_total(db_session, test_user, create_test_user):
    await _seed_corpus(db_session, test_user, create_test_user)
    calls, total = await _search(db_session, test_user.workspace_id, "возврат", page=40, page_size=10)
    assert calls == []
    assert total == CORPUS_MATCHING


async def test_other_workspace_never_leaks_at_volume(db_session, test_user, create_test_user):
    corpus = await _seed_corpus(db_session, test_user, create_test_user)
    ids, total = await _all_pages(db_session, test_user.workspace_id, "возврат", 7)
    assert total == CORPUS_MATCHING
    mine = {call_id for name in CORPUS_GROUPS for call_id in corpus[name]}
    assert set(ids) == mine


PLAN_COUNTS = text(
    "SELECT coalesce(sum(generic_plans), 0) AS generic, coalesce(sum(custom_plans), 0) AS custom "
    "FROM pg_prepared_statements WHERE statement LIKE '%ts_headline%' AND cardinality(parameter_types) > 0"
)
PLAN_CACHE_FLIP_AFTER = 6


@pytest.mark.cold_database
async def test_repeated_search_never_flips_to_a_generic_plan(db_session, test_user, create_test_user):
    await _seed_corpus(db_session, test_user, create_test_user)
    for _ in range(PLAN_CACHE_FLIP_AFTER + 2):
        await _search(db_session, test_user.workspace_id, "возврат")

    plans = (await db_session.execute(PLAN_COUNTS)).one()
    assert plans.custom == PLAN_CACHE_FLIP_AFTER + 2
    assert plans.generic == 0


@pytest.mark.cold_database
async def test_search_past_its_deadline_raises_clean_and_leaves_the_session_usable(
    db_session, test_user, monkeypatch, create_test_user
):
    await _seed_corpus(db_session, test_user, create_test_user)
    monkeypatch.setattr(call_service, "CALL_SEARCH_TIMEOUT_SECONDS", 0.001)
    with pytest.raises(CallSearchTimeout):
        await _search(db_session, test_user.workspace_id, "возврат")

    monkeypatch.setattr(call_service, "CALL_SEARCH_TIMEOUT_SECONDS", 30)
    _, total = await _search(db_session, test_user.workspace_id, "возврат")
    assert total == CORPUS_MATCHING
