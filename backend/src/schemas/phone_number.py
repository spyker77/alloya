from datetime import datetime
from typing import Annotated, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, computed_field, model_validator

from src.enums.telephony import (
    CallSignatureStatusEnum,
    CallSignatureTypeEnum,
    PhoneNumberSourceEnum,
    PhoneNumberStatusEnum,
    SipTransportEnum,
    TelephonyProviderEnum,
)
from src.security.phone import E164_PATTERN
from src.services.numbers import sip_transport_conflicts, supports_inbound_calls

SIP_HOST_PORT = r"[A-Za-z0-9._\-]+(:\d{1,5})?"


class PhoneCapabilities(BaseModel):
    voice: bool = Field(True, description="Can make and receive voice calls")
    sms: bool = Field(False, description="Can send and receive SMS messages")


class ByocSipCreate(BaseModel):
    phone_number: str = Field(
        ...,
        min_length=8,
        max_length=16,
        pattern=E164_PATTERN,
        description="Business caller ID authorized by the customer’s carrier for outgoing calls",
    )
    sip_uri: Annotated[str, StringConstraints(strip_whitespace=True)] = Field(
        ...,
        min_length=5,
        max_length=255,
        pattern=rf"^[sS][iI][pP][sS]?:{SIP_HOST_PORT}$",
        description='SIP server URI, e.g. "sip:trunk.mts.ru:5060"',
    )
    sip_transport: SipTransportEnum = Field(
        default_factory=lambda: SipTransportEnum.UDP,
        description="Signaling transport. Defaults to TLS for sips: endpoints and UDP otherwise.",
    )
    sip_username: str | None = Field(
        None,
        max_length=255,
        description="SIP auth username. Leave empty if the carrier authorizes by source IP only.",
    )
    sip_password: str | None = Field(
        None,
        max_length=512,
        description="SIP auth password. Stored encrypted at rest.",
    )
    sip_outbound_proxy: str | None = Field(
        None,
        max_length=255,
        description="Optional address override. Outbound calls use this host instead of the primary SIP server.",
    )
    friendly_name: str | None = Field(None, max_length=255, description="Human-readable label")
    capabilities: PhoneCapabilities = Field(default_factory=PhoneCapabilities, description="Number capabilities")

    @model_validator(mode="after")
    def resolve_sip_transport(self) -> Self:
        proxy = (self.sip_outbound_proxy or "").strip()
        if proxy.lower() in ("sip:", "sips:"):
            raise ValueError("Укажите адрес сервера исходящих звонков")
        self.sip_outbound_proxy = proxy or None
        if sip_transport_conflicts(self.sip_uri, proxy, self.sip_transport):
            if "sip_transport" in self.model_fields_set:
                raise ValueError("Для адреса sips: требуется транспорт TLS")
            self.sip_transport = SipTransportEnum.TLS
        return self


class PhoneNumberUpdate(BaseModel):
    friendly_name: str | None = None
    assistant_id: UUID | None = None
    capabilities: PhoneCapabilities | None = None


class SipTestResultSchema(BaseModel):
    succeeded: bool
    reason: str | None = None


class SipPasswordRotate(BaseModel):
    sip_password: str = Field(..., max_length=512)


class PhoneNumberRentalRequest(BaseModel):
    country_code: str = Field(..., min_length=2, max_length=2, description="ISO 3166-1 alpha-2 country code (RU)")
    category_name: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="Rental category name from the provider catalog",
    )
    region_id: str = Field(..., min_length=1, max_length=32, description="Region id from the provider catalog")
    number_code: str | None = Field(
        None,
        max_length=32,
        description="Specific number to rent (browse-and-pick); omit for first available",
    )
    friendly_name: str | None = Field(None, max_length=255)
    assistant_id: UUID | None = Field(None, description="Default assistant for inbound calls")
    capabilities: PhoneCapabilities = Field(default_factory=PhoneCapabilities)


class ByocForwardingCreate(BaseModel):
    marketed_number: str = Field(
        ...,
        min_length=8,
        max_length=16,
        pattern=E164_PATTERN,
        description="Ваш номер у оператора, на который звонят клиенты (например +70001234567)",
    )
    country_code: str = Field("RU", min_length=2, max_length=2, description="ISO код страны для номера-приёмника")
    category_name: str = Field(
        "RU MOBILE",
        min_length=1,
        max_length=64,
        description="Категория приёмника из каталога (по умолчанию мобильный — самый дешёвый)",
    )
    region_id: str = Field(..., min_length=1, max_length=32, description="ID региона из каталога")
    number_code: str | None = Field(
        None,
        min_length=1,
        max_length=32,
        description="Конкретный номер-приёмник из /rental/numbers — тогда счёт совпадает с показанной ценой",
    )
    friendly_name: str | None = Field(None, max_length=255)
    assistant_id: UUID | None = Field(None, description="Ассистент для входящих звонков")


class RentalCategorySchema(BaseModel):
    name: str
    title: str
    monthly_fee_minor: int | None
    setup_fee_minor: int | None
    requires_regulation: bool


class RentalRegionSchema(BaseModel):
    region_id: str
    name: str
    monthly_fee_minor: int | None
    setup_fee_minor: int | None


class RentalCatalogResponse(BaseModel):
    country_code: str
    categories: list[RentalCategorySchema]


class AvailableNumberResponse(BaseModel):
    id: str
    phone_number: str
    monthly_fee_minor: int
    setup_fee_minor: int


class PhoneNumberResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    phone_number: str
    friendly_name: str | None
    workspace_id: UUID
    assistant_id: UUID | None
    provider: TelephonyProviderEnum
    source: PhoneNumberSourceEnum
    status: PhoneNumberStatusEnum
    capabilities: PhoneCapabilities | None
    country_code: str | None
    marketed_number: str | None
    monthly_fee_minor: int
    last_test_at: datetime | None
    last_test_result: dict | None
    next_charged_at: datetime | None
    last_charged_at: datetime | None
    suspended_until: datetime | None
    created_at: datetime
    updated_at: datetime

    sip_uri: str | None
    sip_username: str | None
    sip_transport: SipTransportEnum | None
    sip_outbound_proxy: str | None

    sip_inbound_trunk_id: str | None = Field(default=None, exclude=True)
    sip_provider_resource_id: str | None = Field(default=None, exclude=True)

    @computed_field
    @property
    def supports_inbound(self) -> bool:
        return supports_inbound_calls(self.source, self.sip_uri, self.sip_inbound_trunk_id)

    @computed_field
    @property
    def supports_outbound(self) -> bool:
        return self.source != PhoneNumberSourceEnum.BYOC_FORWARDING and (
            self.source != PhoneNumberSourceEnum.BYOC_SIP
            or (
                bool(self.sip_provider_resource_id)
                and not sip_transport_conflicts(self.sip_uri, self.sip_outbound_proxy, self.sip_transport)
            )
        )

    @computed_field
    @property
    def is_active(self) -> bool:
        return self.status == PhoneNumberStatusEnum.ACTIVE


class PhoneNumberListResponse(BaseModel):
    items: list[PhoneNumberResponse]
    total: int
    page: int
    page_size: int


class BalanceRunwayResponse(BaseModel):
    balance_minor: int
    monthly_burn_minor: int
    months_remaining: float | None
    days_remaining: int | None


class CallSignatureResponse(BaseModel):
    label: str
    type: CallSignatureTypeEnum
    status: CallSignatureStatusEnum
    mass_authorized: bool
    activated_at: datetime | None
