from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from src.enums.billing import CostCategoryEnum
from src.enums.telephony import DEFAULT_TELEPHONY_PROVIDER, PhoneNumberSourceEnum, TelephonyProviderEnum
from src.infrastructure.db import db_context
from src.models.cost_event import CostEvent
from src.services.telephony_cost import (
    PhoneRoute,
    TelephonyCostReconciler,
    _resolve_providers,
    _voice_cost,
)
from src.utils.time_utils import utcnow

# Mirrors TEST_USD_TO_RUB seeded into Redis by the autouse _seed_fx_rate fixture in conftest.
USD_TO_RUB = 77.0


async def test_resolve_providers_none_returns_default(db_session):
    # No phone number → platform-owned (test/demo) dialed over our own media edge.
    result = await _resolve_providers(db_session, [None])
    assert result[None] == PhoneRoute(DEFAULT_TELEPHONY_PROVIDER, None)


async def test_resolve_providers_with_phone_number(db_session, create_phone_number):
    phone = await create_phone_number(provider=TelephonyProviderEnum.LIVEKIT)

    result = await _resolve_providers(db_session, [phone.id])
    assert result[phone.id] == PhoneRoute(TelephonyProviderEnum.LIVEKIT, PhoneNumberSourceEnum.PROVIDER_RENTED)


async def test_resolve_providers_missing_record_defaults_to_default(db_session):
    bogus = uuid4()
    result = await _resolve_providers(db_session, [bogus])
    assert result[bogus] == PhoneRoute(DEFAULT_TELEPHONY_PROVIDER, None)


async def test_resolve_providers_batches_in_single_query(db_session, create_phone_number):
    p1 = await create_phone_number(provider=TelephonyProviderEnum.LIVEKIT)
    p2 = await create_phone_number(provider=TelephonyProviderEnum.LIVEKIT)
    bogus = uuid4()

    # Pass mixed ids (including duplicates + None) so the helper has to
    # de-dupe, handle unknowns, and still return a single entry per input.
    result = await _resolve_providers(db_session, [p1.id, None, p2.id, p1.id, bogus])
    assert result[p1.id].provider == TelephonyProviderEnum.LIVEKIT
    assert result[p2.id].provider == TelephonyProviderEnum.LIVEKIT
    assert result[None] == PhoneRoute(DEFAULT_TELEPHONY_PROVIDER, None)
    assert result[bogus] == PhoneRoute(DEFAULT_TELEPHONY_PROVIDER, None)


async def test_voice_cost_unknown_provider_raises():
    with pytest.raises(ValueError):
        await _voice_cost("vonage", "+79991234567", 60)


async def test_voice_cost_zero_price_returns_none():
    amount, source, detail = await _voice_cost(TelephonyProviderEnum.LIVEKIT, "+79991234567", 0)
    assert amount is None
    assert source == "exolve"
    assert detail == {}


async def test_reconcile_empty_returns_zeros(db_session):
    reconciler = TelephonyCostReconciler()
    stats = await reconciler.reconcile()

    assert stats == {"voice_recorded": 0, "voice_skipped": 0, "transfer_recorded": 0, "transfer_skipped": 0}


async def test_reconcile_skips_when_price_none(create_call, create_phone_number):
    phone = await create_phone_number(provider=TelephonyProviderEnum.LIVEKIT)
    # duration 0 → exolve pricing yields no billable cost → skipped.
    await create_call(
        call_sid="LK_zero",
        ended_at=utcnow(),
        phone_number_id=phone.id,
        called_number="+79991234567",
        duration=0,
    )

    reconciler = TelephonyCostReconciler()
    stats = await reconciler.reconcile()

    assert stats["voice_skipped"] == 1
    assert stats["voice_recorded"] == 0

    async with db_context() as db:
        result = await db.execute(
            select(func.count()).select_from(CostEvent).where(CostEvent.category == CostCategoryEnum.TELEPHONY_VOICE)
        )
        assert result.scalar_one() == 1
        event = (
            await db.execute(select(CostEvent).where(CostEvent.category == CostCategoryEnum.TELEPHONY_VOICE))
        ).scalar_one()
        assert event.amount_minor == 0
        assert event.detail["reconciled_zero"] is True


async def test_zero_price_rows_are_terminal_markers_not_a_starving_front_page(create_call, create_phone_number):
    phone = await create_phone_number(provider=TelephonyProviderEnum.LIVEKIT)
    now = utcnow()
    for index in range(2):
        await create_call(
            call_sid=f"LK_zero_{index}",
            ended_at=now - timedelta(minutes=3 - index),
            phone_number_id=phone.id,
            called_number="+78005553535",
            duration=0,
        )
    await create_call(
        call_sid="LK_priced_after_zeroes",
        ended_at=now,
        phone_number_id=phone.id,
        called_number="+79991234567",
        duration=60,
    )
    reconciler = TelephonyCostReconciler()
    reconciler.BATCH_SIZE = 2

    first = await reconciler.reconcile()
    second = await reconciler.reconcile()

    assert first["voice_skipped"] == 2
    assert second["voice_recorded"] == 1


async def test_reconcile_livekit_uses_exolve_pricing(create_call, create_phone_number):
    phone = await create_phone_number(provider=TelephonyProviderEnum.LIVEKIT)
    await create_call(
        call_sid="LK_exolve_test",
        ended_at=utcnow(),
        phone_number_id=phone.id,
        called_number="+79991234567",  # RU mobile → 1.76 ₽/min
        duration=60,
    )

    stats = await TelephonyCostReconciler().reconcile()
    assert stats["voice_recorded"] == 1

    async with db_context() as db:
        result = await db.execute(select(CostEvent).where(CostEvent.category == CostCategoryEnum.TELEPHONY_VOICE))
        events = list(result.scalars().all())

    assert len(events) == 1
    assert events[0].source == "exolve"
    assert events[0].amount_minor == round(1.76 * 100)  # 1.76 ₽ → 176 kopecks (USD round-trip cancels out)
    assert events[0].detail["cost_rub"] == 1.76
    assert events[0].detail["called_number"] == "+79991234567"


async def test_byoc_sip_call_still_pays_for_the_operator_leg(create_call, create_phone_number):
    phone = await create_phone_number(
        provider=TelephonyProviderEnum.LIVEKIT,
        source=PhoneNumberSourceEnum.BYOC_SIP,
    )
    await create_call(
        call_sid="LK_byoc_with_transfer",
        ended_at=utcnow(),
        phone_number_id=phone.id,
        called_number="+79991234567",
        duration=120,
        cost_details={"transfer_leg": {"to": "+79995556677", "seconds": 60}},
    )

    stats = await TelephonyCostReconciler().reconcile()

    assert stats["voice_recorded"] == 0
    assert stats["transfer_recorded"] == 1

    async with db_context() as db:
        result = await db.execute(
            select(func.count()).select_from(CostEvent).where(CostEvent.category == CostCategoryEnum.TELEPHONY_TRANSFER)
        )
        assert result.scalar_one() == 1


async def test_byoc_operator_leg_is_not_double_charged_across_sweeps(create_call, create_phone_number):
    phone = await create_phone_number(
        provider=TelephonyProviderEnum.LIVEKIT,
        source=PhoneNumberSourceEnum.BYOC_SIP,
    )
    await create_call(
        call_sid="LK_byoc_repeat_sweep",
        ended_at=utcnow(),
        phone_number_id=phone.id,
        called_number="+79991234567",
        duration=120,
        cost_details={"transfer_leg": {"to": "+79995556677", "seconds": 60}},
    )

    first = await TelephonyCostReconciler().reconcile()
    second = await TelephonyCostReconciler().reconcile()

    assert first["transfer_recorded"] == 1
    assert second["transfer_recorded"] == 0, "a deduped sweep still claimed it recorded the leg"
    async with db_context() as db:
        result = await db.execute(
            select(func.count()).select_from(CostEvent).where(CostEvent.category == CostCategoryEnum.TELEPHONY_TRANSFER)
        )
        assert result.scalar_one() == 1


async def test_reconcile_byoc_sip_call_has_zero_carrier_cost(create_call, create_phone_number):
    phone = await create_phone_number(
        provider=TelephonyProviderEnum.LIVEKIT,
        source=PhoneNumberSourceEnum.BYOC_SIP,
    )
    await create_call(
        call_sid="LK_byoc_own_trunk",
        ended_at=utcnow(),
        phone_number_id=phone.id,
        called_number="+79991234567",  # would price at 1.76 ₽/min on a rented number
        duration=60,
    )

    stats = await TelephonyCostReconciler().reconcile()

    assert stats["voice_recorded"] == 0
    assert stats["voice_skipped"] == 1

    async with db_context() as db:
        result = await db.execute(
            select(func.count()).select_from(CostEvent).where(CostEvent.category == CostCategoryEnum.TELEPHONY_VOICE)
        )
        assert result.scalar_one() == 1
        event = (
            await db.execute(select(CostEvent).where(CostEvent.category == CostCategoryEnum.TELEPHONY_VOICE))
        ).scalar_one()
        assert event.amount_minor == 0
        assert event.detail["reason"] == "customer_carrier"


async def test_reconcile_prices_the_operator_leg_of_a_transferred_call(create_call, create_phone_number):
    phone = await create_phone_number(provider=TelephonyProviderEnum.LIVEKIT)
    await create_call(
        call_sid="LK_transferred",
        ended_at=utcnow(),
        phone_number_id=phone.id,
        called_number="+79991234567",
        duration=120,
        cost_details={"transfer_leg": {"to": "+79995556677", "seconds": 60}},
    )

    stats = await TelephonyCostReconciler().reconcile()

    assert stats["voice_recorded"] == 1 and stats["transfer_recorded"] == 1
    async with db_context() as db:
        result = await db.execute(select(CostEvent).where(CostEvent.category == CostCategoryEnum.TELEPHONY_TRANSFER))
        events = list(result.scalars().all())
    assert len(events) == 1
    assert events[0].detail["to"] == "+79995556677" and events[0].detail["leg"] == "operator"
    assert events[0].amount_minor > 0  # the leg we hold for the whole human conversation is now on the ledger


async def test_reconcile_without_a_transfer_records_no_operator_leg(create_call, create_phone_number):
    phone = await create_phone_number(provider=TelephonyProviderEnum.LIVEKIT)
    await create_call(
        call_sid="LK_no_transfer",
        ended_at=utcnow(),
        phone_number_id=phone.id,
        called_number="+79991234567",
        duration=60,
    )

    stats = await TelephonyCostReconciler().reconcile()

    assert stats["voice_recorded"] == 1 and stats["transfer_recorded"] == 0


async def test_transferred_call_is_not_priced_twice_on_a_second_pass(create_call, create_phone_number):
    phone = await create_phone_number(provider=TelephonyProviderEnum.LIVEKIT)
    await create_call(
        call_sid="LK_transfer_idempotent",
        ended_at=utcnow(),
        phone_number_id=phone.id,
        called_number="+79991234567",
        duration=120,
        cost_details={"transfer_leg": {"to": "+79995556677", "seconds": 60}},
    )

    await TelephonyCostReconciler().reconcile()
    second = await TelephonyCostReconciler().reconcile()

    assert second["transfer_recorded"] == 0  # the voice-event guard excludes the call from the next sweep
    async with db_context() as db:
        result = await db.execute(select(CostEvent).where(CostEvent.category == CostCategoryEnum.TELEPHONY_TRANSFER))
        assert len(list(result.scalars().all())) == 1
