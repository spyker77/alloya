import logging
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from src.enums.billing import (
    BalanceReasonEnum,
    PaymentStatusEnum,
    PlanChangeDirectionEnum,
    SubscriptionStatusEnum,
)
from src.models.billing import BillingPlan, Payment, Subscription
from src.schemas.billing import (
    ChangePlanResponse,
    InvoiceResponse,
    PlanChangePreviewResponse,
    ScheduledPlanChangeResponse,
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
    NoScheduledPlanChange,
    PaidPeriodEnded,
    PlanChangeTargetUnavailable,
    PrepaidPeriodChange,
    RenewalPaymentPending,
    SamePlanSelected,
    SubscriptionNotCancelling,
)
from src.services.payment_lifetime import UNKNOWN_OUTCOME_KEY, pending_can_still_settle
from src.services.phone_number import publish_phone_statuses
from src.services.plan_catalog import plan_price
from src.services.subscription_cancel import cancel_subscription
from src.services.subscription_period import clear_prepaid_terms, period_is_prepaid
from src.services.subscription_schedule import (
    ScheduledPlanChange,
    clear_scheduled_plan_change,
    load_scheduled_plan_change,
    payment_renews_this_subscription,
    schedule_plan_change,
)
from src.services.usage_cycle import elapsed_share_of_bundle_delta
from src.utils.billing_dates import prorate_amount
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PlanChangeQuote:
    credit_for_remaining: int
    new_prorated_cost: int
    net_charge: int
    net_credit: int
    requires_topup: bool
    shortfall: int


def compute_plan_change_quote(
    subscription: Subscription,
    old_plan: BillingPlan,
    new_plan: BillingPlan,
    now: datetime,
) -> PlanChangeQuote:
    old_price = plan_price(old_plan)
    new_price = plan_price(new_plan)

    credit_for_remaining = prorate_amount(
        old_price,
        subscription.current_period_start,
        subscription.current_period_end,
        now,
    )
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
        requires_topup=shortfall > 0,
        shortfall=shortfall,
    )


def cancellation_is_immediate(subscription: Subscription, now: datetime) -> bool:
    return subscription.status in (
        SubscriptionStatusEnum.ACTIVE,
        SubscriptionStatusEnum.PAST_DUE,
    ) and not has_paid_coverage(subscription, now)


def pending_renewals(subscription: Subscription):
    return (
        select(Payment)
        .where(
            Payment.subscription_id == subscription.id,
            Payment.plan_id.isnot(None),
            Payment.status == PaymentStatusEnum.PENDING,
            Payment.created_at >= subscription.current_period_start,
            pending_can_still_settle(utcnow()),
        )
        .order_by(Payment.created_at.desc(), Payment.id.desc())
        .limit(1)
    )


def plan_change_direction(old_plan: BillingPlan, new_plan: BillingPlan) -> PlanChangeDirectionEnum:
    if plan_price(new_plan) > plan_price(old_plan):
        return PlanChangeDirectionEnum.UPGRADE
    if plan_price(new_plan) < plan_price(old_plan):
        return PlanChangeDirectionEnum.DOWNGRADE
    return PlanChangeDirectionEnum.NO_CHANGE


def _scheduled_change_response(scheduled: ScheduledPlanChange | None) -> ScheduledPlanChangeResponse | None:
    if scheduled is None:
        return None
    return ScheduledPlanChangeResponse(plan=scheduled.plan, applies_at=scheduled.applies_at)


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
            clear_scheduled_plan_change(subscription)
            if cancellation_is_immediate(subscription, utcnow()):
                released = await cancel_subscription(self.db, subscription, "customer cancelled unpaid subscription")
            else:
                subscription.cancel_at_period_end = True
                subscription.cancelled_at = utcnow()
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
        return await self.pending_renewal(subscription) is not None

    async def pending_renewal(self, subscription: Subscription) -> Payment | None:
        return (await self.db.execute(pending_renewals(subscription))).scalar_one_or_none()

    async def renewal_awaiting_customer(self, subscription: Subscription) -> Payment | None:
        return (
            await self.db.execute(
                pending_renewals(subscription).where(Payment.provider_data[UNKNOWN_OUTCOME_KEY].astext.is_(None))
            )
        ).scalar_one_or_none()

    async def change_plan(self, workspace_id: UUID, new_plan_id: UUID) -> ChangePlanResponse:
        now = utcnow()

        subscription = await lock_workspace_subscription(self.db, workspace_id)
        if not subscription or subscription.status != SubscriptionStatusEnum.ACTIVE:
            raise ActiveSubscriptionNotFound()

        if not has_paid_coverage(subscription, now):
            raise PaidPeriodEnded()
        if period_is_prepaid(subscription, now):
            raise PrepaidPeriodChange()
        if await self.has_pending_renewal(subscription):
            raise RenewalPaymentPending()

        old_plan = subscription.plan
        if old_plan.id == new_plan_id:
            raise SamePlanSelected()

        new_plan_result = await self.db.execute(select(BillingPlan).where(BillingPlan.id == new_plan_id))
        new_plan = new_plan_result.scalar_one_or_none()
        if not new_plan or not new_plan.is_active or new_plan.currency != old_plan.currency:
            raise PlanChangeTargetUnavailable()

        if plan_change_direction(old_plan, new_plan) == PlanChangeDirectionEnum.DOWNGRADE:
            return await self._schedule_downgrade(subscription, new_plan)

        quote = compute_plan_change_quote(subscription, old_plan, new_plan, now)
        clear_scheduled_plan_change(subscription)
        credit_for_remaining = quote.credit_for_remaining
        new_prorated_cost = quote.new_prorated_cost
        net_charge = quote.net_charge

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

        bundle_used = elapsed_share_of_bundle_delta(subscription, old_plan, new_plan, now)
        clear_prepaid_terms(subscription)
        await rebase_bundle_usage(self.db, subscription, bundle_used)
        subscription.plan = new_plan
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

        await self.db.commit()

        return ChangePlanResponse(
            subscription=SubscriptionResponse.model_validate(subscription),
            invoice=InvoiceResponse.model_validate(invoice),
            scheduled_change=None,
            credit_applied=credit_for_remaining,
            amount_charged=net_charge,
            message="Тариф изменён, доплата списана с баланса" if net_charge > 0 else "Тариф изменён",
        )

    async def _schedule_downgrade(self, subscription: Subscription, new_plan: BillingPlan) -> ChangePlanResponse:
        schedule_plan_change(subscription, new_plan.id)
        subscription.cancel_at_period_end = False
        subscription.cancelled_at = None
        await self.db.commit()
        scheduled = await load_scheduled_plan_change(self.db, subscription)
        return ChangePlanResponse(
            subscription=SubscriptionResponse.model_validate(subscription),
            invoice=None,
            scheduled_change=_scheduled_change_response(scheduled),
            credit_applied=0,
            amount_charged=0,
            message="Тариф сменится в конце оплаченного периода — до тех пор действует текущий",
        )

    async def cancel_scheduled_plan_change(self, workspace_id: UUID) -> Subscription | None:
        subscription = await lock_workspace_subscription(self.db, workspace_id)
        if not subscription:
            return None
        if period_is_prepaid(subscription, utcnow()):
            raise PrepaidPeriodChange()
        if await self.has_pending_renewal(subscription):
            raise RenewalPaymentPending()
        if not clear_scheduled_plan_change(subscription):
            raise NoScheduledPlanChange()
        await self.db.commit()
        return subscription

    async def scheduled_plan_change(
        self, subscription: Subscription, pending: Payment | None
    ) -> ScheduledPlanChange | None:
        if (
            subscription.status in (SubscriptionStatusEnum.ACTIVE, SubscriptionStatusEnum.PAST_DUE)
            and subscription.previous_plan_id is not None
            and period_is_prepaid(subscription, utcnow())
        ):
            return ScheduledPlanChange(subscription.plan, subscription.current_period_start)
        if (
            pending is not None
            and pending.plan_id != subscription.plan_id
            and pending.service_period_start in (None, subscription.current_period_end)
            and pending.currency == subscription.plan.currency
            and await payment_renews_this_subscription(self.db, subscription, pending.plan_id)
        ):
            plan = await self.db.get(BillingPlan, pending.plan_id)
            applies_at = pending.service_period_start or subscription.current_period_end
            if plan is not None and applies_at is not None:
                return ScheduledPlanChange(plan, applies_at)
        return await load_scheduled_plan_change(self.db, subscription)

    async def preview_plan_change(self, workspace_id: UUID, new_plan_id: UUID) -> PlanChangePreviewResponse:
        result = await self.db.execute(
            select(Subscription)
            .options(selectinload(Subscription.plan), selectinload(Subscription.previous_plan))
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
        if period_is_prepaid(subscription, utcnow()):
            raise PrepaidPeriodChange()
        if await self.has_pending_renewal(subscription):
            raise RenewalPaymentPending()

        new_plan_result = await self.db.execute(select(BillingPlan).where(BillingPlan.id == new_plan_id))
        new_plan = new_plan_result.scalar_one_or_none()
        if not new_plan or not new_plan.is_active or new_plan.currency != subscription.plan.currency:
            raise PlanChangeTargetUnavailable()

        direction = plan_change_direction(subscription.plan, new_plan)
        quote = (
            PlanChangeQuote(0, 0, 0, 0, False, 0)
            if direction == PlanChangeDirectionEnum.DOWNGRADE
            else compute_plan_change_quote(subscription, subscription.plan, new_plan, utcnow())
        )
        return PlanChangePreviewResponse(
            direction=direction,
            applies_at=subscription.current_period_end if direction == PlanChangeDirectionEnum.DOWNGRADE else None,
            net_charge=quote.net_charge,
            net_credit=quote.net_credit,
            credit_for_remaining=quote.credit_for_remaining,
            new_prorated_cost=quote.new_prorated_cost,
            requires_topup=quote.requires_topup,
            shortfall=quote.shortfall,
            currency=new_plan.currency,
        )
