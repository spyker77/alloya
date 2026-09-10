from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.billing import BalanceReasonEnum, PaymentStatusEnum, SubscriptionStatusEnum
from src.infrastructure.db import lock_rows
from src.models.billing import BillingPlan, Invoice, Payment, Subscription
from src.services.call_billing import checkpoint_usage_cycle, rebase_renewal_usage
from src.services.invoice import InvoiceService
from src.services.ledger import apply_balance_delta
from src.services.phone_number import PhoneNumberService
from src.services.subscription_period import effective_plan, preserve_prepaid_terms, renew_period
from src.services.subscription_schedule import clear_scheduled_plan_change
from src.services.subscription_state import transition
from src.utils.billing_dates import next_billing_date
from src.utils.time_utils import utcnow

CREDIT_APPLIED_KEY = "credit_applied"
CREDIT_REFUNDED_KEY = "credit_refunded"
SUPERSEDED_REASON = "superseded_by_settlement"


def credit_reserved_for(payment: Payment) -> int:
    data = payment.provider_data or {}
    return 0 if data.get(CREDIT_REFUNDED_KEY) else int(data.get(CREDIT_APPLIED_KEY) or 0)


def renewal_bounds(subscription: Subscription) -> tuple[datetime, datetime]:
    starts_at = subscription.current_period_end or subscription.current_period_start
    ends_at = next_billing_date(subscription.billing_anchor_day, starts_at)
    now = utcnow()
    while ends_at <= now:
        ends_at = next_billing_date(subscription.billing_anchor_day, ends_at)
    return starts_at, ends_at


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
    payment.provider_data = {
        **(payment.provider_data or {}),
        CREDIT_APPLIED_KEY: applied,
        CREDIT_REFUNDED_KEY: False,
    }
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


async def supersede_pending_renewals(
    db: AsyncSession,
    subscription: Subscription,
    period_start: datetime,
    funding_payment_id: UUID | None,
) -> list[Payment]:
    query = select(Payment).where(
        Payment.subscription_id == subscription.id,
        Payment.plan_id.is_not(None),
        Payment.status == PaymentStatusEnum.PENDING,
        Payment.service_period_start == period_start,
    )
    if funding_payment_id is not None:
        query = query.where(Payment.id != funding_payment_id)
    superseded = list((await lock_rows(db, query)).scalars().all())
    for stale in superseded:
        stale.status = PaymentStatusEnum.FAILED
        stale.provider_data = {**(stale.provider_data or {}), "reconcile_reason": SUPERSEDED_REASON}
        await refund_reserved_credit(db, stale)
    return superseded


async def settle_renewal_payment(
    db: AsyncSession,
    payment: Payment,
    subscription: Subscription,
    plan: BillingPlan,
) -> Invoice:
    now = utcnow()
    await checkpoint_usage_cycle(db, subscription, now)
    old_plan = effective_plan(subscription, now)
    credit_applied = credit_reserved_for(payment)
    preserve_prepaid_terms(subscription, plan, renewal_bounds(subscription)[0])
    subscription.plan = plan
    clear_scheduled_plan_change(subscription)
    if payment.payment_provider is not None:
        subscription.payment_provider = payment.payment_provider
    subscription.cancel_at_period_end = False
    subscription.cancelled_at = None
    transition(subscription, SubscriptionStatusEnum.ACTIVE, "renewal payment settled")
    period_start, period_end = renew_period(subscription)
    await rebase_renewal_usage(db, subscription, old_plan, now)
    subscription.funding_payment_id = payment.id
    payment.service_period_start = period_start
    payment.service_period_end = period_end
    await supersede_pending_renewals(db, subscription, period_start, payment.id)
    await PhoneNumberService(db).revive_suspended_phones(subscription.workspace_id)
    return await InvoiceService(db).create_period_invoice(
        subscription=subscription,
        plan=plan,
        period_start=period_start,
        period_end=period_end,
        payment_id=payment.id,
        credit_balance=credit_applied,
    )


async def settle_renewal_from_credit(
    db: AsyncSession,
    subscription: Subscription,
    plan: BillingPlan,
    credit_applied: int,
) -> Invoice:
    now = utcnow()
    await checkpoint_usage_cycle(db, subscription, now)
    old_plan = effective_plan(subscription, now)
    preserve_prepaid_terms(subscription, plan, renewal_bounds(subscription)[0])
    subscription.plan = plan
    clear_scheduled_plan_change(subscription)
    transition(subscription, SubscriptionStatusEnum.ACTIVE, "renewed from credit balance")
    period_start, period_end = renew_period(subscription)
    await rebase_renewal_usage(db, subscription, old_plan, now)
    subscription.funding_payment_id = None
    await supersede_pending_renewals(db, subscription, period_start, None)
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
    await PhoneNumberService(db).revive_suspended_phones(subscription.workspace_id)
    return invoice
