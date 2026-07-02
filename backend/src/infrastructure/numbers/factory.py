import logging
from collections.abc import Callable
from dataclasses import dataclass

import httpx

from src.infrastructure.numbers.exolve_rental_manager import ExolveRentalManager
from src.services.numbers import RentablePhoneNumberManager, UnsupportedCountryError

logger = logging.getLogger(__name__)

HTTP_TIMEOUT = 15.0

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


@dataclass(frozen=True)
class RentalRoute:
    build: Callable[[], RentablePhoneNumberManager]
    cost_source: str


COUNTRY_RENTAL: dict[str, RentalRoute] = {
    "RU": RentalRoute(lambda: ExolveRentalManager(_exolve_http_client()), "exolve"),
}

DEFAULT_RENTAL_COUNTRY = "RU"  # a phone with no country_code (legacy/underived row) routes + bills at the RU rate


def get_rental_manager(country_code: str | None) -> RentablePhoneNumberManager:
    return _rental_route(country_code).build()


def rental_cost_source_for(country_code: str | None) -> str:
    return _rental_route(country_code).cost_source


def _rental_route(country_code: str | None) -> RentalRoute:
    route = COUNTRY_RENTAL.get((country_code or DEFAULT_RENTAL_COUNTRY).upper())
    if route is None:
        raise UnsupportedCountryError(
            f"No rental manager configured for country {country_code!r}; "
            "add an entry in src/infrastructure/numbers/factory.py"
        )
    return route
