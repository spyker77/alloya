import re
from dataclasses import dataclass

from src.security.phone import E164_PATTERN


@dataclass(frozen=True)
class AllowedCountry:
    prefix: str
    premium_prefixes: tuple[str, ...] = ()


ALLOWED_COUNTRIES: tuple[AllowedCountry, ...] = (
    AllowedCountry(prefix="+7", premium_prefixes=("+7803", "+7804", "+7809")),
    AllowedCountry(prefix="+375"),
)

E164 = re.compile(E164_PATTERN)


def looks_like_bad_destination(phone: str) -> str | None:
    if not E164.match(phone):
        return "country"
    matched = next((c for c in ALLOWED_COUNTRIES if phone.startswith(c.prefix)), None)
    if matched is None:
        return "country"
    if phone.startswith(matched.premium_prefixes):
        return "premium"
    return None


def allowed_country_codes_list() -> str:
    return ", ".join(c.prefix for c in ALLOWED_COUNTRIES)


def allowed_country_codes_phrase() -> str:
    prefixes = [c.prefix for c in ALLOWED_COUNTRIES]
    if not prefixes:
        return ""
    if len(prefixes) == 1:
        return f"кодом {prefixes[0]}"
    return f"кодами {allowed_country_codes_list()}"
