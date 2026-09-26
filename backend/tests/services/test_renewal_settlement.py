from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from src.enums.billing import BalanceReasonEnum, PaymentProviderEnum, PaymentStatusEnum
from src.models.billing import Subscription
from src.services.ledger import apply_balance_delta
from src.services.payment_lifetime import UNKNOWN_OUTCOME_KEY
from src.services.renewal_settlement import settle_renewal_from_credit
from src.utils.time_utils import utcnow


async def test_a_renewal_paid_from_credit_retires_an_open_invoice_but_leaves_an_unknown_charge_to_its_verdict(
    db_session,
    create_subscription,
    create_payment,
):
    subscription = await create_subscription(current_period_end=utcnow() - timedelta(hours=1))
    subscription = (
        await db_session.execute(
            select(Subscription)
            .options(selectinload(Subscription.plan), selectinload(Subscription.previous_plan))
            .where(Subscription.id == subscription.id)
        )
    ).scalar_one()
    price = subscription.plan.monthly_price
    invoice = await create_payment(
        amount=price,
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        subscription_id=subscription.id,
        plan_id=subscription.plan_id,
        service_period_start=subscription.current_period_end,
    )
    unknown = await create_payment(
        amount=price,
        subscription_id=subscription.id,
        plan_id=subscription.plan_id,
        service_period_start=subscription.current_period_end,
        provider_data={UNKNOWN_OUTCOME_KEY: "timeout"},
    )
    await apply_balance_delta(db_session, subscription, price, BalanceReasonEnum.TOPUP, {"payment_id": "topup"})

    await settle_renewal_from_credit(db_session, subscription, subscription.plan, price)

    assert (invoice.status, unknown.status) == (PaymentStatusEnum.FAILED, PaymentStatusEnum.PENDING)
