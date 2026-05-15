import pytest

from src.enums.billing import LegalFormEnum, TaxIdKindEnum
from src.enums.common import CountryCodeEnum
from src.utils.legal_forms import (
    INDIVIDUAL_LEGAL_FORMS,
    LEGAL_FORM_COUNTRY,
    LEGAL_FORMS_BY_COUNTRY,
    derive_tax_id_kind,
    is_individual,
)


@pytest.mark.parametrize(
    ("country", "legal_form", "expected"),
    [
        (CountryCodeEnum.RU, LegalFormEnum.RU_LLC, TaxIdKindEnum.INN_RU_ORG),
        (CountryCodeEnum.RU, LegalFormEnum.RU_IP, TaxIdKindEnum.INN_RU_IP),
        (CountryCodeEnum.BY, LegalFormEnum.BY_LLC, TaxIdKindEnum.UNP_BY),
        (CountryCodeEnum.KZ, LegalFormEnum.KZ_LLP, TaxIdKindEnum.BIN_KZ),
        (CountryCodeEnum.KZ, LegalFormEnum.KZ_IP, TaxIdKindEnum.IIN_KZ),
    ],
)
def test_derive_tax_id_kind(country, legal_form, expected):
    assert derive_tax_id_kind(country, legal_form) == expected


def test_by_individual_still_resolves_to_unp():
    assert derive_tax_id_kind(CountryCodeEnum.BY, LegalFormEnum.BY_IP) == TaxIdKindEnum.UNP_BY


@pytest.mark.parametrize(
    ("legal_form", "expected"),
    [
        (LegalFormEnum.RU_IP, True),
        (LegalFormEnum.BY_IP, True),
        (LegalFormEnum.KZ_IP, True),
        (LegalFormEnum.RU_LLC, False),
        (LegalFormEnum.BY_UNITARY, False),
        (LegalFormEnum.KZ_JSC, False),
    ],
)
def test_is_individual(legal_form, expected):
    assert is_individual(legal_form) is expected


def test_individual_set_matches_ip_forms():
    assert {LegalFormEnum.RU_IP, LegalFormEnum.BY_IP, LegalFormEnum.KZ_IP} == INDIVIDUAL_LEGAL_FORMS


def test_every_form_has_a_country():
    for legal_form in LegalFormEnum:
        assert legal_form in LEGAL_FORM_COUNTRY


def test_every_form_in_exactly_one_country_list():
    for legal_form in LegalFormEnum:
        owners = [c for c, forms in LEGAL_FORMS_BY_COUNTRY.items() if legal_form in forms]
        assert owners == [LEGAL_FORM_COUNTRY[legal_form]]


def test_country_lists_only_contain_their_own_forms():
    for country, forms in LEGAL_FORMS_BY_COUNTRY.items():
        for legal_form in forms:
            assert LEGAL_FORM_COUNTRY[legal_form] == country
