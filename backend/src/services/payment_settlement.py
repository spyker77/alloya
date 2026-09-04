import logging
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from src.enums.billing import (
    BalanceReasonEnum,
    BillingIntervalEnum,
    LegalEntityProfileStatusEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
)
from src.infrastructure.db import lock_and_refresh, lock_rows
from src.infrastructure.payments.base import (
    CARD_PROVIDERS,
    WIRE_PROVIDERS,
    WebhookEvent,
    WebhookEventType,
    poll_wire_payment,
    wire_channel,
)
from src.infrastructure.payments.factory import create_wire_provider
from src.models.balance_entry import BalanceEntry
from src.models.billing import BillingPlan, LegalEntityProfile, Payment, PaymentRefund, Subscription
from src.models.phone_number import PhoneNumber
from src.services.billing import advance_dunning, is_renewal_due, on_payment_credited
from src.services.billing_notifications import notify_dunning_started
from src.services.invoice import InvoiceService
from src.services.ledger import apply_balance_delta
from src.services.phone_number import PhoneNumberService, publish_phone_statuses
from src.services.renewal_settlement import refund_reserved_credit, settle_renewal_payment
from src.services.subscription_cancel import cancel_subscription
from src.services.subscription_period import grant_period
from src.services.subscription_state import transition
from src.services.workspace import get_workspace_owner
from src.utils.billing_dates import next_billing_date
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


class SettlementMixin:
    async def record_refund(
        self,
        provider_transaction_id: str,
        refunded_amount: int,
        refund_id: str | None = None,
    ) -> Payment | None:
        if refunded_amount <= 0:
            raise ValueError("refunded_amount_must_be_positive")
        payment = (
            await lock_rows(self.db, select(Payment).where(Payment.provider_transaction_id == provider_transaction_id))
        ).scalar_one_or_none()
        if payment is None:
            return None
        return await self._apply_refund(payment, refunded_amount, refund_id)

    async def _unclawed_plan_change_credit(self, subscription_id: UUID) -> int:
        minted = (
            await self.db.execute(
                select(func.coalesce(func.sum(BalanceEntry.delta_minor), 0)).where(
                    BalanceEntry.subscription_id == subscription_id,
                    BalanceEntry.reason == BalanceReasonEnum.PLAN_CHANGE_CREDIT,
                )
            )
        ).scalar_one()
        clawed = (
            await self.db.execute(
                select(func.coalesce(func.sum(BalanceEntry.delta_minor), 0)).where(
                    BalanceEntry.subscription_id == subscription_id,
                    BalanceEntry.reason == BalanceReasonEnum.REFUND_CLAWBACK,
                    BalanceEntry.detail["scope"].astext == "plan_change_credit",
                )
            )
        ).scalar_one()
        return max(0, int(minted) + int(clawed))

    async def _apply_refund(self, payment: Payment, refunded_amount: int, refund_id: str | None) -> Payment:
        new_total = min(payment.amount, payment.refunded_amount + refunded_amount)
        newly_refunded = new_total - payment.refunded_amount
        if newly_refunded > 0 and refund_id is not None:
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
            if refund_id is None:
                self.db.add(
                    PaymentRefund(
                        payment_id=payment.id,
                        amount_minor=newly_refunded,
                        provider_refund_id=None,
                    )
                )
            subscription = (
                await lock_rows(self.db, select(Subscription).where(Subscription.workspace_id == payment.workspace_id))
            ).scalar_one_or_none()
            if subscription is not None:
                if payment.plan_id is None:
                    claw = newly_refunded
                else:
                    claw = min(newly_refunded, await self._unclawed_plan_change_credit(subscription.id))
                if claw > 0:
                    await apply_balance_delta(
                        self.db,
                        subscription,
                        -claw,
                        BalanceReasonEnum.REFUND_CLAWBACK,
                        {
                            "payment_id": str(payment.id),
                            "provider_transaction_id": payment.provider_transaction_id,
                            "scope": "topup" if payment.plan_id is None else "plan_change_credit",
                        },
                    )
        if newly_refunded > 0 and payment.plan_id is not None and new_total >= payment.amount:
            subscription = (
                await lock_rows(self.db, select(Subscription).where(Subscription.workspace_id == payment.workspace_id))
            ).scalar_one_or_none()
            await refund_reserved_credit(self.db, payment)
            if subscription is not None and subscription.status == SubscriptionStatusEnum.ACTIVE:
                released = await cancel_subscription(self.db, subscription, "full refund of plan payment")
                logger.info(
                    f"Full refund of plan payment {payment.id} cancels the subscription "
                    f"and releases {len(released)} phone(s)"
                )
        elif newly_refunded > 0 and payment.plan_id is not None:
            logger.warning(
                f"Partial refund on plan payment {payment.id} "
                f"({new_total}/{payment.amount}) — subscription access left unchanged, needs review"
            )
        await self.db.commit()
        await publish_phone_statuses(payment.workspace_id, released)
        return payment

    async def _activate_or_create_subscription(
        self,
        workspace_id: UUID,
        plan_id: UUID,
        payment_provider: PaymentProviderEnum,
        billing_interval: BillingIntervalEnum,
    ) -> Subscription:
        now = utcnow()
        anchor_day = now.day

        result = await lock_rows(self.db, select(Subscription).where(Subscription.workspace_id == workspace_id))
        existing = result.scalar_one_or_none()

        if existing:
            if (
                existing.cancel_at_period_end
                and existing.current_period_end is not None
                and existing.current_period_end > now
            ):
                logger.error(
                    f"stranded_payment_after_cancel: refusing to re-activate sub {existing.id} "
                    f"(cancel_at_period_end=True, period_end={existing.current_period_end.isoformat()}) "
                    f"for workspace {workspace_id}; ops must refund manually"
                )
                return existing

            existing.plan_id = plan_id
            existing.billing_anchor_day = now.day
            transition(existing, SubscriptionStatusEnum.ACTIVE, "plan payment succeeded")
            existing.payment_provider = payment_provider
            existing.cancel_at_period_end = False
            existing.cancelled_at = None
            grant_period(existing, now, billing_interval)
            return existing

        subscription = Subscription(
            workspace_id=workspace_id,
            plan_id=plan_id,
            status=SubscriptionStatusEnum.ACTIVE,
            payment_provider=payment_provider,
            billing_anchor_day=anchor_day,
            billing_interval=billing_interval,
            current_period_start=now,
            usage_cycle_start=now,
            current_period_end=next_billing_date(anchor_day, now, billing_interval),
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
            await self._handle_payment_failed(event)
        elif event.event_type == WebhookEventType.REFUND:
            await self._handle_refund(event)
        else:
            logger.warning(
                f"Webhook event not auto-processed — manual review needed: "
                f"type={event.event_type}, provider={payment_provider.value}, txn={event.provider_transaction_id}"
            )

    async def _handle_refund(self, event: WebhookEvent) -> None:
        if event.amount <= 0:
            logger.warning(f"Refund webhook with non-positive amount, txn={event.provider_transaction_id}; ignoring")
            return
        payment = await self._find_payment_by_event(event)
        if payment is None:
            logger.warning(f"Refund webhook for unknown original txn={event.provider_transaction_id}; nothing to do")
            return
        await self._apply_refund(payment, event.amount, event.metadata.get("refund_id"))
        logger.info(f"Refund processed for payment {payment.id}: refunded_total={payment.refunded_amount}")

    async def _handle_payment_succeeded(
        self,
        event: WebhookEvent,
        payment_provider: PaymentProviderEnum,
        skip_cross_check: bool = False,
    ) -> None:
        payment = await self._find_payment_by_event(event)
        if not payment:
            logger.warning(f"Payment not found for webhook txn {event.provider_transaction_id}")
            return

        if payment.status == PaymentStatusEnum.SUCCEEDED:
            logger.info(f"Payment {payment.id} already succeeded, skipping duplicate webhook")
            return

        if payment.refunded_amount > 0:
            logger.error(
                f"Refused to settle payment {payment.id}: {payment.refunded_amount} of {payment.amount} was already "
                f"refunded, so this money cannot buy a period"
            )
            return

        cross_check_provider = create_wire_provider(payment_provider) if payment_provider in WIRE_PROVIDERS else None
        if (
            cross_check_provider is not None
            and not skip_cross_check
            and cross_check_provider.polls_channel(wire_channel(payment.provider_data))
        ):
            try:
                confirmation = await poll_wire_payment(
                    cross_check_provider,
                    payment.provider_transaction_id or "",
                    payment.provider_data,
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
                payment.status = PaymentStatusEnum.FAILED
                payment.provider_data = {**(payment.provider_data or {}), "error": "wire_status_mismatch"}
                await self.db.commit()
                return
            if confirmation.event_type != WebhookEventType.PAYMENT_SUCCEEDED:
                logger.warning(
                    f"Wire confirmation: unexpected event_type={confirmation.event_type} for payment {payment.id}; "
                    f"leaving PENDING"
                )
                return

        if payment_provider in WIRE_PROVIDERS:
            underpaid_for_a_period = payment.plan_id is not None and 0 < event.amount < payment.amount
            wrong_currency = event.amount > 0 and event.currency.upper() != payment.currency.value
            if underpaid_for_a_period or wrong_currency:
                logger.error(
                    f"Wire payment {payment.id} reports {event.amount} {event.currency} against an expected "
                    f"{payment.amount} {payment.currency.value}; leaving PENDING for ops rather than granting a period"
                )
                return
        elif event.amount != payment.amount or event.currency.upper() != payment.currency.value:
            payment.status = PaymentStatusEnum.FAILED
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
        billing_interval: BillingIntervalEnum | None = payment.billing_interval

        if plan_uuid is not None and billing_interval is not None:
            plan_result = await self.db.execute(select(BillingPlan).where(BillingPlan.id == plan_uuid))
            plan = plan_result.scalar_one_or_none()
            if not plan:
                payment.status = PaymentStatusEnum.FAILED
                payment.provider_data = {"error": "plan_not_found", "plan_id": str(plan_uuid)}
                await self.db.commit()
                logger.error(f"Plan {plan_uuid} not found — payment {payment.id} marked FAILED")
                return

            if event.amount > 0 and payment.subscription_id is None:
                expected_price = (
                    plan.yearly_price if billing_interval == BillingIntervalEnum.YEARLY else plan.monthly_price
                )
                if expected_price != event.amount:
                    payment.status = PaymentStatusEnum.FAILED
                    payment.provider_data = {
                        "error": "plan_price_mismatch",
                        "expected": expected_price,
                        "charged": event.amount,
                        "billing_interval": billing_interval.value,
                    }
                    await self.db.commit()
                    logger.error(
                        f"Plan price mismatch for {plan_uuid}: expected={expected_price} ({billing_interval.value}), charged={event.amount} — payment {payment.id} marked FAILED",
                    )
                    return

        payment.status = PaymentStatusEnum.SUCCEEDED
        payment.provider_transaction_id = event.provider_transaction_id
        merged = dict(payment.provider_data or {})
        merged.update(event.metadata or {})
        payment.provider_data = merged
        payment.paid_at = utcnow()

        credited = False
        credited_amount = 0
        if plan_uuid and plan:
            renewing = (
                await lock_rows(
                    self.db,
                    select(Subscription).where(
                        Subscription.workspace_id == payment.workspace_id,
                        Subscription.id == payment.subscription_id,
                        Subscription.status.in_([SubscriptionStatusEnum.ACTIVE, SubscriptionStatusEnum.PAST_DUE]),
                    ),
                )
            ).scalar_one_or_none()
            if renewing is None and payment.subscription_id is not None:
                await refund_reserved_credit(self.db, payment)
                await self.db.commit()
                logger.error(
                    f"stranded_renewal_payment: payment {payment.id} settled for subscription "
                    f"{payment.subscription_id}, which is no longer ACTIVE/PAST_DUE; reserved credit "
                    f"returned, no period granted — ops must refund manually"
                )
                return
            if renewing is not None:
                subscription = renewing
                await settle_renewal_payment(self.db, payment, subscription, plan)
            else:
                subscription = await self._activate_or_create_subscription(
                    workspace_id=payment.workspace_id,
                    plan_id=plan_uuid,
                    payment_provider=payment_provider,
                    billing_interval=billing_interval,
                )
                payment.subscription_id = subscription.id
                await InvoiceService(self.db).create_period_invoice(
                    subscription=subscription,
                    plan=plan,
                    period_start=subscription.current_period_start,
                    period_end=subscription.current_period_end,
                    payment_id=payment.id,
                    credit_balance=0,
                    billing_interval=billing_interval,
                )
        else:
            sub_result = await lock_and_refresh(
                self.db, select(Subscription).where(Subscription.workspace_id == payment.workspace_id)
            )
            subscription = sub_result.scalar_one_or_none()
            if subscription is not None:
                credited_amount = min(event.amount, payment.amount) if event.amount > 0 else payment.amount
                if credited_amount < payment.amount:
                    logger.warning(
                        f"Payment {payment.id}: paid {credited_amount} < invoiced {payment.amount}; "
                        f"crediting only the paid amount"
                    )
                await apply_balance_delta(
                    self.db,
                    subscription,
                    credited_amount,
                    BalanceReasonEnum.TOPUP,
                    {"payment_id": str(payment.id)},
                )
                payment.subscription_id = subscription.id
                credited = True
            else:
                logger.error(
                    f"Topup payment {payment.id} succeeded but workspace {payment.workspace_id} "
                    f"has no subscription — wallet NOT credited, needs ops review"
                )

        if (
            event.token
            and subscription is not None
            and plan_uuid is not None
            and payment_provider in CARD_PROVIDERS
            and subscription.payment_provider == payment_provider
        ):
            subscription.provider_token = event.token

        if payment_provider in WIRE_PROVIDERS:
            profile_result = await lock_rows(
                self.db,
                select(LegalEntityProfile).where(LegalEntityProfile.workspace_id == payment.workspace_id),
            )
            profile = profile_result.scalar_one_or_none()
            if profile is not None:
                profile.status = LegalEntityProfileStatusEnum.PAID

        revived = await PhoneNumberService(self.db).revive_suspended_phones(payment.workspace_id) if credited else []
        await self.db.commit()
        await publish_phone_statuses(payment.workspace_id, revived)
        if credited:
            await on_payment_credited(payment.workspace_id, credited_amount)
        logger.info(f"Payment {payment.id} succeeded for workspace {payment.workspace_id}")

    async def _handle_payment_failed(self, event: WebhookEvent) -> None:
        payment = await self._find_payment_by_event(event)
        if not payment:
            return

        if payment.status != PaymentStatusEnum.PENDING:
            logger.warning(
                f"Late FAILED webhook for non-PENDING payment {payment.id} (status={payment.status.value}); ignoring"
            )
            return

        released: list[PhoneNumber] = []
        dunned_owner: UUID | None = None
        payment.status = PaymentStatusEnum.FAILED
        error = event.metadata.get("error")
        if error:
            merged = dict(payment.provider_data or {})
            merged["error"] = error
            payment.provider_data = merged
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
                and subscription.current_period_end is not None
                and is_renewal_due(subscription, utcnow())
            )
            if renews_this_subscription:
                step = advance_dunning(subscription, payment.payment_provider, "renewal payment failed")
                if step.owes_a_notice:
                    owner = await get_workspace_owner(self.db, subscription.workspace_id)
                    dunned_owner = owner.id if owner else None
                if step.retry_scheduled:
                    logger.warning(f"Subscription {subscription.id} marked as past_due")
                else:
                    released = await cancel_subscription(
                        self.db,
                        subscription,
                        "renewal exhausted retries: payment failed",
                    )
            elif subscription is not None:
                logger.info(
                    f"Plan payment {payment.id} failed but subscription {subscription.id} is paid through "
                    f"{subscription.current_period_end}; leaving it active"
                )

        await self.db.commit()
        if released:
            await publish_phone_statuses(payment.workspace_id, released)
        if dunned_owner is not None:
            await notify_dunning_started(dunned_owner, payment.payment_provider)

    async def _find_payment_by_event(self, event: WebhookEvent) -> Payment | None:
        if event.provider_transaction_id:
            result = await lock_rows(
                self.db,
                select(Payment).where(Payment.provider_transaction_id == event.provider_transaction_id),
            )
            payment = result.scalar_one_or_none()
            if payment:
                return payment

        order_id = event.metadata.get("payment_id") or event.metadata.get("tracking_id")
        if order_id:
            try:
                payment_uuid = UUID(order_id)
                result = await lock_and_refresh(self.db, select(Payment).where(Payment.id == payment_uuid))
                return result.scalar_one_or_none()
            except ValueError:
                pass

        return None
