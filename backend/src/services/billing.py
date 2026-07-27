import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from src.enums.billing import CostCategoryEnum, SubscriptionStatusEnum
from src.enums.common import CurrencyEnum
from src.enums.conversion import ConversionGoalEnum
from src.enums.telephony import CallStatusEnum, PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.infrastructure.db import db_context
from src.models.billing import Subscription
from src.models.call import Call
from src.models.cost_event import CostEvent
from src.models.phone_number import PhoneNumber
from src.services.conversion import emit_attributed_conversion
from src.services.numbers import InsufficientBalanceError
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


def _calculate_plan_cost(billable_seconds: int, price_per_extra_minute_minor: int) -> int:
    if billable_seconds <= 0:
        return 0
    return billable_seconds * price_per_extra_minute_minor // 60


async def get_period_usage_seconds(subscription: Subscription, exclude_call_id: UUID | None = None) -> int:
    # Paid subs: [period_start, period_end). Trials have NULL period_end.
    filters = [
        Call.workspace_id == subscription.workspace_id,
        Call.status == CallStatusEnum.COMPLETED,
        Call.created_at >= subscription.current_period_start,
    ]
    if subscription.current_period_end is not None:
        filters.append(Call.created_at < subscription.current_period_end)
    if exclude_call_id is not None:
        filters.append(Call.id != exclude_call_id)
    async with db_context() as db:
        result = await db.execute(select(func.coalesce(func.sum(Call.duration), 0)).where(*filters))
        return int(result.scalar_one())


async def get_period_billed_minor(subscription: Subscription) -> int:
    return subscription.period_debit_minor


RENEWAL_GRACE = timedelta(days=1)
RENEWAL_DUE_LEAD = timedelta(hours=24)
LOW_BALANCE_THRESHOLD_MINOR = 50_000  # 500 ₽
LOW_BALANCE_ALERT_COOLDOWN = timedelta(hours=24)


@dataclass(frozen=True)
class Entitlement:
    admits: bool
    reason: str
    included_seconds_remaining: int
    balance_minor: int
    blocked_i18n_key: str | None


def _spend_cap_exceeded(subscription: Subscription, billed_minor: int) -> bool:
    return subscription.spend_cap is not None and billed_minor >= subscription.spend_cap


async def resolve_entitlement(subscription: Subscription | None, exclude_call_id: UUID | None = None) -> Entitlement:
    entitlement = await _resolve_entitlement_uncapped(subscription, exclude_call_id)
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


async def _resolve_entitlement_uncapped(
    subscription: Subscription | None,
    exclude_call_id: UUID | None = None,
) -> Entitlement:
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
        remaining = max(0, plan.included_minutes * 60 - await get_period_usage_seconds(subscription, exclude_call_id))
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
        remaining = max(0, plan.included_minutes * 60 - await get_period_usage_seconds(subscription, exclude_call_id))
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


async def calculate_call_billing(workspace_id: UUID, duration_seconds: int, call_id: UUID | None = None) -> int:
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
            entitlement = await _resolve_entitlement_uncapped(subscription, exclude_call_id=call_id)
            billable_seconds = max(0, duration_seconds - entitlement.included_seconds_remaining)
            return _calculate_plan_cost(billable_seconds, subscription.plan.price_per_extra_minute)

        logger.warning(
            f"calculate_call_billing: workspace {workspace_id} has no active-like sub, charging 0 — needs review"
        )
        return 0

    except Exception:
        # Fail customer-favorable: a transient error must never bill an in-bundle call at the full rate.
        logger.exception(f"Billing calculation failed for workspace {workspace_id}; charging 0 — needs review")
        return 0


async def debit_balance(
    workspace_id: UUID,
    amount_minor: int,
    strict: bool = False,
    cost_category: CostCategoryEnum | None = None,
    detail: dict[str, Any] | None = None,
    call_id: UUID | None = None,
) -> None:
    if amount_minor <= 0:
        return
    debited = False
    available = 0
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
            available = subscription.credit_balance
            if not strict or available >= amount_minor:
                actual_debit = min(available, amount_minor) if not strict else amount_minor
                subscription.credit_balance = available - actual_debit
                subscription.period_debit_minor += actual_debit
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
        from src.taskiq.tasks.billing import notify_low_balance_task  # avoid import cycle

        await notify_low_balance_task.kiq(str(workspace_id))
    if strict and not debited:
        raise InsufficientBalanceError(required_minor=amount_minor, available_minor=available)


def mark_low_balance_alert(subscription: Subscription) -> bool:
    if not _should_alert_low_balance(subscription):
        return False
    subscription.low_balance_notified_at = utcnow()
    return True


def _should_alert_low_balance(subscription: Subscription) -> bool:
    if subscription.credit_balance >= LOW_BALANCE_THRESHOLD_MINOR:
        return False
    last = subscription.low_balance_notified_at
    return last is None or utcnow() - last >= LOW_BALANCE_ALERT_COOLDOWN


async def on_payment_credited(workspace_id: UUID, amount_minor: int | None = None) -> None:
    from src.taskiq.tasks.billing import revive_workspace_suspended_phones_task  # avoid import cycle

    await revive_workspace_suspended_phones_task.kiq(str(workspace_id))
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
