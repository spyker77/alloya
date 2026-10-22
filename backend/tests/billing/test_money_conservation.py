import ast
import asyncio
import logging
from pathlib import Path

import pytest
from sqlalchemy import select, update

from src.enums.billing import (
    BalanceReasonEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
)
from src.infrastructure import db as db_module
from src.models.billing import Subscription
from src.services.ledger import apply_balance_delta, ledger_balance
from src.services.payment import PaymentService
from src.services.payment_errors import TopupAmountTooHigh
from src.services.payment_purchase import TOPUP_MAX_KOPECKS
from src.taskiq.tasks.billing import reconcile_wallet_ledger_task
from tests.conftest import MONEY_TEST_AREAS

from ._money_debt import UNTRIAGED_MONEY_SPECIFICATION_DEBT
from ._spec import (
    BLOCKING_STATES,
    SRC,
    _called_outside,
    _functions_writing,
    balance_mutation_sites,
    money_test_modules,
    period_debit_mutation_sites,
    report,
)

ROOT = Path(__file__).resolve().parents[2]

LEDGER_PRIMITIVE = "src/services/ledger.py"


def test_only_the_ledger_primitive_moves_money():
    outside = [s for s in balance_mutation_sites() if s.module != LEDGER_PRIMITIVE]

    assert report(outside) == ""


def test_only_the_ledger_primitive_moves_the_spend_counter():
    outside = [s for s in period_debit_mutation_sites() if s.module != LEDGER_PRIMITIVE]

    assert report(outside) == ""


async def test_a_refunded_downgrade_leaves_no_minted_credit(db_session, create_payment, create_subscription):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE)
    payment = await create_payment(
        provider_transaction_id="txn-downgrade-refund",
        amount=100_000,
        plan_id=sub.plan_id,
        payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
        status=PaymentStatusEnum.SUCCEEDED,
    )
    await apply_balance_delta(
        db_session,
        sub,
        80_000,
        BalanceReasonEnum.PLAN_CHANGE_CREDIT,
        {"payment_id": str(payment.id)},
    )
    await db_session.flush()

    await PaymentService(db_session).record_refund(
        PaymentProviderEnum.CLOUDPAYMENTS,
        "txn-downgrade-refund",
        100_000,
        "downgrade-refund",
    )

    updated = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    assert updated.credit_balance == 0


async def test_a_plan_refund_never_touches_unrelated_topup_money(db_session, create_payment, create_subscription):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE)
    await apply_balance_delta(db_session, sub, 130_000, BalanceReasonEnum.TOPUP)
    await create_payment(
        provider_transaction_id="txn-plan-no-mint",
        amount=100_000,
        plan_id=sub.plan_id,
        payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
        status=PaymentStatusEnum.SUCCEEDED,
    )
    await db_session.flush()

    await PaymentService(db_session).record_refund(
        PaymentProviderEnum.CLOUDPAYMENTS,
        "txn-plan-no-mint",
        100_000,
        "no-mint-refund",
    )

    updated = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    assert updated.credit_balance == 130_000


async def test_a_plan_refund_reclaims_exactly_what_the_downgrade_minted(
    db_session,
    create_payment,
    create_subscription,
):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE)
    await apply_balance_delta(db_session, sub, 30_000, BalanceReasonEnum.TOPUP)
    payment = await create_payment(
        provider_transaction_id="txn-plan-minted",
        amount=100_000,
        plan_id=sub.plan_id,
        payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
        status=PaymentStatusEnum.SUCCEEDED,
    )
    await apply_balance_delta(
        db_session,
        sub,
        80_000,
        BalanceReasonEnum.PLAN_CHANGE_CREDIT,
        {"payment_id": str(payment.id)},
    )
    await db_session.flush()

    await PaymentService(db_session).record_refund(
        PaymentProviderEnum.CLOUDPAYMENTS,
        "txn-plan-minted",
        100_000,
        "minted-refund",
    )

    updated = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    assert updated.credit_balance == 30_000


async def test_two_plan_refunds_cannot_claw_the_same_minted_credit_twice(
    db_session,
    create_payment,
    create_subscription,
):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE)
    await apply_balance_delta(db_session, sub, 50_000, BalanceReasonEnum.TOPUP)
    payments = []
    for txn in ("txn-claw-1", "txn-claw-2"):
        payment = await create_payment(
            provider_transaction_id=txn,
            amount=40_000,
            plan_id=sub.plan_id,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            status=PaymentStatusEnum.SUCCEEDED,
        )
        payments.append(payment)
    await apply_balance_delta(
        db_session,
        sub,
        20_000,
        BalanceReasonEnum.PLAN_CHANGE_CREDIT,
        {"payment_id": str(payments[0].id)},
    )
    await db_session.flush()

    await PaymentService(db_session).record_refund(PaymentProviderEnum.CLOUDPAYMENTS, "txn-claw-1", 40_000, "claw-1")
    await PaymentService(db_session).record_refund(PaymentProviderEnum.CLOUDPAYMENTS, "txn-claw-2", 40_000, "claw-2")

    updated = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    assert updated.credit_balance == 50_000


async def test_a_refund_cannot_be_outrun_by_spending_the_credit(db_session, create_payment, create_subscription):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE)
    sub.credit_balance = 10_000
    await create_payment(
        provider_transaction_id="txn-outrun",
        amount=100_000,
        payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
        status=PaymentStatusEnum.SUCCEEDED,
    )
    await db_session.flush()

    await PaymentService(db_session).record_refund(PaymentProviderEnum.CLOUDPAYMENTS, "txn-outrun", 100_000, "outrun")

    updated = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    assert updated.credit_balance == 0


def test_every_balance_reason_is_wired_in_src():
    referenced = set()
    for path in Path(SRC).rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "BalanceReasonEnum"
            ):
                referenced.add(node.attr)

    assert {r.name for r in BalanceReasonEnum} - referenced == set()


@pytest.mark.parametrize(
    "deltas",
    [
        [50_000, -20_000],
        [10_000, -30_000, 5_000],
        [0, 7_500, -7_500],
        [100_000, -1, -99_999],
    ],
    ids=["spend_within", "overspend_clamped", "zero_is_a_noop", "drained_to_zero"],
)
async def test_the_balance_is_always_exactly_its_ledger(db_session, create_subscription, deltas):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE)
    for delta in deltas:
        await apply_balance_delta(db_session, sub, delta, BalanceReasonEnum.TOPUP)
    await db_session.flush()

    assert sub.credit_balance == await ledger_balance(db_session, sub.id)


async def test_a_wallet_never_goes_negative_and_says_what_it_could_not_cover(db_session, create_subscription):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE)
    await apply_balance_delta(db_session, sub, 10_000, BalanceReasonEnum.TOPUP)

    applied = await apply_balance_delta(db_session, sub, -25_000, BalanceReasonEnum.CALL_CHARGE)
    await db_session.flush()

    assert sub.credit_balance == 0
    assert applied == -10_000
    entries = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    assert entries.credit_balance == await ledger_balance(db_session, sub.id)


async def test_the_reconciler_reports_a_wallet_that_drifted_from_its_ledger(db_session, create_subscription, caplog):

    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE)
    await apply_balance_delta(db_session, sub, 30_000, BalanceReasonEnum.TOPUP)
    await db_session.commit()
    await db_session.execute(update(Subscription).where(Subscription.id == sub.id).values(credit_balance=29_000))
    await db_session.commit()

    with caplog.at_level(logging.ERROR):
        result = await reconcile_wallet_ledger_task()

    assert result["drifted"] >= 1
    assert "drifted from its ledger" in caplog.text


async def test_the_reconciler_is_quiet_when_every_wallet_matches(db_session, create_subscription, caplog):

    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE)
    await apply_balance_delta(db_session, sub, 12_500, BalanceReasonEnum.TOPUP)
    await db_session.commit()

    with caplog.at_level(logging.ERROR):
        result = await reconcile_wallet_ledger_task()

    assert result["drifted"] == 0
    assert "drifted from its ledger" not in caplog.text


async def test_an_uncovered_debit_is_reported_as_money_owed(db_session, create_subscription, caplog):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE)
    await apply_balance_delta(db_session, sub, 5_000, BalanceReasonEnum.TOPUP)
    await apply_balance_delta(db_session, sub, -18_000, BalanceReasonEnum.CALL_CHARGE)
    await db_session.commit()

    with caplog.at_level(logging.WARNING):
        result = await reconcile_wallet_ledger_task()

    assert result["owing"] >= 1
    assert "uncovered debits" in caplog.text


@pytest.mark.parametrize(
    ("reason", "delta", "expected_spend"),
    [
        (BalanceReasonEnum.CALL_CHARGE, -4_000, 4_000),
        (BalanceReasonEnum.PHONE_RENTAL, -21_000, 21_000),
        (BalanceReasonEnum.TOPUP, 50_000, 0),
        (BalanceReasonEnum.PLAN_CHANGE_CHARGE, -9_900, 0),
        (BalanceReasonEnum.RENEWAL_CHARGE, -29_900, 0),
        (BalanceReasonEnum.REFUND_CLAWBACK, -1_000, 0),
    ],
    ids=lambda v: v.value if hasattr(v, "value") else str(v),
)
async def test_only_usage_and_rentals_count_toward_the_spend_cap(
    db_session,
    create_subscription,
    reason,
    delta,
    expected_spend,
):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE)
    await apply_balance_delta(db_session, sub, 100_000, BalanceReasonEnum.TOPUP)
    sub.cycle_debit_minor = 0

    await apply_balance_delta(db_session, sub, delta, reason)

    assert sub.cycle_debit_minor == expected_spend


async def test_a_rental_refund_gives_back_the_spend_it_reverses(db_session, create_subscription):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE)
    await apply_balance_delta(db_session, sub, 100_000, BalanceReasonEnum.TOPUP)
    sub.cycle_debit_minor = 0
    await apply_balance_delta(db_session, sub, -21_000, BalanceReasonEnum.PHONE_RENTAL)

    await apply_balance_delta(db_session, sub, 21_000, BalanceReasonEnum.PHONE_RENTAL_REFUND)

    assert sub.cycle_debit_minor == 0


async def test_an_uncovered_debit_only_counts_what_was_actually_taken(db_session, create_subscription):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE)
    await apply_balance_delta(db_session, sub, 3_000, BalanceReasonEnum.TOPUP)
    sub.cycle_debit_minor = 0

    await apply_balance_delta(db_session, sub, -10_000, BalanceReasonEnum.CALL_CHARGE)

    assert sub.cycle_debit_minor == 3_000


async def test_the_reconciler_sees_a_wallet_that_has_no_ledger_at_all(db_session, create_subscription, caplog):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE)
    await db_session.execute(update(Subscription).where(Subscription.id == sub.id).values(credit_balance=50_000))
    await db_session.commit()

    with caplog.at_level(logging.ERROR):
        result = await reconcile_wallet_ledger_task()

    assert result["drifted"] >= 1
    assert str(sub.workspace_id) in caplog.text


async def test_two_racing_debits_settle_to_the_ledger_not_past_each_other(committed_billing_world):
    world = committed_billing_world
    barrier = asyncio.Barrier(2)

    async def debit(amount: int) -> int:
        async with db_module.async_session_maker() as session:
            subscription = (
                await session.execute(select(Subscription).where(Subscription.id == world.subscription_id))
            ).scalar_one()
            await barrier.wait()
            applied = await apply_balance_delta(session, subscription, -amount, BalanceReasonEnum.CALL_CHARGE)
            await session.commit()
            return applied

    first, second = await asyncio.gather(debit(6_000_000), debit(6_000_000))

    subscription = await world.subscription()
    assert subscription.credit_balance == 0
    assert first + second == -10_000_000
    assert subscription.cycle_debit_minor == 10_000_000
    async with db_module.async_session_maker() as session:
        assert await ledger_balance(session, world.subscription_id) == subscription.credit_balance


async def test_a_topup_can_never_overflow_the_balance_column(db_session, create_subscription):
    subscription = await create_subscription(credit_balance=0)
    service = PaymentService(db_session)

    with pytest.raises(TopupAmountTooHigh):
        await service._ensure_topup_allowed(subscription.workspace_id, TOPUP_MAX_KOPECKS + 1)


OPS_CLEARED_FLAGS = (
    "resolve_receipt_review",
    "resolve_archive_obligations",
    "resolve_unknown_charge",
    "resolve_payment_review",
)


@pytest.mark.parametrize("freer", OPS_CLEARED_FLAGS)
def test_an_operator_can_clear_a_reconciliation_flag_from_an_ops_script(freer):
    from_a_script = [caller for caller in _called_outside(freer, owner="") if "scripts/" in caller]

    assert from_a_script != []


@pytest.mark.parametrize(
    ("field", "blocker", "freer"), BLOCKING_STATES, ids=[f"{s[0]}:{s[2]}" for s in BLOCKING_STATES]
)
def test_every_state_that_can_block_a_customer_has_a_reachable_way_out(field, blocker, freer):
    writers = _functions_writing(field)

    assert blocker in writers
    assert freer in writers
    assert _called_outside(freer, owner=blocker) != []


def test_the_money_specification_debt_list_only_names_files_that_still_exist():
    missing = sorted(
        {nodeid.split("::")[0] for nodeid in UNTRIAGED_MONEY_SPECIFICATION_DEBT}
        - {str(path.relative_to(ROOT)) for path in (ROOT / "tests").rglob("test_*.py")}
    )

    assert missing == []


MONEY_GATE_EXEMPT = {
    "tests/handlers/call_helpers/test_cascade.py": "callback entitlement fixture; schedules child Call only, no financial mutation",
    "tests/handlers/test_call.py": "reads a Subscription for entitlement; writes no money",
    "tests/services/test_webhook.py": "outbound webhook delivery; the Subscription is only a fixture",
}


def test_every_test_that_touches_money_is_gated_by_the_money_specification():
    ungated = [
        module
        for module in money_test_modules()
        if not MONEY_TEST_AREAS.match(module) and module not in MONEY_GATE_EXEMPT
    ]

    assert ungated == []


def test_the_money_gate_claims_no_module_that_stopped_touching_money():
    touching = set(money_test_modules())
    stale = [module for module in MONEY_GATE_EXEMPT if module not in touching]

    assert stale == []
