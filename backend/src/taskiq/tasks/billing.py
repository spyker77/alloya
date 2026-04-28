import logging
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import select

from src.enums.billing import CostCategoryEnum, SubscriptionStatusEnum
from src.enums.common import CurrencyEnum
from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.infrastructure.db import db_context
from src.infrastructure.numbers.factory import get_rental_manager
from src.models.billing import Subscription
from src.models.cost_event import CostEvent
from src.models.phone_number import PhoneNumber
from src.services.live import publish_phone_status_changed
from src.taskiq import broker
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

# Suspended phones held this long before we stop paying Voximplant for them
# and release the row. Mirrors Voximplant's 30-day grace on unpaid numbers.
PHONE_SUSPEND_GRACE_DAYS = 30

# Sources that incur a monthly Voximplant fee. BYOC SIP excluded — the
# customer's own carrier owns that number.
_BILLABLE_RENTED_SOURCES = (
    PhoneNumberSourceEnum.PROVIDER_RENTED,
    PhoneNumberSourceEnum.BYOC_FORWARDING,
)


@broker.task(retry_on_error=True, max_retries=2)
async def process_subscription_renewal_task(subscription_id: str) -> dict[str, Any]:
    from src.services.subscription_renewal import process_subscription_renewal

    return await process_subscription_renewal(subscription_id)


@broker.task(schedule=[{"cron": "0 3 * * *"}])  # daily at 03:00 UTC
async def check_subscription_renewals_task() -> dict[str, Any]:
    try:
        now = utcnow()
        cutoff = now + timedelta(hours=24)
        enqueued = 0

        async with db_context() as db:
            result = await db.execute(
                select(Subscription).where(
                    Subscription.status == SubscriptionStatusEnum.ACTIVE,
                    Subscription.current_period_end <= cutoff,
                )
            )
            subscriptions = result.scalars().all()

            for sub in subscriptions:
                await process_subscription_renewal_task.kiq(str(sub.id))
                enqueued += 1

        logger.info("Enqueued %d subscription renewals", enqueued)
        return {"status": "success", "enqueued": enqueued}
    except Exception as e:
        logger.exception("Error in check_subscription_renewals_task")
        return {"status": "error", "message": str(e)}


@broker.task(schedule=[{"cron": "*/15 * * * *"}])  # every 15 minutes
async def reconcile_pending_payments_task() -> dict[str, Any]:
    # Catches payments whose webhook was dropped — without this, PENDING
    # rows stay stuck forever ("charged but no subscription"). See
    # PaymentReconciler for the full rationale.
    try:
        from src.services.payment_reconciler import PaymentReconciler

        stats = await PaymentReconciler().reconcile()
        return {"status": "success", **stats}
    except Exception as e:
        logger.exception("Error in reconcile_pending_payments_task")
        return {"status": "error", "message": str(e)}


@broker.task(schedule=[{"cron": "30 3 * * *"}])  # daily at 03:30 UTC, after renewals
async def retry_past_due_subscriptions_task() -> dict[str, Any]:
    try:
        now = utcnow()
        enqueued = 0

        async with db_context() as db:
            result = await db.execute(
                select(Subscription).where(
                    Subscription.status == SubscriptionStatusEnum.PAST_DUE,
                    Subscription.next_retry_at.isnot(None),
                    Subscription.next_retry_at <= now,
                )
            )
            subscriptions = result.scalars().all()

            for sub in subscriptions:
                await process_subscription_renewal_task.kiq(str(sub.id))
                enqueued += 1

        logger.info("Enqueued %d past-due subscription retries", enqueued)
        return {"status": "success", "enqueued": enqueued}
    except Exception as e:
        logger.exception("Error in retry_past_due_subscriptions_task")
        return {"status": "error", "message": str(e)}


@broker.task(retry_on_error=True, max_retries=2)
async def process_phone_renewal_task(phone_id: str) -> dict[str, Any]:
    # Single-phone processor — keeps each renewal independent so a failure
    # on one number doesn't block the rest of the daily sweep. Debit, anchor
    # update, and CostEvent write happen in one transaction with row locks
    # so a worker crash mid-task can't double-charge or leave the schedule
    # out of sync with the wallet.
    pid = UUID(phone_id)
    suspended_workspace_id: UUID | None = None

    async with db_context() as db:
        phone_result = await db.execute(select(PhoneNumber).where(PhoneNumber.id == pid).with_for_update())
        phone = phone_result.scalar_one_or_none()
        if phone is None or phone.source not in _BILLABLE_RENTED_SOURCES:
            return {"status": "skipped"}
        if phone.status != PhoneNumberStatusEnum.ACTIVE:
            return {"status": "skipped", "reason": phone.status.value}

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
                    amount=fee / 100,
                    currency=CurrencyEnum.RUB,
                    source="voximplant",
                    detail={"phone_id": str(pid), "reason": "monthly_renewal"},
                )
            )
            # Anchor next renewal from the previous due date, not from now.
            # Late runs (cron drift, retries, time shift) walk forward
            # without dropping a cycle.
            anchor = phone.next_charged_at or now
            phone.last_charged_at = now
            phone.next_charged_at = anchor + timedelta(days=30)
            await db.commit()

    if suspended_workspace_id is not None:
        await publish_phone_status_changed(suspended_workspace_id, pid, PhoneNumberStatusEnum.SUSPENDED)
        logger.info("Phone %s suspended — insufficient balance", pid)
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
                    PhoneNumber.source.in_(_BILLABLE_RENTED_SOURCES),
                    PhoneNumber.status == PhoneNumberStatusEnum.ACTIVE,
                    PhoneNumber.next_charged_at.isnot(None),
                    PhoneNumber.next_charged_at <= now,
                )
            )
            phone_ids = list(result.scalars().all())

        for pid in phone_ids:
            await process_phone_renewal_task.kiq(str(pid))
            enqueued += 1

        logger.info("Enqueued %d phone renewals", enqueued)
        return {"status": "success", "enqueued": enqueued}
    except Exception as e:
        logger.exception("Error in charge_phone_renewals_task")
        return {"status": "error", "message": str(e)}


@broker.task(retry_on_error=True, max_retries=5)
async def release_workspace_phones_task(workspace_id: str) -> dict[str, Any]:
    # Idempotent: ``release_workspace_rented_phones`` swallows Voximplant
    # "already deactivated" errors, so retries on transient failures are safe.
    from uuid import UUID

    from src.services.phone_number import PhoneNumberService

    wid = UUID(workspace_id)
    async with db_context() as db:
        released = await PhoneNumberService(db).release_workspace_rented_phones(wid)
    logger.info("Released %d phone(s) for cancelled workspace %s", released, wid)
    return {"status": "success", "released": released}


@broker.task(retry_on_error=True, max_retries=5)
async def revive_workspace_suspended_phones_task(workspace_id: str) -> dict[str, Any]:
    # Idempotent: ``revive_suspended_phones`` skips phones that are no longer
    # SUSPENDED (e.g. the renewal cron just brought them back), so retries
    # on transient failures are safe. Mirrors the cancellation saga's
    # ``release_workspace_phones_task`` shape — same retry policy, same
    # ``reconcile_pending_revives_task`` safety net for dropped enqueues.
    from src.services.phone_number import PhoneNumberService

    wid = UUID(workspace_id)
    async with db_context() as db:
        revived = await PhoneNumberService(db).revive_suspended_phones(wid)
    if revived > 0:
        logger.info("Revived %d phone(s) for credited workspace %s", revived, wid)
    return {"status": "success", "revived": revived}


@broker.task(schedule=[{"cron": "15 4 * * *"}])  # daily at 04:15 UTC, after the renewal sweep
async def release_expired_suspended_phones_task() -> dict[str, Any]:
    # End of the 30-day grace: stop paying Voximplant for SUSPENDED rows the
    # customer never revived. Calls into the service so provider deactivation
    # and audit fields land in one place.
    from src.services.phone_number import PhoneNumberService

    try:
        now = utcnow()
        released = 0

        async with db_context() as db:
            result = await db.execute(
                select(PhoneNumber).where(
                    PhoneNumber.source.in_(_BILLABLE_RENTED_SOURCES),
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

        logger.info("Released %d expired-suspended phones", released)
        return {"status": "success", "released": released}
    except Exception as e:
        logger.exception("Error in release_expired_suspended_phones_task")
        return {"status": "error", "message": str(e)}


@broker.task(schedule=[{"cron": "45 * * * *"}])  # hourly at :45
async def reconcile_cancelled_workspaces_task() -> dict[str, Any]:
    # Safety net for the cancellation saga: if release_workspace_phones_task
    # was dropped by a broker outage at cancellation time, leftover billable
    # phones on a CANCELLED subscription would otherwise stay billed forever.
    try:
        re_enqueued = 0

        async with db_context() as db:
            result = await db.execute(
                select(Subscription.workspace_id)
                .join(PhoneNumber, PhoneNumber.workspace_id == Subscription.workspace_id)
                .where(
                    Subscription.status == SubscriptionStatusEnum.CANCELLED,
                    PhoneNumber.source.in_(_BILLABLE_RENTED_SOURCES),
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
            logger.warning("Re-enqueued release tasks for %d cancelled workspaces", re_enqueued)
        return {"status": "success", "re_enqueued": re_enqueued}
    except Exception as e:
        logger.exception("Error in reconcile_cancelled_workspaces_task")
        return {"status": "error", "message": str(e)}


@broker.task(schedule=[{"cron": "*/10 * * * *"}])  # every 10 minutes
async def reconcile_provisioning_phones_task() -> dict[str, Any]:
    # Saga compensation for the rental attach flow: PROVISIONING rows with
    # no provider_resource_id older than 5 minutes mean Phase-2 (HTTP attach)
    # was lost or Phase-3 (finalize) commit didn't land. Refund the
    # provisional debit and remove the placeholder row.
    from src.models.cost_event import CostEvent
    from src.services.phone_number import PhoneNumberService

    try:
        cutoff = utcnow() - timedelta(minutes=5)
        compensated = 0

        async with db_context() as db:
            result = await db.execute(
                select(PhoneNumber).where(
                    PhoneNumber.status == PhoneNumberStatusEnum.PROVISIONING,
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
                refund_minor = int(event.amount * 100) if event is not None else 0
                await service._compensate_provisional_attach(phone.id, phone.workspace_id, refund_minor)
                compensated += 1

        if compensated > 0:
            logger.warning("Compensated %d stuck PROVISIONING phones", compensated)
        return {"status": "success", "compensated": compensated}
    except Exception as e:
        logger.exception("Error in reconcile_provisioning_phones_task")
        return {"status": "error", "message": str(e)}


@broker.task(schedule=[{"cron": "*/30 * * * *"}])  # every 30 minutes
async def reconcile_pending_revives_task() -> dict[str, Any]:
    # Safety net for the revive task enqueue: if the broker was unreachable
    # at the moment a credit committed, ``revive_workspace_suspended_phones_task``
    # never enqueued and the workspace ends up with positive balance AND
    # SUSPENDED phones. Mirrors ``reconcile_cancelled_workspaces_task``.
    from src.services.phone_number import PhoneNumberService

    try:
        async with db_context() as db:
            result = await db.execute(
                select(Subscription.workspace_id)
                .join(PhoneNumber, PhoneNumber.workspace_id == Subscription.workspace_id)
                .where(
                    Subscription.credit_balance > 0,
                    PhoneNumber.source.in_(_BILLABLE_RENTED_SOURCES),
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
            logger.warning("Reconciled %d workspaces with stale SUSPENDED phones", revived_workspaces)
        return {"status": "success", "revived_workspaces": revived_workspaces}
    except Exception as e:
        logger.exception("Error in reconcile_pending_revives_task")
        return {"status": "error", "message": str(e)}


@broker.task(schedule=[{"cron": "30 5 * * *"}])  # daily at 05:30 UTC
async def reconcile_voximplant_orphans_task() -> dict[str, Any]:
    # Closes the only remaining money-loss hole in the rental saga: if
    # ``AttachPhoneNumber`` succeeded server-side but the response was
    # lost, Voximplant rents us a number with no matching DB row. Listed
    # daily, deactivated. PROVISIONING rows are excluded from the orphan
    # set because they're either mid-saga or being handled by
    # ``reconcile_provisioning_phones_task``.
    try:
        deactivated = 0
        async with db_context() as db:
            known = await db.execute(
                select(PhoneNumber.sip_provider_resource_id).where(
                    PhoneNumber.source.in_(_BILLABLE_RENTED_SOURCES),
                    PhoneNumber.sip_provider_resource_id.is_not(None),
                    PhoneNumber.status != PhoneNumberStatusEnum.RELEASED,
                )
            )
            known_ids = {row[0] for row in known.all()}

        # Voximplant covers RU/KZ/BY under the master account; one rental
        # manager surfaces them all via ``GetPhoneNumbers``.
        manager = get_rental_manager("RU")
        owned = await manager.list_owned()

        for attached in owned:
            if attached.provider_resource_id in known_ids:
                continue
            try:
                await manager.deactivate(attached)
            except Exception as e:
                logger.warning(
                    "Failed to deactivate orphan Voximplant number %s: %s",
                    attached.provider_resource_id,
                    e,
                )
                continue
            logger.warning(
                "Deactivated orphan Voximplant number %s (%s) — no matching DB row",
                attached.provider_resource_id,
                attached.e164_number,
            )
            deactivated += 1

        return {"status": "success", "deactivated": deactivated}
    except Exception as e:
        logger.exception("Error in reconcile_voximplant_orphans_task")
        return {"status": "error", "message": str(e)}
