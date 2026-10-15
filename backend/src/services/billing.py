import logging
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from src.enums.billing import (
    CostCategoryEnum,
    EntitlementHoldReasonEnum,
    PaymentProviderEnum,
    SubscriptionStatusEnum,
)
from src.enums.conversion import ConversionGoalEnum
from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.infrastructure.db import db_context
from src.infrastructure.payments.base import WIRE_PROVIDERS
from src.models.billing import RENEWAL_DUE_LEAD, RENEWAL_GRACE, BillingPlan, Subscription, mark_low_balance_alert
from src.models.call import Call
from src.models.cost_event import CostEvent
from src.models.phone_number import PhoneNumber
from src.models.usage_cycle import SubscriptionUsageCycle
from src.services.call_billing import checkpoint_usage_cycle
from src.services.conversion import emit_attributed_conversion
from src.services.dial_errors import BillingNotAllowed
from src.services.financial_lock import lock_workspace_subscription
from src.services.ledger import apply_call_charge
from src.services.plan_catalog import plan_price
from src.services.subscription_period import effective_plan
from src.services.subscription_state import (
    clear_entitlement_hold,
    schedule_dunning_retry,
    schedule_wire_invoice_retry,
    transition,
)
from src.services.usage_cycle import (
    bundle_seconds_used,
    consume_bundle_seconds,
    cycle_allowance_seconds,
    debit_minor,
    roll_usage_cycle,
)
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


def _calculate_plan_cost(billable_seconds: int, price_per_extra_minute_minor: int) -> int:
    if billable_seconds <= 0:
        return 0
    return billable_seconds * price_per_extra_minute_minor // 60


async def get_cycle_usage_seconds(subscription: Subscription) -> int:
    return bundle_seconds_used(subscription, utcnow())


async def get_cycle_billed_minor(subscription: Subscription) -> int:
    return debit_minor(subscription, utcnow())


@dataclass(frozen=True)
class Entitlement:
    admits: bool
    reason: str
    included_seconds_remaining: int
    balance_minor: int
    blocked_i18n_key: str | None


def _spend_cap_exceeded(subscription: Subscription, billed_minor: int) -> bool:
    return subscription.spend_cap is not None and billed_minor >= subscription.spend_cap


def renewal_price(subscription: Subscription) -> int:
    plan = subscription.plan
    return plan_price(plan)


def renewal_credit_for(subscription: Subscription, price: int) -> int:
    credit = min(subscription.credit_balance, price)
    if credit < price and subscription.payment_provider in WIRE_PROVIDERS:
        return 0
    return credit


def renewal_credit_applied(subscription: Subscription) -> int:
    return renewal_credit_for(subscription, renewal_price(subscription))


async def resolve_entitlement(subscription: Subscription | None) -> Entitlement:
    return await _resolve_entitlement_at(subscription, utcnow())


async def _resolve_entitlement_at(subscription: Subscription | None, at: datetime) -> Entitlement:
    entitlement = await _resolve_entitlement_uncapped(subscription, at)
    if (
        entitlement.admits
        and subscription is not None
        and _spend_cap_exceeded(subscription, debit_minor(subscription, at))
    ):
        return Entitlement(
            False,
            "Достигнут лимит расходов за месяц",
            entitlement.included_seconds_remaining,
            subscription.credit_balance,
            blocked_i18n_key="billing_blocked_spend_cap",
        )
    return entitlement


async def _resolve_entitlement_uncapped(subscription: Subscription | None, at: datetime) -> Entitlement:
    if subscription is None:
        return Entitlement(
            False,
            "Нет активной подписки. Оформите подписку, чтобы совершать звонки",
            0,
            0,
            blocked_i18n_key="billing_blocked_no_subscription",
        )

    plan = effective_plan(subscription, at)
    balance = subscription.credit_balance
    if plan is None:
        return Entitlement(
            False,
            "Тариф недоступен. Обратитесь в поддержку",
            0,
            balance,
            blocked_i18n_key="billing_blocked_no_plan",
        )

    if subscription.status == SubscriptionStatusEnum.TRIALING:
        if plan.included_minutes <= 0 or not subscription.trial_granted:
            return Entitlement(
                False,
                "Пробный период недоступен. Оформите тариф, чтобы совершать звонки",
                0,
                balance,
                blocked_i18n_key="billing_blocked_trial_unavailable",
            )
        remaining = max(0, cycle_allowance_seconds(subscription, plan, at) - bundle_seconds_used(subscription, at))
        if remaining <= 0:
            return Entitlement(
                False,
                "Пробные минуты закончились. Оформите тариф, чтобы продолжить",
                0,
                balance,
                blocked_i18n_key="billing_blocked_trial_exhausted",
            )
        return Entitlement(True, "", remaining, balance, blocked_i18n_key=None)

    if subscription.status in (SubscriptionStatusEnum.ACTIVE, SubscriptionStatusEnum.PAST_DUE) and is_paid_through(
        subscription,
        at,
    ):
        remaining = max(0, cycle_allowance_seconds(subscription, plan, at) - bundle_seconds_used(subscription, at))
        if remaining > 0 or balance > 0:
            return Entitlement(True, "", remaining, balance, blocked_i18n_key=None)
        return Entitlement(
            False,
            "Пакет минут исчерпан. Пополните баланс, чтобы продолжить",
            0,
            balance,
            blocked_i18n_key="billing_blocked_bundle_exhausted",
        )

    if subscription.status == SubscriptionStatusEnum.CANCELLED:
        return Entitlement(
            False,
            "Подписка отменена. Возобновите подписку, чтобы продолжить",
            0,
            balance,
            blocked_i18n_key="billing_blocked_cancelled",
        )

    if subscription.access_suspended_at is not None:
        return Entitlement(
            False,
            "Доступ приостановлен за неуплату. Оплатите подписку, чтобы возобновить звонки",
            0,
            balance,
            blocked_i18n_key="billing_blocked_suspended",
        )

    if subscription.entitlement_hold_reason is EntitlementHoldReasonEnum.CHARGE_OUTCOME_UNKNOWN:
        return Entitlement(
            False,
            "Статус оплаты уточняется. Новые звонки временно приостановлены без списаний",
            0,
            balance,
            blocked_i18n_key="billing_blocked_payment_pending",
        )

    if balance > 0:
        return Entitlement(True, "", 0, balance, blocked_i18n_key=None)
    return Entitlement(
        False,
        "Оплата за период не поступила. Оплатите счёт, чтобы продолжить",
        0,
        balance,
        blocked_i18n_key="billing_blocked_unpaid",
    )


def has_paid_coverage(subscription: Subscription, now: datetime) -> bool:
    return subscription.current_period_end is not None and now < subscription.current_period_end


def is_paid_through(subscription: Subscription, at: datetime) -> bool:
    if subscription.current_period_end is None:
        return False
    grace_until = subscription.current_period_end + RENEWAL_GRACE
    if subscription.entitlement_hold_until is not None and subscription.entitlement_hold_until > grace_until:
        grace_until = subscription.entitlement_hold_until
    return at < grace_until


@dataclass(frozen=True, slots=True)
class DunningStep:
    retry_scheduled: bool
    entered_past_due: bool
    first_attempt: bool

    @property
    def owes_a_notice(self) -> bool:
        return self.retry_scheduled and (self.entered_past_due or self.first_attempt)


def advance_dunning(subscription: Subscription, provider: PaymentProviderEnum, reason: str) -> DunningStep:
    clear_entitlement_hold(subscription)
    entered_past_due = False
    if not is_paid_through(subscription, utcnow()):
        entered_past_due = transition(subscription, SubscriptionStatusEnum.PAST_DUE, reason)
    if provider in WIRE_PROVIDERS:
        return DunningStep(schedule_wire_invoice_retry(subscription), entered_past_due, False)
    scheduled = schedule_dunning_retry(subscription)
    return DunningStep(scheduled, entered_past_due, subscription.dunning_attempts == 1)


def is_renewal_due(subscription: Subscription, now: datetime) -> bool:
    if subscription.current_period_end is None:
        return False
    return subscription.current_period_end <= now + RENEWAL_DUE_LEAD


@dataclass(frozen=True)
class CallUsage:
    workspace_id: UUID
    call_id: UUID
    seconds: int


@dataclass(frozen=True)
class Settlement:
    bundle_seconds: int
    billable_seconds: int
    billed_minor: int


def _split_recorded_usage(call: Call, cycle: SubscriptionUsageCycle, plan: BillingPlan, seconds: int) -> Settlement:
    bundle_seconds = min(seconds, max(0, call.billing_included_seconds - cycle.bundle_seconds_used))
    return Settlement(
        bundle_seconds,
        seconds - bundle_seconds,
        _calculate_plan_cost(seconds - bundle_seconds, plan.price_per_extra_minute),
    )


async def price_running_total(usage: CallUsage) -> int:
    if usage.seconds <= 0:
        return 0
    async with db_context() as db:
        recorded = (
            await db.execute(
                select(Call, SubscriptionUsageCycle, BillingPlan)
                .join(Subscription, Subscription.workspace_id == Call.workspace_id)
                .join(
                    SubscriptionUsageCycle,
                    and_(
                        SubscriptionUsageCycle.subscription_id == Subscription.id,
                        SubscriptionUsageCycle.starts_at == Call.billing_cycle_start,
                    ),
                )
                .join(BillingPlan, BillingPlan.id == Call.billing_plan_id)
                .where(Call.id == usage.call_id, Call.workspace_id == usage.workspace_id)
            )
        ).one_or_none()
        if recorded is None or recorded[0].billing_included_seconds is None:
            return 0
        return _split_recorded_usage(*recorded, usage.seconds).billed_minor


SETTLEMENT_FAILED_KEY = "settlement_failed"


async def capture_call_billing(db: AsyncSession, call: Call) -> datetime:
    subscription = await lock_workspace_subscription(db, call.workspace_id)
    columns = (
        Call.billing_plan_id,
        Call.billing_cycle_start,
        Call.billing_included_seconds,
        Call.currency,
        Call.started_at,
    )
    facts = (
        await db.execute(
            select(*columns).where(
                Call.id == call.id,
                Call.workspace_id == call.workspace_id,
            )
        )
    ).one()
    if facts[0] is None:
        at = utcnow()
        entitlement = await _resolve_entitlement_at(subscription, at)
        if not entitlement.admits or subscription is None:
            raise BillingNotAllowed(entitlement.reason)
        cycle = await checkpoint_usage_cycle(db, subscription, at)
        if roll_usage_cycle(subscription, at):
            cycle = await checkpoint_usage_cycle(db, subscription, at)
        plan = effective_plan(subscription, at)
        facts = (
            await db.execute(
                update(Call)
                .where(Call.id == call.id, Call.workspace_id == call.workspace_id, Call.billing_plan_id.is_(None))
                .values(
                    billing_plan_id=plan.id,
                    billing_cycle_start=cycle.starts_at,
                    billing_included_seconds=cycle.bundle_seconds_used + entitlement.included_seconds_remaining,
                    currency=plan.currency,
                    started_at=at,
                )
                .returning(*columns),
                execution_options={"synchronize_session": False},
            )
        ).one_or_none()
        if facts is None:
            facts = (
                await db.execute(select(*columns).where(Call.id == call.id, Call.workspace_id == call.workspace_id))
            ).one()
    if any(value is None for value in facts):
        raise RuntimeError("Captured call billing is incomplete")
    call.billing_plan_id, call.billing_cycle_start, call.billing_included_seconds, call.currency, call.started_at = (
        facts
    )
    return call.started_at


async def settle_call_usage(usage: CallUsage) -> int:
    notify_low_balance = False
    async with db_context() as db:
        charge_query = select(CostEvent).where(
            CostEvent.call_id == usage.call_id,
            CostEvent.workspace_id == usage.workspace_id,
            CostEvent.category == CostCategoryEnum.CUSTOMER_CALL_CHARGE.value,
        )
        already = (await db.execute(charge_query)).scalar_one_or_none()
        if already is not None:
            return already.amount_minor
        if usage.seconds <= 0:
            return 0
        subscription = await lock_workspace_subscription(db, usage.workspace_id)
        if subscription is None or subscription.plan is None:
            logger.warning(f"settle_call_usage: workspace {usage.workspace_id} has no billable plan, charging 0")
            return 0

        already = (await db.execute(charge_query)).scalar_one_or_none()
        if already is not None:
            return already.amount_minor

        call = (
            await db.execute(select(Call).where(Call.id == usage.call_id, Call.workspace_id == usage.workspace_id))
        ).scalar_one()
        event_id = (
            await db.execute(
                pg_insert(CostEvent)
                .values(
                    workspace_id=usage.workspace_id,
                    call_id=usage.call_id,
                    category=CostCategoryEnum.CUSTOMER_CALL_CHARGE.value,
                    currency=call.currency,
                    amount_minor=0,
                    detail={},
                )
                .on_conflict_do_nothing()
                .returning(CostEvent.id)
            )
        ).scalar_one_or_none()
        if event_id is None:
            return (await db.execute(charge_query)).scalar_one().amount_minor
        charge = (await db.execute(select(CostEvent).where(CostEvent.id == event_id))).scalar_one()
        if call.billing_plan_id is None or call.billing_cycle_start is None or call.billing_included_seconds is None:
            charge.detail = {"waiver_reason": "missing_billing_terms", "seconds": usage.seconds}
            logger.warning(f"Call {usage.call_id} has no historical billing terms; charge waived")
            await db.commit()
            return 0

        await checkpoint_usage_cycle(db, subscription, utcnow())
        roll_usage_cycle(subscription, utcnow())
        cycle = (
            await db.execute(
                select(SubscriptionUsageCycle).where(
                    SubscriptionUsageCycle.subscription_id == subscription.id,
                    SubscriptionUsageCycle.starts_at == call.billing_cycle_start,
                )
            )
        ).scalar_one_or_none()
        plan = (
            await db.execute(select(BillingPlan).where(BillingPlan.id == call.billing_plan_id))
        ).scalar_one_or_none()
        if cycle is None or plan is None:
            raise RuntimeError(f"Captured billing history is missing for call {usage.call_id}")
        if plan.currency != subscription.plan.currency or call.currency != plan.currency:
            raise ValueError("Call billing currency differs from the workspace wallet")

        settlement = _split_recorded_usage(call, cycle, plan, usage.seconds)
        consume_bundle_seconds(subscription, cycle, settlement.bundle_seconds)
        actual_debit = -await apply_call_charge(
            db,
            subscription,
            settlement.billed_minor,
            cycle,
            {
                "call_id": str(usage.call_id),
                "billed_minor": settlement.billed_minor,
                "usage_cycle_start": cycle.starts_at.isoformat(),
                "plan_id": str(plan.id),
            },
        )
        notify_low_balance = settlement.billed_minor > 0 and mark_low_balance_alert(subscription)
        charge.amount_minor = actual_debit
        charge.detail = {
            "bundle_seconds": settlement.bundle_seconds,
            "billable_seconds": settlement.billable_seconds,
            "billed_minor": settlement.billed_minor,
            "applied_minor": actual_debit,
            "usage_cycle_start": cycle.starts_at.isoformat(),
            "plan_id": str(plan.id),
        }
        await db.commit()

    if notify_low_balance:
        from src.taskiq.tasks.billing import notify_low_balance_task

        await notify_low_balance_task.kiq(str(usage.workspace_id))
    return actual_debit


async def on_payment_credited(workspace_id: UUID, amount_minor: int | None) -> None:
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
    monthly_burn_minor: int
    months_remaining: float | None
    days_remaining: int | None


async def compute_balance_runway(db: AsyncSession, workspace_id: UUID) -> BalanceRunway:
    sub_result = await db.execute(select(Subscription.credit_balance).where(Subscription.workspace_id == workspace_id))
    balance = int(sub_result.scalar_one_or_none() or 0)

    burn_result = await db.execute(
        select(func.coalesce(func.sum(PhoneNumber.monthly_fee_minor), 0)).where(
            and_(
                PhoneNumber.workspace_id == workspace_id,
                PhoneNumber.source.in_([PhoneNumberSourceEnum.PROVIDER_RENTED, PhoneNumberSourceEnum.BYOC_FORWARDING]),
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


def rental_fulfilment_allowed(subscription: Subscription | None) -> bool:
    if subscription is None or subscription.status == SubscriptionStatusEnum.CANCELLED:
        return False
    return not subscription.cancel_at_period_end or has_paid_coverage(subscription, utcnow())


def rental_renewal_allowed(subscription: Subscription | None) -> bool:
    return (
        subscription is not None
        and subscription.status in (SubscriptionStatusEnum.ACTIVE, SubscriptionStatusEnum.PAST_DUE)
        and is_paid_through(subscription, utcnow())
    )


TRIAL_RENTAL_BLOCKED = "В пробном периоде аренда номеров недоступна. Перейдите на тариф"


def rental_admission(subscription: Subscription | None, new_rental: bool) -> tuple[bool, str]:
    if subscription is None:
        return False, "Нет активной подписки"
    if new_rental and subscription.status == SubscriptionStatusEnum.TRIALING:
        return False, TRIAL_RENTAL_BLOCKED
    if subscription.status == SubscriptionStatusEnum.CANCELLED:
        return False, "Подписка отменена. Возобновите подписку, чтобы арендовать номера"
    if subscription.status == SubscriptionStatusEnum.PAST_DUE:
        return False, "Оплата подписки просрочена. Погасите задолженность, чтобы арендовать номера"
    if _spend_cap_exceeded(subscription, debit_minor(subscription, utcnow())):
        return False, "Достигнут лимит расходов за месяц. Увеличьте лимит, чтобы арендовать новый номер"
    return True, ""


async def workspace_subscription(workspace_id: UUID) -> Subscription | None:
    async with db_context() as db:
        result = await db.execute(select(Subscription).where(Subscription.workspace_id == workspace_id))
        return result.scalar_one_or_none()


async def can_workspace_make_calls(db: AsyncSession, workspace_id: UUID) -> tuple[bool, str]:
    result = await db.execute(
        select(Subscription)
        .options(joinedload(Subscription.plan), joinedload(Subscription.previous_plan))
        .where(Subscription.workspace_id == workspace_id)
    )
    subscription = result.unique().scalar_one_or_none()

    if not subscription:
        logger.info(f"can_workspace_make_calls: no subscription for workspace {workspace_id}")

    entitlement = await resolve_entitlement(subscription)
    return entitlement.admits, entitlement.reason
