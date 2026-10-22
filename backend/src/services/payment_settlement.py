import logging
from dataclasses import replace
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import selectinload

from src.config import CONFIG
from src.enums.billing import (
    BalanceReasonEnum,
    InvoiceStatusEnum,
    LegalEntityProfileStatusEnum,
    PaymentProviderEnum,
    PaymentReviewVerdictEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
)
from src.enums.conversion import ConversionGoalEnum
from src.enums.notification import NotificationEventEnum
from src.infrastructure.db import lock_and_refresh, lock_rows
from src.infrastructure.payments.base import (
    CARD_PROVIDERS,
    WIRE_PROVIDERS,
    ChargeOutcome,
    WebhookEvent,
    WebhookEventType,
    poll_wire_payment,
    wire_channel,
)
from src.infrastructure.payments.factory import create_wire_provider
from src.models.balance_entry import BalanceEntry
from src.models.billing import (
    BillingPlan,
    Invoice,
    LegalEntityProfile,
    Payment,
    PaymentReceipt,
    PaymentRefund,
    Subscription,
)
from src.models.phone_number import PhoneNumber
from src.models.workspace import Workspace
from src.services.billing import (
    advance_dunning,
    has_paid_coverage,
    is_paid_through,
    is_renewal_due,
)
from src.services.billing_notifications import notify_billing_event, notify_dunning_started
from src.services.call_billing import rebase_bundle_usage
from src.services.conversion import emit_attributed_conversion
from src.services.financial_lock import lock_payment
from src.services.financial_retention import refresh_archive_obligations
from src.services.invoice import PERIOD_LINE_ITEM, InvoiceService
from src.services.ledger import apply_balance_delta
from src.services.payment_lifetime import UNKNOWN_OUTCOME_KEY, pending_payment_expires_at
from src.services.payment_metadata import (
    PARTNER_ATTRIBUTION_CAPTURED_KEY,
    PAYMENT_REVIEW_REFERENCE_KEY,
    PAYMENT_REVIEW_VERDICT_KEY,
    RENTAL_COMPENSATION_PENDING_KEY,
    awaiting_payment_review,
    retain_financial_metadata,
)
from src.services.payment_receipts import (
    collected_receipts,
    observe_bank_receipt,
    payment_needs_reconciliation,
    received_amount,
    recognize_payment_receipts,
    resolve_receipt_review,
    review_captured_cash,
)
from src.services.payment_recovery import PAYMENT_PROGRESS_KEY
from src.services.phone_number import PhoneNumberService, publish_phone_statuses
from src.services.plan_catalog import plan_price
from src.services.renewal_settlement import (
    CREDIT_APPLIED_KEY,
    CREDIT_REFUNDED_KEY,
    credit_reserved_for,
    refund_reserved_credit,
    reserve_renewal_credit,
    settle_renewal_payment,
)
from src.services.subscription_cancel import cancel_subscription, suspend_subscription
from src.services.subscription_period import clear_prepaid_terms, grant_period, retime_period
from src.services.subscription_schedule import clear_scheduled_plan_change, payment_renews_this_subscription
from src.services.subscription_state import (
    clear_entitlement_hold,
    park_for_provider_recheck,
    schedule_provider_retry,
    transition,
)
from src.services.usage_cycle import cycle_is_current, settled_bundle_seconds
from src.services.workspace import get_workspace_owner
from src.utils.billing_dates import next_billing_date
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


REFUND_WITHOUT_ID_REASON = "refund_without_provider_id"
UNKNOWN_OUTCOME_RESOLUTION_KEY = "unknown_outcome_resolution"
UNKNOWN_OUTCOME_NOT_CHARGED = "unknown_outcome_not_charged"


class SettlementMixin:
    async def resolve_unknown_charge(
        self,
        payment_id: UUID,
        charged: bool,
        provider_transaction_id: str,
        reference: str,
    ) -> Payment:
        if not reference.strip():
            raise ValueError("resolution_reference_required")
        if charged and not provider_transaction_id.strip():
            raise ValueError("provider_transaction_id_required")
        payment = await lock_payment(self.db, payment_id)
        if (
            payment is None
            or payment.status != PaymentStatusEnum.PENDING
            or payment.payment_provider not in CARD_PROVIDERS
            or (payment.provider_data or {}).get(UNKNOWN_OUTCOME_KEY) is None
        ):
            raise ValueError("not_an_unresolved_card_charge")
        payment.provider_data = {**(payment.provider_data or {}), UNKNOWN_OUTCOME_RESOLUTION_KEY: reference.strip()}
        await self.process_payment_webhook(
            WebhookEvent(
                event_type=WebhookEventType.PAYMENT_SUCCEEDED if charged else WebhookEventType.PAYMENT_FAILED,
                provider_transaction_id=provider_transaction_id.strip() or payment.provider_transaction_id or "",
                amount=payment.amount,
                currency=payment.currency.value,
                metadata={
                    "payment_id": str(payment.id),
                    "error": None if charged else UNKNOWN_OUTCOME_NOT_CHARGED,
                    "declined": False,
                },
            ),
            payment.payment_provider,
            skip_cross_check=True,
        )
        return payment

    async def resolve_payment_review(
        self,
        payment_id: UUID,
        verdict: PaymentReviewVerdictEnum,
        refund_id: str,
        reference: str,
    ) -> Payment:
        if not reference.strip():
            raise ValueError("resolution_reference_required")
        payment = await lock_payment(self.db, payment_id)
        if (
            payment is None
            or payment.status != PaymentStatusEnum.FAILED
            or not awaiting_payment_review(payment.provider_data or {})
        ):
            raise ValueError("not_a_payment_under_review")
        captured, currency = await review_captured_cash(self.db, payment)
        unresolved_receipts = list(
            (
                await self.db.execute(
                    select(PaymentReceipt.id).where(
                        PaymentReceipt.payment_id == payment.id,
                        PaymentReceipt.resolved_at.is_(None),
                    )
                )
            ).scalars()
        )
        if verdict is PaymentReviewVerdictEnum.NOT_CAPTURED and (payment.refunded_amount > 0 or unresolved_receipts):
            raise ValueError("cash_is_recorded_for_this_payment")
        if verdict is not PaymentReviewVerdictEnum.NOT_CAPTURED and captured <= 0:
            raise ValueError("nothing_was_captured")
        if verdict is PaymentReviewVerdictEnum.APPLIED_TO_WALLET:
            workspace = await self.db.get(Workspace, payment.workspace_id)
            subscription = (
                await self.db.execute(
                    select(Subscription)
                    .options(selectinload(Subscription.plan))
                    .where(Subscription.workspace_id == payment.workspace_id)
                )
            ).scalar_one_or_none()
            if (
                payment.refunded_amount > 0
                or workspace is None
                or subscription is None
                or currency != payment.currency.value
                or workspace.billing_currency != payment.currency
                or subscription.plan.currency != payment.currency
            ):
                raise ValueError("captured_cash_cannot_reach_the_wallet")
        owed = captured - payment.refunded_amount if verdict is PaymentReviewVerdictEnum.REFUNDED else 0
        if owed > 0 and not refund_id.strip():
            raise ValueError("bank_refund_id_required")
        if owed > 0:
            await self._apply_refund(payment, owed, refund_id.strip())
            payment = await lock_payment(self.db, payment_id)
        if verdict is PaymentReviewVerdictEnum.REFUNDED and payment.refunded_amount < captured:
            raise ValueError("captured_cash_not_fully_refunded")
        payment.provider_data = {
            **(payment.provider_data or {}),
            PAYMENT_REVIEW_VERDICT_KEY: verdict.value,
            PAYMENT_REVIEW_REFERENCE_KEY: reference.strip(),
        }
        if verdict is PaymentReviewVerdictEnum.REFUNDED:
            for receipt_id in unresolved_receipts:
                await resolve_receipt_review(self.db, receipt_id, reference, utcnow())
        if verdict is PaymentReviewVerdictEnum.APPLIED_TO_WALLET:
            await self._settle_succeeded_payment(
                payment,
                WebhookEvent(
                    event_type=WebhookEventType.PAYMENT_SUCCEEDED,
                    provider_transaction_id=payment.provider_transaction_id or "",
                    amount=captured,
                    currency=currency,
                    metadata={"payment_id": str(payment.id)},
                ),
                payment.payment_provider,
                None,
                None,
            )
            payment = await lock_payment(self.db, payment_id)
        payment.reconciliation_required = await payment_needs_reconciliation(self.db, payment)
        if await refresh_archive_obligations(self.db, payment.workspace_id, utcnow()):
            payment.provider_data = retain_financial_metadata(payment.provider_data or {})
        await self.db.commit()
        logger.info(f"Payment {payment.id} review closed as {verdict.value} ({reference.strip()})")
        return payment

    async def record_refund(
        self,
        payment_provider: PaymentProviderEnum,
        provider_transaction_id: str,
        refunded_amount: int,
        refund_id: str,
    ) -> Payment | None:
        if refunded_amount <= 0:
            raise ValueError("refunded_amount_must_be_positive")
        payment_id = (
            await self.db.execute(
                select(Payment.id).where(
                    Payment.provider_transaction_id == provider_transaction_id,
                    Payment.payment_provider == payment_provider,
                ),
            )
        ).scalar_one_or_none()
        if payment_id is None:
            return None
        payment = await lock_payment(self.db, payment_id)
        if payment is None:
            return None
        return await self._apply_refund(payment, refunded_amount, refund_id)

    async def _plan_change_adjustment(self, payment: Payment) -> int:
        minted = (
            await self.db.execute(
                select(
                    func.coalesce(func.sum(BalanceEntry.delta_minor - func.least(BalanceEntry.shortfall_minor, 0)), 0)
                ).where(
                    BalanceEntry.workspace_id == payment.workspace_id,
                    BalanceEntry.reason.in_(
                        (
                            BalanceReasonEnum.PLAN_CHANGE_CREDIT,
                            BalanceReasonEnum.PLAN_CHANGE_CHARGE,
                            BalanceReasonEnum.PLAN_CHANGE_REFUND,
                        ),
                    ),
                    BalanceEntry.detail["payment_id"].astext == str(payment.id),
                )
            )
        ).scalar_one()
        clawed = (
            await self.db.execute(
                select(func.coalesce(func.sum(BalanceEntry.delta_minor - BalanceEntry.shortfall_minor), 0)).where(
                    BalanceEntry.workspace_id == payment.workspace_id,
                    BalanceEntry.reason == BalanceReasonEnum.REFUND_CLAWBACK,
                    BalanceEntry.detail["scope"].astext == "plan_change_credit",
                    BalanceEntry.detail["payment_id"].astext == str(payment.id),
                )
            )
        ).scalar_one()
        return int(minted) + int(clawed)

    async def _settle_refunded_service(self, payment: Payment, subscription: Subscription | None) -> list[PhoneNumber]:
        if (
            subscription is None
            or payment.status != PaymentStatusEnum.SUCCEEDED
            or payment.plan_id is None
            or payment.service_period_start is None
            or payment.refunded_amount < received_amount(payment)
            or subscription.status not in (SubscriptionStatusEnum.ACTIVE, SubscriptionStatusEnum.PAST_DUE)
        ):
            return []
        owns_current_service = subscription.funding_payment_id == payment.id or (
            subscription.funding_payment_id is None
            and payment.service_period_start == subscription.current_period_start
            and payment.service_period_end == subscription.current_period_end
        )
        if not owns_current_service:
            return []
        adjustment = await self._plan_change_adjustment(payment)
        if adjustment < 0:
            await apply_balance_delta(
                self.db,
                subscription,
                -adjustment,
                BalanceReasonEnum.PLAN_CHANGE_REFUND,
                {"payment_id": str(payment.id)},
            )
        await refund_reserved_credit(self.db, payment)
        return await cancel_subscription(self.db, subscription, "full refund of current plan payment")

    async def _apply_refund(self, payment: Payment, refunded_amount: int, refund_id: str) -> Payment:
        if not refund_id or not refund_id.strip():
            raise ValueError("refund_id_required")
        gross_received = received_amount(payment)
        new_total = payment.refunded_amount + refunded_amount
        if payment.received_amount is not None or payment.status == PaymentStatusEnum.SUCCEEDED:
            new_total = min(gross_received, new_total)
        newly_refunded = new_total - payment.refunded_amount
        if newly_refunded <= 0:
            return payment
        recorded = await self.db.execute(
            pg_insert(PaymentRefund)
            .values(payment_id=payment.id, amount_minor=newly_refunded, provider_refund_id=refund_id)
            .on_conflict_do_nothing(
                index_elements=["payment_id", "provider_refund_id"],
                index_where=PaymentRefund.provider_refund_id.isnot(None),
            )
        )
        if recorded.rowcount == 0:
            return payment
        payment.refunded_amount = new_total
        payment.refunded_at = utcnow()
        released: list[PhoneNumber] = []
        if newly_refunded > 0:
            subscription = (
                await lock_and_refresh(
                    self.db,
                    select(Subscription).where(Subscription.workspace_id == payment.workspace_id),
                )
            ).scalar_one_or_none()
            if subscription is not None and payment.status == PaymentStatusEnum.SUCCEEDED:
                wallet_allocation = payment.wallet_credit_minor
                if payment.plan_id is None and wallet_allocation == 0:
                    wallet_allocation = gross_received
                wallet_claw = min(new_total, wallet_allocation) - min(
                    new_total - newly_refunded,
                    wallet_allocation,
                )
                service_claw = (
                    min(
                        newly_refunded - wallet_claw,
                        max(0, await self._plan_change_adjustment(payment)),
                    )
                    if payment.plan_id is not None
                    else 0
                )
                for claw, scope in ((wallet_claw, "topup"), (service_claw, "plan_change_credit")):
                    if claw <= 0:
                        continue
                    await apply_balance_delta(
                        self.db,
                        subscription,
                        -claw,
                        BalanceReasonEnum.REFUND_CLAWBACK,
                        {
                            "payment_id": str(payment.id),
                            "provider_transaction_id": payment.provider_transaction_id,
                            "scope": scope,
                        },
                    )
        if newly_refunded > 0 and payment.plan_id is not None and new_total >= gross_received:
            released = await self._settle_refunded_service(payment, subscription)
        elif newly_refunded > 0 and payment.plan_id is not None:
            logger.warning(
                f"Partial refund on plan payment {payment.id} "
                f"({new_total}/{payment.amount}) — subscription access left unchanged, needs review"
            )
        if await refresh_archive_obligations(self.db, payment.workspace_id, utcnow()):
            payment.provider_data = retain_financial_metadata(payment.provider_data or {})
        await self.db.commit()
        await publish_phone_statuses(payment.workspace_id, released)
        return payment

    async def _activate_or_create_subscription(
        self,
        workspace_id: UUID,
        plan_id: UUID,
        payment_provider: PaymentProviderEnum,
    ) -> Subscription:
        now = utcnow()
        anchor_day = now.day

        result = await lock_and_refresh(
            self.db,
            select(Subscription)
            .options(selectinload(Subscription.plan), selectinload(Subscription.previous_plan))
            .where(Subscription.workspace_id == workspace_id),
        )
        existing = result.scalar_one_or_none()

        if existing:
            keeps_running_cycle = existing.status in (
                SubscriptionStatusEnum.ACTIVE,
                SubscriptionStatusEnum.PAST_DUE,
            ) and cycle_is_current(existing, now)
            await rebase_bundle_usage(self.db, existing, settled_bundle_seconds(existing, now))
            clear_prepaid_terms(existing)
            existing.plan_id = plan_id
            existing.billing_anchor_day = now.day
            transition(existing, SubscriptionStatusEnum.ACTIVE, "plan payment succeeded")
            existing.payment_provider = payment_provider
            existing.cancel_at_period_end = False
            existing.cancelled_at = None
            clear_scheduled_plan_change(existing)
            if keeps_running_cycle:
                retime_period(existing, now)
            else:
                grant_period(existing, now)
            return existing

        subscription = Subscription(
            workspace_id=workspace_id,
            plan_id=plan_id,
            status=SubscriptionStatusEnum.ACTIVE,
            payment_provider=payment_provider,
            billing_anchor_day=anchor_day,
            usage_anchor_day=anchor_day,
            current_period_start=now,
            usage_cycle_start=now,
            current_period_end=next_billing_date(anchor_day, now),
            retry_count=0,
            next_retry_at=None,
        )
        self.db.add(subscription)
        await self.db.flush()
        return subscription

    async def process_payment_webhook(
        self,
        event: WebhookEvent,
        payment_provider: PaymentProviderEnum,
        skip_cross_check: bool = False,
    ) -> None:
        logger.info(
            f"Processing payment webhook: type={event.event_type}, provider={payment_provider.value}, txn={event.provider_transaction_id}",
        )

        if event.event_type == WebhookEventType.PAYMENT_SUCCEEDED:
            await self._handle_payment_succeeded(event, payment_provider, skip_cross_check)
        elif event.event_type == WebhookEventType.PAYMENT_FAILED:
            await self._handle_payment_failed(event, payment_provider)
        elif event.event_type == WebhookEventType.REFUND:
            await self._handle_refund(event, payment_provider)
        elif payment_provider in CARD_PROVIDERS and event.event_type in (
            WebhookEventType.PAYMENT_AUTHORIZED,
            WebhookEventType.PAYMENT_AUTHENTICATION_REQUIRED,
            WebhookEventType.PAYMENT_UNRESOLVED,
        ):
            await self._handle_payment_progress(event, payment_provider)
        else:
            logger.warning(
                f"Webhook event not auto-processed — manual review needed: "
                f"type={event.event_type}, provider={payment_provider.value}, txn={event.provider_transaction_id}"
            )

    async def _handle_payment_progress(self, event: WebhookEvent, payment_provider: PaymentProviderEnum) -> None:
        payment = await self._find_payment_by_event(event, payment_provider)
        if payment is None or payment.status != PaymentStatusEnum.PENDING:
            return
        if event.event_type != WebhookEventType.PAYMENT_UNRESOLVED and (
            event.amount != payment.amount or event.currency.upper() != payment.currency.value
        ):
            return
        data = dict(payment.provider_data or {})
        if data.get(PAYMENT_PROGRESS_KEY) == WebhookEventType.PAYMENT_AUTHORIZED:
            return
        data[PAYMENT_PROGRESS_KEY] = event.event_type
        data[UNKNOWN_OUTCOME_KEY] = event.event_type
        payment.provider_data = data
        await self.db.commit()

    async def _handle_refund(self, event: WebhookEvent, payment_provider: PaymentProviderEnum) -> None:
        if event.amount <= 0:
            logger.warning(f"Refund webhook with non-positive amount, txn={event.provider_transaction_id}; ignoring")
            return
        payment = await self._find_payment_by_event(event, payment_provider)
        if payment is None:
            logger.warning(f"Refund webhook for unknown original txn={event.provider_transaction_id}; nothing to do")
            return
        if event.currency.upper() != payment.currency.value:
            logger.error(f"Refund currency differs from payment {payment.id}; financial reconciliation required")
            return
        refund_id = (event.metadata.get("refund_id") or "").strip()
        if not refund_id:
            payment.reconciliation_required = True
            payment.provider_data = {**(payment.provider_data or {}), "reconcile_reason": REFUND_WITHOUT_ID_REASON}
            await self.db.commit()
            logger.error(
                f"Refund webhook for payment {payment.id} carried no refund id; financial reconciliation required"
            )
            return
        await self._apply_refund(payment, event.amount, refund_id)
        logger.info(f"Refund processed for payment {payment.id}: refunded_total={payment.refunded_amount}")

    async def _handle_payment_succeeded(
        self,
        event: WebhookEvent,
        payment_provider: PaymentProviderEnum,
        skip_cross_check: bool = False,
    ) -> None:
        payment = await self._find_payment_by_event(event, payment_provider)
        if not payment:
            receipt_id = event.metadata.get("provider_receipt_id")
            if receipt_id is not None:
                known_receipt = (
                    await self.db.execute(
                        select(PaymentReceipt.id).where(
                            PaymentReceipt.payment_provider == payment_provider,
                            PaymentReceipt.provider_receipt_id == str(receipt_id),
                        )
                    )
                ).scalar_one_or_none()
                if known_receipt is not None:
                    raise ValueError("conflicting_bank_receipt_identity")
            logger.warning(f"Payment not found for webhook txn {event.provider_transaction_id}")
            return

        receipt, receipt_replay = await observe_bank_receipt(self.db, payment, event)
        if receipt_replay:
            return
        if payment.status == PaymentStatusEnum.SUCCEEDED:
            if receipt is not None:
                if receipt.resolved_at is None:
                    await refresh_archive_obligations(self.db, payment.workspace_id, utcnow())
                    logger.error(f"Bank receipt {receipt.id} requires reconciliation for payment {payment.id}")
                await self.db.commit()
            logger.info(f"Payment {payment.id} already succeeded, skipping duplicate webhook")
            return

        cross_check_provider = create_wire_provider(payment_provider) if payment_provider in WIRE_PROVIDERS else None
        if (
            cross_check_provider is not None
            and not skip_cross_check
            and receipt is None
            and cross_check_provider.polls_channel(wire_channel(payment.provider_data))
        ):
            payment_id = payment.id
            provider_transaction_id = payment.provider_transaction_id or ""
            provider_data = payment.provider_data
            await self.db.commit()
            try:
                confirmation = await poll_wire_payment(
                    cross_check_provider,
                    provider_transaction_id,
                    provider_data,
                )
            except Exception:
                logger.warning(
                    f"Wire confirmation: get_status raised for payment {payment.id}; leaving PENDING for reconciler"
                )
                return
            if confirmation is None:
                logger.warning(
                    f"Wire confirmation: get_status returned None for payment {payment.id}; leaving PENDING for reconciler"
                )
                return
            if confirmation.event_type == WebhookEventType.PAYMENT_FAILED:
                logger.error(
                    f"Wire webhook claimed SUCCEEDED but bank reports FAILED for payment {payment.id}; marking FAILED"
                )
                await self._handle_payment_failed(
                    replace(confirmation, metadata={"payment_id": str(payment.id), "error": "wire_status_mismatch"}),
                    payment_provider,
                )
                return
            if confirmation.event_type != WebhookEventType.PAYMENT_SUCCEEDED:
                logger.warning(
                    f"Wire confirmation: unexpected event_type={confirmation.event_type} for payment {payment.id}; "
                    f"leaving PENDING"
                )
                return

            await self._handle_payment_succeeded(
                replace(event, metadata={**event.metadata, "payment_id": str(payment_id)}),
                payment_provider,
                skip_cross_check=True,
            )
            return

        if payment_provider in WIRE_PROVIDERS:
            wrong_currency = event.amount > 0 and event.currency.upper() != payment.currency.value
            if wrong_currency:
                payment.reconciliation_required = True
                payment.provider_data = {
                    **(payment.provider_data or {}),
                    "error": "amount_currency_mismatch",
                    "received_amount": event.amount,
                    "received_currency": event.currency,
                }
                await self.db.commit()
                logger.error(
                    f"Wire payment {payment.id} reports {event.amount} {event.currency} against an expected "
                    f"{payment.amount} {payment.currency.value}; leaving PENDING for ops rather than granting a period"
                )
                return
            if payment.plan_id is not None and receipt is not None:
                collected = await collected_receipts(self.db, payment)
                expires_at = pending_payment_expires_at(payment)
                if collected < payment.amount and expires_at is not None and utcnow() < expires_at:
                    payment.received_amount = collected
                    await self.db.commit()
                    logger.warning(
                        f"Wire payment {payment.id} received {collected} of {payment.amount}; the invoice stays open"
                    )
                    return
                event = replace(event, amount=collected)
        elif event.amount != payment.amount or event.currency.upper() != payment.currency.value:
            payment.status = PaymentStatusEnum.FAILED
            payment.reconciliation_required = event.amount > 0
            payment.provider_data = {
                **(payment.provider_data or {}),
                "error": "amount_currency_mismatch",
                "expected_amount": payment.amount,
                "expected_currency": payment.currency.value,
                "received_amount": event.amount,
                "received_currency": event.currency,
            }
            await refund_reserved_credit(self.db, payment)
            await self.db.commit()
            logger.warning(
                f"Webhook amount/currency mismatch for payment {payment.id}: expected {payment.amount} {payment.currency.value}, got {event.amount} {event.currency} — marked FAILED",
            )
            return

        plan: BillingPlan | None = None
        plan_uuid: UUID | None = payment.plan_id

        if plan_uuid is not None:
            plan_result = await self.db.execute(select(BillingPlan).where(BillingPlan.id == plan_uuid))
            plan = plan_result.scalar_one_or_none()
            if not plan:
                payment.status = PaymentStatusEnum.FAILED
                payment.reconciliation_required = True
                payment.provider_data = {
                    **(payment.provider_data or {}),
                    "error": "plan_not_found",
                    "plan_id": str(plan_uuid),
                }
                await self.db.commit()
                logger.error(f"Plan {plan_uuid} not found — payment {payment.id} marked FAILED")
                return

            if payment.subscription_id is None:
                expected_price = plan_price(plan)
                if expected_price != payment.amount:
                    payment.status = PaymentStatusEnum.FAILED
                    payment.reconciliation_required = True
                    payment.provider_data = {
                        **(payment.provider_data or {}),
                        "error": "plan_price_mismatch",
                        "expected": expected_price,
                        "charged": event.amount,
                    }
                    await self.db.commit()
                    logger.error(
                        f"Plan price mismatch for {plan_uuid}: expected={expected_price}, "
                        f"charged={event.amount} — payment {payment.id} marked FAILED"
                    )
                    return

        await self._settle_succeeded_payment(payment, event, payment_provider, receipt, plan)

    async def _settle_succeeded_payment(
        self,
        payment: Payment,
        event: WebhookEvent,
        payment_provider: PaymentProviderEnum,
        receipt: PaymentReceipt | None,
        plan: BillingPlan | None,
    ) -> None:
        payment.status = PaymentStatusEnum.SUCCEEDED
        if payment_provider in CARD_PROVIDERS or not payment.provider_transaction_id:
            payment.provider_transaction_id = event.provider_transaction_id or payment.provider_transaction_id
        payment.received_amount = event.amount if event.amount > 0 else payment.amount
        if payment.refunded_amount > payment.received_amount:
            payment.reconciliation_required = True
        merged = dict(payment.provider_data or {})
        merged.update(
            {
                key: value
                for key, value in (event.metadata or {}).items()
                if key
                not in (
                    CREDIT_APPLIED_KEY,
                    CREDIT_REFUNDED_KEY,
                    RENTAL_COMPENSATION_PENDING_KEY,
                    PARTNER_ATTRIBUTION_CAPTURED_KEY,
                )
            }
        )
        if payment_provider in WIRE_PROVIDERS and event.amount == 0:
            merged["amount_inferred_from_invoice"] = True
        payment.provider_data = merged
        payment.paid_at = utcnow()

        workspace = (
            await lock_rows(self.db, select(Workspace).where(Workspace.id == payment.workspace_id))
        ).scalar_one_or_none()
        if workspace is None:
            payment.reconciliation_required = True
            payment.provider_data = retain_financial_metadata(payment.provider_data or {})
            await refresh_archive_obligations(self.db, payment.workspace_id, utcnow())
            await self.db.commit()
            logger.warning(f"Payment {payment.id} received after workspace deletion; financial reconciliation required")
            return
        if payment.partner_workspace_id is None and not payment.provider_data.get(PARTNER_ATTRIBUTION_CAPTURED_KEY):
            payment.partner_workspace_id = workspace.partner_id
        subscription = (
            await lock_and_refresh(
                self.db,
                select(Subscription)
                .options(selectinload(Subscription.plan), selectinload(Subscription.previous_plan))
                .where(Subscription.workspace_id == payment.workspace_id),
            )
        ).scalar_one_or_none()
        if payment.currency != workspace.billing_currency or (
            subscription is not None and subscription.plan.currency != payment.currency
        ):
            payment.reconciliation_required = True
            await self.db.commit()
            logger.error(f"Payment {payment.id} currency differs from the workspace; financial reconciliation required")
            return

        credited_amount = 0
        granted_service = False
        renewed_service = False
        if payment.plan_id and plan:
            renewal = payment.subscription_id is not None
            matches_renewal = subscription is not None and (
                subscription.id == payment.subscription_id
                and subscription.status in (SubscriptionStatusEnum.ACTIVE, SubscriptionStatusEnum.PAST_DUE)
                and not subscription.cancel_at_period_end
                and await payment_renews_this_subscription(self.db, subscription, payment.plan_id)
                and (
                    payment.service_period_start == subscription.current_period_end
                    if payment.service_period_start is not None
                    else is_renewal_due(subscription, utcnow())
                )
            )
            already_covered = subscription is not None and (
                subscription.status in (SubscriptionStatusEnum.ACTIVE, SubscriptionStatusEnum.PAST_DUE)
                and has_paid_coverage(subscription, utcnow())
            )
            can_fund_service = (
                payment.received_amount >= payment.amount and payment.refunded_amount < payment.received_amount
            )
            if renewal and matches_renewal and can_fund_service:
                price = plan_price(plan)
                required_credit = max(0, price - payment.amount)
                reserved = credit_reserved_for(payment)
                if reserved == 0 and required_credit > 0 and subscription.credit_balance >= required_credit:
                    payment.provider_data = {**payment.provider_data, CREDIT_REFUNDED_KEY: False}
                    reserved = await reserve_renewal_credit(self.db, payment, subscription, required_credit)
                can_fund_service = payment.amount + reserved == price

            if renewal and matches_renewal and can_fund_service:
                await settle_renewal_payment(self.db, payment, subscription, plan)
                granted_service = True
                renewed_service = True
            elif not renewal and not already_covered and can_fund_service:
                subscription = await self._activate_or_create_subscription(
                    workspace_id=payment.workspace_id,
                    plan_id=payment.plan_id,
                    payment_provider=payment_provider,
                )
                payment.subscription_id = subscription.id
                subscription.funding_payment_id = payment.id
                payment.service_period_start = subscription.current_period_start
                payment.service_period_end = subscription.current_period_end
                await InvoiceService(self.db).create_period_invoice(
                    subscription=subscription,
                    plan=plan,
                    period_start=subscription.current_period_start,
                    period_end=subscription.current_period_end,
                    payment_id=payment.id,
                    credit_balance=0,
                )
                has_prior_purchase = await self.db.scalar(
                    select(
                        select(Payment.id)
                        .join(Invoice, Invoice.payment_id == Payment.id)
                        .where(
                            Payment.workspace_id == payment.workspace_id,
                            Payment.id != payment.id,
                            Payment.status == PaymentStatusEnum.SUCCEEDED,
                            Payment.plan_id.is_not(None),
                            Invoice.workspace_id == payment.workspace_id,
                            Invoice.status == InvoiceStatusEnum.FINALIZED,
                            Invoice.line_items.contains([{"type": PERIOD_LINE_ITEM}]),
                        )
                        .exists()
                    )
                )
                if not has_prior_purchase:
                    await emit_attributed_conversion(
                        self.db,
                        payment.workspace_id,
                        ConversionGoalEnum.FIRST_SUBSCRIPTION_PURCHASE,
                        payment.paid_at,
                        price_minor=plan_price(plan),
                        currency=payment.currency.value,
                    )
                granted_service = True
            if not granted_service:
                await refund_reserved_credit(self.db, payment)
            credited_amount = payment.received_amount - payment.amount if granted_service else payment.received_amount
        else:
            credited_amount = payment.received_amount
        if credited_amount > 0 and subscription is not None:
            await apply_balance_delta(
                self.db,
                subscription,
                credited_amount,
                BalanceReasonEnum.TOPUP,
                {"payment_id": str(payment.id)},
            )
            payment.wallet_credit_minor = credited_amount
            payment.subscription_id = subscription.id
            if payment.refunded_amount > 0:
                wallet_refund = min(payment.refunded_amount, credited_amount)
                await apply_balance_delta(
                    self.db,
                    subscription,
                    -wallet_refund,
                    BalanceReasonEnum.REFUND_CLAWBACK,
                    {"payment_id": str(payment.id), "scope": "topup"},
                )
                credited_amount -= wallet_refund
        elif credited_amount > 0:
            payment.reconciliation_required = True
            logger.error(f"Payment {payment.id} received without a wallet; financial reconciliation required")
            credited_amount = 0

        released = await self._settle_refunded_service(payment, subscription)
        if granted_service or payment.wallet_credit_minor > 0:
            await recognize_payment_receipts(self.db, payment, utcnow())
        elif receipt is not None:
            payment.reconciliation_required = True
        if (
            event.token
            and subscription is not None
            and granted_service
            and payment_provider in CARD_PROVIDERS
            and subscription.payment_provider == payment_provider
            and subscription.status == SubscriptionStatusEnum.ACTIVE
        ):
            subscription.provider_token = event.token

        if payment_provider in WIRE_PROVIDERS and granted_service:
            profile_result = await lock_rows(
                self.db,
                select(LegalEntityProfile).where(
                    LegalEntityProfile.workspace_id == payment.workspace_id,
                    LegalEntityProfile.invoiced_via == payment_provider,
                    LegalEntityProfile.invoice_number.is_not(None),
                    LegalEntityProfile.invoice_number == payment.provider_data.get("invoice_number"),
                ),
            )
            profile = profile_result.scalar_one_or_none()
            if profile is not None:
                profile.status = LegalEntityProfileStatusEnum.PAID

        revived = (
            await PhoneNumberService(self.db).revive_suspended_phones(payment.workspace_id)
            if credited_amount > 0 or granted_service
            else []
        )
        renewed_owner = (
            await get_workspace_owner(self.db, payment.workspace_id)
            if renewed_service and subscription.status == SubscriptionStatusEnum.ACTIVE
            else None
        )
        await self.db.commit()
        await publish_phone_statuses(payment.workspace_id, [*revived, *released])
        if renewed_owner is not None:
            await notify_billing_event(
                renewed_owner.id,
                NotificationEventEnum.BILLING_RENEWED,
                "Подписка продлена",
                "Платёж получен, подписка продлена. Новый период и документы доступны в личном кабинете.",
                CONFIG.BILLING_URL,
            )
        logger.info(f"Payment {payment.id} succeeded for workspace {payment.workspace_id}")

    async def _handle_payment_failed(self, event: WebhookEvent, payment_provider: PaymentProviderEnum) -> None:
        payment = await self._find_payment_by_event(event, payment_provider)
        if not payment:
            return

        if payment.status != PaymentStatusEnum.PENDING:
            logger.warning(
                f"Late FAILED webhook for non-PENDING payment {payment.id} (status={payment.status.value}); ignoring"
            )
            return
        if payment.payment_provider in WIRE_PROVIDERS and payment.plan_id is not None:
            collected = await collected_receipts(self.db, payment)
            if collected > 0:
                logger.warning(f"Wire payment {payment.id} closes with {collected} collected; settling what arrived")
                await self._handle_payment_succeeded(
                    WebhookEvent(
                        event_type=WebhookEventType.PAYMENT_SUCCEEDED,
                        provider_transaction_id=payment.provider_transaction_id or "",
                        amount=collected,
                        currency=payment.currency.value,
                        metadata={"payment_id": str(payment.id)},
                    ),
                    payment_provider,
                    skip_cross_check=True,
                )
                return

        released: list[PhoneNumber] = []
        dunned_owner: UUID | None = None
        technical_owner: UUID | None = None
        declined = event.metadata.get("declined") is True
        payment.status = PaymentStatusEnum.FAILED
        if not payment.provider_transaction_id and event.provider_transaction_id:
            payment.provider_transaction_id = event.provider_transaction_id
        payment.provider_data = {
            **(payment.provider_data or {}),
            **{key: event.metadata[key] for key in ("error", "reconcile_reason", "declined") if key in event.metadata},
        }
        await refund_reserved_credit(self.db, payment)

        if payment.plan_id is not None:
            result = await lock_rows(
                self.db,
                select(Subscription).where(
                    Subscription.workspace_id == payment.workspace_id,
                    Subscription.status.in_([SubscriptionStatusEnum.ACTIVE, SubscriptionStatusEnum.PAST_DUE]),
                ),
            )
            subscription = result.scalar_one_or_none()
            renews_this_subscription = (
                subscription is not None
                and payment.subscription_id == subscription.id
                and await payment_renews_this_subscription(self.db, subscription, payment.plan_id)
                and not subscription.cancel_at_period_end
                and subscription.current_period_end is not None
                and (
                    payment.service_period_start is None
                    or payment.service_period_start == subscription.current_period_end
                )
                and is_renewal_due(subscription, utcnow())
            )
            technical_failure = event.metadata.get("error") == ChargeOutcome.UNSUPPORTED.value
            if renews_this_subscription and technical_failure:
                clear_entitlement_hold(subscription)
                if not is_paid_through(subscription, utcnow()):
                    transition(subscription, SubscriptionStatusEnum.PAST_DUE, "renewal provider unavailable")
                if not schedule_provider_retry(subscription):
                    transition(subscription, SubscriptionStatusEnum.PAST_DUE, "renewal provider retries exhausted")
                    recheck_at = park_for_provider_recheck(subscription)
                    logger.error(
                        f"Subscription {subscription.id}: provider retries exhausted, manual payment required; "
                        f"next automatic attempt {recheck_at.isoformat()}"
                    )
                owner = await get_workspace_owner(self.db, subscription.workspace_id)
                technical_owner = owner.id if owner else None
            elif renews_this_subscription:
                step = advance_dunning(subscription, payment.payment_provider, "renewal payment failed")
                if step.owes_a_notice:
                    owner = await get_workspace_owner(self.db, subscription.workspace_id)
                    dunned_owner = owner.id if owner else None
                if step.retry_scheduled:
                    logger.warning(f"Subscription {subscription.id} marked as past_due")
                else:
                    released = await suspend_subscription(
                        self.db,
                        subscription,
                        "renewal exhausted retries: payment failed",
                    )
            elif subscription is not None:
                logger.info(
                    f"Failed payment {payment.id} does not match the due renewal of subscription {subscription.id}"
                )

        if await refresh_archive_obligations(self.db, payment.workspace_id, utcnow()):
            payment.provider_data = retain_financial_metadata(payment.provider_data or {})
        await self.db.commit()
        if released:
            await publish_phone_statuses(payment.workspace_id, released)
        if dunned_owner is not None:
            await notify_dunning_started(dunned_owner, payment.payment_provider, declined)
        if technical_owner is not None:
            await notify_billing_event(
                technical_owner,
                NotificationEventEnum.BILLING_PAST_DUE,
                "Для продления подписки требуется оплата",
                "Автоматическое продление недоступно для вашего способа оплаты. "
                "Пополните баланс на стоимость тарифа или оплатите продление в личном кабинете, "
                "чтобы обслуживание не прерывалось.",
                link=CONFIG.BILLING_URL,
            )

    async def _find_payment_by_event(
        self,
        event: WebhookEvent,
        payment_provider: PaymentProviderEnum,
    ) -> Payment | None:
        if event.provider_transaction_id:
            result = await self.db.execute(
                select(Payment.id).where(
                    Payment.provider_transaction_id == event.provider_transaction_id,
                    Payment.payment_provider == payment_provider,
                ),
            )
            payment_id = result.scalar_one_or_none()
            if payment_id:
                return await lock_payment(self.db, payment_id)

        order_id = event.metadata.get("payment_id") or event.metadata.get("tracking_id")
        if order_id:
            try:
                payment_uuid = UUID(order_id)
                result = await self.db.execute(
                    select(Payment.id).where(Payment.id == payment_uuid, Payment.payment_provider == payment_provider),
                )
                payment_id = result.scalar_one_or_none()
                return await lock_payment(self.db, payment_id) if payment_id is not None else None
            except ValueError:
                pass

        invoice_number = event.metadata.get("invoice_number")
        if invoice_number:
            matches = list(
                (
                    await self.db.execute(
                        select(Payment.id)
                        .where(
                            Payment.payment_provider == payment_provider,
                            Payment.provider_data["invoice_number"].astext == str(invoice_number),
                        )
                        .limit(2)
                    )
                ).scalars()
            )
            if len(matches) == 1:
                return await lock_payment(self.db, matches[0])
            if len(matches) > 1:
                logger.error(f"Ambiguous bank invoice reference {invoice_number}; reconciliation required")
        return None
