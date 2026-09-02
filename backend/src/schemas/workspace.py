from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, ValidationInfo, field_validator

from src.enums.billing import BillingIntervalEnum, LegalEntityProfileStatusEnum, LegalFormEnum, TaxIdKindEnum
from src.enums.common import CountryCodeEnum, CurrencyEnum, WorkspaceRoleEnum
from src.utils.legal_forms import LEGAL_FORM_COUNTRY, derive_tax_id_kind, is_individual
from src.utils.tax_id import TAX_ID_DIGIT_LENGTHS, is_valid_tax_id

INN_PATTERN = r"^\d{10}(\d{2})?$"


class WorkspaceSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    slug: str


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


class WorkspaceCreateRequest(BaseModel):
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
    tax_id: str = Field(..., min_length=1, max_length=20)
    kpp: str | None = Field(default=None, max_length=32)  # RU orgs only; length enforced post-strip
    ogrn: str | None = Field(default=None, max_length=32)  # RU only; length enforced post-strip
    legal_address: str = Field(..., min_length=1)
    contact_email: EmailStr
    contact_name: str | None = Field(default=None, max_length=255)
    contact_phone: str | None = Field(default=None, max_length=32)

    @field_validator("legal_address", "entity_name")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()

    @field_validator("tax_id", mode="after")
    @classmethod
    def _validate_tax_id(cls, v: str, info: ValidationInfo) -> str:
        stripped = v.strip()
        legal_form = info.data.get("legal_form")
        if legal_form is None:
            return stripped  # legal_form failed its own validation — surface that error instead
        kind = derive_tax_id_kind(LEGAL_FORM_COUNTRY[legal_form], legal_form)
        if not is_valid_tax_id(stripped, kind):
            raise ValueError(f"Налоговый ID должен содержать ровно {TAX_ID_DIGIT_LENGTHS[kind]} цифр")
        return stripped

    @field_validator("kpp", mode="after")
    @classmethod
    def _validate_kpp(cls, v: str | None, info: ValidationInfo) -> str | None:
        stripped = v.strip() if v else ""
        legal_form = info.data.get("legal_form")
        if legal_form is None:
            return stripped or None
        # KPP exists only for RU organisations.
        if LEGAL_FORM_COUNTRY[legal_form] != CountryCodeEnum.RU or is_individual(legal_form):
            if stripped:
                raise ValueError("КПП применим только для российских юридических лиц")
            return None
        if not stripped:
            raise ValueError("КПП обязателен для российского юридического лица")
        if not (stripped.isdigit() and len(stripped) == 9):
            raise ValueError("КПП должен содержать ровно 9 цифр")
        return stripped

    @field_validator("ogrn", mode="after")
    @classmethod
    def _validate_ogrn(cls, v: str | None, info: ValidationInfo) -> str | None:
        stripped = v.strip() if v else ""
        legal_form = info.data.get("legal_form")
        if legal_form is None:
            return stripped or None
        # ОГРН/ОГРНИП exists only in the RU registry.
        if LEGAL_FORM_COUNTRY[legal_form] != CountryCodeEnum.RU:
            if stripped:
                raise ValueError("ОГРН применим только для РФ")
            return None
        if not stripped:
            return None  # optional even for RU
        if not stripped.isdigit():
            raise ValueError("ОГРН должен содержать только цифры")
        expected = 15 if is_individual(legal_form) else 13
        if len(stripped) != expected:
            label = "ОГРНИП" if is_individual(legal_form) else "ОГРН"
            raise ValueError(f"{label} должен содержать ровно {expected} цифр")
        return stripped


class LegalEntityProfileResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    legal_form: LegalFormEnum
    entity_name: str
    tax_id: str
    tax_id_kind: TaxIdKindEnum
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
    invoice_pdf_url: str | None = None
    invoice_cabinet_url: str | None = None
    created_at: datetime
    updated_at: datetime


class RequestInvoiceRequest(BaseModel):
    plan_id: UUID | None = None
    billing_interval: BillingIntervalEnum = BillingIntervalEnum.MONTHLY


class SbpPaymentRequest(BaseModel):
    plan_id: UUID
    billing_interval: BillingIntervalEnum = BillingIntervalEnum.MONTHLY


class SbpPaymentResponse(BaseModel):
    payment_id: UUID
    qr_id: str
    deeplink: str
    amount: int
    expires_in_seconds: int = 86400


class LegalEntityLookupRequest(BaseModel):
    inn: str = Field(..., min_length=10, max_length=12, pattern=INN_PATTERN)


class LegalEntityLookupResponse(BaseModel):
    found: bool
    legal_form: LegalFormEnum | None = None
    entity_name: str | None = None
    tax_id: str | None = None
    kpp: str | None = None
    ogrn: str | None = None
    legal_address: str | None = None
    state_status: str | None = None
