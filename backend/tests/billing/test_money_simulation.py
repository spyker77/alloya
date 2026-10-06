import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.billing import PaymentProviderEnum, PaymentStatusEnum, SubscriptionStatusEnum
from src.enums.notification import NotificationEventEnum
from src.models.billing import Payment
from src.models.workspace import Workspace
from src.services.billing_invariants import billing_violations
from src.services.invoice import InvoiceService
from src.services.payment import PaymentService
from src.taskiq.tasks.notification import dispatch_notification_task
from tests.billing._money_world import (
    exercised,
    money_violations,
    money_world,
    simulate_money,
    subscription_of,
)

SEEDS = range(4)
DAYS = 70
WORKSPACES = 3


@pytest.mark.parametrize("seed", SEEDS)
async def test_a_seeded_money_world_keeps_every_money_invariant(
    seed,
    committed_money_simulation,
    committed_billing_database,
    test_client,
):
    db_session, users, plans = await committed_money_simulation(WORKSPACES)

    async with AsyncSession(bind=committed_billing_database) as observer:
        visible = set(
            await observer.scalars(select(Workspace.id).where(Workspace.id.in_(u.workspace_id for u in users)))
        )
    assert visible == {user.workspace_id for user in users}

    outcome = await simulate_money(seed, DAYS, db_session, test_client, users, plans)

    assert outcome.violations == []
    assert exercised(outcome.tape) >= {"subscribed", "topped_up", "refunded", "overage_charged", "renewed"}


async def test_a_period_refunded_in_full_is_not_chained_against_the_purchase_that_replaces_it(
    committed_money_simulation,
    test_client,
):
    db_session, users, plans = await committed_money_simulation(1)
    with money_world(0, db_session, test_client, users, plans) as world:
        workspace = world.workspaces[0]
        world.at(0, 0)
        bought = await world.subscribe(workspace, 2)
        world.at(3, 0)
        refunded = await world.refund(workspace, 0, 1.0, "refund-whole-period")
        world.at(3, 30)
        rebought = await world.subscribe(workspace, 1)

        violations = await billing_violations(db_session, workspace.workspace_id)

    assert (bought, refunded, rebought) == (
        "subscribe:sim-scale:paid",
        "refund:990000:recorded",
        "subscribe:sim-grow:paid",
    )
    assert [v.invariant for v in violations] == []


async def test_a_lapse_before_a_new_purchase_is_an_unbilled_gap_not_a_broken_chain(
    committed_money_simulation,
    test_client,
):
    db_session, users, plans = await committed_money_simulation(1)
    with money_world(0, db_session, test_client, users, plans) as world:
        workspace = world.workspaces[0]
        world.at(0, 0)
        bought = await world.subscribe(workspace, 0)
        world.at(1, 0)
        cancelled = await world.cancel(workspace)
        world.at(33, 0)
        await world.billing_night()
        lapsed = (await subscription_of(db_session, workspace.workspace_id)).status.value
        world.at(34, 0)
        rebought = await world.subscribe(workspace, 0)

        violations = await billing_violations(db_session, workspace.workspace_id)

    assert (bought, cancelled, lapsed, rebought) == (
        "subscribe:sim-start:paid",
        "cancel:active",
        "cancelled",
        "subscribe:sim-start:paid",
    )
    assert [v.invariant for v in violations] == []


@pytest.mark.breaks_money_specification("the violation is the subject: two kept payments bill the same time")
async def test_two_kept_payments_for_the_same_time_are_still_a_double_bill(
    committed_money_simulation,
    test_client,
):
    db_session, users, plans = await committed_money_simulation(1)
    with money_world(0, db_session, test_client, users, plans) as world:
        workspace = world.workspaces[0]
        world.at(0, 0)
        await world.subscribe(workspace, 0)
        subscription = await subscription_of(db_session, workspace.workspace_id)
        twice = Payment(
            workspace_id=users[0].workspace_id,
            amount=plans[0].monthly_price,
            received_amount=plans[0].monthly_price,
            currency=plans[0].currency,
            status=PaymentStatusEnum.SUCCEEDED,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            provider_transaction_id="double-charge",
            plan_id=plans[0].id,
            subscription_id=subscription.id,
            description="Test payment",
        )
        db_session.add(twice)
        await db_session.flush()
        await InvoiceService(db_session).create_period_invoice(
            subscription,
            subscription.plan,
            subscription.current_period_start
            + (subscription.current_period_end - subscription.current_period_start) / 2,
            subscription.current_period_end + (subscription.current_period_end - subscription.current_period_start) / 2,
            twice.id,
            0,
        )

        violations = await billing_violations(db_session, workspace.workspace_id)

    assert "period_billed_once" in [v.invariant for v in violations]


async def test_an_unknown_charge_the_bank_never_saw_is_resolved_and_the_customer_is_charged_again(
    committed_money_simulation,
    test_client,
):
    db_session, users, plans = await committed_money_simulation(1)
    with money_world(0, db_session, test_client, users, plans) as world:
        workspace = world.workspaces[0]
        world.at(0, 0)
        await world.subscribe(workspace, 0)
        first_end = (await subscription_of(db_session, workspace.workspace_id)).current_period_end
        world.card.outcomes[str(workspace.workspace_id)] = "vanished"
        world.at(32, 0)
        await world.billing_night()
        world.at(33, 0)
        await world.billing_night()
        lost = (
            await db_session.execute(
                select(Payment).where(
                    Payment.workspace_id == workspace.workspace_id,
                    Payment.status == PaymentStatusEnum.PENDING,
                )
            )
        ).scalar_one()

        await PaymentService(db_session).resolve_unknown_charge(lost.id, False, "", "cabinet shows no such charge")
        world.card.outcomes[str(workspace.workspace_id)] = "approve"
        for day in range(34, 40):
            world.at(day, 0)
            await world.billing_night()
        renewed = await subscription_of(db_session, workspace.workspace_id)
        violations = world.violations

    assert (renewed.status, renewed.current_period_end > first_end) == (SubscriptionStatusEnum.ACTIVE, True)
    assert violations == []


async def test_an_unknown_charge_the_bank_did_take_is_settled_without_charging_the_card_again(
    committed_money_simulation,
    test_client,
):
    db_session, users, plans = await committed_money_simulation(1)
    with money_world(0, db_session, test_client, users, plans) as world:
        workspace = world.workspaces[0]
        world.at(0, 0)
        await world.subscribe(workspace, 0)
        first_end = (await subscription_of(db_session, workspace.workspace_id)).current_period_end
        world.card.outcomes[str(workspace.workspace_id)] = "vanished"
        world.at(32, 0)
        await world.billing_night()
        lost = (
            await db_session.execute(
                select(Payment).where(
                    Payment.workspace_id == workspace.workspace_id,
                    Payment.status == PaymentStatusEnum.PENDING,
                )
            )
        ).scalar_one()
        charges_before = world.card.charges

        await PaymentService(db_session).resolve_unknown_charge(
            lost.id,
            True,
            "cabinet-771",
            "cabinet shows the charge",
        )
        world.card.outcomes[str(workspace.workspace_id)] = "approve"
        for day in range(33, 36):
            world.at(day, 0)
            await world.billing_night()
        renewed = await subscription_of(db_session, workspace.workspace_id)
        violations = world.violations
        charges_after = world.card.charges

    assert (renewed.status, renewed.current_period_end > first_end) == (SubscriptionStatusEnum.ACTIVE, True)
    assert charges_after == charges_before
    assert violations == []


async def test_an_unknown_charge_that_never_reached_the_bank_is_not_announced_as_a_decline(
    committed_money_simulation,
    test_client,
):
    db_session, users, plans = await committed_money_simulation(1)
    with money_world(0, db_session, test_client, users, plans) as world:
        workspace = world.workspaces[0]
        world.at(0, 0)
        await world.subscribe(workspace, 0)
        world.card.outcomes[str(workspace.workspace_id)] = "vanished"
        world.at(32, 0)
        await world.billing_night()
        lost = (
            await db_session.execute(
                select(Payment).where(
                    Payment.workspace_id == workspace.workspace_id,
                    Payment.status == PaymentStatusEnum.PENDING,
                )
            )
        ).scalar_one()

        await PaymentService(db_session).resolve_unknown_charge(lost.id, False, "", "cabinet shows no such charge")
        notices = [
            call.kwargs["body_text"]
            for call in dispatch_notification_task.kiq.await_args_list
            if call.kwargs["event"] == NotificationEventEnum.BILLING_PAST_DUE.value
        ]

    assert notices == [
        "Не удалось списать оплату с сохранённой карты. Мы попробуем ещё раз, а быстрее всего — "
        "оплатить продление в личном кабинете: карта привяжется заново."
    ]


async def test_a_customer_can_pay_another_way_while_an_unknown_charge_is_unresolved(
    committed_money_simulation,
    test_client,
):
    db_session, users, plans = await committed_money_simulation(1)
    with money_world(0, db_session, test_client, users, plans) as world:
        workspace = world.workspaces[0]
        world.at(0, 0)
        await world.subscribe(workspace, 0)
        world.card.outcomes[str(workspace.workspace_id)] = "vanished"
        world.at(32, 0)
        await world.billing_night()
        world.card.outcomes[str(workspace.workspace_id)] = "approve"
        world.at(41, 0)
        await world.billing_night()
        lost = (
            await db_session.execute(
                select(Payment).where(
                    Payment.workspace_id == workspace.workspace_id,
                    Payment.status == PaymentStatusEnum.PENDING,
                )
            )
        ).scalar_one()

        topped = await world.topup(workspace, 50_000)
        paid = await world.subscribe(workspace, 0)
        renewed = await subscription_of(db_session, workspace.workspace_id)
        renewed_until = renewed.current_period_end
        await PaymentService(db_session).resolve_unknown_charge(lost.id, True, "cabinet-771", "the bank did take it")
        settled = await subscription_of(db_session, workspace.workspace_id)
        violations = await money_violations(db_session, workspace.workspace_id)

    assert (topped, paid) == ("topup:50000:paid", "subscribe:sim-start:paid")
    assert (settled.status, settled.current_period_end) == (SubscriptionStatusEnum.ACTIVE, renewed_until)
    assert settled.credit_balance == 50_000 + plans[0].monthly_price
    assert violations == []


async def test_only_an_unresolved_card_charge_can_be_resolved(
    committed_money_simulation,
    test_client,
):
    db_session, users, plans = await committed_money_simulation(1)
    with money_world(0, db_session, test_client, users, plans) as world:
        workspace = world.workspaces[0]
        world.at(0, 0)
        await world.subscribe(workspace, 0)
        paid = (
            await db_session.execute(select(Payment).where(Payment.workspace_id == workspace.workspace_id))
        ).scalar_one()

        with pytest.raises(ValueError, match="not_an_unresolved_card_charge"):
            await PaymentService(db_session).resolve_unknown_charge(
                paid.id,
                False,
                "",
                "a paid checkout is not unknown",
            )
