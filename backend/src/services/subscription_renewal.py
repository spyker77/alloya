import logging
from datetime import timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from src.config import CONFIG
from src.enums.billing import BalanceReasonEnum, BillingIntervalEnum, PaymentStatusEnum, SubscriptionStatusEnum
from src.enums.common import TaskSkipReasonEnum
from src.enums.notification import NotificationEventEnum
from src.infrastructure.db import db_context
from src.infrastructure.payments.base import WIRE_PROVIDERS
from src.models.billing import LegalEntityProfile, Payment, Subscription
from src.models.phone_number import PhoneNumber
from src.services.billing import is_paid_through, is_renewal_due
from src.services.invoice import InvoiceService
from src.services.ledger import apply_balance_delta
from src.services.payment import PaymentService
from src.services.phone_number import PhoneNumberService, publish_phone_statuses
from src.services.subscription_state import transition
from src.services.workspace import get_workspace_owner
from src.taskiq.tasks.notification import dispatch_notification_task
from src.utils.billing_dates import next_billing_date
from src.utils.currency import format_amount
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

RETRY_DELAYS_DAYS = [1, 3, 5, 7]

WIRE_RENEWAL_GRACE_DAYS = 14  # matches T-API invoice dueDate


def _billing_link() -> str:
    return CONFIG.BILLING_URL


async def _notify_billing_event(
    owner_id: UUID | None,
    event: NotificationEventEnum,
    subject: str,
    body_text: str,
) -> None:
    # Best-effort — broker failure never blocks billing.
    if owner_id is None:
        logger.warning(f"dunning_notification_skipped_no_owner: event={event.value}")
        return

    try:
        await dispatch_notification_task.kiq(
            user_id=str(owner_id),
            event=event.value,
            subject=subject,
            body_text=body_text,
            link=_billing_link(),
        )
    except Exception as e:
        logger.warning(f"dunning_notification_enqueue_failed: event={event.value} user={owner_id} err={e}")


async def process_wire_renewal(sub_id: UUID) -> dict:
    async with db_context() as db:
        result = await db.execute(
            select(Subscription)
            .options(selectinload(Subscription.plan))
            .where(Subscription.id == sub_id)
            .with_for_update()
        )
        subscription = result.scalar_one_or_none()
        if subscription is None:
            logger.warning(f"Subscription {sub_id} not found for wire renewal")
            return {"status": "not_found"}

        plan = subscription.plan
        base_price = (
            plan.yearly_price if subscription.billing_interval == BillingIntervalEnum.YEARLY else plan.monthly_price
        )
        credit_applied = min(subscription.credit_balance, base_price)
        charge_amount = base_price - credit_applied

        if charge_amount <= 0:
            await apply_balance_delta(
                db,
                subscription,
                -credit_applied,
                BalanceReasonEnum.RENEWAL_CHARGE,
                {"subscription_id": str(sub_id)},
            )
            transition(subscription, SubscriptionStatusEnum.ACTIVE, "wire renewal covered by credit")
            subscription.current_period_start = subscription.current_period_end
            subscription.current_period_end = next_billing_date(
                subscription.billing_anchor_day,
                subscription.current_period_end,
                subscription.billing_interval,
            )
            subscription.period_debit_minor = 0
            subscription.period_bundle_seconds_used = 0
            subscription.retry_count = 0
            subscription.next_retry_at = None
            await db.commit()
            logger.info(f"Wire renewal {sub_id}: fully covered by credit, period advanced")
            return {"status": "wire_renewed_via_credit", "credit_applied": credit_applied}

        owner = await get_workspace_owner(db, subscription.workspace_id)
        owner_id = owner.id if owner else None
        workspace_id = subscription.workspace_id
        plan_id = subscription.plan_id
        plan_name = plan.name
        plan_currency = plan.currency
        billing_interval = subscription.billing_interval

        profile = (
            await db.execute(select(LegalEntityProfile).where(LegalEntityProfile.workspace_id == workspace_id))
        ).scalar_one_or_none()
        profile_missing = profile is None
        if profile_missing:
            transition(subscription, SubscriptionStatusEnum.PAST_DUE, "wire renewal: no legal entity profile")
            await db.commit()

    if profile_missing:
        subject = "Не заполнены реквизиты — продление подписки невозможно"
        body_text = (
            f"Чтобы продлить подписку «{plan_name}» по безналу, заполните реквизиты юр. лица "
            f"в личном кабинете. Без этих данных мы не можем выставить счёт."
        )
        await _notify_billing_event(owner_id, NotificationEventEnum.BILLING_PAST_DUE, subject, body_text)
        logger.warning(f"Wire renewal {sub_id}: no legal entity profile, marked PAST_DUE")
        return {"status": "past_due", "reason": "no_legal_profile"}

    try:
        async with db_context() as db:
            new_payment = await PaymentService(db).create_invoice_for_subscription(
                workspace_id=workspace_id,
                plan_id=plan_id,
                billing_interval=billing_interval,
                is_renewal=True,
                subscription_id=sub_id,
            )
            payment_id = new_payment.id
            invoice_number = (new_payment.provider_data or {}).get(
                "invoice_number", new_payment.provider_transaction_id
            )
            pdf_url = (new_payment.provider_data or {}).get("pdf_url")
    except ValueError as e:
        wire_auto_cancelled = False
        async with db_context() as db:
            subscription = (
                await db.execute(select(Subscription).where(Subscription.id == sub_id).with_for_update())
            ).scalar_one()
            released: list[PhoneNumber] = []
            subscription.retry_count += 1
            if subscription.retry_count <= len(RETRY_DELAYS_DAYS):
                subscription.next_retry_at = utcnow() + timedelta(days=RETRY_DELAYS_DAYS[subscription.retry_count - 1])
                logger.warning(
                    f"Wire renewal {sub_id} failed (attempt {subscription.retry_count}/{len(RETRY_DELAYS_DAYS)}): {e}"
                )
            else:
                transition(subscription, SubscriptionStatusEnum.CANCELLED, "wire renewal exhausted retries")
                subscription.cancelled_at = utcnow()
                subscription.next_retry_at = None
                wire_auto_cancelled = True
                released = await PhoneNumberService(db).release_workspace_rented_phones(workspace_id)
                logger.warning(f"Wire renewal {sub_id} auto-cancelled after {subscription.retry_count} attempts")
            await db.commit()
        if wire_auto_cancelled:
            await publish_phone_statuses(workspace_id, released)
        return {"status": "failed", "reason": "t_api_error", "error": str(e)}

    if invoice_number is None:
        logger.info(f"Wire renewal {sub_id}: concurrent invoice in flight, skipping")
        return {"status": "skipped", "reason": "concurrent_invoice_in_flight"}

    async with db_context() as db:
        subscription = (
            await db.execute(select(Subscription).where(Subscription.id == sub_id).with_for_update())
        ).scalar_one()
        subscription.retry_count = 0
        subscription.next_retry_at = utcnow() + timedelta(days=WIRE_RENEWAL_GRACE_DAYS)
        grace_until = subscription.next_retry_at
        await db.commit()

    pdf_line = f"\n\nPDF-счёт: {pdf_url}" if pdf_url else ""
    subject = "Выставлен счёт на продление подписки"
    body_text = (
        f"Подписка «{plan_name}» продлевается на следующий период. "
        f"Выставлен счёт № {invoice_number} на сумму {format_amount(base_price, plan_currency)}. "
        f"Оплатите его в течение {WIRE_RENEWAL_GRACE_DAYS} календарных дней с расчётного счёта "
        f"вашей организации — подписка активируется автоматически после поступления средств."
        f"{pdf_line}"
    )
    await _notify_billing_event(owner_id, NotificationEventEnum.BILLING_INVOICE_ISSUED, subject, body_text)

    logger.info(
        f"Wire renewal {sub_id}: invoice issued (payment={payment_id}, number={invoice_number}, "
        f"grace_until={grace_until})"
    )
    return {
        "status": "wire_invoice_issued",
        "payment_id": str(payment_id),
        "invoice_number": invoice_number,
        "grace_until": grace_until.isoformat() if grace_until else None,
    }


async def process_subscription_renewal(subscription_id: str) -> dict:
    sub_id = UUID(subscription_id)

    async with db_context() as db:
        result = await db.execute(
            select(Subscription)
            .options(selectinload(Subscription.plan))
            .where(Subscription.id == sub_id)
            .with_for_update()
        )
        subscription = result.scalar_one_or_none()

        if not subscription:
            logger.warning(f"Subscription {sub_id} not found for renewal")
            return {"status": "not_found"}

        if subscription.status not in (SubscriptionStatusEnum.ACTIVE, SubscriptionStatusEnum.PAST_DUE):
            logger.info(f"Subscription {sub_id} is {subscription.status.value}, skipping renewal")
            return {"status": "skipped", "reason": subscription.status.value}

        if subscription.cancel_at_period_end and subscription.status == SubscriptionStatusEnum.ACTIVE:
            if subscription.current_period_end is not None and utcnow() < subscription.current_period_end:
                logger.info(f"Subscription {sub_id} cancels at period end, not yet reached — holding")
                return {"status": "skipped", "reason": "cancel_pending_period_end"}
            workspace_id = subscription.workspace_id
            transition(subscription, SubscriptionStatusEnum.CANCELLED, "cancelled at period end")
            released = await PhoneNumberService(db).release_workspace_rented_phones(workspace_id)
            await db.commit()
            await publish_phone_statuses(workspace_id, released)
            logger.info(f"Subscription {sub_id} cancelled at period end")
            return {"status": "cancelled"}

        if not is_renewal_due(subscription, utcnow()):
            logger.info(f"Subscription {sub_id} not due (period_end={subscription.current_period_end}), skipping")
            return {"status": "skipped", "reason": "not_due"}

        plan = subscription.plan
        base_price = (
            plan.yearly_price if subscription.billing_interval == BillingIntervalEnum.YEARLY else plan.monthly_price
        )
        total_due = base_price
        credit_applied = min(subscription.credit_balance, total_due)
        charge_amount = total_due - credit_applied

        owner = await get_workspace_owner(db, subscription.workspace_id)
        owner_id = owner.id if owner else None

        # Idempotency guard against concurrent renewal tasks.
        existing_payment = await db.execute(
            select(Payment)
            .where(
                Payment.subscription_id == subscription.id,
                Payment.status.in_([PaymentStatusEnum.PENDING, PaymentStatusEnum.SUCCEEDED]),
                Payment.created_at >= subscription.current_period_start,
            )
            .with_for_update()
        )
        if existing_payment.scalar_one_or_none():
            logger.info(f"Renewal payment already exists for subscription {sub_id}, skipping")
            return {"status": "skipped", "reason": TaskSkipReasonEnum.ALREADY_PROCESSED}

        is_wire = subscription.payment_provider in WIRE_PROVIDERS
        no_payment_method = False
        if is_wire:
            pass
        else:
            plan_name = plan.name

            if charge_amount > 0:
                if is_paid_through(subscription):
                    logger.info(f"Card renewal for subscription {sub_id} awaits the provider charge")
                    return {"status": "skipped", "reason": "awaiting_provider_charge"}

                transition(subscription, SubscriptionStatusEnum.PAST_DUE, "card renewal lapsed past grace")
                await db.commit()
                logger.warning(f"Card renewal for subscription {sub_id} lapsed past grace, marking past_due")
                no_payment_method = True
            else:
                # Fully covered by credit — no bank IO, so finish the renewal in this txn.
                transition(subscription, SubscriptionStatusEnum.ACTIVE, "renewed from credit balance")
                subscription.retry_count = 0
                subscription.next_retry_at = None
                new_period_start = subscription.current_period_end
                new_period_end = next_billing_date(
                    subscription.billing_anchor_day,
                    subscription.current_period_end,
                    subscription.billing_interval,
                )
                subscription.current_period_start = new_period_start
                subscription.current_period_end = new_period_end
                subscription.period_debit_minor = 0
                subscription.period_bundle_seconds_used = 0
                invoice = await InvoiceService(db).create_renewal_invoice(
                    subscription=subscription,
                    plan=plan,
                    period_start=new_period_start,
                    period_end=new_period_end,
                    payment_id=None,
                    credit_balance=credit_applied,
                )
                if credit_applied > 0:
                    await apply_balance_delta(
                        db,
                        subscription,
                        -credit_applied,
                        BalanceReasonEnum.RENEWAL_CHARGE,
                        {"subscription_id": str(sub_id)},
                    )
                await db.commit()
                logger.info(f"Subscription {sub_id} renewed via credit, invoice {invoice.number}")
                return {"status": "renewed", "payment_id": None, "invoice_number": invoice.number}

    if is_wire:
        return await process_wire_renewal(sub_id)

    if no_payment_method:
        subject = "Подписка не продлена — требуется оплата"
        body_text = (
            f"Автоматическое продление подписки «{plan_name}» не прошло. "
            "Пока оплата не поступит, звонки идут с баланса, а аренда номеров недоступна. "
            "Пополните баланс в личном кабинете, чтобы не прерывать обслуживание."
        )
        await _notify_billing_event(owner_id, NotificationEventEnum.BILLING_PAST_DUE, subject, body_text)
        return {"status": "past_due", "reason": "no_payment_method"}
