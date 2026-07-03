import pytest

from src.enums.common import CountryCodeEnum
from src.utils.phone_geo import country_for_e164


@pytest.mark.parametrize(
    ("number", "expected"),
    [
        ("+79011297161", CountryCodeEnum.RU),  # RU mobile
        ("+74951234567", CountryCodeEnum.RU),  # RU landline (Moscow)
        ("+78001234567", CountryCodeEnum.RU),  # RU toll-free — still RU numbering
        ("+77012345678", CountryCodeEnum.KZ),  # KZ mobile (+7 7xx)
        ("+77172123456", CountryCodeEnum.KZ),  # KZ Astana fixed (+7 717x)
        ("+375291234567", CountryCodeEnum.BY),  # BY mobile
        ("+375171234567", CountryCodeEnum.BY),  # BY fixed
        ("+12025550100", None),  # US — outside RU/KZ/BY
        ("+7", None),  # too short to classify
        ("", None),
    ],
)
def test_country_for_e164(number, expected):
    assert country_for_e164(number) == expected
