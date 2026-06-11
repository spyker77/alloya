import pytest

from src.security.destination_filter import (
    ALLOWED_COUNTRIES,
    AllowedCountry,
    allowed_country_codes_phrase,
    looks_like_bad_destination,
)


@pytest.mark.parametrize(
    "phone",
    [
        # RU mobile (+79xx)
        "+79991234567",  # MTS / common
        "+79161234567",  # Moscow MegaFon
        "+79261234567",  # Beeline
        # RU regional landlines
        "+74951234567",  # Moscow
        "+78121234567",  # St. Petersburg
        "+73831234567",  # Novosibirsk
        # RU toll-free / shared
        "+78001234567",  # toll-free 800 (cost on receiver — fine to call)
        "+78801234567",  # shared 880 range
        # Kazakhstan (shares +7 country code)
        "+77011234567",  # KZ mobile
        "+77471234567",  # KZ Almaty
        # Belarus
        "+375291234567",  # BY mobile A1
        "+375331234567",  # BY mobile MTS
        "+375171234567",  # BY Minsk landline
    ],
)
def test_allows_supported_destinations(phone: str):
    assert looks_like_bad_destination(phone) is None


@pytest.mark.parametrize(
    "phone",
    [
        "+78031234567",  # RU paid information service
        "+78041234567",  # RU paid international card calls
        "+78091234567",  # RU paid info (commonly abused for premium scams)
        "+7803000000",  # boundary — exact prefix
        "+78099999999",  # max-length-ish
    ],
)
def test_blocks_ru_premium_prefixes(phone: str):
    assert looks_like_bad_destination(phone) == "premium"


@pytest.mark.parametrize(
    "phone",
    [
        "+972541234567",  # Israel — exactly the German→Israeli incident pattern
        "+491701234567",  # Germany
        "+14155551234",  # USA
        "+447400123456",  # UK
        "+380441234567",  # Ukraine
        "+861012345678",  # China
        "+881623432333",  # Iridium satellite (very expensive)
        "+88224001234",  # International Networks (premium, very expensive)
        "+8835100123456",  # International Networks group 3
        "+12025550100",  # USA Washington DC
        "+33123456789",  # France
        "+819012345678",  # Japan mobile
    ],
)
def test_blocks_country_outside_allowlist(phone: str):
    assert looks_like_bad_destination(phone) == "country"


def test_country_check_returns_country_not_premium_for_non_allowed_zone():
    assert looks_like_bad_destination("+9728031234") == "country"


def test_premium_check_runs_within_allowed_country():
    assert looks_like_bad_destination("+78031234567") == "premium"


def test_belarus_does_not_trigger_ru_premium_check():
    assert looks_like_bad_destination("+3758031234567") is None


def test_only_one_digit_after_plus7_does_not_falsely_match_premium():
    assert looks_like_bad_destination("+78001000000") is None


def test_empty_string_blocked_as_country():
    assert looks_like_bad_destination("") == "country"


def test_no_plus_prefix_blocked_as_country():
    assert looks_like_bad_destination("79991234567") == "country"


@pytest.mark.parametrize(
    "phone",
    [
        "+7 803 123 4567",  # spaced premium — slipped past the prefix check (fail-open) before the E164 guard
        "+7803abc4567",  # letters
        "+7-803-1234567",  # punctuation
        "+700123",  # too short for E164
    ],
)
def test_malformed_non_e164_fails_closed(phone: str):
    assert looks_like_bad_destination(phone) == "country"


def test_phrase_matches_current_allowlist():
    assert allowed_country_codes_phrase() == "кодами +7, +375"


@pytest.mark.parametrize(
    "prefixes,expected",
    [
        ([], ""),
        (["+7"], "кодом +7"),
        (["+7", "+375"], "кодами +7, +375"),
        (["+7", "+375", "+77"], "кодами +7, +375, +77"),
        (["+7", "+375", "+77", "+374"], "кодами +7, +375, +77, +374"),
    ],
)
def test_phrase_grammar_with_n_countries(monkeypatch, prefixes, expected):
    fake = tuple(AllowedCountry(prefix=p) for p in prefixes)
    monkeypatch.setattr("src.security.destination_filter.ALLOWED_COUNTRIES", fake)
    assert allowed_country_codes_phrase() == expected


def test_premium_prefixes_co_located_per_country():
    ru = next(c for c in ALLOWED_COUNTRIES if c.prefix == "+7")
    by = next(c for c in ALLOWED_COUNTRIES if c.prefix == "+375")
    assert "+7803" in ru.premium_prefixes
    assert by.premium_prefixes == ()
