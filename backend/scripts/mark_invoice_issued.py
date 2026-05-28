# Mark a wire-transfer invoice as issued; activation happens in activate_wire_payment.py.
# Usage: docker compose exec backend python -m scripts.mark_invoice_issued --workspace-id <uuid> --invoice-number <ref>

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
    parser = argparse.ArgumentParser(
        description="Mark a wire-transfer invoice as issued; activation happens in activate_wire_payment.py."
    )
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
                f"No legal entity profile for workspace {args.workspace_id} — customer must fill in their реквизиты first.",
            )
            return 2

        if profile.status == LegalEntityProfileStatusEnum.INVOICED and profile.invoice_number == args.invoice_number:
            logger.info(
                f"Profile for workspace {args.workspace_id} is already marked invoiced with this reference ({args.invoice_number}) — no-op.",
            )
            return 0

        if (
            profile.status == LegalEntityProfileStatusEnum.INVOICED
            and profile.invoice_number
            and profile.invoice_number != args.invoice_number
            and not args.force
        ):
            logger.error(
                f"Profile for workspace {args.workspace_id} already has invoice_number={profile.invoice_number}. Pass --force to overwrite with {args.invoice_number}.",
            )
            return 3

        if profile.status == LegalEntityProfileStatusEnum.PAID:
            logger.error(
                f"Profile for workspace {args.workspace_id} is already PAID — marking it as invoiced again would regress the state machine.",
            )
            return 3

        logger.info(
            f"About to mark invoice issued: workspace={args.workspace_id} status={profile.status.value} → invoiced invoice_number={args.invoice_number}",
        )

        if args.dry_run:
            logger.info("--dry-run set, no changes written")
            return 0

        profile.status = LegalEntityProfileStatusEnum.INVOICED
        profile.invoice_number = args.invoice_number
        profile.invoiced_at = utcnow()

        workspace = (await db.execute(select(Workspace).where(Workspace.id == args.workspace_id))).scalar_one_or_none()
        workspace_name = workspace.name if workspace else str(args.workspace_id)
        contact_email = profile.contact_email
        entity_name = profile.entity_name

        await db.commit()

        logger.info(
            f"Marked invoice issued for workspace {args.workspace_id} (invoice_number={args.invoice_number})",
        )

    # Notify out-of-band — don't roll back the committed state on SMTP failure.
    try:
        sent = await send_invoice_issued_email(
            to_email=contact_email,
            workspace_name=workspace_name,
            entity_name=entity_name,
            invoice_number=args.invoice_number,
        )
        if sent:
            logger.info(
                f"Invoice-issued notification sent to {contact_email} for workspace {args.workspace_id}",
            )
        else:
            logger.warning(
                f"Invoice-issued notification could not be sent to {contact_email} for workspace {args.workspace_id}",
            )
    except Exception:
        logger.exception(
            f"Failed to send invoice-issued notification to {contact_email} for workspace {args.workspace_id}",
        )

    return 0


def main() -> None:
    args = _parse_args()
    sys.exit(asyncio.run(_run(args)))


if __name__ == "__main__":
    main()
