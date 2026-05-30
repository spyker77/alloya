import orjson

from src.ai.tool_call_parsing import (
    INLINE_TOOL_CALL_MARKER,
    RealtimeLeakGuard,
    contains_inline_tool_call,
    contains_realtime_tool_leak,
    extract_inline_tool_calls,
    extract_realtime_tool_leak,
    is_unoffered_tool_error,
    visible_prefix_len,
)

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
    text = '[TOOL_CALL_START]send_notification_email\n{"subject":"привет"}[TOOL_CALL_END]'
    _, calls = extract_inline_tool_calls(text)
    assert calls[0].name == "send_notification_email"
    assert orjson.loads(calls[0].arguments) == {"subject": "привет"}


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


def test_lone_bracket_not_held_back_when_not_marker_prefix():
    text = "цена [важно] высокая"
    assert visible_prefix_len(text) == len(text)
    assert INLINE_TOOL_CALL_MARKER not in text


def test_realtime_leak_bare_target_infers_transfer():
    text = 'Соединяю вас.\n\n{"target":"Эмма из продаж"}'
    visible, call = extract_realtime_tool_leak(text, _NAMES)
    assert visible == "Соединяю вас."
    assert call is not None
    assert call.name == "transfer_to_assistant"
    assert orjson.loads(call.arguments) == {"target": "Эмма из продаж"}
    assert contains_realtime_tool_leak(text, _NAMES)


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
    # Leak arrives split across deltas — suppression must trigger only once the JSON is complete.
    for delta in ["Соединяю вас", "\n\n", '{"target":', '"Эмма"}']:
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
