import logging
from datetime import UTC, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import delete, exists, func, or_, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.billing import PaymentStatusEnum, SubscriptionStatusEnum
from src.enums.common import CountryCodeEnum, WorkspaceRoleEnum
from src.enums.partner import PartnerStatementStatusEnum
from src.infrastructure.db import lock_and_refresh, lock_rows_skipping_locked
from src.models.balance_entry import BalanceEntry
from src.models.billing import Invoice, LegalEntityProfile, Payment, PaymentReceipt, PaymentRefund, Subscription
from src.models.financial_archive import FinancialArchive
from src.models.partner import PartnerCommissionAllocation, PartnerStatement
from src.models.usage_cycle import SubscriptionUsageCycle
from src.models.user import User
from src.models.workspace import Workspace
from src.models.workspace_membership import WorkspaceMembership
from src.services.call_billing import checkpoint_usage_cycle
from src.services.payment_metadata import FINANCIAL_REVIEW_ERRORS, retain_financial_metadata
from src.services.payment_receipts import received_amount_expression

logger = logging.getLogger(__name__)

FINANCIAL_RETENTION_YEARS = 5
ARCHIVE_PURGE_BATCH_SIZE = 100
REPORTING_TIMEZONES = {
    CountryCodeEnum.RU: "Europe/Moscow",
    CountryCodeEnum.BY: "Europe/Minsk",
    CountryCodeEnum.KZ: "Asia/Almaty",
}


class FinancialObligationsUnresolved(Exception):
    pass


def financial_retention_deadline(moment: datetime, country: CountryCodeEnum) -> datetime:
    zone = ZoneInfo(REPORTING_TIMEZONES[country])
    year = moment.astimezone(zone).year + FINANCIAL_RETENTION_YEARS + 1
    return datetime(year, 1, 1, tzinfo=zone).astimezone(UTC)


def related_statement_ids(workspace_id: UUID):
    return select(PartnerStatement.id).where(
        or_(
            PartnerStatement.partner_workspace_id == workspace_id,
            exists().where(
                PartnerCommissionAllocation.statement_id == PartnerStatement.id,
                PartnerCommissionAllocation.customer_workspace_id == workspace_id,
            ),
        )
    )


async def latest_financial_activity(db: AsyncSession, workspace_id: UUID) -> datetime | None:
    dates = union_all(
        select(Payment.updated_at.label("at")).where(Payment.workspace_id == workspace_id),
        select(PaymentRefund.created_at.label("at")).join(Payment).where(Payment.workspace_id == workspace_id),
        select(
            func.greatest(PaymentReceipt.created_at, PaymentReceipt.updated_at, PaymentReceipt.resolved_at).label("at")
        )
        .join(Payment)
        .where(Payment.workspace_id == workspace_id),
        select(Invoice.updated_at.label("at")).where(Invoice.workspace_id == workspace_id),
        select(BalanceEntry.created_at.label("at")).where(BalanceEntry.workspace_id == workspace_id),
        select(PartnerStatement.updated_at.label("at")).where(
            PartnerStatement.id.in_(related_statement_ids(workspace_id))
        ),
    ).subquery()
    return (await db.execute(select(func.max(dates.c.at)))).scalar_one()


async def has_unsettled_financial_rows(db: AsyncSession, workspace_id: UUID) -> bool:
    pending = exists().where(
        or_(Payment.workspace_id == workspace_id, Payment.partner_workspace_id == workspace_id),
        or_(
            Payment.reconciliation_required.is_(True),
            Payment.status == PaymentStatusEnum.PENDING,
            (Payment.status == PaymentStatusEnum.FAILED)
            & or_(
                Payment.received_amount > Payment.refunded_amount,
                Payment.provider_data["error"].as_string().in_(FINANCIAL_REVIEW_ERRORS),
            ),
        ),
    )
    unpaid_partner = exists().where(
        PartnerStatement.id.in_(related_statement_ids(workspace_id)),
        PartnerStatement.status != PartnerStatementStatusEnum.PAID,
    )
    unallocated_partner = exists().where(
        or_(
            Payment.partner_workspace_id == workspace_id,
            (Payment.workspace_id == workspace_id) & Payment.partner_workspace_id.is_not(None),
        ),
        Payment.status == PaymentStatusEnum.SUCCEEDED,
        received_amount_expression() > Payment.refunded_amount,
        ~exists().where(PartnerCommissionAllocation.payment_id == Payment.id),
    )
    unresolved_receipt = exists().where(
        PaymentReceipt.payment_id == Payment.id,
        or_(Payment.workspace_id == workspace_id, Payment.partner_workspace_id == workspace_id),
        PaymentReceipt.resolved_at.is_(None),
    )
    return bool(
        (await db.execute(select(or_(pending, unpaid_partner, unallocated_partner, unresolved_receipt)))).scalar_one()
    )


async def stage_financial_archive(db: AsyncSession, workspace: Workspace, now: datetime) -> FinancialArchive | None:
    await db.flush()
    subscription = (
        await lock_and_refresh(db, select(Subscription).where(Subscription.workspace_id == workspace.id))
    ).scalar_one_or_none()
    wallet = subscription.credit_balance if subscription else 0
    paid_until = (
        subscription.current_period_end
        if subscription and subscription.status != SubscriptionStatusEnum.TRIALING
        else None
    )
    latest_activity = await latest_financial_activity(db, workspace.id)
    unsettled = await has_unsettled_financial_rows(db, workspace.id)
    shortfall = (
        await db.execute(
            select(exists().where(BalanceEntry.workspace_id == workspace.id, BalanceEntry.shortfall_minor > 0))
        )
    ).scalar_one()
    unallocated_cash = (
        await db.execute(
            select(
                exists().where(
                    Payment.workspace_id == workspace.id,
                    Payment.status == PaymentStatusEnum.SUCCEEDED,
                    received_amount_expression() - Payment.refunded_amount > Payment.wallet_credit_minor,
                    or_(Payment.service_period_start.is_(None), Payment.service_period_end.is_(None)),
                )
            )
        )
    ).scalar_one()
    unsettled = unsettled or shortfall or unallocated_cash
    has_partner_terms = (
        workspace.partner_enrolled_at is not None
        or workspace.partner_tier is not None
        or workspace.partner_closed_through is not None
        or (await db.execute(select(exists().where(Workspace.partner_id == workspace.id)))).scalar_one()
    )
    has_unused_service = paid_until is not None and paid_until > now
    if latest_activity is None and not wallet and not has_unused_service and not unsettled and not has_partner_terms:
        return None
    if subscription is not None:
        await checkpoint_usage_cycle(db, subscription, now)

    profile = (
        await db.execute(select(LegalEntityProfile).where(LegalEntityProfile.workspace_id == workspace.id))
    ).scalar_one_or_none()
    contact_email = profile.contact_email if profile else None
    if contact_email is None and (wallet or has_unused_service or unsettled or has_partner_terms):
        contact_email = (
            await db.execute(
                select(User.email)
                .join(WorkspaceMembership, WorkspaceMembership.user_id == User.id)
                .where(
                    WorkspaceMembership.workspace_id == workspace.id,
                    WorkspaceMembership.role == WorkspaceRoleEnum.OWNER,
                )
                .order_by(WorkspaceMembership.joined_at, User.id)
                .limit(1)
            )
        ).scalar_one_or_none()
    archive = FinancialArchive(
        workspace_id=workspace.id,
        subscription_id=subscription.id if subscription else None,
        country_code=workspace.country_code,
        currency=workspace.billing_currency,
        closed_at=now,
        retain_until=financial_retention_deadline(max(now, latest_activity or now), workspace.country_code),
        wallet_balance_minor=wallet,
        service_paid_until=paid_until,
        partner_enrolled_at=workspace.partner_enrolled_at,
        partner_tier=workspace.partner_tier,
        partner_tier_below_since=workspace.partner_tier_below_since,
        partner_closed_through=workspace.partner_closed_through,
        legal_name=profile.entity_name if profile else None,
        tax_id=profile.tax_id if profile else None,
        tax_id_kind=profile.tax_id_kind if profile else None,
        legal_address=profile.legal_address if profile else None,
        contact_email=contact_email,
        obligations_resolved_at=None if wallet or has_unused_service or unsettled else now,
        resolution_reference=None,
    )
    db.add(archive)
    await db.flush()
    await minimize_archived_payment_metadata(db, workspace.id)
    if archive.obligations_resolved_at is None:
        logger.warning(f"Financial archive {workspace.id} requires reconciliation before obligations can be closed")
    return archive


async def minimize_archived_payment_metadata(db: AsyncSession, workspace_id: UUID) -> None:
    after = None
    while True:
        query = select(Payment).where(Payment.workspace_id == workspace_id).order_by(Payment.id).limit(500)
        if after is not None:
            query = query.where(Payment.id > after)
        payments = list((await lock_and_refresh(db, query)).scalars())
        if not payments:
            return
        for payment in payments:
            payment.provider_data = retain_financial_metadata(payment.provider_data or {})
        await db.flush()
        after = payments[-1].id


async def refresh_archive_obligations(db: AsyncSession, workspace_id: UUID, now: datetime) -> bool:
    await db.flush()
    archive = (
        await lock_and_refresh(db, select(FinancialArchive).where(FinancialArchive.workspace_id == workspace_id))
    ).scalar_one_or_none()
    if archive is None:
        return False
    archive.obligations_resolved_at = None
    archive.resolution_reference = None
    archive.retain_until = max(archive.retain_until, financial_retention_deadline(now, archive.country_code))
    logger.warning(f"Closed workspace {workspace_id} received financial activity; reconciliation required")
    return True


async def resolve_archive_obligations(
    db: AsyncSession,
    workspace_id: UUID,
    reference: str,
    now: datetime,
) -> FinancialArchive:
    await db.flush()
    archive = (
        await lock_and_refresh(db, select(FinancialArchive).where(FinancialArchive.workspace_id == workspace_id))
    ).scalar_one()
    if not reference.strip() or await has_unsettled_financial_rows(db, workspace_id):
        raise FinancialObligationsUnresolved()
    archive.obligations_resolved_at = now
    archive.resolution_reference = reference.strip()
    archive.retain_until = max(archive.retain_until, financial_retention_deadline(now, archive.country_code))
    await db.flush()
    return archive


class FinancialRetentionService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def purge_closed_archives(self, now: datetime) -> dict:
        archives = list(
            (
                await lock_rows_skipping_locked(
                    self.db,
                    select(FinancialArchive)
                    .where(
                        FinancialArchive.retain_until <= now,
                        FinancialArchive.obligations_resolved_at.is_not(None),
                        ~exists().where(Workspace.id == FinancialArchive.workspace_id),
                    )
                    .order_by(FinancialArchive.retention_checked_at.asc().nulls_first(), FinancialArchive.id)
                    .limit(ARCHIVE_PURGE_BATCH_SIZE)
                    .execution_options(populate_existing=True),
                )
            ).scalars()
        )
        purged = held = 0
        for archive in archives:
            workspace_id = archive.workspace_id
            archive.retention_checked_at = now
            if await has_unsettled_financial_rows(self.db, workspace_id):
                archive.obligations_resolved_at = None
                held += 1
                continue
            latest = await latest_financial_activity(self.db, workspace_id)
            if latest is not None:
                archive.retain_until = max(
                    archive.retain_until, financial_retention_deadline(latest, archive.country_code)
                )
            if archive.retain_until > now:
                held += 1
                continue

            if await self._related_evidence_is_held(workspace_id, now):
                held += 1
                continue
            owned_statements = select(PartnerStatement.id).where(PartnerStatement.partner_workspace_id == workspace_id)
            await self.db.execute(
                delete(PartnerCommissionAllocation).where(
                    or_(
                        PartnerCommissionAllocation.customer_workspace_id == workspace_id,
                        PartnerCommissionAllocation.statement_id.in_(owned_statements),
                    )
                )
            )
            await self.db.execute(delete(PartnerStatement).where(PartnerStatement.partner_workspace_id == workspace_id))
            await self.db.execute(delete(Invoice).where(Invoice.workspace_id == workspace_id))
            await self.db.execute(delete(Payment).where(Payment.workspace_id == workspace_id))
            if archive.subscription_id is not None:
                await self.db.execute(
                    delete(SubscriptionUsageCycle).where(
                        SubscriptionUsageCycle.subscription_id == archive.subscription_id
                    )
                )
            await self.db.execute(delete(BalanceEntry).where(BalanceEntry.workspace_id == workspace_id))
            await self.db.delete(archive)
            purged += 1
        await self.db.commit()
        unresolved = list(
            (
                await self.db.execute(
                    select(FinancialArchive.workspace_id)
                    .where(FinancialArchive.obligations_resolved_at.is_(None))
                    .order_by(FinancialArchive.closed_at, FinancialArchive.id)
                    .limit(20)
                )
            ).scalars()
        )
        unresolved_count = (
            await self.db.execute(
                select(func.count())
                .select_from(FinancialArchive)
                .where(FinancialArchive.obligations_resolved_at.is_(None))
            )
        ).scalar_one()
        if unresolved_count:
            logger.warning(f"Financial archives require reconciliation: count={unresolved_count}, sample={unresolved}")
        return {
            "archives_checked": len(archives),
            "archives_purged": purged,
            "archives_held": held,
            "archives_unresolved": unresolved_count,
            "unresolved_workspace_ids": [str(workspace_id) for workspace_id in unresolved],
        }

    async def _related_evidence_is_held(self, workspace_id: UUID, now: datetime) -> bool:
        depends_on_customer = (
            await self.db.execute(
                select(
                    exists().where(
                        PartnerCommissionAllocation.statement_id == PartnerStatement.id,
                        PartnerStatement.partner_workspace_id == workspace_id,
                        PartnerCommissionAllocation.customer_workspace_id != workspace_id,
                    )
                )
            )
        ).scalar_one()
        if depends_on_customer:
            return True
        related = (
            select(PartnerStatement.partner_workspace_id.label("workspace_id"))
            .join(PartnerCommissionAllocation, PartnerCommissionAllocation.statement_id == PartnerStatement.id)
            .where(PartnerCommissionAllocation.customer_workspace_id == workspace_id)
        ).subquery()
        rows = (
            await self.db.execute(
                select(related.c.workspace_id, Workspace.id, FinancialArchive)
                .select_from(related)
                .outerjoin(Workspace, Workspace.id == related.c.workspace_id)
                .outerjoin(FinancialArchive, FinancialArchive.workspace_id == related.c.workspace_id)
                .where(related.c.workspace_id != workspace_id)
                .distinct()
            )
        ).all()
        for related_id, active_id, archive in rows:
            if active_id is not None or archive is None:
                return True
            if archive.retain_until > now or archive.obligations_resolved_at is None:
                return True
            if await has_unsettled_financial_rows(self.db, related_id):
                return True
        return False
