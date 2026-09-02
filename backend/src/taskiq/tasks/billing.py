import logging
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import func, select

from src.config import CONFIG
from src.enums.billing import BalanceReasonEnum, SubscriptionStatusEnum
from src.enums.common import CurrencyEnum
from src.enums.notification import NotificationEventEnum
from src.enums.telephony import BILLABLE_RENTED_SOURCES, PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.infrastructure.db import db_context, lock_and_refresh, lock_rows
from src.infrastructure.numbers.factory import rental_cost_source_for
from src.models.balance_entry import BalanceEntry
from src.models.billing import RENEWAL_DUE_LEAD, Subscription, mark_low_balance_alert
from src.models.cost_event import CostEvent
from src.models.phone_number import PhoneNumber
from src.models.workspace import Workspace
from src.services.billing_invariants import billing_violations
from src.services.conversion import upload_pending_conversions
from src.services.cost_tracking import record_rental_cost
from src.services.fx import refresh_usd_rate
from src.services.ledger import apply_balance_delta
from src.services.live import publish_phone_status_changed
from src.services.partner import PartnerService
from src.services.phone_number import PhoneNumberService, publish_phone_statuses
from src.services.phone_number_state import set_phone_status
from src.services.rental_period import schedule_next_rental_charge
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


@broker.task(schedule=[{"cron": "30 */6 * * *"}], retry_on_error=True, max_retries=3)
async def refresh_usd_rate_task() -> dict[str, Any]:
    rate = await refresh_usd_rate()
    return {"status": "ok", "usd_to_rub": rate}


@broker.task(schedule=[{"cron": "0 */6 * * *"}], retry_on_error=True, max_retries=3)
async def upload_conversions_task() -> dict[str, Any]:
    async with db_context() as db:
        return await upload_pending_conversions(db)


@broker.task(schedule=[{"cron": "30 0 1 * *"}], retry_on_error=True, max_retries=3)
async def close_partner_statements_task() -> dict[str, Any]:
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
        cutoff = now + RENEWAL_DUE_LEAD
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
        settle_stats = await reconciler.reconcile_failed_settlements()
        return {"status": "success", **stats, **settle_stats}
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
        phone_result = await lock_rows(db, select(PhoneNumber).where(PhoneNumber.id == pid))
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

        sub_result = await lock_rows(db, select(Subscription).where(Subscription.workspace_id == workspace_id))
        subscription = sub_result.scalar_one_or_none()

        if subscription is None or subscription.credit_balance < fee:
            set_phone_status(phone, PhoneNumberStatusEnum.SUSPENDED, "недостаточно средств для продления")
            phone.suspended_until = utcnow() + timedelta(days=PHONE_SUSPEND_GRACE_DAYS)
            await db.commit()
            suspended_workspace_id = workspace_id
        else:
            now = utcnow()
            await apply_balance_delta(db, subscription, -fee, BalanceReasonEnum.PHONE_RENTAL, {"phone_id": str(pid)})
            if mark_low_balance_alert(subscription):
                low_balance_workspace_id = workspace_id
            record_rental_cost(
                db,
                workspace_id,
                pid,
                fee,
                "monthly_renewal",
                rental_cost_source_for(phone.country_code),
            )
            phone.last_charged_at = now
            schedule_next_rental_charge(phone, phone.next_charged_at or now)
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
        link=CONFIG.BILLING_URL,
    )
    return {"status": "sent"}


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
async def release_unreleased_cancelled_phones_task() -> dict[str, Any]:
    try:
        async with db_context() as db:
            result = await db.execute(
                select(Subscription.workspace_id)
                .join(PhoneNumber, PhoneNumber.workspace_id == Subscription.workspace_id)
                .where(
                    Subscription.status == SubscriptionStatusEnum.CANCELLED,
                    PhoneNumber.source.in_(BILLABLE_RENTED_SOURCES),
                    PhoneNumber.status.in_([PhoneNumberStatusEnum.ACTIVE, PhoneNumberStatusEnum.SUSPENDED]),
                )
                .distinct()
            )
            workspace_ids = [row[0] for row in result.all()]

        released_total = 0
        for workspace_id in workspace_ids:
            async with db_context() as db:
                released = await PhoneNumberService(db).release_workspace_rented_phones(workspace_id)
                await db.commit()
            await publish_phone_statuses(workspace_id, released)
            released_total += len(released)

        if workspace_ids:
            logger.error(
                f"Cancelled subscriptions were still holding rented phones — a cancel transaction did not release; "
                f"released here instead: phones={released_total} "
                f"workspace_ids={[str(wid) for wid in workspace_ids]}"
            )
        return {"status": "success", "detected": len(workspace_ids), "released": released_total}
    except Exception as e:
        logger.exception("Error in release_unreleased_cancelled_phones_task")
        return {"status": "error", "message": str(e)}


@broker.task(schedule=[{"cron": "15 6 * * *"}])
async def check_billing_invariants_task() -> dict[str, Any]:
    try:
        async with db_context() as db:
            workspace_ids = list((await db.execute(select(Subscription.workspace_id).distinct())).scalars())

        breaches = 0
        for workspace_id in workspace_ids:
            async with db_context() as db:
                violations = await billing_violations(db, workspace_id)
            for violation in violations:
                breaches += 1
                logger.error(
                    f"Billing invariant broken for workspace {workspace_id} — {violation.invariant}: {violation.detail}"
                )

        return {"status": "success", "workspaces": len(workspace_ids), "violations": breaches}
    except Exception as e:
        logger.exception("Error in check_billing_invariants_task")
        return {"status": "error", "message": str(e)}


@broker.task(schedule=[{"cron": "30 5 * * *"}])
async def reconcile_wallet_ledger_task() -> dict[str, Any]:
    try:
        async with db_context() as db:
            ledger = (
                select(
                    BalanceEntry.subscription_id.label("subscription_id"),
                    func.sum(BalanceEntry.delta_minor).label("ledger_balance"),
                    func.sum(BalanceEntry.shortfall_minor).label("shortfall"),
                )
                .group_by(BalanceEntry.subscription_id)
                .subquery()
            )
            rows = (
                await db.execute(
                    select(
                        Subscription.id,
                        Subscription.workspace_id,
                        Subscription.credit_balance,
                        ledger.c.ledger_balance,
                        ledger.c.shortfall,
                    ).outerjoin(ledger, ledger.c.subscription_id == Subscription.id)
                )
            ).all()

        drifted = [r for r in rows if r.credit_balance != int(r.ledger_balance or 0)]
        owed = [r for r in rows if r.shortfall]

        for row in drifted:
            logger.error(
                f"Wallet drifted from its ledger for workspace {row.workspace_id}: "
                f"balance={row.credit_balance} ledger={int(row.ledger_balance or 0)}"
            )
        if owed:
            logger.warning(
                f"Wallets with uncovered debits: count={len(owed)} total={sum(int(r.shortfall) for r in owed)}"
            )

        return {"status": "success", "checked": len(rows), "drifted": len(drifted), "owing": len(owed)}
    except Exception as e:
        logger.exception("Error in reconcile_wallet_ledger_task")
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
                        await lock_and_refresh(db, select(PhoneNumber).where(PhoneNumber.id == phone.id))
                    ).scalar_one_or_none()
                    if locked is None or locked.status != PhoneNumberStatusEnum.PROVISIONING:
                        await db.commit()  # finalized or compensated since the snapshot
                        continue
                    workspace_id = phone.workspace_id
                    subscription = (
                        await lock_rows(db, select(Subscription).where(Subscription.workspace_id == workspace_id))
                    ).scalar_one_or_none()
                    if subscription is not None and refund_minor:  # crashed pool claims have no debit to refund
                        await apply_balance_delta(
                            db,
                            subscription,
                            refund_minor,
                            BalanceReasonEnum.PHONE_RENTAL_REFUND,
                            {"phone_id": str(phone.id)},
                        )
                        record_rental_cost(
                            db,
                            workspace_id,
                            phone.id,
                            -refund_minor,
                            "rental_attach_compensation",
                            cost_source,
                        )
                    phone.phone_number = f"+{phone.sip_provider_resource_id}"  # resource_id is the bare E.164
                    service.pool_rented_phone(phone)
                    revived = await service.revive_suspended_phones(workspace_id) if refund_minor else []
                    await db.commit()
                    await publish_phone_statuses(workspace_id, revived)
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
                set_phone_status(phone, PhoneNumberStatusEnum.FAILED, "провайдер отклонил номер")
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


@broker.task(schedule=[{"cron": "20 * * * *"}])  # hourly; idempotent external-infrastructure drift repair
async def reconcile_byoc_dispatch_rules_task() -> dict[str, Any]:
    repaired = failed = 0
    async with db_context() as db:
        phone_ids = list(
            (
                await db.execute(
                    select(PhoneNumber.id).where(
                        PhoneNumber.source == PhoneNumberSourceEnum.BYOC_SIP,
                        PhoneNumber.status == PhoneNumberStatusEnum.ACTIVE,
                    )
                )
            ).scalars()
        )
    for phone_id in phone_ids:
        try:
            async with db_context() as db:
                service = PhoneNumberService(db)
                repaired += int(await service.reconcile_byoc_dispatch_rule(phone_id))
        except Exception:
            failed += 1
            logger.exception(f"Failed to reconcile BYOC dispatch rule for phone {phone_id}")
    return {
        "status": "success" if failed == 0 else "partial",
        "checked": len(phone_ids),
        "repaired": repaired,
        "failed": failed,
    }


@broker.task(schedule=[{"cron": "*/30 * * * *"}])  # every 30 minutes
async def revive_funded_suspended_phones_task() -> dict[str, Any]:
    try:
        async with db_context() as db:
            result = await db.execute(
                select(Subscription.workspace_id)
                .join(PhoneNumber, PhoneNumber.workspace_id == Subscription.workspace_id)
                .where(
                    Subscription.credit_balance >= PhoneNumber.monthly_fee_minor,
                    PhoneNumber.source.in_(BILLABLE_RENTED_SOURCES),
                    PhoneNumber.status == PhoneNumberStatusEnum.SUSPENDED,
                )
                .distinct()
            )
            workspace_ids = [row[0] for row in result.all()]

        revived_total = 0
        for workspace_id in workspace_ids:
            async with db_context() as db:
                revived = await PhoneNumberService(db).revive_suspended_phones(workspace_id)
                await db.commit()
            await publish_phone_statuses(workspace_id, revived)
            revived_total += len(revived)

        if workspace_ids:
            logger.error(
                f"Funded workspaces were still holding SUSPENDED phones — a crediting transaction did not revive; "
                f"revived here instead: phones={revived_total} "
                f"workspace_ids={[str(wid) for wid in workspace_ids]}"
            )
        return {"status": "success", "detected": len(workspace_ids), "revived": revived_total}
    except Exception as e:
        logger.exception("Error in detect_unrevived_suspended_phones_task")
        return {"status": "error", "message": str(e)}
