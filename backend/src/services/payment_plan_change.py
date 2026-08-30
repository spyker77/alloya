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
from src.infrastructure.db import lock_rows
from src.models.billing import BillingPlan, Payment, Subscription
from src.schemas.billing import (
    ChangePlanResponse,
    InvoiceResponse,
    PlanChangePreviewResponse,
    SubscriptionResponse,
)
from src.services.billing import is_paid_through
from src.services.invoice import InvoiceService
from src.services.ledger import apply_balance_delta
from src.services.phone_number import PhoneNumberService, publish_phone_statuses
from src.services.subscription_period import retime_period
from src.services.usage_cycle import (
    bundle_seconds_used,
    cycle_end_for,
    cycle_start_for,
    restart_bundle_cycle,
    roll_usage_cycle,
)
from src.utils.billing_dates import prorate_amount
from src.utils.currency import format_amount
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PlanChangeQuote:
    credit_for_remaining: int  # prorated credit for the old plan's unused period
    new_prorated_cost: int  # new plan cost — prorated (same interval) or full (interval change)
    net_charge: int  # debited from the wallet on an upgrade (0 otherwise)
    net_credit: int  # credited to the wallet on a downgrade (0 otherwise)
    interval_changed: bool
    starts_new_period: bool
    requires_topup: bool  # net_charge exceeds the current wallet balance
    shortfall: int  # how much to top up when requires_topup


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
        result = await lock_rows(
            self.db,
            select(Subscription)
            .options(selectinload(Subscription.plan))
            .where(Subscription.workspace_id == workspace_id),
        )
        subscription = result.scalar_one_or_none()
        if not subscription:
            return None
        subscription.spend_cap = spend_cap
        await self.db.commit()
        return subscription

    async def cancel_subscription(self, workspace_id: UUID) -> Subscription | None:
        result = await lock_rows(
            self.db,
            select(Subscription)
            .options(selectinload(Subscription.plan))
            .where(Subscription.workspace_id == workspace_id),
        )
        subscription = result.scalar_one_or_none()
        if not subscription:
            return None

        subscription.cancel_at_period_end = True
        subscription.cancelled_at = utcnow()
        await self.db.commit()

        return subscription

    async def resume_subscription(self, workspace_id: UUID) -> Subscription | None:
        result = await lock_rows(
            self.db,
            select(Subscription)
            .options(selectinload(Subscription.plan))
            .where(Subscription.workspace_id == workspace_id),
        )
        subscription = result.scalar_one_or_none()
        if not subscription:
            return None
        if not subscription.cancel_at_period_end or subscription.status != SubscriptionStatusEnum.ACTIVE:
            raise ValueError("Подписка не запланирована к отмене")
        if not is_paid_through(subscription):
            raise ValueError("Оплаченный период уже закончился — оформите подписку заново")

        subscription.cancel_at_period_end = False
        subscription.cancelled_at = None
        await self.db.commit()

        return subscription

    async def _refuse_plan_change_with_renewal_in_flight(self, subscription: Subscription) -> None:
        pending = (
            await self.db.execute(
                select(Payment.id).where(
                    Payment.subscription_id == subscription.id,
                    Payment.plan_id.isnot(None),
                    Payment.status == PaymentStatusEnum.PENDING,
                    Payment.created_at >= subscription.current_period_start,
                )
            )
        ).first()
        if pending is not None:
            raise ValueError(
                "По подписке уже выставлен счёт на продление. Дождитесь его оплаты или отмены, прежде чем менять тариф."
            )

    async def change_plan(
        self,
        workspace_id: UUID,
        new_plan_id: UUID,
        billing_interval: BillingIntervalEnum,
    ) -> ChangePlanResponse:
        now = utcnow()

        result = await lock_rows(
            self.db,
            select(Subscription)
            .options(selectinload(Subscription.plan))
            .where(Subscription.workspace_id == workspace_id, Subscription.status == SubscriptionStatusEnum.ACTIVE),
        )
        subscription = result.scalar_one_or_none()
        if not subscription:
            raise ValueError("Активная подписка не найдена")

        await self._refuse_plan_change_with_renewal_in_flight(subscription)

        old_plan = subscription.plan
        if old_plan.id == new_plan_id and subscription.billing_interval == billing_interval:
            raise ValueError("Вы уже на этом плане и периоде оплаты")

        new_plan_result = await self.db.execute(select(BillingPlan).where(BillingPlan.id == new_plan_id))
        new_plan = new_plan_result.scalar_one_or_none()
        if not new_plan or not new_plan.is_active:
            raise ValueError("План не найден или недоступен")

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
                raise ValueError(
                    f"Недостаточно средств на балансе для смены тарифа — не хватает "
                    f"{format_amount(quote.shortfall, new_plan.currency)}. Пополните баланс и повторите."
                )
            await apply_balance_delta(
                self.db,
                subscription,
                -net_charge,
                BalanceReasonEnum.PLAN_CHANGE_CHARGE,
                {"plan_id": str(new_plan_id)},
            )
            balance_applied = net_charge

        elif net_credit > 0:
            await apply_balance_delta(
                self.db,
                subscription,
                net_credit,
                BalanceReasonEnum.PLAN_CHANGE_CREDIT,
                {"plan_id": str(new_plan_id)},
            )

        # Apply sub mutations only after charge succeeded — avoids corrupting sub on failure.
        bundle_used = elapsed_share_of_bundle_delta(subscription, old_plan, new_plan, now)
        if starts_new_period:
            subscription.billing_anchor_day = now.day
            retime_period(subscription, now, billing_interval)
            restart_bundle_cycle(subscription, now)
        else:
            roll_usage_cycle(subscription, now)
        subscription.cycle_bundle_seconds_used = bundle_used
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
                f"Upgraded to {new_plan.name}. {net_charge} kopecks debited from balance."
                if net_charge > 0
                else f"Changed to {new_plan.name}. {net_credit} kopecks credited to your balance."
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
            raise ValueError("Активная подписка не найдена")

        new_plan_result = await self.db.execute(select(BillingPlan).where(BillingPlan.id == new_plan_id))
        new_plan = new_plan_result.scalar_one_or_none()
        if not new_plan or not new_plan.is_active:
            raise ValueError("План не найден или недоступен")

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
