from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers.lines import CALLBACK_SOON_WORDING
from src.handlers.call_helpers.messages import MessageInput
from src.handlers.call_helpers.readback import (
    CALLBACK_NOT_BOOKED_PREFIX,
    CALLBACK_NOT_MOVED_PREFIX,
    READBACK_FIELDS,
    callback_confirmation_line,
    callback_readback_whisper,
    ends_with_confirmation_question,
    missing_readbacks,
    normalize_spoken,
    reads_back_callback_exactly,
    retained_assistant_speech,
    value_was_read_back,
)
from src.integrations import registry


def test_callback_correction_preserves_every_digit_and_asks_without_claiming_a_booking():
    for number in ("+70009530098", "80009530098", "+375291002003", "+77010002003"):
        line = callback_confirmation_line({"datetime": CALLBACK_SOON_WORDING, "phone": number}, False)
        assert "Перезвонить в ближайшие минуты на номер" in line
        assert normalize_spoken(number.lstrip("+")) in normalize_spoken(line)
        assert value_was_read_back("phone", number, line)
        assert line.startswith("Перезвон ещё не назначен")
        assert line.endswith("всё верно?")
        assert not any(char.isdigit() for char in line)
    line = callback_confirmation_line({"datetime": "02.01 в 15:30"}, False)
    assert "02.01 в 15:30" in line
    assert "номер" not in line


def test_a_moved_callback_is_asked_about_as_a_move_not_as_a_new_booking():
    for when in ("02.01 в 15:30", CALLBACK_SOON_WORDING):
        line = callback_confirmation_line({"datetime": when}, True)
        assert line == f"Перезвон ещё не перенесён. Перезвонить {when}, всё верно?"
        assert ends_with_confirmation_question(line)
    whisper = callback_readback_whisper({"datetime": "02.01 в 15:30"}, True)
    assert whisper.startswith(CALLBACK_NOT_MOVED_PREFIX)
    assert CALLBACK_NOT_BOOKED_PREFIX not in whisper


def test_only_an_exact_callback_read_back_counts_as_the_confirmation_question():
    expected = callback_confirmation_line({"datetime": "02.01 в 15:00"}, False)
    cases = {
        expected: True,
        expected.upper().replace("Ё", "Е").replace(" ", "  "): True,
        expected.replace("ещё не назначен", "уже назначен"): False,
        expected.replace("всё верно?", "всё верно."): False,
        expected.replace("15:00", "15:00 по времени Владивостока"): False,
        expected.replace("Перезвонить", "Не перезвонить"): False,
        expected.replace(", всё верно?", ", если сотрудник освободится, всё верно?"): False,
        "Перезвоню завтра в 15:00, всё верно?": False,
        "Перезвоню 02.01 в 15:00, всё верно?": False,
        "Перезвоню 2 января в 15:00, правильно?": False,
        "Перезвоню завтра в 15:00.": False,
        "Перезвоню завтра в 16:00, всё верно?": False,
        "Перезвоню послезавтра в 15:00, всё верно?": False,
        "Перезвоню в 15:00, всё верно?": False,
        "Перезвоню завтра в 15:00 или в 16:00, всё верно?": False,
        "Перезвоню завтра, 03.01, в 15:00, всё верно?": False,
        "Перезвоню завтра в три часа дня, всё верно?": False,
        "Перезвоню завтра в 15:00, вам удобно?": False,
        "Перезвоню 2 января в 15:00 по времени Владивостока, всё верно?": False,
        "Не перезванивать завтра в 15:00, всё верно?": False,
        "Перезвоню завтра в 15:00, если сотрудник освободится, всё верно?": False,
    }
    for text, exact in cases.items():
        assert reads_back_callback_exactly(text, expected) is exact, text
    for when in ("02.01 в 15:00", CALLBACK_SOON_WORDING):
        for number in ("+79623332211", "80009530098", "+375009530098", "+77010002003"):
            line = callback_confirmation_line({"datetime": when, "phone": number}, False)
            assert reads_back_callback_exactly(line, line)
            assert not reads_back_callback_exactly(line, expected)
            if number.startswith("+"):
                assert not reads_back_callback_exactly(line.replace("плюс ", "минус "), line)
            moved = callback_confirmation_line({"datetime": when, "phone": number}, True)
            assert reads_back_callback_exactly(moved, moved)
            assert not reads_back_callback_exactly(moved, line)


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
