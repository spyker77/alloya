import logging
from collections.abc import Callable

import httpx

from src.infrastructure.numbers.voximplant_call_manager import VoximplantCallManager
from src.infrastructure.numbers.voximplant_number_manager import VoximplantNumberManager
from src.infrastructure.numbers.voximplant_rental_manager import VoximplantRentalManager
from src.services.numbers import RentablePhoneNumberManager, TelephonyNumberManager, UnsupportedCountryError

logger = logging.getLogger(__name__)

_HTTP_TIMEOUT = 15.0
_voximplant_http_client_singleton: httpx.AsyncClient | None = None


def _voximplant_http_client() -> httpx.AsyncClient:
    global _voximplant_http_client_singleton
    if _voximplant_http_client_singleton is None:
        _voximplant_http_client_singleton = httpx.AsyncClient(timeout=_HTTP_TIMEOUT)
    return _voximplant_http_client_singleton


async def close_voximplant_http_client() -> None:
    global _voximplant_http_client_singleton
    if _voximplant_http_client_singleton is not None:
        await _voximplant_http_client_singleton.aclose()
        _voximplant_http_client_singleton = None
        logger.info("Voximplant HTTP client connection closed")


# Add a row to extend country coverage. Longest matching prefix wins, so a
# future "+7-7" entry beats the "+7" catch-all without changing logic below.
_COUNTRY_BYOC: dict[str, Callable[[], TelephonyNumberManager]] = {
    "+7": lambda: VoximplantNumberManager(http_client=_voximplant_http_client()),
}

# Rental routing is keyed by ISO country code (RU/KZ/BY) rather than E.164
# prefix because customers pick a country in the catalog UI before any number
# exists. Voximplant covers all three under our master account.
_COUNTRY_RENTAL: dict[str, Callable[[], RentablePhoneNumberManager]] = {
    "RU": lambda: VoximplantRentalManager(http_client=_voximplant_http_client()),
    "KZ": lambda: VoximplantRentalManager(http_client=_voximplant_http_client()),
    "BY": lambda: VoximplantRentalManager(http_client=_voximplant_http_client()),
}


def get_number_manager(e164_phone_number: str) -> TelephonyNumberManager:
    if not e164_phone_number.startswith("+"):
        raise UnsupportedCountryError(f"Phone number must be E.164 (start with +): {e164_phone_number!r}")

    for prefix in sorted(_COUNTRY_BYOC, key=len, reverse=True):
        if e164_phone_number.startswith(prefix):
            return _COUNTRY_BYOC[prefix]()

    raise UnsupportedCountryError(
        f"No telephony manager configured for prefix of {e164_phone_number!r}; "
        "add an entry in src/infrastructure/numbers/factory.py"
    )


def get_rental_manager(country_code: str) -> RentablePhoneNumberManager:
    factory = _COUNTRY_RENTAL.get(country_code.upper())
    if factory is None:
        raise UnsupportedCountryError(
            f"No rental manager configured for country {country_code!r}; "
            "add an entry in src/infrastructure/numbers/factory.py"
        )
    return factory()


def get_call_manager() -> VoximplantCallManager:
    # Voximplant is currently the only outbound call provider that uses this
    # path; Twilio has its own direct client. No country routing needed.
    return VoximplantCallManager(http_client=_voximplant_http_client())
