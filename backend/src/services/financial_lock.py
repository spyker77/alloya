from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.infrastructure.db import lock_and_refresh, lock_rows
from src.models.billing import Payment, Subscription
from src.models.financial_archive import FinancialArchive
from src.models.workspace import Workspace


async def lock_workspace_subscription(db: AsyncSession, workspace_id: UUID) -> Subscription | None:
    await db.flush()
    await lock_rows(db, select(Workspace.id).where(Workspace.id == workspace_id))
    return (
        await lock_and_refresh(
            db,
            select(Subscription)
            .options(selectinload(Subscription.plan), selectinload(Subscription.previous_plan))
            .where(Subscription.workspace_id == workspace_id),
        )
    ).scalar_one_or_none()


async def lock_payment(db: AsyncSession, payment_id: UUID) -> Payment | None:
    await db.flush()
    workspace_id = (await db.execute(select(Payment.workspace_id).where(Payment.id == payment_id))).scalar_one_or_none()
    if workspace_id is None:
        return None
    workspace = (await lock_rows(db, select(Workspace.id).where(Workspace.id == workspace_id))).scalar_one_or_none()
    if workspace is None:
        await lock_rows(db, select(FinancialArchive.id).where(FinancialArchive.workspace_id == workspace_id))
    return (await lock_and_refresh(db, select(Payment).where(Payment.id == payment_id))).scalar_one_or_none()
