import logging
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import CONFIG
from src.enums.billing import (
    BillingIntervalEnum,
    EntitlementHoldReasonEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
)
from src.enums.common import CurrencyEnum, TaskSkipReasonEnum
from src.enums.notification import NotificationEventEnum
from src.infrastructure.db import db_context
from src.infrastructure.payments.base import WIRE_PROVIDERS, ChargeOutcome, WebhookEvent, WebhookEventType
from src.infrastructure.payments.factory import create_card_provider
from src.models.billing import Invoice, LegalEntityProfile, Payment, Subscription
from src.models.phone_number import PhoneNumber
from src.services.billing import is_paid_through, is_renewal_due, renewal_credit_applied, renewal_price
from src.services.billing_notifications import notify_billing_event
from src.services.financial_lock import lock_payment, lock_workspace_subscription
from src.services.financial_retention import refresh_archive_obligations
from src.services.payment import PaymentService
from src.services.payment_errors import PaymentRequestError, PaymentSetupPending
from src.services.payment_lifetime import UNKNOWN_OUTCOME_KEY, pending_can_still_settle
from src.services.payment_metadata import retain_financial_metadata
from src.services.payment_receipts import received_amount_expression
from src.services.phone_number import publish_phone_statuses
from src.services.plan_catalog import plan_display_name
from src.services.renewal_settlement import renewal_bounds, reserve_renewal_credit, settle_renewal_from_credit
from src.services.subscription_cancel import cancel_subscription, suspend_subscription
from src.services.subscription_period import renewal_window_opens_at
from src.services.subscription_state import (
    RETRY_DELAYS_DAYS,
    UNRESOLVED_CHARGE_HOLD,
    clear_entitlement_hold,
    dunning_exhausted,
    hold_entitlement,
    hold_until,
    note_unpaid_invoice,
    schedule_dunning_retry,
    schedule_provider_retry,
    termination_at,
    termination_due,
    transition,
)
from src.services.workspace import WorkspaceNotFound, get_workspace_owner
from src.utils.currency import format_amount
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


WIRE_RENEWAL_GRACE_DAYS = 14


@dataclass(frozen=True)
class CardChargeContext:
    sub_id: UUID
    workspace_id: UUID
    payment_id: UUID
    provider: PaymentProviderEnum
    token: str
    charge_amount: int
    currency: CurrencyEnum
    plan_name: str
    billing_interval: BillingIntervalEnum
    payer_phone: str | None


async def _lock_renewing_subscription(db: AsyncSession, sub_id: UUID) -> Subscription | None:
    workspace_id = (
        await db.execute(select(Subscription.workspace_id).where(Subscription.id == sub_id))
    ).scalar_one_or_none()
    if workspace_id is None:
        return None
    subscription = await lock_workspace_subscription(db, workspace_id)
    return subscription if subscription is not None and subscription.id == sub_id else None


async def _covering_payment(db: AsyncSession, subscription: Subscription) -> Payment | None:
    target_start = subscription.current_period_end or subscription.current_period_start
    still_pending = and_(Payment.status == PaymentStatusEnum.PENDING, pending_can_still_settle(utcnow()))
    return (
        await db.execute(
            select(Payment)
            .where(
                Payment.workspace_id == subscription.workspace_id,
                Payment.plan_id.is_not(None),
                or_(
                    and_(
                        Payment.subscription_id == subscription.id,
                        Payment.service_period_start == target_start,
                        or_(
                            still_pending,
                            and_(
                                Payment.status == PaymentStatusEnum.SUCCEEDED,
                                Payment.wallet_credit_minor < received_amount_expression(),
                                Invoice.payment_id == Payment.id,
                            ),
                        ),
                    ),
                    and_(
                        Payment.service_period_start.is_(None),
                        Payment.created_at >= renewal_window_opens_at(subscription),
                        or_(
                            still_pending,
                            and_(
                                Payment.status == PaymentStatusEnum.SUCCEEDED,
                                Payment.wallet_credit_minor < received_amount_expression(),
                            ),
                        ),
                    ),
                ),
            )
            .outerjoin(Invoice, Invoice.payment_id == Payment.id)
            .order_by(Payment.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def _wire_renewal_skip_reason(db: AsyncSession, subscription: Subscription) -> str | None:
    if subscription.status not in (SubscriptionStatusEnum.ACTIVE, SubscriptionStatusEnum.PAST_DUE):
        return subscription.status.value
    if subscription.cancel_at_period_end:
        return "cancel_pending_period_end"
    now = utcnow()
    if not is_renewal_due(subscription, now):
        return "not_due"
    if subscription.next_retry_at is not None and now < subscription.next_retry_at:
        return "retry_not_due"
    if await _covering_payment(db, subscription) is not None:
        return TaskSkipReasonEnum.ALREADY_PROCESSED
    return None


def _renewed_from_credit_body(plan_name: str, credit_applied: int, currency: CurrencyEnum) -> str:
    return (
        f"Подписка «{plan_name}» продлена на следующий период — "
        f"{format_amount(credit_applied, currency)} списано с баланса."
    )


async def _walk_retry_ladder(db: AsyncSession, subscription: Subscription, reason: str) -> list[PhoneNumber]:
    clear_entitlement_hold(subscription)
    if not is_paid_through(subscription):
        transition(subscription, SubscriptionStatusEnum.PAST_DUE, reason)
    if schedule_dunning_retry(subscription):
        logger.warning(
            f"Renewal for subscription {subscription.id} failed "
            f"(attempt {subscription.dunning_attempts}/{len(RETRY_DELAYS_DAYS)}): {reason}"
        )
        return []
    return await suspend_subscription(db, subscription, f"renewal exhausted retries: {reason}")


async def process_wire_renewal(sub_id: UUID) -> dict:
    async with db_context() as db:
        subscription = await _lock_renewing_subscription(db, sub_id)
        if subscription is None:
            logger.warning(f"Subscription {sub_id} not found for wire renewal")
            return {"status": "not_found"}

        skip_reason = await _wire_renewal_skip_reason(db, subscription)
        if skip_reason is not None:
            return {"status": "skipped", "reason": skip_reason}

        plan = subscription.plan
        base_price = renewal_price(subscription)
        credit_applied = renewal_credit_applied(subscription)
        charge_amount = base_price - credit_applied

        if charge_amount > 0 and dunning_exhausted(subscription):
            suspended = await suspend_subscription(db, subscription, "wire renewal: invoices went unpaid")
            workspace_id = subscription.workspace_id
            deadline = termination_at(subscription)
            await db.commit()
            await publish_phone_statuses(workspace_id, suspended)
            return {"status": "suspended", "reason": "unpaid_invoices", "terminates_at": deadline.isoformat()}

        if charge_amount <= 0:
            invoice = await settle_renewal_from_credit(db, subscription, plan, credit_applied)
            owner = await get_workspace_owner(db, subscription.workspace_id)
            plan_name = plan_display_name(plan)
            plan_currency = plan.currency
            await db.commit()
            await notify_billing_event(
                owner.id if owner else None,
                NotificationEventEnum.BILLING_RENEWED,
                "Подписка продлена",
                _renewed_from_credit_body(plan_name, credit_applied, plan_currency),
                link=CONFIG.BILLING_URL,
            )
            logger.info(f"Wire renewal {sub_id}: fully covered by credit, invoice {invoice.number}")
            return {"status": "wire_renewed_via_credit", "credit_applied": credit_applied}

        owner = await get_workspace_owner(db, subscription.workspace_id)
        owner_id = owner.id if owner else None
        workspace_id = subscription.workspace_id
        plan_id = subscription.plan_id
        plan_name = plan_display_name(plan)
        plan_currency = plan.currency
        billing_interval = subscription.billing_interval
        target_start = subscription.current_period_end or subscription.current_period_start

        profile = (
            await db.execute(select(LegalEntityProfile).where(LegalEntityProfile.workspace_id == workspace_id))
        ).scalar_one_or_none()
        profile_missing = profile is None or not profile.entity_name or not profile.tax_id or not profile.contact_email
        if profile_missing:
            released = await _walk_retry_ladder(db, subscription, "wire renewal: incomplete invoice details")
            suspended_now = subscription.access_suspended_at is not None
            await db.commit()

    if profile_missing:
        if released:
            await publish_phone_statuses(workspace_id, released)
        if suspended_now:
            return {"status": "suspended", "reason": "no_legal_profile"}
        subject = "Для продления подписки требуется оплата"
        body_text = (
            f"Чтобы продлить подписку «{plan_name}», пополните баланс картой или через СБП "
            f"до {format_amount(base_price, plan_currency)} — продление будет оплачено с баланса. "
            "Другой вариант — заполнить реквизиты для выставления счёта. "
            "До следующего напоминания обслуживание сохранится."
        )
        await notify_billing_event(
            owner_id,
            NotificationEventEnum.BILLING_PAST_DUE,
            subject,
            body_text,
            link=CONFIG.BILLING_URL,
        )
        logger.warning(f"Wire renewal {sub_id}: invoice details incomplete, payment action required")
        return {"status": "past_due", "reason": "no_legal_profile"}

    try:
        async with db_context() as db:
            subscription = await _lock_renewing_subscription(db, sub_id)
            if subscription is None:
                return {"status": "not_found"}
            if (
                (subscription.current_period_end or subscription.current_period_start) != target_start
                or subscription.plan_id != plan_id
                or subscription.billing_interval != billing_interval
                or dunning_exhausted(subscription)
            ):
                return {"status": "skipped", "reason": TaskSkipReasonEnum.ALREADY_PROCESSED}
            skip_reason = await _wire_renewal_skip_reason(db, subscription)
            if skip_reason is not None:
                return {"status": "skipped", "reason": skip_reason}
            new_payment = await PaymentService(db).create_invoice_for_subscription(
                workspace_id=workspace_id,
                plan_id=plan_id,
                billing_interval=billing_interval,
                is_renewal=True,
                subscription_id=sub_id,
            )
            payment_id = new_payment.id
            provider_reference = new_payment.provider_transaction_id
            invoice_number = (new_payment.provider_data or {}).get(
                "invoice_number",
                new_payment.provider_transaction_id,
            )
            pdf_url = (new_payment.provider_data or {}).get("pdf_url")
    except PaymentSetupPending:
        return {"status": "skipped", "reason": "concurrent_invoice_in_flight"}
    except WorkspaceNotFound:
        return {"status": "not_found"}
    except PaymentRequestError as exc:
        async with db_context() as db:
            subscription = await _lock_renewing_subscription(db, sub_id)
            if subscription is None:
                return {"status": "not_found"}
            if (
                (subscription.current_period_end or subscription.current_period_start) != target_start
                or subscription.plan_id != plan_id
                or subscription.billing_interval != billing_interval
                or subscription.cancel_at_period_end
                or subscription.status not in (SubscriptionStatusEnum.ACTIVE, SubscriptionStatusEnum.PAST_DUE)
                or (subscription.next_retry_at is not None and utcnow() < subscription.next_retry_at)
            ):
                return {"status": "skipped", "reason": TaskSkipReasonEnum.ALREADY_PROCESSED}
            if schedule_provider_retry(subscription):
                logger.warning(
                    f"Wire renewal {sub_id}: the bank API refused the invoice "
                    f"(attempt {subscription.retry_count}/{len(RETRY_DELAYS_DAYS)}): {exc.detail}"
                )
            else:
                transition(subscription, SubscriptionStatusEnum.PAST_DUE, "wire renewal: bank API kept failing")
                hold_until(subscription, utcnow() + timedelta(days=WIRE_RENEWAL_GRACE_DAYS))
                logger.error(
                    f"Wire renewal {sub_id}: the bank API failed {subscription.retry_count} times in a row — "
                    f"no invoice ever reached the customer, holding PAST_DUE for ops instead of cancelling"
                )
            await db.commit()
        return {"status": "failed", "reason": "t_api_error", "error": exc.detail}

    if provider_reference is None:
        logger.info(f"Wire renewal {sub_id}: concurrent invoice in flight, skipping")
        return {"status": "skipped", "reason": "concurrent_invoice_in_flight"}

    async with db_context() as db:
        payment = await lock_payment(db, payment_id)
        subscription = await _lock_renewing_subscription(db, sub_id)
        if payment is None or subscription is None:
            return {"status": "not_found"}
        if (
            payment.status != PaymentStatusEnum.PENDING
            or subscription.current_period_end != payment.service_period_start
            or subscription.plan_id != payment.plan_id
            or subscription.billing_interval != payment.billing_interval
            or subscription.cancel_at_period_end
            or subscription.status not in (SubscriptionStatusEnum.ACTIVE, SubscriptionStatusEnum.PAST_DUE)
            or (subscription.next_retry_at is not None and utcnow() < subscription.next_retry_at)
        ):
            return {"status": "skipped", "reason": TaskSkipReasonEnum.ALREADY_PROCESSED}
        note_unpaid_invoice(subscription, timedelta(days=WIRE_RENEWAL_GRACE_DAYS))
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
    await notify_billing_event(
        owner_id,
        NotificationEventEnum.BILLING_INVOICE_ISSUED,
        subject,
        body_text,
        link=CONFIG.BILLING_URL,
    )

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
        subscription = await _lock_renewing_subscription(db, sub_id)

        if not subscription:
            logger.warning(f"Subscription {sub_id} not found for renewal")
            return {"status": "not_found"}

        if subscription.status not in (SubscriptionStatusEnum.ACTIVE, SubscriptionStatusEnum.PAST_DUE):
            logger.info(f"Subscription {sub_id} is {subscription.status.value}, skipping renewal")
            return {"status": "skipped", "reason": subscription.status.value}

        if termination_due(subscription, utcnow()):
            workspace_id = subscription.workspace_id
            released = await cancel_subscription(db, subscription, "unpaid for the whole termination floor")
            await db.commit()
            await publish_phone_statuses(workspace_id, released)
            logger.warning(f"Subscription {sub_id} terminated: unpaid since {subscription.access_suspended_at}")
            return {"status": "cancelled", "reason": "unpaid_after_suspension"}

        if subscription.cancel_at_period_end:
            if subscription.current_period_end is not None and utcnow() < subscription.current_period_end:
                logger.info(f"Subscription {sub_id} cancels at period end, not yet reached — holding")
                return {"status": "skipped", "reason": "cancel_pending_period_end"}
            workspace_id = subscription.workspace_id
            released = await cancel_subscription(db, subscription, "cancelled at period end")
            await db.commit()
            await publish_phone_statuses(workspace_id, released)
            logger.info(f"Subscription {sub_id} cancelled at period end")
            return {"status": "cancelled"}

        if not is_renewal_due(subscription, utcnow()):
            logger.info(f"Subscription {sub_id} not due (period_end={subscription.current_period_end}), skipping")
            return {"status": "skipped", "reason": "not_due"}

        if subscription.next_retry_at is not None and utcnow() < subscription.next_retry_at:
            logger.info(f"Subscription {sub_id} holds until scheduled retry at {subscription.next_retry_at}")
            return {"status": "skipped", "reason": "retry_not_due"}

        plan = subscription.plan
        total_due = renewal_price(subscription)
        credit_applied = renewal_credit_applied(subscription)
        charge_amount = total_due - credit_applied

        owner = await get_workspace_owner(db, subscription.workspace_id)
        owner_id = owner.id if owner else None

        existing_payment = await _covering_payment(db, subscription)
        if existing_payment is not None:
            logger.info(
                f"Plan payment {existing_payment.id} already covers the current period of subscription "
                f"{sub_id}, skipping renewal"
            )
            return {"status": "skipped", "reason": TaskSkipReasonEnum.ALREADY_PROCESSED}

        is_wire = subscription.payment_provider in WIRE_PROVIDERS
        no_payment_method = False
        autopay_cancelled = False
        charge_context: CardChargeContext | None = None
        if is_wire:
            pass
        else:
            plan_name = plan_display_name(plan)

            if charge_amount > 0:
                if subscription.provider_token is None or subscription.payment_provider is None:
                    if is_paid_through(subscription):
                        logger.info(f"Card renewal for subscription {sub_id}: no saved token yet, holding within grace")
                        return {"status": "skipped", "reason": "no_token_within_grace"}

                    released = await _walk_retry_ladder(db, subscription, "no saved payment token")
                    workspace_id = subscription.workspace_id
                    await db.commit()
                    if released:
                        await publish_phone_statuses(workspace_id, released)
                    no_payment_method = True
                    autopay_cancelled = subscription.access_suspended_at is not None
                else:
                    service_period_start, service_period_end = renewal_bounds(
                        subscription,
                        subscription.billing_interval,
                    )
                    renewal_payment = Payment(
                        workspace_id=subscription.workspace_id,
                        amount=charge_amount,
                        currency=plan.currency,
                        status=PaymentStatusEnum.PENDING,
                        payment_provider=subscription.payment_provider,
                        description=f"Renewal: {plan.name} ({subscription.billing_interval.value})",
                        plan_id=subscription.plan_id,
                        billing_interval=subscription.billing_interval,
                        subscription_id=subscription.id,
                        service_period_start=service_period_start,
                        service_period_end=service_period_end,
                    )
                    await PaymentService(db).create_payment_intent(renewal_payment)
                    credit_applied = await reserve_renewal_credit(db, renewal_payment, subscription, credit_applied)
                    payer_profile = (
                        await db.execute(
                            select(LegalEntityProfile).where(
                                LegalEntityProfile.workspace_id == subscription.workspace_id
                            )
                        )
                    ).scalar_one_or_none()
                    charge_context = CardChargeContext(
                        payer_phone=payer_profile.contact_phone if payer_profile else None,
                        sub_id=sub_id,
                        workspace_id=subscription.workspace_id,
                        payment_id=renewal_payment.id,
                        provider=subscription.payment_provider,
                        token=subscription.provider_token,
                        charge_amount=charge_amount,
                        currency=plan.currency,
                        plan_name=plan_display_name(plan),
                        billing_interval=subscription.billing_interval,
                    )
                    await db.commit()
            else:
                invoice = await settle_renewal_from_credit(db, subscription, plan, credit_applied)
                plan_currency = plan.currency
                await db.commit()
                await notify_billing_event(
                    owner_id,
                    NotificationEventEnum.BILLING_RENEWED,
                    "Подписка продлена",
                    _renewed_from_credit_body(plan_name, credit_applied, plan_currency),
                    link=CONFIG.BILLING_URL,
                )
                logger.info(f"Subscription {sub_id} renewed via credit, invoice {invoice.number}")
                return {"status": "renewed", "payment_id": None, "invoice_number": invoice.number}

    if is_wire:
        return await process_wire_renewal(sub_id)

    if charge_context is not None:
        return await _charge_card_renewal(charge_context)

    if no_payment_method:
        subject = "Подписка не продлена — требуется оплата"
        body_text = (
            f"Автоматическое продление подписки «{plan_name}» не прошло — нет привязанной карты. "
            "Оплатите продление в личном кабинете: карта привяжется, и дальше подписка будет "
            "продлеваться сама."
        )
        if autopay_cancelled:
            return {"status": "suspended", "reason": "no_payment_method"}
        await notify_billing_event(
            owner_id,
            NotificationEventEnum.BILLING_PAST_DUE,
            subject,
            body_text,
            link=CONFIG.BILLING_URL,
        )
        return {"status": "past_due", "reason": "no_payment_method"}


async def _charge_card_renewal(ctx: CardChargeContext) -> dict:
    provider = create_card_provider(ctx.provider)
    result = await provider.charge_saved(
        token=ctx.token,
        amount=ctx.charge_amount,
        currency=ctx.currency.value,
        order_id=str(ctx.payment_id),
        account_id=str(ctx.workspace_id),
        description=f"Alloya — renewal: {ctx.plan_name} ({ctx.billing_interval.value})",
        payer_phone=ctx.payer_phone,
    )

    async with db_context() as db:
        payment = await lock_payment(db, ctx.payment_id)
        if payment is None:
            return {"status": "not_found", "payment_id": str(ctx.payment_id)}
        settled_by_webhook = payment.status == PaymentStatusEnum.SUCCEEDED
        if result.outcome is ChargeOutcome.UNKNOWN and payment.status == PaymentStatusEnum.PENDING:
            payment.provider_data = {**(payment.provider_data or {}), UNKNOWN_OUTCOME_KEY: result.error}
            subscription = await _lock_renewing_subscription(db, ctx.sub_id)
            if (
                subscription is not None
                and subscription.status in (SubscriptionStatusEnum.ACTIVE, SubscriptionStatusEnum.PAST_DUE)
                and subscription.current_period_end == payment.service_period_start
            ):
                hold_entitlement(
                    subscription,
                    utcnow() + UNRESOLVED_CHARGE_HOLD,
                    EntitlementHoldReasonEnum.CHARGE_OUTCOME_UNKNOWN,
                )
            if await refresh_archive_obligations(db, payment.workspace_id, utcnow()):
                payment.provider_data = retain_financial_metadata(payment.provider_data or {})
            await db.commit()
            logger.error(
                f"Card renewal {ctx.sub_id}: charge outcome unknown for payment {ctx.payment_id}, "
                f"left PENDING for the reconciler: {result.error}"
            )
            return {"status": "pending", "reason": "charge_outcome_unknown", "payment_id": str(ctx.payment_id)}
        if result.outcome is not ChargeOutcome.UNKNOWN:
            await PaymentService(db).process_payment_webhook(
                WebhookEvent(
                    event_type=(
                        WebhookEventType.PAYMENT_SUCCEEDED
                        if result.outcome is ChargeOutcome.APPROVED
                        else WebhookEventType.PAYMENT_FAILED
                    ),
                    provider_transaction_id=result.provider_transaction_id or payment.provider_transaction_id or "",
                    amount=ctx.charge_amount,
                    currency=ctx.currency.value,
                    metadata={
                        "payment_id": str(ctx.payment_id),
                        "error": "unsupported" if result.outcome is ChargeOutcome.UNSUPPORTED else result.error,
                    },
                ),
                ctx.provider,
                skip_cross_check=True,
            )
        await db.refresh(payment)
        invoice = (await db.execute(select(Invoice).where(Invoice.payment_id == payment.id))).scalar_one_or_none()
        if payment.status == PaymentStatusEnum.SUCCEEDED:
            outcome = {
                "status": (
                    "financial_review"
                    if payment.reconciliation_required
                    else "renewed"
                    if invoice is not None
                    else "wallet_credited"
                ),
                "payment_id": str(payment.id),
                "invoice_number": invoice.number if invoice else None,
            }
            if settled_by_webhook:
                outcome["settled_by"] = "webhook"
            return outcome
        subscription = await db.get(Subscription, ctx.sub_id)
        return {
            "status": (
                "cancelled"
                if subscription is not None and subscription.status == SubscriptionStatusEnum.CANCELLED
                else "past_due"
            ),
            "payment_id": str(payment.id),
            "error": result.error,
        }
