import logging
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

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
from src.infrastructure.db import db_context, lock_and_refresh, lock_rows
from src.infrastructure.payments.base import WIRE_PROVIDERS, ChargeOutcome
from src.infrastructure.payments.factory import create_card_provider
from src.models.billing import LegalEntityProfile, Payment, Subscription
from src.models.phone_number import PhoneNumber
from src.services.billing import is_paid_through, is_renewal_due, renewal_credit_applied, renewal_price
from src.services.billing_notifications import notify_billing_event
from src.services.payment import PaymentService
from src.services.payment_errors import PaymentRequestError
from src.services.phone_number import publish_phone_statuses
from src.services.plan_catalog import plan_display_name
from src.services.renewal_settlement import (
    refund_reserved_credit,
    reserve_renewal_credit,
    settle_renewal_from_credit,
    settle_renewal_payment,
)
from src.services.subscription_cancel import cancel_subscription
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
    transition,
)
from src.services.workspace import get_workspace_owner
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
    credit_applied: int
    currency: CurrencyEnum
    plan_name: str
    billing_interval: BillingIntervalEnum
    owner_id: UUID | None
    payer_phone: str | None


def _renewed_from_credit_body(plan_name: str, credit_applied: int, currency: CurrencyEnum) -> str:
    return (
        f"Подписка «{plan_name}» продлена на следующий период — "
        f"{format_amount(credit_applied, currency)} списано с баланса."
    )


async def _walk_retry_ladder(
    db: AsyncSession,
    subscription: Subscription,
    reason: str,
) -> tuple[SubscriptionStatusEnum, list[PhoneNumber]]:
    clear_entitlement_hold(subscription)
    if not is_paid_through(subscription):
        transition(subscription, SubscriptionStatusEnum.PAST_DUE, reason)
    if schedule_dunning_retry(subscription):
        logger.warning(
            f"Renewal for subscription {subscription.id} failed "
            f"(attempt {subscription.dunning_attempts}/{len(RETRY_DELAYS_DAYS)}): {reason}"
        )
        return SubscriptionStatusEnum.PAST_DUE, []
    released = await cancel_subscription(db, subscription, f"renewal exhausted retries: {reason}")
    logger.warning(f"Subscription {subscription.id} auto-cancelled after {subscription.dunning_attempts} attempts")
    return SubscriptionStatusEnum.CANCELLED, released


async def process_wire_renewal(sub_id: UUID) -> dict:
    async with db_context() as db:
        result = await lock_rows(
            db, select(Subscription).options(selectinload(Subscription.plan)).where(Subscription.id == sub_id)
        )
        subscription = result.scalar_one_or_none()
        if subscription is None:
            logger.warning(f"Subscription {sub_id} not found for wire renewal")
            return {"status": "not_found"}

        if dunning_exhausted(subscription):
            released = await cancel_subscription(db, subscription, "wire renewal: invoices went unpaid")
            workspace_id = subscription.workspace_id
            await db.commit()
            await publish_phone_statuses(workspace_id, released)
            logger.warning(
                f"Wire renewal {sub_id} auto-cancelled after {subscription.dunning_attempts} unpaid invoices"
            )
            return {"status": "cancelled", "reason": "unpaid_invoices"}

        plan = subscription.plan
        base_price = renewal_price(subscription)
        credit_applied = renewal_credit_applied(subscription)
        charge_amount = base_price - credit_applied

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
        await notify_billing_event(
            owner_id,
            NotificationEventEnum.BILLING_PAST_DUE,
            subject,
            body_text,
            link=CONFIG.BILLING_URL,
        )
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
    except PaymentRequestError as exc:
        async with db_context() as db:
            subscription = (
                await lock_and_refresh(db, select(Subscription).where(Subscription.id == sub_id))
            ).scalar_one()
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

    if invoice_number is None:
        logger.info(f"Wire renewal {sub_id}: concurrent invoice in flight, skipping")
        return {"status": "skipped", "reason": "concurrent_invoice_in_flight"}

    async with db_context() as db:
        subscription = (await lock_and_refresh(db, select(Subscription).where(Subscription.id == sub_id))).scalar_one()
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
        result = await lock_rows(
            db, select(Subscription).options(selectinload(Subscription.plan)).where(Subscription.id == sub_id)
        )
        subscription = result.scalar_one_or_none()

        if not subscription:
            logger.warning(f"Subscription {sub_id} not found for renewal")
            return {"status": "not_found"}

        if subscription.status not in (SubscriptionStatusEnum.ACTIVE, SubscriptionStatusEnum.PAST_DUE):
            logger.info(f"Subscription {sub_id} is {subscription.status.value}, skipping renewal")
            return {"status": "skipped", "reason": subscription.status.value}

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

        covering = await lock_rows(
            db,
            select(Payment)
            .where(
                Payment.workspace_id == subscription.workspace_id,
                Payment.plan_id.isnot(None),
                Payment.status.in_([PaymentStatusEnum.PENDING, PaymentStatusEnum.SUCCEEDED]),
                Payment.created_at >= renewal_window_opens_at(subscription),
            )
            .order_by(Payment.created_at.desc())
            .limit(1),
        )
        existing_payment = covering.scalars().first()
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

                    ladder_outcome, released = await _walk_retry_ladder(db, subscription, "no saved payment token")
                    workspace_id = subscription.workspace_id
                    await db.commit()
                    if released:
                        await publish_phone_statuses(workspace_id, released)
                    no_payment_method = True
                    autopay_cancelled = ladder_outcome is SubscriptionStatusEnum.CANCELLED
                else:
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
                    )
                    db.add(renewal_payment)
                    await db.flush()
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
                        credit_applied=credit_applied,
                        currency=plan.currency,
                        plan_name=plan_display_name(plan),
                        billing_interval=subscription.billing_interval,
                        owner_id=owner_id,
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
            return {"status": "cancelled", "reason": "no_payment_method"}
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

    released: list[PhoneNumber] = []
    async with db_context() as db:
        payment = (await lock_rows(db, select(Payment).where(Payment.id == ctx.payment_id))).scalar_one()
        subscription = (
            await lock_rows(
                db, select(Subscription).options(selectinload(Subscription.plan)).where(Subscription.id == ctx.sub_id)
            )
        ).scalar_one()

        if payment.status == PaymentStatusEnum.SUCCEEDED:
            logger.info(f"Card renewal {ctx.sub_id}: webhook already settled payment {ctx.payment_id}")
            return {"status": "renewed", "payment_id": str(ctx.payment_id), "settled_by": "webhook"}

        if result.outcome is ChargeOutcome.APPROVED:
            payment.status = PaymentStatusEnum.SUCCEEDED
            payment.provider_transaction_id = result.provider_transaction_id
            payment.paid_at = utcnow()
            invoice = await settle_renewal_payment(db, payment, subscription, subscription.plan)
            await db.commit()
            balance_part = (
                f", ещё {format_amount(ctx.credit_applied, ctx.currency)} — с баланса" if ctx.credit_applied else ""
            )
            await notify_billing_event(
                ctx.owner_id,
                NotificationEventEnum.BILLING_RENEWED,
                "Подписка продлена",
                f"Подписка «{ctx.plan_name}» продлена на следующий период — "
                f"{format_amount(ctx.charge_amount, ctx.currency)} списано с карты{balance_part}.",
                link=CONFIG.BILLING_URL,
            )
            logger.info(
                f"Card renewal {ctx.sub_id}: charged {ctx.charge_amount} "
                f"(credit {ctx.credit_applied}), invoice {invoice.number}"
            )
            return {"status": "renewed", "payment_id": str(ctx.payment_id), "invoice_number": invoice.number}

        if result.outcome is ChargeOutcome.UNKNOWN:
            payment.provider_data = {**(payment.provider_data or {}), "unknown_outcome": result.error}
            hold_entitlement(
                subscription,
                utcnow() + UNRESOLVED_CHARGE_HOLD,
                EntitlementHoldReasonEnum.CHARGE_OUTCOME_UNKNOWN,
            )
            await db.commit()
            logger.error(
                f"Card renewal {ctx.sub_id}: charge outcome unknown for payment {ctx.payment_id}, "
                f"left PENDING for the reconciler: {result.error}"
            )
            return {"status": "pending", "reason": "charge_outcome_unknown", "payment_id": str(ctx.payment_id)}

        payment.status = PaymentStatusEnum.FAILED
        payment.provider_data = {**(payment.provider_data or {}), "error": result.error}
        await refund_reserved_credit(db, payment)
        ladder_outcome, released = await _walk_retry_ladder(db, subscription, "card renewal charge declined")
        await db.commit()

    if released:
        await publish_phone_statuses(ctx.workspace_id, released)
    if result.outcome is ChargeOutcome.UNSUPPORTED:
        subject = "Подписка не продлена — требуется оплата"
        body_text = (
            f"Автоматическое продление подписки «{ctx.plan_name}» недоступно для вашего способа оплаты. "
            "Оплатите продление в личном кабинете, чтобы не прерывать обслуживание."
        )
    else:
        subject = "Не удалось продлить подписку"
        body_text = (
            f"Платёж по сохранённой карте за подписку «{ctx.plan_name}» отклонён банком. "
            "Мы попробуем ещё раз, а быстрее всего — оплатить продление в личном кабинете: "
            "карта привяжется заново."
        )
    if ladder_outcome is not SubscriptionStatusEnum.CANCELLED:
        await notify_billing_event(
            ctx.owner_id,
            NotificationEventEnum.BILLING_PAST_DUE,
            subject,
            body_text,
            link=CONFIG.BILLING_URL,
        )
    return {"status": ladder_outcome.value, "payment_id": str(ctx.payment_id), "error": result.error}
