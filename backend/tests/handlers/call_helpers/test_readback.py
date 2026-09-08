from src.handlers.call_helpers.readback import (
    READBACK_FIELDS,
    missing_readbacks,
    normalize_spoken,
    value_was_read_back,
)
from src.integrations import registry


def test_a_number_spoken_as_words_counts_as_read_back():
    assert value_was_read_back(
        "phone",
        "+79623332211",
        "записываю: девять шесть два, три три три, двадцать два, одиннадцать",
    )


def test_a_number_never_spoken_is_missing():
    assert not value_was_read_back(
        "phone",
        "+79623332211",
        "хорошо, записала вас на маникюр завтра",
    )


def test_a_misheard_digit_does_not_count():
    assert not value_was_read_back(
        "phone",
        "+79623332211",
        "повторяю: девять шесть два, три три три, двадцать два, двенадцать",
    )


def test_only_readback_critical_fields_are_gated():
    args = {"phone": "+79990001122", "comment": "клиентка просила мастера Ирину"}
    assert missing_readbacks(args, "ваш номер девять девять девять ноль ноль ноль одиннадцать двадцать два") == []


def test_a_missing_datetime_is_reported():
    assert missing_readbacks({"datetime": "2026-08-01T15:00"}, "записала вас") == ["datetime"]


def test_absent_fields_are_not_demanded():
    assert missing_readbacks({"service_id": 42}, "") == []


def test_a_non_numeric_value_is_not_gated():
    assert value_was_read_back("phone", "Иванова", "записала")


def test_normalize_handles_mixed_digits_and_words():
    assert "962" in normalize_spoken("девять шесть 2")


def test_every_irreversible_tool_is_either_gated_or_knowingly_exempt():
    exempt = {"yclients_cancel_appointment"}
    every_tool = [tool for spec in registry.all_providers() for tool in spec.tools]
    assert every_tool
    ungated = {
        t.name
        for t in every_tool
        if t.writes_external and not (set(t.parameters.get("properties", {})) & set(READBACK_FIELDS))
    }
    assert ungated == exempt


def test_an_hour_read_back_the_way_russians_say_it_counts():
    assert value_was_read_back("datetime", "2026-05-01T15:00:00", "записываю: завтра в три часа дня, верно?")


def test_the_same_hour_read_back_in_24h_form_also_counts():
    assert value_was_read_back("datetime", "2026-05-01T15:00:00", "записываю на пятнадцать часов")


def test_a_different_hour_is_still_refused():
    assert not value_was_read_back("datetime", "2026-05-01T15:00:00", "записываю на четыре часа")


def test_a_morning_hour_is_not_matched_by_its_afternoon_twin():
    assert not value_was_read_back("datetime", "2026-05-01T03:00:00", "записываю на пятнадцать часов")


def test_hundreds_spoken_in_a_phone_group_are_normalized():
    assert normalize_spoken("девятьсот шестьдесят два") == "962"
    assert normalize_spoken("двести пятнадцать") == "215"
    assert normalize_spoken("сто") == "100"


def test_a_phone_read_back_with_hundreds_counts():
    assert value_was_read_back(
        "phone",
        "+79623332211",
        "номер девятьсот шестьдесят два, три три три, двадцать два, одиннадцать",
    )


def test_a_phone_read_back_with_a_wrong_group_is_still_refused():
    assert not value_was_read_back(
        "phone",
        "+79623332211",
        "номер девятьсот шестьдесят два, три три три, двадцать два, двенадцать",
    )
