import logging
from dataclasses import dataclass
from datetime import timedelta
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
from src.models.billing import LegalEntityProfile, Payment
from src.models.workspace import Workspace
from src.schemas.billing import CheckoutResponse
from src.schemas.workspace import LegalEntityProfileResponse
from src.utils.billing_dates import generate_order_ref
from src.utils.currency import format_amount
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

TOPUP_MIN_KOPECKS = 10_000  # 100 ₽
TOPUP_MAX_KOPECKS = 100_000_000  # 1 000 000 ₽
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
    channel: PaymentChannelEnum
    initiator: PaymentInitiatorEnum


class PurchaseMixin:
    async def _refuse_if_already_subscribed(self, workspace_id: UUID) -> None:
        await lock_rows(self.db, select(Workspace).where(Workspace.id == workspace_id))
        existing = await self.get_subscription(workspace_id)
        if existing is not None and existing.status == SubscriptionStatusEnum.ACTIVE:
            raise ValueError("У рабочего пространства уже есть активная подписка. Используйте смену плана.")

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
        # TRIALING → ACTIVE converts in place.
        if payment_provider not in CARD_PROVIDERS:
            raise ValueError("Этот способ оплаты не поддерживает оплату картой")

        plan = await self.get_plan_by_id(plan_id)
        if not plan:
            raise ValueError("План не найден")

        if not plan.is_active:
            raise ValueError("План недоступен")

        price = plan.yearly_price if billing_interval == BillingIntervalEnum.YEARLY else plan.monthly_price
        if price <= 0:
            raise ValueError("Нельзя оформить оплату бесплатного плана")

        now = utcnow()

        await self._refuse_if_already_subscribed(workspace_id)

        existing = await self.db.execute(
            select(Payment)
            .where(
                Payment.workspace_id == workspace_id,
                Payment.payment_provider == payment_provider,
                Payment.plan_id == plan_id,
                Payment.status == PaymentStatusEnum.PENDING,
                Payment.created_at >= now - CHECKOUT_DEBOUNCE,
            )
            .order_by(Payment.created_at.desc())
            .limit(1)
        )
        existing_payment = existing.scalar_one_or_none()
        if existing_payment is not None and existing_payment.provider_data:
            logger.info(
                f"Checkout debounce: returning in-flight Payment {existing_payment.id} for workspace {workspace_id}"
            )
            return CheckoutResponse(
                checkout_token=existing_payment.provider_data.get("checkout_token"),
                redirect_url=existing_payment.provider_data.get("redirect_url"),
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
        self.db.add(payment)
        await self.db.flush()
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

        payment = (await lock_and_refresh(self.db, select(Payment).where(Payment.id == payment_id))).scalar_one()

        if not result.success:
            payment.status = PaymentStatusEnum.FAILED
            payment.provider_data = {**(payment.provider_data or {}), "error": result.error}
            await self.db.commit()
            raise ValueError(f"Не удалось создать платёж: {result.error}")

        payment.provider_transaction_id = result.provider_payment_id
        payment.provider_data = {
            "checkout_token": result.checkout_token,
            "redirect_url": result.redirect_url,
        }
        await self.db.commit()

        return CheckoutResponse(
            checkout_token=result.checkout_token,
            redirect_url=result.redirect_url,
            payment_id=payment_id,
        )

    async def get_pending_wire_invoice_metadata(self, workspace_id: UUID) -> dict[str, Any] | None:
        result = await self.db.execute(
            select(Payment)
            .where(
                Payment.workspace_id == workspace_id,
                Payment.payment_provider.in_(WIRE_PROVIDERS),
                Payment.status == PaymentStatusEnum.PENDING,
                Payment.provider_data["invoice_number"].astext.isnot(None),
            )
            .order_by(Payment.created_at.desc())
            .limit(1)
        )
        payment = result.scalar_one_or_none()
        return payment.provider_data if payment and payment.provider_data else None

    async def build_legal_entity_profile_response(self, profile: LegalEntityProfile) -> LegalEntityProfileResponse:
        response = LegalEntityProfileResponse.model_validate(profile)
        if profile.status != LegalEntityProfileStatusEnum.INVOICED:
            return response
        metadata = await self.get_pending_wire_invoice_metadata(profile.workspace_id)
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
                )
            )
        ).scalar_one()
        if pending >= MAX_PENDING_WIRE_PAYMENTS:
            raise ValueError(
                "Слишком много неоплаченных счетов и QR-кодов. Оплатите один из выставленных "
                "или дождитесь истечения их срока, чтобы создать новый."
            )

    async def _find_pending_wire_payment(
        self,
        workspace_id: UUID,
        wire_provider: PaymentProviderEnum,
        plan_id: UUID | None,
        amount: int,
        window: timedelta,
        channel: PaymentChannelEnum,
    ) -> Payment | None:
        plan_scope = Payment.plan_id == plan_id if plan_id is not None else Payment.plan_id.is_(None)
        result = await self.db.execute(
            select(Payment)
            .where(
                Payment.workspace_id == workspace_id,
                Payment.payment_provider == wire_provider,
                plan_scope,
                Payment.amount == amount,
                Payment.status == PaymentStatusEnum.PENDING,
                Payment.created_at >= utcnow() - window,
                Payment.provider_data["channel"].astext == channel.value,
            )
            .order_by(Payment.created_at.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def _issue_wire_invoice(self, order: WireOrder) -> Payment:
        wire_provider = CONFIG.PRIMARY_WIRE_PROVIDER
        if wire_provider not in WIRE_PROVIDERS:
            raise ValueError(f"PRIMARY_WIRE_PROVIDER must be a wire rail, got {wire_provider}")

        now = utcnow()

        await lock_rows(self.db, select(Workspace).where(Workspace.id == order.workspace_id))

        profile_result = await lock_rows(
            self.db, select(LegalEntityProfile).where(LegalEntityProfile.workspace_id == order.workspace_id)
        )
        profile = profile_result.scalar_one_or_none()
        if profile is None:
            raise ValueError("Перед запросом счёта заполните реквизиты юридического лица")
        if not profile.entity_name or not profile.tax_id or not profile.contact_email:
            raise ValueError(
                "В профиле юр. лица не хватает обязательных полей (название, налоговый ID, email для счёта)"
            )

        existing_payment = await self._find_pending_wire_payment(
            order.workspace_id,
            wire_provider,
            order.plan_id,
            order.amount,
            WIRE_INVOICE_DEBOUNCE,
            order.channel,
        )
        if existing_payment is not None:
            logger.info(
                f"Wire invoice debounce: returning in-flight Payment {existing_payment.id} "
                f"for workspace {order.workspace_id}"
            )
            return existing_payment

        if order.initiator is PaymentInitiatorEnum.CUSTOMER:
            await self._refuse_wire_payment_pileup(order.workspace_id, wire_provider)

        invoice_number = generate_order_ref(now)
        # Snapshot payer fields before the commit drops the profile lock.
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
            provider_data={"channel": order.channel},
        )
        self.db.add(payment)
        await self.db.flush()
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

        payment = (await lock_rows(self.db, select(Payment).where(Payment.id == payment_id))).scalar_one()

        if not invoice_result.success:
            payment.status = PaymentStatusEnum.FAILED
            payment.provider_data = {**(payment.provider_data or {}), "error": invoice_result.error}
            await self.db.commit()
            raise ValueError(f"Не удалось выставить счёт: {invoice_result.error}")

        payment.provider_transaction_id = invoice_result.invoice_id
        payment.provider_data = {
            "channel": PaymentChannelEnum.INVOICE,
            "invoice_number": invoice_number,
            "pdf_url": invoice_result.pdf_url,
            "incoming_invoice_url": invoice_result.incoming_invoice_url,
            **(invoice_result.metadata or {}),
        }

        profile = (
            await lock_and_refresh(
                self.db, select(LegalEntityProfile).where(LegalEntityProfile.workspace_id == order.workspace_id)
            )
        ).scalar_one_or_none()
        if profile is not None and order.plan_id is not None:
            profile.status = LegalEntityProfileStatusEnum.INVOICED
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
            raise ValueError(f"PRIMARY_WIRE_PROVIDER must be a wire rail, got {wire_provider}")

        now = utcnow()

        await lock_rows(self.db, select(Workspace).where(Workspace.id == order.workspace_id))

        existing_payment = await self._find_pending_wire_payment(
            order.workspace_id,
            wire_provider,
            order.plan_id,
            order.amount,
            CHECKOUT_DEBOUNCE,
            order.channel,
        )
        if (
            existing_payment is not None
            and existing_payment.provider_data
            and existing_payment.provider_data.get("deeplink")
        ):
            logger.info(
                f"SBP debounce: returning in-flight Payment {existing_payment.id} for workspace {order.workspace_id}"
            )
            return existing_payment, existing_payment.provider_data["deeplink"]

        if order.initiator is PaymentInitiatorEnum.CUSTOMER:
            await self._refuse_wire_payment_pileup(order.workspace_id, wire_provider)

        order_ref = generate_order_ref(now)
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
            provider_data={"channel": order.channel},
        )
        self.db.add(payment)
        await self.db.flush()
        payment_id = payment.id
        await self.db.commit()

        provider = create_wire_provider(wire_provider)
        result = await provider.create_sbp_qr_link(amount=order.amount, purpose=purpose, ttl_days=1)

        payment = (await lock_rows(self.db, select(Payment).where(Payment.id == payment_id))).scalar_one()

        if not result.success:
            payment.status = PaymentStatusEnum.FAILED
            payment.provider_data = {**(payment.provider_data or {}), "error": result.error}
            await self.db.commit()
            raise ValueError(f"Не удалось создать платёж СБП: {result.error}")

        if result.qr_id is None or result.deeplink is None:
            payment.status = PaymentStatusEnum.FAILED
            payment.provider_data = {
                **(payment.provider_data or {}),
                "error": "provider returned success but missing qr_id/deeplink",
            }
            await self.db.commit()
            raise ValueError(f"SBP provider returned success but missing fields: {result}")

        payment.provider_transaction_id = result.qr_id
        payment.provider_data = {
            "channel": PaymentChannelEnum.SBP_B2B,
            "qr_id": result.qr_id,
            "deeplink": result.deeplink,
            "order_ref": order_ref,
        }
        await self.db.commit()

        logger.info(
            f"SBP B2B QR issued: workspace={order.workspace_id} plan={order.plan_id} "
            f"qr_id={result.qr_id} order_ref={order_ref} amount={order.amount}"
        )
        return payment, result.deeplink

    async def create_invoice_for_subscription(
        self,
        workspace_id: UUID,
        plan_id: UUID,
        billing_interval: BillingIntervalEnum,
        is_renewal: bool,
        subscription_id: UUID | None,
    ) -> Payment:
        plan = await self.get_plan_by_id(plan_id)
        if not plan or not plan.is_active:
            raise ValueError("План не найден или недоступен")
        if plan.currency != CurrencyEnum.RUB:
            raise ValueError("Безналичная оплата доступна только для тарифов в рублях")

        price = plan.yearly_price if billing_interval == BillingIntervalEnum.YEARLY else plan.monthly_price
        if price <= 0:
            raise ValueError("Нельзя выставить счёт на бесплатный план")

        if not is_renewal:
            await self._refuse_if_already_subscribed(workspace_id)

        return await self._issue_wire_invoice(
            WireOrder(
                workspace_id=workspace_id,
                amount=price,
                currency=plan.currency,
                description=f"{'Renewal' if is_renewal else 'Subscription'}: {plan.name} ({billing_interval.value})",
                purpose=f"Подписка аллоя — {plan.name} ({billing_interval.value})",
                plan_id=plan_id,
                billing_interval=billing_interval,
                subscription_id=subscription_id,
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
            raise ValueError("План не найден или недоступен")
        if plan.currency != CurrencyEnum.RUB:
            raise ValueError("Оплата через СБП доступна только для тарифов в рублях")

        price = plan.yearly_price if billing_interval == BillingIntervalEnum.YEARLY else plan.monthly_price
        if price <= 0:
            raise ValueError("Нельзя выставить счёт на бесплатный план")

        await self._refuse_if_already_subscribed(workspace_id)

        return await self._issue_sbp_payment(
            WireOrder(
                workspace_id=workspace_id,
                amount=price,
                currency=plan.currency,
                description=f"SBP B2B subscription: {plan.name} ({billing_interval.value})",
                purpose=f"Оплата подписки аллоя — {plan.name} ({billing_interval.value})",
                plan_id=plan_id,
                billing_interval=billing_interval,
                subscription_id=None,
                channel=PaymentChannelEnum.SBP_B2B,
                initiator=PaymentInitiatorEnum.CUSTOMER,
            )
        )

    async def _ensure_topup_allowed(self, workspace_id: UUID, amount: int) -> None:
        if amount < TOPUP_MIN_KOPECKS:
            raise ValueError(f"Минимальная сумма пополнения — {TOPUP_MIN_KOPECKS} копеек")
        if amount > TOPUP_MAX_KOPECKS:
            raise ValueError(f"Максимальная сумма пополнения — {TOPUP_MAX_KOPECKS} копеек")
        subscription = await self.get_subscription(workspace_id)
        if subscription is None:
            raise ValueError("Пополнение доступно после оформления подписки")
        if subscription.status == SubscriptionStatusEnum.TRIALING:
            raise ValueError("Пополнение доступно после выбора тарифа — на пробном периоде баланс не расходуется")

    async def _ensure_wire_topup_allowed(self, workspace_id: UUID, amount: int) -> CurrencyEnum:
        await self._ensure_topup_allowed(workspace_id, amount)
        currency = await self.get_workspace_currency(workspace_id)
        if currency != CurrencyEnum.RUB:
            raise ValueError("Пополнение по безналу доступно только в рублях")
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
        await self._ensure_topup_allowed(workspace_id, amount)

        if payment_provider not in CARD_PROVIDERS:
            raise ValueError("Этот способ оплаты не поддерживает пополнение картой")

        return await self._create_card_topup(
            workspace_id,
            amount,
            payment_provider,
            customer_email,
            success_url,
            fail_url,
        )

    async def _create_card_topup(
        self,
        workspace_id: UUID,
        amount: int,
        payment_provider: PaymentProviderEnum,
        customer_email: str,
        success_url: str,
        fail_url: str,
    ) -> CheckoutResponse:
        currency = await self.get_workspace_currency(workspace_id)
        amount_label = format_amount(amount, currency)
        payment = Payment(
            workspace_id=workspace_id,
            amount=amount,
            currency=currency,
            status=PaymentStatusEnum.PENDING,
            payment_provider=payment_provider,
            description=f"Balance topup: {amount_label}",
        )
        self.db.add(payment)
        await self.db.flush()

        provider = create_card_provider(payment_provider)
        notification_url = payment_webhook_url(payment_provider)

        result = await provider.create_checkout(
            amount=amount,
            currency=currency.value,
            order_id=str(payment.id),
            description=f"Alloya — balance topup ({amount_label})",
            customer_email=customer_email,
            success_url=success_url,
            fail_url=fail_url,
            notification_url=notification_url,
            account_id=str(workspace_id),
            metadata={
                "workspace_id": str(workspace_id),
                "payment_id": str(payment.id),
                "kind": "topup",
            },
        )

        if not result.success:
            payment.status = PaymentStatusEnum.FAILED
            await self.db.commit()
            raise ValueError(f"Не удалось оформить пополнение: {result.error}")

        payment.provider_transaction_id = result.provider_payment_id
        await self.db.commit()

        return CheckoutResponse(
            checkout_token=result.checkout_token,
            redirect_url=result.redirect_url,
            payment_id=payment.id,
        )
