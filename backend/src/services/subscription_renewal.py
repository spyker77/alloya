import logging
from datetime import timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from src.config import CONFIG
from src.enums.billing import BillingIntervalEnum, PaymentStatusEnum, SubscriptionStatusEnum
from src.enums.common import TaskSkipReasonEnum, WorkspaceRoleEnum
from src.enums.notification import NotificationEventEnum
from src.infrastructure.db import db_context
from src.infrastructure.payments import create_payment_provider
from src.integrations.crypto import get_default_crypto
from src.models.billing import BillingPlan, Payment, PaymentMethod, Subscription
from src.models.user import User
from src.services.invoice import InvoiceService
from src.utils.billing_dates import next_billing_date
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

# Exponential backoff for dunning retries (days between attempts before auto-cancel).
_RETRY_DELAYS_DAYS = [1, 3, 5, 7]


async def get_workspace_owner(db, workspace_id: UUID) -> User | None:
    result = await db.execute(
        select(User).where(
            User.workspace_id == workspace_id,
            User.workspace_role == WorkspaceRoleEnum.OWNER,
            User.is_active == True,
        )
    )
    return result.scalar_one_or_none()


async def get_workspace_owner_email(db, workspace_id: UUID) -> str:
    owner = await get_workspace_owner(db, workspace_id)
    return owner.email if owner else ""


def _format_rubles(kopecks: int) -> str:
    rubles = kopecks / 100
    if rubles == int(rubles):
        return f"{int(rubles)} ₽"
    return f"{rubles:.2f} ₽"


def _build_dunning_payload(
    *,
    plan: BillingPlan,
    amount_minor: int,
    retry_count: int,
    next_retry_at,
    error: str | None,
) -> tuple[str, str]:
    attempts_remaining = max(len(_RETRY_DELAYS_DAYS) - retry_count, 0)
    next_retry_str = next_retry_at.strftime("%d.%m.%Y") if next_retry_at else "—"
    reason = f" ({error})" if error else ""
    subject = "Платёж не прошёл — продление подписки"
    body_text = (
        f"Не удалось списать {_format_rubles(amount_minor)} "
        f"за подписку «{plan.name}»{reason}.\n"
        f"Следующая попытка — {next_retry_str}. "
        f"Осталось попыток: {attempts_remaining}.\n\n"
        "Пожалуйста, проверьте платёжный метод в настройках биллинга, "
        "иначе подписка будет автоматически отменена."
    )
    return subject, body_text


def _build_cancellation_payload(*, plan: BillingPlan, retry_count: int) -> tuple[str, str]:
    subject = "Подписка отменена — платежи не прошли"
    body_text = (
        f"Подписка «{plan.name}» отменена после {retry_count} неудачных попыток "
        "списания.\n\n"
        "Чтобы возобновить обслуживание, оформите подписку заново "
        "и обновите платёжный метод в настройках биллинга."
    )
    return subject, body_text


def _billing_link() -> str | None:
    base_url = CONFIG.ALLOWED_ORIGINS[0] if CONFIG.ALLOWED_ORIGINS else ""
    return f"{base_url}/dashboard/billing" if base_url else None


async def _notify_billing_event(
    owner: User | None,
    *,
    event: NotificationEventEnum,
    subject: str,
    body_text: str,
) -> None:
    # Best-effort — broker failure never blocks billing.
    if owner is None:
        logger.warning("dunning_notification_skipped_no_owner: event=%s", event.value)
        return

    from src.taskiq.tasks.notification import dispatch_notification_task

    try:
        await dispatch_notification_task.kiq(
            user_id=str(owner.id),
            event=event.value,
            subject=subject,
            body_text=body_text,
            link=_billing_link(),
        )
    except Exception as exc:
        logger.warning(
            "dunning_notification_enqueue_failed: event=%s user=%s err=%s",
            event.value,
            owner.id,
            exc,
        )


async def process_subscription_renewal(subscription_id: str) -> dict:
    # Charges saved card; credit_balance offsets first. Overage was already paid pay-as-you-go.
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
            logger.warning("Subscription %s not found for renewal", sub_id)
            return {"status": "not_found"}

        if subscription.status not in (SubscriptionStatusEnum.ACTIVE, SubscriptionStatusEnum.PAST_DUE):
            logger.info("Subscription %s is %s, skipping renewal", sub_id, subscription.status.value)
            return {"status": "skipped", "reason": subscription.status.value}

        if subscription.cancel_at_period_end and subscription.status == SubscriptionStatusEnum.ACTIVE:
            workspace_id = subscription.workspace_id
            subscription.status = SubscriptionStatusEnum.CANCELLED
            await db.commit()
            from src.taskiq.tasks.billing import release_workspace_phones_task

            await release_workspace_phones_task.kiq(str(workspace_id))
            logger.info("Subscription %s cancelled at period end", sub_id)
            return {"status": "cancelled"}

        plan = subscription.plan
        base_price = (
            plan.yearly_price if subscription.billing_interval == BillingIntervalEnum.YEARLY else plan.monthly_price
        )
        total_due = base_price
        credit_applied = min(subscription.credit_balance, total_due)
        charge_amount = total_due - credit_applied

        owner = await get_workspace_owner(db, subscription.workspace_id)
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
            logger.info("Renewal payment already exists for subscription %s, skipping", sub_id)
            return {"status": "skipped", "reason": TaskSkipReasonEnum.ALREADY_PROCESSED}

        payment: Payment | None = None

        if charge_amount > 0:
            # Lock the payment method against concurrent deletion before charge_token().
            pm_result = await db.execute(
                select(PaymentMethod)
                .where(
                    PaymentMethod.workspace_id == subscription.workspace_id,
                    PaymentMethod.payment_provider == subscription.payment_provider,
                    PaymentMethod.is_default == True,
                )
                .with_for_update()
            )
            payment_method = pm_result.scalar_one_or_none()
            if not payment_method:
                subscription.status = SubscriptionStatusEnum.PAST_DUE
                await db.commit()
                logger.warning("No payment method for subscription %s, marking past_due", sub_id)

                subject = "Не найден платёжный метод — подписка приостановлена"
                body_text = (
                    f"Для подписки «{plan.name}» не найден сохранённый платёжный метод.\n\n"
                    "Добавьте карту в настройках биллинга, чтобы восстановить обслуживание — "
                    "иначе подписка будет автоматически отменена."
                )
                await _notify_billing_event(
                    owner,
                    event=NotificationEventEnum.BILLING_PAST_DUE,
                    subject=subject,
                    body_text=body_text,
                )

                return {"status": "past_due", "reason": "no_payment_method"}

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

            provider = create_payment_provider(subscription.payment_provider)
            # Plaintext token lives only on the stack for the duration of charge_token().
            crypto = get_default_crypto()
            provider_token = crypto.decrypt_string(
                payment_method.provider_token_encrypted,
                payment_method.encryption_key_version,
            )
            charge_result = await provider.charge_token(
                token=provider_token,
                amount=charge_amount,
                currency=plan.currency.value,
                order_id=str(payment.id),
                description=f"Alloya — {plan.name} renewal",
                customer_email=owner_email,
            )

            if not charge_result.success:
                payment.status = PaymentStatusEnum.FAILED
                payment.provider_data = {"error": charge_result.error}
                subscription.status = SubscriptionStatusEnum.PAST_DUE
                subscription.retry_count += 1

                auto_cancelled = False
                if subscription.retry_count <= len(_RETRY_DELAYS_DAYS):
                    subscription.next_retry_at = utcnow() + timedelta(
                        days=_RETRY_DELAYS_DAYS[subscription.retry_count - 1]
                    )
                    logger.warning(
                        "Subscription %s renewal failed (attempt %d/%d), next retry at %s: %s",
                        sub_id,
                        subscription.retry_count,
                        len(_RETRY_DELAYS_DAYS),
                        subscription.next_retry_at,
                        charge_result.error,
                    )
                else:
                    subscription.status = SubscriptionStatusEnum.CANCELLED
                    subscription.cancelled_at = utcnow()
                    subscription.next_retry_at = None
                    auto_cancelled = True
                    workspace_id_for_release = subscription.workspace_id
                    logger.warning(
                        "Subscription %s auto-cancelled after %d failed renewal attempts",
                        sub_id,
                        subscription.retry_count,
                    )

                # Snapshot before commit — don't touch ORM after the session commits.
                retry_count_snapshot = subscription.retry_count
                next_retry_snapshot = subscription.next_retry_at

                await db.commit()

                # Dispatch AFTER commit so we never notify about a rolled-back state.
                if auto_cancelled:
                    from src.taskiq.tasks.billing import release_workspace_phones_task

                    await release_workspace_phones_task.kiq(str(workspace_id_for_release))
                    subject, body_text = _build_cancellation_payload(
                        plan=plan,
                        retry_count=retry_count_snapshot,
                    )
                    await _notify_billing_event(
                        owner,
                        event=NotificationEventEnum.BILLING_CANCELLED,
                        subject=subject,
                        body_text=body_text,
                    )
                else:
                    subject, body_text = _build_dunning_payload(
                        plan=plan,
                        amount_minor=charge_amount,
                        retry_count=retry_count_snapshot,
                        next_retry_at=next_retry_snapshot,
                        error=charge_result.error,
                    )
                    await _notify_billing_event(
                        owner,
                        event=NotificationEventEnum.BILLING_PAST_DUE,
                        subject=subject,
                        body_text=body_text,
                    )

                return {
                    "status": "failed",
                    "error": charge_result.error,
                    "retry_count": retry_count_snapshot,
                }

            payment.status = PaymentStatusEnum.SUCCEEDED
            payment.provider_transaction_id = charge_result.provider_transaction_id
            payment.paid_at = utcnow()

        subscription.status = SubscriptionStatusEnum.ACTIVE
        subscription.retry_count = 0
        subscription.next_retry_at = None

        # New period starts where old one ends — no gaps/overlaps if task fires a few hours late.
        new_period_start = subscription.current_period_end
        new_period_end = next_billing_date(
            subscription.billing_anchor_day,
            subscription.current_period_end,
            subscription.billing_interval,
        )
        subscription.current_period_start = new_period_start
        subscription.current_period_end = new_period_end
        # Reset spend-cap counter — the new period starts at zero.
        subscription.period_debit_minor = 0

        invoice_service = InvoiceService(db)
        invoice = await invoice_service.create_renewal_invoice(
            subscription=subscription,
            plan=plan,
            period_start=new_period_start,
            period_end=new_period_end,
            payment_id=payment.id if payment else None,
            credit_balance=credit_applied,
        )

        if credit_applied > 0:
            subscription.credit_balance -= credit_applied

        await db.commit()
        logger.info("Subscription %s renewed successfully, invoice %s", sub_id, invoice.number)
        return {
            "status": "renewed",
            "payment_id": str(payment.id) if payment else None,
            "invoice_number": invoice.number,
        }
