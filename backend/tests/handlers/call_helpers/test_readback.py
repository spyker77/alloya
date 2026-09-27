import pytest

from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers.lines import CALLBACK_SOON_WORDING
from src.handlers.call_helpers.messages import MessageInput
from src.handlers.call_helpers.readback import (
    READBACK_FIELDS,
    asks_to_confirm,
    callback_confirmation_line,
    missing_readbacks,
    normalize_spoken,
    retained_assistant_speech,
    value_was_read_back,
)
from src.integrations import registry


def test_callback_correction_preserves_every_digit_and_asks_without_claiming_a_booking():
    for number in ("+70009530098", "80009530098", "+375291002003", "+77010002003"):
        line = callback_confirmation_line({"datetime": CALLBACK_SOON_WORDING, "phone": number})
        assert "Перезвонить в ближайшие минуты на номер" in line
        assert normalize_spoken(number.lstrip("+")) in normalize_spoken(line)
        assert value_was_read_back("phone", number, line)
        assert line.startswith("Перезвон ещё не назначен")
        assert line.endswith("всё верно?")
        assert not any(char.isdigit() for char in line)
    line = callback_confirmation_line({"datetime": "02.01 в 15:30"})
    assert "02.01 в 15:30" in line
    assert "номер" not in line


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


def test_a_number_the_caller_interrupted_mid_readback_is_still_incomplete():
    args = {"phone": "89535930098"}

    assert missing_readbacks(args, "Перезвоню на номер восемь девятьсот пятьдесят три") == ["phone"]


def test_a_cut_readback_of_a_different_number_is_still_missing():
    args = {"phone": "89535930098"}

    assert missing_readbacks(args, "Перезвоню на номер восемь девятьсот шестьдесят") == ["phone"]


def test_a_cut_readback_that_never_reached_the_digits_is_missing():
    args = {"phone": "89535930098", "datetime": "2026-05-01T11:00:00"}

    assert missing_readbacks(args, "Записываю: телефон") == ["phone", "datetime"]


def test_a_trunk_digit_does_not_make_an_incomplete_number_verified():
    args = {"phone": "89535930098"}

    assert missing_readbacks(args, "плюс семь девятьсот пятьдесят три пять") == ["phone"]


def test_a_retained_hour_does_not_require_the_rest_of_the_utterance():
    args = {"datetime": "2026-05-01T11:00:00"}

    assert missing_readbacks(args, "Перезвоню завтра в 11") == []


def test_retained_speech_keeps_only_the_recovered_interrupted_prefix():
    lines = [
        MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Здравствуйте!"),
        MessageInput(speaker=SpeakerEnum.CALLER, content="перезвоните на 8 953 593 00 98"),
        MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Перезвоню на номер восемь девятьсот", interrupted=True),
    ]

    window = retained_assistant_speech(lines)

    assert window == "Здравствуйте! Перезвоню на номер восемь девятьсот"
    assert retained_assistant_speech(lines[:2]) == "Здравствуйте!"


def test_a_time_read_before_an_incomplete_number_does_not_verify_the_number():
    args = {"phone": "89535930098"}

    assert missing_readbacks(args, "Перезвонить завтра в 15:00 на номер восемь девятьсот пятьдесят три") == ["phone"]


def test_a_single_digit_before_the_cut_is_not_a_number_readback():
    args = {"phone": "89535930098"}

    assert missing_readbacks(args, "Перезвонить завтра в 9") == ["phone"]


def test_an_hour_spoken_with_its_zero_minutes_counts():
    args = {"datetime": "2026-05-01T15:00:00"}

    assert missing_readbacks(args, "хорошо, перезвоню завтра в пятнадцать ноль ноль на этот номер") == []


def test_an_hour_written_with_its_minutes_still_counts():
    args = {"datetime": "2026-05-01T15:00:00"}

    assert missing_readbacks(args, "Перезвоню завтра в 15:00.") == []


def test_a_neighbouring_hour_spoken_with_zero_minutes_is_still_refused():
    args = {"datetime": "2026-05-01T15:00:00"}

    assert missing_readbacks(args, "перезвоню завтра в шестнадцать ноль ноль") == ["datetime"]


def test_phone_digits_are_never_mistaken_for_an_hour():
    args = {"datetime": "2026-05-01T11:00:00"}

    assert missing_readbacks(args, "Записываю: девять шесть два, три три три, двадцать два, одиннадцать.") == [
        "datetime"
    ]


def test_an_hour_named_by_its_daytime_word_counts():
    args = {"datetime": "2026-05-01T15:00:00"}

    assert missing_readbacks(args, "перезвоню завтра три дня, хорошо") == []


def test_interrupted_other_numbers_and_prices_are_not_phone_readback():
    arguments = {"phone": "89535930098"}
    for spoken in (
        "Номер восемь девятьсот шестьдесят два три три три двадцать два девяносто пять",
        "Стоимость девяносто пять",
        "Номер восемь девятьсот пятьдесят три",
    ):
        assert missing_readbacks(arguments, spoken) == ["phone"], spoken


def test_explicit_clock_readback_does_not_require_a_preposition():
    assert missing_readbacks({"datetime": "2099-01-02T15:00:00"}, "Перезвон завтра, 15:00") == []


TOMORROW_AT_THREE = {"datetime": "2099-01-02T15:00:00"}
DICTATED = {"datetime": "2099-01-02T15:00:00", "phone": "+79623332211"}


@pytest.mark.parametrize(
    ("values", "reply"),
    [
        (TOMORROW_AT_THREE, "Перезвоню вам завтра в 15:00. Всё верно?"),
        (TOMORROW_AT_THREE, "Перезвоню завтра в три часа дня. Правильно?"),
        (TOMORROW_AT_THREE, "Перезвоню вам завтра в 15:00. Подтвердите, пожалуйста?"),
        (TOMORROW_AT_THREE, "Завтра в три часа дня. Вы согласны?"),
        (TOMORROW_AT_THREE, "Завтра в 15:00 на этот номер. Всё так?"),
        (TOMORROW_AT_THREE, "Хорошо. Перезвонить вам завтра в 15:00?"),
        (DICTATED, "Запишу: девять шесть два, три три три, двадцать два, одиннадцать. Перезвонить туда в 15:00?"),
        ({}, "Перезвоню как можно скорее на этот номер. Верно?"),
    ],
)
def test_a_final_question_about_the_read_back_terms_asks_to_confirm(values, reply):
    assert asks_to_confirm(values, reply)


@pytest.mark.parametrize(
    ("values", "reply"),
    [
        (TOMORROW_AT_THREE, "Перезвоню вам завтра в 15:00. Могу ещё чем-то помочь?"),
        (TOMORROW_AT_THREE, "Перезвоню вам завтра в 15:00, верно? И подскажите, как к вам обращаться?"),
        (TOMORROW_AT_THREE, "Перезвоню вам завтра в 15:00. Всё верно."),
        (TOMORROW_AT_THREE, "Хорошо, я запланировала звонок. Всё верно?"),
        (TOMORROW_AT_THREE, "Перезвоню вам завтра в 15:00. Когда вам удобнее?"),
        (TOMORROW_AT_THREE, "Перезвоню вам завтра в 15:00. А что всё-таки случилось с заказом?"),
        (TOMORROW_AT_THREE, "Перезвоню вам завтра в 15:00. Нужны ещё документы и всё такое?"),
        (DICTATED, "Перезвоню вам завтра в 15:00. Всё верно?"),
        ({}, "Перезвоню как можно скорее. Чем ещё помочь?"),
    ],
)
def test_a_read_back_without_a_confirmation_question_at_the_end_does_not_ask(values, reply):
    assert not asks_to_confirm(values, reply)
