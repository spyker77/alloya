"""Manually record a wire-transfer payment and activate the subscription.

Use this CLI after an operator has issued an invoice in T-Bank Бизнес and
confirmed that the payment has landed on the bank statement. It reuses the
exact same activation path as the card rail (``_activate_or_create_subscription``)
so reactivations preserve ``billing_anchor_day`` and concurrent writes are
serialised by ``SELECT FOR UPDATE``.

Typical usage:

    docker compose exec backend python -m scripts.activate_wire_payment \\
        --workspace-id daae0034-858c-425c-8751-21a08e7d532b \\
        --plan-slug oasis \\
        --interval yearly \\
        --reference-number TB-2026-000123

By default the amount is read from the plan row for the chosen interval,
which is what 99% of invoices will use. Pass ``--amount-kopecks`` only if
a custom discount or prorated amount was invoiced.
"""

import argparse
import asyncio
import logging
import sys
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.enums.billing import (
    BillingIntervalEnum,
    LegalEntityProfileStatusEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
)
from src.infrastructure.db import db_context
from src.models.billing import BillingPlan, LegalEntityProfile, Payment
from src.models.workspace import Workspace
from src.services.payment import PaymentService
from src.utils.time_utils import utcnow

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("activate_wire_payment")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workspace-id", required=True, type=UUID, help="Target workspace UUID")
    parser.add_argument("--plan-slug", required=True, help="Billing plan slug (e.g. sprout, tree, oasis)")
    parser.add_argument(
        "--interval",
        required=True,
        choices=[i.value for i in BillingIntervalEnum],
        help="Billing interval",
    )
    parser.add_argument(
        "--reference-number",
        required=True,
        help="T-Bank invoice/payment reference number — stored in payments.provider_transaction_id",
    )
    parser.add_argument(
        "--amount-kopecks",
        type=int,
        default=None,
        help="Override amount in kopecks. Defaults to the plan's interval price.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would happen without writing anything",
    )
    return parser.parse_args()


async def _run(args: argparse.Namespace) -> int:
    interval = BillingIntervalEnum(args.interval)

    async with db_context() as db:
        # Load workspace, plan, and optional profile in one round trip each.
        workspace = (await db.execute(select(Workspace).where(Workspace.id == args.workspace_id))).scalar_one_or_none()
        if workspace is None:
            logger.error(f"Workspace {args.workspace_id} not found")
            return 2

        plan = (await db.execute(select(BillingPlan).where(BillingPlan.slug == args.plan_slug))).scalar_one_or_none()
        if plan is None:
            logger.error(f"Plan slug '{args.plan_slug}' not found")
            return 2

        if not plan.is_active:
            logger.error(f"Plan '{plan.slug}' is not active")
            return 2

        default_price = plan.yearly_price if interval == BillingIntervalEnum.YEARLY else plan.monthly_price
        amount = args.amount_minor if args.amount_minor is not None else default_price
        if amount <= 0:
            logger.error(f"Amount must be positive (got {amount})")
            return 2

        profile = (
            await db.execute(select(LegalEntityProfile).where(LegalEntityProfile.workspace_id == args.workspace_id))
        ).scalar_one_or_none()

        logger.info(
            "About to activate: workspace=%s plan=%s interval=%s amount=%d %s ref=%s profile=%s",
            workspace.id,
            plan.slug,
            interval.value,
            amount,
            plan.currency.value,
            args.reference_number,
            profile.id if profile else "none",
        )

        if args.dry_run:
            logger.info("--dry-run set, no changes written")
            return 0

        # Create a pre-succeeded Payment row. The (payment_provider,
        # provider_transaction_id) unique index on ``payments`` enforces
        # idempotency if the operator runs the CLI twice with the same ref.
        payment = Payment(
            workspace_id=workspace.id,
            plan_id=plan.id,
            billing_interval=interval,
            amount=amount,
            currency=plan.currency,
            status=PaymentStatusEnum.SUCCEEDED,
            description=f"Wire transfer: {plan.name} ({interval.value})",
            payment_provider=PaymentProviderEnum.BANK_TRANSFER,
            provider_transaction_id=args.reference_number,
            paid_at=utcnow(),
        )
        db.add(payment)
        try:
            await db.flush()
        except IntegrityError as e:
            await db.rollback()
            if "ix_payments_provider_txn_unique" in str(e.orig):
                logger.error(
                    "Reference number '%s' has already been used for a BANK_TRANSFER payment. "
                    "This run is a no-op — the earlier activation already succeeded.",
                    args.reference_number,
                )
                return 3
            raise

        # Reuse the exact activation path used by webhook handlers —
        # this preserves ``billing_anchor_day`` across reactivations and
        # takes the same ``SELECT FOR UPDATE`` lock to serialise concurrent
        # writes.
        payment_service = PaymentService(db)
        subscription = await payment_service._activate_or_create_subscription(
            workspace_id=workspace.id,
            plan_id=plan.id,
            payment_provider=PaymentProviderEnum.BANK_TRANSFER,
            billing_interval=interval,
        )
        payment.subscription_id = subscription.id

        if profile is not None:
            profile.status = LegalEntityProfileStatusEnum.PAID

        await db.commit()

        logger.info(
            "Activated subscription %s for workspace %s (period %s → %s)",
            subscription.id,
            workspace.id,
            subscription.current_period_start.isoformat(),
            subscription.current_period_end.isoformat(),
        )
        return 0


def main() -> None:
    args = _parse_args()
    sys.exit(asyncio.run(_run(args)))


if __name__ == "__main__":
    main()
