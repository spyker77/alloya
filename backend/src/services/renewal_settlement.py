from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.billing import (
    BalanceReasonEnum,
    SubscriptionStatusEnum,
)
from src.infrastructure.db import lock_rows
from src.models.billing import BillingPlan, Invoice, Payment, Subscription
from src.services.invoice import InvoiceService
from src.services.ledger import apply_balance_delta
from src.services.phone_number import PhoneNumberService
from src.services.subscription_period import renew_period
from src.services.subscription_state import transition

CREDIT_APPLIED_KEY = "credit_applied"
CREDIT_REFUNDED_KEY = "credit_refunded"


def credit_reserved_for(payment: Payment) -> int:
    return int((payment.provider_data or {}).get(CREDIT_APPLIED_KEY) or 0)


async def reserve_renewal_credit(
    db: AsyncSession,
    payment: Payment,
    subscription: Subscription,
    amount: int,
) -> int:
    applied = -await apply_balance_delta(
        db,
        subscription,
        -amount,
        BalanceReasonEnum.RENEWAL_CHARGE,
        {"subscription_id": str(subscription.id), "payment_id": str(payment.id)},
    )
    payment.provider_data = {**(payment.provider_data or {}), CREDIT_APPLIED_KEY: applied}
    return applied


async def refund_reserved_credit(db: AsyncSession, payment: Payment) -> int:
    reserved = credit_reserved_for(payment)
    if reserved <= 0 or (payment.provider_data or {}).get(CREDIT_REFUNDED_KEY):
        return 0
    if payment.subscription_id is None:
        return 0
    subscription = (
        await lock_rows(db, select(Subscription).where(Subscription.id == payment.subscription_id))
    ).scalar_one_or_none()
    if subscription is None:
        return 0
    await apply_balance_delta(
        db,
        subscription,
        reserved,
        BalanceReasonEnum.RENEWAL_CHARGE_REFUND,
        {"subscription_id": str(subscription.id), "payment_id": str(payment.id)},
    )
    payment.provider_data = {**(payment.provider_data or {}), CREDIT_REFUNDED_KEY: True}
    await PhoneNumberService(db).revive_suspended_phones(subscription.workspace_id)
    return reserved


async def settle_renewal_payment(
    db: AsyncSession,
    payment: Payment,
    subscription: Subscription,
    plan: BillingPlan,
) -> Invoice:
    credit_applied = credit_reserved_for(payment)
    interval = payment.billing_interval or subscription.billing_interval
    subscription.plan_id = payment.plan_id or subscription.plan_id
    subscription.billing_interval = interval
    if payment.payment_provider is not None:
        subscription.payment_provider = payment.payment_provider
    subscription.cancel_at_period_end = False
    subscription.cancelled_at = None
    transition(subscription, SubscriptionStatusEnum.ACTIVE, "renewal payment settled")
    period_start, period_end = renew_period(subscription, interval)
    return await InvoiceService(db).create_period_invoice(
        subscription=subscription,
        plan=plan,
        period_start=period_start,
        period_end=period_end,
        payment_id=payment.id,
        credit_balance=credit_applied,
        billing_interval=interval,
    )


async def settle_renewal_from_credit(
    db: AsyncSession,
    subscription: Subscription,
    plan: BillingPlan,
    credit_applied: int,
) -> Invoice:
    transition(subscription, SubscriptionStatusEnum.ACTIVE, "renewed from credit balance")
    period_start, period_end = renew_period(subscription, subscription.billing_interval)
    invoice = await InvoiceService(db).create_period_invoice(
        subscription=subscription,
        plan=plan,
        period_start=period_start,
        period_end=period_end,
        payment_id=None,
        credit_balance=credit_applied,
    )
    if credit_applied > 0:
        await apply_balance_delta(
            db,
            subscription,
            -credit_applied,
            BalanceReasonEnum.RENEWAL_CHARGE,
            {"subscription_id": str(subscription.id)},
        )
    return invoice
