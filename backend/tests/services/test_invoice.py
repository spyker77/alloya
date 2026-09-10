import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import time_machine
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from src.enums.billing import InvoiceStatusEnum
from src.infrastructure.db import async_session_maker
from src.infrastructure.tenancy import bind_workspace, release_workspace
from src.models.billing import Invoice, Subscription
from src.models.workspace import Workspace
from src.services.invoice import InvoiceService
from src.utils.time_utils import utcnow


async def _seed_invoice(db, workspace_id, number):
    now = utcnow()
    db.add(
        Invoice(
            workspace_id=workspace_id,
            number=number,
            period_start=now,
            period_end=now,
            line_items=[],
            subtotal=1000,
            credit_applied=0,
            total=1000,
            currency="RUB",
            status=InvoiceStatusEnum.FINALIZED,
            issued_at=now,
        )
    )
    await db.flush()


async def test_the_number_sequence_counts_every_tenants_invoices(committed_billing_world):
    world = committed_billing_world
    now = utcnow()
    prefix = f"INV-{now.year}{now.month:02d}-"
    async with async_session_maker() as seeding:
        other = Workspace(name="Other invoice tenant", slug=f"invoice-{uuid4().hex}")
        seeding.add(other)
        await seeding.flush()
        other_id = other.id
        await _seed_invoice(seeding, other_id, f"{prefix}0001")
        await _seed_invoice(seeding, other_id, f"{prefix}0002")
        await seeding.commit()

    async with async_session_maker() as issuing:
        token = bind_workspace(world.workspace_id)
        try:
            nxt = await InvoiceService(issuing)._generate_invoice_number()
        finally:
            release_workspace(token)
        assert nxt == f"{prefix}0003"
        await _seed_invoice(issuing, world.workspace_id, nxt)
        await issuing.commit()

    async with async_session_maker() as reading:
        assert set((await reading.execute(select(Invoice.workspace_id, Invoice.number))).all()) == {
            (other_id, f"{prefix}0001"),
            (other_id, f"{prefix}0002"),
            (world.workspace_id, f"{prefix}0003"),
        }


@pytest.mark.parametrize("last", [9, 99, 9999, 10000, 100000])
async def test_invoice_numbers_advance_numerically(db_session, test_user, last):
    with time_machine.travel(datetime(2027, 1, 15, tzinfo=UTC), tick=False):
        await _seed_invoice(db_session, test_user.workspace_id, f"INV-202701-{last - 1:04d}")
        await _seed_invoice(db_session, test_user.workspace_id, f"INV-202701-{last:04d}")
        await _seed_invoice(db_session, test_user.workspace_id, "INV-202612-999999")

        number = await InvoiceService(db_session)._generate_invoice_number()

    assert number == f"INV-202701-{last + 1:04d}"


async def test_invoice_number_sequence_restarts_each_month(db_session, test_user):
    await _seed_invoice(db_session, test_user.workspace_id, "INV-202612-10000")
    with time_machine.travel(datetime(2027, 1, 1, tzinfo=UTC), tick=False):
        number = await InvoiceService(db_session)._generate_invoice_number()

    assert number == "INV-202701-0001"


async def _issue_period_invoice(service, world, start):
    subscription = await service.db.get(Subscription, world.subscription_id)
    await service.db.refresh(subscription, attribute_names=["plan"])
    return await service.create_period_invoice(
        subscription,
        subscription.plan,
        start,
        start + timedelta(days=28),
        None,
        0,
    )


async def _wait_until_blocked(db, task, pid):
    async with asyncio.timeout(5):
        while not task.done():
            if await db.scalar(select(func.pg_blocking_pids(pid))):
                return
            await asyncio.sleep(0)
        await task
        pytest.fail("The second invoice completed before the first transaction ended")


@pytest.mark.parametrize("first_month", [1, 2])
@pytest.mark.parametrize("commit_first", [True, False])
async def test_concurrent_invoices_follow_transaction_outcomes(committed_billing_world, first_month, commit_first):
    world = committed_billing_world
    async with async_session_maker() as first, async_session_maker() as second:
        first_pid = await first.scalar(select(func.pg_backend_pid()))
        second_pid = await second.scalar(select(func.pg_backend_pid()))
        assert first_pid != second_pid
        first_invoice = await _issue_period_invoice(
            InvoiceService(first),
            world,
            datetime(2027, first_month, 1, tzinfo=UTC),
        )
        first_number = first_invoice.number
        first_id = first_invoice.id

        async def issue_second():
            invoice = await _issue_period_invoice(
                InvoiceService(second),
                world,
                datetime(2027, 3 - first_month, 1, tzinfo=UTC),
            )
            await second.commit()
            return invoice.id, invoice.number

        task = asyncio.create_task(issue_second())
        try:
            await _wait_until_blocked(first, task, second_pid)
            if commit_first:
                await first.commit()
            else:
                await first.rollback()
            second_id, second_number = await asyncio.wait_for(task, 5)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        prefix, suffix = first_number.rsplit("-", 1)
        assert second_number == f"{prefix}-{int(suffix) + int(commit_first):04d}"
        invoices = list((await first.scalars(select(Invoice).where(Invoice.workspace_id == world.workspace_id))).all())
        assert {invoice.id for invoice in invoices} == ({first_id, second_id} if commit_first else {second_id})
        assert all(invoice.total == 990_000 for invoice in invoices)
        assert all(invoice.subscription_id == world.subscription_id for invoice in invoices)


@pytest.mark.parametrize("already_committed", [True, False])
async def test_a_stale_number_retries_the_real_unique_index_without_losing_other_writes(
    committed_billing_world,
    monkeypatch,
    already_committed,
):
    world = committed_billing_world
    async with async_session_maker() as first, async_session_maker() as second:
        first_invoice = await _issue_period_invoice(InvoiceService(first), world, datetime(2027, 1, 1, tzinfo=UTC))
        first_number = first_invoice.number
        if already_committed:
            await first.commit()

        second_pid = await second.scalar(select(func.pg_backend_pid()))
        workspace = await second.get(Workspace, world.workspace_id)
        workspace.name = "Сохранено при повторной выдаче счёта"
        service = InvoiceService(second)
        generate = service._generate_invoice_number
        numbers = iter([first_number])

        async def stale_number_once():
            number = next(numbers, None)
            return number if number is not None else await generate()

        monkeypatch.setattr(service, "_generate_invoice_number", stale_number_once)

        async def issue_second():
            invoice = await _issue_period_invoice(service, world, datetime(2027, 2, 1, tzinfo=UTC))
            await second.commit()
            return invoice.number

        task = asyncio.create_task(issue_second())
        try:
            if not already_committed:
                await _wait_until_blocked(first, task, second_pid)
                await first.commit()
            second_number = await asyncio.wait_for(task, 5)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        prefix, suffix = first_number.rsplit("-", 1)
        assert second_number == f"{prefix}-{int(suffix) + 1:04d}"
        assert await first.scalar(select(Workspace.name).where(Workspace.id == world.workspace_id)) == workspace.name
        assert set(await first.scalars(select(Invoice.number).where(Invoice.workspace_id == world.workspace_id))) == {
            first_number,
            second_number,
        }


async def test_an_invoice_foreign_key_error_is_not_a_number_collision(
    db_session, create_subscription, create_billing_plan
):
    plan = await create_billing_plan()
    subscription = await create_subscription(plan=plan)
    service = InvoiceService(db_session)
    start = datetime(2027, 1, 1, tzinfo=UTC)

    with pytest.raises(IntegrityError) as error:
        await service.create_period_invoice(
            subscription,
            plan,
            start,
            start + timedelta(days=28),
            uuid4(),
            0,
        )

    assert error.value.orig.sqlstate == "23503"
    invoice = await service.create_period_invoice(
        subscription,
        plan,
        start,
        start + timedelta(days=28),
        None,
        0,
    )
    assert await service.get_invoice_by_id(invoice.id, subscription.workspace_id) is invoice


async def test_repeated_real_number_collisions_are_bounded_and_leave_the_transaction_usable(
    db_session,
    create_subscription,
    create_billing_plan,
    monkeypatch,
):
    plan = await create_billing_plan()
    subscription = await create_subscription(plan=plan)
    service = InvoiceService(db_session)
    number = await service._generate_invoice_number()
    await _seed_invoice(db_session, subscription.workspace_id, number)
    start = datetime(2027, 1, 1, tzinfo=UTC)

    async def stale_number():
        return number

    with monkeypatch.context() as patch:
        patch.setattr(service, "_generate_invoice_number", stale_number)
        with pytest.raises(RuntimeError, match="Failed to generate unique invoice number"):
            await service.create_period_invoice(
                subscription,
                plan,
                start,
                start + timedelta(days=28),
                None,
                0,
            )

    invoice = await service.create_period_invoice(
        subscription,
        plan,
        start,
        start + timedelta(days=28),
        None,
        0,
    )
    prefix, suffix = number.rsplit("-", 1)
    assert invoice.number == f"{prefix}-{int(suffix) + 1:04d}"


async def test_period_invoice_describes_its_terms_in_russian(db_session, create_subscription, create_billing_plan):
    plan = await create_billing_plan()
    subscription = await create_subscription(plan=plan)
    start = datetime(2027, 1, 1, tzinfo=UTC)

    invoice = await InvoiceService(db_session).create_period_invoice(
        subscription,
        plan,
        start,
        start + timedelta(days=28),
        None,
        100,
    )

    assert [line["description"] for line in invoice.line_items] == [
        f"Тариф «{plan.name}» — месяц",
        "Оплачено с баланса",
    ]
    assert sum(line["amount"] for line in invoice.line_items) == invoice.total


async def test_plan_change_invoice_describes_credits_and_payment_in_russian(
    db_session,
    create_subscription,
    create_billing_plan,
):
    old_plan = await create_billing_plan()
    new_plan = await create_billing_plan()
    subscription = await create_subscription(plan=old_plan)
    start = datetime(2027, 1, 1, tzinfo=UTC)

    invoice = await InvoiceService(db_session).create_plan_change_invoice(
        subscription.workspace_id,
        subscription,
        old_plan,
        new_plan,
        100,
        300,
        start,
        start + timedelta(days=28),
        None,
        200,
    )

    assert [line["description"] for line in invoice.line_items] == [
        f"Неиспользованный период тарифа «{old_plan.name}»",
        f"Тариф «{new_plan.name}» за оставшийся период",
        "Оплачено с баланса",
    ]
    assert sum(line["amount"] for line in invoice.line_items) == invoice.total == 0
