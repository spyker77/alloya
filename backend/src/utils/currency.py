from src.enums.common import CurrencyEnum

NBSP = "\u00a0"  # ru grouping + the gap before the symbol, matching Intl.NumberFormat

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
    major, minor = divmod(abs(minor_units), 100)
    grouped = f"{major:,}".replace(",", NBSP)
    body = grouped if minor == 0 else f"{grouped},{minor:02d}"
    sign = "-" if minor_units < 0 else ""
    return f"{sign}{body}{NBSP}{currency_symbol(currency)}"
