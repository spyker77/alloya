from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from src.enums.billing import CostCategoryEnum
from src.enums.telephony import TelephonyProviderEnum
from src.infrastructure.db import db_context
from src.models.cost_event import CostEvent
from src.services.cost_tracking import USD_TO_RUB, CostService
from src.services.telephony_cost import (
    TelephonyCostReconciler,
    _fetch_sms_price,
    _fetch_voice_price,
    _resolve_providers,
)
from src.utils.time_utils import utcnow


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


@patch("src.services.telephony_cost.get_twilio_client")
async def test_fetch_voice_price_twilio(mock_get_client):
    mock_call = MagicMock(price="-0.042", price_unit="USD")
    mock_client = MagicMock()
    mock_client.calls.return_value.fetch_async = AsyncMock(return_value=mock_call)
    mock_get_client.return_value = mock_client

    price = await _fetch_voice_price("twilio", "CA123")
    assert price == 0.042


@patch("src.services.telephony_cost.get_twilio_client")
async def test_fetch_voice_price_none_when_not_available(mock_get_client):
    mock_call = MagicMock(price=None, price_unit="USD")
    mock_client = MagicMock()
    mock_client.calls.return_value.fetch_async = AsyncMock(return_value=mock_call)
    mock_get_client.return_value = mock_client

    price = await _fetch_voice_price("twilio", "CA123")
    assert price is None


@patch("src.services.telephony_cost.get_twilio_client")
async def test_fetch_voice_price_non_usd_logs_warning(mock_get_client, caplog):
    mock_call = MagicMock(price="-0.05", price_unit="EUR")
    mock_client = MagicMock()
    mock_client.calls.return_value.fetch_async = AsyncMock(return_value=mock_call)
    mock_get_client.return_value = mock_client

    price = await _fetch_voice_price("twilio", "CA123")
    assert price == 0.05
    assert "not USD" in caplog.text


async def test_fetch_voice_price_unknown_provider():
    price = await _fetch_voice_price("vonage", "call-123")
    assert price is None


def _stub_history(mock_factory, *, return_value=None, side_effect=None):
    history = AsyncMock(return_value=return_value, side_effect=side_effect)
    mock_factory.return_value.get_call_history = history
    return history


@patch("src.services.telephony_cost.get_call_manager")
async def test_fetch_voice_price_voximplant_returns_cost(mock_factory):
    history = _stub_history(mock_factory, return_value={"cost": "12.34", "duration": 60})
    price = await _fetch_voice_price(TelephonyProviderEnum.VOXIMPLANT, "vox-history-1")
    assert price == 12.34
    history.assert_awaited_once_with("vox-history-1")


@patch("src.services.telephony_cost.get_call_manager")
async def test_fetch_voice_price_voximplant_no_record(mock_factory):
    """Record not found is "skip and retry later", not an error."""
    _stub_history(mock_factory, return_value=None)
    price = await _fetch_voice_price(TelephonyProviderEnum.VOXIMPLANT, "vox-bogus-sid")
    assert price is None


@patch("src.services.telephony_cost.get_call_manager")
async def test_fetch_voice_price_voximplant_missing_cost_field(mock_factory):
    """Voximplant returned a record but ``cost`` isn't populated yet —
    cost typically appears within minutes of call end. Skip + retry."""
    _stub_history(mock_factory, return_value={"duration": 60})
    price = await _fetch_voice_price(TelephonyProviderEnum.VOXIMPLANT, "vox-sid")
    assert price is None


@patch("src.services.telephony_cost.get_call_manager")
async def test_fetch_voice_price_voximplant_negative_cost_absolute_value(mock_factory):
    _stub_history(mock_factory, return_value={"cost": "-7.50"})
    price = await _fetch_voice_price(TelephonyProviderEnum.VOXIMPLANT, "vox-sid")
    assert price == 7.50


@patch("src.services.telephony_cost.get_call_manager")
async def test_fetch_voice_price_voximplant_non_numeric_cost_warns(mock_factory, caplog):
    _stub_history(mock_factory, return_value={"cost": "garbage"})
    with caplog.at_level("WARNING"):
        price = await _fetch_voice_price(TelephonyProviderEnum.VOXIMPLANT, "vox-sid")
    assert price is None
    assert "non-numeric cost" in caplog.text


@patch("src.services.telephony_cost.get_call_manager")
async def test_fetch_voice_price_voximplant_api_error_returns_none(mock_factory, caplog):
    """Provider API throwing must NOT crash the reconciler — same posture
    as the Twilio path which the existing tests already pin."""
    _stub_history(mock_factory, side_effect=RuntimeError("Voximplant 503"))
    with caplog.at_level("WARNING"):
        price = await _fetch_voice_price(TelephonyProviderEnum.VOXIMPLANT, "vox-sid")
    assert price is None
    assert "GetCallHistory failed" in caplog.text


async def test_fetch_sms_price_voximplant_returns_none():
    """Voximplant SMS pricing isn't reconciled; the row is skipped silently."""
    price = await _fetch_sms_price(TelephonyProviderEnum.VOXIMPLANT, "vox-sms-1")
    assert price is None


@patch("src.services.telephony_cost.get_twilio_client")
async def test_fetch_sms_price_twilio(mock_get_client):
    mock_message = MagicMock(price="-0.0075", price_unit="USD")
    mock_client = MagicMock()
    mock_client.messages.return_value.fetch_async = AsyncMock(return_value=mock_message)
    mock_get_client.return_value = mock_client

    price = await _fetch_sms_price("twilio", "SM123")
    assert price == 0.0075


@patch("src.services.telephony_cost.get_twilio_client")
async def test_fetch_sms_price_none_when_not_available(mock_get_client):
    mock_message = MagicMock(price=None, price_unit="USD")
    mock_client = MagicMock()
    mock_client.messages.return_value.fetch_async = AsyncMock(return_value=mock_message)
    mock_get_client.return_value = mock_client

    price = await _fetch_sms_price("twilio", "SM123")
    assert price is None


async def test_fetch_sms_price_unknown_provider():
    price = await _fetch_sms_price("vonage", "msg-123")
    assert price is None


@patch("src.services.telephony_cost.get_twilio_client")
async def test_fetch_sms_price_non_usd_logs_warning(mock_get_client, caplog):
    mock_message = MagicMock(price="-0.008", price_unit="EUR")
    mock_client = MagicMock()
    mock_client.messages.return_value.fetch_async = AsyncMock(return_value=mock_message)
    mock_get_client.return_value = mock_client

    price = await _fetch_sms_price("twilio", "SM123")
    assert price == 0.008
    assert "not USD" in caplog.text


@patch("src.services.telephony_cost.get_twilio_client")
async def test_reconcile_voice_costs(mock_get_client, create_call):
    mock_call = MagicMock(price="-0.042", price_unit="USD")
    mock_client = MagicMock()
    mock_client.calls.return_value.fetch_async = AsyncMock(return_value=mock_call)
    mock_get_client.return_value = mock_client

    await create_call(call_sid="CA_test_reconcile", ended_at=utcnow())

    reconciler = TelephonyCostReconciler()
    stats = await reconciler.reconcile()

    assert stats["voice_recorded"] == 1
    assert stats["voice_skipped"] == 0

    async with db_context() as db:
        result = await db.execute(select(CostEvent).where(CostEvent.category == CostCategoryEnum.TELEPHONY_VOICE))
        events = list(result.scalars().all())

    assert len(events) == 1
    assert events[0].amount == pytest.approx(0.042 * USD_TO_RUB)
    assert events[0].detail["call_sid"] == "CA_test_reconcile"


@patch("src.services.telephony_cost.get_twilio_client")
async def test_reconcile_skips_when_price_none(mock_get_client, create_call):
    mock_call = MagicMock(price=None, price_unit="USD")
    mock_client = MagicMock()
    mock_client.calls.return_value.fetch_async = AsyncMock(return_value=mock_call)
    mock_get_client.return_value = mock_client

    await create_call(call_sid="CA_test", ended_at=utcnow())

    reconciler = TelephonyCostReconciler()
    stats = await reconciler.reconcile()

    assert stats["voice_skipped"] == 1
    assert stats["voice_recorded"] == 0

    async with db_context() as db:
        result = await db.execute(
            select(func.count()).select_from(CostEvent).where(CostEvent.category == CostCategoryEnum.TELEPHONY_VOICE)
        )
        assert result.scalar_one() == 0


@patch("src.services.telephony_cost.get_twilio_client")
async def test_reconcile_sms_costs(mock_get_client, create_call):
    mock_message = MagicMock(price="-0.0075", price_unit="USD")
    mock_client = MagicMock()
    mock_client.messages.return_value.fetch_async = AsyncMock(return_value=mock_message)
    mock_get_client.return_value = mock_client

    await create_call(ended_at=utcnow(), sms_sids=["SM_a", "SM_b"])

    reconciler = TelephonyCostReconciler()
    stats = await reconciler.reconcile()

    assert stats["sms_recorded"] == 2
    assert stats["sms_skipped"] == 0


@patch("src.services.telephony_cost.get_twilio_client")
async def test_reconcile_sms_skips_already_recorded(mock_get_client, create_call):
    mock_message = MagicMock(price="-0.0075", price_unit="USD")
    mock_client = MagicMock()
    mock_client.messages.return_value.fetch_async = AsyncMock(return_value=mock_message)
    mock_get_client.return_value = mock_client

    call = await create_call(ended_at=utcnow(), sms_sids=["SM_a", "SM_b"])

    # Pre-record SM_a so reconciler should skip it.
    await CostService.record_telephony(
        call.workspace_id,
        call.id,
        CostCategoryEnum.TELEPHONY_SMS,
        "twilio",
        0.0075,
        detail={"message_sid": "SM_a"},
    )

    reconciler = TelephonyCostReconciler()
    stats = await reconciler.reconcile()

    # Only SM_b should be newly recorded.
    assert stats["sms_recorded"] == 1

    async with db_context() as db:
        result = await db.execute(select(CostEvent).where(CostEvent.category == CostCategoryEnum.TELEPHONY_SMS))
        events = list(result.scalars().all())

    assert len(events) == 2  # SM_a (pre-existing) + SM_b (new)


async def test_reconcile_empty_returns_zeros(db_session):
    reconciler = TelephonyCostReconciler()
    stats = await reconciler.reconcile()

    assert stats == {"voice_recorded": 0, "voice_skipped": 0, "sms_recorded": 0, "sms_skipped": 0}


@patch("src.services.telephony_cost.get_twilio_client")
async def test_reconcile_voice_swallows_twilio_exception(mock_get_client, create_call, caplog):
    mock_client = MagicMock()
    mock_client.calls.return_value.fetch_async = AsyncMock(side_effect=RuntimeError("twilio 500"))
    mock_get_client.return_value = mock_client

    await create_call(call_sid="CA_boom", ended_at=utcnow())

    with caplog.at_level("WARNING"):
        stats = await TelephonyCostReconciler().reconcile()

    assert stats["voice_skipped"] == 1
    assert stats["voice_recorded"] == 0
    assert "Failed to fetch voice price" in caplog.text


@patch("src.services.telephony_cost.get_twilio_client")
async def test_reconcile_sms_swallows_twilio_exception(mock_get_client, create_call, caplog):
    mock_client = MagicMock()
    mock_client.messages.return_value.fetch_async = AsyncMock(side_effect=RuntimeError("twilio 500"))
    mock_get_client.return_value = mock_client

    await create_call(ended_at=utcnow(), sms_sids=["SM_boom"])

    with caplog.at_level("WARNING"):
        stats = await TelephonyCostReconciler().reconcile()

    assert stats["sms_skipped"] == 1
    assert stats["sms_recorded"] == 0
    assert "Failed to fetch SMS price" in caplog.text


@patch("src.services.telephony_cost.get_twilio_client")
async def test_reconcile_sms_skips_when_price_none(mock_get_client, create_call):
    mock_message = MagicMock(price=None, price_unit="USD")
    mock_client = MagicMock()
    mock_client.messages.return_value.fetch_async = AsyncMock(return_value=mock_message)
    mock_get_client.return_value = mock_client

    await create_call(ended_at=utcnow(), sms_sids=["SM_no_price"])

    stats = await TelephonyCostReconciler().reconcile()

    assert stats["sms_skipped"] == 1
    assert stats["sms_recorded"] == 0
