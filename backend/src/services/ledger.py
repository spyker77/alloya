import logging

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.billing import BalanceReasonEnum
from src.models.balance_entry import BalanceEntry
from src.models.billing import Subscription

logger = logging.getLogger(__name__)

CAPPED_SPEND_REASONS = {
    BalanceReasonEnum.CALL_CHARGE,
    BalanceReasonEnum.PHONE_RENTAL,
    BalanceReasonEnum.PHONE_RENTAL_REFUND,
}


async def apply_balance_delta(
    db: AsyncSession,
    subscription: Subscription,
    delta_minor: int,
    reason: BalanceReasonEnum,
    detail: dict | None = None,
) -> int:
    if delta_minor == 0:
        return 0

    await db.flush()
    balance, period_debit = (
        await db.execute(
            select(Subscription.credit_balance, Subscription.period_debit_minor)
            .where(Subscription.id == subscription.id)
            .with_for_update()
        )
    ).one()

    applied = delta_minor
    shortfall = 0
    if delta_minor < 0:
        applied = -min(balance, -delta_minor)
        shortfall = -delta_minor + applied

    subscription.credit_balance = balance + applied
    if reason in CAPPED_SPEND_REASONS:
        subscription.period_debit_minor = period_debit - applied
    db.add(
        BalanceEntry(
            workspace_id=subscription.workspace_id,
            subscription_id=subscription.id,
            delta_minor=applied,
            balance_after=subscription.credit_balance,
            reason=reason,
            shortfall_minor=shortfall,
            detail=detail,
        )
    )
    if shortfall:
        logger.warning(
            f"Wallet short by {shortfall} on {reason.value} for workspace {subscription.workspace_id}",
        )
    return applied


async def ledger_balance(db: AsyncSession, subscription_id) -> int:
    total = await db.execute(
        select(func.coalesce(func.sum(BalanceEntry.delta_minor), 0)).where(
            BalanceEntry.subscription_id == subscription_id
        )
    )
    return int(total.scalar_one())
