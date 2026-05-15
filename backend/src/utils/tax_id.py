from src.enums.billing import TaxIdKindEnum

# Exact digit count for each tax-id kind.
TAX_ID_DIGIT_LENGTHS: dict[TaxIdKindEnum, int] = {
    TaxIdKindEnum.INN_RU_ORG: 10,
    TaxIdKindEnum.INN_RU_IP: 12,
    TaxIdKindEnum.UNP_BY: 9,
    TaxIdKindEnum.BIN_KZ: 12,
    TaxIdKindEnum.IIN_KZ: 12,
}


def is_valid_tax_id(tax_id: str, kind: TaxIdKindEnum) -> bool:
    return tax_id.isdigit() and len(tax_id) == TAX_ID_DIGIT_LENGTHS[kind]


def is_valid_inn(inn: str) -> bool:
    return inn.isdigit() and len(inn) in (10, 12)


def is_valid_kpp(kpp: str) -> bool:
    return kpp.isdigit() and len(kpp) == 9
