import pytest
from sqlalchemy import select

from src.enums.billing import BalanceReasonEnum, PaymentProviderEnum, PaymentReviewVerdictEnum, PaymentStatusEnum
from src.models.balance_entry import BalanceEntry
from src.models.billing import Subscription
from src.services.financial_retention import FinancialObligationsUnresolved, resolve_archive_obligations
from src.services.payment import PaymentService
from src.services.plan_catalog import plan_price
from src.services.workspace import WorkspaceService
from src.utils.time_utils import utcnow


async def test_a_refunded_review_payment_stops_holding_the_closed_accounts_archive(
    db_session,
    test_user,
    create_payment,
    hold_payment_for_review,
):
    payment = await hold_payment_for_review(await create_payment(), 2_000, "BYN")
    await WorkspaceService(db_session).delete_workspace(test_user.workspace_id)
    with pytest.raises(FinancialObligationsUnresolved):
        await resolve_archive_obligations(db_session, test_user.workspace_id, "before-the-verdict", utcnow())

    reviewed = await PaymentService(db_session).resolve_payment_review(
        payment.id,
        PaymentReviewVerdictEnum.REFUNDED,
        "cp-refund-1",
        "ticket-7",
    )
    archive = await resolve_archive_obligations(db_session, test_user.workspace_id, "refund-confirmed", utcnow())

    assert payment.provider_data["error"] == "amount_currency_mismatch"
    assert (reviewed.status, reviewed.refunded_amount, reviewed.reconciliation_required) == (
        PaymentStatusEnum.FAILED,
        2_000,
        False,
    )
    assert archive.obligations_resolved_at is not None


async def test_cash_applied_to_the_wallet_settles_as_a_top_up_of_what_the_bank_took(
    db_session,
    create_subscription,
    create_payment,
    hold_payment_for_review,
    test_billing_plan,
):
    subscription = await create_subscription(credit_balance=0)
    stale_price = plan_price(test_billing_plan) - 10_000
    payment = await hold_payment_for_review(
        await create_payment(plan_id=test_billing_plan.id, amount=stale_price),
        stale_price,
        "RUB",
    )

    reviewed = await PaymentService(db_session).resolve_payment_review(
        payment.id,
        PaymentReviewVerdictEnum.APPLIED_TO_WALLET,
        "",
        "ticket-8",
    )

    credited = (
        await db_session.execute(
            select(BalanceEntry.reason, BalanceEntry.delta_minor).where(
                BalanceEntry.detail["payment_id"].astext == str(payment.id)
            )
        )
    ).all()
    wallet = (
        await db_session.execute(
            select(Subscription.credit_balance)
            .where(Subscription.id == subscription.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert payment.provider_data["error"] == "plan_price_mismatch"
    assert (reviewed.status, reviewed.received_amount, reviewed.wallet_credit_minor) == (
        PaymentStatusEnum.SUCCEEDED,
        stale_price,
        stale_price,
    )
    assert [tuple(row) for row in credited] == [(BalanceReasonEnum.TOPUP, stale_price)]
    assert (wallet, reviewed.reconciliation_required) == (stale_price, False)


async def test_nothing_captured_releases_a_mismatch_the_bank_never_charged(
    db_session,
    test_user,
    create_payment,
    hold_payment_for_review,
):
    payment = await hold_payment_for_review(await create_payment(), 0, "BYN")
    service = PaymentService(db_session)
    with pytest.raises(ValueError) as refused:
        await service.resolve_payment_review(payment.id, PaymentReviewVerdictEnum.REFUNDED, "cp-refund-0", "ticket-9")

    await service.resolve_payment_review(payment.id, PaymentReviewVerdictEnum.NOT_CAPTURED, "", "ticket-9")
    await WorkspaceService(db_session).delete_workspace(test_user.workspace_id)
    archive = await resolve_archive_obligations(db_session, test_user.workspace_id, "nothing-to-settle", utcnow())

    assert str(refused.value) == "nothing_was_captured"
    assert (payment.reconciliation_required, payment.refunded_amount) == (False, 0)
    assert archive.obligations_resolved_at is not None


async def test_a_verdict_the_ledger_contradicts_is_refused(db_session, create_payment, hold_payment_for_review):
    payment = await hold_payment_for_review(
        await create_payment(provider_transaction_id="cp-order-review"),
        2_000,
        "BYN",
    )
    service = PaymentService(db_session)
    refusals = []
    for verdict, refund_id in (
        (PaymentReviewVerdictEnum.REFUNDED, ""),
        (PaymentReviewVerdictEnum.APPLIED_TO_WALLET, ""),
    ):
        with pytest.raises(ValueError) as refused:
            await service.resolve_payment_review(payment.id, verdict, refund_id, "ticket-10")
        refusals.append(str(refused.value))
    await service.record_refund(PaymentProviderEnum.CLOUDPAYMENTS, "cp-order-review", 1_500, "cp-refund-partial")
    with pytest.raises(ValueError) as contradicted:
        await service.resolve_payment_review(payment.id, PaymentReviewVerdictEnum.NOT_CAPTURED, "", "ticket-10")

    with pytest.raises(ValueError, match="captured_cash_not_fully_refunded"):
        await service.resolve_payment_review(
            payment.id,
            PaymentReviewVerdictEnum.REFUNDED,
            "cp-refund-partial",
            "ticket-10",
        )
    await db_session.refresh(payment)
    assert payment.refunded_amount == 1_500
    assert payment.reconciliation_required is True
    assert "review_verdict" not in payment.provider_data

    reviewed = await service.resolve_payment_review(
        payment.id,
        PaymentReviewVerdictEnum.REFUNDED,
        "cp-refund-rest",
        "ticket-10",
    )
    with pytest.raises(ValueError) as closed:
        await service.resolve_payment_review(payment.id, PaymentReviewVerdictEnum.REFUNDED, "cp-refund-rest", "t-11")

    assert refusals == ["bank_refund_id_required", "captured_cash_cannot_reach_the_wallet"]
    assert str(contradicted.value) == "cash_is_recorded_for_this_payment"
    assert (reviewed.refunded_amount, reviewed.reconciliation_required) == (2_000, False)
    assert str(closed.value) == "not_a_payment_under_review"
