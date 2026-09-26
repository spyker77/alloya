from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from src.enums.billing import InvoiceStatusEnum, PaymentStatusEnum, SubscriptionStatusEnum
from src.models.billing import Invoice, Payment, PaymentRefund, Subscription
from src.services.billing import RENEWAL_GRACE, is_paid_through, resolve_entitlement
from src.services.invoice import bills_a_period
from src.services.payment_receipts import received_amount
from src.services.subscription_period import effective_plan
from src.services.subscription_schedule import load_scheduled_plan_change
from src.services.usage_cycle import bundle_seconds_used, cycle_allowance_seconds, debit_minor, service_until_for
from src.utils.time_utils import utcnow


@dataclass(frozen=True)
class Violation:
    invariant: str
    detail: str


async def billing_violations(db: AsyncSession, workspace_id: UUID) -> list[Violation]:
    found: list[Violation] = []

    subscription = (
        (
            await db.execute(
                select(Subscription)
                .options(joinedload(Subscription.plan), joinedload(Subscription.previous_plan))
                .where(Subscription.workspace_id == workspace_id)
            )
        )
        .unique()
        .scalar_one_or_none()
    )
    if subscription is None:
        return found

    if (
        subscription.current_period_start is not None
        and subscription.current_period_end is not None
        and subscription.current_period_end <= subscription.current_period_start
    ):
        found.append(
            Violation(
                "period_sanity",
                f"period ends {subscription.current_period_end} at or before it starts "
                f"{subscription.current_period_start}",
            )
        )

    service_until = service_until_for(subscription)
    if service_until is not None and subscription.usage_cycle_start >= service_until:
        found.append(
            Violation(
                "usage_cycle_within_period",
                f"usage cycle starts {subscription.usage_cycle_start}, at or after the promised service ends "
                f"{service_until} — a bundle refilled past what was paid or promised for",
            )
        )

    if subscription.plan is not None and subscription.status != SubscriptionStatusEnum.CANCELLED:
        entitlement = await resolve_entitlement(subscription)
        bundle_left = cycle_allowance_seconds(
            subscription,
            effective_plan(subscription, utcnow()),
            utcnow(),
        ) - bundle_seconds_used(subscription, utcnow())
        out_of_everything = bundle_left <= 0 and subscription.credit_balance <= 0
        capped = subscription.spend_cap is not None and debit_minor(subscription, utcnow()) >= subscription.spend_cap
        promised_until = subscription.entitlement_hold_until
        still_owed_service = is_paid_through(subscription, utcnow())
        if still_owed_service and not entitlement.admits and not out_of_everything and not capped:
            found.append(
                Violation(
                    "paid_service_is_delivered",
                    f"subscription {subscription.id} is owed service until "
                    f"{promised_until or subscription.current_period_end} but calls are refused: {entitlement.reason}",
                )
            )

    invoices = list(
        (
            await db.execute(
                select(Invoice).where(Invoice.subscription_id == subscription.id).order_by(Invoice.period_start)
            )
        ).scalars()
    )
    settled = list(
        (
            await db.execute(
                select(Payment).where(
                    Payment.workspace_id == workspace_id,
                    Payment.plan_id.isnot(None),
                    Payment.status == PaymentStatusEnum.SUCCEEDED,
                )
            )
        ).scalars()
    )
    refunded_in_full = {
        payment.id
        for payment in settled
        if received_amount(payment) > 0 and payment.refunded_amount >= received_amount(payment)
    }
    periods_kept = [
        invoice for invoice in invoices if bills_a_period(invoice) and invoice.payment_id not in refunded_in_full
    ]
    covering: Invoice | None = None
    for invoice in periods_kept:
        if covering is not None and invoice.period_start < covering.period_end:
            found.append(
                Violation(
                    "period_billed_once",
                    f"invoice {invoice.number} starts {invoice.period_start}, inside {covering.number} which runs "
                    f"to {covering.period_end} — the customer paid twice for the same time",
                )
            )
        if covering is None or invoice.period_end > covering.period_end:
            covering = invoice

    periods = [invoice.period_start for invoice in periods_kept]
    if len(periods) != len(set(periods)):
        found.append(Violation("one_invoice_per_period", f"two invoices share a period start in {periods}"))
    invoiced_payments = {i.payment_id for i in invoices if i.payment_id is not None}
    for payment in settled:
        if payment.id in invoiced_payments:
            continue
        accounted = payment.wallet_credit_minor + payment.refunded_amount
        if accounted >= received_amount(payment):
            continue
        found.append(
            Violation(
                "settled_plan_payment_is_accounted_for",
                f"payment {payment.id} took {received_amount(payment)} for a plan but no invoice records it and only "
                f"{accounted} reached the wallet or came back",
            )
        )

    ledgered = dict(
        (
            await db.execute(
                select(PaymentRefund.payment_id, func.coalesce(func.sum(PaymentRefund.amount_minor), 0))
                .where(PaymentRefund.payment_id.in_([p.id for p in settled]))
                .group_by(PaymentRefund.payment_id)
            )
        ).all()
    )
    found.extend(
        Violation(
            "refund_cache_matches_the_ledger",
            f"payment {payment.id} caches {payment.refunded_amount} refunded but its ledger sums to "
            f"{ledgered.get(payment.id, 0)}",
        )
        for payment in settled
        if payment.refunded_amount != ledgered.get(payment.id, 0)
    )

    by_id = {p.id: p for p in settled}
    for invoice in invoices:
        paid = by_id.get(invoice.payment_id) if invoice.payment_id is not None else None
        if invoice.status is not InvoiceStatusEnum.FINALIZED or paid is None:
            continue
        charged = received_amount(paid)
        if invoice.total != paid.amount:
            found.append(
                Violation(
                    "invoice_matches_the_money",
                    f"invoice {invoice.number} bills {invoice.total} but payment {paid.id} was raised for "
                    f"{paid.amount}",
                )
            )
        elif charged < invoice.total:
            found.append(
                Violation(
                    "invoice_matches_the_money",
                    f"invoice {invoice.number} bills {invoice.total} but payment {paid.id} only ever brought in "
                    f"{charged}",
                )
            )

    if subscription.status == SubscriptionStatusEnum.PAST_DUE and subscription.next_retry_at is None:
        found.append(
            Violation(
                "past_due_is_sweep_reachable",
                f"subscription {subscription.id} is PAST_DUE with no next_retry_at - no cron selects it",
            )
        )

    held_for_payment = (
        subscription.next_retry_at is not None and subscription.next_retry_at > utcnow()
    ) or is_paid_through(subscription, utcnow())
    if (
        subscription.status == SubscriptionStatusEnum.ACTIVE
        and subscription.current_period_end is not None
        and not held_for_payment
    ):
        overdue = utcnow() - subscription.current_period_end
        if overdue > RENEWAL_GRACE * 2:
            found.append(
                Violation(
                    "renewal_liveness",
                    f"subscription is ACTIVE but its period ended {overdue} ago — renewal has stopped firing",
                )
            )

    if subscription.pending_plan_id is not None:
        if await load_scheduled_plan_change(db, subscription) is None:
            found.append(
                Violation(
                    "scheduled_change_is_servable",
                    f"subscription {subscription.id} is scheduled onto plan {subscription.pending_plan_id}, "
                    f"which cannot be sold to it — the renewal would silently keep the current plan",
                )
            )
        if subscription.status == SubscriptionStatusEnum.CANCELLED:
            found.append(
                Violation(
                    "scheduled_change_is_servable",
                    f"subscription {subscription.id} is CANCELLED but still carries a scheduled plan change",
                )
            )

    return found
