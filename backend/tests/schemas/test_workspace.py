import pytest
from pydantic import ValidationError
from sqlalchemy import select

from src.enums.billing import LegalFormEnum
from src.enums.common import CountryCodeEnum
from src.models.workspace import Workspace
from src.schemas.workspace import LegalEntityProfileUpsertRequest, WorkspaceResponse

_VALID_YUL_BASE = {
    "entity_name": "ООО «Ромашка»",
    "inn": "7707083893",
    "kpp": "770701001",
    "ogrn": "1027700132195",
    "legal_address": "г. Москва, ул. Тверская, д. 1",
    "contact_email": "billing@romashka.ru",
}

_VALID_IP_BASE = {
    "entity_name": "ИП Иванов Иван Иванович",
    "inn": "500100732259",
    "kpp": None,
    "ogrn": "304500116000157",
    "legal_address": "г. Москва, ул. Ленина, д. 1",
    "contact_email": "ivan@example.ru",
}


def _yul_payload(**overrides) -> dict:
    return {"legal_form": LegalFormEnum.LLC, **_VALID_YUL_BASE, **overrides}


def _ip_payload(**overrides) -> dict:
    return {"legal_form": LegalFormEnum.IP, **_VALID_IP_BASE, **overrides}


@pytest.mark.parametrize(
    "legal_form",
    [LegalFormEnum.LLC, LegalFormEnum.JSC, LegalFormEnum.NONPROFIT],
    ids=["llc", "jsc", "nonprofit"],
)
def test_valid_yul_profile(legal_form):
    request = LegalEntityProfileUpsertRequest(**_yul_payload(legal_form=legal_form))
    assert request.legal_form == legal_form
    assert request.inn == "7707083893"
    assert request.kpp == "770701001"
    assert request.ogrn == "1027700132195"


def test_valid_ip_profile():
    request = LegalEntityProfileUpsertRequest(**_ip_payload())
    assert request.legal_form == LegalFormEnum.IP
    assert request.inn == "500100732259"
    assert request.kpp is None
    assert request.ogrn == "304500116000157"


def test_ogrn_is_optional_for_yul():
    request = LegalEntityProfileUpsertRequest(**_yul_payload(ogrn=None))
    assert request.ogrn is None


def test_ogrn_is_optional_for_ip():
    request = LegalEntityProfileUpsertRequest(**_ip_payload(ogrn=None))
    assert request.ogrn is None


def test_ogrn_empty_string_treated_as_none():
    request = LegalEntityProfileUpsertRequest(**_yul_payload(ogrn=""))
    assert request.ogrn is None


def test_strips_whitespace_from_text_fields():
    request = LegalEntityProfileUpsertRequest(
        **_yul_payload(entity_name="  ООО «Пробел»  ", legal_address="  г. Москва  ")
    )
    assert request.entity_name == "ООО «Пробел»"
    assert request.legal_address == "г. Москва"


def test_strips_whitespace_from_numeric_fields():
    request = LegalEntityProfileUpsertRequest(
        **_yul_payload(inn=" 7707083893 ", kpp=" 770701001 ", ogrn=" 1027700132195 ")
    )
    assert request.inn == "7707083893"
    assert request.kpp == "770701001"
    assert request.ogrn == "1027700132195"


def test_optional_contact_fields_default_to_none():
    request = LegalEntityProfileUpsertRequest(**_yul_payload())
    assert request.contact_name is None
    assert request.contact_phone is None


def test_inn_must_be_numeric():
    with pytest.raises(ValidationError) as exc_info:
        LegalEntityProfileUpsertRequest(**_yul_payload(inn="77070838XX"))
    msg = str(exc_info.value)
    assert "ИНН должен содержать только цифры" in msg


@pytest.mark.parametrize(
    "legal_form",
    [LegalFormEnum.LLC, LegalFormEnum.JSC, LegalFormEnum.NONPROFIT],
    ids=["llc", "jsc", "nonprofit"],
)
def test_inn_yul_must_be_ten_digits(legal_form):
    with pytest.raises(ValidationError) as exc_info:
        LegalEntityProfileUpsertRequest(**_yul_payload(legal_form=legal_form, inn="500100732259"))
    assert "ИНН для ЮЛ должен содержать ровно 10 цифр" in str(exc_info.value)


def test_inn_ip_must_be_twelve_digits():
    with pytest.raises(ValidationError) as exc_info:
        LegalEntityProfileUpsertRequest(**_ip_payload(inn="7707083893"))
    assert "ИНН для ИП должен содержать ровно 12 цифр" in str(exc_info.value)


def test_inn_yul_rejects_nine_digits():
    with pytest.raises(ValidationError) as exc_info:
        LegalEntityProfileUpsertRequest(**_yul_payload(inn="123456789"))
    assert "ИНН для ЮЛ должен содержать ровно 10 цифр" in str(exc_info.value)


def test_inn_ip_rejects_ten_digits():
    with pytest.raises(ValidationError) as exc_info:
        LegalEntityProfileUpsertRequest(**_ip_payload(inn="7707083893"))
    assert "ИНН для ИП должен содержать ровно 12 цифр" in str(exc_info.value)


def test_kpp_required_for_yul():
    with pytest.raises(ValidationError) as exc_info:
        LegalEntityProfileUpsertRequest(**_yul_payload(kpp=None))
    assert "КПП обязателен для ЮЛ" in str(exc_info.value)


def test_kpp_empty_string_rejected_for_yul():
    with pytest.raises(ValidationError) as exc_info:
        LegalEntityProfileUpsertRequest(**_yul_payload(kpp="   "))
    assert "КПП обязателен для ЮЛ" in str(exc_info.value)


def test_kpp_must_be_numeric_for_yul():
    with pytest.raises(ValidationError) as exc_info:
        LegalEntityProfileUpsertRequest(**_yul_payload(kpp="77070100X"))
    assert "КПП должен содержать только цифры" in str(exc_info.value)


def test_kpp_must_be_nine_digits_for_yul():
    with pytest.raises(ValidationError) as exc_info:
        LegalEntityProfileUpsertRequest(**_yul_payload(kpp="12345"))
    assert "КПП должен содержать ровно 9 цифр" in str(exc_info.value)


def test_kpp_forbidden_for_ip():
    with pytest.raises(ValidationError) as exc_info:
        LegalEntityProfileUpsertRequest(**_ip_payload(kpp="770701001"))
    assert "У ИП нет КПП" in str(exc_info.value)


def test_ogrn_must_be_numeric():
    with pytest.raises(ValidationError) as exc_info:
        LegalEntityProfileUpsertRequest(**_yul_payload(ogrn="102770013XXXX"))
    assert "ОГРН должен содержать только цифры" in str(exc_info.value)


@pytest.mark.parametrize(
    "legal_form",
    [LegalFormEnum.LLC, LegalFormEnum.JSC, LegalFormEnum.NONPROFIT],
    ids=["llc", "jsc", "nonprofit"],
)
def test_ogrn_yul_must_be_thirteen_digits(legal_form):
    with pytest.raises(ValidationError) as exc_info:
        LegalEntityProfileUpsertRequest(**_yul_payload(legal_form=legal_form, ogrn="304500116000157"))
    assert "ОГРН для ЮЛ должен содержать ровно 13 цифр" in str(exc_info.value)


def test_ogrn_ip_must_be_fifteen_digits():
    with pytest.raises(ValidationError) as exc_info:
        LegalEntityProfileUpsertRequest(**_ip_payload(ogrn="1027700132195"))
    assert "ОГРНИП должен содержать ровно 15 цифр" in str(exc_info.value)


def test_entity_name_required():
    with pytest.raises(ValidationError):
        LegalEntityProfileUpsertRequest(**_yul_payload(entity_name=""))


def test_legal_address_required():
    with pytest.raises(ValidationError):
        LegalEntityProfileUpsertRequest(**_yul_payload(legal_address=""))


def test_contact_email_must_be_valid():
    with pytest.raises(ValidationError):
        LegalEntityProfileUpsertRequest(**_yul_payload(contact_email="not-an-email"))


def test_legal_form_required():
    payload = _yul_payload()
    del payload["legal_form"]
    with pytest.raises(ValidationError):
        LegalEntityProfileUpsertRequest(**payload)


# Workspace.country_code tests — covers the contract that drives payment
# provider selection, tax-ID schema, default currency, and compliance
# citation. RU is the launch default and must stay implicit.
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
    with pytest.raises(ValidationError) as exc:
        WorkspaceResponse(
            id="00000000-0000-0000-0000-000000000001",
            name="x",
            slug="x",
            country_code="DE",
            billing_currency="EUR",
            created_at="2026-04-28T00:00:00Z",
            updated_at="2026-04-28T00:00:00Z",
        )
    assert "country_code" in str(exc.value)
