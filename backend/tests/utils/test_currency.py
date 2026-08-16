import pytest

from src.enums.common import CurrencyEnum
from src.utils.currency import currency_symbol, format_amount


@pytest.mark.parametrize(
    "currency,expected_symbol",
    [
        (CurrencyEnum.RUB, "₽"),
        (CurrencyEnum.BYN, "Br"),
        (CurrencyEnum.KZT, "₸"),
        (CurrencyEnum.USD, "$"),
        (CurrencyEnum.EUR, "€"),
    ],
)
def test_currency_symbol_returns_canonical(currency, expected_symbol):
    assert currency_symbol(currency) == expected_symbol


@pytest.mark.parametrize(
    "minor,currency,expected",
    [
        (0, CurrencyEnum.RUB, "0\u00a0₽"),
        (100, CurrencyEnum.RUB, "1\u00a0₽"),
        (99, CurrencyEnum.RUB, "0,99\u00a0₽"),
        (12_500, CurrencyEnum.RUB, "125\u00a0₽"),
        (12_550, CurrencyEnum.RUB, "125,50\u00a0₽"),  # ru decimal comma, not a dot
        (1_000_000_000, CurrencyEnum.RUB, "10\u00a0000\u00a0000\u00a0₽"),  # grouped, was "10000000 ₽"
        (1_000_050, CurrencyEnum.RUB, "10\u00a0000,50\u00a0₽"),
        (-12_550, CurrencyEnum.RUB, "-125,50\u00a0₽"),
        (12_500, CurrencyEnum.BYN, "125\u00a0Br"),
        (100_000, CurrencyEnum.KZT, "1\u00a0000\u00a0₸"),
        (199, CurrencyEnum.USD, "1,99\u00a0$"),
    ],
)
def test_format_amount_minor_to_major(minor, currency, expected):
    assert format_amount(minor, currency) == expected


def test_format_amount_never_uses_a_plain_space():
    rendered = format_amount(1_000_050, CurrencyEnum.RUB)

    assert " " not in rendered
    assert rendered.count("\u00a0") == 2
