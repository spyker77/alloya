import logging

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.billing import BalanceReasonEnum
from src.models.balance_entry import BalanceEntry
from src.models.billing import Subscription
from src.models.usage_cycle import SubscriptionUsageCycle
from src.services.call_billing import checkpoint_usage_cycle
from src.services.financial_lock import lock_workspace_subscription
from src.services.usage_cycle import roll_usage_cycle
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

CAPPED_SPEND_REASONS = {
    BalanceReasonEnum.CALL_CHARGE,
    BalanceReasonEnum.PHONE_RENTAL,
    BalanceReasonEnum.PHONE_RENTAL_REFUND,
}
SHORTFALL_RECOVERING_REASONS = {
    BalanceReasonEnum.PLAN_CHANGE_CREDIT,
    BalanceReasonEnum.PLAN_CHANGE_REFUND,
    BalanceReasonEnum.RENEWAL_CHARGE_REFUND,
    BalanceReasonEnum.PHONE_RENTAL_REFUND,
}


async def apply_balance_delta(
    db: AsyncSession,
    subscription: Subscription,
    delta_minor: int,
    reason: BalanceReasonEnum,
    detail: dict | None = None,
) -> int:
    return await _apply_balance_delta(db, subscription, delta_minor, reason, detail, None)


async def apply_call_charge(
    db: AsyncSession,
    subscription: Subscription,
    amount_minor: int,
    cycle: SubscriptionUsageCycle,
    detail: dict,
) -> int:
    return await apply_cycle_balance_delta(
        db,
        subscription,
        -amount_minor,
        BalanceReasonEnum.CALL_CHARGE,
        cycle,
        detail,
    )


async def apply_cycle_balance_delta(
    db: AsyncSession,
    subscription: Subscription,
    delta_minor: int,
    reason: BalanceReasonEnum,
    cycle: SubscriptionUsageCycle,
    detail: dict,
) -> int:
    if cycle.subscription_id != subscription.id:
        raise ValueError("balance_cycle_subscription_mismatch")
    return await _apply_balance_delta(db, subscription, delta_minor, reason, detail, cycle)


async def _apply_balance_delta(
    db: AsyncSession,
    subscription: Subscription,
    delta_minor: int,
    reason: BalanceReasonEnum,
    detail: dict | None,
    cycle: SubscriptionUsageCycle | None,
) -> int:
    if delta_minor == 0:
        return 0

    subscription = await lock_workspace_subscription(db, subscription.workspace_id)
    if subscription is None:
        raise RuntimeError("Cannot change a wallet without a subscription")
    current_cycle = await checkpoint_usage_cycle(db, subscription, utcnow())
    if roll_usage_cycle(subscription, utcnow()):
        current_cycle = await checkpoint_usage_cycle(db, subscription, utcnow())
    spending_cycle = cycle if cycle is not None else current_cycle
    balance = subscription.credit_balance

    applied = delta_minor
    shortfall = 0
    if delta_minor < 0:
        applied = -min(balance, -delta_minor)
        shortfall = -delta_minor + applied
    elif reason in SHORTFALL_RECOVERING_REASONS:
        shortfall = -min(delta_minor, await outstanding_shortfall(db, subscription.id))
        applied = delta_minor + shortfall

    subscription.credit_balance = balance + applied
    if reason in CAPPED_SPEND_REASONS:
        detail = {**(detail or {}), "usage_cycle_start": spending_cycle.starts_at.isoformat()}
        spending_cycle.debit_minor -= applied if delta_minor < 0 else delta_minor
        if spending_cycle.starts_at == subscription.usage_cycle_start:
            subscription.cycle_debit_minor = spending_cycle.debit_minor
    db.add(
        BalanceEntry(
            workspace_id=subscription.workspace_id,
            subscription_id=subscription.id,
            delta_minor=applied,
            balance_after=subscription.credit_balance,
            reason=reason,
            currency=subscription.plan.currency,
            shortfall_minor=shortfall,
            detail=detail,
        )
    )
    if shortfall > 0:
        logger.warning(
            f"Wallet short by {shortfall} on {reason.value} for workspace {subscription.workspace_id}",
        )
    elif shortfall < 0:
        logger.info(
            f"{reason.value} paid down {-shortfall} of shortfall for workspace {subscription.workspace_id}",
        )
    return applied


async def outstanding_shortfall(db: AsyncSession, subscription_id) -> int:
    await db.flush()
    total = await db.execute(
        select(func.coalesce(func.sum(BalanceEntry.shortfall_minor), 0)).where(
            BalanceEntry.subscription_id == subscription_id
        )
    )
    return int(total.scalar_one())


async def ledger_balance(db: AsyncSession, subscription_id) -> int:
    total = await db.execute(
        select(func.coalesce(func.sum(BalanceEntry.delta_minor), 0)).where(
            BalanceEntry.subscription_id == subscription_id
        )
    )
    return int(total.scalar_one())
