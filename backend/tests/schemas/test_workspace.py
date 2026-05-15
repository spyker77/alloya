import pytest
from pydantic import ValidationError
from sqlalchemy import select

from src.enums.billing import LegalFormEnum
from src.enums.common import CountryCodeEnum
from src.models.workspace import Workspace
from src.schemas.workspace import LegalEntityProfileUpsertRequest, WorkspaceResponse

RU_ORG_BASE = {
    "entity_name": "ООО «Ромашка»",
    "tax_id": "7707083893",
    "kpp": "770701001",
    "ogrn": "1027700132195",
    "legal_address": "г. Москва, ул. Тверская, д. 1",
    "contact_email": "billing@romashka.ru",
}

RU_IP_BASE = {
    "entity_name": "ИП Иванов Иван Иванович",
    "tax_id": "500100732259",
    "kpp": None,
    "ogrn": "304500116000157",
    "legal_address": "г. Москва, ул. Ленина, д. 1",
    "contact_email": "ivan@example.ru",
}

BY_BASE = {
    "legal_form": LegalFormEnum.BY_LLC,
    "entity_name": "ООО Ромашка",
    "tax_id": "123456789",
    "legal_address": "г. Минск, пр. Незалежнасцi, д. 1",
    "contact_email": "billing@romashka.by",
}

KZ_BASE = {
    "legal_form": LegalFormEnum.KZ_LLP,
    "entity_name": "ТОО Ромашка",
    "tax_id": "123456789012",
    "legal_address": "г. Алматы, ул. Абая, д. 1",
    "contact_email": "billing@romashka.kz",
}


def _ru_org_payload(**overrides) -> dict:
    return {"legal_form": LegalFormEnum.RU_LLC, **RU_ORG_BASE, **overrides}


def _ru_ip_payload(**overrides) -> dict:
    return {"legal_form": LegalFormEnum.RU_IP, **RU_IP_BASE, **overrides}


@pytest.mark.parametrize(
    "legal_form",
    [LegalFormEnum.RU_LLC, LegalFormEnum.RU_JSC, LegalFormEnum.RU_NONPROFIT],
    ids=["ru_llc", "ru_jsc", "ru_nonprofit"],
)
def test_valid_ru_org_profile(legal_form):
    request = LegalEntityProfileUpsertRequest(**_ru_org_payload(legal_form=legal_form))
    assert request.legal_form == legal_form
    assert request.tax_id == "7707083893"
    assert request.kpp == "770701001"
    assert request.ogrn == "1027700132195"


def test_valid_ru_ip_profile():
    request = LegalEntityProfileUpsertRequest(**_ru_ip_payload())
    assert request.legal_form == LegalFormEnum.RU_IP
    assert request.tax_id == "500100732259"
    assert request.kpp is None
    assert request.ogrn == "304500116000157"


def test_valid_by_profile():
    request = LegalEntityProfileUpsertRequest(**BY_BASE)
    assert request.legal_form == LegalFormEnum.BY_LLC
    assert request.tax_id == "123456789"
    assert request.kpp is None
    assert request.ogrn is None


def test_valid_kz_profile():
    request = LegalEntityProfileUpsertRequest(**KZ_BASE)
    assert request.legal_form == LegalFormEnum.KZ_LLP
    assert request.tax_id == "123456789012"
    assert request.kpp is None
    assert request.ogrn is None


def test_ogrn_is_optional_for_ru_org():
    request = LegalEntityProfileUpsertRequest(**_ru_org_payload(ogrn=None))
    assert request.ogrn is None


def test_ogrn_is_optional_for_ru_ip():
    request = LegalEntityProfileUpsertRequest(**_ru_ip_payload(ogrn=None))
    assert request.ogrn is None


def test_ogrn_empty_string_treated_as_none():
    request = LegalEntityProfileUpsertRequest(**_ru_org_payload(ogrn=""))
    assert request.ogrn is None


def test_strips_whitespace_from_text_fields():
    request = LegalEntityProfileUpsertRequest(
        **_ru_org_payload(entity_name="  ООО «Пробел»  ", legal_address="  г. Москва  ")
    )
    assert request.entity_name == "ООО «Пробел»"
    assert request.legal_address == "г. Москва"


def test_strips_whitespace_from_numeric_fields():
    request = LegalEntityProfileUpsertRequest(
        **_ru_org_payload(tax_id=" 7707083893 ", kpp=" 770701001 ", ogrn=" 1027700132195 ")
    )
    assert request.tax_id == "7707083893"
    assert request.kpp == "770701001"
    assert request.ogrn == "1027700132195"


def test_optional_contact_fields_default_to_none():
    request = LegalEntityProfileUpsertRequest(**_ru_org_payload())
    assert request.contact_name is None
    assert request.contact_phone is None


@pytest.mark.parametrize(
    "legal_form",
    [LegalFormEnum.RU_LLC, LegalFormEnum.RU_JSC, LegalFormEnum.RU_NONPROFIT],
    ids=["ru_llc", "ru_jsc", "ru_nonprofit"],
)
def test_tax_id_ru_org_must_be_ten_digits(legal_form):
    with pytest.raises(ValidationError) as exc_info:
        LegalEntityProfileUpsertRequest(**_ru_org_payload(legal_form=legal_form, tax_id="500100732259"))
    assert "Налоговый ID должен содержать ровно 10 цифр" in str(exc_info.value)


def test_tax_id_ru_org_rejects_non_numeric():
    with pytest.raises(ValidationError) as exc_info:
        LegalEntityProfileUpsertRequest(**_ru_org_payload(tax_id="77070838XX"))
    assert "Налоговый ID должен содержать ровно 10 цифр" in str(exc_info.value)


def test_tax_id_ru_ip_must_be_twelve_digits():
    with pytest.raises(ValidationError) as exc_info:
        LegalEntityProfileUpsertRequest(**_ru_ip_payload(tax_id="7707083893"))
    assert "Налоговый ID должен содержать ровно 12 цифр" in str(exc_info.value)


def test_tax_id_by_must_be_nine_digits():
    with pytest.raises(ValidationError) as exc_info:
        LegalEntityProfileUpsertRequest(**{**BY_BASE, "tax_id": "12345678"})
    assert "Налоговый ID должен содержать ровно 9 цифр" in str(exc_info.value)


def test_tax_id_kz_must_be_twelve_digits():
    with pytest.raises(ValidationError) as exc_info:
        LegalEntityProfileUpsertRequest(**{**KZ_BASE, "tax_id": "1234"})
    assert "Налоговый ID должен содержать ровно 12 цифр" in str(exc_info.value)


def test_kpp_required_for_ru_org():
    with pytest.raises(ValidationError) as exc_info:
        LegalEntityProfileUpsertRequest(**_ru_org_payload(kpp=None))
    assert "КПП обязателен для российского юридического лица" in str(exc_info.value)


def test_kpp_empty_string_rejected_for_ru_org():
    with pytest.raises(ValidationError) as exc_info:
        LegalEntityProfileUpsertRequest(**_ru_org_payload(kpp="   "))
    assert "КПП обязателен для российского юридического лица" in str(exc_info.value)


def test_kpp_must_be_nine_digits_for_ru_org():
    with pytest.raises(ValidationError) as exc_info:
        LegalEntityProfileUpsertRequest(**_ru_org_payload(kpp="12345"))
    assert "КПП должен содержать ровно 9 цифр" in str(exc_info.value)


def test_kpp_forbidden_for_ru_ip():
    with pytest.raises(ValidationError) as exc_info:
        LegalEntityProfileUpsertRequest(**_ru_ip_payload(kpp="770701001"))
    assert "КПП применим только для российских юридических лиц" in str(exc_info.value)


def test_kpp_forbidden_for_non_ru():
    with pytest.raises(ValidationError) as exc_info:
        LegalEntityProfileUpsertRequest(**{**BY_BASE, "kpp": "770701001"})
    assert "КПП применим только для российских юридических лиц" in str(exc_info.value)


def test_ogrn_must_be_numeric_for_ru():
    with pytest.raises(ValidationError) as exc_info:
        LegalEntityProfileUpsertRequest(**_ru_org_payload(ogrn="102770013XXXX"))
    assert "ОГРН должен содержать только цифры" in str(exc_info.value)


@pytest.mark.parametrize(
    "legal_form",
    [LegalFormEnum.RU_LLC, LegalFormEnum.RU_JSC, LegalFormEnum.RU_NONPROFIT],
    ids=["ru_llc", "ru_jsc", "ru_nonprofit"],
)
def test_ogrn_ru_org_must_be_thirteen_digits(legal_form):
    with pytest.raises(ValidationError) as exc_info:
        LegalEntityProfileUpsertRequest(**_ru_org_payload(legal_form=legal_form, ogrn="304500116000157"))
    assert "ОГРН должен содержать ровно 13 цифр" in str(exc_info.value)


def test_ogrn_ru_ip_must_be_fifteen_digits():
    with pytest.raises(ValidationError) as exc_info:
        LegalEntityProfileUpsertRequest(**_ru_ip_payload(ogrn="1027700132195"))
    assert "ОГРНИП должен содержать ровно 15 цифр" in str(exc_info.value)


def test_ogrn_forbidden_for_non_ru():
    with pytest.raises(ValidationError) as exc_info:
        LegalEntityProfileUpsertRequest(**{**BY_BASE, "ogrn": "1027700132195"})
    assert "ОГРН применим только для РФ" in str(exc_info.value)


def test_entity_name_required():
    with pytest.raises(ValidationError):
        LegalEntityProfileUpsertRequest(**_ru_org_payload(entity_name=""))


def test_tax_id_required():
    payload = _ru_org_payload()
    del payload["tax_id"]
    with pytest.raises(ValidationError):
        LegalEntityProfileUpsertRequest(**payload)


def test_legal_address_required():
    with pytest.raises(ValidationError):
        LegalEntityProfileUpsertRequest(**_ru_org_payload(legal_address=""))


def test_contact_email_must_be_valid():
    with pytest.raises(ValidationError):
        LegalEntityProfileUpsertRequest(**_ru_org_payload(contact_email="not-an-email"))


def test_legal_form_required():
    payload = _ru_org_payload()
    del payload["legal_form"]
    with pytest.raises(ValidationError):
        LegalEntityProfileUpsertRequest(**payload)


@pytest.mark.parametrize("country_code", list(CountryCodeEnum))
async def test_country_code_round_trips_for_every_supported_value(db_session, country_code):
    workspace = Workspace(
        name=f"Test {country_code.value}",
        slug=f"test-cc-{country_code.value.lower()}",
        country_code=country_code,
    )
    db_session.add(workspace)
    await db_session.flush()
    fetched = (await db_session.execute(select(Workspace).where(Workspace.id == workspace.id))).scalar_one()
    assert fetched.country_code == country_code


async def test_country_code_defaults_to_ru_when_unspecified(db_session):
    workspace = Workspace(name="Default CC", slug="test-cc-default")
    db_session.add(workspace)
    await db_session.flush()
    await db_session.refresh(workspace)
    assert workspace.country_code == CountryCodeEnum.RU


def test_workspace_response_serialises_country_code():
    payload = WorkspaceResponse(
        id="00000000-0000-0000-0000-000000000001",
        name="x",
        slug="x",
        country_code=CountryCodeEnum.BY,
        billing_currency="BYN",
        created_at="2026-04-28T00:00:00Z",
        updated_at="2026-04-28T00:00:00Z",
    )
    assert payload.model_dump(mode="json")["country_code"] == "BY"


def test_workspace_response_rejects_unsupported_country_code():
    with pytest.raises(ValidationError) as e:
        WorkspaceResponse(
            id="00000000-0000-0000-0000-000000000001",
            name="x",
            slug="x",
            country_code="DE",
            billing_currency="EUR",
            created_at="2026-04-28T00:00:00Z",
            updated_at="2026-04-28T00:00:00Z",
        )
    assert "country_code" in str(e.value)
