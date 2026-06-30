from dataclasses import dataclass, field
from typing import Any, Protocol

from src.enums.telephony import SipTransportEnum


class NumberManagementError(Exception):
    def __init__(self, message: str = "", status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code  # provider HTTP status when the error came from a response, else None


class SipTrunkInvalidError(NumberManagementError):
    pass


class SipAuthenticationError(NumberManagementError):
    pass


class SipReachabilityError(NumberManagementError):
    pass


class UnsupportedCountryError(NumberManagementError):
    pass


class RentalCategoryUnavailableError(NumberManagementError):
    pass


class InsufficientBalanceError(Exception):
    def __init__(self, required_minor: int, available_minor: int) -> None:
        super().__init__(f"Insufficient balance: need {required_minor} kopecks, have {available_minor}")
        self.required_minor = required_minor
        self.available_minor = available_minor


@dataclass(frozen=True)
class SipTrunkSpec:
    sip_uri: str
    transport: SipTransportEnum
    e164_number: str
    auth_username: str | None = None
    auth_password: str | None = None
    register_required: bool = True
    outbound_proxy: str | None = None


@dataclass(frozen=True)
class AttachedSipTrunk:
    provider_resource_id: str
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SipTestResult:
    succeeded: bool
    reason: str | None = None
    latency_ms: int | None = None


@dataclass(frozen=True)
class RentalCategory:
    name: str
    title: str
    monthly_fee_minor: int
    setup_fee_minor: int = 0
    requires_regulation: bool = False


@dataclass(frozen=True)
class RentalRegion:
    region_id: str
    name: str
    monthly_fee_minor: int
    setup_fee_minor: int = 0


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


class TelephonyNumberManager(Protocol):
    async def attach_byoc_sip(self, spec: SipTrunkSpec) -> AttachedSipTrunk: ...

    async def detach_byoc_sip(self, attached: AttachedSipTrunk) -> None: ...

    async def test_byoc_sip(self, attached: AttachedSipTrunk) -> SipTestResult: ...


class RentablePhoneNumberManager(Protocol):
    async def list_catalog(self, country_code: str) -> RentalCatalog: ...

    async def list_regions(self, country_code: str, category_name: str) -> list[RentalRegion]: ...

    async def quote(self, spec: RentalAttachSpec) -> RentalQuote: ...

    async def attach(self, spec: RentalAttachSpec) -> AttachedRental: ...

    async def deactivate(self, attached: AttachedRental) -> None: ...

    async def list_owned(self) -> list[AttachedRental]: ...

    async def list_available(self, spec: RentalAttachSpec, limit: int = 20) -> list[AvailableNumber]: ...
