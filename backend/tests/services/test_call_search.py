import pytest

from src.enums.telephony import SentimentEnum, SpeakerEnum
from src.models.message import Message
from src.services.call import CallService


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


async def test_transcript_match_carries_audio_offset(db_session, test_user, create_call):
    call = await create_call(summary=None, outcome_summary=None)
    await _add_message(db_session, call.id, "Я хочу оформить возврат денег за заказ", offset=84210, seq=1)
    calls, total = await _search(db_session, test_user.workspace_id, "возврат")
    assert total == 1
    assert calls[0].match.field == "transcript"
    assert calls[0].match.audio_offset_ms == 84210  # jump-to-moment
    assert "<em>" in calls[0].match.snippet


async def test_phone_match_has_no_snippet(db_session, test_user, create_call):
    call = await create_call(called_number="+79991234567", summary="нерелевантно")
    calls, _ = await _search(db_session, test_user.workspace_id, "+7999")
    matched = next(c for c in calls if c.id == call.id)
    assert matched.match.field == "phone"
    assert matched.match.snippet is None  # the row already shows the number


@pytest.mark.parametrize("q", ["возврат & (", "'; DROP TABLE calls;--", ":*!|()<>", "a & b | c", '"unclosed', "& | !"])
async def test_tsquery_injection_is_safe(db_session, test_user, create_call, q):
    await create_call(summary="Клиент запросил возврат")
    _, total = await _search(db_session, test_user.workspace_id, q)  # must not raise
    assert isinstance(total, int) and total >= 0


async def test_workspace_isolation(db_session, test_user, create_call, create_test_user):
    other = await create_test_user()
    await create_call(owner=other, summary="секретный возврат клиента другого рабочего пространства")
    _, total = await _search(db_session, test_user.workspace_id, "возврат")
    assert total == 0


async def test_null_summary_and_no_messages_no_crash(db_session, test_user, create_call):
    await create_call(summary=None, outcome_summary=None)  # call mid-pipeline, nothing indexed yet
    _, total = await _search(db_session, test_user.workspace_id, "возврат")
    assert total == 0


async def test_pagination_stable_on_rank_ties(db_session, test_user, create_call):
    for _ in range(5):
        await create_call(summary="Клиент запросил возврат")  # identical text → identical rank
    p1, _ = await _search(db_session, test_user.workspace_id, "возврат", page=1, page_size=2)
    p2, _ = await _search(db_session, test_user.workspace_id, "возврат", page=2, page_size=2)
    ids = [c.id for c in p1] + [c.id for c in p2]
    assert len(set(ids)) == len(ids)  # no row appears on two pages


async def test_outcome_summary_only_match_still_highlights(db_session, test_user, create_call):
    await create_call(summary="Обычная сводка без термина", outcome_summary="Клиент оформил возврат предоплаты")
    calls, total = await _search(db_session, test_user.workspace_id, "возврат")
    assert total == 1
    assert calls[0].match.field == "summary"
    assert "<em>" in calls[0].match.snippet


async def test_stopwords_only_query_returns_empty(db_session, test_user, create_call):
    await create_call(summary="Клиент запросил возврат")
    _, total = await _search(db_session, test_user.workspace_id, "и в на")  # stems to an empty tsquery
    assert total == 0


async def test_stemming_matches_inflected_form(db_session, test_user, create_call):
    await create_call(summary="Оформлены возвраты за прошлые заказы")  # plural "возвраты"
    _, total = await _search(db_session, test_user.workspace_id, "возврат")  # nominative
    assert total == 1


async def test_empty_search_browses_with_no_match(db_session, test_user, create_call):
    await create_call(summary="что угодно")
    calls, total = await _search(db_session, test_user.workspace_id, "   ")
    assert total == 1
    assert calls[0].match is None  # browse mode, no search annotation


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
    assert calls[0].id == topical.id  # summary hit ranks above a passing transcript mention


async def test_yo_normalization_matches_summary(db_session, test_user, create_call):
    await create_call(summary="Клиент записан на приём к специалисту")  # spelled with ё
    calls, total = await _search(db_session, test_user.workspace_id, "прием")  # typed without ё
    assert total == 1
    assert "<em>" in calls[0].match.snippet  # highlight survives the ё→е fold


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
    assert matched.match.snippet is None  # the assistant column already shows the name


async def test_content_match_outranks_assistant_field(db_session, test_user, create_call):
    await create_call(assistant_config={"name": "Возвратный отдел"}, summary="Клиент оформил возврат заказа")
    calls, total = await _search(db_session, test_user.workspace_id, "возврат")
    assert total == 1
    assert calls[0].match.field == "summary"  # content hit preferred over the assistant-name hit


async def test_prefix_matches_half_typed_word(db_session, test_user, create_call):
    await create_call(summary="Клиент оформил возврат заказа")
    calls, total = await _search(db_session, test_user.workspace_id, "возвр")  # still typing
    assert total == 1
    assert "<em>" in calls[0].match.snippet  # prefix hit is highlighted


async def test_prefix_applies_only_to_last_word(db_session, test_user, create_call):
    await create_call(summary="Клиент запросил возврат предоплаты")
    _, both = await _search(db_session, test_user.workspace_id, "возврат предопл")  # last word half-typed
    assert both == 1
    _, missing = await _search(db_session, test_user.workspace_id, "возврат отсутству")  # 2nd word absent
    assert missing == 0  # complete earlier words must still all be present (AND, not OR)
