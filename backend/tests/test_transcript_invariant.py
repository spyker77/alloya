from tests._transcript import echo_pairs


def test_growing_assistant_rerun_is_an_echo():
    rows = [
        ("c1", "assistant", "Есть три тарифа: Росток 9 900 рублей в"),
        ("c1", "assistant", "Есть три тарифа: Росток 9 900 рублей в месяц, Дерево 29 900."),
    ]
    assert echo_pairs(rows)


def test_distinct_turns_and_cross_call_rows_are_not_echoes():
    rows = [
        ("c1", "assistant", "Здравствуйте!"),
        ("c1", "assistant", "Чем могу помочь?"),
        ("c1", "caller", "расскажи про сервис"),
        ("c1", "assistant", "Аллоя — это голосовые ассистенты."),
        ("c2", "assistant", "Аллоя — это голосовые ассистенты для бизнеса и не только."),
    ]
    assert echo_pairs(rows) == []


def test_a_caller_row_between_reruns_still_hides_nothing():
    rows = [
        ("c1", "assistant", "Чем могу помочь?"),
        ("c1", "caller", "привет"),
        ("c1", "caller", "привет я не знаю"),
    ]
    assert echo_pairs(rows)
