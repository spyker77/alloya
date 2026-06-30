import logging
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import select

from src.enums.billing import CostCategoryEnum, SubscriptionStatusEnum
from src.enums.common import CurrencyEnum
from src.enums.telephony import BILLABLE_RENTED_SOURCES, PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.infrastructure.db import db_context
from src.infrastructure.numbers.factory import all_rental_managers, rental_provider_for
from src.models.billing import Subscription
from src.models.cost_event import CostEvent
from src.models.phone_number import PhoneNumber
from src.services.live import publish_phone_status_changed
from src.services.phone_number import PhoneNumberService
from src.taskiq import broker
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

# Suspended phones held this long before we stop paying Voximplant for them
# and release the row. Mirrors Voximplant's 30-day grace on unpaid numbers.
PHONE_SUSPEND_GRACE_DAYS = 30


@broker.task(retry_on_error=True, max_retries=2)
async def process_subscription_renewal_task(subscription_id: str) -> dict[str, Any]:
    from src.services.subscription_renewal import process_subscription_renewal

    return await process_subscription_renewal(subscription_id)


@broker.task(schedule=[{"cron": "30 1 * * *"}], retry_on_error=True, max_retries=3)
async def refresh_usd_rate_task() -> dict[str, Any]:
    from src.services.fx import refresh_usd_rate

    rate = await refresh_usd_rate()
    return {"status": "ok", "usd_to_rub": rate}


@broker.task(schedule=[{"cron": "0 */6 * * *"}], retry_on_error=True, max_retries=3)
async def upload_conversions_task() -> dict[str, Any]:
    from src.services.conversion import upload_pending_conversions

    async with db_context() as db:
        return await upload_pending_conversions(db)


@broker.task(schedule=[{"cron": "30 0 1 * *"}], retry_on_error=True, max_retries=3)
async def close_partner_statements_task() -> dict[str, Any]:
    from src.models.workspace import Workspace
    from src.services.partner import PartnerService

    async with db_context() as db:
        partner_ids = list(
            (
                await db.execute(select(Workspace.partner_id).where(Workspace.partner_id.is_not(None)).distinct())
            ).scalars()
        )

    created = 0
    failed = 0
    for partner_id in partner_ids:
        try:
            async with db_context() as db:
                created += await PartnerService(db).close_prior_month(partner_id)
        except Exception:
            failed += 1
            logger.exception(f"Partner monthly close failed for {partner_id}")
    return {"status": "ok", "partners": len(partner_ids), "statements_created": created, "failed": failed}


@broker.task(schedule=[{"cron": "0 3 * * *"}])  # daily at 03:00 UTC
async def check_subscription_renewals_task() -> dict[str, Any]:
    try:
        now = utcnow()
        cutoff = now + timedelta(hours=24)
        enqueued = 0

        async with db_context() as db:
            result = await db.execute(
                select(Subscription.id).where(
                    Subscription.status == SubscriptionStatusEnum.ACTIVE,
                    Subscription.current_period_end <= cutoff,
                )
            )
            subscription_ids = result.scalars().all()

            for subscription_id in subscription_ids:
                await process_subscription_renewal_task.kiq(str(subscription_id))
                enqueued += 1

        logger.info(f"Enqueued {enqueued} subscription renewals")
        return {"status": "success", "enqueued": enqueued}
    except Exception as e:
        logger.exception("Error in check_subscription_renewals_task")
        return {"status": "error", "message": str(e)}


@broker.task(schedule=[{"cron": "*/15 * * * *"}])  # every 15 minutes
async def reconcile_pending_payments_task() -> dict[str, Any]:
    try:
        from src.services.payment_reconciler import PaymentReconciler

        stats = await PaymentReconciler().reconcile()
        return {"status": "success", **stats}
    except Exception as e:
        logger.exception("Error in reconcile_pending_payments_task")
        return {"status": "error", "message": str(e)}


@broker.task(schedule=[{"cron": "0 */2 * * *"}])  # every 2 hours
async def reconcile_wire_invoices_task() -> dict[str, Any]:
    try:
        from src.services.payment_reconciler import PaymentReconciler

        stats = await PaymentReconciler().reconcile_wire_invoices()
        return {"status": "success", **stats}
    except Exception as e:
        logger.exception("Error in reconcile_wire_invoices_task")
        return {"status": "error", "message": str(e)}


@broker.task(schedule=[{"cron": "30 3 * * *"}])  # daily at 03:30 UTC, after renewals
async def retry_past_due_subscriptions_task() -> dict[str, Any]:
    try:
        now = utcnow()
        enqueued = 0

        async with db_context() as db:
            result = await db.execute(
                select(Subscription.id).where(
                    Subscription.status == SubscriptionStatusEnum.PAST_DUE,
                    Subscription.next_retry_at.isnot(None),
                    Subscription.next_retry_at <= now,
                )
            )
            subscription_ids = result.scalars().all()

            for subscription_id in subscription_ids:
                await process_subscription_renewal_task.kiq(str(subscription_id))
                enqueued += 1

        logger.info(f"Enqueued {enqueued} past-due subscription retries")
        return {"status": "success", "enqueued": enqueued}
    except Exception as e:
        logger.exception("Error in retry_past_due_subscriptions_task")
        return {"status": "error", "message": str(e)}


@broker.task(retry_on_error=True, max_retries=2)
async def process_phone_renewal_task(phone_id: str) -> dict[str, Any]:
    pid = UUID(phone_id)
    suspended_workspace_id: UUID | None = None

    async with db_context() as db:
        phone_result = await db.execute(select(PhoneNumber).where(PhoneNumber.id == pid).with_for_update())
        phone = phone_result.scalar_one_or_none()
        if phone is None or phone.source not in BILLABLE_RENTED_SOURCES:
            return {"status": "skipped"}
        if phone.status != PhoneNumberStatusEnum.ACTIVE:
            return {"status": "skipped", "reason": phone.status.value}

        if phone.last_charged_at and phone.last_charged_at >= utcnow() - timedelta(minutes=5):
            return {"status": "already_charged"}

        workspace_id = phone.workspace_id
        fee = phone.monthly_fee_minor

        sub_result = await db.execute(
            select(Subscription).where(Subscription.workspace_id == workspace_id).with_for_update()
        )
        subscription = sub_result.scalar_one_or_none()

        if subscription is None or subscription.credit_balance < fee:
            phone.status = PhoneNumberStatusEnum.SUSPENDED
            phone.suspended_until = utcnow() + timedelta(days=PHONE_SUSPEND_GRACE_DAYS)
            await db.commit()
            suspended_workspace_id = workspace_id
        else:
            now = utcnow()
            subscription.credit_balance -= fee
            subscription.period_debit_minor += fee
            db.add(
                CostEvent(
                    workspace_id=workspace_id,
                    category=CostCategoryEnum.PHONE_NUMBER_RENTAL.value,
                    amount_minor=fee,
                    currency=CurrencyEnum.RUB,
                    source=rental_provider_for(phone.country_code).cost_source,
                    detail={"phone_id": str(pid), "reason": "monthly_renewal"},
                )
            )
            anchor = phone.next_charged_at or now
            phone.last_charged_at = now
            phone.next_charged_at = anchor + timedelta(days=30)
            await db.commit()

    if suspended_workspace_id is not None:
        await publish_phone_status_changed(suspended_workspace_id, pid, PhoneNumberStatusEnum.SUSPENDED)
        logger.info(f"Phone {pid} suspended — insufficient balance")
        return {"status": "suspended"}
    return {"status": "renewed"}


@broker.task(schedule=[{"cron": "0 4 * * *"}])  # daily at 04:00 UTC, after subscription renewals
async def charge_phone_renewals_task() -> dict[str, Any]:
    try:
        now = utcnow()
        enqueued = 0

        async with db_context() as db:
            result = await db.execute(
                select(PhoneNumber.id).where(
                    PhoneNumber.source.in_(BILLABLE_RENTED_SOURCES),
                    PhoneNumber.status == PhoneNumberStatusEnum.ACTIVE,
                    PhoneNumber.next_charged_at.isnot(None),
                    PhoneNumber.next_charged_at <= now,
                )
            )
            phone_ids = list(result.scalars().all())

        for pid in phone_ids:
            await process_phone_renewal_task.kiq(str(pid))
            enqueued += 1

        logger.info(f"Enqueued {enqueued} phone renewals")
        return {"status": "success", "enqueued": enqueued}
    except Exception as e:
        logger.exception("Error in charge_phone_renewals_task")
        return {"status": "error", "message": str(e)}


@broker.task(retry_on_error=True, max_retries=5)
async def release_workspace_phones_task(workspace_id: str) -> dict[str, Any]:
    # Idempotent: ``release_workspace_rented_phones`` swallows Voximplant
    # "already deactivated" errors, so retries on transient failures are safe.
    wid = UUID(workspace_id)
    async with db_context() as db:
        released = await PhoneNumberService(db).release_workspace_rented_phones(wid)
    logger.info(f"Released {released} phone(s) for cancelled workspace {wid}")
    return {"status": "success", "released": released}


@broker.task(retry_on_error=True, max_retries=5)
async def revive_workspace_suspended_phones_task(workspace_id: str) -> dict[str, Any]:
    wid = UUID(workspace_id)
    async with db_context() as db:
        revived = await PhoneNumberService(db).revive_suspended_phones(wid)
    if revived > 0:
        logger.info(f"Revived {revived} phone(s) for credited workspace {wid}")
    return {"status": "success", "revived": revived}


@broker.task(schedule=[{"cron": "15 4 * * *"}])  # daily at 04:15 UTC, after the renewal sweep
async def release_expired_suspended_phones_task() -> dict[str, Any]:
    try:
        now = utcnow()
        released = 0

        async with db_context() as db:
            result = await db.execute(
                select(PhoneNumber).where(
                    PhoneNumber.source.in_(BILLABLE_RENTED_SOURCES),
                    PhoneNumber.status == PhoneNumberStatusEnum.SUSPENDED,
                    PhoneNumber.suspended_until.isnot(None),
                    PhoneNumber.suspended_until <= now,
                )
            )
            phones = list(result.scalars().all())
            service = PhoneNumberService(db)
            for phone in phones:
                deleted = await service.delete_phone_number(phone.id, phone.workspace_id)
                if deleted:
                    released += 1

        logger.info(f"Released {released} expired-suspended phones")
        return {"status": "success", "released": released}
    except Exception as e:
        logger.exception("Error in release_expired_suspended_phones_task")
        return {"status": "error", "message": str(e)}


@broker.task(schedule=[{"cron": "45 * * * *"}])  # hourly at :45
async def reconcile_cancelled_workspaces_task() -> dict[str, Any]:
    try:
        re_enqueued = 0

        async with db_context() as db:
            result = await db.execute(
                select(Subscription.workspace_id)
                .join(PhoneNumber, PhoneNumber.workspace_id == Subscription.workspace_id)
                .where(
                    Subscription.status == SubscriptionStatusEnum.CANCELLED,
                    PhoneNumber.source.in_(BILLABLE_RENTED_SOURCES),
                    PhoneNumber.status.in_(
                        [
                            PhoneNumberStatusEnum.ACTIVE,
                            PhoneNumberStatusEnum.SUSPENDED,
                            PhoneNumberStatusEnum.PROVISIONING,
                            PhoneNumberStatusEnum.RELEASING,
                        ]
                    ),
                )
                .distinct()
            )
            workspace_ids = [row[0] for row in result.all()]

        for wid in workspace_ids:
            await release_workspace_phones_task.kiq(str(wid))
            re_enqueued += 1

        if re_enqueued > 0:
            logger.info(f"Re-enqueued release tasks for {re_enqueued} cancelled workspaces")
        return {"status": "success", "re_enqueued": re_enqueued}
    except Exception as e:
        logger.exception("Error in reconcile_cancelled_workspaces_task")
        return {"status": "error", "message": str(e)}


@broker.task(schedule=[{"cron": "*/10 * * * *"}])  # every 10 minutes
async def reconcile_provisioning_phones_task() -> dict[str, Any]:
    try:
        cutoff = utcnow() - timedelta(minutes=5)
        compensated = 0

        async with db_context() as db:
            result = await db.execute(
                select(PhoneNumber).where(
                    PhoneNumber.status == PhoneNumberStatusEnum.PROVISIONING,
                    PhoneNumber.source.in_(BILLABLE_RENTED_SOURCES),
                    PhoneNumber.sip_provider_resource_id.is_(None),
                    PhoneNumber.created_at <= cutoff,
                )
            )
            stuck = list(result.scalars().all())

            service = PhoneNumberService(db)
            for phone in stuck:
                refund_event = await db.execute(
                    select(CostEvent).where(
                        CostEvent.workspace_id == phone.workspace_id,
                        CostEvent.detail["phone_id"].astext == str(phone.id),
                        CostEvent.detail["reason"].astext == "rental_attach_provisional",
                    )
                )
                event = refund_event.scalar_one_or_none()
                refund_minor = event.amount_minor if event is not None else 0
                await service._compensate_provisional_attach(
                    phone.id,
                    phone.workspace_id,
                    refund_minor,
                    rental_provider_for(phone.country_code).cost_source,
                )
                compensated += 1

            sip_failed = 0
            sip_stuck = (
                await db.execute(
                    select(PhoneNumber).where(
                        PhoneNumber.status == PhoneNumberStatusEnum.PROVISIONING,
                        PhoneNumber.source == PhoneNumberSourceEnum.BYOC_SIP,
                        PhoneNumber.updated_at <= cutoff,
                    )
                )
            ).scalars()
            for phone in sip_stuck:
                phone.status = PhoneNumberStatusEnum.FAILED
                sip_failed += 1
            if sip_failed:
                await db.commit()

        if compensated > 0 or sip_failed > 0:
            logger.info(f"Compensated {compensated} stuck PROVISIONING phones; failed {sip_failed} stuck SIP rows")
        return {"status": "success", "compensated": compensated, "sip_failed": sip_failed}
    except Exception as e:
        logger.exception("Error in reconcile_provisioning_phones_task")
        return {"status": "error", "message": str(e)}


@broker.task(schedule=[{"cron": "*/30 * * * *"}])  # every 30 minutes
async def reconcile_pending_revives_task() -> dict[str, Any]:
    try:
        async with db_context() as db:
            result = await db.execute(
                select(Subscription.workspace_id)
                .join(PhoneNumber, PhoneNumber.workspace_id == Subscription.workspace_id)
                .where(
                    Subscription.credit_balance > 0,
                    PhoneNumber.source.in_(BILLABLE_RENTED_SOURCES),
                    PhoneNumber.status == PhoneNumberStatusEnum.SUSPENDED,
                )
                .distinct()
            )
            workspace_ids = [row[0] for row in result.all()]

        revived_workspaces = 0
        for wid in workspace_ids:
            async with db_context() as db:
                count = await PhoneNumberService(db).revive_suspended_phones(wid)
            if count > 0:
                revived_workspaces += 1

        if revived_workspaces > 0:
            logger.info(f"Reconciled {revived_workspaces} workspaces with stale SUSPENDED phones")
        return {"status": "success", "revived_workspaces": revived_workspaces}
    except Exception as e:
        logger.exception("Error in reconcile_pending_revives_task")
        return {"status": "error", "message": str(e)}


@broker.task(schedule=[{"cron": "30 5 * * *"}])  # daily at 05:30 UTC
async def reconcile_voximplant_orphans_task() -> dict[str, Any]:
    try:
        deactivated = 0
        async with db_context() as db:
            known = await db.execute(
                select(PhoneNumber.sip_provider_resource_id).where(
                    PhoneNumber.source.in_(BILLABLE_RENTED_SOURCES),
                    PhoneNumber.sip_provider_resource_id.is_not(None),
                    PhoneNumber.status != PhoneNumberStatusEnum.RELEASED,
                )
            )
            known_ids = {row[0] for row in known.all()}

        for manager in all_rental_managers():
            try:
                owned = await manager.list_owned()
            except Exception as e:
                logger.warning(f"Orphan sweep: list_owned failed for {type(manager).__name__}: {e}")
                continue
            for attached in owned:
                if attached.provider_resource_id in known_ids:
                    continue
                try:
                    await manager.deactivate(attached)
                except Exception as e:
                    logger.warning(f"Failed to deactivate orphan number {attached.provider_resource_id}: {e}")
                    continue
                logger.warning(
                    f"Deactivated orphan number {attached.provider_resource_id} ({attached.e164_number}) — no matching DB row"
                )
                deactivated += 1

        return {"status": "success", "deactivated": deactivated}
    except Exception as e:
        logger.exception("Error in reconcile_voximplant_orphans_task")
        return {"status": "error", "message": str(e)}
