import logging
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import select

from src.config import CONFIG
from src.enums.billing import CostCategoryEnum, SubscriptionStatusEnum
from src.enums.common import CurrencyEnum
from src.enums.notification import NotificationEventEnum
from src.enums.telephony import BILLABLE_RENTED_SOURCES, PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.infrastructure.db import db_context
from src.infrastructure.numbers.factory import rental_cost_source_for
from src.models.billing import Subscription
from src.models.cost_event import CostEvent
from src.models.phone_number import PhoneNumber
from src.services.billing import mark_low_balance_alert
from src.services.live import publish_phone_status_changed
from src.services.phone_number import PhoneNumberService
from src.services.workspace import get_workspace_owner
from src.taskiq import broker
from src.taskiq.tasks.notification import dispatch_notification_task
from src.utils.currency import format_amount
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

PHONE_SUSPEND_GRACE_DAYS = 30
PROVISIONING_GRACE_MINUTES = 15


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

        reconciler = PaymentReconciler()
        stats = await reconciler.reconcile()
        debit_stats = await reconciler.reconcile_customer_debits()
        return {"status": "success", **stats, **debit_stats}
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
    low_balance_workspace_id: UUID | None = None

    async with db_context() as db:
        phone_result = await db.execute(select(PhoneNumber).where(PhoneNumber.id == pid).with_for_update())
        phone = phone_result.scalar_one_or_none()
        if phone is None or phone.source not in BILLABLE_RENTED_SOURCES:
            return {"status": "skipped"}
        if phone.status != PhoneNumberStatusEnum.ACTIVE:
            return {"status": "skipped", "reason": phone.status.value}

        if phone.next_charged_at and phone.next_charged_at > utcnow():
            return {"status": "already_charged"}  # anchor already advanced — broker redelivery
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
            if mark_low_balance_alert(subscription):
                low_balance_workspace_id = workspace_id
            db.add(
                CostEvent(
                    workspace_id=workspace_id,
                    category=CostCategoryEnum.PHONE_NUMBER_RENTAL.value,
                    amount_minor=fee,
                    currency=CurrencyEnum.RUB,
                    source=rental_cost_source_for(phone.country_code),
                    detail={"phone_id": str(pid), "reason": "monthly_renewal"},
                )
            )
            anchor = phone.next_charged_at or now
            phone.last_charged_at = now
            phone.next_charged_at = anchor + timedelta(days=30)
            await db.commit()

    if low_balance_workspace_id is not None:
        await notify_low_balance_task.kiq(str(low_balance_workspace_id))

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
    wid = UUID(workspace_id)  # pure DB status flips — idempotent, retries are safe
    async with db_context() as db:
        released = await PhoneNumberService(db).release_workspace_rented_phones(wid)
    logger.info(f"Released {released} phone(s) for cancelled workspace {wid}")
    return {"status": "success", "released": released}


@broker.task(retry_on_error=True, max_retries=5)
async def notify_low_balance_task(workspace_id: str) -> dict[str, Any]:
    wid = UUID(workspace_id)
    async with db_context() as db:
        subscription = (
            await db.execute(select(Subscription).where(Subscription.workspace_id == wid))
        ).scalar_one_or_none()
        owner = await get_workspace_owner(db, wid)
    if subscription is None or owner is None:
        return {"status": "skipped", "reason": "no_owner_or_subscription"}

    balance = format_amount(subscription.credit_balance, CurrencyEnum.RUB)
    await dispatch_notification_task.kiq(
        user_id=str(owner.id),
        event=NotificationEventEnum.BALANCE_LOW.value,
        subject="Баланс заканчивается",
        body_text=(
            f"На балансе осталось {balance}. Пополните баланс, чтобы звонки не прерывались — "
            f"при нуле исходящие и приём звонков сверх пакета останавливаются."
        ),
        link=f"{CONFIG.PUBLIC_BASE_URL}/dashboard/billing",
    )
    return {"status": "sent"}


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
        async with db_context() as db:
            released = await PhoneNumberService(db).release_expired_suspended_phones()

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
        cutoff = utcnow() - timedelta(minutes=PROVISIONING_GRACE_MINUTES)
        compensated = 0
        pooled = 0

        async with db_context() as db:
            result = await db.execute(
                select(PhoneNumber).where(
                    PhoneNumber.status == PhoneNumberStatusEnum.PROVISIONING,
                    PhoneNumber.source.in_(BILLABLE_RENTED_SOURCES),
                    PhoneNumber.updated_at <= cutoff,  # inactivity grace, so in-flight claims/attaches aren't stolen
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
                cost_source = rental_cost_source_for(phone.country_code)
                if phone.sip_provider_resource_id:  # number was bought — keep it, refund the customer, pool the row
                    locked = (
                        await db.execute(select(PhoneNumber).where(PhoneNumber.id == phone.id).with_for_update())
                    ).scalar_one_or_none()
                    if locked is None or locked.status != PhoneNumberStatusEnum.PROVISIONING:
                        await db.commit()  # finalized or compensated since the snapshot
                        continue
                    workspace_id = phone.workspace_id
                    subscription = (
                        await db.execute(
                            select(Subscription).where(Subscription.workspace_id == workspace_id).with_for_update()
                        )
                    ).scalar_one_or_none()
                    if subscription is not None and refund_minor:  # crashed pool claims have no debit to refund
                        subscription.credit_balance += refund_minor
                        subscription.period_debit_minor -= refund_minor
                        db.add(
                            CostEvent(
                                workspace_id=workspace_id,
                                category=CostCategoryEnum.PHONE_NUMBER_RENTAL.value,
                                amount_minor=-refund_minor,
                                currency=CurrencyEnum.RUB,
                                source=cost_source,
                                detail={"phone_id": str(phone.id), "reason": "rental_attach_compensation"},
                            )
                        )
                    phone.phone_number = f"+{phone.sip_provider_resource_id}"  # resource_id is the bare E.164
                    service.pool_rented_phone(phone)
                    await db.commit()
                    pooled += 1
                    continue
                await service._compensate_provisional_attach(phone.id, phone.workspace_id, refund_minor, cost_source)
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

        if compensated > 0 or pooled > 0 or sip_failed > 0:
            logger.info(
                f"Compensated {compensated} and pooled {pooled} stuck PROVISIONING phones; "
                f"failed {sip_failed} stuck SIP rows"
            )
        return {"status": "success", "compensated": compensated, "pooled": pooled, "sip_failed": sip_failed}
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
