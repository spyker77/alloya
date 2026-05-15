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
        (0, CurrencyEnum.RUB, "0 ₽"),
        (100, CurrencyEnum.RUB, "1 ₽"),
        (12_500, CurrencyEnum.RUB, "125 ₽"),
        (12_550, CurrencyEnum.RUB, "125.50 ₽"),
        (1_000_000_000, CurrencyEnum.RUB, "10000000 ₽"),
        (12_500, CurrencyEnum.BYN, "125 Br"),
        (100_000, CurrencyEnum.KZT, "1000 ₸"),
        (199, CurrencyEnum.USD, "1.99 $"),
    ],
)
def test_format_amount_minor_to_major(minor, currency, expected):
    assert format_amount(minor, currency) == expected
