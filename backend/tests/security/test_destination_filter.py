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
        "+79991234567",
        "+79161234567",
        "+79261234567",
        "+74951234567",
        "+78121234567",
        "+73831234567",
        "+78001234567",
        "+78801234567",
        "+77011234567",
        "+77471234567",
        "+375291234567",
        "+375331234567",
        "+375171234567",
    ],
    ids=[
        "ru-mobile-mts",
        "ru-mobile-megafon-moscow",
        "ru-mobile-beeline",
        "ru-landline-moscow",
        "ru-landline-saint-petersburg",
        "ru-landline-novosibirsk",
        "ru-toll-free-800",
        "ru-shared-880",
        "kz-mobile",
        "kz-almaty",
        "by-mobile-a1",
        "by-mobile-mts",
        "by-landline-minsk",
    ],
)
def test_allows_supported_destinations(phone: str):
    assert looks_like_bad_destination(phone) is None


@pytest.mark.parametrize(
    "phone",
    [
        "+78031234567",
        "+78041234567",
        "+78091234567",
        "+7803000000",
        "+78099999999",
    ],
    ids=[
        "ru-paid-information-803",
        "ru-paid-card-calls-804",
        "ru-paid-information-809",
        "exact-prefix-boundary",
        "longest-809",
    ],
)
def test_blocks_ru_premium_prefixes(phone: str):
    assert looks_like_bad_destination(phone) == "premium"


@pytest.mark.parametrize(
    "phone",
    [
        "+972541234567",
        "+491701234567",
        "+14155551234",
        "+447400123456",
        "+380441234567",
        "+861012345678",
        "+881623432333",
        "+88224001234",
        "+8835100123456",
        "+12025550100",
        "+33123456789",
        "+819012345678",
    ],
    ids=[
        "israel-toll-fraud-pattern",
        "germany",
        "usa",
        "uk",
        "ukraine",
        "china",
        "iridium-satellite",
        "international-networks-premium",
        "international-networks-group-3",
        "usa-washington-dc",
        "france",
        "japan-mobile",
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
        "+7 803 123 4567",
        "+7803abc4567",
        "+7-803-1234567",
        "+700123",
    ],
    ids=["spaced-premium", "letters", "punctuation", "too-short"],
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
