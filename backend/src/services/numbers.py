from dataclasses import dataclass, field
from typing import Any, Protocol

from src.enums.telephony import SipTransportEnum

# ----- Errors -----------------------------------------------------------------


class NumberManagementError(Exception):
    pass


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
    def __init__(self, *, required_minor: int, available_minor: int) -> None:
        super().__init__(f"Insufficient balance: need {required_minor} kopecks, have {available_minor}")
        self.required_minor = required_minor
        self.available_minor = available_minor


# ----- BYOC SIP DTOs ----------------------------------------------------------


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


# ----- Rental DTOs ------------------------------------------------------------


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
    regulation_address_id: str | None = None


@dataclass(frozen=True)
class AttachedRental:
    provider_resource_id: str
    e164_number: str
    monthly_fee_minor: int
    setup_fee_minor: int = 0
    extra: dict[str, Any] = field(default_factory=dict)


# ----- Manager Protocols ------------------------------------------------------


class TelephonyNumberManager(Protocol):
    async def attach_byoc_sip(self, spec: SipTrunkSpec) -> AttachedSipTrunk: ...

    async def detach_byoc_sip(self, attached: AttachedSipTrunk) -> None: ...

    async def test_byoc_sip(self, attached: AttachedSipTrunk) -> SipTestResult: ...


class RentablePhoneNumberManager(Protocol):
    async def list_catalog(self, country_code: str) -> RentalCatalog: ...

    async def list_regions(self, country_code: str, category_name: str) -> list[RentalRegion]: ...

    async def attach(self, spec: RentalAttachSpec) -> AttachedRental: ...

    async def deactivate(self, attached: AttachedRental) -> None: ...

    async def list_owned(self) -> list[AttachedRental]:
        # All numbers we currently rent on the master account. Used by the
        # orphan-detection cron to find provider-side resources with no
        # matching DB row (e.g. a saga that succeeded server-side but lost
        # the response).
        ...
