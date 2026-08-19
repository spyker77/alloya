import pytest
from tests.manual._spoken import spoken_values

SPOKEN_HITS = [
    ("от трёх тысяч рублей", 3000),
    ("от трех тысяч рублей", 3000),
    ("стоит 7 тысяч рублей", 7000),
    ("семь тысяч рублей", 7000),
    ("тысяча пятьсот рублей", 1500),
    ("полторы тысячи рублей", 1500),
    ("мужская стрижка тысяча двести", 1200),
    ("детская стрижка восемьсот рублей", 800),
    ("занимает сто восемьдесят минут", 180),
    ("занимает 3 часа", 3),
    ("отменить за четырёх часов", 4),
    ("парковка на 20 машиномест", 20),
    ("окрашивание 4 500 рублей", 4500),
    ("сертификат 3 000 рублей", 3000),
    ("цена 4 500 рублей", 4500),
    ("в команде двенадцать мастеров", 12),
    ("краска от одной тысячи двухсот рублей", 1200),
    ("окрашивание четыре тысячи пятьсот рублей", 4500),
    ("маникюр две тысячи пятисот рублей", 2500),
    ("около трёхсот рублей", 300),
    ("девятисот рублей за гель-лак", 900),
    ("уход от семисот рублей", 700),
]

SPOKEN_MISSES = [
    ("маникюр две тысячи рублей", 3000),
    ("работаем с 10 до 21", 1021),
    ("стрижка полторы тысячи", 3000),
    ("педикюр две тысячи пятьсот", 2000000),
]


@pytest.mark.parametrize("text,value", SPOKEN_HITS)
def test_spoken_values_extracts_value(text, value):
    assert value in spoken_values(text), (
        f"{value} not found in {text!r} — a correct answer would score as a MISS. "
        "Russian numerals decline and the model mixes digits with words; never assert by substring."
    )


@pytest.mark.parametrize("text,value", SPOKEN_MISSES)
def test_spoken_values_does_not_overmatch(text, value):
    assert value not in spoken_values(text), f"{value} wrongly extracted from {text!r} — a wrong answer would PASS"


def test_thousand_separator_survives_every_unicode_space():
    for space in (" ", " ", " ", " ", " "):
        assert 4500 in spoken_values(f"цена 4{space}500 рублей"), f"separator {space!r} broke the value"
