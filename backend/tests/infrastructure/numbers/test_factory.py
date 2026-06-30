import pytest

from src.enums.telephony import TelephonyProviderEnum
from src.infrastructure.numbers import factory
from src.infrastructure.numbers.exolve_rental_manager import ExolveRentalManager
from src.infrastructure.numbers.voximplant_number_manager import VoximplantNumberManager
from src.infrastructure.numbers.voximplant_rental_manager import VoximplantRentalManager
from src.services.numbers import UnsupportedCountryError


def test_russia_routes_to_voximplant():
    assert isinstance(factory.get_number_manager("+74951234567"), VoximplantNumberManager)


@pytest.mark.parametrize(
    "phone_number",
    ["74951234567", "0014951234567", "abc"],
    ids=["no-plus", "leading-zeros", "garbage"],
)
def test_non_e164_input_rejected(phone_number):
    with pytest.raises(UnsupportedCountryError, match=r"E\.164"):
        factory.get_number_manager(phone_number)


def test_unsupported_country_message_is_actionable():
    with pytest.raises(UnsupportedCountryError) as exc_info:
        factory.get_number_manager("+442071234567")
    msg = str(exc_info.value)
    assert "+442071234567" in msg
    assert "factory.py" in msg


def test_longest_prefix_wins(monkeypatch):
    sentinel_class = type("SentinelManager", (), {})
    monkeypatch.setitem(factory.COUNTRY_BYOC, "+7-7", lambda: sentinel_class())

    assert isinstance(factory.get_number_manager("+74951234567"), VoximplantNumberManager)
    assert isinstance(factory.get_number_manager("+7-77011234567"), sentinel_class)


@pytest.mark.parametrize("country_code", ["RU", "ru"])
def test_russia_rental_routes_to_exolve(country_code):
    assert isinstance(factory.get_rental_manager(country_code), ExolveRentalManager)


@pytest.mark.parametrize("country_code", ["KZ", "BY"])
def test_other_rental_countries_route_to_voximplant(country_code):
    assert isinstance(factory.get_rental_manager(country_code), VoximplantRentalManager)


@pytest.mark.parametrize(
    "country_code,provider,cost_source",
    [
        ("RU", TelephonyProviderEnum.LIVEKIT, "exolve"),
        ("KZ", TelephonyProviderEnum.VOXIMPLANT, "voximplant"),
    ],
)
def test_rental_provider_for_maps_carrier(country_code, provider, cost_source):
    assert factory.rental_provider_for(country_code) == (provider, cost_source)


def test_rental_manager_rejects_unsupported_country():
    with pytest.raises(UnsupportedCountryError) as e:
        factory.get_rental_manager("US")
    assert "US" in str(e.value)
    assert "factory.py" in str(e.value)
