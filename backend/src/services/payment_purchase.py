import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import func, select

from src.config import CONFIG
from src.enums.billing import (
    BillingIntervalEnum,
    LegalEntityProfileStatusEnum,
    PaymentChannelEnum,
    PaymentInitiatorEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
)
from src.enums.common import CurrencyEnum
from src.infrastructure.db import lock_and_refresh, lock_rows
from src.infrastructure.payments.base import CARD_PROVIDERS, WIRE_PROVIDERS, payment_webhook_url
from src.infrastructure.payments.factory import create_card_provider, create_wire_provider
from src.models.billing import Invoice, LegalEntityProfile, Payment, Subscription
from src.models.workspace import Workspace
from src.schemas.billing import CheckoutResponse
from src.schemas.workspace import LegalEntityProfileResponse
from src.services.billing import has_paid_coverage
from src.services.financial_lock import lock_payment, lock_workspace_subscription
from src.services.financial_retention import refresh_archive_obligations
from src.services.payment_errors import (
    ActiveSubscriptionExists,
    BillingPlanNotFound,
    BillingPlanUnavailable,
    CardPaymentUnsupported,
    CardTopupUnsupported,
    CheckoutProviderError,
    FreePlanPayment,
    InvoiceProviderError,
    LegalEntityProfileIncomplete,
    LegalEntityProfileRequired,
    PaymentSetupPending,
    RenewalPaymentPending,
    RubSbpPlanRequired,
    RubWirePlanRequired,
    RubWireTopupRequired,
    SbpProviderError,
    TooManyPendingWirePayments,
    TopupAmountTooHigh,
    TopupAmountTooLow,
    TopupProviderError,
    TopupSubscriptionRequired,
    TrialTopupUnavailable,
)
from src.services.payment_lifetime import pending_can_still_settle
from src.services.payment_metadata import PARTNER_ATTRIBUTION_CAPTURED_KEY, retain_financial_metadata
from src.services.plan_catalog import BILLING_INTERVAL_RU, plan_display_name
from src.services.renewal_settlement import renewal_bounds
from src.services.workspace import WorkspaceNotFound
from src.utils.currency import format_amount
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

TOPUP_MIN_KOPECKS = 10_000
TOPUP_MAX_KOPECKS = 100_000_000
MAX_PENDING_WIRE_PAYMENTS = 8
WIRE_INVOICE_DUE_DAYS = 14
WIRE_INVOICE_DEBOUNCE = timedelta(hours=1)
CHECKOUT_DEBOUNCE = timedelta(minutes=5)


@dataclass(frozen=True)
class WireOrder:
    workspace_id: UUID
    amount: int
    currency: CurrencyEnum
    description: str
    purpose: str
    plan_id: UUID | None
    billing_interval: BillingIntervalEnum | None
    subscription_id: UUID | None
    service_period_start: datetime | None
    service_period_end: datetime | None
    channel: PaymentChannelEnum
    initiator: PaymentInitiatorEnum


class PurchaseMixin:
    async def _lock_purchase_workspace(self, workspace_id: UUID) -> Workspace:
        workspace = (
            await lock_and_refresh(self.db, select(Workspace).where(Workspace.id == workspace_id))
        ).scalar_one_or_none()
        if workspace is None:
            raise WorkspaceNotFound()
        return workspace

    async def create_payment_intent(self, payment: Payment) -> None:
        workspace = await self._lock_purchase_workspace(payment.workspace_id)
        payment.partner_workspace_id = workspace.partner_id
        payment.provider_data = {**(payment.provider_data or {}), PARTNER_ATTRIBUTION_CAPTURED_KEY: True}
        self.db.add(payment)
        await self.db.flush()

    async def _next_order_reference(self) -> str:
        return str(await self.db.scalar(select(func.nextval("payment_order_reference_seq"))))

    async def _record_payment_setup(
        self,
        payment_id: UUID,
        provider_transaction_id: str | None,
        metadata: dict,
        success: bool,
        error: str | None,
    ) -> Payment:
        payment = await lock_payment(self.db, payment_id)
        if payment is None:
            raise CheckoutProviderError()
        if payment.status != PaymentStatusEnum.PENDING:
            return payment
        if success:
            payment.provider_transaction_id = payment.provider_transaction_id or provider_transaction_id
            payment.provider_data = {**metadata, **(payment.provider_data or {})}
        else:
            payment.status = PaymentStatusEnum.FAILED
            payment.provider_data = {**(payment.provider_data or {}), "error": error}
        if await refresh_archive_obligations(self.db, payment.workspace_id, utcnow()):
            payment.provider_data = retain_financial_metadata(payment.provider_data or {})
        return payment

    async def _refuse_if_already_subscribed(self, workspace_id: UUID) -> None:
        await self._lock_purchase_workspace(workspace_id)
        existing = await lock_workspace_subscription(self.db, workspace_id)
        if existing is not None and await self.has_pending_renewal(existing):
            raise RenewalPaymentPending()
        if (
            existing is not None
            and existing.status in (SubscriptionStatusEnum.ACTIVE, SubscriptionStatusEnum.PAST_DUE)
            and has_paid_coverage(existing, utcnow())
        ):
            raise ActiveSubscriptionExists()

    async def create_checkout(
        self,
        workspace_id: UUID,
        plan_id: UUID,
        payment_provider: PaymentProviderEnum,
        customer_email: str,
        success_url: str,
        fail_url: str,
        billing_interval: BillingIntervalEnum,
    ) -> CheckoutResponse:
        if payment_provider not in CARD_PROVIDERS:
            raise CardPaymentUnsupported()

        plan = await self.get_plan_by_id(plan_id)
        if not plan:
            raise BillingPlanNotFound()

        if not plan.is_active:
            raise BillingPlanUnavailable()

        price = plan.yearly_price if billing_interval == BillingIntervalEnum.YEARLY else plan.monthly_price
        if price <= 0:
            raise FreePlanPayment()

        now = utcnow()

        await self._refuse_if_already_subscribed(workspace_id)

        existing = await self.db.execute(
            select(Payment)
            .where(
                Payment.workspace_id == workspace_id,
                Payment.payment_provider == payment_provider,
                Payment.plan_id == plan_id,
                Payment.billing_interval == billing_interval,
                Payment.amount == price,
                Payment.currency == plan.currency,
                Payment.subscription_id.is_(None),
                Payment.status == PaymentStatusEnum.PENDING,
                Payment.created_at >= now - CHECKOUT_DEBOUNCE,
            )
            .order_by(Payment.created_at.desc())
            .limit(1)
        )
        existing_payment = existing.scalar_one_or_none()
        if existing_payment is not None:
            setup = existing_payment.provider_data or {}
            if not (setup.get("checkout_token") or setup.get("redirect_url")):
                raise PaymentSetupPending()
            logger.info(
                f"Checkout debounce: returning in-flight Payment {existing_payment.id} for workspace {workspace_id}"
            )
            return CheckoutResponse(
                checkout_token=setup.get("checkout_token"),
                redirect_url=setup.get("redirect_url"),
                payment_id=existing_payment.id,
            )

        payment = Payment(
            workspace_id=workspace_id,
            amount=price,
            currency=plan.currency,
            status=PaymentStatusEnum.PENDING,
            payment_provider=payment_provider,
            description=f"Subscription: {plan.name} ({billing_interval.value})",
            plan_id=plan_id,
            billing_interval=billing_interval,
            subscription_id=None,
        )
        await self.create_payment_intent(payment)
        payment_id = payment.id
        await self.db.commit()

        provider = create_card_provider(payment_provider)
        notification_url = payment_webhook_url(payment_provider)
        result = await provider.create_checkout(
            amount=price,
            currency=plan.currency.value,
            order_id=str(payment_id),
            description=f"Alloya — {plan.name}",
            customer_email=customer_email,
            success_url=success_url,
            fail_url=fail_url,
            notification_url=notification_url,
            account_id=str(workspace_id),
            metadata={
                "workspace_id": str(workspace_id),
                "plan_id": str(plan_id),
                "payment_id": str(payment_id),
                "billing_interval": billing_interval.value,
            },
        )

        payment = await self._record_payment_setup(
            payment_id,
            result.provider_payment_id,
            {"checkout_token": result.checkout_token, "redirect_url": result.redirect_url},
            result.success,
            result.error,
        )
        await self.db.commit()
        if payment.status == PaymentStatusEnum.FAILED:
            logger.warning(f"Checkout provider refused payment {payment_id}: {result.error}")
            raise CheckoutProviderError()

        return CheckoutResponse(
            checkout_token=result.checkout_token if payment.status == PaymentStatusEnum.PENDING else None,
            redirect_url=result.redirect_url if payment.status == PaymentStatusEnum.PENDING else CONFIG.BILLING_URL,
            payment_id=payment_id,
        )

    async def get_wire_invoice_metadata(self, profile: LegalEntityProfile) -> dict[str, Any] | None:
        if profile.invoice_number is None or profile.invoiced_via not in WIRE_PROVIDERS:
            return None
        result = await self.db.execute(
            select(Payment)
            .where(
                Payment.workspace_id == profile.workspace_id,
                Payment.payment_provider == profile.invoiced_via,
                Payment.provider_data["invoice_number"].astext == profile.invoice_number,
            )
            .order_by(Payment.created_at.desc())
            .limit(1)
        )
        payment = result.scalar_one_or_none()
        return payment.provider_data if payment and payment.provider_data else None

    async def build_legal_entity_profile_response(self, profile: LegalEntityProfile) -> LegalEntityProfileResponse:
        response = LegalEntityProfileResponse.model_validate(profile)
        if profile.status not in (LegalEntityProfileStatusEnum.INVOICED, LegalEntityProfileStatusEnum.PAID):
            return response
        metadata = await self.get_wire_invoice_metadata(profile)
        if not metadata:
            return response
        return response.model_copy(
            update={
                "invoice_pdf_url": metadata.get("pdf_url"),
                "invoice_cabinet_url": metadata.get("incoming_invoice_url"),
            }
        )

    async def _refuse_wire_payment_pileup(self, workspace_id: UUID, wire_provider: PaymentProviderEnum) -> None:
        pending = (
            await self.db.execute(
                select(func.count())
                .select_from(Payment)
                .where(
                    Payment.workspace_id == workspace_id,
                    Payment.payment_provider == wire_provider,
                    Payment.status == PaymentStatusEnum.PENDING,
                    pending_can_still_settle(utcnow()),
                )
            )
        ).scalar_one()
        if pending >= MAX_PENDING_WIRE_PAYMENTS:
            raise TooManyPendingWirePayments()

    async def _find_pending_wire_payment(
        self,
        order: WireOrder,
        wire_provider: PaymentProviderEnum,
        window: timedelta,
    ) -> Payment | None:
        result = await self.db.execute(
            select(Payment)
            .where(
                Payment.workspace_id == order.workspace_id,
                Payment.payment_provider == wire_provider,
                Payment.plan_id == order.plan_id,
                Payment.amount == order.amount,
                Payment.currency == order.currency,
                Payment.billing_interval == order.billing_interval,
                Payment.subscription_id == order.subscription_id,
                Payment.service_period_start == order.service_period_start,
                Payment.service_period_end == order.service_period_end,
                Payment.status == PaymentStatusEnum.PENDING,
                Payment.created_at >= utcnow() - window,
                Payment.provider_data["channel"].astext == order.channel.value,
            )
            .order_by(Payment.created_at.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def _issue_wire_invoice(self, order: WireOrder) -> Payment:
        wire_provider = CONFIG.PRIMARY_WIRE_PROVIDER
        if wire_provider not in WIRE_PROVIDERS:
            raise RuntimeError(f"PRIMARY_WIRE_PROVIDER must be a wire rail, got {wire_provider}")

        now = utcnow()

        await self._lock_purchase_workspace(order.workspace_id)

        profile_result = await lock_rows(
            self.db, select(LegalEntityProfile).where(LegalEntityProfile.workspace_id == order.workspace_id)
        )
        profile = profile_result.scalar_one_or_none()
        if profile is None:
            raise LegalEntityProfileRequired()
        if not profile.entity_name or not profile.tax_id or not profile.contact_email:
            raise LegalEntityProfileIncomplete()

        existing_payment = await self._find_pending_wire_payment(order, wire_provider, WIRE_INVOICE_DEBOUNCE)
        if existing_payment is not None:
            if existing_payment.provider_transaction_id is None:
                raise PaymentSetupPending()
            logger.info(
                f"Wire invoice debounce: returning in-flight Payment {existing_payment.id} "
                f"for workspace {order.workspace_id}"
            )
            return existing_payment

        if order.initiator is PaymentInitiatorEnum.CUSTOMER:
            await self._refuse_wire_payment_pileup(order.workspace_id, wire_provider)

        invoice_number = await self._next_order_reference()
        payer_name = profile.entity_name
        payer_tax_id = profile.tax_id
        payer_kpp = profile.kpp
        contact_email = profile.contact_email
        contact_phone = profile.contact_phone

        payment = Payment(
            workspace_id=order.workspace_id,
            amount=order.amount,
            currency=order.currency,
            status=PaymentStatusEnum.PENDING,
            payment_provider=wire_provider,
            description=order.description,
            plan_id=order.plan_id,
            billing_interval=order.billing_interval,
            subscription_id=order.subscription_id,
            service_period_start=order.service_period_start,
            service_period_end=order.service_period_end,
            provider_data={"channel": order.channel, "invoice_number": invoice_number},
        )
        await self.create_payment_intent(payment)
        payment_id = payment.id
        await self.db.commit()

        provider = create_wire_provider(wire_provider)
        invoice_result = await provider.create_invoice(
            invoice_number=invoice_number,
            amount=order.amount,
            currency=order.currency.value,
            description=order.purpose,
            payer_name=payer_name,
            payer_tax_id=payer_tax_id,
            payer_kpp=payer_kpp,
            contact_email=contact_email,
            contact_phone=contact_phone,
            due_date_days=WIRE_INVOICE_DUE_DAYS,
        )

        payment = await self._record_payment_setup(
            payment_id,
            invoice_result.invoice_id,
            {
                **(invoice_result.metadata or {}),
                "channel": PaymentChannelEnum.INVOICE,
                "invoice_number": invoice_number,
                "pdf_url": invoice_result.pdf_url,
                "incoming_invoice_url": invoice_result.incoming_invoice_url,
            },
            invoice_result.success,
            invoice_result.error,
        )
        if payment.status == PaymentStatusEnum.FAILED:
            await self.db.commit()
            logger.warning(f"Wire provider refused invoice {payment_id}: {invoice_result.error}")
            raise InvoiceProviderError()

        profile = (
            await lock_and_refresh(
                self.db, select(LegalEntityProfile).where(LegalEntityProfile.workspace_id == order.workspace_id)
            )
        ).scalar_one_or_none()
        if (
            profile is not None
            and order.plan_id is not None
            and payment.status in (PaymentStatusEnum.PENDING, PaymentStatusEnum.SUCCEEDED)
            and (profile.invoiced_at is None or profile.invoiced_at <= now)
        ):
            service_paid = payment.status == PaymentStatusEnum.SUCCEEDED and await self.db.scalar(
                select(select(Invoice.id).where(Invoice.payment_id == payment.id).exists())
            )
            profile.status = (
                LegalEntityProfileStatusEnum.PAID if service_paid else LegalEntityProfileStatusEnum.INVOICED
            )
            profile.invoice_number = invoice_number
            profile.invoice_requested_at = profile.invoice_requested_at or now
            profile.invoiced_at = now
            profile.invoiced_via = wire_provider

        await self.db.commit()
        logger.info(
            f"Wire invoice issued: workspace={order.workspace_id} plan={order.plan_id} "
            f"interval={order.billing_interval.value if order.billing_interval else None} "
            f"provider={wire_provider.value} invoice_number={invoice_number} "
            f"bank_invoice_id={invoice_result.invoice_id} amount={order.amount}"
        )
        return payment

    async def _issue_sbp_payment(self, order: WireOrder) -> tuple[Payment, str]:
        wire_provider = CONFIG.PRIMARY_WIRE_PROVIDER
        if wire_provider not in WIRE_PROVIDERS:
            raise RuntimeError(f"PRIMARY_WIRE_PROVIDER must be a wire rail, got {wire_provider}")

        await self._lock_purchase_workspace(order.workspace_id)

        existing_payment = await self._find_pending_wire_payment(order, wire_provider, CHECKOUT_DEBOUNCE)
        if existing_payment is not None:
            if not (existing_payment.provider_data or {}).get("deeplink"):
                raise PaymentSetupPending()
            logger.info(
                f"SBP debounce: returning in-flight Payment {existing_payment.id} for workspace {order.workspace_id}"
            )
            return existing_payment, existing_payment.provider_data["deeplink"]

        if order.initiator is PaymentInitiatorEnum.CUSTOMER:
            await self._refuse_wire_payment_pileup(order.workspace_id, wire_provider)

        order_ref = await self._next_order_reference()
        purpose = f"{order.purpose}, № {order_ref}. Без НДС."

        payment = Payment(
            workspace_id=order.workspace_id,
            amount=order.amount,
            currency=order.currency,
            status=PaymentStatusEnum.PENDING,
            payment_provider=wire_provider,
            description=order.description,
            plan_id=order.plan_id,
            billing_interval=order.billing_interval,
            subscription_id=order.subscription_id,
            service_period_start=order.service_period_start,
            service_period_end=order.service_period_end,
            provider_data={"channel": order.channel, "order_ref": order_ref},
        )
        await self.create_payment_intent(payment)
        payment_id = payment.id
        await self.db.commit()

        provider = create_wire_provider(wire_provider)
        result = await provider.create_sbp_qr_link(amount=order.amount, purpose=purpose, ttl_days=1)

        complete = result.success and result.qr_id is not None and result.deeplink is not None
        payment = await self._record_payment_setup(
            payment_id,
            result.qr_id,
            {
                "channel": PaymentChannelEnum.SBP_B2B,
                "qr_id": result.qr_id,
                "deeplink": result.deeplink,
                "order_ref": order_ref,
            },
            complete,
            result.error if not result.success else "provider returned success but missing qr_id/deeplink",
        )
        await self.db.commit()
        if payment.status == PaymentStatusEnum.FAILED:
            logger.warning(f"Wire provider refused SBP payment {payment_id}: {result.error}")
            raise SbpProviderError()

        logger.info(
            f"SBP B2B QR issued: workspace={order.workspace_id} plan={order.plan_id} "
            f"qr_id={result.qr_id} order_ref={order_ref} amount={order.amount}"
        )
        return payment, result.deeplink if payment.status == PaymentStatusEnum.PENDING else CONFIG.BILLING_URL

    async def create_invoice_for_subscription(
        self,
        workspace_id: UUID,
        plan_id: UUID,
        billing_interval: BillingIntervalEnum,
        is_renewal: bool,
        subscription_id: UUID | None,
    ) -> Payment:
        plan = await self.get_plan_by_id(plan_id)
        if plan is None:
            raise BillingPlanUnavailable()
        service_period_start = service_period_end = None
        if is_renewal:
            await self._lock_purchase_workspace(workspace_id)
            subscription = (
                await lock_and_refresh(
                    self.db,
                    select(Subscription).where(
                        Subscription.id == subscription_id,
                        Subscription.workspace_id == workspace_id,
                        Subscription.plan_id == plan_id,
                        Subscription.billing_interval == billing_interval,
                        Subscription.status.in_([SubscriptionStatusEnum.ACTIVE, SubscriptionStatusEnum.PAST_DUE]),
                    ),
                )
            ).scalar_one_or_none()
            if subscription is None:
                raise BillingPlanUnavailable()
            service_period_start, service_period_end = renewal_bounds(subscription, billing_interval)
        elif not plan.is_active or subscription_id is not None:
            raise BillingPlanUnavailable()
        if plan.currency != CurrencyEnum.RUB:
            raise RubWirePlanRequired()

        price = plan.yearly_price if billing_interval == BillingIntervalEnum.YEARLY else plan.monthly_price
        if price <= 0:
            raise FreePlanPayment()

        if not is_renewal:
            await self._refuse_if_already_subscribed(workspace_id)

        return await self._issue_wire_invoice(
            WireOrder(
                workspace_id=workspace_id,
                amount=price,
                currency=plan.currency,
                description=f"{'Renewal' if is_renewal else 'Subscription'}: {plan.name} ({billing_interval.value})",
                purpose=f"Подписка аллоя — {plan_display_name(plan)} ({BILLING_INTERVAL_RU[billing_interval]})",
                plan_id=plan_id,
                billing_interval=billing_interval,
                subscription_id=subscription_id,
                service_period_start=service_period_start,
                service_period_end=service_period_end,
                channel=PaymentChannelEnum.INVOICE,
                initiator=PaymentInitiatorEnum.SYSTEM if is_renewal else PaymentInitiatorEnum.CUSTOMER,
            )
        )

    async def create_sbp_payment_for_subscription(
        self,
        workspace_id: UUID,
        plan_id: UUID,
        billing_interval: BillingIntervalEnum,
    ) -> tuple[Payment, str]:
        plan = await self.get_plan_by_id(plan_id)
        if not plan or not plan.is_active:
            raise BillingPlanUnavailable()
        if plan.currency != CurrencyEnum.RUB:
            raise RubSbpPlanRequired()

        price = plan.yearly_price if billing_interval == BillingIntervalEnum.YEARLY else plan.monthly_price
        if price <= 0:
            raise FreePlanPayment()

        await self._refuse_if_already_subscribed(workspace_id)

        return await self._issue_sbp_payment(
            WireOrder(
                workspace_id=workspace_id,
                amount=price,
                currency=plan.currency,
                description=f"SBP B2B subscription: {plan.name} ({billing_interval.value})",
                purpose=f"Подписка аллоя — {plan_display_name(plan)} ({BILLING_INTERVAL_RU[billing_interval]})",
                plan_id=plan_id,
                billing_interval=billing_interval,
                subscription_id=None,
                service_period_start=None,
                service_period_end=None,
                channel=PaymentChannelEnum.SBP_B2B,
                initiator=PaymentInitiatorEnum.CUSTOMER,
            )
        )

    async def _ensure_topup_allowed(self, workspace_id: UUID, amount: int) -> CurrencyEnum:
        workspace = await self._lock_purchase_workspace(workspace_id)
        currency = workspace.billing_currency
        if amount < TOPUP_MIN_KOPECKS:
            raise TopupAmountTooLow(TOPUP_MIN_KOPECKS, currency)
        if amount > TOPUP_MAX_KOPECKS:
            raise TopupAmountTooHigh(TOPUP_MAX_KOPECKS, currency)
        subscription = await lock_workspace_subscription(self.db, workspace_id)
        if subscription is None:
            raise TopupSubscriptionRequired()
        if subscription.status == SubscriptionStatusEnum.TRIALING:
            raise TrialTopupUnavailable()
        return currency

    async def _ensure_wire_topup_allowed(self, workspace_id: UUID, amount: int) -> CurrencyEnum:
        currency = await self._ensure_topup_allowed(workspace_id, amount)
        if currency != CurrencyEnum.RUB:
            raise RubWireTopupRequired()
        return currency

    async def create_invoice_for_topup(self, workspace_id: UUID, amount: int) -> Payment:
        currency = await self._ensure_wire_topup_allowed(workspace_id, amount)
        return await self._issue_wire_invoice(
            WireOrder(
                workspace_id=workspace_id,
                amount=amount,
                currency=currency,
                description=f"Wire balance topup: {format_amount(amount, currency)}",
                purpose="Пополнение баланса аллоя",
                plan_id=None,
                billing_interval=None,
                subscription_id=None,
                service_period_start=None,
                service_period_end=None,
                channel=PaymentChannelEnum.INVOICE,
                initiator=PaymentInitiatorEnum.CUSTOMER,
            )
        )

    async def create_sbp_payment_for_topup(self, workspace_id: UUID, amount: int) -> tuple[Payment, str]:
        currency = await self._ensure_wire_topup_allowed(workspace_id, amount)
        return await self._issue_sbp_payment(
            WireOrder(
                workspace_id=workspace_id,
                amount=amount,
                currency=currency,
                description=f"SBP B2B balance topup: {format_amount(amount, currency)}",
                purpose="Пополнение баланса аллоя",
                plan_id=None,
                billing_interval=None,
                subscription_id=None,
                service_period_start=None,
                service_period_end=None,
                channel=PaymentChannelEnum.SBP_B2B,
                initiator=PaymentInitiatorEnum.CUSTOMER,
            )
        )

    async def create_topup(
        self,
        workspace_id: UUID,
        amount: int,
        payment_provider: PaymentProviderEnum,
        customer_email: str,
        success_url: str,
        fail_url: str,
    ) -> CheckoutResponse:
        currency = await self._ensure_topup_allowed(workspace_id, amount)

        if payment_provider not in CARD_PROVIDERS:
            raise CardTopupUnsupported()

        return await self._create_card_topup(
            workspace_id,
            amount,
            payment_provider,
            customer_email,
            success_url,
            fail_url,
            currency,
        )

    async def _create_card_topup(
        self,
        workspace_id: UUID,
        amount: int,
        payment_provider: PaymentProviderEnum,
        customer_email: str,
        success_url: str,
        fail_url: str,
        currency: CurrencyEnum,
    ) -> CheckoutResponse:
        await self._lock_purchase_workspace(workspace_id)
        amount_label = format_amount(amount, currency)
        payment = Payment(
            workspace_id=workspace_id,
            amount=amount,
            currency=currency,
            status=PaymentStatusEnum.PENDING,
            payment_provider=payment_provider,
            description=f"Balance topup: {amount_label}",
        )
        await self.create_payment_intent(payment)
        payment_id = payment.id
        await self.db.commit()

        provider = create_card_provider(payment_provider)
        notification_url = payment_webhook_url(payment_provider)

        result = await provider.create_checkout(
            amount=amount,
            currency=currency.value,
            order_id=str(payment_id),
            description=f"Alloya — balance topup ({amount_label})",
            customer_email=customer_email,
            success_url=success_url,
            fail_url=fail_url,
            notification_url=notification_url,
            account_id=str(workspace_id),
            metadata={
                "workspace_id": str(workspace_id),
                "payment_id": str(payment_id),
                "kind": "topup",
            },
        )

        payment = await self._record_payment_setup(
            payment_id,
            result.provider_payment_id,
            {"checkout_token": result.checkout_token, "redirect_url": result.redirect_url},
            result.success,
            result.error,
        )
        await self.db.commit()
        if payment.status == PaymentStatusEnum.FAILED:
            logger.warning(f"Top-up provider refused payment {payment.id}: {result.error}")
            raise TopupProviderError()

        return CheckoutResponse(
            checkout_token=result.checkout_token if payment.status == PaymentStatusEnum.PENDING else None,
            redirect_url=result.redirect_url if payment.status == PaymentStatusEnum.PENDING else CONFIG.BILLING_URL,
            payment_id=payment_id,
        )
