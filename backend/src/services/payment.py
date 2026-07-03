import logging
from datetime import timedelta
from typing import Any
from uuid import UUID

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload

from src.config import CONFIG
from src.enums.billing import (
    BillingIntervalEnum,
    CostCategoryEnum,
    LegalEntityProfileStatusEnum,
    PaymentChannelEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
)
from src.enums.common import CurrencyEnum
from src.infrastructure.db import get_db
from src.infrastructure.payments.base import WIRE_PROVIDERS, WebhookEvent, WebhookEventType
from src.infrastructure.payments.factory import create_payment_provider
from src.integrations.crypto import IntegrationCrypto, get_default_crypto
from src.models.billing import BillingPlan, LegalEntityProfile, Payment, PaymentMethod, Subscription
from src.models.cost_event import CostEvent
from src.models.workspace import Workspace
from src.schemas.billing import ChangePlanResponse, CheckoutResponse, InvoiceResponse, SubscriptionResponse
from src.schemas.workspace import LegalEntityProfileResponse
from src.services.billing import on_payment_credited
from src.services.invoice import InvoiceService
from src.services.workspace import get_workspace_owner_email
from src.utils.billing_dates import generate_order_ref, next_billing_date, prorate_amount
from src.utils.currency import format_amount
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

TOPUP_MIN_KOPECKS = 10_000  # 100 ₽
WIRE_INVOICE_DEBOUNCE = timedelta(hours=1)
CHECKOUT_DEBOUNCE = timedelta(minutes=5)
AUTO_RELOAD_DEBOUNCE = timedelta(minutes=2)


class PaymentService:
    def __init__(self, db: AsyncSession, crypto: IntegrationCrypto | None = None):
        self.db = db
        # Tests inject alternate crypto for key-rotation drills.
        self.crypto = crypto if crypto is not None else get_default_crypto()

    async def record_refund(
        self,
        provider_transaction_id: str,
        refunded_amount: int,
        refund_id: str | None = None,
    ) -> Payment | None:
        if refunded_amount <= 0:
            raise ValueError("refunded_amount_must_be_positive")
        payment = (
            await self.db.execute(
                select(Payment).where(Payment.provider_transaction_id == provider_transaction_id).with_for_update()
            )
        ).scalar_one_or_none()
        if payment is None:
            return None
        if refund_id is not None:
            processed = list((payment.provider_data or {}).get("processed_refund_ids", []))
            if refund_id in processed:
                return payment
            payment.provider_data = {**(payment.provider_data or {}), "processed_refund_ids": [*processed, refund_id]}
        new_total = min(payment.amount, payment.refunded_amount + refunded_amount)
        newly_refunded = new_total - payment.refunded_amount  # 0 once the cap is hit → replay-safe
        payment.refunded_amount = new_total
        payment.refunded_at = utcnow()
        if newly_refunded > 0 and payment.plan_id is None:
            subscription = (
                await self.db.execute(
                    select(Subscription).where(Subscription.workspace_id == payment.workspace_id).with_for_update()
                )
            ).scalar_one_or_none()
            if subscription is not None and subscription.credit_balance > 0:
                clawed = min(subscription.credit_balance, newly_refunded)
                subscription.credit_balance -= clawed
                self.db.add(
                    CostEvent(
                        workspace_id=payment.workspace_id,
                        category=CostCategoryEnum.REFUND_CLAWBACK.value,
                        amount_minor=clawed,
                        currency=CONFIG.DEFAULT_CURRENCY,
                        source="refund",
                        detail={"payment_id": str(payment.id), "provider_transaction_id": provider_transaction_id},
                    )
                )
        await self.db.commit()
        return payment

    async def list_active_plans(self) -> list[BillingPlan]:
        result = await self.db.execute(
            select(BillingPlan).where(BillingPlan.is_active).order_by(BillingPlan.sort_order)
        )
        return list(result.scalars().all())

    async def get_plan_by_id(self, plan_id: UUID) -> BillingPlan | None:
        result = await self.db.execute(select(BillingPlan).where(BillingPlan.id == plan_id))
        return result.scalar_one_or_none()

    async def get_plan_by_slug(self, slug: str) -> BillingPlan | None:
        result = await self.db.execute(select(BillingPlan).where(BillingPlan.slug == slug))
        return result.scalar_one_or_none()

    async def get_subscription(self, workspace_id: UUID) -> Subscription | None:
        result = await self.db.execute(
            select(Subscription).options(joinedload(Subscription.plan)).where(Subscription.workspace_id == workspace_id)
        )
        return result.scalar_one_or_none()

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
        plan = await self.get_plan_by_id(plan_id)
        if not plan:
            raise ValueError("План не найден")

        if not plan.is_active:
            raise ValueError("План недоступен")

        price = plan.yearly_price if billing_interval == BillingIntervalEnum.YEARLY else plan.monthly_price
        if price <= 0:
            raise ValueError("Нельзя оформить оплату бесплатного плана")

        now = utcnow()

        await self.db.execute(select(Workspace).where(Workspace.id == workspace_id).with_for_update())

        existing_sub = await self.get_subscription(workspace_id)
        if existing_sub and existing_sub.status == SubscriptionStatusEnum.ACTIVE:
            raise ValueError("У рабочего пространства уже есть активная подписка. Используйте смену плана.")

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
        )
        self.db.add(payment)
        await self.db.flush()
        payment_id = payment.id
        await self.db.commit()

        provider = create_payment_provider(payment_provider)
        domain = CONFIG.DOMAIN
        notification_url = f"https://{domain}/api/webhook/payment/{payment_provider.value}"
        result = await provider.create_checkout(
            amount=price,
            currency=plan.currency.value,
            order_id=str(payment_id),
            description=f"Alloya — {plan.name}",
            customer_email=customer_email,
            success_url=success_url,
            fail_url=fail_url,
            notification_url=notification_url,
            metadata={
                "workspace_id": str(workspace_id),
                "plan_id": str(plan_id),
                "payment_id": str(payment_id),
                "billing_interval": billing_interval.value,
            },
        )

        payment = (
            await self.db.execute(select(Payment).where(Payment.id == payment_id).with_for_update())
        ).scalar_one()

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

    async def create_invoice_for_subscription(
        self,
        workspace_id: UUID,
        plan_id: UUID,
        billing_interval: BillingIntervalEnum,
        is_renewal: bool,
        subscription_id: UUID | None,
    ) -> Payment:
        wire_provider = CONFIG.PRIMARY_WIRE_PROVIDER
        if wire_provider not in WIRE_PROVIDERS:
            raise ValueError(f"PRIMARY_WIRE_PROVIDER must be a wire rail, got {wire_provider}")

        plan = await self.get_plan_by_id(plan_id)
        if not plan or not plan.is_active:
            raise ValueError("План не найден или недоступен")
        if plan.currency != CurrencyEnum.RUB:
            raise ValueError("Безналичная оплата доступна только для тарифов в рублях")

        price = plan.yearly_price if billing_interval == BillingIntervalEnum.YEARLY else plan.monthly_price
        if price <= 0:
            raise ValueError("Нельзя выставить счёт на бесплатный план")

        now = utcnow()

        await self.db.execute(select(Workspace).where(Workspace.id == workspace_id).with_for_update())

        existing_sub = await self.get_subscription(workspace_id)
        if not is_renewal and existing_sub and existing_sub.status == SubscriptionStatusEnum.ACTIVE:
            raise ValueError("У рабочего пространства уже есть активная подписка. Используйте смену плана.")

        profile_result = await self.db.execute(
            select(LegalEntityProfile).where(LegalEntityProfile.workspace_id == workspace_id).with_for_update()
        )
        profile = profile_result.scalar_one_or_none()
        if profile is None:
            raise ValueError("Перед запросом счёта заполните реквизиты юридического лица")
        if not profile.entity_name or not profile.tax_id or not profile.contact_email:
            raise ValueError(
                "В профиле юр. лица не хватает обязательных полей (название, налоговый ID, email для счёта)"
            )

        existing = await self.db.execute(
            select(Payment)
            .where(
                Payment.workspace_id == workspace_id,
                Payment.payment_provider == wire_provider,
                Payment.status == PaymentStatusEnum.PENDING,
                Payment.created_at >= now - WIRE_INVOICE_DEBOUNCE,
            )
            .order_by(Payment.created_at.desc())
            .limit(1)
        )
        existing_payment = existing.scalar_one_or_none()
        if existing_payment is not None:
            logger.info(
                f"Wire invoice debounce: returning in-flight Payment {existing_payment.id} for workspace {workspace_id}"
            )
            return existing_payment

        invoice_number = generate_order_ref(now)
        # Snapshot payer fields before the commit drops the profile lock.
        payer_name = profile.entity_name
        payer_tax_id = profile.tax_id
        payer_kpp = profile.kpp
        contact_email = profile.contact_email
        contact_phone = profile.contact_phone

        payment = Payment(
            workspace_id=workspace_id,
            amount=price,
            currency=plan.currency,
            status=PaymentStatusEnum.PENDING,
            payment_provider=wire_provider,
            description=f"{'Renewal' if is_renewal else 'Subscription'}: {plan.name} ({billing_interval.value})",
            plan_id=plan_id,
            billing_interval=billing_interval,
            subscription_id=subscription_id,
        )
        self.db.add(payment)
        await self.db.flush()
        payment_id = payment.id
        await self.db.commit()

        provider = create_payment_provider(wire_provider)
        invoice_result = await provider.create_invoice(
            invoice_number=invoice_number,
            amount=price,
            currency=plan.currency.value,
            description=f"Подписка аллоя — {plan.name} ({billing_interval.value})",
            payer_name=payer_name,
            payer_tax_id=payer_tax_id,
            payer_kpp=payer_kpp,
            contact_email=contact_email,
            contact_phone=contact_phone,
            due_date_days=14,
        )

        payment = (
            await self.db.execute(select(Payment).where(Payment.id == payment_id).with_for_update())
        ).scalar_one()

        if not invoice_result.success:
            payment.status = PaymentStatusEnum.FAILED
            payment.provider_data = {**(payment.provider_data or {}), "error": invoice_result.error}
            await self.db.commit()
            raise ValueError(f"Не удалось выставить счёт: {invoice_result.error}")

        payment.provider_transaction_id = invoice_result.invoice_id
        payment.provider_data = {
            "invoice_number": invoice_number,
            "pdf_url": invoice_result.pdf_url,
            "incoming_invoice_url": invoice_result.incoming_invoice_url,
            **(invoice_result.metadata or {}),
        }

        profile = (
            await self.db.execute(
                select(LegalEntityProfile).where(LegalEntityProfile.workspace_id == workspace_id).with_for_update()
            )
        ).scalar_one_or_none()
        if profile is not None:
            if profile.status != LegalEntityProfileStatusEnum.PAID:
                profile.status = LegalEntityProfileStatusEnum.INVOICED
            profile.invoice_number = invoice_number
            profile.invoice_requested_at = profile.invoice_requested_at or now
            profile.invoiced_at = now
            profile.invoiced_via = wire_provider

        await self.db.commit()
        logger.info(
            f"Wire invoice issued: workspace={workspace_id} plan={plan_id} interval={billing_interval.value} "
            f"provider={wire_provider.value} invoice_number={invoice_number} "
            f"bank_invoice_id={invoice_result.invoice_id} amount={price}"
        )
        return payment

    async def create_sbp_payment_for_subscription(
        self,
        workspace_id: UUID,
        plan_id: UUID,
        billing_interval: BillingIntervalEnum,
    ) -> tuple[Payment, str]:
        wire_provider = CONFIG.PRIMARY_WIRE_PROVIDER
        if wire_provider not in WIRE_PROVIDERS:
            raise ValueError(f"PRIMARY_WIRE_PROVIDER must be a wire rail, got {wire_provider}")

        plan = await self.get_plan_by_id(plan_id)
        if not plan or not plan.is_active:
            raise ValueError("План не найден или недоступен")
        if plan.currency != CurrencyEnum.RUB:
            raise ValueError("Оплата через СБП доступна только для тарифов в рублях")

        price = plan.yearly_price if billing_interval == BillingIntervalEnum.YEARLY else plan.monthly_price
        if price <= 0:
            raise ValueError("Нельзя выставить счёт на бесплатный план")

        now = utcnow()

        await self.db.execute(select(Workspace).where(Workspace.id == workspace_id).with_for_update())

        existing_sub = await self.get_subscription(workspace_id)
        if existing_sub and existing_sub.status == SubscriptionStatusEnum.ACTIVE:
            raise ValueError("У рабочего пространства уже есть активная подписка. Используйте смену плана.")

        existing = await self.db.execute(
            select(Payment)
            .where(
                Payment.workspace_id == workspace_id,
                Payment.payment_provider == wire_provider,
                Payment.plan_id == plan_id,
                Payment.status == PaymentStatusEnum.PENDING,
                Payment.created_at >= now - CHECKOUT_DEBOUNCE,
            )
            .order_by(Payment.created_at.desc())
            .limit(1)
        )
        existing_payment = existing.scalar_one_or_none()
        if (
            existing_payment is not None
            and existing_payment.provider_data
            and existing_payment.provider_data.get("channel") == PaymentChannelEnum.SBP_B2B
            and existing_payment.provider_data.get("deeplink")
        ):
            logger.info(f"SBP debounce: returning in-flight Payment {existing_payment.id} for workspace {workspace_id}")
            return existing_payment, existing_payment.provider_data["deeplink"]

        order_ref = generate_order_ref(now)
        purpose = f"Оплата подписки аллоя — {plan.name} ({billing_interval.value}), № {order_ref}. Без НДС."

        payment = Payment(
            workspace_id=workspace_id,
            amount=price,
            currency=plan.currency,
            status=PaymentStatusEnum.PENDING,
            payment_provider=wire_provider,
            description=f"SBP B2B subscription: {plan.name} ({billing_interval.value})",
            plan_id=plan_id,
            billing_interval=billing_interval,
        )
        self.db.add(payment)
        await self.db.flush()
        payment_id = payment.id
        await self.db.commit()

        provider = create_payment_provider(wire_provider)
        result = await provider.create_sbp_qr_link(amount=price, purpose=purpose, ttl_days=1)

        payment = (
            await self.db.execute(select(Payment).where(Payment.id == payment_id).with_for_update())
        ).scalar_one()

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
            f"SBP B2B QR issued: workspace={workspace_id} plan={plan_id} interval={billing_interval.value} "
            f"qr_id={result.qr_id} order_ref={order_ref} amount={price}"
        )
        return payment, result.deeplink

    async def create_topup(
        self,
        workspace_id: UUID,
        amount: int,
        payment_provider: PaymentProviderEnum,
        customer_email: str,
        success_url: str,
        fail_url: str,
    ) -> CheckoutResponse:
        # Card: checkout + webhook credit. Wire: needs LegalEntityProfile; creates PENDING for ops.
        if amount < TOPUP_MIN_KOPECKS:
            raise ValueError(f"Минимальная сумма пополнения — {TOPUP_MIN_KOPECKS} копеек")

        if payment_provider == PaymentProviderEnum.BANK_TRANSFER:
            return await self._create_wire_topup(workspace_id, amount, customer_email)

        return await self._create_card_topup(
            workspace_id, amount, payment_provider, customer_email, success_url, fail_url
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

        provider = create_payment_provider(payment_provider)
        domain = CONFIG.DOMAIN
        notification_url = f"https://{domain}/api/webhook/payment/{payment_provider.value}"

        result = await provider.create_checkout(
            amount=amount,
            currency=currency.value,
            order_id=str(payment.id),
            description=f"Alloya — balance topup ({amount_label})",
            customer_email=customer_email,
            success_url=success_url,
            fail_url=fail_url,
            notification_url=notification_url,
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

    async def _create_wire_topup(self, workspace_id: UUID, amount: int, customer_email: str) -> CheckoutResponse:
        profile_result = await self.db.execute(
            select(LegalEntityProfile).where(LegalEntityProfile.workspace_id == workspace_id)
        )
        profile = profile_result.scalar_one_or_none()
        if profile is None:
            raise ValueError("Для пополнения по безналу нужны реквизиты юридического лица")
        if profile.status not in (
            LegalEntityProfileStatusEnum.INVOICED,
            LegalEntityProfileStatusEnum.PAID,
            LegalEntityProfileStatusEnum.INVOICE_REQUESTED,
        ):
            raise ValueError("Профиль юр. лица должен быть готов к выставлению счёта")

        currency = await self.get_workspace_currency(workspace_id)
        payment = Payment(
            workspace_id=workspace_id,
            amount=amount,
            currency=currency,
            status=PaymentStatusEnum.PENDING,
            payment_provider=PaymentProviderEnum.BANK_TRANSFER,
            description=f"Wire balance topup: {format_amount(amount, currency)}",
        )
        self.db.add(payment)
        await self.db.commit()

        return CheckoutResponse(
            checkout_token=None,
            redirect_url=None,
            payment_id=payment.id,
        )

    async def get_workspace_currency(self, workspace_id: UUID) -> CurrencyEnum:
        result = await self.db.execute(select(Workspace.billing_currency).where(Workspace.id == workspace_id))
        currency = result.scalar_one_or_none()
        if currency is None:
            raise ValueError(f"Workspace {workspace_id} has no billing currency set")
        return currency

    async def set_auto_reload(
        self,
        workspace_id: UUID,
        enabled: bool,
        threshold_minor: int | None,
        amount_minor: int | None,
    ) -> Subscription | None:
        # Returns sub with `plan` eager-loaded.
        if enabled and (threshold_minor is None or amount_minor is None):
            raise ValueError("При включённом автопополнении требуются порог и сумма")
        if (
            enabled
            and threshold_minor is not None
            and amount_minor is not None
            and (threshold_minor < 0 or amount_minor < TOPUP_MIN_KOPECKS)
        ):
            raise ValueError("Некорректные значения автопополнения")

        result = await self.db.execute(
            select(Subscription)
            .options(selectinload(Subscription.plan))
            .where(Subscription.workspace_id == workspace_id)
            .with_for_update()
        )
        subscription = result.scalar_one_or_none()
        if subscription is None:
            return None

        subscription.auto_reload_enabled = enabled
        subscription.auto_reload_threshold_minor = threshold_minor if enabled else None
        subscription.auto_reload_amount_minor = amount_minor if enabled else None
        await self.db.commit()
        return subscription

    async def trigger_auto_reload_if_needed(self, workspace_id: UUID) -> bool:
        now = utcnow()

        sub_result = await self.db.execute(
            select(Subscription).where(Subscription.workspace_id == workspace_id).with_for_update()
        )
        subscription = sub_result.scalar_one_or_none()
        if subscription is None or not subscription.auto_reload_enabled:
            return False
        threshold = subscription.auto_reload_threshold_minor
        amount = subscription.auto_reload_amount_minor
        if threshold is None or amount is None:
            return False
        if subscription.credit_balance >= threshold:
            return False
        if subscription.payment_provider is None:
            return False

        existing = await self.db.execute(
            select(Payment)
            .where(
                Payment.workspace_id == workspace_id,
                Payment.payment_provider == subscription.payment_provider,
                Payment.description.like("Auto-reload%"),
                Payment.created_at >= now - AUTO_RELOAD_DEBOUNCE,
            )
            .order_by(Payment.created_at.desc())
            .limit(1)
        )
        if existing.scalar_one_or_none() is not None:
            return False

        pm_result = await self.db.execute(
            select(PaymentMethod).where(
                PaymentMethod.workspace_id == workspace_id,
                PaymentMethod.payment_provider == subscription.payment_provider,
                PaymentMethod.is_default,
            )
        )
        payment_method = pm_result.scalar_one_or_none()
        if payment_method is None:
            return False

        currency = await self.get_workspace_currency(workspace_id)
        amount_label = format_amount(amount, currency)
        payment_provider = subscription.payment_provider
        payment = Payment(
            workspace_id=workspace_id,
            amount=amount,
            currency=currency,
            status=PaymentStatusEnum.PENDING,
            payment_provider=payment_provider,
            description=f"Auto-reload topup: {amount_label}",
        )
        self.db.add(payment)
        await self.db.flush()
        payment_id = payment.id

        # Snapshot the token before we commit and release the lock.
        token = self.crypto.decrypt_string(
            payment_method.provider_token_encrypted, payment_method.encryption_key_version
        )
        owner_email = await get_workspace_owner_email(self.db, workspace_id)
        await self.db.commit()

        provider = create_payment_provider(payment_provider)
        charge = await provider.charge_token(
            token=token,
            amount=amount,
            currency=currency.value,
            order_id=str(payment_id),
            description=f"Alloya — auto-reload ({amount_label})",
            customer_email=owner_email,
        )

        payment = (
            await self.db.execute(select(Payment).where(Payment.id == payment_id).with_for_update())
        ).scalar_one()

        if charge.success:
            payment.status = PaymentStatusEnum.SUCCEEDED
            payment.provider_transaction_id = charge.provider_transaction_id
            payment.paid_at = utcnow()
            sub_row = (
                await self.db.execute(
                    select(Subscription).where(Subscription.workspace_id == workspace_id).with_for_update()
                )
            ).scalar_one()
            sub_row.credit_balance += amount
            payment.subscription_id = sub_row.id
            await self.db.commit()

            await on_payment_credited(workspace_id, amount)
            logger.info(f"Auto-reload charged {amount} kopecks for workspace {workspace_id}")
            return True

        payment.status = PaymentStatusEnum.FAILED
        payment.provider_data = {"error": charge.error}
        await self.db.commit()
        logger.warning(f"Auto-reload charge failed for workspace {workspace_id}: {charge.error}")
        return False

    async def _activate_or_create_subscription(
        self,
        workspace_id: UUID,
        plan_id: UUID,
        payment_provider: PaymentProviderEnum,
        billing_interval: BillingIntervalEnum,
    ) -> Subscription:
        # Upserts by workspace_id, preserving billing_anchor_day across reactivations. Caller commits.
        now = utcnow()
        anchor_day = now.day

        result = await self.db.execute(
            select(Subscription).where(Subscription.workspace_id == workspace_id).with_for_update()
        )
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

            anchor_day = existing.billing_anchor_day
            existing.plan_id = plan_id
            existing.status = SubscriptionStatusEnum.ACTIVE
            existing.payment_provider = payment_provider
            existing.billing_interval = billing_interval
            existing.current_period_start = now
            existing.current_period_end = next_billing_date(anchor_day, now, billing_interval)
            existing.period_debit_minor = 0  # new period — reset the spend-cap counter (card/credit paths do too)
            existing.cancel_at_period_end = False
            existing.cancelled_at = None
            existing.retry_count = 0
            existing.next_retry_at = None
            return existing

        subscription = Subscription(
            workspace_id=workspace_id,
            plan_id=plan_id,
            status=SubscriptionStatusEnum.ACTIVE,
            payment_provider=payment_provider,
            billing_anchor_day=anchor_day,
            billing_interval=billing_interval,
            current_period_start=now,
            current_period_end=next_billing_date(anchor_day, now, billing_interval),
            retry_count=0,
            next_retry_at=None,
        )
        self.db.add(subscription)
        await self.db.flush()
        return subscription

    async def set_spend_cap(self, workspace_id: UUID, spend_cap: int | None) -> Subscription | None:
        result = await self.db.execute(
            select(Subscription)
            .options(selectinload(Subscription.plan))
            .where(Subscription.workspace_id == workspace_id)
            .with_for_update()
        )
        subscription = result.scalar_one_or_none()
        if not subscription:
            return None
        subscription.spend_cap = spend_cap
        await self.db.commit()
        return subscription

    async def cancel_subscription(self, workspace_id: UUID) -> Subscription | None:
        result = await self.db.execute(
            select(Subscription)
            .options(selectinload(Subscription.plan))
            .where(Subscription.workspace_id == workspace_id)
            .with_for_update()
        )
        subscription = result.scalar_one_or_none()
        if not subscription:
            return None

        subscription.cancel_at_period_end = True
        subscription.cancelled_at = utcnow()
        await self.db.commit()

        return subscription

    async def change_plan(
        self,
        workspace_id: UUID,
        new_plan_id: UUID,
        billing_interval: BillingIntervalEnum,
    ) -> ChangePlanResponse:
        now = utcnow()

        result = await self.db.execute(
            select(Subscription)
            .options(selectinload(Subscription.plan))
            .where(
                Subscription.workspace_id == workspace_id,
                Subscription.status == SubscriptionStatusEnum.ACTIVE,
            )
            .with_for_update()
        )
        subscription = result.scalar_one_or_none()
        if not subscription:
            raise ValueError("Активная подписка не найдена")

        old_plan = subscription.plan
        if old_plan.id == new_plan_id and subscription.billing_interval == billing_interval:
            raise ValueError("Вы уже на этом плане и периоде оплаты")

        new_plan_result = await self.db.execute(select(BillingPlan).where(BillingPlan.id == new_plan_id))
        new_plan = new_plan_result.scalar_one_or_none()
        if not new_plan or not new_plan.is_active:
            raise ValueError("План не найден или недоступен")

        old_price = (
            old_plan.yearly_price
            if subscription.billing_interval == BillingIntervalEnum.YEARLY
            else old_plan.monthly_price
        )
        new_price = new_plan.yearly_price if billing_interval == BillingIntervalEnum.YEARLY else new_plan.monthly_price

        credit_for_remaining = prorate_amount(
            old_price,
            subscription.current_period_start,
            subscription.current_period_end,
            now,
        )

        interval_changed = subscription.billing_interval != billing_interval

        if not interval_changed:
            new_prorated_cost = prorate_amount(
                new_price,
                subscription.current_period_start,
                subscription.current_period_end,
                now,
            )
        else:
            new_prorated_cost = new_price

        net_charge = max(new_prorated_cost - credit_for_remaining, 0)
        net_credit = max(credit_for_remaining - new_prorated_cost, 0)

        payment_id: UUID | None = None

        if net_charge > 0:
            pm_result = await self.db.execute(
                select(PaymentMethod)
                .where(
                    PaymentMethod.workspace_id == workspace_id,
                    PaymentMethod.payment_provider == subscription.payment_provider,
                    PaymentMethod.is_default,
                )
                .with_for_update()
            )
            payment_method = pm_result.scalar_one_or_none()
            if not payment_method:
                raise ValueError("Нет способа оплаты для немедленного списания")

            in_flight = await self.db.execute(
                select(Payment.id)
                .where(
                    Payment.workspace_id == workspace_id,
                    Payment.subscription_id == subscription.id,
                    Payment.payment_provider == subscription.payment_provider,
                    Payment.status == PaymentStatusEnum.PENDING,
                    Payment.created_at >= now - CHECKOUT_DEBOUNCE,
                )
                .limit(1)
            )
            if in_flight.scalar_one_or_none() is not None:
                raise ValueError("Смена плана уже выполняется. Подождите завершения операции.")

            payment = Payment(
                workspace_id=workspace_id,
                subscription_id=subscription.id,
                amount=net_charge,
                currency=new_plan.currency,
                status=PaymentStatusEnum.PENDING,
                payment_provider=subscription.payment_provider,
                description=f"Plan change: {old_plan.name} → {new_plan.name}",
            )
            self.db.add(payment)
            await self.db.flush()
            payment_id = payment.id
            provider_kind = subscription.payment_provider
            charge_currency = new_plan.currency.value
            charge_description = f"Alloya — Upgrade to {new_plan.name}"
            provider_token = self.crypto.decrypt_string(
                payment_method.provider_token_encrypted,
                payment_method.encryption_key_version,
            )
            owner_email = await get_workspace_owner_email(self.db, workspace_id)
            await self.db.commit()

            provider = create_payment_provider(provider_kind)
            charge_result = await provider.charge_token(
                token=provider_token,
                amount=net_charge,
                currency=charge_currency,
                order_id=str(payment_id),
                description=charge_description,
                customer_email=owner_email,
            )

            payment = (
                await self.db.execute(select(Payment).where(Payment.id == payment_id).with_for_update())
            ).scalar_one()
            if not charge_result.success:
                payment.status = PaymentStatusEnum.FAILED
                payment.provider_data = {"error": charge_result.error}
                await self.db.commit()
                raise ValueError(f"Ошибка оплаты: {charge_result.error}")
            payment.status = PaymentStatusEnum.SUCCEEDED
            payment.provider_transaction_id = charge_result.provider_transaction_id
            payment.paid_at = now

            subscription = (
                await self.db.execute(
                    select(Subscription)
                    .options(selectinload(Subscription.plan))
                    .where(
                        Subscription.workspace_id == workspace_id,
                        Subscription.status == SubscriptionStatusEnum.ACTIVE,
                    )
                    .with_for_update()
                )
            ).scalar_one()
            old_plan = subscription.plan
            new_plan = (await self.db.execute(select(BillingPlan).where(BillingPlan.id == new_plan_id))).scalar_one()

        elif net_credit > 0:
            subscription.credit_balance += net_credit

        # Apply sub mutations only after charge succeeded — avoids corrupting sub on failure.
        if interval_changed:
            subscription.current_period_start = now
            subscription.current_period_end = next_billing_date(subscription.billing_anchor_day, now, billing_interval)
            # New period anchor → spend-cap counter starts fresh.
            subscription.period_debit_minor = 0
        subscription.plan_id = new_plan_id
        subscription.billing_interval = billing_interval

        invoice_service = InvoiceService(self.db)
        invoice = await invoice_service.create_plan_change_invoice(
            workspace_id=workspace_id,
            subscription=subscription,
            old_plan=old_plan,
            new_plan=new_plan,
            credit_for_remaining=credit_for_remaining,
            new_plan_prorated_cost=new_prorated_cost,
            period_start=now,
            period_end=subscription.current_period_end,
            payment_id=payment_id,
        )

        await self.db.commit()

        return ChangePlanResponse(
            subscription=SubscriptionResponse.model_validate(subscription),
            invoice=InvoiceResponse.model_validate(invoice),
            credit_applied=credit_for_remaining,
            amount_charged=net_charge,
            message=(
                f"Upgraded to {new_plan.name}. Charged {net_charge} kopecks."
                if net_charge > 0
                else f"Changed to {new_plan.name}. {net_credit} kopecks credited to your balance."
            ),
        )

    async def list_payments(self, workspace_id: UUID, limit: int = 50) -> list[Payment]:
        result = await self.db.execute(
            select(Payment).where(Payment.workspace_id == workspace_id).order_by(Payment.created_at.desc()).limit(limit)
        )
        return list(result.scalars().all())

    async def get_payment_by_id(self, payment_id: UUID) -> Payment | None:
        result = await self.db.execute(select(Payment).where(Payment.id == payment_id))
        return result.scalar_one_or_none()

    async def list_payment_methods(self, workspace_id: UUID) -> list[PaymentMethod]:
        result = await self.db.execute(
            select(PaymentMethod)
            .where(PaymentMethod.workspace_id == workspace_id)
            .order_by(PaymentMethod.created_at.desc())
        )
        return list(result.scalars().all())

    async def _save_payment_method(
        self,
        workspace_id: UUID,
        payment_provider: PaymentProviderEnum,
        provider_token: str,
        card_last_four: str | None = None,
        card_brand: str | None = None,
        card_expiry_month: int | None = None,
        card_expiry_year: int | None = None,
    ) -> PaymentMethod:
        # Demotes existing default for this provider. Token is Fernet-sealed. Caller commits.
        existing = await self.db.execute(
            select(PaymentMethod)
            .where(
                PaymentMethod.workspace_id == workspace_id,
                PaymentMethod.payment_provider == payment_provider,
                PaymentMethod.is_default,
            )
            .with_for_update()
        )
        for pm in existing.scalars().all():
            pm.is_default = False

        ciphertext, key_version = self.crypto.encrypt_string(provider_token)

        method = PaymentMethod(
            workspace_id=workspace_id,
            payment_provider=payment_provider,
            provider_token_encrypted=ciphertext,
            encryption_key_version=key_version,
            card_last_four=card_last_four,
            card_brand=card_brand,
            card_expiry_month=card_expiry_month,
            card_expiry_year=card_expiry_year,
            is_default=True,
        )
        self.db.add(method)
        return method

    async def set_default_payment_method(self, workspace_id: UUID, method_id: UUID) -> PaymentMethod:
        result = await self.db.execute(
            select(PaymentMethod)
            .where(
                PaymentMethod.id == method_id,
                PaymentMethod.workspace_id == workspace_id,
            )
            .with_for_update()
        )
        method = result.scalar_one_or_none()
        if method is None:
            raise ValueError("Способ оплаты не найден")

        if method.is_default:
            return method

        existing_defaults = await self.db.execute(
            select(PaymentMethod)
            .where(
                PaymentMethod.workspace_id == workspace_id,
                PaymentMethod.payment_provider == method.payment_provider,
                PaymentMethod.is_default,
                PaymentMethod.id != method.id,
            )
            .with_for_update()
        )
        for pm in existing_defaults.scalars().all():
            pm.is_default = False

        method.is_default = True
        await self.db.commit()
        await self.db.refresh(method)
        return method

    async def delete_payment_method(self, workspace_id: UUID, method_id: UUID) -> bool:
        result = await self.db.execute(
            select(PaymentMethod)
            .where(
                PaymentMethod.id == method_id,
                PaymentMethod.workspace_id == workspace_id,
            )
            .with_for_update()
        )
        method = result.scalar_one_or_none()
        if not method:
            return False

        if method.is_default:
            successor_result = await self.db.execute(
                select(PaymentMethod)
                .where(
                    PaymentMethod.workspace_id == workspace_id,
                    PaymentMethod.payment_provider == method.payment_provider,
                    PaymentMethod.id != method_id,
                )
                .order_by(PaymentMethod.created_at.desc())
                .limit(1)
                .with_for_update()
            )
            successor = successor_result.scalar_one_or_none()
            if successor is None:
                sub = await self.get_subscription(workspace_id)
                if sub and sub.status in (SubscriptionStatusEnum.ACTIVE, SubscriptionStatusEnum.PAST_DUE):
                    raise ValueError("Нельзя удалить единственный способ оплаты при активной подписке")
            else:
                successor.is_default = True

        await self.db.delete(method)
        await self.db.commit()
        return True

    async def get_default_payment_method(
        self,
        workspace_id: UUID,
        payment_provider: PaymentProviderEnum,
    ) -> PaymentMethod | None:
        result = await self.db.execute(
            select(PaymentMethod).where(
                PaymentMethod.workspace_id == workspace_id,
                PaymentMethod.payment_provider == payment_provider,
                PaymentMethod.is_default,
            )
        )
        return result.scalar_one_or_none()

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
            # Unrecognized events are acknowledged but not processed.
            logger.warning(
                f"Webhook event not auto-processed — manual review needed: "
                f"type={event.event_type}, provider={payment_provider.value}, txn={event.provider_transaction_id}"
            )

    async def _handle_refund(self, event: WebhookEvent) -> None:
        if event.amount <= 0:
            logger.warning(f"Refund webhook with non-positive amount, txn={event.provider_transaction_id}; ignoring")
            return
        refund_id = event.metadata.get("refund_id")
        payment = await self.record_refund(event.provider_transaction_id, event.amount, refund_id=refund_id)
        if payment is None:
            logger.warning(f"Refund webhook for unknown original txn={event.provider_transaction_id}; nothing to do")
        else:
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

        if payment_provider in WIRE_PROVIDERS and not skip_cross_check:
            cross_check_provider = create_payment_provider(payment_provider)
            try:
                confirmation = await cross_check_provider.get_status(payment.provider_transaction_id or "")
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

        if payment_provider not in WIRE_PROVIDERS and (
            event.amount != payment.amount or event.currency.upper() != payment.currency.value
        ):
            payment.status = PaymentStatusEnum.FAILED
            payment.provider_data = {
                "error": "amount_currency_mismatch",
                "expected_amount": payment.amount,
                "expected_currency": payment.currency.value,
                "received_amount": event.amount,
                "received_currency": event.currency,
            }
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

            if payment_provider not in WIRE_PROVIDERS:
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

        if event.token:
            expiry_month = event.card_expiry_month
            expiry_year = event.card_expiry_year
            if expiry_month is not None and not (1 <= expiry_month <= 12):
                expiry_month = None
            if expiry_year is not None and expiry_year < 2000:
                expiry_year = None

            await self._save_payment_method(
                workspace_id=payment.workspace_id,
                payment_provider=payment_provider,
                provider_token=event.token,
                card_last_four=event.card_last_four,
                card_brand=event.card_brand,
                card_expiry_month=expiry_month,
                card_expiry_year=expiry_year,
            )

        credited = False
        credited_amount = 0
        if plan_uuid and plan:
            subscription = await self._activate_or_create_subscription(
                workspace_id=payment.workspace_id,
                plan_id=plan_uuid,
                payment_provider=payment_provider,
                billing_interval=billing_interval,
            )
            payment.subscription_id = subscription.id
        else:
            sub_result = await self.db.execute(
                select(Subscription).where(Subscription.workspace_id == payment.workspace_id).with_for_update()
            )
            subscription = sub_result.scalar_one_or_none()
            if subscription is not None:
                credited_amount = min(event.amount, payment.amount) if event.amount > 0 else payment.amount
                if credited_amount < payment.amount:
                    logger.warning(
                        f"Payment {payment.id}: paid {credited_amount} < invoiced {payment.amount}; "
                        f"crediting only the paid amount"
                    )
                subscription.credit_balance += credited_amount
                payment.subscription_id = subscription.id
                credited = True

        if payment_provider in WIRE_PROVIDERS:
            profile_result = await self.db.execute(
                select(LegalEntityProfile)
                .where(LegalEntityProfile.workspace_id == payment.workspace_id)
                .with_for_update()
            )
            profile = profile_result.scalar_one_or_none()
            if profile is not None:
                profile.status = LegalEntityProfileStatusEnum.PAID

        await self.db.commit()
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

        payment.status = PaymentStatusEnum.FAILED
        error = event.metadata.get("error")
        if error:
            merged = dict(payment.provider_data or {})
            merged["error"] = error
            payment.provider_data = merged

        # Only a failed SUBSCRIPTION charge suspends the subscription; a failed top-up / auto-reload must not.
        if payment.plan_id is not None:
            result = await self.db.execute(
                select(Subscription)
                .where(
                    Subscription.workspace_id == payment.workspace_id,
                    Subscription.status == SubscriptionStatusEnum.ACTIVE,
                )
                .with_for_update()
            )
            subscription = result.scalar_one_or_none()
            if subscription:
                subscription.status = SubscriptionStatusEnum.PAST_DUE
                logger.warning(f"Subscription {subscription.id} marked as past_due")

        await self.db.commit()

    async def _find_payment_by_event(self, event: WebhookEvent) -> Payment | None:
        # Locks the payment row (TOCTOU defense).
        if event.provider_transaction_id:
            result = await self.db.execute(
                select(Payment)
                .where(Payment.provider_transaction_id == event.provider_transaction_id)
                .with_for_update()
            )
            payment = result.scalar_one_or_none()
            if payment:
                return payment

        order_id = event.metadata.get("payment_id") or event.metadata.get("tracking_id")
        if order_id:
            try:
                payment_uuid = UUID(order_id)
                result = await self.db.execute(select(Payment).where(Payment.id == payment_uuid).with_for_update())
                return result.scalar_one_or_none()
            except ValueError:
                pass

        return None


async def get_payment_service(db: AsyncSession = Depends(get_db)) -> PaymentService:
    return PaymentService(db)
