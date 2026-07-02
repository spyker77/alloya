import logging
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from src.config import CONFIG
from src.enums.billing import BillingIntervalEnum, PaymentStatusEnum, SubscriptionStatusEnum
from src.enums.common import TaskSkipReasonEnum
from src.enums.notification import NotificationEventEnum
from src.infrastructure.db import db_context
from src.infrastructure.payments.base import WIRE_PROVIDERS
from src.infrastructure.payments.factory import create_payment_provider
from src.integrations.crypto import get_default_crypto
from src.models.billing import BillingPlan, LegalEntityProfile, Payment, PaymentMethod, Subscription
from src.services.invoice import InvoiceService
from src.services.payment import PaymentService
from src.services.workspace import get_workspace_owner
from src.taskiq.tasks.billing import release_workspace_phones_task
from src.taskiq.tasks.notification import dispatch_notification_task
from src.utils.billing_dates import next_billing_date
from src.utils.currency import format_amount
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

RETRY_DELAYS_DAYS = [1, 3, 5, 7]

WIRE_RENEWAL_GRACE_DAYS = 14  # matches T-API invoice dueDate


def _build_dunning_payload(
    plan: BillingPlan,
    amount_minor: int,
    retry_count: int,
    next_retry_at: datetime | None,
    error: str | None,
) -> tuple[str, str]:
    attempts_remaining = max(len(RETRY_DELAYS_DAYS) - retry_count, 0)
    next_retry_str = next_retry_at.strftime("%d.%m.%Y") if next_retry_at else "—"
    reason = f" ({error})" if error else ""
    subject = "Платёж не прошёл — продление подписки"
    body_text = (
        f"Не удалось списать {format_amount(amount_minor, plan.currency)} "
        f"за подписку «{plan.name}»{reason}.\n"
        f"Следующая попытка — {next_retry_str}. "
        f"Осталось попыток: {attempts_remaining}.\n\n"
        "Пожалуйста, проверьте платёжный метод в настройках биллинга, "
        "иначе подписка будет автоматически отменена."
    )
    return subject, body_text


def _build_cancellation_payload(plan: BillingPlan, retry_count: int) -> tuple[str, str]:
    subject = "Подписка отменена — платежи не прошли"
    body_text = (
        f"Подписка «{plan.name}» отменена после {retry_count} неудачных попыток "
        "списания.\n\n"
        "Чтобы возобновить обслуживание, оформите подписку заново "
        "и обновите платёжный метод в настройках биллинга."
    )
    return subject, body_text


def _billing_link() -> str:
    return f"{CONFIG.PUBLIC_BASE_URL}/dashboard/billing"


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
            subscription.credit_balance -= credit_applied
            subscription.current_period_start = subscription.current_period_end
            subscription.current_period_end = next_billing_date(
                subscription.billing_anchor_day,
                subscription.current_period_end,
                subscription.billing_interval,
            )
            subscription.period_debit_minor = 0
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
            subscription.status = SubscriptionStatusEnum.PAST_DUE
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
            subscription.retry_count += 1
            if subscription.retry_count <= len(RETRY_DELAYS_DAYS):
                subscription.next_retry_at = utcnow() + timedelta(days=RETRY_DELAYS_DAYS[subscription.retry_count - 1])
                logger.warning(
                    f"Wire renewal {sub_id} failed (attempt {subscription.retry_count}/{len(RETRY_DELAYS_DAYS)}): {e}"
                )
            else:
                subscription.status = SubscriptionStatusEnum.CANCELLED
                subscription.cancelled_at = utcnow()
                subscription.next_retry_at = None
                wire_auto_cancelled = True
                logger.warning(f"Wire renewal {sub_id} auto-cancelled after {subscription.retry_count} attempts")
            await db.commit()
        if wire_auto_cancelled:
            await release_workspace_phones_task.kiq(str(workspace_id))  # matches the card-path cancel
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
        f"Выставлен счёт № {invoice_number} на сумму {format_amount(charge_amount, plan_currency)}. "
        f"Оплатите его в течение {WIRE_RENEWAL_GRACE_DAYS} календарных дней с расчётного счёта "
        f"вашей организации — подписка активируется автоматически после поступления средств."
        f"{pdf_line}"
    )
    await _notify_billing_event(owner_id, NotificationEventEnum.BILLING_PAST_DUE, subject, body_text)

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
            workspace_id = subscription.workspace_id
            subscription.status = SubscriptionStatusEnum.CANCELLED
            await db.commit()
            await release_workspace_phones_task.kiq(str(workspace_id))
            logger.info(f"Subscription {sub_id} cancelled at period end")
            return {"status": "cancelled"}

        plan = subscription.plan
        base_price = (
            plan.yearly_price if subscription.billing_interval == BillingIntervalEnum.YEARLY else plan.monthly_price
        )
        total_due = base_price
        credit_applied = min(subscription.credit_balance, total_due)
        charge_amount = total_due - credit_applied

        owner = await get_workspace_owner(db, subscription.workspace_id)
        owner_id = owner.id if owner else None
        owner_email = owner.email if owner else ""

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
            provider_enum = subscription.payment_provider
            plan_name = plan.name
            plan_currency = plan.currency

            if charge_amount > 0:
                # Lock the payment method against concurrent deletion before charge_token().
                pm_result = await db.execute(
                    select(PaymentMethod)
                    .where(
                        PaymentMethod.workspace_id == subscription.workspace_id,
                        PaymentMethod.payment_provider == subscription.payment_provider,
                        PaymentMethod.is_default,
                    )
                    .with_for_update()
                )
                payment_method = pm_result.scalar_one_or_none()
                if not payment_method:
                    subscription.status = SubscriptionStatusEnum.PAST_DUE
                    await db.commit()
                    logger.warning(f"No payment method for subscription {sub_id}, marking past_due")
                    no_payment_method = True
                else:
                    payment = Payment(
                        workspace_id=subscription.workspace_id,
                        subscription_id=subscription.id,
                        amount=charge_amount,
                        currency=plan.currency,
                        status=PaymentStatusEnum.PENDING,
                        payment_provider=subscription.payment_provider,
                        description=f"Renewal: {plan.name}",
                    )
                    db.add(payment)
                    await db.flush()
                    payment_id = payment.id
                    # Plaintext token lives only on the stack, through the charge_token() call.
                    provider_token = get_default_crypto().decrypt_string(
                        payment_method.provider_token_encrypted,
                        payment_method.encryption_key_version,
                    )
                    await db.commit()  # reserve done — locks released, PENDING payment is the mutex
            else:
                # Fully covered by credit — no bank IO, so finish the renewal in this txn.
                subscription.status = SubscriptionStatusEnum.ACTIVE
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
                invoice = await InvoiceService(db).create_renewal_invoice(
                    subscription=subscription,
                    plan=plan,
                    period_start=new_period_start,
                    period_end=new_period_end,
                    payment_id=None,
                    credit_balance=credit_applied,
                )
                if credit_applied > 0:
                    subscription.credit_balance -= credit_applied
                await db.commit()
                logger.info(f"Subscription {sub_id} renewed via credit, invoice {invoice.number}")
                return {"status": "renewed", "payment_id": None, "invoice_number": invoice.number}

    if is_wire:
        return await process_wire_renewal(sub_id)

    if no_payment_method:
        subject = "Не найден платёжный метод — подписка приостановлена"
        body_text = (
            f"Для подписки «{plan_name}» не найден сохранённый платёжный метод.\n\n"
            "Добавьте карту в настройках биллинга, чтобы восстановить обслуживание — "
            "иначе подписка будет автоматически отменена."
        )
        await _notify_billing_event(owner_id, NotificationEventEnum.BILLING_PAST_DUE, subject, body_text)
        return {"status": "past_due", "reason": "no_payment_method"}

    provider = create_payment_provider(provider_enum)
    charge_result = await provider.charge_token(
        token=provider_token,
        amount=charge_amount,
        currency=plan_currency.value,
        order_id=str(payment_id),
        description=f"Alloya — {plan_name} renewal",
        customer_email=owner_email,
    )

    async with db_context() as db:
        subscription = (
            await db.execute(
                select(Subscription)
                .options(selectinload(Subscription.plan))
                .where(Subscription.id == sub_id)
                .with_for_update()
            )
        ).scalar_one()
        plan = subscription.plan
        payment = (await db.execute(select(Payment).where(Payment.id == payment_id).with_for_update())).scalar_one()

        if charge_result.success:
            payment.status = PaymentStatusEnum.SUCCEEDED
            payment.provider_transaction_id = charge_result.provider_transaction_id
            payment.paid_at = utcnow()

            subscription.status = SubscriptionStatusEnum.ACTIVE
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

            invoice = await InvoiceService(db).create_renewal_invoice(
                subscription=subscription,
                plan=plan,
                period_start=new_period_start,
                period_end=new_period_end,
                payment_id=payment_id,
                credit_balance=credit_applied,
            )
            if credit_applied > 0:
                subscription.credit_balance -= credit_applied
            invoice_number = invoice.number
            await db.commit()
            logger.info(f"Subscription {sub_id} renewed successfully, invoice {invoice_number}")
            return {"status": "renewed", "payment_id": str(payment_id), "invoice_number": invoice_number}

        # Charge failed — mark FAILED, push the subscription to PAST_DUE, retry or auto-cancel.
        payment.status = PaymentStatusEnum.FAILED
        payment.provider_data = {**(payment.provider_data or {}), "error": charge_result.error}
        subscription.status = SubscriptionStatusEnum.PAST_DUE
        subscription.retry_count += 1

        auto_cancelled = False
        if subscription.retry_count <= len(RETRY_DELAYS_DAYS):
            subscription.next_retry_at = utcnow() + timedelta(days=RETRY_DELAYS_DAYS[subscription.retry_count - 1])
            logger.warning(
                f"Subscription {sub_id} renewal failed (attempt {subscription.retry_count}/"
                f"{len(RETRY_DELAYS_DAYS)}), next retry at {subscription.next_retry_at}: {charge_result.error}"
            )
        else:
            subscription.status = SubscriptionStatusEnum.CANCELLED
            subscription.cancelled_at = utcnow()
            subscription.next_retry_at = None
            auto_cancelled = True
            logger.warning(
                f"Subscription {sub_id} auto-cancelled after {subscription.retry_count} failed renewal attempts"
            )

        # Snapshot before commit — don't touch ORM after the session commits.
        retry_count_snapshot = subscription.retry_count
        next_retry_snapshot = subscription.next_retry_at
        workspace_id_snapshot = subscription.workspace_id
        await db.commit()

    if auto_cancelled:
        await release_workspace_phones_task.kiq(str(workspace_id_snapshot))
        subject, body_text = _build_cancellation_payload(plan=plan, retry_count=retry_count_snapshot)
        await _notify_billing_event(owner_id, NotificationEventEnum.BILLING_CANCELLED, subject, body_text)
    else:
        subject, body_text = _build_dunning_payload(
            plan=plan,
            amount_minor=charge_amount,
            retry_count=retry_count_snapshot,
            next_retry_at=next_retry_snapshot,
            error=charge_result.error,
        )
        await _notify_billing_event(owner_id, NotificationEventEnum.BILLING_PAST_DUE, subject, body_text)

    return {"status": "failed", "error": charge_result.error, "retry_count": retry_count_snapshot}
