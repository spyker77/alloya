import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
import time_machine
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from src.enums.billing import BalanceReasonEnum, PaymentProviderEnum, PlanChangeDirectionEnum, SubscriptionStatusEnum
from src.enums.telephony import CallDirectionEnum, CallStatusEnum
from src.infrastructure.db import db_context
from src.infrastructure.payments.base import ChargeOutcome, ChargeResult, WebhookEvent, WebhookEventType
from src.models.balance_entry import BalanceEntry
from src.models.billing import RENEWAL_DUE_LEAD, BillingPlan, Invoice, Subscription
from src.models.call import Call
from src.models.cost_event import CostEvent
from src.models.usage_cycle import SubscriptionUsageCycle
from src.services.billing import (
    CallUsage,
    capture_call_billing,
    price_running_total,
    resolve_entitlement,
    settle_call_usage,
)
from src.services.billing_invariants import billing_violations
from src.services.financial_lock import lock_workspace_subscription
from src.services.ledger import apply_balance_delta
from src.services.payment import PaymentService
from src.services.payment_errors import NoScheduledPlanChange, PrepaidPeriodChange, RenewalPaymentPending
from src.services.renewal_settlement import renewal_bounds
from src.services.subscription_period import effective_plan
from src.services.subscription_renewal import process_subscription_renewal
from src.services.subscription_schedule import payment_renews_this_subscription
from src.services.usage_cycle import cycle_allowance_seconds
from src.taskiq.tasks.notification import dispatch_notification_task
from src.utils.billing_dates import add_months
from src.utils.time_utils import utcnow


async def _reload(db_session, sub_id):
    return (
        await db_session.execute(
            select(Subscription)
            .options(selectinload(Subscription.plan), selectinload(Subscription.previous_plan))
            .where(Subscription.id == sub_id)
        )
    ).scalar_one()


async def _run_renewal(sub_id):
    with patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock):
        return await process_subscription_renewal(str(sub_id))


async def _publish_new_plan_version(db_session, plan, monthly_price):
    plan.is_current = False
    plan.is_active = False
    successor = BillingPlan(
        slug=plan.slug,
        name=plan.name,
        tier=plan.tier,
        monthly_price=monthly_price,
        currency=plan.currency,
        included_minutes=plan.included_minutes,
        price_per_extra_minute=plan.price_per_extra_minute,
        version=plan.version + 1,
        is_current=True,
        is_active=True,
        sort_order=plan.sort_order,
    )
    db_session.add(successor)
    await db_session.commit()
    return successor


@pytest.mark.parametrize("payment_rail", ["wallet", "card", "wire_wallet"])
@pytest.mark.parametrize("used_seconds", [120_000, 599_970])
@pytest.mark.time_machine(datetime(2026, 9, 8, 12, tzinfo=UTC), tick=False)
async def test_early_renewal_preserves_current_terms_until_the_paid_boundary(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_call,
    payment_rail,
    test_client,
    auth_headers_for,
    used_seconds,
    request,
):
    now = datetime(2026, 9, 8, 12, tzinfo=UTC)
    boundary = now + timedelta(hours=12)
    with time_machine.travel(now, tick=False):
        old = await create_billing_plan(monthly_price=9_990_000, included_minutes=10_000, price_per_extra_minute=1200)
        cheap = await create_billing_plan(monthly_price=990_000, included_minutes=1_000, price_per_extra_minute=1800)
        sub = await create_subscription(
            plan=old,
            current_period_end=boundary,
            cycle_bundle_seconds_used=used_seconds,
            cycle_debit_minor=250,
            spend_cap=15_000,
            credit_balance=0 if payment_rail == "card" else cheap.monthly_price,
            provider_token="renewal-token" if payment_rail == "card" else None,
            payment_provider=PaymentProviderEnum.TBANK_BUSINESS
            if payment_rail == "wire_wallet"
            else PaymentProviderEnum.CLOUDPAYMENTS,
        )
        service = PaymentService(db_session)
        await service.change_plan(test_user.workspace_id, cheap.id)
        provider = AsyncMock()
        provider.charge_saved.return_value = ChargeResult(
            ChargeOutcome.APPROVED, provider_transaction_id="early-charge"
        )
        with patch("src.services.subscription_renewal.create_card_provider", return_value=provider):
            result = await _run_renewal(sub.id)
        assert result["status"] in ("renewed", "wire_renewed_via_credit")
        sub = await _reload(db_session, sub.id)
        assert sub.plan_id == cheap.id
        assert effective_plan(sub, now).id == old.id
        remaining = old.included_minutes * 60 - used_seconds
        assert (await resolve_entitlement(sub)).included_seconds_remaining == remaining
        assert sub.cycle_bundle_seconds_used == used_seconds
        assert sub.cycle_debit_minor == 250
        await apply_balance_delta(db_session, sub, 5_000, BalanceReasonEnum.TOPUP)
        await db_session.commit()
        response = await test_client.get("/billing/overview", headers=auth_headers_for(test_user))
        assert response.status_code == 200
        overview = response.json()
        assert overview["subscription"]["plan_id"] == str(old.id)
        assert overview["subscription"]["plan"]["id"] == str(old.id)
        assert overview["included_seconds_remaining"] == remaining
        assert overview["can_change_plan"] is False
        assert overview["can_cancel_scheduled_change"] is False
        assert overview["scheduled_change"]["plan"]["id"] == str(cheap.id)
        scheduled = await service.scheduled_plan_change(sub, None)
        assert (scheduled.plan.id, scheduled.applies_at) == (cheap.id, boundary)
        call = await create_call(started_at=now)
        await capture_call_billing(db_session, call)
        assert call.billing_plan_id == old.id
        await db_session.commit()
        for operation in (service.change_plan, service.preview_plan_change):
            with pytest.raises(PrepaidPeriodChange):
                await operation(test_user.workspace_id, old.id)
        with pytest.raises(PrepaidPeriodChange):
            await service.cancel_scheduled_plan_change(test_user.workspace_id)

    for instant in (boundary, boundary + timedelta(hours=1)):
        with time_machine.travel(instant, tick=False):
            sub = await _reload(db_session, sub.id)
            assert effective_plan(sub, instant).id == cheap.id
            assert (await resolve_entitlement(sub)).included_seconds_remaining == 60_000
            assert await service.scheduled_plan_change(sub, None) is None
            response = await test_client.get("/billing/overview", headers=auth_headers_for(test_user))
            assert response.status_code == 200
            overview = response.json()
            assert overview["subscription"]["plan_id"] == str(cheap.id)
            assert overview["scheduled_change"] is None
            assert overview["can_change_plan"] is True
            next_call = await create_call(started_at=instant)
            await capture_call_billing(db_session, next_call)
            assert next_call.billing_plan_id == cheap.id
            assert call.billing_plan_id == old.id
            await db_session.commit()
            expected_charge = max(0, 60 - remaining) * old.price_per_extra_minute // 60
            assert await settle_call_usage(CallUsage(test_user.workspace_id, call.id, 60)) == expected_charge
            sub = await _reload(db_session, sub.id)
            assert sub.cycle_bundle_seconds_used == sub.cycle_debit_minor == 0
            assert sub.credit_balance == 5_000 - expected_charge
    request.getfixturevalue("time_machine").move_to(instant, tick=False)


@pytest.mark.parametrize("used", [120_000, 174_000])
@pytest.mark.parametrize("settlement_hours", [-12, 0, 12])
@pytest.mark.parametrize("first_write_days", [0, 10, 23])
@pytest.mark.time_machine(datetime(2026, 9, 8, 12, tzinfo=UTC), tick=False)
async def test_divergent_renewal_boundary_reconciles_usage_once(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_call,
    used,
    settlement_hours,
    first_write_days,
    request,
):
    boundary = datetime(2026, 9, 9, tzinfo=UTC)
    cycle_start = datetime(2026, 9, 1, tzinfo=UTC)
    with time_machine.travel(boundary - timedelta(hours=12), tick=False):
        old = await create_billing_plan(monthly_price=9_990_000, included_minutes=10_000)
        cheap = await create_billing_plan(monthly_price=990_000, included_minutes=1_000)
        sub = await create_subscription(
            plan=old,
            current_period_start=datetime(2026, 8, 9, tzinfo=UTC),
            current_period_end=boundary,
            usage_anchor_day=1,
            usage_cycle_start=cycle_start,
            cycle_bundle_seconds_used=used,
            cycle_debit_minor=250,
            credit_balance=cheap.monthly_price + 100_000,
        )
        await PaymentService(db_session).change_plan(test_user.workspace_id, cheap.id)

    with time_machine.travel(boundary + timedelta(hours=settlement_hours), tick=False):
        assert (await _run_renewal(sub.id))["status"] == "renewed"
        sub = await _reload(db_session, sub.id)
        assert sub.plan_id == cheap.id
        assert sub.cycle_debit_minor == 250
        assert sub.credit_balance == 100_000
        if settlement_hours < 0:
            assert effective_plan(sub, utcnow()).id == old.id
            assert (await resolve_entitlement(sub)).included_seconds_remaining == 600_000 - used
            assert sub.cycle_bundle_seconds_used == used

    first_write = max(boundary + timedelta(days=first_write_days), boundary + timedelta(hours=settlement_hours))
    with time_machine.travel(first_write, tick=False):
        sub = await _reload(db_session, sub.id)
        rolled = first_write.month == 10
        expected_start = datetime(2026, 10, 1, tzinfo=UTC) if rolled else cycle_start
        expected_used = 0 if rolled else used
        expected_debit = 0 if rolled else 250
        elapsed_share = (old.included_minutes - cheap.included_minutes) * 60 * 8 // 30
        allowance = cheap.included_minutes * 60 + (0 if rolled else elapsed_share)
        expected_remaining = allowance - expected_used
        stored_usage = sub.cycle_bundle_seconds_used
        assert effective_plan(sub, first_write).id == cheap.id
        assert (await resolve_entitlement(sub)).included_seconds_remaining == expected_remaining
        assert sub.cycle_bundle_seconds_used == stored_usage
        call = await create_call(started_at=first_write)
        await capture_call_billing(db_session, call)
        await db_session.commit()
        sub = await _reload(db_session, sub.id)
        assert sub.usage_anchor_day == 1
        assert sub.usage_cycle_start == call.billing_cycle_start == expected_start
        assert sub.cycle_bundle_seconds_used == expected_used
        assert sub.cycle_debit_minor == expected_debit
        assert (await resolve_entitlement(sub)).included_seconds_remaining == expected_remaining
        history = (
            await db_session.execute(
                select(SubscriptionUsageCycle).where(
                    SubscriptionUsageCycle.subscription_id == sub.id,
                    SubscriptionUsageCycle.starts_at == cycle_start,
                )
            )
        ).scalar_one()
        assert history.bundle_seconds_used == used
        assert history.bundle_adjustment_seconds == 0
        assert history.debit_minor == 250
        assert call.billing_plan_id == cheap.id
        assert call.billing_included_seconds == (0 if rolled else used) + expected_remaining
        usage = CallUsage(test_user.workspace_id, call.id, 60)
        assert await price_running_total(usage) == await settle_call_usage(usage) == 0
        assert await settle_call_usage(usage) == 0
        sub = await _reload(db_session, sub.id)
        assert sub.cycle_bundle_seconds_used == expected_used + 60
        next_call = await create_call(started_at=first_write)
        await capture_call_billing(db_session, next_call)
        await db_session.commit()
        assert next_call.billing_included_seconds == call.billing_included_seconds
        assert (await resolve_entitlement(sub)).included_seconds_remaining == expected_remaining - 60
        assert sub.cycle_debit_minor == expected_debit
        assert sub.credit_balance == 100_000
        assert await billing_violations(db_session, test_user.workspace_id) == []
    request.getfixturevalue("time_machine").move_to(first_write, tick=False)


async def _uncaptured_calls(world, count, at):
    async with db_context() as db:
        plan = await db.get(BillingPlan, world.plan_id)
        calls = [
            Call(
                direction=CallDirectionEnum.OUTGOING,
                status=CallStatusEnum.COMPLETED,
                workspace_id=world.workspace_id,
                currency=plan.currency,
                called_number="+79990000001",
                outgoing_number="+79990000002",
                started_at=at,
                duration=120,
            )
            for _ in range(count)
        ]
        db.add_all(calls)
        await db.commit()
        return [call.id for call in calls]


@pytest.mark.parametrize("prepaid_usage_world", [False, True], indirect=True, ids=["divergent", "aligned"])
@pytest.mark.parametrize("writer_first", [False, True], ids=["capture-first", "writer-first"])
async def test_capture_financial_lock_defines_start_across_tariff_boundary(
    prepaid_usage_world,
    monkeypatch,
    writer_first,
):
    world = prepaid_usage_world
    boundary = datetime(2026, 9, 9, tzinfo=UTC)
    queued_at = boundary - timedelta(milliseconds=1)
    now = queued_at
    initial = await world.subscription()
    aligned = initial.usage_anchor_day == 9
    original_cycle = initial.usage_cycle_start
    captured = asyncio.Event()
    writer_locked = asyncio.Event()
    writer_attempted = asyncio.Event()
    capture_attempted = asyncio.Event()
    pids = {}
    monkeypatch.setattr("src.services.billing.utcnow", lambda: now)
    monkeypatch.setattr("src.services.ledger.utcnow", lambda: now)

    async def wait_for_blocked(db, waiter, holder):
        async def observe():
            while holder not in (await db.execute(select(func.pg_blocking_pids(waiter)))).scalar_one():
                pass

        await asyncio.wait_for(observe(), timeout=5)

    async def capture_lock(db, workspace_id):
        pids["capture"] = (await db.execute(select(func.pg_backend_pid()))).scalar_one()
        capture_attempted.set()
        subscription = await lock_workspace_subscription(db, workspace_id)
        captured.set()
        if not writer_first:
            await asyncio.wait_for(writer_attempted.wait(), timeout=5)
            await wait_for_blocked(db, pids["writer"], pids["capture"])
        return subscription

    monkeypatch.setattr("src.services.billing.lock_workspace_subscription", capture_lock)
    call_id = (await _uncaptured_calls(world, 1, None))[0]

    async def capture():
        if writer_first:
            await asyncio.wait_for(writer_locked.wait(), timeout=5)
        async with db_context() as db:
            call = await db.get(Call, call_id)
            started_at = await capture_call_billing(db, call)
            await db.commit()
            return started_at

    async def write():
        nonlocal now
        if not writer_first:
            await asyncio.wait_for(captured.wait(), timeout=5)
        async with db_context() as db:
            pids["writer"] = (await db.execute(select(func.pg_backend_pid()))).scalar_one()
            writer_attempted.set()
            subscription = await lock_workspace_subscription(db, world.workspace_id)
            writer_locked.set()
            if writer_first:
                await asyncio.wait_for(capture_attempted.wait(), timeout=5)
                await wait_for_blocked(db, pids["capture"], pids["writer"])
            now = boundary
            await apply_balance_delta(db, subscription, -1, BalanceReasonEnum.PHONE_RENTAL)
            await db.commit()

    started_at, _ = await asyncio.wait_for(asyncio.gather(capture(), write()), timeout=15)
    assert pids["capture"] != pids["writer"]
    expected_start = boundary if writer_first else queued_at
    expected_plan = initial.plan_id if writer_first else world.plan_id
    expected_cycle = boundary if aligned and writer_first else original_cycle
    expected_grant = (60_000 if aligned else 204_000) if writer_first else 600_000
    assert started_at == expected_start
    monkeypatch.setattr("src.services.billing.lock_workspace_subscription", lock_workspace_subscription)
    async with db_context() as db:
        call = await db.get(Call, call_id)
        facts = (call.started_at, call.billing_plan_id, call.billing_cycle_start, call.billing_included_seconds)
        assert facts == (expected_start, expected_plan, expected_cycle, expected_grant)
        assert await capture_call_billing(db, call) == expected_start
        await db.commit()

    expected_charge = 1_800 if writer_first and not aligned else 0
    usage = CallUsage(world.workspace_id, call_id, 120)
    assert await price_running_total(usage) == expected_charge
    assert await settle_call_usage(usage) == expected_charge
    assert await settle_call_usage(usage) == expected_charge
    subscription = await world.subscription()
    assert subscription.previous_plan_id == world.plan_id
    assert subscription.credit_balance == initial.credit_balance - 1 - expected_charge
    assert subscription.cycle_bundle_seconds_used == (
        (120 if writer_first else 0) if aligned else initial.cycle_bundle_seconds_used + (60 if writer_first else 120)
    )
    assert subscription.cycle_debit_minor == (1 if aligned else 251 + expected_charge)
    async with db_context() as db:
        cycles = {cycle.starts_at: cycle for cycle in (await db.execute(select(SubscriptionUsageCycle))).scalars()}
        old = cycles[original_cycle]
        assert old.bundle_adjustment_seconds == 0
        assert old.bundle_seconds_used == 203_940 + (0 if aligned and writer_first else 60 if writer_first else 120)
        assert old.debit_minor == (250 if aligned else 251 + expected_charge)
        if aligned:
            assert cycles[boundary].bundle_seconds_used == (120 if writer_first else 0)
            assert cycles[boundary].bundle_adjustment_seconds == 0
            assert cycles[boundary].debit_minor == 1
        charge = (await db.execute(select(CostEvent).where(CostEvent.call_id == call_id))).scalar_one()
        assert charge.amount_minor == expected_charge
        assert charge.detail["plan_id"] == str(expected_plan)
        assert charge.detail["usage_cycle_start"] == expected_cycle.isoformat()
        subscription = await lock_workspace_subscription(db, world.workspace_id)
        subscription.status = SubscriptionStatusEnum.CANCELLED
        subscription.spend_cap = 0
        await db.commit()
        replay = await db.get(Call, call_id)
        assert await capture_call_billing(db, replay) == expected_start
        assert (
            replay.started_at,
            replay.billing_plan_id,
            replay.billing_cycle_start,
            replay.billing_included_seconds,
        ) == facts
        await db.commit()


@pytest.mark.parametrize(
    "old_price,old_minutes,new_price,new_minutes,new_rate",
    [(990_000, 1_000, 990_000, 500, 2_500), (2_990_000, 3_000, 4_990_000, 2_500, 2_000)],
    ids=["old-sprout-to-new-sprout", "old-tree-to-oasis"],
)
@pytest.mark.parametrize("used", [0, 14_940, 15_000, 18_000])
async def test_a_smaller_immediate_tariff_preserves_funded_seconds_and_overage(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_call,
    old_price,
    old_minutes,
    new_price,
    new_minutes,
    new_rate,
    used,
):
    start = utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = add_months(1, start, 1)
    now = start + (end - start) / 2
    with time_machine.travel(now, tick=False):
        old = await create_billing_plan(
            monthly_price=old_price,
            included_minutes=old_minutes,
            is_current=False,
            is_active=False,
        )
        new = await create_billing_plan(
            monthly_price=new_price,
            included_minutes=new_minutes,
            price_per_extra_minute=new_rate,
        )
        sub = await create_subscription(
            plan=old,
            current_period_start=start,
            current_period_end=end,
            cycle_bundle_seconds_used=used,
        )
        await apply_balance_delta(db_session, sub, 2_000_000, BalanceReasonEnum.TOPUP)
        await db_session.commit()

        result = await PaymentService(db_session).change_plan(test_user.workspace_id, new.id)
        sub = await _reload(db_session, sub.id)
        remaining = (old_minutes + new_minutes) * 30 - used
        assert result.scheduled_change is None
        assert result.amount_charged == (new_price - old_price) // 2
        assert (await resolve_entitlement(sub)).included_seconds_remaining == remaining
        assert sub.cycle_bundle_seconds_used >= 0
        assert sub.usage_cycle_start == start
        assert sub.current_period_end == end
        assert sub.cycle_debit_minor == 0
        wallet = sub.credit_balance
        call = await create_call(started_at=now, duration=remaining + 60)
        await capture_call_billing(db_session, call)
        assert call.billing_included_seconds == used + remaining
        await db_session.commit()

        usage = CallUsage(test_user.workspace_id, call.id, remaining + 60)
        assert await price_running_total(usage) == new_rate
        assert await settle_call_usage(usage) == new_rate
        assert await settle_call_usage(usage) == new_rate
        sub = await _reload(db_session, sub.id)
        assert sub.credit_balance == wallet - new_rate
        assert sub.cycle_debit_minor == new_rate
        cycle = (
            await db_session.execute(
                select(SubscriptionUsageCycle).where(SubscriptionUsageCycle.subscription_id == sub.id)
            )
        ).scalar_one()
        assert cycle.bundle_seconds_used == used + remaining
        assert await billing_violations(db_session, test_user.workspace_id) == []


async def test_repeated_immediate_changes_reconcile_credit_without_resetting_usage(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_call,
):
    start = utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = add_months(1, start, 1)
    old = await create_billing_plan(monthly_price=990_000, included_minutes=1_000)
    sub = await create_subscription(plan=old, current_period_start=start, current_period_end=end)
    await apply_balance_delta(db_session, sub, 2_000_000, BalanceReasonEnum.TOPUP)
    await db_session.commit()
    consumed = 0
    for fraction, price, minutes, funded in (
        (0.5, 990_000, 500, 45_000),
        (0.75, 1_990_000, 250, 41_250),
        (0.875, 2_990_000, 2_000, 54_375),
    ):
        at = start + (end - start) * fraction
        with time_machine.travel(at, tick=False):
            plan = await create_billing_plan(monthly_price=price, included_minutes=minutes)
            await PaymentService(db_session).change_plan(test_user.workspace_id, plan.id)
            sub = await _reload(db_session, sub.id)
            assert sub.previous_plan_id is None
            assert sub.cycle_bundle_seconds_used >= 0
            assert sub.cycle_bundle_credit_seconds >= 0
            assert (await resolve_entitlement(sub)).included_seconds_remaining == funded - consumed
            assert sub.usage_cycle_start == start
            assert sub.current_period_end == end
            call = await create_call(started_at=at, duration=60)
            await capture_call_billing(db_session, call)
            assert call.billing_included_seconds == funded
            await db_session.commit()
            usage = CallUsage(test_user.workspace_id, call.id, 60)
            assert await settle_call_usage(usage) == 0
            assert await settle_call_usage(usage) == 0
            consumed += 60
            sub = await _reload(db_session, sub.id)
            assert (await resolve_entitlement(sub)).included_seconds_remaining == funded - consumed
            assert await capture_call_billing(db_session, call) == at
            assert call.billing_included_seconds == funded
            cycle = (
                await db_session.execute(
                    select(SubscriptionUsageCycle).where(SubscriptionUsageCycle.subscription_id == sub.id)
                )
            ).scalar_one()
            assert cycle.bundle_seconds_used == consumed
            assert sub.cycle_bundle_seconds_used - cycle.bundle_adjustment_seconds == consumed
    assert sub.cycle_bundle_credit_seconds == 0
    assert sub.credit_balance == 1_625_000
    assert sub.cycle_debit_minor == 0
    assert await billing_violations(db_session, test_user.workspace_id) == []


async def _smaller_bundle_terms(world, start, end):
    async with db_context() as db:
        sub = await lock_workspace_subscription(db, world.workspace_id)
        sub.billing_anchor_day = sub.usage_anchor_day = 1
        sub.current_period_start = sub.usage_cycle_start = start
        sub.current_period_end = end
        plan = BillingPlan(
            name="Smaller bundle",
            slug=f"smaller-{uuid4().hex}",
            tier="test",
            monthly_price=990_000,
            currency=sub.plan.currency,
            included_minutes=500,
            price_per_extra_minute=2_500,
            is_active=True,
        )
        db.add(plan)
        await db.commit()
        return plan.id


@pytest.mark.parametrize("change_first", [True, False])
async def test_old_call_settlement_and_credit_rebase_share_actual_consumption(
    committed_billing_world,
    monkeypatch,
    change_first,
):
    world = committed_billing_world
    start = utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = add_months(1, start, 1)
    at = start + (end - start) / 2
    with time_machine.travel(at, tick=False):
        plan_id = await _smaller_bundle_terms(world, start, end)
        old_call = await world.add_completed_call(duration=30_000)
        usage = CallUsage(world.workspace_id, old_call, 30_000)
        first_locked, second_waiting = asyncio.Event(), asyncio.Event()
        arrived = 0

        async def ordered_lock(db, workspace_id):
            nonlocal arrived
            arrived += 1
            if arrived == 1:
                sub = await lock_workspace_subscription(db, workspace_id)
                first_locked.set()
                await asyncio.wait_for(second_waiting.wait(), timeout=5)
                return sub
            second_waiting.set()
            return await lock_workspace_subscription(db, workspace_id)

        async def change():
            async with db_context() as db:
                await PaymentService(db).change_plan(world.workspace_id, plan_id)

        monkeypatch.setattr("src.services.billing.lock_workspace_subscription", ordered_lock)
        monkeypatch.setattr("src.services.payment_plan_change.lock_workspace_subscription", ordered_lock)
        first = asyncio.create_task(change() if change_first else settle_call_usage(usage))
        await asyncio.wait_for(first_locked.wait(), timeout=5)
        second = asyncio.create_task(settle_call_usage(usage) if change_first else change())
        results = await asyncio.wait_for(asyncio.gather(first, second), timeout=10)
        assert results == ([None, 0] if change_first else [0, None])
        async with db_context() as db:
            sub = await _reload(db, world.subscription_id)
            assert (await resolve_entitlement(sub)).included_seconds_remaining == 15_000
            cycle = (await db.execute(select(SubscriptionUsageCycle))).scalar_one()
            assert cycle.bundle_seconds_used == 30_000
            assert sub.cycle_bundle_seconds_used - cycle.bundle_adjustment_seconds == 30_000
            assert sub.cycle_bundle_seconds_used >= 0
            assert sub.cycle_bundle_credit_seconds >= 0
        new_call = await world.add_completed_call(duration=15_060)
        assert await settle_call_usage(CallUsage(world.workspace_id, new_call, 15_060)) == 2_500
        assert await settle_call_usage(usage) == 0
        async with db_context() as db:
            old, new = await db.get(Call, old_call), await db.get(Call, new_call)
            assert (old.billing_included_seconds, new.billing_included_seconds) == (60_000, 45_000)
            sub = await _reload(db, world.subscription_id)
            assert sub.credit_balance == 9_997_500
            assert sub.cycle_debit_minor == 2_500
            assert await billing_violations(db, world.workspace_id) == []


@pytest.mark.parametrize("late_settlement_first", [True, False])
async def test_credit_expires_on_rollover_without_repricing_late_calls(
    committed_billing_world,
    monkeypatch,
    late_settlement_first,
):
    world = committed_billing_world
    start = utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = add_months(1, start, 1)
    with time_machine.travel(start + (end - start) / 2, tick=False):
        plan_id = await _smaller_bundle_terms(world, start, end)
        async with db_context() as db:
            await PaymentService(db).change_plan(world.workspace_id, plan_id)
        old_call = await world.add_completed_call(duration=45_060)
    with time_machine.travel(end - timedelta(hours=12), tick=False):
        assert (await _run_renewal(world.subscription_id))["status"] == "renewed"
        sub = await world.subscription()
        assert sub.usage_cycle_start == start
        assert sub.cycle_bundle_credit_seconds == 15_000
    with time_machine.travel(end, tick=False):
        new_call = (await _uncaptured_calls(world, 1, end))[0]
        usage = CallUsage(world.workspace_id, old_call, 45_060)
        assert await price_running_total(usage) == 2_500
        first_locked, second_waiting = asyncio.Event(), asyncio.Event()
        arrived = 0

        async def ordered_lock(db, workspace_id):
            nonlocal arrived
            arrived += 1
            if arrived == 1:
                sub = await lock_workspace_subscription(db, workspace_id)
                first_locked.set()
                await asyncio.wait_for(second_waiting.wait(), timeout=5)
                return sub
            second_waiting.set()
            return await lock_workspace_subscription(db, workspace_id)

        async def capture():
            async with db_context() as db:
                call = await db.get(Call, new_call)
                await capture_call_billing(db, call)
                assert call.billing_included_seconds == 30_000
                assert call.billing_cycle_start == end
                await db.commit()

        monkeypatch.setattr("src.services.billing.lock_workspace_subscription", ordered_lock)
        first = asyncio.create_task(settle_call_usage(usage) if late_settlement_first else capture())
        await asyncio.wait_for(first_locked.wait(), timeout=5)
        second = asyncio.create_task(capture() if late_settlement_first else settle_call_usage(usage))
        results = await asyncio.wait_for(asyncio.gather(first, second), timeout=10)
        assert results == ([2_500, None] if late_settlement_first else [None, 2_500])
        assert await settle_call_usage(usage) == 2_500
        assert await settle_call_usage(CallUsage(world.workspace_id, new_call, 120)) == 0
        sub = await world.subscription()
        assert sub.cycle_bundle_seconds_used == 120
        assert sub.cycle_bundle_credit_seconds == 0
        assert sub.cycle_debit_minor == 0
        assert sub.credit_balance == 9_007_500
        async with db_context() as db:
            old = await db.get(Call, old_call)
            assert old.billing_included_seconds == 45_000
            cycles = list(
                (await db.execute(select(SubscriptionUsageCycle).order_by(SubscriptionUsageCycle.starts_at))).scalars()
            )
            assert [(cycle.bundle_seconds_used, cycle.bundle_adjustment_seconds) for cycle in cycles] == [
                (45_000, 0),
                (120, 0),
            ]
            assert await billing_violations(db, world.workspace_id) == []


@pytest.mark.parametrize("used", [0, 60_000, 144_000, 203_940])
async def test_an_upgrade_inside_the_blended_cycle_keeps_every_funded_second(prepaid_usage_world, used):
    world = prepaid_usage_world
    cycle_days, downgrade_day, upgrade_day = 30, 8, 9
    with time_machine.travel(datetime(2026, 9, 1, tzinfo=UTC) + timedelta(days=upgrade_day), tick=False):
        async with db_context() as db:
            subscription = await lock_workspace_subscription(db, world.workspace_id)
            subscription.cycle_bundle_seconds_used = used
            await db.commit()
        async with db_context() as db:
            before = await _reload(db, world.subscription_id)
            cheap, old = before.plan, before.previous_plan
            assert before.cycle_bundle_seconds_used == used
            funded = (
                (
                    old.included_minutes * downgrade_day
                    + cheap.included_minutes * (upgrade_day - downgrade_day)
                    + old.included_minutes * (cycle_days - upgrade_day)
                )
                * 60
                // cycle_days
            )
            await PaymentService(db).change_plan(world.workspace_id, world.plan_id)
        async with db_context() as db:
            sub = await _reload(db, world.subscription_id)
            assert sub.plan_id == world.plan_id
            assert sub.previous_plan_id is None
            assert (await resolve_entitlement(sub)).included_seconds_remaining == funded - used
            assert await billing_violations(db, world.workspace_id) == []


async def test_competing_boundary_captures_and_settlements_share_one_blended_grant(prepaid_usage_world, monkeypatch):
    world = prepaid_usage_world
    boundary = datetime(2026, 9, 9, tzinfo=UTC)
    with time_machine.travel(boundary, tick=False):
        call_ids = await _uncaptured_calls(world, 2, boundary)
        loaded = 0
        both_loaded = asyncio.Event()

        async def capture(call_id):
            nonlocal loaded
            async with db_context() as db:
                stale = await _reload(db, world.subscription_id)
                assert stale.previous_plan_id == world.plan_id
                assert cycle_allowance_seconds(stale, stale.plan, boundary) == 204_000
                call = await db.get(Call, call_id)
                loaded += 1
                if loaded == 2:
                    both_loaded.set()
                await asyncio.wait_for(both_loaded.wait(), timeout=5)
                await capture_call_billing(db, call)
                await db.commit()
                return call.billing_included_seconds

        assert await asyncio.wait_for(asyncio.gather(*(capture(call_id) for call_id in call_ids)), timeout=10) == [
            204_000,
            204_000,
        ]
        sub = await world.subscription()
        assert sub.previous_plan_id == world.plan_id
        assert sub.cycle_bundle_seconds_used == 203_940
        assert sub.cycle_debit_minor == 250
        assert sub.credit_balance == 9_009_750

        arrived = 0
        all_ready = asyncio.Event()

        async def contend(db, workspace_id):
            nonlocal arrived
            arrived += 1
            if arrived == 3:
                all_ready.set()
            await asyncio.wait_for(all_ready.wait(), timeout=5)
            return await lock_workspace_subscription(db, workspace_id)

        monkeypatch.setattr("src.services.billing.lock_workspace_subscription", contend)
        first, duplicate, second = await asyncio.wait_for(
            asyncio.gather(
                *(
                    settle_call_usage(CallUsage(world.workspace_id, call_id, 120))
                    for call_id in [call_ids[0], *call_ids]
                )
            ),
            timeout=10,
        )
        assert first == duplicate
        assert sorted([first, second]) == [1_800, 3_600]
        sub = await world.subscription()
        assert sub.cycle_bundle_seconds_used == 204_000
        assert sub.cycle_debit_minor == 5_650
        assert sub.credit_balance == 9_004_350
        assert len(await world.cost_events()) == 2
        async with db_context() as db:
            cycle = (await db.execute(select(SubscriptionUsageCycle))).scalar_one()
            assert cycle.bundle_seconds_used == 204_000
            assert cycle.bundle_adjustment_seconds == 0
            assert cycle.debit_minor == 5_650
            assert await billing_violations(db, world.workspace_id) == []


@pytest.mark.parametrize("late_settlement_first", [True, False])
async def test_late_old_cycle_settlement_cannot_spend_the_new_month(
    prepaid_usage_world,
    monkeypatch,
    late_settlement_first,
):
    world = prepaid_usage_world
    with time_machine.travel(datetime(2026, 9, 8, 12, tzinfo=UTC), tick=False):
        old_call_id = await world.add_completed_call(duration=396_120)
    at = datetime(2026, 10, 1, tzinfo=UTC)
    with time_machine.travel(at, tick=False):
        new_call_id = (await _uncaptured_calls(world, 1, at))[0]
        old_usage = CallUsage(world.workspace_id, old_call_id, 396_120)
        assert await price_running_total(old_usage) == 1_200
        first_locked = asyncio.Event()
        second_waiting = asyncio.Event()
        arrived = 0

        async def ordered_lock(db, workspace_id):
            nonlocal arrived
            arrived += 1
            if arrived == 1:
                sub = await lock_workspace_subscription(db, workspace_id)
                first_locked.set()
                await asyncio.wait_for(second_waiting.wait(), timeout=5)
                return sub
            second_waiting.set()
            return await lock_workspace_subscription(db, workspace_id)

        async def capture():
            async with db_context() as db:
                call = await db.get(Call, new_call_id)
                await capture_call_billing(db, call)
                await db.commit()
                assert call.billing_included_seconds == 60_000
                assert call.billing_cycle_start == at
                assert call.billing_plan_id != world.plan_id

        monkeypatch.setattr("src.services.billing.lock_workspace_subscription", ordered_lock)
        first = asyncio.create_task(settle_call_usage(old_usage) if late_settlement_first else capture())
        await asyncio.wait_for(first_locked.wait(), timeout=5)
        second = asyncio.create_task(capture() if late_settlement_first else settle_call_usage(old_usage))
        results = await asyncio.wait_for(asyncio.gather(first, second), timeout=10)
        assert results == ([1_200, None] if late_settlement_first else [None, 1_200])
        assert await settle_call_usage(old_usage) == 1_200
        assert await settle_call_usage(CallUsage(world.workspace_id, new_call_id, 120)) == 0
        sub = await world.subscription()
        assert sub.cycle_bundle_seconds_used == 120
        assert sub.cycle_debit_minor == 0
        assert sub.credit_balance == 9_008_550
        assert sub.usage_cycle_start == at
        assert sub.usage_anchor_day == 1
        assert sub.previous_plan_id is None
        async with db_context() as db:
            captured_old = await db.get(Call, old_call_id)
            assert captured_old.billing_plan_id == world.plan_id
            assert captured_old.billing_cycle_start == datetime(2026, 9, 1, tzinfo=UTC)
            assert captured_old.billing_included_seconds == 600_000
            cycles = list(
                (await db.execute(select(SubscriptionUsageCycle).order_by(SubscriptionUsageCycle.starts_at))).scalars()
            )
            assert len(cycles) == 2
            old_cycle, current_cycle = cycles
            assert (old_cycle.bundle_seconds_used, old_cycle.bundle_adjustment_seconds, old_cycle.debit_minor) == (
                600_000,
                0,
                1_450,
            )
            assert (
                current_cycle.bundle_seconds_used,
                current_cycle.bundle_adjustment_seconds,
                current_cycle.debit_minor,
            ) == (120, 0, 0)
            wallet_credits = list(
                (await db.execute(select(BalanceEntry).where(BalanceEntry.delta_minor > 0))).scalars()
            )
            assert len(wallet_credits) == 1
            assert wallet_credits[0].reason == BalanceReasonEnum.TOPUP
            assert await billing_violations(db, world.workspace_id) == []


@pytest.mark.parametrize("first_writer", ["old_call", "rental", "upgrade"])
async def test_a_financial_write_spends_the_blended_allowance_without_ending_it(prepaid_usage_world, first_writer):
    world = prepaid_usage_world
    with time_machine.travel(datetime(2026, 9, 8, 12, tzinfo=UTC), tick=False):
        old_call_id = await world.add_completed_call(duration=60)
    boundary = datetime(2026, 9, 9, tzinfo=UTC)
    with time_machine.travel(boundary, tick=False):
        if first_writer == "old_call":
            assert await settle_call_usage(CallUsage(world.workspace_id, old_call_id, 60)) == 0
            expected = 204_000, 0, 250, 9_009_750, world.plan_id
        else:
            async with db_context() as db:
                if first_writer == "rental":
                    sub = await lock_workspace_subscription(db, world.workspace_id)
                    await apply_balance_delta(db, sub, -500, BalanceReasonEnum.PHONE_RENTAL)
                    await db.commit()
                    expected = 203_940, 60, 750, 9_009_250, world.plan_id
                else:
                    await PaymentService(db).change_plan(world.workspace_id, world.plan_id)
                    expected = 203_940, 396_060, 250, 9_750, None
        for instant in (boundary, boundary + timedelta(days=10)):
            with time_machine.travel(instant, tick=False):
                async with db_context() as db:
                    sub = await _reload(db, world.subscription_id)
                    assert (
                        sub.cycle_bundle_seconds_used,
                        (await resolve_entitlement(sub)).included_seconds_remaining,
                        sub.cycle_debit_minor,
                        sub.credit_balance,
                        sub.previous_plan_id,
                    ) == expected
                    assert sub.usage_anchor_day == 1
                    assert sub.usage_cycle_start == datetime(2026, 9, 1, tzinfo=UTC)
                    assert await billing_violations(db, world.workspace_id) == []


@pytest.mark.parametrize("seconds_left", [0.1, 43_200])
async def test_a_downgrade_preview_and_execution_move_no_money_even_at_the_rounding_boundary(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    seconds_left,
):
    now = utcnow()
    with time_machine.travel(now, tick=False):
        old = await create_billing_plan(monthly_price=9_990_000)
        cheap = await create_billing_plan(monthly_price=990_000)
        sub = await create_subscription(plan=old, current_period_end=now + timedelta(seconds=seconds_left))
        service = PaymentService(db_session)
        preview = await service.preview_plan_change(test_user.workspace_id, cheap.id)
        assert preview.direction == PlanChangeDirectionEnum.DOWNGRADE
        assert (
            preview.net_credit == preview.net_charge == preview.credit_for_remaining == preview.new_prorated_cost == 0
        )
        result = await service.change_plan(test_user.workspace_id, cheap.id)
        assert result.scheduled_change is not None
        assert result.amount_charged == result.credit_applied == 0
        assert (await _reload(db_session, sub.id)).plan_id == old.id


@pytest.mark.parametrize("catalog_change", ["repriced", "withdrawn"])
@pytest.mark.parametrize("issued_version", [1, 2])
@pytest.mark.time_machine(datetime(2026, 9, 8, 12, tzinfo=UTC), tick=False)
async def test_an_issued_renewal_honors_its_terms_after_a_catalogue_change(
    db_session,
    test_user,
    test_client,
    auth_headers_for,
    create_billing_plan,
    create_subscription,
    create_payment,
    catalog_change,
    issued_version,
):
    now = datetime(2026, 9, 8, 12, tzinfo=UTC)
    with time_machine.travel(now, tick=False):
        old = await create_billing_plan(monthly_price=2_990_000)
        cheap = await create_billing_plan(monthly_price=990_000)
        sub = await create_subscription(plan=old, current_period_end=now + timedelta(hours=12))
        service = PaymentService(db_session)
        await service.change_plan(test_user.workspace_id, cheap.id)
        if issued_version == 2:
            cheap = await _publish_new_plan_version(db_session, cheap, 1_090_000)
        starts_at, ends_at = renewal_bounds(sub)
        payment = await create_payment(
            amount=cheap.monthly_price,
            plan_id=cheap.id,
            subscription_id=sub.id,
            service_period_start=starts_at,
            service_period_end=ends_at,
            provider_transaction_id="pinned-renewal",
        )
        with pytest.raises(RenewalPaymentPending):
            await service.cancel_scheduled_plan_change(test_user.workspace_id)
        if catalog_change == "repriced":
            await _publish_new_plan_version(db_session, cheap, 1_190_000)
        else:
            cheap.is_active = False
            await db_session.commit()
        response = await test_client.get("/billing/overview", headers=auth_headers_for(test_user))
        assert response.status_code == 200
        overview = response.json()
        assert overview["scheduled_change"]["plan"]["id"] == str(cheap.id)
        assert overview["scheduled_change"]["applies_at"] == starts_at.isoformat().replace("+00:00", "Z")
        assert overview["renewal_price_minor"] == cheap.monthly_price
        assert overview["can_cancel_scheduled_change"] is False
        event = WebhookEvent(
            WebhookEventType.PAYMENT_SUCCEEDED,
            payment.provider_transaction_id,
            payment.amount,
            payment.currency.value,
            {"payment_id": str(payment.id)},
        )
        with patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock):
            await service.process_payment_webhook(event, payment.payment_provider)
            await service.process_payment_webhook(event, payment.payment_provider)
        sub = await _reload(db_session, sub.id)
        await db_session.refresh(payment)
        assert (sub.current_period_start, sub.current_period_end) == (starts_at, ends_at)
        assert sub.plan_id == cheap.id
        assert effective_plan(sub, now).id == old.id
        assert payment.wallet_credit_minor == 0
        invoices = (await db_session.execute(select(Invoice).where(Invoice.payment_id == payment.id))).scalars().all()
        assert len(invoices) == 1
        assert invoices[0].subtotal == cheap.monthly_price


async def test_a_downgrade_is_scheduled_for_the_period_end_and_moves_no_money(
    db_session,
    test_user,
    cheaper_plan,
    pricier_plan,
    create_subscription,
):
    period_end = utcnow() + timedelta(days=20)
    sub = await create_subscription(plan=pricier_plan, current_period_end=period_end, credit_balance=7_000)
    await db_session.commit()

    result = await PaymentService(db_session).change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=cheaper_plan.id,
    )

    assert result.invoice is None
    assert result.amount_charged == 0
    assert result.credit_applied == 0
    assert result.scheduled_change is not None
    assert result.scheduled_change.plan.id == cheaper_plan.id
    assert result.scheduled_change.applies_at == period_end

    refreshed = await _reload(db_session, sub.id)
    assert refreshed.plan_id == pricier_plan.id
    assert refreshed.pending_plan_id == cheaper_plan.id
    assert refreshed.credit_balance == 7_000
    invoices = (
        await db_session.execute(
            select(func.count()).select_from(Invoice).where(Invoice.workspace_id == test_user.workspace_id)
        )
    ).scalar()
    assert invoices == 0


@pytest.mark.parametrize("status", [SubscriptionStatusEnum.ACTIVE, SubscriptionStatusEnum.PAST_DUE])
async def test_an_unpaid_scheduled_change_can_be_cancelled_after_coverage_expires(
    db_session,
    test_client,
    auth_headers,
    create_subscription,
    cheaper_plan,
    pricier_plan,
    status,
):
    sub = await create_subscription(plan=pricier_plan, current_period_end=utcnow() + timedelta(days=1))
    service = PaymentService(db_session)
    await service.change_plan(sub.workspace_id, cheaper_plan.id)
    sub.status = status
    sub.current_period_end = utcnow() - timedelta(days=1)
    sub.next_retry_at = utcnow() + timedelta(days=1)
    await db_session.commit()

    response = await test_client.get("/billing/overview", headers=auth_headers)
    assert response.status_code == 200
    overview = response.json()
    assert overview["can_change_plan"] is False
    assert overview["can_cancel_scheduled_change"] is True
    assert overview["scheduled_change"]["plan"]["id"] == str(cheaper_plan.id)
    response = await test_client.post("/billing/change-plan/cancel-scheduled", headers=auth_headers)
    assert response.status_code == 200
    assert (await _reload(db_session, sub.id)).pending_plan_id is None


async def test_an_upgrade_still_lands_immediately(
    db_session,
    test_user,
    cheaper_plan,
    pricier_plan,
    create_subscription,
):
    sub = await create_subscription(
        plan=cheaper_plan,
        current_period_end=utcnow() + timedelta(days=20),
        credit_balance=500_000,
    )
    await db_session.commit()

    result = await PaymentService(db_session).change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=pricier_plan.id,
    )

    assert result.scheduled_change is None
    assert result.invoice is not None
    assert result.amount_charged > 0

    refreshed = await _reload(db_session, sub.id)
    assert refreshed.plan_id == pricier_plan.id
    assert refreshed.pending_plan_id is None


async def test_the_renewal_moves_the_subscription_onto_the_scheduled_plan_and_charges_its_price(
    db_session,
    test_user,
    cheaper_plan,
    pricier_plan,
    create_subscription,
):
    sub = await create_subscription(
        plan=pricier_plan,
        current_period_end=utcnow() + timedelta(hours=1),
        credit_balance=cheaper_plan.monthly_price,
    )
    await db_session.commit()

    await PaymentService(db_session).change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=cheaper_plan.id,
    )

    result = await _run_renewal(sub.id)

    assert result["status"] == "renewed"
    refreshed = await _reload(db_session, sub.id)
    assert refreshed.plan_id == cheaper_plan.id
    assert refreshed.pending_plan_id is None
    assert refreshed.credit_balance == 0
    invoice = (
        (
            await db_session.execute(
                select(Invoice)
                .where(Invoice.workspace_id == test_user.workspace_id)
                .order_by(Invoice.created_at.desc())
            )
        )
        .scalars()
        .first()
    )
    assert invoice is not None
    assert invoice.subtotal == cheaper_plan.monthly_price
    assert invoice.credit_applied == cheaper_plan.monthly_price


async def test_a_scheduled_change_can_be_cancelled_before_the_period_ends(
    db_session,
    test_user,
    cheaper_plan,
    pricier_plan,
    create_subscription,
):
    sub = await create_subscription(plan=pricier_plan, current_period_end=utcnow() + timedelta(days=20))
    await db_session.commit()

    service = PaymentService(db_session)
    await service.change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=cheaper_plan.id,
    )
    await service.cancel_scheduled_plan_change(test_user.workspace_id)

    refreshed = await _reload(db_session, sub.id)
    assert refreshed.pending_plan_id is None
    assert refreshed.plan_id == pricier_plan.id

    with pytest.raises(NoScheduledPlanChange):
        await service.cancel_scheduled_plan_change(test_user.workspace_id)


async def test_cancelling_the_subscription_drops_the_scheduled_change(
    db_session,
    test_user,
    cheaper_plan,
    pricier_plan,
    create_subscription,
):
    sub = await create_subscription(plan=pricier_plan, current_period_end=utcnow() + timedelta(days=20))
    await db_session.commit()

    service = PaymentService(db_session)
    await service.change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=cheaper_plan.id,
    )
    await service.cancel_subscription(test_user.workspace_id)

    refreshed = await _reload(db_session, sub.id)
    assert refreshed.cancel_at_period_end is True
    assert refreshed.pending_plan_id is None


async def test_a_second_downgrade_replaces_the_first(
    db_session,
    test_user,
    cheaper_plan,
    pricier_plan,
    create_billing_plan,
    create_subscription,
):
    middle_plan = await create_billing_plan(slug="scheduled-middle", monthly_price=200_000)
    sub = await create_subscription(plan=pricier_plan, current_period_end=utcnow() + timedelta(days=20))
    await db_session.commit()

    service = PaymentService(db_session)
    await service.change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=middle_plan.id,
    )
    await service.change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=cheaper_plan.id,
    )

    refreshed = await _reload(db_session, sub.id)
    assert refreshed.pending_plan_id == cheaper_plan.id


async def test_an_upgrade_after_a_scheduled_downgrade_clears_the_schedule(
    db_session,
    test_user,
    cheaper_plan,
    pricier_plan,
    create_billing_plan,
    create_subscription,
):
    middle_plan = await create_billing_plan(slug="scheduled-middle-up", monthly_price=200_000)
    sub = await create_subscription(
        plan=middle_plan,
        current_period_end=utcnow() + timedelta(days=20),
        credit_balance=500_000,
    )
    await db_session.commit()

    service = PaymentService(db_session)
    await service.change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=cheaper_plan.id,
    )
    await service.change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=pricier_plan.id,
    )

    refreshed = await _reload(db_session, sub.id)
    assert refreshed.plan_id == pricier_plan.id
    assert refreshed.pending_plan_id is None


async def test_a_scheduled_change_onto_a_withdrawn_plan_leaves_the_customer_on_the_current_plan(
    db_session,
    test_user,
    cheaper_plan,
    pricier_plan,
    create_subscription,
):
    sub = await create_subscription(
        plan=pricier_plan,
        current_period_end=utcnow() + timedelta(hours=1),
        credit_balance=pricier_plan.monthly_price,
    )
    await db_session.commit()

    await PaymentService(db_session).change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=cheaper_plan.id,
    )
    cheaper_plan.is_active = False
    await db_session.commit()

    result = await _run_renewal(sub.id)

    assert result["status"] == "renewed"
    refreshed = await _reload(db_session, sub.id)
    assert refreshed.plan_id == pricier_plan.id
    assert refreshed.pending_plan_id is None
    assert refreshed.status == SubscriptionStatusEnum.ACTIVE


async def test_the_downgrade_does_not_land_while_the_paid_period_is_still_running(
    db_session,
    test_user,
    cheaper_plan,
    pricier_plan,
    create_subscription,
):
    sub = await create_subscription(
        plan=pricier_plan,
        current_period_end=utcnow() + RENEWAL_DUE_LEAD / 2,
        provider_token=None,
        credit_balance=0,
    )
    await db_session.commit()

    await PaymentService(db_session).change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=cheaper_plan.id,
    )

    result = await _run_renewal(sub.id)

    assert result == {"status": "skipped", "reason": "no_token_within_grace"}
    refreshed = await _reload(db_session, sub.id)
    assert refreshed.plan_id == pricier_plan.id
    assert refreshed.pending_plan_id == cheaper_plan.id
    entitlement = await resolve_entitlement(refreshed)
    assert entitlement.included_seconds_remaining == pricier_plan.included_minutes * 60


async def test_a_renewal_the_bank_never_settles_leaves_the_schedule_standing(
    db_session,
    test_user,
    cheaper_plan,
    pricier_plan,
    create_subscription,
):
    sub = await create_subscription(
        plan=pricier_plan,
        current_period_end=utcnow() + timedelta(hours=1),
        provider_token=None,
        credit_balance=0,
    )
    await db_session.commit()

    await PaymentService(db_session).change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=cheaper_plan.id,
    )

    assert (await _run_renewal(sub.id))["reason"] == "no_token_within_grace"
    assert (await _run_renewal(sub.id))["reason"] == "no_token_within_grace"

    refreshed = await _reload(db_session, sub.id)
    assert refreshed.plan_id == pricier_plan.id
    assert refreshed.pending_plan_id == cheaper_plan.id


async def test_a_plan_price_change_carries_the_schedule_onto_the_new_version(
    db_session,
    test_user,
    cheaper_plan,
    pricier_plan,
    create_subscription,
):
    sub = await create_subscription(
        plan=pricier_plan,
        current_period_end=utcnow() + timedelta(hours=1),
        credit_balance=cheaper_plan.monthly_price * 2,
    )
    await db_session.commit()

    await PaymentService(db_session).change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=cheaper_plan.id,
    )
    raised_price = cheaper_plan.monthly_price + 50_000
    await _publish_new_plan_version(db_session, cheaper_plan, raised_price)

    result = await _run_renewal(sub.id)

    assert result["status"] == "renewed"
    refreshed = await _reload(db_session, sub.id)
    assert refreshed.plan.slug == cheaper_plan.slug
    assert refreshed.plan_id != cheaper_plan.id
    assert refreshed.plan.monthly_price == raised_price
    assert refreshed.pending_plan_id is None
    invoice = (
        (
            await db_session.execute(
                select(Invoice)
                .where(Invoice.workspace_id == test_user.workspace_id)
                .order_by(Invoice.created_at.desc())
            )
        )
        .scalars()
        .first()
    )
    assert invoice.subtotal == raised_price


@pytest.mark.breaks_money_specification
async def test_a_schedule_onto_a_plan_we_can_no_longer_sell_is_a_money_violation(
    db_session,
    test_user,
    cheaper_plan,
    pricier_plan,
    create_subscription,
):
    await create_subscription(plan=pricier_plan, current_period_end=utcnow() + timedelta(days=20))
    await db_session.commit()

    await PaymentService(db_session).change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=cheaper_plan.id,
    )
    cheaper_plan.is_active = False
    await db_session.commit()

    broken = await billing_violations(db_session, test_user.workspace_id)

    assert [v.invariant for v in broken] == ["scheduled_change_is_servable"]


@pytest.mark.breaks_money_specification
async def test_a_cancelled_subscription_still_carrying_a_schedule_is_a_money_violation(
    db_session,
    test_user,
    cheaper_plan,
    pricier_plan,
    create_subscription,
):
    sub = await create_subscription(plan=pricier_plan, current_period_end=utcnow() + timedelta(days=20))
    sub.pending_plan_id = cheaper_plan.id
    sub.status = SubscriptionStatusEnum.CANCELLED
    await db_session.commit()

    broken = await billing_violations(db_session, test_user.workspace_id)

    assert "scheduled_change_is_servable" in [v.invariant for v in broken]


async def test_the_schedule_reader_never_touches_the_lazy_plan_relationship(
    db_session,
    test_user,
    cheaper_plan,
    pricier_plan,
    create_subscription,
):
    sub = await create_subscription(plan=pricier_plan, current_period_end=utcnow() + timedelta(days=20))
    await db_session.commit()

    await PaymentService(db_session).change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=cheaper_plan.id,
    )
    await db_session.commit()
    db_session.expunge_all()

    bare = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()

    assert await payment_renews_this_subscription(db_session, bare, cheaper_plan.id) is True
    assert await payment_renews_this_subscription(db_session, bare, pricier_plan.id) is True
    assert await payment_renews_this_subscription(db_session, bare, uuid4()) is False
