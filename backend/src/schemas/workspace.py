from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, ValidationInfo, field_validator

from src.enums.billing import LegalEntityProfileStatusEnum, LegalFormEnum
from src.enums.common import CountryCodeEnum, CurrencyEnum, WorkspaceRoleEnum

# INN length rules per Russian tax law:
#   - ЮЛ (LLC / JSC / NКО) — 10 digits
#   - ИП — 12 digits (the individual's personal ИНН)
# ОГРН (ЮЛ) is 13 digits; ОГРНИП (ИП) is 15.
# КПП is assigned only to ЮЛ — ИП do not have one.
_LEGAL_FORMS_YUL = {LegalFormEnum.LLC, LegalFormEnum.JSC, LegalFormEnum.NONPROFIT}


class WorkspaceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    slug: str
    country_code: CountryCodeEnum
    billing_currency: CurrencyEnum
    created_at: datetime
    updated_at: datetime


class WorkspaceUpdateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)


class WorkspaceMemberResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: str
    workspace_role: WorkspaceRoleEnum
    created_at: datetime


class UpdateMemberRoleRequest(BaseModel):
    role: WorkspaceRoleEnum


class InviteCreateRequest(BaseModel):
    role: WorkspaceRoleEnum = WorkspaceRoleEnum.MEMBER
    expires_in_days: int = Field(7, ge=1, le=365)
    max_uses: int | None = Field(None, ge=1, le=1000)
    email: str | None = Field(None, description="Email address to send invitation to")


class InviteResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    code: str
    role: WorkspaceRoleEnum
    expires_at: datetime | None
    max_uses: int | None
    uses: int
    created_at: datetime


class AcceptInviteRequest(BaseModel):
    code: str


class TransferOwnershipRequest(BaseModel):
    user_id: UUID = Field(..., description="ID of the workspace member to transfer ownership to")


class LegalEntityProfileUpsertRequest(BaseModel):
    legal_form: LegalFormEnum
    entity_name: str = Field(..., min_length=1, max_length=500)
    inn: str = Field(..., min_length=1, max_length=20)
    kpp: str | None = Field(default=None, max_length=20)
    ogrn: str | None = Field(default=None, max_length=20)
    legal_address: str = Field(..., min_length=1)
    contact_email: EmailStr
    contact_name: str | None = Field(default=None, max_length=255)
    contact_phone: str | None = Field(default=None, max_length=32)

    @field_validator("legal_address", "entity_name")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()

    @field_validator("inn", mode="after")
    @classmethod
    def _validate_inn(cls, v: str, info: ValidationInfo) -> str:
        stripped = v.strip()
        if not stripped.isdigit():
            raise ValueError("ИНН должен содержать только цифры")
        legal_form = info.data.get("legal_form")
        if legal_form in _LEGAL_FORMS_YUL and len(stripped) != 10:
            raise ValueError("ИНН для ЮЛ должен содержать ровно 10 цифр")
        if legal_form == LegalFormEnum.IP and len(stripped) != 12:
            raise ValueError("ИНН для ИП должен содержать ровно 12 цифр")
        return stripped

    @field_validator("kpp", mode="after")
    @classmethod
    def _validate_kpp(cls, v: str | None, info: ValidationInfo) -> str | None:
        stripped = v.strip() if v else ""
        legal_form = info.data.get("legal_form")
        if legal_form in _LEGAL_FORMS_YUL:
            if not stripped:
                raise ValueError("КПП обязателен для ЮЛ")
            if not stripped.isdigit():
                raise ValueError("КПП должен содержать только цифры")
            if len(stripped) != 9:
                raise ValueError("КПП должен содержать ровно 9 цифр")
            return stripped
        # ИП: КПП must be absent
        if stripped:
            raise ValueError("У ИП нет КПП — оставьте поле пустым")
        return None

    @field_validator("ogrn", mode="after")
    @classmethod
    def _validate_ogrn(cls, v: str | None, info: ValidationInfo) -> str | None:
        stripped = v.strip() if v else ""
        if not stripped:
            return None
        if not stripped.isdigit():
            raise ValueError("ОГРН должен содержать только цифры")
        legal_form = info.data.get("legal_form")
        if legal_form in _LEGAL_FORMS_YUL and len(stripped) != 13:
            raise ValueError("ОГРН для ЮЛ должен содержать ровно 13 цифр")
        if legal_form == LegalFormEnum.IP and len(stripped) != 15:
            raise ValueError("ОГРНИП должен содержать ровно 15 цифр")
        return stripped


class LegalEntityProfileResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    legal_form: LegalFormEnum
    entity_name: str
    inn: str
    kpp: str | None
    ogrn: str | None
    legal_address: str
    contact_email: str
    contact_name: str | None
    contact_phone: str | None
    status: LegalEntityProfileStatusEnum
    invoice_requested_at: datetime | None
    invoice_number: str | None
    invoiced_at: datetime | None
    created_at: datetime
    updated_at: datetime
