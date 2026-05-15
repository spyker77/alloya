from src.enums.common import CurrencyEnum

SYMBOLS: dict[CurrencyEnum, str] = {
    CurrencyEnum.RUB: "₽",
    CurrencyEnum.BYN: "Br",
    CurrencyEnum.KZT: "₸",
    CurrencyEnum.USD: "$",
    CurrencyEnum.EUR: "€",
}


def currency_symbol(currency: CurrencyEnum) -> str:
    return SYMBOLS.get(currency, currency.value)


def format_amount(minor_units: int, currency: CurrencyEnum) -> str:
    """`12_500, RUB → "125 ₽"`; `12_550, RUB → "125.50 ₽"`. Minor units → major."""
    major = minor_units / 100
    if major == int(major):
        return f"{int(major)} {currency_symbol(currency)}"
    return f"{major:.2f} {currency_symbol(currency)}"
