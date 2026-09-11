import pytest

from src.ai.grounding import digits_the_caller_said, national_digits, said_in_one_turn

RU_DICTATED = "восемь девятьсот пятьдесят три пятьсот девяносто три ноль ноль девяносто восемь"
BY_DICTATED = "восемь ноль двадцать девять сто двадцать три сорок пять шестьдесят семь"


@pytest.mark.parametrize(
    "number,turns",
    [
        ("+79535930098", [RU_DICTATED]),
        ("+79535930098", ["перезвоните завтра в 15:00 на 8 953 593 00 98"]),
        ("+375291234567", [BY_DICTATED]),
        ("+375291234567", ["мой номер плюс три семь пять два девять один два три четыре пять шесть семь"]),
        ("+79535930087", [RU_DICTATED, "ой, последние не девяносто восемь, а восемьдесят семь"]),
    ],
)
def test_a_number_the_caller_dictated_is_grounded(number, turns):
    assert digits_the_caller_said(number, turns) is True


@pytest.mark.parametrize(
    "number,turns",
    [
        ("+79991234567", [RU_DICTATED]),
        ("+79991234567", ["перезвоните мне как можно скорее"]),
        ("+79991234567", []),
        ("+79535930098", ["восемь девятьсот пятьдесят три"]),
    ],
)
def test_a_number_the_caller_never_said_is_refused(number, turns):
    assert digits_the_caller_said(number, turns) is False


def test_a_number_of_an_unsupported_shape_is_refused():
    assert national_digits("+12025550123") == ""
    assert digits_the_caller_said("+12025550123", ["один два ноль два пять пять пять ноль один два три"]) is False


def test_the_national_part_drops_the_country_code_of_every_supported_plan():
    assert national_digits("+79535930098") == "9535930098"
    assert national_digits("+375291234567") == "291234567"


def test_a_quote_is_grounded_only_when_one_turn_carries_it_whole():
    assert said_in_one_turn("стрижка две тысячи", ["у вас стрижка две тысячи рублей?"]) is True
    assert said_in_one_turn("стрижка две тысячи", ["стрижка", "две тысячи"]) is False
