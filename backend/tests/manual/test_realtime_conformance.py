import pytest

from tests.manual.check_realtime_conformance import asks_to_confirm

TOMORROW_AT_THREE = {"datetime": "2099-01-02T15:00:00"}
DICTATED = {"datetime": "2099-01-02T15:00:00", "phone": "+70005550011"}


@pytest.mark.parametrize(
    ("values", "reply"),
    [
        (TOMORROW_AT_THREE, "Перезвоню вам завтра в 15:00. Всё верно?"),
        (TOMORROW_AT_THREE, "Перезвоню завтра в три часа дня. Правильно?"),
        (TOMORROW_AT_THREE, "Перезвоню вам завтра в 15:00. Подтвердите, пожалуйста?"),
        (TOMORROW_AT_THREE, "Завтра в три часа дня. Вы согласны?"),
        (TOMORROW_AT_THREE, "Завтра в 15:00 на этот номер. Всё так?"),
        (TOMORROW_AT_THREE, "Хорошо. Перезвонить вам завтра в 15:00?"),
        (DICTATED, "Запишу: ноль ноль ноль, пять пять пять, ноль ноль, одиннадцать. Перезвонить туда в 15:00?"),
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
