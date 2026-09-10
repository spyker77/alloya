import logging
from uuid import UUID

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from src.enums.common import CurrencyEnum
from src.infrastructure.db import get_db
from src.infrastructure.payments.base import CARD_PROVIDERS, poll_wire_payment
from src.infrastructure.payments.factory import create_card_provider, create_wire_provider
from src.integrations.crypto import IntegrationCrypto, get_default_crypto
from src.models.billing import BillingPlan, Payment, Subscription
from src.models.workspace import Workspace
from src.services.payment_errors import PaymentStatusUnavailable
from src.services.payment_plan_change import PlanChangeMixin
from src.services.payment_purchase import PurchaseMixin
from src.services.payment_recovery import payment_recovery
from src.services.payment_settlement import SettlementMixin
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


class PaymentService(PurchaseMixin, PlanChangeMixin, SettlementMixin):
    def __init__(self, db: AsyncSession, crypto: IntegrationCrypto | None = None):
        self.db = db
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
            select(Subscription)
            .options(joinedload(Subscription.plan), joinedload(Subscription.previous_plan))
            .where(Subscription.workspace_id == workspace_id)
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

    async def get_payment(self, workspace_id: UUID, payment_id: UUID) -> Payment | None:
        return (
            await self.db.execute(
                select(Payment)
                .where(Payment.id == payment_id, Payment.workspace_id == workspace_id)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()

    async def check_payment_status(self, workspace_id: UUID, payment_id: UUID) -> Payment | None:
        payment = await self.get_payment(workspace_id, payment_id)
        if payment is None or not payment_recovery(payment, utcnow()).can_check_status:
            return payment
        provider_kind = payment.payment_provider
        transaction_id = payment.provider_transaction_id or ""
        provider_data = dict(payment.provider_data or {})
        await self.db.commit()
        try:
            if provider_kind in CARD_PROVIDERS:
                event = await create_card_provider(provider_kind).get_status(str(payment_id))
            else:
                event = await poll_wire_payment(create_wire_provider(provider_kind), transaction_id, provider_data)
        except Exception as exc:
            logger.warning("Payment status lookup failed for %s", payment_id, exc_info=True)
            raise PaymentStatusUnavailable() from exc
        if event is not None:
            if provider_kind in CARD_PROVIDERS:
                order_id = event.metadata.get("payment_id") or event.metadata.get("tracking_id")
                if order_id != str(payment_id):
                    raise PaymentStatusUnavailable()
            resolved = await self._find_payment_by_event(event, provider_kind)
            if resolved is None or resolved.id != payment_id:
                await self.db.rollback()
                raise PaymentStatusUnavailable()
            await self.process_payment_webhook(event, provider_kind, skip_cross_check=True)
            await self.db.commit()
        return await self.get_payment(workspace_id, payment_id)


async def get_payment_service(db: AsyncSession = Depends(get_db)) -> PaymentService:
    return PaymentService(db)
