from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from sqlalchemy import func, select

from src.enums.billing import CostCategoryEnum
from src.enums.telephony import TelephonyProviderEnum
from src.infrastructure.db import db_context
from src.models.cost_event import CostEvent
from src.services.telephony_cost import (
    TelephonyCostReconciler,
    _fetch_voice_price,
    _resolve_providers,
)
from src.utils.time_utils import utcnow

# Mirrors TEST_USD_TO_RUB seeded into Redis by the autouse _seed_fx_rate fixture in conftest.
USD_TO_RUB = 77.0


async def test_resolve_providers_none_returns_twilio(db_session):
    result = await _resolve_providers(db_session, [None])
    assert result[None] == TelephonyProviderEnum.TWILIO


async def test_resolve_providers_with_phone_number(db_session, create_phone_number):
    phone = await create_phone_number(provider=TelephonyProviderEnum.TWILIO)

    result = await _resolve_providers(db_session, [phone.id])
    assert result[phone.id] == TelephonyProviderEnum.TWILIO


async def test_resolve_providers_missing_record_defaults_twilio(db_session):
    bogus = uuid4()
    result = await _resolve_providers(db_session, [bogus])
    assert result[bogus] == TelephonyProviderEnum.TWILIO


async def test_resolve_providers_batches_in_single_query(db_session, create_phone_number):
    p1 = await create_phone_number(provider=TelephonyProviderEnum.TWILIO)
    p2 = await create_phone_number(provider=TelephonyProviderEnum.TWILIO)
    bogus = uuid4()

    # Pass mixed ids (including duplicates + None) so the helper has to
    # de-dupe, handle unknowns, and still return a single entry per input.
    result = await _resolve_providers(db_session, [p1.id, None, p2.id, p1.id, bogus])
    assert result[p1.id] == TelephonyProviderEnum.TWILIO
    assert result[p2.id] == TelephonyProviderEnum.TWILIO
    assert result[None] == TelephonyProviderEnum.TWILIO
    assert result[bogus] == TelephonyProviderEnum.TWILIO


async def test_fetch_voice_price_twilio():
    mock_call = MagicMock(price="-0.042", price_unit="USD")
    mock_client = MagicMock()
    mock_client.calls.return_value.fetch_async = AsyncMock(return_value=mock_call)

    with patch("src.services.telephony_cost.get_twilio_client", return_value=mock_client):
        price = await _fetch_voice_price("twilio", "CA123")
    assert price == 0.042


async def test_fetch_voice_price_none_when_not_available():
    mock_call = MagicMock(price=None, price_unit="USD")
    mock_client = MagicMock()
    mock_client.calls.return_value.fetch_async = AsyncMock(return_value=mock_call)

    with patch("src.services.telephony_cost.get_twilio_client", return_value=mock_client):
        price = await _fetch_voice_price("twilio", "CA123")
    assert price is None


async def test_fetch_voice_price_non_usd_logs_warning(caplog):
    mock_call = MagicMock(price="-0.05", price_unit="EUR")
    mock_client = MagicMock()
    mock_client.calls.return_value.fetch_async = AsyncMock(return_value=mock_call)

    with patch("src.services.telephony_cost.get_twilio_client", return_value=mock_client):
        price = await _fetch_voice_price("twilio", "CA123")
    assert price == 0.05
    assert "not USD" in caplog.text


async def test_fetch_voice_price_unknown_provider():
    price = await _fetch_voice_price("vonage", "call-123")
    assert price is None


def _stub_history(mock_factory, return_value=None, side_effect=None):
    history = AsyncMock(return_value=return_value, side_effect=side_effect)
    mock_factory.return_value.get_call_history = history
    return history


async def test_fetch_voice_price_voximplant_returns_cost():
    with patch("src.services.telephony_cost.get_call_manager") as mock_factory:
        history = _stub_history(mock_factory, return_value={"cost": "12.34", "duration": 60})
        price = await _fetch_voice_price(TelephonyProviderEnum.VOXIMPLANT, "vox-history-1")
    assert price == 12.34
    history.assert_awaited_once_with("vox-history-1")


async def test_fetch_voice_price_voximplant_no_record():
    with patch("src.services.telephony_cost.get_call_manager") as mock_factory:
        _stub_history(mock_factory, return_value=None)
        price = await _fetch_voice_price(TelephonyProviderEnum.VOXIMPLANT, "vox-bogus-sid")
    assert price is None


async def test_fetch_voice_price_voximplant_missing_cost_field():
    with patch("src.services.telephony_cost.get_call_manager") as mock_factory:
        _stub_history(mock_factory, return_value={"duration": 60})
        price = await _fetch_voice_price(TelephonyProviderEnum.VOXIMPLANT, "vox-sid")
    assert price is None


async def test_fetch_voice_price_voximplant_negative_cost_absolute_value():
    with patch("src.services.telephony_cost.get_call_manager") as mock_factory:
        _stub_history(mock_factory, return_value={"cost": "-7.50"})
        price = await _fetch_voice_price(TelephonyProviderEnum.VOXIMPLANT, "vox-sid")
    assert price == 7.50


async def test_fetch_voice_price_voximplant_non_numeric_cost_warns(caplog):
    with patch("src.services.telephony_cost.get_call_manager") as mock_factory:
        _stub_history(mock_factory, return_value={"cost": "garbage"})
        with caplog.at_level("WARNING"):
            price = await _fetch_voice_price(TelephonyProviderEnum.VOXIMPLANT, "vox-sid")
    assert price is None
    assert "non-numeric cost" in caplog.text


async def test_fetch_voice_price_voximplant_api_error_returns_none(caplog):
    with patch("src.services.telephony_cost.get_call_manager") as mock_factory:
        _stub_history(mock_factory, side_effect=RuntimeError("Voximplant 503"))
        with caplog.at_level("WARNING"):
            price = await _fetch_voice_price(TelephonyProviderEnum.VOXIMPLANT, "vox-sid")
    assert price is None
    assert "GetCallHistory failed" in caplog.text


async def test_reconcile_voice_costs(create_call):
    mock_call = MagicMock(price="-0.042", price_unit="USD")
    mock_client = MagicMock()
    mock_client.calls.return_value.fetch_async = AsyncMock(return_value=mock_call)

    await create_call(call_sid="CA_test_reconcile", ended_at=utcnow())

    with patch("src.services.telephony_cost.get_twilio_client", return_value=mock_client):
        reconciler = TelephonyCostReconciler()
        stats = await reconciler.reconcile()

    assert stats["voice_recorded"] == 1
    assert stats["voice_skipped"] == 0

    async with db_context() as db:
        result = await db.execute(select(CostEvent).where(CostEvent.category == CostCategoryEnum.TELEPHONY_VOICE))
        events = list(result.scalars().all())

    assert len(events) == 1
    assert events[0].amount_minor == round(0.042 * USD_TO_RUB * 100)
    assert events[0].detail["call_sid"] == "CA_test_reconcile"


async def test_reconcile_skips_when_price_none(create_call):
    mock_call = MagicMock(price=None, price_unit="USD")
    mock_client = MagicMock()
    mock_client.calls.return_value.fetch_async = AsyncMock(return_value=mock_call)

    await create_call(call_sid="CA_test", ended_at=utcnow())

    with patch("src.services.telephony_cost.get_twilio_client", return_value=mock_client):
        reconciler = TelephonyCostReconciler()
        stats = await reconciler.reconcile()

    assert stats["voice_skipped"] == 1
    assert stats["voice_recorded"] == 0

    async with db_context() as db:
        result = await db.execute(
            select(func.count()).select_from(CostEvent).where(CostEvent.category == CostCategoryEnum.TELEPHONY_VOICE)
        )
        assert result.scalar_one() == 0


async def test_reconcile_empty_returns_zeros(db_session):
    reconciler = TelephonyCostReconciler()
    stats = await reconciler.reconcile()

    assert stats == {"voice_recorded": 0, "voice_skipped": 0}


async def test_reconcile_voice_swallows_twilio_exception(create_call, caplog):
    mock_client = MagicMock()
    mock_client.calls.return_value.fetch_async = AsyncMock(side_effect=RuntimeError("twilio 500"))

    await create_call(call_sid="CA_boom", ended_at=utcnow())

    with (
        patch("src.services.telephony_cost.get_twilio_client", return_value=mock_client),
        caplog.at_level("WARNING"),
    ):
        stats = await TelephonyCostReconciler().reconcile()

    assert stats["voice_skipped"] == 1
    assert stats["voice_recorded"] == 0
    assert "Failed to fetch voice price" in caplog.text
