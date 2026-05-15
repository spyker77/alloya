from src.enums.billing import LegalFormEnum, TaxIdKindEnum
from src.enums.common import CountryCodeEnum

LEGAL_FORM_COUNTRY: dict[LegalFormEnum, CountryCodeEnum] = {
    LegalFormEnum.RU_LLC: CountryCodeEnum.RU,
    LegalFormEnum.RU_IP: CountryCodeEnum.RU,
    LegalFormEnum.RU_JSC: CountryCodeEnum.RU,
    LegalFormEnum.RU_NONPROFIT: CountryCodeEnum.RU,
    LegalFormEnum.BY_LLC: CountryCodeEnum.BY,
    LegalFormEnum.BY_IP: CountryCodeEnum.BY,
    LegalFormEnum.BY_UNITARY: CountryCodeEnum.BY,
    LegalFormEnum.KZ_LLP: CountryCodeEnum.KZ,
    LegalFormEnum.KZ_IP: CountryCodeEnum.KZ,
    LegalFormEnum.KZ_JSC: CountryCodeEnum.KZ,
}

LEGAL_FORMS_BY_COUNTRY: dict[CountryCodeEnum, list[LegalFormEnum]] = {
    CountryCodeEnum.RU: [
        LegalFormEnum.RU_LLC,
        LegalFormEnum.RU_IP,
        LegalFormEnum.RU_JSC,
        LegalFormEnum.RU_NONPROFIT,
    ],
    CountryCodeEnum.BY: [LegalFormEnum.BY_LLC, LegalFormEnum.BY_IP, LegalFormEnum.BY_UNITARY],
    CountryCodeEnum.KZ: [LegalFormEnum.KZ_LLP, LegalFormEnum.KZ_IP, LegalFormEnum.KZ_JSC],
}

INDIVIDUAL_LEGAL_FORMS = {LegalFormEnum.RU_IP, LegalFormEnum.BY_IP, LegalFormEnum.KZ_IP}


def is_individual(legal_form: LegalFormEnum) -> bool:
    return legal_form in INDIVIDUAL_LEGAL_FORMS


def derive_tax_id_kind(country: CountryCodeEnum, legal_form: LegalFormEnum) -> TaxIdKindEnum:
    individual = is_individual(legal_form)
    match country:
        case CountryCodeEnum.RU:
            return TaxIdKindEnum.INN_RU_IP if individual else TaxIdKindEnum.INN_RU_ORG
        case CountryCodeEnum.BY:
            return TaxIdKindEnum.UNP_BY
        case CountryCodeEnum.KZ:
            return TaxIdKindEnum.IIN_KZ if individual else TaxIdKindEnum.BIN_KZ
