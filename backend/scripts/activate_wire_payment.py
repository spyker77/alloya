# Record a wire-transfer payment and activate the subscription.
# Usage: docker compose exec backend python -m scripts.activate_wire_payment --workspace-id <uuid> --plan-slug <slug> --interval <monthly|yearly> --reference-number <ref>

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
    parser = argparse.ArgumentParser(
        description="Record a wire-transfer payment and activate the workspace's subscription."
    )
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
        amount = args.amount_kopecks if args.amount_kopecks is not None else default_price
        if amount <= 0:
            logger.error(f"Amount must be positive (got {amount})")
            return 2

        profile = (
            await db.execute(select(LegalEntityProfile).where(LegalEntityProfile.workspace_id == args.workspace_id))
        ).scalar_one_or_none()

        logger.info(
            f"About to activate: workspace={workspace.id} plan={plan.slug} interval={interval.value} amount={amount} {plan.currency.value} ref={args.reference_number} profile={profile.id if profile else 'none'}",
        )

        if args.dry_run:
            logger.info("--dry-run set, no changes written")
            return 0

        # Unique (payment_provider, provider_transaction_id) index makes reruns idempotent.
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
                    f"Reference number '{args.reference_number}' has already been used for a BANK_TRANSFER payment. This run is a no-op — the earlier activation already succeeded.",
                )
                return 3
            raise

        # Reuse the webhook activation path (preserves billing_anchor_day, takes SELECT FOR UPDATE).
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
            f"Activated subscription {subscription.id} for workspace {workspace.id} (period {subscription.current_period_start.isoformat()} → {subscription.current_period_end.isoformat()})",
        )
        return 0


def main() -> None:
    args = _parse_args()
    sys.exit(asyncio.run(_run(args)))


if __name__ == "__main__":
    main()
