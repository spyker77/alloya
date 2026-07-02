import pytest

from src.infrastructure.numbers import factory
from src.infrastructure.numbers.exolve_rental_manager import ExolveRentalManager
from src.services.numbers import UnsupportedCountryError


@pytest.mark.parametrize("country_code", ["RU", "ru"])
def test_russia_rental_routes_to_exolve(country_code):
    assert isinstance(factory.get_rental_manager(country_code), ExolveRentalManager)


def test_none_country_defaults_to_exolve():
    assert isinstance(factory.get_rental_manager(None), ExolveRentalManager)


def test_rental_cost_source_for_maps_carrier():
    assert factory.rental_cost_source_for("RU") == "exolve"


def test_rental_manager_rejects_unsupported_country():
    with pytest.raises(UnsupportedCountryError) as e:
        factory.get_rental_manager("US")
    assert "US" in str(e.value)
    assert "factory.py" in str(e.value)
