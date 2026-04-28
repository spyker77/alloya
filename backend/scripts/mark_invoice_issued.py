"""Mark a wire-transfer invoice as issued and transition the profile.

Run this after the operator has generated the invoice in T-Bank Бизнес and
emailed it to the customer, but *before* the wire transfer has actually
landed. It moves the profile from ``invoice_requested`` (or ``draft``, if
the operator bypassed the in-app request) to ``invoiced``, and records
the invoice number so the customer can reference it in their bank UI.

The actual subscription activation happens separately, in
``activate_wire_payment.py``, once the payment arrives on the bank statement.

Typical usage:

    docker compose exec backend python -m scripts.mark_invoice_issued \\
        --workspace-id daae0034-858c-425c-8751-21a08e7d532b \\
        --invoice-number TB-2026-000123

Idempotent: running twice with the same invoice number is a no-op. Running
with a different invoice number on an already-invoiced profile refuses to
overwrite unless ``--force`` is passed.
"""

import argparse
import asyncio
import logging
import sys
from uuid import UUID

from sqlalchemy import select

from src.enums.billing import LegalEntityProfileStatusEnum
from src.infrastructure.db import db_context
from src.models.billing import LegalEntityProfile
from src.models.workspace import Workspace
from src.services.email import send_invoice_issued_email
from src.utils.time_utils import utcnow

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("mark_invoice_issued")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workspace-id", required=True, type=UUID, help="Target workspace UUID")
    parser.add_argument(
        "--invoice-number",
        required=True,
        help="T-Bank invoice reference number (e.g. TB-2026-000123)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite an existing invoice_number on an already-invoiced profile",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would happen without writing anything",
    )
    return parser.parse_args()


async def _run(args: argparse.Namespace) -> int:
    async with db_context() as db:
        profile = (
            await db.execute(select(LegalEntityProfile).where(LegalEntityProfile.workspace_id == args.workspace_id))
        ).scalar_one_or_none()

        if profile is None:
            logger.error(
                "No legal entity profile for workspace %s — customer must fill in their реквизиты first.",
                args.workspace_id,
            )
            return 2

        # Idempotency: same invoice number on the same profile is a no-op.
        if profile.status == LegalEntityProfileStatusEnum.INVOICED and profile.invoice_number == args.invoice_number:
            logger.info(
                "Profile for workspace %s is already marked invoiced with this reference (%s) — no-op.",
                args.workspace_id,
                args.invoice_number,
            )
            return 0

        # Prevent silently clobbering a different invoice number.
        if (
            profile.status == LegalEntityProfileStatusEnum.INVOICED
            and profile.invoice_number
            and profile.invoice_number != args.invoice_number
            and not args.force
        ):
            logger.error(
                "Profile for workspace %s already has invoice_number=%s. Pass --force to overwrite with %s.",
                args.workspace_id,
                profile.invoice_number,
                args.invoice_number,
            )
            return 3

        # Don't regress past ``invoiced``.
        if profile.status == LegalEntityProfileStatusEnum.PAID:
            logger.error(
                "Profile for workspace %s is already PAID — marking it as invoiced again would regress the state machine.",
                args.workspace_id,
            )
            return 3

        logger.info(
            "About to mark invoice issued: workspace=%s status=%s → invoiced invoice_number=%s",
            args.workspace_id,
            profile.status.value,
            args.invoice_number,
        )

        if args.dry_run:
            logger.info("--dry-run set, no changes written")
            return 0

        profile.status = LegalEntityProfileStatusEnum.INVOICED
        profile.invoice_number = args.invoice_number
        profile.invoiced_at = utcnow()

        # Resolve workspace name for the customer-facing email before commit
        # so a missing workspace fails fast (shouldn't happen — FK guarantees it).
        workspace = (await db.execute(select(Workspace).where(Workspace.id == args.workspace_id))).scalar_one_or_none()
        workspace_name = workspace.name if workspace else str(args.workspace_id)
        contact_email = profile.contact_email
        entity_name = profile.entity_name

        await db.commit()

        logger.info(
            "Marked invoice issued for workspace %s (invoice_number=%s)",
            args.workspace_id,
            args.invoice_number,
        )

    # Notify the customer out-of-band (fire-and-forget — don't let a flaky
    # SMTP server roll back the state transition we already committed).
    try:
        sent = await send_invoice_issued_email(
            to_email=contact_email,
            workspace_name=workspace_name,
            entity_name=entity_name,
            invoice_number=args.invoice_number,
        )
        if sent:
            logger.info(
                "Invoice-issued notification sent to %s for workspace %s",
                contact_email,
                args.workspace_id,
            )
        else:
            logger.warning(
                "Invoice-issued notification could not be sent to %s for workspace %s",
                contact_email,
                args.workspace_id,
            )
    except Exception:
        logger.exception(
            "Failed to send invoice-issued notification to %s for workspace %s",
            contact_email,
            args.workspace_id,
        )

    return 0


def main() -> None:
    args = _parse_args()
    sys.exit(asyncio.run(_run(args)))


if __name__ == "__main__":
    main()
