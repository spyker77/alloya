import logging
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlalchemy.orm import joinedload

from src.enums.billing import CostCategoryEnum, SubscriptionStatusEnum
from src.enums.common import CurrencyEnum
from src.enums.telephony import CallStatusEnum, PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.infrastructure.db import db_context
from src.models.billing import Subscription
from src.models.call import Call
from src.models.cost_event import CostEvent
from src.models.phone_number import PhoneNumber
from src.services.numbers import InsufficientBalanceError

logger = logging.getLogger(__name__)

# Fallback flat rate in kopecks (990 = 9.90 RUB/min). Only hit on
# data-integrity failure — every workspace normally has a Subscription.
RATES_PER_MINUTE_MINOR: dict[CurrencyEnum, int] = {CurrencyEnum.RUB: 990}


def calculate_billable_cost(duration_seconds: int | float, currency: CurrencyEnum) -> int:
    # Flat per-second billing; returns kopecks, floor-rounded.
    if duration_seconds <= 0:
        return 0
    return int(duration_seconds * RATES_PER_MINUTE_MINOR[currency] // 60)


def _calculate_plan_cost(billable_seconds: int, price_per_extra_minute_minor: int) -> int:
    if billable_seconds <= 0:
        return 0
    return billable_seconds * price_per_extra_minute_minor // 60


async def get_period_usage_seconds(subscription: Subscription) -> int:
    # Paid subs: [period_start, period_end). Trials have NULL period_end.
    filters = [
        Call.workspace_id == subscription.workspace_id,
        Call.status == CallStatusEnum.COMPLETED,
        Call.created_at >= subscription.current_period_start,
    ]
    if subscription.current_period_end is not None:
        filters.append(Call.created_at < subscription.current_period_end)
    async with db_context() as db:
        result = await db.execute(select(func.coalesce(func.sum(Call.duration), 0)).where(*filters))
        return int(result.scalar_one())


async def get_period_billed_minor(subscription: Subscription) -> int:
    # Spend-cap input. Reads the running total maintained by every debit
    # through ``debit_balance``. Previously this aggregated ``Call.billed_cost``
    # only — phone fees and any future wallet-funded spend silently bypassed
    # the cap. The column-based total is structurally future-proof.
    return subscription.period_debit_minor


async def calculate_call_billing(workspace_id: UUID, duration_seconds: int, currency: CurrencyEnum) -> int:
    # Cost of a single call in kopecks, scoped to the current period's bundle.
    if duration_seconds <= 0:
        return 0

    try:
        async with db_context() as db:
            result = await db.execute(
                select(Subscription)
                .options(joinedload(Subscription.plan))
                .where(
                    Subscription.workspace_id == workspace_id,
                    Subscription.status.in_(
                        [
                            SubscriptionStatusEnum.ACTIVE,
                            SubscriptionStatusEnum.TRIALING,
                            SubscriptionStatusEnum.PAST_DUE,
                        ]
                    ),
                )
            )
            subscription = result.unique().scalar_one_or_none()

        if subscription and subscription.plan:
            plan = subscription.plan
            included_seconds = plan.included_minutes * 60
            used_before = await get_period_usage_seconds(subscription)
            included_remaining = max(0, included_seconds - used_before)
            billable_seconds = max(0, duration_seconds - included_remaining)
            return _calculate_plan_cost(billable_seconds, plan.price_per_extra_minute)

        logger.warning("calculate_call_billing: workspace %s has no active-like sub, flat-rate fallback", workspace_id)
        return calculate_billable_cost(duration_seconds, currency)

    except Exception as e:
        logger.warning(f"Billing calculation failed for workspace {workspace_id}: {e}")
        return calculate_billable_cost(duration_seconds, currency)


async def debit_balance(
    workspace_id: UUID,
    amount_minor: int,
    *,
    strict: bool = False,
    cost_category: CostCategoryEnum | None = None,
    detail: dict | None = None,
) -> None:
    # strict=False clamps at 0 (used mid-call); strict=True raises on
    # insufficient balance (used for one-shot commitments like rentals).
    # The raise must happen outside ``db_context()`` so it doesn't
    # rollback a savepoint shared by the test session.
    if amount_minor <= 0:
        return
    debited = False
    available = 0
    async with db_context() as db:
        result = await db.execute(
            select(Subscription).where(Subscription.workspace_id == workspace_id).with_for_update()
        )
        subscription = result.scalar_one_or_none()
        if subscription is not None:
            available = subscription.credit_balance
            if not strict or available >= amount_minor:
                actual_debit = min(available, amount_minor) if not strict else amount_minor
                subscription.credit_balance = available - actual_debit
                # Period-to-date spend tracker. Spend-cap admit reads this
                # directly — every new debit reason (calls, phones, SMS, …)
                # automatically counts because every debit lands here.
                subscription.period_debit_minor += actual_debit
                if cost_category is not None:
                    db.add(
                        CostEvent(
                            workspace_id=workspace_id,
                            category=cost_category.value,
                            amount=amount_minor / 100,
                            currency=CurrencyEnum.RUB,
                            source="voximplant",
                            detail=detail or {},
                        )
                    )
                await db.commit()
                debited = True
    if strict and not debited:
        raise InsufficientBalanceError(required_minor=amount_minor, available_minor=available)


@dataclass(frozen=True)
class BalanceRunway:
    balance_minor: int
    monthly_burn_minor: int  # sum of fees on currently ACTIVE rented numbers
    months_remaining: float | None  # None when burn is 0
    days_remaining: int | None


async def compute_balance_runway(workspace_id: UUID) -> BalanceRunway:
    async with db_context() as db:
        sub_result = await db.execute(
            select(Subscription.credit_balance).where(Subscription.workspace_id == workspace_id)
        )
        balance = int(sub_result.scalar_one_or_none() or 0)

        burn_result = await db.execute(
            select(func.coalesce(func.sum(PhoneNumber.monthly_fee_minor), 0)).where(
                and_(
                    PhoneNumber.workspace_id == workspace_id,
                    PhoneNumber.source.in_(
                        [PhoneNumberSourceEnum.PROVIDER_RENTED, PhoneNumberSourceEnum.BYOC_FORWARDING]
                    ),
                    PhoneNumber.status == PhoneNumberStatusEnum.ACTIVE,
                )
            )
        )
        burn = int(burn_result.scalar_one())

    if burn <= 0:
        return BalanceRunway(balance_minor=balance, monthly_burn_minor=0, months_remaining=None, days_remaining=None)
    months = balance / burn
    return BalanceRunway(
        balance_minor=balance,
        monthly_burn_minor=burn,
        months_remaining=months,
        days_remaining=int(months * 30),
    )


async def can_workspace_rent_phones(workspace_id: UUID) -> tuple[bool, str]:
    # Renting is gated to subscriptions that have a real billing relationship.
    # Trial accounts cannot rent — phone fees aren't part of the trial bundle
    # and we'd otherwise be paying Voximplant for users who haven't paid us.
    # Cancelled accounts cannot rent — same reason, plus we explicitly release
    # rented numbers on cancellation.
    async with db_context() as db:
        result = await db.execute(select(Subscription).where(Subscription.workspace_id == workspace_id))
        subscription = result.scalar_one_or_none()
    if subscription is None:
        return False, "Нет активной подписки"
    if subscription.status == SubscriptionStatusEnum.CANCELLED:
        return False, "Подписка отменена. Возобновите подписку, чтобы арендовать номера."
    if subscription.status == SubscriptionStatusEnum.TRIALING:
        return False, "В пробном периоде аренда номеров недоступна. Перейдите на тариф."
    return True, ""


async def can_workspace_make_calls(workspace_id: UUID) -> tuple[bool, str]:
    # Admit policy:
    #   TRIALING       — allowed while bundle minutes remain
    #   ACTIVE/PAST_DUE — bundle space → allow; else balance>0 under cap → allow; else block
    #   spend cap reached → block; CANCELLED / missing → block
    try:
        async with db_context() as db:
            result = await db.execute(
                select(Subscription)
                .options(joinedload(Subscription.plan))
                .where(Subscription.workspace_id == workspace_id)
            )
            subscription = result.unique().scalar_one_or_none()

        if not subscription:
            logger.warning("can_workspace_make_calls: no subscription for workspace %s", workspace_id)
            return False, "No active subscription. Please subscribe to make calls."

        status = subscription.status
        plan = subscription.plan

        if status == SubscriptionStatusEnum.CANCELLED:
            return False, "Subscription cancelled. Please subscribe to continue making calls."

        if status == SubscriptionStatusEnum.TRIALING:
            if plan is None or plan.included_minutes <= 0:
                return False, "Trial is not available. Please subscribe to make calls."
            if await get_period_usage_seconds(subscription) >= plan.included_minutes * 60:
                return False, "Trial limit reached. Please subscribe to continue making calls."
            return True, ""

        if plan is None:
            return False, "Plan unavailable. Please contact support."

        # Spend cap takes precedence — even with balance, don't blow past it.
        if subscription.spend_cap is not None and await get_period_billed_minor(subscription) >= subscription.spend_cap:
            return False, "Spend limit reached for this billing period."

        used_seconds = await get_period_usage_seconds(subscription)
        if used_seconds < plan.included_minutes * 60:
            return True, ""

        if subscription.credit_balance > 0:
            return True, ""

        return False, "Bundle exhausted. Top up your balance to continue."

    except Exception as e:
        logger.warning(f"Billing check failed for workspace {workspace_id}: {e}")
        return True, ""
