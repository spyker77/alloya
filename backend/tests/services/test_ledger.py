import pytest

from src.enums.billing import BalanceReasonEnum
from src.services.ledger import apply_balance_delta, ledger_balance, outstanding_shortfall


async def _owing(db_session, create_subscription, owed: int):
    subscription = await create_subscription()
    await apply_balance_delta(db_session, subscription, owed, BalanceReasonEnum.TOPUP, {"payment_id": "topup"})
    await apply_balance_delta(
        db_session, subscription, -owed, BalanceReasonEnum.PLAN_CHANGE_CHARGE, {"payment_id": "x"}
    )
    await apply_balance_delta(
        db_session,
        subscription,
        -owed,
        BalanceReasonEnum.REFUND_CLAWBACK,
        {"payment_id": "topup", "scope": "topup"},
    )
    return subscription


@pytest.mark.parametrize(
    "reason",
    [
        BalanceReasonEnum.RENEWAL_CHARGE_REFUND,
        BalanceReasonEnum.PLAN_CHANGE_REFUND,
        BalanceReasonEnum.PLAN_CHANGE_CREDIT,
        BalanceReasonEnum.PHONE_RENTAL_REFUND,
    ],
)
async def test_a_system_credit_pays_down_what_the_customer_still_owes_before_it_reaches_the_wallet(
    db_session,
    create_subscription,
    reason,
):
    subscription = await _owing(db_session, create_subscription, 10_000)

    first = await apply_balance_delta(db_session, subscription, 6_000, reason, {"payment_id": "credit-1"})
    owed_after_first = await outstanding_shortfall(db_session, subscription.id)
    second = await apply_balance_delta(db_session, subscription, 6_000, reason, {"payment_id": "credit-2"})

    assert (first, owed_after_first) == (0, 4_000)
    assert (second, await outstanding_shortfall(db_session, subscription.id)) == (2_000, 0)
    assert subscription.credit_balance == await ledger_balance(db_session, subscription.id) == 2_000


async def test_a_customer_top_up_is_never_taken_for_an_old_shortfall(db_session, create_subscription):
    subscription = await _owing(db_session, create_subscription, 10_000)

    topped = await apply_balance_delta(db_session, subscription, 5_000, BalanceReasonEnum.TOPUP, {"payment_id": "t2"})

    assert (topped, subscription.credit_balance) == (5_000, 5_000)
    assert await outstanding_shortfall(db_session, subscription.id) == 10_000
