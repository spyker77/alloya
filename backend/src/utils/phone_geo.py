from src.enums.common import CountryCodeEnum


def country_for_e164(e164_phone_number: str) -> CountryCodeEnum | None:
    digits = e164_phone_number.lstrip("+")
    if digits.startswith("375"):
        return CountryCodeEnum.BY
    if digits.startswith("7") and len(digits) >= 2:
        return CountryCodeEnum.KZ if digits[1] == "7" else CountryCodeEnum.RU
    return None
