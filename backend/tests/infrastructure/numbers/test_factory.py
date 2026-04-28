import pytest

from src.infrastructure.numbers import factory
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
    monkeypatch.setitem(factory._COUNTRY_BYOC, "+7-7", lambda: sentinel_class())

    assert isinstance(factory.get_number_manager("+74951234567"), VoximplantNumberManager)
    assert isinstance(factory.get_number_manager("+7-77011234567"), sentinel_class)


@pytest.mark.parametrize("country_code", ["RU", "ru", "KZ", "BY"])
def test_rental_manager_routes_supported_countries(country_code):
    assert isinstance(factory.get_rental_manager(country_code), VoximplantRentalManager)


def test_rental_manager_rejects_unsupported_country():
    with pytest.raises(UnsupportedCountryError) as exc:
        factory.get_rental_manager("US")
    assert "US" in str(exc.value)
    assert "factory.py" in str(exc.value)
