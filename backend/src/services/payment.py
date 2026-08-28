import logging
from uuid import UUID

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from src.enums.common import CurrencyEnum
from src.infrastructure.db import get_db
from src.integrations.crypto import IntegrationCrypto, get_default_crypto
from src.models.billing import BillingPlan, Payment, Subscription
from src.models.workspace import Workspace
from src.services.payment_plan_change import PlanChangeMixin
from src.services.payment_purchase import PurchaseMixin
from src.services.payment_settlement import SettlementMixin

logger = logging.getLogger(__name__)


class PaymentService(PurchaseMixin, PlanChangeMixin, SettlementMixin):
    def __init__(self, db: AsyncSession, crypto: IntegrationCrypto | None = None):
        self.db = db
        # Tests inject alternate crypto for key-rotation drills.
        self.crypto = crypto if crypto is not None else get_default_crypto()

    async def list_active_plans(self) -> list[BillingPlan]:
        result = await self.db.execute(
            select(BillingPlan).where(BillingPlan.is_active).order_by(BillingPlan.sort_order)
        )
        return list(result.scalars().all())

    async def get_plan_by_id(self, plan_id: UUID) -> BillingPlan | None:
        result = await self.db.execute(select(BillingPlan).where(BillingPlan.id == plan_id))
        return result.scalar_one_or_none()

    async def get_subscription(self, workspace_id: UUID) -> Subscription | None:
        result = await self.db.execute(
            select(Subscription).options(joinedload(Subscription.plan)).where(Subscription.workspace_id == workspace_id)
        )
        return result.scalar_one_or_none()

    async def get_workspace_currency(self, workspace_id: UUID) -> CurrencyEnum:
        result = await self.db.execute(select(Workspace.billing_currency).where(Workspace.id == workspace_id))
        currency = result.scalar_one_or_none()
        if currency is None:
            raise ValueError(f"Workspace {workspace_id} has no billing currency set")
        return currency

    async def list_payments(self, workspace_id: UUID, limit: int = 50) -> list[Payment]:
        result = await self.db.execute(
            select(Payment).where(Payment.workspace_id == workspace_id).order_by(Payment.created_at.desc()).limit(limit)
        )
        return list(result.scalars().all())


async def get_payment_service(db: AsyncSession = Depends(get_db)) -> PaymentService:
    return PaymentService(db)
