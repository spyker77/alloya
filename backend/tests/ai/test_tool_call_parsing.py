import inspect
import logging
from pathlib import Path

import orjson
import pytest

from src.ai import tool_call_parsing
from src.ai.tool_call_parsing import (
    RealtimeLeakGuard,
    contains_inline_tool_call,
    contains_realtime_tool_leak,
    contains_tool_result_tag,
    extract_inline_tool_calls,
    extract_realtime_tool_leak,
    heal_excision_seam,
    is_unoffered_tool_error,
    strip_code_fences,
    strip_narrated_control_tags,
    strip_spoken_json_blobs,
    strip_tool_result_tags,
    visible_prefix_len,
)
from src.handlers.call_helpers.compensation import CompensationEnum

_NAMES = frozenset({"transfer_to_assistant", "end_call", "transfer_to_human"})


def test_no_marker_returns_text_unchanged():
    text = "Здравствуйте! Чем помочь?"
    assert extract_inline_tool_calls(text) == (text, [])
    assert not contains_inline_tool_call(text)


def test_parses_preamble_and_single_call():
    text = 'Секунду, соединю вас.\n\n[TOOL_CALL_START]transfer_to_assistant\n{"target":"Эмма из продаж"}'
    visible, calls = extract_inline_tool_calls(text)

    assert visible == "Секунду, соединю вас."
    assert len(calls) == 1
    assert calls[0].name == "transfer_to_assistant"
    assert orjson.loads(calls[0].arguments) == {"target": "Эмма из продаж"}
    assert calls[0].call_id  # synthesized, non-empty


def test_no_arg_tool_yields_empty_object():
    text = "Всего доброго!\n\n[TOOL_CALL_START]end_call"
    visible, calls = extract_inline_tool_calls(text)
    assert visible == "Всего доброго!"
    assert calls[0].name == "end_call"
    assert calls[0].arguments == "{}"


def test_end_marker_is_stripped():
    text = '[TOOL_CALL_START]schedule_callback\n{"datetime":"завтра"}[TOOL_CALL_END]'
    _, calls = extract_inline_tool_calls(text)
    assert calls[0].name == "schedule_callback"
    assert orjson.loads(calls[0].arguments) == {"datetime": "завтра"}


def test_multiple_calls():
    text = '[TOOL_CALL_START]a\n{"x":1}[TOOL_CALL_START]b\n{"y":2}'
    _, calls = extract_inline_tool_calls(text)
    assert [c.name for c in calls] == ["a", "b"]


def test_malformed_json_falls_back_to_empty():
    text = "[TOOL_CALL_START]transfer_to_assistant\n{not json"
    _, calls = extract_inline_tool_calls(text)
    assert calls[0].name == "transfer_to_assistant"
    assert calls[0].arguments == "{}"


def test_visible_prefix_truncates_at_complete_marker():
    text = "видимый текст [TOOL_CALL_START]end_call"
    assert visible_prefix_len(text) == len("видимый текст ")


def test_visible_prefix_holds_back_partial_marker():
    assert visible_prefix_len("привет [TOOL_CALL_ST") == len("привет ")
    assert visible_prefix_len("привет [") == len("привет ")


def test_visible_prefix_passes_through_clean_text():
    text = "обычный ответ без вызова"
    assert visible_prefix_len(text) == len(text)


def test_visible_prefix_holds_back_lone_bracket_or_brace():
    assert visible_prefix_len("цена [важно] высокая") == len("цена ")
    assert visible_prefix_len('итог {"x":1} конец') == len("итог ")


def test_realtime_leak_bare_query_infers_file_search():
    names = _NAMES | {"file_search"}
    text = '{"query":"сервис аллоя возможности"}'
    visible, call = extract_realtime_tool_leak(text, names)
    assert call is not None
    assert call.name == "file_search"
    assert orjson.loads(call.arguments) == {"query": "сервис аллоя возможности"}
    assert visible == ""
    assert extract_realtime_tool_leak(text, _NAMES)[1] is None  # not recovered when file_search not offered


def test_realtime_leak_bare_query_needs_exactly_one_string_arg():
    names = _NAMES | {"file_search"}
    assert extract_realtime_tool_leak('{"query":"x","k":1}', names)[1] is None  # extra keys → not the signature
    assert extract_realtime_tool_leak('{"query":42}', names)[1] is None  # non-string query


def test_realtime_leak_narrated_query_tag_under_invented_name():
    names = _NAMES | {"file_search"}  # KB attached → a query= tag under any invented name is a narrated search
    text = 'минутку <tool_search query="информация о возможностях сервиса аллоя">'
    visible, call = extract_realtime_tool_leak(text, names)
    assert call is not None and call.name == "file_search"
    assert visible == "минутку"
    assert contains_realtime_tool_leak(text, names)  # → the audio gate fires on this too


def test_narrated_query_tag_not_recovered_without_file_search():
    text = 'добавьте поле <input query="телефон"> на страницу'
    assert extract_realtime_tool_leak(text, _NAMES)[1] is None
    assert not contains_realtime_tool_leak(text, _NAMES)


def test_narrated_query_tag_ignores_natural_angle_brackets():
    names = _NAMES | {"file_search"}  # even with search offered, non-tag angle brackets are natural speech
    assert extract_realtime_tool_leak("Цена меньше <5 000 рублей за штуку", names)[1] is None
    assert extract_realtime_tool_leak("<b>обычный ответ</b>", names)[1] is None
    assert not contains_realtime_tool_leak("Цена меньше <5 000 рублей за штуку", names)


def test_strip_narrated_control_tags_removes_end_call_and_transfer():
    assert (
        strip_narrated_control_tags("Спасибо за обращение, всего доброго! <end_call></end_call>")
        == "Спасибо за обращение, всего доброго!"
    )
    assert strip_narrated_control_tags("Соединяю вас <transfer_to_human>") == "Соединяю вас"


def test_excising_a_tag_between_two_sentences_keeps_them_apart():
    names = _NAMES | {"file_search"}
    text = 'Она решает задачи без печати текста.<file_search query="цены">Что ещё рассказать про платформу?'
    visible, call = extract_realtime_tool_leak(text, names)
    assert call is not None and call.name == "file_search"
    assert visible == "Она решает задачи без печати текста. Что ещё рассказать про платформу?"


def test_excising_a_control_tag_between_two_sentences_keeps_them_apart():
    assert strip_narrated_control_tags("Рада была помочь!<end_call>До свидания!") == "Рада была помочь! До свидания!"


def test_excision_does_not_open_a_gap_before_punctuation():
    assert strip_narrated_control_tags("Соединяю вас <transfer_to_human>, одну секунду.") == (
        "Соединяю вас, одну секунду."
    )


def test_excising_a_tool_result_block_between_two_sentences_keeps_them_apart():
    text = 'Заказ найден.<tool_result>{"status":"ok"}</tool_result>Что-нибудь ещё?'
    assert strip_tool_result_tags(text) == "Заказ найден. Что-нибудь ещё?"


def test_excising_a_code_fence_between_two_sentences_keeps_them_apart():
    text = "Готово.```json\n{}\n```Что-нибудь ещё?"
    assert strip_code_fences(text) == "Готово. Что-нибудь ещё?"


def test_strip_narrated_control_tags_preserves_speech_and_non_control_tags():
    assert strip_narrated_control_tags("Цена меньше <5 000 рублей") == "Цена меньше <5 000 рублей"  # not a tag
    assert strip_narrated_control_tags("Обычный ответ без меток.") == "Обычный ответ без меток."
    assert strip_narrated_control_tags("<file_search> открыт") == "<file_search> открыт"


def test_realtime_leak_recovers_call_behind_fabricated_result():
    text = (
        "Я поняла. Переключу вас на специалиста по продажам.\n\n"
        '<tool_result>\n{"status":"success"}\ntransfer_to_assistant\n{"target":"QA Продажи (команда)"}'
    )
    visible, call = extract_realtime_tool_leak(text, _NAMES)
    assert call is not None
    assert call.name == "transfer_to_assistant"
    assert orjson.loads(call.arguments) == {"target": "QA Продажи (команда)"}
    assert "tool_result" not in visible and "status" not in visible
    assert visible == "Я поняла. Переключу вас на специалиста по продажам."


def test_realtime_leak_fabricated_result_without_call_is_unrecoverable():
    text = 'Переключу вас на специалиста по продажам.\n\n<tool_result>\n{"status":"success"}\n</tool_result>'
    _, call = extract_realtime_tool_leak(text, _NAMES)
    assert call is None


def test_contains_tool_result_tag():
    assert contains_tool_result_tag('foo <tool_result>{"status":"success"}</tool_result>')
    assert contains_tool_result_tag("foo </TOOL_RESULT>")  # case-insensitive
    assert not contains_tool_result_tag("обычный ответ без меток")


def test_strip_tool_result_tags_removes_whole_block():
    text = 'Переключу вас на продажи.\n\n<tool_result>\n{"status":"success"}\n</tool_result>'
    assert strip_tool_result_tags(text) == "Переключу вас на продажи."


def test_strip_tool_result_tags_drops_unbalanced_leftover_tag():
    assert strip_tool_result_tags("Готово <tool_result>") == "Готово"


def test_strip_tool_result_tags_noop_without_tag():
    text = "Обычный ответ без меток."
    assert strip_tool_result_tags(text) == text


def test_leak_guard_suppresses_on_fabricated_tool_result_tag():
    guard = RealtimeLeakGuard()
    for delta in ["Переключу вас на продажи.", "\n\n<tool_result>", '{"status":"success"}', "</tool_result>"]:
        guard.feed_text_delta(delta, _NAMES)
    assert guard.suppress_audio is True
    assert guard.file_search_narrated is False  # a <tool_result> fence is NOT a file_search attempt


def test_leak_guard_flags_file_search_specifically():
    names = _NAMES | {"file_search"}
    guard = RealtimeLeakGuard()
    for delta in [" Секунду.", ' {"query":"тарифы"}']:  # a narrated file_search (bare query, KB attached)
        guard.feed_text_delta(delta, names)
    assert guard.suppress_audio is True
    assert guard.file_search_narrated is True  # the empty-text crash path relies on THIS to know it was file_search


def test_leak_guard_non_file_search_leak_does_not_set_file_search_flag():
    names = _NAMES | {"file_search"}  # KB attached, but the model narrated a DIFFERENT tool
    guard = RealtimeLeakGuard()
    for delta in ["transfer_to_assistant", '\n{"target":"Техподдержка"}']:
        guard.feed_text_delta(delta, names)
    assert guard.suppress_audio is True  # audio still gated — it's a leak
    assert guard.file_search_narrated is False  # ...but a transfer leak must NOT be mistaken for a KB turn


def test_leak_guard_reset_clears_file_search_flag():
    names = _NAMES | {"file_search"}
    guard = RealtimeLeakGuard()
    guard.feed_text_delta('{"query":"цены"}', names)
    assert guard.file_search_narrated is True
    guard.reset()
    assert guard.suppress_audio is False and guard.file_search_narrated is False


def test_realtime_leak_name_line_plus_json():
    text = 'transfer_to_assistant\n{"target":"Техподдержка"}'
    visible, call = extract_realtime_tool_leak(text, _NAMES)
    assert visible == ""
    assert call.name == "transfer_to_assistant"
    assert orjson.loads(call.arguments) == {"target": "Техподдержка"}


def test_realtime_leak_name_arguments_envelope():
    text = '{"name":"end_call","arguments":{}}'
    _, call = extract_realtime_tool_leak(text, _NAMES)
    assert call.name == "end_call"
    assert orjson.loads(call.arguments) == {}


def test_realtime_leak_ignores_unknown_tool_name():
    text = '{"name":"drop_database","arguments":{}}'
    visible, call = extract_realtime_tool_leak(text, _NAMES)
    assert call is None
    assert visible == text


def test_realtime_leak_no_false_positive_on_natural_braces():
    text = "Стоимость {включает} НДС — подскажу детали."
    assert extract_realtime_tool_leak(text, _NAMES) == (text, None)
    assert not contains_realtime_tool_leak(text, _NAMES)


def test_realtime_leak_plain_text_is_clean():
    text = "Здравствуйте! Сейчас всё расскажу."
    assert extract_realtime_tool_leak(text, _NAMES) == (text, None)
    assert not contains_realtime_tool_leak(text, _NAMES)


def test_realtime_leak_bare_arguments_without_name_unrecoverable():
    # end_call leaks as {"arguments":{}} with no name and no target — not resolvable, left as-is.
    text = 'Спасибо за звонок!\n\n{"arguments":{}}'
    visible, call = extract_realtime_tool_leak(text, _NAMES)
    assert call is None
    assert visible == text


def test_realtime_leak_target_ignored_when_transfer_not_available():
    text = '{"target":"Эмма"}'
    _, call = extract_realtime_tool_leak(text, frozenset({"end_call"}))
    assert call is None


def test_is_unoffered_tool_error_matches_yandex_grammar():
    assert is_unoffered_tool_error("Model called unexpected tool file_search")
    assert is_unoffered_tool_error("UNEXPECTED TOOL whatever")  # case-insensitive
    assert not is_unoffered_tool_error("rate limit exceeded")
    assert not is_unoffered_tool_error("")


def test_leak_guard_clean_text_does_not_suppress():
    guard = RealtimeLeakGuard()
    guard.feed_text_delta("Здравствуйте! Чем помочь?", _NAMES)
    assert guard.suppress_audio is False
    assert guard.buffer == "Здравствуйте! Чем помочь?"


def test_leak_guard_suppresses_once_buffer_completes_a_leak():
    guard = RealtimeLeakGuard()
    # Leak arrives split across deltas — suppression must trigger only once the JSON envelope is complete.
    for delta in ["Соединяю вас", "\n\n", '{"name":', ' "end_call"}']:
        guard.feed_text_delta(delta, _NAMES)
    assert guard.suppress_audio is True


def test_leak_guard_reset_clears_state():
    guard = RealtimeLeakGuard(buffer='x {"target":"Эмма"}', suppress_audio=True)
    guard.reset()
    assert guard.buffer == ""
    assert guard.suppress_audio is False


def test_leak_guard_suppress_is_sticky_after_more_clean_deltas():
    guard = RealtimeLeakGuard()
    guard.feed_text_delta('{"name":"end_call","arguments":{}}', _NAMES)
    assert guard.suppress_audio is True
    guard.feed_text_delta(" ещё немного текста", _NAMES)  # must stay suppressed for the rest of the turn
    assert guard.suppress_audio is True


def test_visible_prefix_holds_back_code_fence():
    text = "Сейчас посмотрю. ```file_search```"
    assert visible_prefix_len(text) == len("Сейчас посмотрю. ")


def test_visible_prefix_holds_back_partial_fence_across_deltas():
    # A trailing 1-2 backtick fragment could be the start of a fence still arriving.
    assert visible_prefix_len("Готово ``") == len("Готово ")
    assert visible_prefix_len("Готово `") == len("Готово ")


def test_strip_code_fences_removes_fenced_block():
    assert strip_code_fences("```file_search```") == ""
    assert strip_code_fences('```file_search\n{"query":"услуги"}```') == ""


def test_strip_code_fences_keeps_surrounding_text():
    out = strip_code_fences("Вот что нашёл: ```file_search``` готово")
    assert "file_search" not in out and "`" not in out
    assert out.startswith("Вот что нашёл:") and out.endswith("готово")


def test_strip_code_fences_unterminated_drops_to_end():
    assert strip_code_fences("Минуту ```file_search") == "Минуту"


def test_strip_code_fences_noop_without_fence():
    text = "Обычный ответ без разметки."
    assert strip_code_fences(text) == text


def test_realtime_guard_suppresses_audio_on_code_fence():
    guard = RealtimeLeakGuard()
    guard.feed_text_delta("Секунду ```file_search```", _NAMES)
    assert guard.suppress_audio is True


def test_records_inline_marker_leak(caplog):
    with caplog.at_level(logging.WARNING, logger="src.handlers.call_helpers.compensation"):
        extract_inline_tool_calls("[TOOL_CALL_START]end_call\n{}")
    assert any(CompensationEnum.TOOL_LEAK_INLINE_MARKER.value in m for m in caplog.messages)


def test_records_narrated_json_leak_with_subtype(caplog):
    with caplog.at_level(logging.WARNING, logger="src.handlers.call_helpers.compensation"):
        extract_realtime_tool_leak('Соединяю.\n{"name":"end_call","arguments":{}}', _NAMES)
    assert any(CompensationEnum.TOOL_LEAK_NARRATED.value in m and "envelope" in m for m in caplog.messages)


def test_records_code_fence_leak(caplog):
    with caplog.at_level(logging.WARNING, logger="src.handlers.call_helpers.compensation"):
        strip_code_fences("Вот: ```file_search``` готово")
    assert any(CompensationEnum.TOOL_LEAK_CODE_FENCE.value in m for m in caplog.messages)


def test_contains_realtime_leak_stays_silent(caplog):
    # The per-delta guard polls contains_* on every chunk; it MUST NOT log or it would spam per-delta.
    with caplog.at_level(logging.INFO, logger="src.ai.tool_call_parsing"):
        assert contains_realtime_tool_leak('{"name":"end_call","arguments":{}}', _NAMES)
    assert not any("realtime_tool_leak" in m for m in caplog.messages)


@pytest.mark.parametrize(
    "text,expected_visible",
    [
        ("Всего доброго! <end_call/>", "Всего доброго!"),
        ("Всего доброго! <end_call>", "Всего доброго!"),
        ("Всего доброго! </end_call>", "Всего доброго!"),
        ("Спасибо! <end_call></end_call>", "Спасибо!"),
        ("<end_call/>", ""),
    ],
    ids=["self_closing", "open_only", "close_only", "open_close_pair", "tag_only"],
)
def test_realtime_leak_recovers_narrated_xml_tag(text, expected_visible):
    visible, call = extract_realtime_tool_leak(text, _NAMES)
    assert call is not None
    assert call.name == "end_call"
    assert call.arguments == "{}"
    assert visible == expected_visible


def test_realtime_leak_narrated_tag_is_generic_across_tools():
    _, call = extract_realtime_tool_leak("Соединяю с оператором. <transfer_to_human/>", _NAMES)
    assert call is not None and call.name == "transfer_to_human"


@pytest.mark.parametrize(
    "text",
    ["<drop_database/>", "Список: <br/> далее", "цена < 5 > рублей"],
    ids=["unknown_tool", "html_tag", "natural_angle_brackets"],
)
def test_realtime_leak_narrated_tag_ignores_non_tools(text):
    visible, call = extract_realtime_tool_leak(text, _NAMES)
    assert call is None
    assert visible == text


def test_contains_realtime_leak_detects_narrated_tag_without_json():
    assert contains_realtime_tool_leak("Всего доброго! <end_call/>", _NAMES)


def test_leak_guard_suppresses_on_narrated_tag():
    guard = RealtimeLeakGuard()
    for delta in ["Всего доброго!", " <end_call", "/>"]:
        guard.feed_text_delta(delta, _NAMES)
    assert guard.suppress_audio is True


def test_records_narrated_tag_leak(caplog):
    with caplog.at_level(logging.INFO, logger="src.ai.tool_call_parsing"):
        extract_realtime_tool_leak("Всего доброго! <end_call/>", _NAMES)
    assert any("narrated_tag" in m for m in caplog.messages)


def test_realtime_leak_survives_a_malformed_object_before_the_real_call():
    text = '{"oops": не-json} затем {"name":"end_call","arguments":{}}'
    visible, call = extract_realtime_tool_leak(text, _NAMES)
    assert call is not None
    assert call.name == "end_call"
    assert "end_call" not in visible


def test_realtime_leak_survives_an_unbalanced_brace_before_the_real_call():
    text = 'открывающая { без пары, потом {"name":"end_call","arguments":{}}'
    _, call = extract_realtime_tool_leak(text, _NAMES)
    assert call is not None
    assert call.name == "end_call"


def test_realtime_leak_rejects_nan_which_orjson_cannot_reserialize():
    _, call = extract_realtime_tool_leak('{"name":"end_call","arguments":{"x":NaN}}', _NAMES)
    assert call is None


def test_every_tag_excision_routes_through_the_seam_healer():
    source = Path(inspect.getfile(tool_call_parsing)).read_text(encoding="utf-8")
    welding = [line.strip() for line in source.splitlines() if 'sub(""' in line or '"".join(' in line]

    assert welding == []


def test_a_sentence_the_model_ran_together_is_split():
    assert heal_excision_seam("У меня нет данных.Могу помочь ещё?") == "У меня нет данных. Могу помочь ещё?"
    assert heal_excision_seam("Я — ИИ-ассистент.У меня нет цен.") == "Я — ИИ-ассистент. У меня нет цен."
    assert heal_excision_seam("пауза…Затем") == "пауза… Затем"


def test_healing_leaves_urls_decimals_and_abbreviations_alone():
    assert heal_excision_seam("Цены на alloya.ru") == "Цены на alloya.ru"
    assert heal_excision_seam("тариф 9.5 рубля") == "тариф 9.5 рубля"
    assert heal_excision_seam("и т.д. дальше") == "и т.д. дальше"
    assert heal_excision_seam("Спасибо. Хорошо") == "Спасибо. Хорошо"


INTEGRATION_NAMES = frozenset({"yclients_search_services", "yclients_book_appointment"})


def test_the_glued_marker_narration_from_the_live_call_is_recovered():
    live = '[TOOL_CALL_START]yclients_search_services{"query":"стрижка"}'

    visible, call = extract_realtime_tool_leak(live, INTEGRATION_NAMES)

    assert call is not None
    assert call.name == "yclients_search_services"
    assert orjson.loads(call.arguments) == {"query": "стрижка"}
    assert visible == ""


def test_a_lowercase_marker_is_recovered_too():
    visible, call = extract_realtime_tool_leak(
        'сейчас посмотрю. [tool_call_start]yclients_search_services{"query":"маникюр"}', INTEGRATION_NAMES
    )

    assert call is not None
    assert call.name == "yclients_search_services"
    assert visible == "сейчас посмотрю."


def test_a_marker_with_an_unknown_name_recovers_nothing():
    visible, call = extract_realtime_tool_leak("[TOOL_CALL_START]made_up_tool{}", INTEGRATION_NAMES)

    assert call is None
    assert "made_up_tool" in visible


def test_fabricated_result_json_is_stripped_from_speech():
    fab = 'хорошо, запишу вас. {"services":[{"id":101,"name":"женская стрижка"}]} что-нибудь ещё?'

    assert strip_spoken_json_blobs(fab) == "хорошо, запишу вас. что-нибудь ещё?"


def test_braces_in_natural_speech_survive_the_json_strip():
    text = "возьмите скобки { и не пугайтесь"

    assert strip_spoken_json_blobs(text) == text


def test_the_leak_guard_mutes_audio_once_fabricated_json_appears():
    guard = RealtimeLeakGuard()
    guard.feed_text_delta("хорошо, запишу вас. ", INTEGRATION_NAMES)
    assert guard.suppress_audio is False

    guard.feed_text_delta('{"services":[{"id":101}]}', INTEGRATION_NAMES)

    assert guard.suppress_audio is True


def test_a_truncated_blob_before_a_complete_one_is_still_cut():
    text = 'приняла. {"partial then {"y":1} и ещё текст'

    assert strip_spoken_json_blobs(text) == "приняла."


TRUNCATED_NARRATED_CALL = ' file_search{"query":"помощь с приложением Северный софт'


def test_realtime_leak_recognizes_a_narrated_call_cut_before_its_closing_brace():
    names = frozenset({"file_search"})

    assert contains_realtime_tool_leak(TRUNCATED_NARRATED_CALL, names)
    visible, call = extract_realtime_tool_leak(TRUNCATED_NARRATED_CALL, names)

    assert call is not None
    assert call.name == "file_search"
    assert visible.strip() == ""
    assert not contains_realtime_tool_leak(TRUNCATED_NARRATED_CALL, frozenset({"schedule_callback"}))


def test_a_cut_narrated_call_is_recorded_as_a_leak_not_as_contamination(caplog):
    with caplog.at_level(logging.WARNING, logger="src.handlers.call_helpers.compensation"):
        extract_realtime_tool_leak(TRUNCATED_NARRATED_CALL, frozenset({"file_search"}))

    assert any("detail=truncated_call" in record.getMessage() for record in caplog.records)
