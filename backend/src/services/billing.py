import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from src.enums.billing import BalanceReasonEnum, CostCategoryEnum, SubscriptionStatusEnum
from src.enums.common import CurrencyEnum
from src.enums.conversion import ConversionGoalEnum
from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.infrastructure.db import db_context
from src.models.billing import RENEWAL_DUE_LEAD, Subscription, mark_low_balance_alert
from src.models.cost_event import CostEvent
from src.models.phone_number import PhoneNumber
from src.services.conversion import emit_attributed_conversion
from src.services.ledger import apply_balance_delta
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


def _calculate_plan_cost(billable_seconds: int, price_per_extra_minute_minor: int) -> int:
    if billable_seconds <= 0:
        return 0
    return billable_seconds * price_per_extra_minute_minor // 60


async def get_period_usage_seconds(subscription: Subscription) -> int:
    return subscription.period_bundle_seconds_used


async def get_period_billed_minor(subscription: Subscription) -> int:
    return subscription.period_debit_minor


RENEWAL_GRACE = timedelta(days=1)


@dataclass(frozen=True)
class Entitlement:
    admits: bool
    reason: str
    included_seconds_remaining: int
    balance_minor: int
    blocked_i18n_key: str | None


def _spend_cap_exceeded(subscription: Subscription, billed_minor: int) -> bool:
    return subscription.spend_cap is not None and billed_minor >= subscription.spend_cap


async def resolve_entitlement(subscription: Subscription | None) -> Entitlement:
    entitlement = await _resolve_entitlement_uncapped(subscription)
    if (
        entitlement.admits
        and subscription is not None
        and _spend_cap_exceeded(subscription, await get_period_billed_minor(subscription))
    ):
        return Entitlement(
            False,
            "Достигнут лимит расходов за период.",
            0,
            subscription.credit_balance,
            blocked_i18n_key="billing_blocked_spend_cap",
        )
    return entitlement


async def _resolve_entitlement_uncapped(subscription: Subscription | None) -> Entitlement:
    if subscription is None:
        return Entitlement(
            False,
            "Нет активной подписки. Оформите подписку, чтобы совершать звонки.",
            0,
            0,
            blocked_i18n_key="billing_blocked_no_subscription",
        )

    plan = subscription.plan
    balance = subscription.credit_balance
    if plan is None:
        return Entitlement(
            False,
            "Тариф недоступен. Обратитесь в поддержку.",
            0,
            balance,
            blocked_i18n_key="billing_blocked_no_plan",
        )

    if subscription.status == SubscriptionStatusEnum.TRIALING:
        if plan.included_minutes <= 0:
            return Entitlement(
                False,
                "Пробный период недоступен. Оформите тариф, чтобы совершать звонки.",
                0,
                balance,
                blocked_i18n_key="billing_blocked_trial_unavailable",
            )
        remaining = max(0, plan.included_minutes * 60 - await get_period_usage_seconds(subscription))
        if remaining <= 0:
            return Entitlement(
                False,
                "Пробные минуты закончились. Оформите тариф, чтобы продолжить.",
                0,
                balance,
                blocked_i18n_key="billing_blocked_trial_exhausted",
            )
        return Entitlement(True, "", remaining, balance, blocked_i18n_key=None)

    if subscription.status == SubscriptionStatusEnum.ACTIVE and is_paid_through(subscription):
        remaining = max(0, plan.included_minutes * 60 - await get_period_usage_seconds(subscription))
        if remaining > 0 or balance > 0:
            return Entitlement(True, "", remaining, balance, blocked_i18n_key=None)
        return Entitlement(
            False,
            "Пакет минут исчерпан. Пополните баланс, чтобы продолжить.",
            0,
            balance,
            blocked_i18n_key="billing_blocked_bundle_exhausted",
        )

    if subscription.status == SubscriptionStatusEnum.CANCELLED:
        return Entitlement(
            False,
            "Подписка отменена. Возобновите подписку, чтобы продолжить.",
            0,
            balance,
            blocked_i18n_key="billing_blocked_cancelled",
        )

    if balance > 0:
        return Entitlement(True, "", 0, balance, blocked_i18n_key=None)
    return Entitlement(
        False,
        "Оплата за период не поступила. Оплатите счёт, чтобы продолжить.",
        0,
        balance,
        blocked_i18n_key="billing_blocked_unpaid",
    )


def is_paid_through(subscription: Subscription) -> bool:
    if subscription.current_period_end is None:
        return False
    return utcnow() < subscription.current_period_end + RENEWAL_GRACE


def is_renewal_due(subscription: Subscription, now: datetime) -> bool:
    if subscription.current_period_end is None:
        return False
    return subscription.current_period_end <= now + RENEWAL_DUE_LEAD


@dataclass(frozen=True)
class CallUsage:
    workspace_id: UUID
    call_id: UUID
    seconds: int


BILLABLE_STATUSES = [
    SubscriptionStatusEnum.ACTIVE,
    SubscriptionStatusEnum.TRIALING,
    SubscriptionStatusEnum.PAST_DUE,
]


@dataclass(frozen=True)
class Settlement:
    bundle_seconds: int
    billable_seconds: int
    billed_minor: int


async def _split_usage(subscription: Subscription, seconds: int) -> Settlement:
    entitlement = await _resolve_entitlement_uncapped(subscription)
    bundle_seconds = min(seconds, entitlement.included_seconds_remaining)
    billable_seconds = seconds - bundle_seconds
    return Settlement(
        bundle_seconds=bundle_seconds,
        billable_seconds=billable_seconds,
        billed_minor=_calculate_plan_cost(billable_seconds, subscription.plan.price_per_extra_minute),
    )


async def price_running_total(workspace_id: UUID, seconds: int) -> int:
    return await calculate_call_billing(workspace_id, seconds)


SETTLEMENT_FAILED_KEY = "settlement_failed"


async def settle_call_usage(usage: CallUsage) -> int:
    if usage.seconds <= 0:
        return 0

    notify_low_balance = False
    async with db_context() as db:
        settled = await db.execute(
            select(CostEvent.detail)
            .where(
                CostEvent.call_id == usage.call_id,
                CostEvent.category == CostCategoryEnum.CUSTOMER_CALL_CHARGE.value,
            )
            .limit(1)
        )
        already = settled.scalar_one_or_none()
        if already is not None:
            return int(already.get("billed_minor", 0))

        result = await db.execute(
            select(Subscription)
            .options(joinedload(Subscription.plan))
            .where(
                Subscription.workspace_id == usage.workspace_id,
                Subscription.status.in_(BILLABLE_STATUSES),
            )
            .with_for_update(of=Subscription)
        )
        subscription = result.unique().scalar_one_or_none()
        if subscription is None or subscription.plan is None:
            logger.warning(f"settle_call_usage: workspace {usage.workspace_id} has no billable plan, charging 0")
            return 0

        settlement = await _split_usage(subscription, usage.seconds)
        subscription.period_bundle_seconds_used += settlement.bundle_seconds
        actual_debit = -await apply_balance_delta(
            db,
            subscription,
            -settlement.billed_minor,
            BalanceReasonEnum.CALL_CHARGE,
            {"call_id": str(usage.call_id) if usage.call_id else None, "billed_minor": settlement.billed_minor},
        )
        notify_low_balance = mark_low_balance_alert(subscription)
        db.add(
            CostEvent(
                workspace_id=usage.workspace_id,
                category=CostCategoryEnum.CUSTOMER_CALL_CHARGE.value,
                amount_minor=actual_debit,
                currency=CurrencyEnum.RUB,
                source=None,
                detail={
                    "bundle_seconds": settlement.bundle_seconds,
                    "billable_seconds": settlement.billable_seconds,
                    "billed_minor": settlement.billed_minor,
                },
                call_id=usage.call_id,
            )
        )
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            return settlement.billed_minor

    if notify_low_balance:
        from src.taskiq.tasks.billing import notify_low_balance_task

        await notify_low_balance_task.kiq(str(usage.workspace_id))
    return settlement.billed_minor


async def calculate_call_billing(workspace_id: UUID, duration_seconds: int) -> int:
    if duration_seconds <= 0:
        return 0

    async with db_context() as db:
        result = await db.execute(
            select(Subscription)
            .options(joinedload(Subscription.plan))
            .where(
                Subscription.workspace_id == workspace_id,
                Subscription.status.in_(BILLABLE_STATUSES),
            )
        )
        subscription = result.unique().scalar_one_or_none()

    if subscription is None or subscription.plan is None:
        logger.warning(
            f"calculate_call_billing: workspace {workspace_id} has no active-like sub, charging 0 — needs review"
        )
        return 0

    return (await _split_usage(subscription, duration_seconds)).billed_minor


async def debit_balance(
    workspace_id: UUID,
    amount_minor: int,
    cost_category: CostCategoryEnum | None = None,
    detail: dict[str, Any] | None = None,
    call_id: UUID | None = None,
) -> None:
    if amount_minor <= 0:
        return
    debited = False
    async with db_context() as db:
        if call_id is not None and cost_category is not None:
            already_charged = await db.execute(
                select(CostEvent.id)
                .where(CostEvent.call_id == call_id, CostEvent.category == cost_category.value)
                .limit(1)
            )
            if already_charged.scalar_one_or_none() is not None:
                return
        result = await db.execute(
            select(Subscription).where(Subscription.workspace_id == workspace_id).with_for_update()
        )
        subscription = result.scalar_one_or_none()
        notify_low_balance = False
        if subscription is not None:
            actual_debit = -await apply_balance_delta(
                db,
                subscription,
                -amount_minor,
                BalanceReasonEnum.CALL_CHARGE,
                {
                    "call_id": str(call_id) if call_id else None,
                    "category": cost_category.value if cost_category else None,
                },
            )
            notify_low_balance = mark_low_balance_alert(subscription)
            if cost_category is not None:
                db.add(
                    CostEvent(
                        workspace_id=workspace_id,
                        category=cost_category.value,
                        amount_minor=actual_debit,
                        currency=CurrencyEnum.RUB,
                        source=None,
                        detail=detail or {},
                        call_id=call_id,
                    )
                )
            try:
                await db.commit()
                debited = True
            except IntegrityError:
                await db.rollback()
                return
    if debited and notify_low_balance:
        from src.taskiq.tasks.billing import notify_low_balance_task

        await notify_low_balance_task.kiq(str(workspace_id))


async def on_payment_credited(workspace_id: UUID, amount_minor: int | None = None) -> None:
    await _emit_paid_conversion(workspace_id, amount_minor)


async def _emit_paid_conversion(workspace_id: UUID, amount_minor: int | None) -> None:
    try:
        async with db_context() as db:
            emitted = await emit_attributed_conversion(
                db,
                workspace_id,
                ConversionGoalEnum.PAID_SUBSCRIPTION,
                price_minor=amount_minor,
            )
            if emitted:
                await db.commit()
    except Exception:
        logger.exception(f"Failed to emit paid conversion for workspace {workspace_id}")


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


async def can_workspace_claim_pooled_phones(workspace_id: UUID) -> tuple[bool, str]:
    async with db_context() as db:
        result = await db.execute(select(Subscription).where(Subscription.workspace_id == workspace_id))
        subscription = result.scalar_one_or_none()
    if subscription is None:
        return False, "Нет активной подписки"
    if subscription.status == SubscriptionStatusEnum.CANCELLED:
        return False, "Подписка отменена. Возобновите подписку, чтобы арендовать номера."
    if subscription.status == SubscriptionStatusEnum.PAST_DUE:
        return False, "Оплата подписки просрочена. Погасите задолженность, чтобы арендовать номера."
    return True, ""


async def can_workspace_make_calls(workspace_id: UUID) -> tuple[bool, str]:
    try:
        async with db_context() as db:
            result = await db.execute(
                select(Subscription)
                .options(joinedload(Subscription.plan))
                .where(Subscription.workspace_id == workspace_id)
            )
            subscription = result.unique().scalar_one_or_none()

        if not subscription:
            logger.info(f"can_workspace_make_calls: no subscription for workspace {workspace_id}")

        entitlement = await resolve_entitlement(subscription)
        return entitlement.admits, entitlement.reason

    except Exception:
        logger.exception(f"Billing check failed for workspace {workspace_id}")
        return False, "Проверка биллинга временно недоступна. Попробуйте ещё раз."
