import logging
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from src.enums.billing import (
    BalanceReasonEnum,
    BillingIntervalEnum,
    PaymentStatusEnum,
    PlanChangeDirectionEnum,
    SubscriptionStatusEnum,
)
from src.models.billing import BillingPlan, Payment, Subscription
from src.schemas.billing import (
    ChangePlanResponse,
    InvoiceResponse,
    PlanChangePreviewResponse,
    SubscriptionResponse,
)
from src.services.billing import has_paid_coverage
from src.services.call_billing import rebase_bundle_usage
from src.services.financial_lock import lock_workspace_subscription
from src.services.invoice import InvoiceService
from src.services.ledger import apply_balance_delta
from src.services.payment_errors import (
    ActiveSubscriptionNotFound,
    InsufficientPlanChangeBalance,
    PaidPeriodEnded,
    PlanChangeTargetUnavailable,
    RenewalPaymentPending,
    SamePlanSelected,
    SubscriptionNotCancelling,
)
from src.services.payment_lifetime import pending_can_still_settle
from src.services.phone_number import PhoneNumberService, publish_phone_statuses
from src.services.subscription_cancel import cancel_subscription
from src.services.subscription_period import retime_period
from src.services.usage_cycle import bundle_seconds_used, cycle_end_for, cycle_start_for
from src.utils.billing_dates import prorate_amount
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PlanChangeQuote:
    credit_for_remaining: int
    new_prorated_cost: int
    net_charge: int
    net_credit: int
    interval_changed: bool
    starts_new_period: bool
    requires_topup: bool
    shortfall: int


def compute_plan_change_quote(
    subscription: Subscription,
    old_plan: BillingPlan,
    new_plan: BillingPlan,
    new_interval: BillingIntervalEnum,
    now: datetime,
) -> PlanChangeQuote:
    old_price = (
        old_plan.yearly_price if subscription.billing_interval == BillingIntervalEnum.YEARLY else old_plan.monthly_price
    )
    new_price = new_plan.yearly_price if new_interval == BillingIntervalEnum.YEARLY else new_plan.monthly_price

    credit_for_remaining = prorate_amount(
        old_price,
        subscription.current_period_start,
        subscription.current_period_end,
        now,
    )
    interval_changed = subscription.billing_interval != new_interval
    starts_new_period = interval_changed
    if starts_new_period:
        new_prorated_cost = new_price
    else:
        new_prorated_cost = prorate_amount(
            new_price,
            subscription.current_period_start,
            subscription.current_period_end,
            now,
        )

    net_charge = max(new_prorated_cost - credit_for_remaining, 0)
    net_credit = max(credit_for_remaining - new_prorated_cost, 0)
    shortfall = max(net_charge - subscription.credit_balance, 0)
    return PlanChangeQuote(
        credit_for_remaining=credit_for_remaining,
        new_prorated_cost=new_prorated_cost,
        net_charge=net_charge,
        net_credit=net_credit,
        interval_changed=interval_changed,
        starts_new_period=starts_new_period,
        requires_topup=shortfall > 0,
        shortfall=shortfall,
    )


def elapsed_share_of_bundle_delta(
    subscription: Subscription,
    old_plan: BillingPlan,
    new_plan: BillingPlan,
    now: datetime,
) -> int:
    used = bundle_seconds_used(subscription, now)
    cycle_start = cycle_start_for(subscription, now)
    cycle = (cycle_end_for(subscription, now) - cycle_start).total_seconds()
    if cycle <= 0:
        return used
    elapsed = min(max((now - cycle_start).total_seconds(), 0.0), cycle)
    delta_seconds = (new_plan.included_minutes - old_plan.included_minutes) * 60
    already_spent_share = int(delta_seconds * elapsed / cycle)
    return max(0, used + already_spent_share)


class PlanChangeMixin:
    async def set_spend_cap(self, workspace_id: UUID, spend_cap: int | None) -> Subscription | None:
        subscription = await lock_workspace_subscription(self.db, workspace_id)
        if not subscription:
            return None
        subscription.spend_cap = spend_cap
        await self.db.commit()
        return subscription

    async def cancel_subscription(self, workspace_id: UUID) -> Subscription | None:
        subscription = await lock_workspace_subscription(self.db, workspace_id)
        if not subscription:
            return None

        released = []
        if subscription.status in (SubscriptionStatusEnum.ACTIVE, SubscriptionStatusEnum.PAST_DUE):
            if has_paid_coverage(subscription, utcnow()):
                subscription.cancel_at_period_end = True
                subscription.cancelled_at = utcnow()
            else:
                released = await cancel_subscription(self.db, subscription, "customer cancelled unpaid subscription")
        await self.db.commit()
        await publish_phone_statuses(workspace_id, released)

        return subscription

    async def resume_subscription(self, workspace_id: UUID) -> Subscription | None:
        subscription = await lock_workspace_subscription(self.db, workspace_id)
        if not subscription:
            return None
        if not subscription.cancel_at_period_end or subscription.status != SubscriptionStatusEnum.ACTIVE:
            raise SubscriptionNotCancelling()
        if not has_paid_coverage(subscription, utcnow()):
            raise PaidPeriodEnded()

        subscription.cancel_at_period_end = False
        subscription.cancelled_at = None
        await self.db.commit()

        return subscription

    async def has_pending_renewal(self, subscription: Subscription) -> bool:
        pending = (
            await self.db.execute(
                select(Payment.id).where(
                    Payment.subscription_id == subscription.id,
                    Payment.plan_id.isnot(None),
                    Payment.status == PaymentStatusEnum.PENDING,
                    Payment.created_at >= subscription.current_period_start,
                    pending_can_still_settle(utcnow()),
                )
            )
        ).first()
        return pending is not None

    async def change_plan(
        self,
        workspace_id: UUID,
        new_plan_id: UUID,
        billing_interval: BillingIntervalEnum,
    ) -> ChangePlanResponse:
        now = utcnow()

        subscription = await lock_workspace_subscription(self.db, workspace_id)
        if not subscription or subscription.status != SubscriptionStatusEnum.ACTIVE:
            raise ActiveSubscriptionNotFound()

        if not has_paid_coverage(subscription, now):
            raise PaidPeriodEnded()
        if await self.has_pending_renewal(subscription):
            raise RenewalPaymentPending()

        old_plan = subscription.plan
        if old_plan.id == new_plan_id and subscription.billing_interval == billing_interval:
            raise SamePlanSelected()

        new_plan_result = await self.db.execute(select(BillingPlan).where(BillingPlan.id == new_plan_id))
        new_plan = new_plan_result.scalar_one_or_none()
        if not new_plan or not new_plan.is_active or new_plan.currency != old_plan.currency:
            raise PlanChangeTargetUnavailable()

        quote = compute_plan_change_quote(subscription, old_plan, new_plan, billing_interval, now)
        starts_new_period = quote.starts_new_period
        credit_for_remaining = quote.credit_for_remaining
        new_prorated_cost = quote.new_prorated_cost
        net_charge = quote.net_charge
        net_credit = quote.net_credit

        payment_id: UUID | None = None

        balance_applied = 0
        if net_charge > 0:
            if quote.requires_topup:
                raise InsufficientPlanChangeBalance(quote.shortfall, new_plan.currency)
            await apply_balance_delta(
                self.db,
                subscription,
                -net_charge,
                BalanceReasonEnum.PLAN_CHANGE_CHARGE,
                {
                    "plan_id": str(new_plan_id),
                    "payment_id": str(subscription.funding_payment_id) if subscription.funding_payment_id else None,
                },
            )
            balance_applied = net_charge

        elif net_credit > 0:
            await apply_balance_delta(
                self.db,
                subscription,
                net_credit,
                BalanceReasonEnum.PLAN_CHANGE_CREDIT,
                {
                    "plan_id": str(new_plan_id),
                    "payment_id": str(subscription.funding_payment_id) if subscription.funding_payment_id else None,
                },
            )

        bundle_used = elapsed_share_of_bundle_delta(subscription, old_plan, new_plan, now)
        await rebase_bundle_usage(self.db, subscription, bundle_used)
        if starts_new_period:
            subscription.billing_anchor_day = now.day
            subscription.funding_payment_id = None
            retime_period(subscription, now, billing_interval)
        subscription.plan_id = new_plan_id
        subscription.billing_interval = billing_interval
        subscription.cancel_at_period_end = False
        subscription.cancelled_at = None

        invoice_service = InvoiceService(self.db)
        invoice = await invoice_service.create_plan_change_invoice(
            workspace_id=workspace_id,
            subscription=subscription,
            old_plan=old_plan,
            new_plan=new_plan,
            credit_for_remaining=credit_for_remaining,
            new_plan_prorated_cost=new_prorated_cost,
            period_start=now,
            period_end=subscription.current_period_end,
            payment_id=payment_id,
            balance_applied=balance_applied,
        )

        revived = await PhoneNumberService(self.db).revive_suspended_phones(workspace_id) if net_credit > 0 else []
        await self.db.commit()
        await publish_phone_statuses(workspace_id, revived)

        return ChangePlanResponse(
            subscription=SubscriptionResponse.model_validate(subscription),
            invoice=InvoiceResponse.model_validate(invoice),
            credit_applied=credit_for_remaining,
            amount_charged=net_charge,
            message=(
                "Тариф изменён, доплата списана с баланса"
                if net_charge > 0
                else "Тариф изменён, разница зачислена на баланс"
            ),
        )

    async def preview_plan_change(
        self,
        workspace_id: UUID,
        new_plan_id: UUID,
        billing_interval: BillingIntervalEnum,
    ) -> PlanChangePreviewResponse:
        result = await self.db.execute(
            select(Subscription)
            .options(selectinload(Subscription.plan))
            .where(
                Subscription.workspace_id == workspace_id,
                Subscription.status == SubscriptionStatusEnum.ACTIVE,
            )
        )
        subscription = result.scalar_one_or_none()
        if not subscription:
            raise ActiveSubscriptionNotFound()
        if not has_paid_coverage(subscription, utcnow()):
            raise PaidPeriodEnded()
        if await self.has_pending_renewal(subscription):
            raise RenewalPaymentPending()

        new_plan_result = await self.db.execute(select(BillingPlan).where(BillingPlan.id == new_plan_id))
        new_plan = new_plan_result.scalar_one_or_none()
        if not new_plan or not new_plan.is_active or new_plan.currency != subscription.plan.currency:
            raise PlanChangeTargetUnavailable()

        quote = compute_plan_change_quote(subscription, subscription.plan, new_plan, billing_interval, utcnow())
        if quote.net_charge > 0:
            direction = PlanChangeDirectionEnum.UPGRADE
        elif quote.net_credit > 0:
            direction = PlanChangeDirectionEnum.DOWNGRADE
        else:
            direction = PlanChangeDirectionEnum.NO_CHANGE
        return PlanChangePreviewResponse(
            direction=direction,
            net_charge=quote.net_charge,
            net_credit=quote.net_credit,
            credit_for_remaining=quote.credit_for_remaining,
            new_prorated_cost=quote.new_prorated_cost,
            interval_changed=quote.interval_changed,
            requires_topup=quote.requires_topup,
            shortfall=quote.shortfall,
            currency=new_plan.currency,
        )
