import pytest

from src.services.exolve_pricing import exolve_call_cost_rub


@pytest.mark.parametrize(
    "number, expected_rate",
    [
        ("+79991234567", 1.76),  # RU mobile — flat
        ("+74951234567", 0.85),  # Moscow landline
        ("+78121234567", 0.75),  # SPb landline
        ("+73432123456", 0.79),  # Ekaterinburg city — 5-digit code wins over its oblast zone
        ("+73435123456", 1.75),  # Sverdlovsk oblast — no city match, falls back to the 4-digit zone 7343
        ("+74012123456", 1.30),  # Kaliningrad city — 4-digit ABC the old 3-digit lookup missed
        ("+74011234567", 1.51),  # Kaliningrad oblast — the 4-digit zone 7401
        ("+73001234567", 1.80),  # geographic code absent from the table → blended default
        ("+77271234567", 6.32),  # KZ Almaty landline (+7 727)
        ("+77172123456", 6.32),  # KZ Astana landline (+7 7172)
        ("+77011234567", 36.97),  # KZ mobile (+7 701)
        ("+77471234567", 36.97),  # KZ mobile (+7 747)
        ("+375291234567", 55.46),  # BY mobile (+375 29)
        ("+375171234567", 56.43),  # BY landline (+375 17 Minsk)
    ],
)
def test_one_minute_cost_equals_rate(number, expected_rate):
    assert exolve_call_cost_rub(number, 60) == expected_rate


def test_kz_is_not_priced_as_ru_mobile():
    assert exolve_call_cost_rub("+77011234567", 60) == 36.97
    assert exolve_call_cost_rub("+77011234567", 60) != 1.76


def test_per_minute_rounded_up():
    assert exolve_call_cost_rub("+79991234567", 61) == 3.52  # 61s → 2 minutes × 1.76
    assert exolve_call_cost_rub("+79991234567", 10) == 1.76  # 10s → 1 full minute


def test_sub_3s_is_free():
    assert exolve_call_cost_rub("+79991234567", 2) == 0.0


def test_tollfree_is_free():
    assert exolve_call_cost_rub("+78001234567", 120) == 0.0


def test_outside_allowlist_is_zero():
    assert exolve_call_cost_rub("+12025550123", 60) == 0.0  # US — allowlist should have blocked it upstream


def test_premium_80x_is_zero():
    assert exolve_call_cost_rub("+78031234567", 60) == 0.0
    assert exolve_call_cost_rub("+78091234567", 60) == 0.0
