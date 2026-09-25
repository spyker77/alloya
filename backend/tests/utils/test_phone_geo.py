import pytest

from src.enums.common import CountryCodeEnum
from src.utils.phone_geo import country_for_e164


@pytest.mark.parametrize(
    ("number", "expected"),
    [
        ("+79011297161", CountryCodeEnum.RU),
        ("+74951234567", CountryCodeEnum.RU),
        ("+78001234567", CountryCodeEnum.RU),
        ("+77012345678", CountryCodeEnum.KZ),
        ("+77172123456", CountryCodeEnum.KZ),
        ("+375291234567", CountryCodeEnum.BY),
        ("+375171234567", CountryCodeEnum.BY),
        ("+12025550100", None),
        ("+7", None),
        ("", None),
    ],
    ids=[
        "ru-mobile",
        "ru-landline-moscow",
        "ru-toll-free",
        "kz-mobile",
        "kz-astana-fixed",
        "by-mobile",
        "by-fixed",
        "us-outside-region",
        "too-short",
        "empty",
    ],
)
def test_country_for_e164(number, expected):
    assert country_for_e164(number) == expected
