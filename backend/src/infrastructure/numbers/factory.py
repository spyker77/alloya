import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import NamedTuple

import httpx

from src.enums.telephony import TelephonyProviderEnum
from src.infrastructure.numbers.exolve_rental_manager import ExolveRentalManager
from src.infrastructure.numbers.voximplant_call_manager import VoximplantCallManager
from src.infrastructure.numbers.voximplant_number_manager import VoximplantNumberManager
from src.infrastructure.numbers.voximplant_rental_manager import VoximplantRentalManager
from src.services.numbers import RentablePhoneNumberManager, TelephonyNumberManager, UnsupportedCountryError

logger = logging.getLogger(__name__)

HTTP_TIMEOUT = 15.0

_voximplant_http_client_singleton: httpx.AsyncClient | None = None


def _voximplant_http_client() -> httpx.AsyncClient:
    global _voximplant_http_client_singleton
    if _voximplant_http_client_singleton is None:
        _voximplant_http_client_singleton = httpx.AsyncClient(timeout=HTTP_TIMEOUT)
    return _voximplant_http_client_singleton


async def close_voximplant_http_client() -> None:
    global _voximplant_http_client_singleton
    if _voximplant_http_client_singleton is not None:
        await _voximplant_http_client_singleton.aclose()
        _voximplant_http_client_singleton = None
        logger.info("Voximplant HTTP client connection closed")


_exolve_http_client_singleton: httpx.AsyncClient | None = None


def _exolve_http_client() -> httpx.AsyncClient:
    global _exolve_http_client_singleton
    if _exolve_http_client_singleton is None:
        _exolve_http_client_singleton = httpx.AsyncClient(timeout=HTTP_TIMEOUT)
    return _exolve_http_client_singleton


async def close_exolve_http_client() -> None:
    global _exolve_http_client_singleton
    if _exolve_http_client_singleton is not None:
        await _exolve_http_client_singleton.aclose()
        _exolve_http_client_singleton = None
        logger.info("Exolve HTTP client connection closed")


# Add a row to extend country coverage. Longest matching prefix wins, so a
# future "+7-7" entry beats the "+7" catch-all without changing logic below.
COUNTRY_BYOC: dict[str, Callable[[], TelephonyNumberManager]] = {
    "+7": lambda: VoximplantNumberManager(http_client=_voximplant_http_client()),
}


@dataclass(frozen=True)
class RentalRoute:
    build: Callable[[], RentablePhoneNumberManager]
    provider: TelephonyProviderEnum
    cost_source: str


class RentalProvider(NamedTuple):
    provider: TelephonyProviderEnum
    cost_source: str


COUNTRY_RENTAL: dict[str, RentalRoute] = {
    "RU": RentalRoute(lambda: ExolveRentalManager(_exolve_http_client()), TelephonyProviderEnum.LIVEKIT, "exolve"),
    "KZ": RentalRoute(
        lambda: VoximplantRentalManager(http_client=_voximplant_http_client()),
        TelephonyProviderEnum.VOXIMPLANT,
        "voximplant",
    ),
    "BY": RentalRoute(
        lambda: VoximplantRentalManager(http_client=_voximplant_http_client()),
        TelephonyProviderEnum.VOXIMPLANT,
        "voximplant",
    ),
}

DEFAULT_RENTAL_COUNTRY = "RU"  # a phone with no country_code (legacy/underived row) routes + bills at the RU rate


def get_number_manager(e164_phone_number: str) -> TelephonyNumberManager:
    if not e164_phone_number.startswith("+"):
        raise UnsupportedCountryError(f"Phone number must be E.164 (start with +): {e164_phone_number!r}")

    for prefix in sorted(COUNTRY_BYOC, key=len, reverse=True):
        if e164_phone_number.startswith(prefix):
            return COUNTRY_BYOC[prefix]()

    raise UnsupportedCountryError(
        f"No telephony manager configured for prefix of {e164_phone_number!r}; "
        "add an entry in src/infrastructure/numbers/factory.py"
    )


def get_rental_manager(country_code: str | None) -> RentablePhoneNumberManager:
    return _rental_route(country_code).build()


def rental_provider_for(country_code: str | None) -> RentalProvider:
    route = _rental_route(country_code)
    return RentalProvider(route.provider, route.cost_source)


def _rental_route(country_code: str | None) -> RentalRoute:
    route = COUNTRY_RENTAL.get((country_code or DEFAULT_RENTAL_COUNTRY).upper())
    if route is None:
        raise UnsupportedCountryError(
            f"No rental manager configured for country {country_code!r}; "
            "add an entry in src/infrastructure/numbers/factory.py"
        )
    return route


def all_rental_managers() -> list[RentablePhoneNumberManager]:
    seen: set[type] = set()
    managers: list[RentablePhoneNumberManager] = []
    for route in COUNTRY_RENTAL.values():
        mgr = route.build()
        if type(mgr) not in seen:
            seen.add(type(mgr))
            managers.append(mgr)
    return managers


def get_call_manager() -> VoximplantCallManager:
    return VoximplantCallManager(http_client=_voximplant_http_client())
