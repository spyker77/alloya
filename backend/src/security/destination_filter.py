from dataclasses import dataclass


@dataclass(frozen=True)
class AllowedCountry:
    prefix: str
    premium_prefixes: tuple[str, ...] = ()


# +7 covers RU + KZ + a few satellite/disputed zones (similar outbound rates).
# Mirrored in frontend src/lib/utils/destination.ts — keep in sync.
ALLOWED_COUNTRIES: tuple[AllowedCountry, ...] = (
    AllowedCountry(prefix="+7", premium_prefixes=("+7803", "+7804", "+7809")),
    AllowedCountry(prefix="+375"),
)


def looks_like_bad_destination(phone: str) -> str | None:
    matched = next((c for c in ALLOWED_COUNTRIES if phone.startswith(c.prefix)), None)
    if matched is None:
        return "country"
    if phone.startswith(matched.premium_prefixes):
        return "premium"
    return None


def allowed_country_codes_phrase() -> str:
    prefixes = [c.prefix for c in ALLOWED_COUNTRIES]
    if not prefixes:
        return ""
    if len(prefixes) == 1:
        return f"кодом {prefixes[0]}"
    return f"кодами {', '.join(prefixes)}"
