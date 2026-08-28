import logging
from datetime import datetime
from uuid import UUID

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.billing import BillingIntervalEnum, InvoiceStatusEnum
from src.infrastructure.db import get_db
from src.infrastructure.tenancy import CROSS_WORKSPACE
from src.models.billing import BillingPlan, Invoice, Subscription
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

MAX_NUMBER_RETRIES = 5


class InvoiceService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def _generate_invoice_number(self) -> str:
        # INV-YYYYMM-NNNN. MAX-based sequencing is gap-tolerant (unlike COUNT).
        now = utcnow()
        prefix = f"INV-{now.year}{now.month:02d}-"

        result = await self.db.execute(
            select(Invoice.number)
            .where(Invoice.number.like(f"{prefix}%"))
            .order_by(Invoice.number.desc())
            .limit(1)
            .execution_options(**{CROSS_WORKSPACE: True})
        )
        last_number = result.scalar_one_or_none()

        seq = int(last_number.split("-")[-1]) + 1 if last_number else 1

        return f"{prefix}{seq:04d}"

    async def _create_invoice_with_retry(
        self,
        period_start: datetime,
        period_end: datetime,
        line_items: list[dict],
        subtotal: int,
        credit_applied: int,
        total: int,
        currency: str,
        status: InvoiceStatusEnum,
        issued_at: datetime,
        workspace_id: UUID,
        subscription_id: UUID,
        payment_id: UUID | None = None,
    ) -> Invoice:
        # On concurrent number collision, retries in a SAVEPOINT so the outer txn is unaffected.
        for attempt in range(MAX_NUMBER_RETRIES):
            number = await self._generate_invoice_number()
            invoice = Invoice(
                number=number,
                period_start=period_start,
                period_end=period_end,
                line_items=line_items,
                subtotal=subtotal,
                credit_applied=credit_applied,
                total=total,
                currency=currency,
                status=status,
                issued_at=issued_at,
                workspace_id=workspace_id,
                subscription_id=subscription_id,
                payment_id=payment_id,
            )
            try:
                async with self.db.begin_nested():
                    self.db.add(invoice)
                    await self.db.flush()
                return invoice
            except IntegrityError as e:
                # Only retry on number-uniqueness violations.
                exc_str = str(e)
                if "invoices_number_key" not in exc_str and "uq_invoices_number" not in exc_str:
                    raise
                logger.warning(
                    f"Invoice number {number} collision, retry {attempt + 1}/{MAX_NUMBER_RETRIES}",
                )
        raise RuntimeError("Failed to generate unique invoice number after retries")

    async def create_period_invoice(
        self,
        subscription: Subscription,
        plan: BillingPlan,
        period_start: datetime,
        period_end: datetime,
        payment_id: UUID | None,
        credit_balance: int,
        billing_interval: BillingIntervalEnum | None = None,
    ) -> Invoice:
        # Base plan charge only — overages were paid pay-as-you-go from prepaid balance.
        interval = billing_interval or subscription.billing_interval
        plan_price = plan.yearly_price if interval == BillingIntervalEnum.YEARLY else plan.monthly_price
        subtotal = plan_price
        credit_applied = min(credit_balance, subtotal)
        total = max(subtotal - credit_applied, 0)

        line_items: list[dict] = [
            {
                "type": "subscription",
                "description": f"{plan.name} — {interval.value}",
                "amount": plan_price,
                "quantity": 1,
            },
        ]
        if credit_applied > 0:
            line_items.append(
                {
                    "type": "credit",
                    "description": "Credit applied from balance",
                    "amount": -credit_applied,
                    "quantity": 1,
                },
            )

        return await self._create_invoice_with_retry(
            period_start=period_start,
            period_end=period_end,
            line_items=line_items,
            subtotal=subtotal,
            credit_applied=credit_applied,
            total=total,
            currency=plan.currency,
            status=InvoiceStatusEnum.FINALIZED,
            issued_at=utcnow(),
            workspace_id=subscription.workspace_id,
            subscription_id=subscription.id,
            payment_id=payment_id,
        )

    async def create_plan_change_invoice(
        self,
        workspace_id: UUID,
        subscription: Subscription,
        old_plan: BillingPlan,
        new_plan: BillingPlan,
        credit_for_remaining: int,
        new_plan_prorated_cost: int,
        period_start: datetime,
        period_end: datetime,
        payment_id: UUID | None,
        balance_applied: int = 0,
    ) -> Invoice:
        credit_applied = credit_for_remaining + balance_applied
        total = max(new_plan_prorated_cost - credit_applied, 0)

        line_items = [
            {
                "type": "credit",
                "description": f"Unused time on {old_plan.name}",
                "amount": -credit_for_remaining,
                "quantity": 1,
            },
            {
                "type": "plan_change",
                "description": f"Prorated {new_plan.name} for remaining period",
                "amount": new_plan_prorated_cost,
                "quantity": 1,
            },
        ]
        if balance_applied > 0:
            line_items.append(
                {
                    "type": "credit",
                    "description": "Credit applied from balance",
                    "amount": -balance_applied,
                    "quantity": 1,
                },
            )

        return await self._create_invoice_with_retry(
            period_start=period_start,
            period_end=period_end,
            line_items=line_items,
            subtotal=new_plan_prorated_cost,
            credit_applied=credit_applied,
            total=total,
            currency=new_plan.currency,
            status=InvoiceStatusEnum.FINALIZED,
            issued_at=utcnow(),
            workspace_id=workspace_id,
            subscription_id=subscription.id,
            payment_id=payment_id,
        )

    async def list_invoices(self, workspace_id: UUID, limit: int, offset: int) -> list[Invoice]:
        result = await self.db.execute(
            select(Invoice)
            .where(Invoice.workspace_id == workspace_id)
            .order_by(Invoice.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
        return list(result.scalars().all())

    async def get_invoice_by_id(self, invoice_id: UUID, workspace_id: UUID) -> Invoice | None:
        result = await self.db.execute(
            select(Invoice).where(
                Invoice.id == invoice_id,
                Invoice.workspace_id == workspace_id,
            )
        )
        return result.scalar_one_or_none()


async def get_invoice_service(db: AsyncSession = Depends(get_db)) -> InvoiceService:
    return InvoiceService(db)
