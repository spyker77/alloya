import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from src.enums.telephony import PhoneNumberSourceEnum, SipTransportEnum

SECURE_SIP_SCHEME = re.compile(r"^[\s\x1c-\x1f]*[sS][iI][pP][sS]:")


def sip_transport_conflicts(uri: str | None, proxy: str | None, transport: SipTransportEnum | None) -> bool:
    return transport != SipTransportEnum.TLS and any(SECURE_SIP_SCHEME.match(value or "") for value in (uri, proxy))


def supports_inbound_calls(source: PhoneNumberSourceEnum, sip_uri: str | None, inbound_trunk_id: str | None) -> bool:
    return source != PhoneNumberSourceEnum.BYOC_SIP or not sip_uri or bool(inbound_trunk_id)


class NumberManagementError(Exception):
    def __init__(self, message: str = "", status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class SipAuthenticationError(NumberManagementError):
    pass


class SipReachabilityError(NumberManagementError):
    pass


class NumberRequestError(Exception):
    pass


class PhoneNumberAlreadyRegistered(NumberRequestError):
    pass


class InboundAssignmentUnavailable(NumberRequestError):
    pass


class UnsupportedCountryError(NumberRequestError):
    pass


class RentalCategoryUnavailableError(NumberRequestError):
    pass


class RentalRegionNotFoundError(NumberRequestError):
    pass


class PlatformNumberProtectedError(Exception):
    pass


class SipInventoryUnavailable(Exception):
    pass


class SipRouteChangedError(Exception):
    pass


class PhoneNumberProvisioningError(Exception):
    pass


class InsufficientBalanceError(Exception):
    def __init__(self, required_minor: int, available_minor: int) -> None:
        super().__init__(f"Insufficient balance: need {required_minor} kopecks, have {available_minor}")
        self.required_minor = required_minor
        self.available_minor = available_minor


@dataclass(frozen=True)
class SipTestResult:
    succeeded: bool
    reason: str | None = None


@dataclass(frozen=True)
class RentalCategory:
    name: str
    title: str
    monthly_fee_minor: int | None
    setup_fee_minor: int | None = None
    requires_regulation: bool = False


@dataclass(frozen=True)
class RentalRegion:
    region_id: str
    name: str
    monthly_fee_minor: int | None
    setup_fee_minor: int | None = None


@dataclass(frozen=True)
class RentalCatalog:
    country_code: str
    categories: list[RentalCategory]


@dataclass(frozen=True)
class RentalAttachSpec:
    country_code: str
    category_name: str
    region_id: str
    number_code: str | None = None


@dataclass(frozen=True)
class AttachedRental:
    provider_resource_id: str
    e164_number: str
    monthly_fee_minor: int
    setup_fee_minor: int = 0
    extra: dict[str, Any] = field(default_factory=dict)


class RentalAcquiredUnrouted(NumberManagementError):
    def __init__(self, attached: AttachedRental, message: str) -> None:
        super().__init__(message)
        self.attached = attached


@dataclass(frozen=True)
class RentalQuote:
    monthly_fee_minor: int
    setup_fee_minor: int = 0


@dataclass(frozen=True)
class AvailableNumber:
    number_code: str
    e164_number: str
    monthly_fee_minor: int
    setup_fee_minor: int = 0


class RentablePhoneNumberManager(Protocol):
    async def list_catalog(self, country_code: str) -> RentalCatalog: ...

    async def list_regions(self, country_code: str, category_name: str) -> list[RentalRegion]: ...

    async def quote(self, spec: RentalAttachSpec) -> RentalQuote: ...

    async def attach(self, spec: RentalAttachSpec) -> AttachedRental: ...

    async def ensure_forwarding(self, attached: AttachedRental) -> None: ...

    async def list_available(self, spec: RentalAttachSpec, limit: int = 20) -> list[AvailableNumber]: ...
