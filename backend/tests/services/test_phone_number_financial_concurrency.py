import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import time_machine
from sqlalchemy import select, text

from src.enums.billing import (
    BalanceReasonEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
)
from src.enums.common import CurrencyEnum, WorkspaceRoleEnum
from src.enums.telephony import CallStatusEnum, PhoneNumberSourceEnum, PhoneNumberStatusEnum, SipTransportEnum
from src.infrastructure.db import async_session_maker
from src.models.balance_entry import BalanceEntry
from src.models.billing import Payment, Subscription
from src.models.call import Call
from src.models.financial_archive import FinancialArchive
from src.models.pending_external_deletion import PendingExternalDeletion
from src.models.phone_number import PhoneNumber
from src.models.usage_cycle import SubscriptionUsageCycle
from src.models.workspace import Workspace
from src.models.workspace_membership import WorkspaceMembership
from src.schemas.phone_number import ByocForwardingCreate, PhoneNumberRentalRequest
from src.services.compliance import RentalInFlightPreventsDeletion
from src.services.cost_tracking import record_rental_cost
from src.services.financial_lock import lock_workspace_subscription
from src.services.ledger import apply_balance_delta, outstanding_shortfall
from src.services.numbers import AttachedRental, NumberManagementError, RentalQuote
from src.services.payment import PaymentService
from src.services.payment_metadata import RENTAL_COMPENSATION_PENDING_KEY
from src.services.phone_number import PhoneNumberService
from src.services.subscription_period import grant_period
from src.services.subscription_state import transition
from src.services.user import UserService
from src.taskiq.tasks.billing import (
    process_phone_renewal_task,
    reconcile_provisioning_phones_task,
    release_unreleased_cancelled_phones_task,
)
from src.utils.time_utils import utcnow
from tests.conftest import FakeRentalManager, FakeSipTrunkManager


async def _wait_for_database_waiter(holder_pid):
    async with async_session_maker() as observer:
        async with asyncio.timeout(5):
            while not await observer.scalar(
                text(
                    "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE NOT granted AND :holder = ANY(pg_blocking_pids(pid)))"
                ),
                {"holder": holder_pid},
            ):
                await asyncio.sleep(0.01)


async def test_stale_sip_recovery_skips_a_line_being_activated(committed_billing_world):
    async with async_session_maker() as writer:
        phone = PhoneNumber(
            workspace_id=committed_billing_world.workspace_id,
            phone_number="+74951230099",
            source=PhoneNumberSourceEnum.BYOC_SIP,
            status=PhoneNumberStatusEnum.PROVISIONING,
            updated_at=utcnow() - timedelta(minutes=20),
        )
        writer.add(phone)
        await writer.commit()
        phone.status = PhoneNumberStatusEnum.ACTIVE
        await writer.flush()
        async with asyncio.timeout(5):
            result = await reconcile_provisioning_phones_task()
        assert result["sip_failed"] == 0
        await writer.commit()
        await writer.refresh(phone)
        assert phone.status == PhoneNumberStatusEnum.ACTIVE and phone.last_test_result is None


async def _phone_phase(phase, workspace_id, phone_id, manager):
    if phase == "renewal":
        return await process_phone_renewal_task(str(phone_id))
    async with async_session_maker() as session:
        service = PhoneNumberService(session, rental_manager_factory=lambda _country: manager)
        if phase == "compensate":
            await service._compensate_provisional_attach(phone_id, workspace_id, "exolve")
        elif phase == "finalize_pool":
            await service._finalize_pool_claim(
                phone_id,
                workspace_id,
                37_000,
                PhoneNumberSourceEnum.PROVIDER_RENTED,
                "exolve",
            )
        elif phase == "claim_pool":
            await service._claim_pooled_number(
                workspace_id,
                "RU",
                PhoneNumberSourceEnum.PROVIDER_RENTED,
                None,
                None,
                {},
                None,
                None,
                "exolve",
            )
        else:
            await service.revive_suspended_phones(workspace_id)
            await session.commit()


@pytest.mark.parametrize("phase", ["renewal", "compensate", "finalize_pool", "claim_pool", "revive"])
async def test_phone_money_waits_for_workspace_without_holding_phone(committed_billing_world, phase):
    world = committed_billing_world
    status = {
        "renewal": PhoneNumberStatusEnum.ACTIVE,
        "compensate": PhoneNumberStatusEnum.PROVISIONING,
        "finalize_pool": PhoneNumberStatusEnum.PROVISIONING,
        "claim_pool": PhoneNumberStatusEnum.POOLED,
        "revive": PhoneNumberStatusEnum.SUSPENDED,
    }[phase]
    async with async_session_maker() as session:
        phone = PhoneNumber(
            phone_number=f"+7{uuid4().int % 10**10:010d}",
            workspace_id=None if phase == "claim_pool" else world.workspace_id,
            source=PhoneNumberSourceEnum.PROVIDER_RENTED,
            status=status,
            country_code="RU",
            monthly_fee_minor=37_000,
            next_charged_at=utcnow() - timedelta(days=1),
            pooled_at=utcnow() - timedelta(days=8) if phase == "claim_pool" else None,
            sip_provider_resource_id=uuid4().hex,
        )
        session.add(phone)
        if phase == "compensate":
            phone.rental_reservation_id = uuid4()
            subscription = await lock_workspace_subscription(session, world.workspace_id)
            await apply_balance_delta(
                session,
                subscription,
                -37_000,
                BalanceReasonEnum.PHONE_RENTAL,
                {"phone_id": str(phone.id), "rental_reservation_id": str(phone.rental_reservation_id)},
            )
            record_rental_cost(session, world.workspace_id, phone.id, 37_000, "rental_attach_provisional", "exolve")
        await session.commit()
        phone_id = phone.id

    manager = FakeRentalManager()
    task = None
    try:
        async with async_session_maker() as owner:
            await lock_workspace_subscription(owner, world.workspace_id)
            holder_pid = await owner.scalar(text("SELECT pg_backend_pid()"))
            task = asyncio.create_task(_phone_phase(phase, world.workspace_id, phone_id, manager))
            await _wait_for_database_waiter(holder_pid)
            await owner.execute(select(PhoneNumber).where(PhoneNumber.id == phone_id).with_for_update(nowait=True))
            await owner.commit()
        await asyncio.wait_for(task, 10)
    finally:
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    subscription = await world.subscription()
    expected_delta = 0 if phase == "compensate" else -37_000
    assert subscription.credit_balance == 10_000_000 + expected_delta
    async with async_session_maker() as session:
        phone = await session.get(PhoneNumber, phone_id)
        if phase == "compensate":
            assert phone.status == PhoneNumberStatusEnum.POOLED
            assert phone.workspace_id is None
            assert phone.sip_provider_resource_id is not None
        else:
            assert phone.status == PhoneNumberStatusEnum.ACTIVE
            assert phone.workspace_id == world.workspace_id
    assert sum(event.amount_minor for event in await world.cost_events()) == 37_000


async def test_attach_fee_settlement_waits_without_holding_phone(committed_billing_world):
    world = committed_billing_world
    provider_started = asyncio.Event()
    provider_return = asyncio.Event()

    class PausedRentalManager(FakeRentalManager):
        async def attach(self, spec):
            provider_started.set()
            await provider_return.wait()
            return await super().attach(spec)

    manager = PausedRentalManager(
        quote=RentalQuote(monthly_fee_minor=37_000),
        attach=AttachedRental(
            provider_resource_id=uuid4().hex,
            e164_number=f"+7{uuid4().int % 10**10:010d}",
            monthly_fee_minor=35_000,
        ),
    )

    async def purchase():
        async with async_session_maker() as session:
            return await PhoneNumberService(session, rental_manager_factory=lambda _country: manager).rent_phone_number(
                PhoneNumberRentalRequest(country_code="RU", category_name="RU MOBILE", region_id="1"),
                world.workspace_id,
            )

    task = asyncio.create_task(purchase())
    try:
        await asyncio.wait_for(provider_started.wait(), 5)
        async with async_session_maker() as owner:
            await lock_workspace_subscription(owner, world.workspace_id)
            phone_id = await owner.scalar(select(PhoneNumber.id).where(PhoneNumber.workspace_id == world.workspace_id))
            holder_pid = await owner.scalar(text("SELECT pg_backend_pid()"))
            provider_return.set()
            await _wait_for_database_waiter(holder_pid)
            await owner.execute(select(PhoneNumber).where(PhoneNumber.id == phone_id).with_for_update(nowait=True))
            await owner.commit()
        phone = await asyncio.wait_for(task, 10)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert phone.status == PhoneNumberStatusEnum.ACTIVE
    assert (await world.subscription()).credit_balance == 10_000_000 - 35_000
    assert sum(event.amount_minor for event in await world.cost_events()) == 35_000


async def test_cancelled_phone_reaper_rechecks_recovery_under_lock(committed_billing_world):
    world = committed_billing_world
    async with async_session_maker() as session:
        subscription = await lock_workspace_subscription(session, world.workspace_id)
        transition(subscription, SubscriptionStatusEnum.CANCELLED, "test cancellation")
        phone = PhoneNumber(
            phone_number=f"+7{uuid4().int % 10**10:010d}",
            workspace_id=world.workspace_id,
            source=PhoneNumberSourceEnum.PROVIDER_RENTED,
            status=PhoneNumberStatusEnum.ACTIVE,
            country_code="RU",
        )
        session.add(phone)
        await session.commit()
        phone_id = phone.id

    task = None
    try:
        async with async_session_maker() as recovery:
            subscription = await lock_workspace_subscription(recovery, world.workspace_id)
            holder_pid = await recovery.scalar(text("SELECT pg_backend_pid()"))
            task = asyncio.create_task(release_unreleased_cancelled_phones_task())
            await _wait_for_database_waiter(holder_pid)
            transition(subscription, SubscriptionStatusEnum.ACTIVE, "test recovery")
            await recovery.commit()
        result = await asyncio.wait_for(task, 10)
    finally:
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert result["released"] == 0
    assert (await world.subscription()).status == SubscriptionStatusEnum.ACTIVE
    async with async_session_maker() as session:
        assert (await session.get(PhoneNumber, phone_id)).status == PhoneNumberStatusEnum.ACTIVE


@pytest.mark.parametrize(
    "event",
    [
        "future_cancel",
        "expired_cancel",
        "scheduled_boundary",
        "current_refund",
        "historical_refund",
        "refund_shortfall",
        "historical_shortfall",
        "delete",
    ],
)
@pytest.mark.parametrize("monthly_fee", [35_000, 40_000])
@pytest.mark.parametrize("source", [PhoneNumberSourceEnum.PROVIDER_RENTED, PhoneNumberSourceEnum.BYOC_FORWARDING])
@pytest.mark.filterwarnings("error::sqlalchemy.exc.SAWarning")
async def test_provider_return_respects_cancellation_and_keeps_acquired_asset(
    committed_billing_world,
    monkeypatch,
    event,
    monthly_fee,
    source,
):
    world = committed_billing_world
    continued = event in {"future_cancel", "historical_refund", "delete"}
    notifications = []

    async def publish(workspace_id, phone_id, status):
        notifications.append((workspace_id, phone_id, status))

    monkeypatch.setattr("src.services.phone_number.publish_phone_status_changed", publish)
    with time_machine.travel(utcnow(), tick=False) as clock:
        async with async_session_maker() as session:
            subscription = await lock_workspace_subscription(session, world.workspace_id)
            period_start = subscription.current_period_start
            period_end = subscription.current_period_end
            if event in {"expired_cancel", "refund_shortfall", "historical_shortfall"}:
                subscription.current_period_end = utcnow() - timedelta(days=1)
            if event == "refund_shortfall":
                await apply_balance_delta(
                    session,
                    subscription,
                    -(10_000_000 - 37_000),
                    BalanceReasonEnum.PLAN_CHANGE_CHARGE,
                )
            payment = Payment(
                workspace_id=world.workspace_id,
                payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
                provider_transaction_id=f"rental-refund-{uuid4().hex}",
                status=PaymentStatusEnum.SUCCEEDED,
                amount=37_000 if event == "refund_shortfall" else 990_000,
                received_amount=37_000 if event == "refund_shortfall" else 990_000,
                wallet_credit_minor=37_000 if event == "refund_shortfall" else 0,
                currency=CurrencyEnum.RUB,
                plan_id=None if event == "refund_shortfall" else world.plan_id,
                service_period_start=period_start
                if event != "historical_refund"
                else period_start - timedelta(days=31),
                service_period_end=period_end if event != "historical_refund" else period_start,
            )
            session.add(payment)
            await session.flush()
            if event == "historical_shortfall":
                session.add(
                    BalanceEntry(
                        workspace_id=world.workspace_id,
                        subscription_id=world.subscription_id,
                        reason=BalanceReasonEnum.REFUND_CLAWBACK,
                        delta_minor=0,
                        balance_after=subscription.credit_balance,
                        shortfall_minor=37_000,
                        currency=CurrencyEnum.RUB,
                        detail={"payment_id": str(payment.id)},
                        created_at=utcnow() - timedelta(days=1),
                    )
                )
            if event != "historical_refund":
                subscription.funding_payment_id = payment.id
            await session.commit()
            payment_id = payment.id
            transaction_id = payment.provider_transaction_id

        attached = AttachedRental(
            provider_resource_id=uuid4().hex,
            e164_number=f"+7{uuid4().int % 10**10:010d}",
            monthly_fee_minor=monthly_fee,
            setup_fee_minor=1_000,
        )
        captured_phone_id = None

        class EventDuringAttach(FakeRentalManager):
            async def attach(self, spec):
                nonlocal captured_phone_id
                async with async_session_maker() as other:
                    captured_phone_id = await other.scalar(
                        select(PhoneNumber.id).where(PhoneNumber.workspace_id == world.workspace_id)
                    )
                    if event in {"future_cancel", "expired_cancel", "scheduled_boundary", "historical_shortfall"}:
                        await PaymentService(other).cancel_subscription(world.workspace_id)
                        if event == "scheduled_boundary":
                            clock.move_to(period_end + timedelta(seconds=1))
                    elif event in {"current_refund", "historical_refund", "refund_shortfall"}:
                        await PaymentService(other).record_refund(
                            PaymentProviderEnum.CLOUDPAYMENTS,
                            transaction_id,
                            37_000 if event == "refund_shortfall" else 990_000,
                            f"refund-{payment_id}",
                        )
                        if event == "refund_shortfall":
                            await PaymentService(other).cancel_subscription(world.workspace_id)
                    else:
                        with pytest.raises(RentalInFlightPreventsDeletion):
                            await UserService(other).delete_user(world.user_id)
                return await super().attach(spec)

        manager = EventDuringAttach(quote=RentalQuote(monthly_fee_minor=37_000), attach=attached)
        async with async_session_maker() as session:
            service = PhoneNumberService(session, rental_manager_factory=lambda _country: manager)
            request = PhoneNumberRentalRequest(country_code="RU", category_name="RU MOBILE", region_id="1")
            purchase = (
                service.rent_phone_number(request, world.workspace_id)
                if source == PhoneNumberSourceEnum.PROVIDER_RENTED
                else service.attach_byoc_forwarding(
                    ByocForwardingCreate(marketed_number="+74951234511", region_id="1"),
                    world.workspace_id,
                )
            )
            if continued:
                await purchase
            else:
                with pytest.raises(PermissionError):
                    await purchase
            for _ in range(2):
                if continued:
                    await service._finalize_rental_attach(
                        captured_phone_id, world.workspace_id, attached, 37_000, 37_000, "exolve"
                    )
                else:
                    with pytest.raises(PermissionError):
                        await service._finalize_rental_attach(
                            captured_phone_id, world.workspace_id, attached, 37_000, 37_000, "exolve"
                        )

        await reconcile_provisioning_phones_task()
        await release_unreleased_cancelled_phones_task()
        async with async_session_maker() as session:
            phone = await session.get(PhoneNumber, captured_phone_id)
            assert phone.sip_provider_resource_id == attached.provider_resource_id
            assert phone.phone_number == attached.e164_number
            assert phone.monthly_fee_minor == monthly_fee
            if continued:
                assert phone.status == PhoneNumberStatusEnum.ACTIVE
                assert phone.source == source
                assert phone.workspace_id == world.workspace_id
                assert len(notifications) == 1
            else:
                assert phone.status == PhoneNumberStatusEnum.POOLED
                assert phone.source == PhoneNumberSourceEnum.PROVIDER_RENTED
                assert phone.marketed_number is None
                assert phone.workspace_id is None
                assert phone.next_charged_at is None
                assert notifications == []

            reservation = await session.scalar(
                select(BalanceEntry).where(
                    BalanceEntry.workspace_id == world.workspace_id,
                    BalanceEntry.reason == BalanceReasonEnum.PHONE_RENTAL,
                    BalanceEntry.delta_minor == -37_000,
                    BalanceEntry.detail["phone_id"].astext == str(captured_phone_id),
                )
            )
            assert reservation is not None
            if event == "delete":
                assert await session.get(Workspace, world.workspace_id) is not None
                assert (
                    await session.scalar(
                        select(FinancialArchive).where(FinancialArchive.workspace_id == world.workspace_id)
                    )
                    is None
                )

            costs = await world.cost_events()
            assert sum(cost.amount_minor for cost in costs) == monthly_fee + 1_000
            assert all(cost.detail["reason"] != "rental_attach_compensation" for cost in costs)
            subscription = await world.subscription()
            expected_balance = 10_000_000 - (monthly_fee + 1_000) if continued else 10_000_000
            if event in {"refund_shortfall", "historical_shortfall"}:
                expected_balance = 0 if event == "refund_shortfall" else 10_000_000 - 37_000
                payment = await session.get(Payment, payment_id)
                assert payment.reconciliation_required is False
                assert not (payment.provider_data or {}).get(RENTAL_COMPENSATION_PENDING_KEY)
                assert await outstanding_shortfall(session, world.subscription_id) == 0
            assert subscription.credit_balance == expected_balance


@pytest.mark.parametrize("outcome", ["failed", "cancelled", "same", "cheaper", "dearer"])
@pytest.mark.parametrize("september_spend", [0, 23_000])
@pytest.mark.parametrize("source", [PhoneNumberSourceEnum.PROVIDER_RENTED, PhoneNumberSourceEnum.BYOC_FORWARDING])
async def test_rental_adjustment_stays_in_its_reserved_month(committed_billing_world, outcome, september_spend, source):
    world = committed_billing_world
    august = datetime(2026, 8, 1, tzinfo=UTC)
    september = datetime(2026, 9, 1, tzinfo=UTC)
    actual_total = {"cheaper": 35_000, "dearer": 41_000}.get(outcome, 37_000)
    attached = AttachedRental(
        provider_resource_id=uuid4().hex,
        e164_number=f"+7{uuid4().int % 10**10:010d}",
        monthly_fee_minor=actual_total,
    )
    phone_id = None
    reservation_id = None
    with time_machine.travel(september - timedelta(seconds=1), tick=False) as clock:
        async with async_session_maker() as session:
            subscription = await lock_workspace_subscription(session, world.workspace_id)
            subscription.billing_anchor_day = 1
            grant_period(subscription, august)
            await session.commit()

        class ReturnNextMonth(FakeRentalManager):
            async def attach(self, spec):
                nonlocal phone_id, reservation_id
                clock.move_to(september + timedelta(seconds=1))
                async with async_session_maker() as other:
                    subscription = await lock_workspace_subscription(other, world.workspace_id)
                    phone = await other.scalar(
                        select(PhoneNumber).where(PhoneNumber.workspace_id == world.workspace_id)
                    )
                    phone_id, reservation_id = phone.id, phone.rental_reservation_id
                    assert reservation_id is not None
                    if september_spend:
                        await apply_balance_delta(
                            other, subscription, -september_spend, BalanceReasonEnum.CALL_CHARGE, {"test": "september"}
                        )
                    if outcome == "cancelled":
                        transition(subscription, SubscriptionStatusEnum.CANCELLED, "test immediate cancellation")
                    await other.commit()
                if outcome == "failed":
                    raise NumberManagementError("provider failure")
                return await super().attach(spec)

        manager = ReturnNextMonth(quote=RentalQuote(monthly_fee_minor=37_000), attach=attached)
        async with async_session_maker() as session:
            service = PhoneNumberService(session, rental_manager_factory=lambda _country: manager)
            purchase = (
                service.rent_phone_number(
                    PhoneNumberRentalRequest(country_code="RU", category_name="RU MOBILE", region_id="1"),
                    world.workspace_id,
                )
                if source == PhoneNumberSourceEnum.PROVIDER_RENTED
                else service.attach_byoc_forwarding(
                    ByocForwardingCreate(marketed_number="+74951234511", region_id="1"),
                    world.workspace_id,
                )
            )
            if outcome in {"failed", "cancelled"}:
                with pytest.raises(NumberManagementError if outcome == "failed" else PermissionError):
                    await purchase
            else:
                await purchase
            for _ in range(2):
                if outcome in {"failed", "cancelled"}:
                    await service._compensate_provisional_attach(phone_id, world.workspace_id, "exolve")
                else:
                    await service._finalize_rental_attach(
                        phone_id,
                        world.workspace_id,
                        attached,
                        37_000,
                        37_000,
                        "exolve",
                    )
            await session.rollback()
        await reconcile_provisioning_phones_task()

        charged = 0 if outcome in {"failed", "cancelled"} else actual_total
        async with async_session_maker() as session:
            subscription = await session.get(Subscription, world.subscription_id)
            assert subscription.credit_balance == 10_000_000 - september_spend - charged
            assert subscription.usage_cycle_start == august
            assert subscription.cycle_debit_minor == september_spend + charged
            cycles = list(
                (await session.scalars(select(SubscriptionUsageCycle).order_by(SubscriptionUsageCycle.starts_at))).all()
            )
            assert [(cycle.starts_at, cycle.debit_minor) for cycle in cycles] == [(august, september_spend + charged)]
            entries = list(
                (
                    await session.scalars(
                        select(BalanceEntry)
                        .where(BalanceEntry.detail["phone_id"].astext == str(phone_id))
                        .order_by(BalanceEntry.created_at)
                    )
                ).all()
            )
            assert entries[0].delta_minor == -37_000
            assert entries[0].detail["rental_reservation_id"] == str(reservation_id)
            assert sum(entry.delta_minor for entry in entries) == -charged
            assert all(entry.detail["usage_cycle_start"] == august.isoformat() for entry in entries)
            assert len(entries) == (1 if outcome == "same" else 2)
            assert all(entry.shortfall_minor == 0 for entry in entries)


@pytest.mark.parametrize("original_outcome", ["purchased", "compensated"])
@pytest.mark.parametrize("source", [PhoneNumberSourceEnum.PROVIDER_RENTED, PhoneNumberSourceEnum.BYOC_FORWARDING])
async def test_reclaimed_number_cannot_refund_its_old_purchase_after_forwarding_crash(
    committed_billing_world,
    original_outcome,
    source,
):
    world = committed_billing_world
    attached = AttachedRental(
        provider_resource_id=uuid4().hex,
        e164_number=f"+7{uuid4().int % 10**10:010d}",
        monthly_fee_minor=37_000,
    )
    with time_machine.travel(utcnow(), tick=False) as clock:

        class OriginalPurchase(FakeRentalManager):
            async def attach(self, spec):
                if original_outcome == "compensated":
                    async with async_session_maker() as other:
                        subscription = await lock_workspace_subscription(other, world.workspace_id)
                        transition(subscription, SubscriptionStatusEnum.CANCELLED, "test immediate cancellation")
                        await other.commit()
                return await super().attach(spec)

        manager = OriginalPurchase(quote=RentalQuote(monthly_fee_minor=37_000), attach=attached)
        async with async_session_maker() as session:
            service = PhoneNumberService(session, rental_manager_factory=lambda _country: manager)
            purchase = service.rent_phone_number(
                PhoneNumberRentalRequest(country_code="RU", category_name="RU MOBILE", region_id="1"),
                world.workspace_id,
            )
            if original_outcome == "compensated":
                with pytest.raises(PermissionError):
                    await purchase
            else:
                phone = await purchase
                await service.delete_phone_number(phone.id, world.workspace_id)
            phone = await session.scalar(select(PhoneNumber))
            phone_id = phone.id
            assert phone.status == PhoneNumberStatusEnum.POOLED
            assert phone.rental_reservation_id is None
            subscription = await lock_workspace_subscription(session, world.workspace_id)
            if original_outcome == "compensated":
                transition(subscription, SubscriptionStatusEnum.ACTIVE, "test recovery")
            await session.commit()
            balance_before = subscription.credit_balance
            debit_before = subscription.cycle_debit_minor
            ledger_before = list((await session.scalars(select(BalanceEntry.id))).all())
        costs_before = sum(event.amount_minor for event in await world.cost_events())

        class CrashedForwarding(FakeRentalManager):
            async def ensure_forwarding(self, rental):
                assert rental.provider_resource_id == attached.provider_resource_id
                async with async_session_maker() as other:
                    phone = await other.get(PhoneNumber, phone_id)
                    assert phone.status == PhoneNumberStatusEnum.PROVISIONING
                    assert phone.rental_reservation_id is None
                    assert (await other.get(Subscription, world.subscription_id)).credit_balance == balance_before
                raise RuntimeError("worker crashed during forwarding")

        clock.move_to(utcnow() + timedelta(days=8))
        async with async_session_maker() as session:
            service = PhoneNumberService(session, rental_manager_factory=lambda _country: CrashedForwarding())
            with pytest.raises(RuntimeError, match="worker crashed"):
                await service._claim_pooled_number(
                    world.workspace_id,
                    "RU",
                    source,
                    None,
                    None,
                    {},
                    "+74951234511" if source == PhoneNumberSourceEnum.BYOC_FORWARDING else None,
                    attached.provider_resource_id,
                    "exolve",
                )
        clock.move_to(utcnow() + timedelta(minutes=20))
        first = await reconcile_provisioning_phones_task()
        second = await reconcile_provisioning_phones_task()
        assert first["pooled"] == 1
        assert second["pooled"] == 0
        async with async_session_maker() as session:
            service = PhoneNumberService(session)
            assert await service._finalize_pool_claim(phone_id, world.workspace_id, 37_000, source, "exolve") is None
            with pytest.raises(PermissionError):
                await service._finalize_rental_attach(phone_id, world.workspace_id, attached, 37_000, 37_000, "exolve")
            subscription = await session.get(Subscription, world.subscription_id)
            assert subscription.credit_balance == balance_before
            assert subscription.cycle_debit_minor == debit_before
            assert set(await session.scalars(select(BalanceEntry.id))) == set(ledger_before)
            phone = await session.get(PhoneNumber, phone_id)
            assert phone.status == PhoneNumberStatusEnum.POOLED
            assert phone.workspace_id is None
            assert phone.rental_reservation_id is None
            assert phone.phone_number == attached.e164_number
            assert phone.sip_provider_resource_id == attached.provider_resource_id
        assert sum(event.amount_minor for event in await world.cost_events()) == costs_before


@pytest.mark.parametrize("missing", ["reservation_id", "cycle", "matching_debit"])
async def test_missing_rental_reservation_evidence_never_invents_a_refund(committed_billing_world, missing, caplog):
    world = committed_billing_world
    attached = AttachedRental(
        provider_resource_id=uuid4().hex,
        e164_number=f"+7{uuid4().int % 10**10:010d}",
        monthly_fee_minor=37_000,
    )
    phone_id = None

    class LegacyReservation(FakeRentalManager):
        async def attach(self, spec):
            nonlocal phone_id
            async with async_session_maker() as other:
                await lock_workspace_subscription(other, world.workspace_id)
                phone = await other.scalar(select(PhoneNumber).where(PhoneNumber.workspace_id == world.workspace_id))
                phone_id = phone.id
                if missing == "reservation_id":
                    phone.rental_reservation_id = None
                elif missing == "matching_debit":
                    phone.rental_reservation_id = uuid4()
                else:
                    debit = await other.scalar(
                        select(BalanceEntry).where(BalanceEntry.detail["phone_id"].astext == str(phone.id))
                    )
                    debit.detail = {key: value for key, value in debit.detail.items() if key != "usage_cycle_start"}
                await other.commit()
            return await super().attach(spec)

    manager = LegacyReservation(quote=RentalQuote(monthly_fee_minor=37_000), attach=attached)
    async with async_session_maker() as session:
        service = PhoneNumberService(session, rental_manager_factory=lambda _country: manager)
        with pytest.raises(RuntimeError, match="reservation evidence unavailable"):
            await service.rent_phone_number(
                PhoneNumberRentalRequest(country_code="RU", category_name="RU MOBILE", region_id="1"),
                world.workspace_id,
            )
        for _ in range(2):
            await service._compensate_provisional_attach(phone_id, world.workspace_id, "exolve")
        await session.rollback()
    await reconcile_provisioning_phones_task()
    subscription = await world.subscription()
    assert subscription.credit_balance == 10_000_000 - 37_000
    assert subscription.cycle_debit_minor == 37_000
    async with async_session_maker() as session:
        phone = await session.get(PhoneNumber, phone_id)
        assert phone.status == PhoneNumberStatusEnum.POOLED
        assert phone.workspace_id is None
        assert phone.rental_reservation_id is None
        assert phone.sip_provider_resource_id == attached.provider_resource_id
        refunds = list(
            await session.scalars(
                select(BalanceEntry).where(BalanceEntry.reason == BalanceReasonEnum.PHONE_RENTAL_REFUND)
            )
        )
        assert refunds == []
    assert any(str(phone_id) in record.message and "review" in record.message for record in caplog.records)


@pytest.mark.parametrize("delete_account", [False, True], ids=["number", "workspace"])
@pytest.mark.parametrize("provision_first", [False, True], ids=["deleted-first", "provisioned-first"])
async def test_sip_deletion_serializes_with_route_commit(committed_billing_world, delete_account, provision_first):
    world = committed_billing_world
    manager = FakeSipTrunkManager()
    async with async_session_maker() as session:
        phone = PhoneNumber(
            phone_number="+70000000471",
            workspace_id=world.workspace_id,
            source=PhoneNumberSourceEnum.BYOC_SIP,
            status=PhoneNumberStatusEnum.ACTIVE,
            sip_uri="sip:carrier.test",
        )
        session.add(phone)
        await session.commit()
        phone_id = phone.id

    async def remove():
        async with async_session_maker() as session:
            if delete_account:
                await UserService(session).delete_user(world.user_id)
            else:
                await PhoneNumberService(session, sip_trunk_manager=manager).delete_phone_number(
                    phone_id,
                    world.workspace_id,
                )

    if provision_first:
        async with async_session_maker() as provisioner:
            saved = await provisioner.scalar(select(PhoneNumber).where(PhoneNumber.id == phone_id).with_for_update())
            saved.sip_provider_resource_id = "OT_final"
            pid = await provisioner.scalar(text("SELECT pg_backend_pid()"))
            task = asyncio.create_task(remove())
            try:
                await _wait_for_database_waiter(pid)
            finally:
                await provisioner.commit()
                await asyncio.wait_for(task, 10)
    else:
        await remove()
        async with async_session_maker() as provisioner:
            assert (
                await provisioner.scalar(select(PhoneNumber).where(PhoneNumber.id == phone_id).with_for_update())
                is None
            )
    async with async_session_maker() as db:
        assert await db.get(PhoneNumber, phone_id) is None
        references = set(await db.scalars(select(PendingExternalDeletion.reference)))
    if provision_first:
        assert references == ({f"{phone_id}/+70000000471/out/OT_final"} if delete_account else set())
    else:
        assert references == {f"{phone_id}/+70000000471"}


async def test_reconnect_waits_for_multiworkspace_account_deletion(committed_billing_world, monkeypatch):
    world = committed_billing_world
    extra = Workspace(name="Second", slug=f"second-{uuid4()}")
    manager = FakeSipTrunkManager()
    async with async_session_maker() as db:
        db.add(extra)
        await db.flush()
        db.add(
            WorkspaceMembership(
                workspace_id=extra.id,
                user_id=world.user_id,
                role=WorkspaceRoleEnum.OWNER,
                joined_at=utcnow(),
            )
        )
        first, second = sorted((world.workspace_id, extra.id))
        call = Call(
            workspace_id=first,
            outgoing_number="+70000000461",
            called_number="+70000000462",
            status=CallStatusEnum.COMPLETED,
            recording_key="recordings/deletion-test.mp3",
        )
        phone = PhoneNumber(
            workspace_id=second,
            phone_number="+70000000463",
            source=PhoneNumberSourceEnum.BYOC_SIP,
            status=PhoneNumberStatusEnum.FAILED,
            sip_uri="sip:carrier.test",
            sip_transport=SipTransportEnum.UDP,
        )
        db.add_all([call, phone])
        await db.commit()

    deleting_recording = asyncio.Event()
    finish_delete = asyncio.Event()

    async def delete_recording(key):
        assert key == call.recording_key
        deleting_recording.set()
        await finish_delete.wait()

    monkeypatch.setattr("src.services.compliance.delete_file", delete_recording)
    async with async_session_maker() as eraser, async_session_maker() as caller, asyncio.TaskGroup() as tasks:
        holder = await eraser.scalar(text("SELECT pg_backend_pid()"))
        deletion = tasks.create_task(UserService(eraser).delete_user(world.user_id))
        async with asyncio.timeout(10):
            await deleting_recording.wait()
            reconnect = tasks.create_task(
                PhoneNumberService(caller, sip_trunk_manager=manager).retry_attach_byoc_sip(phone.id, second)
            )
            try:
                await _wait_for_database_waiter(holder)
            finally:
                finish_delete.set()
    assert deletion.result().workspace_deleted and reconnect.result() is None
    assert not manager.outbound_calls
    async with async_session_maker() as db:
        assert not list(await db.scalars(select(Workspace.id).where(Workspace.id.in_([first, second]))))
        assert await db.get(Call, call.id) is None
