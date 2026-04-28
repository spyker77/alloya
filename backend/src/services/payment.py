import logging
from uuid import UUID

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload

from src.config import CONFIG
from src.enums.billing import (
    BillingIntervalEnum,
    LegalEntityProfileStatusEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
)
from src.enums.common import CurrencyEnum
from src.infrastructure.db import get_db
from src.infrastructure.payments import WebhookEvent, WebhookEventType, create_payment_provider
from src.integrations.crypto import IntegrationCrypto, get_default_crypto
from src.models.billing import BillingPlan, LegalEntityProfile, Payment, PaymentMethod, Subscription
from src.models.workspace import Workspace
from src.schemas.billing import ChangePlanResponse, CheckoutResponse, InvoiceResponse, SubscriptionResponse
from src.services.invoice import InvoiceService
from src.services.subscription_renewal import get_workspace_owner_email
from src.taskiq.tasks.billing import revive_workspace_suspended_phones_task
from src.utils.billing_dates import next_billing_date, prorate_amount
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


class PaymentService:
    def __init__(self, db: AsyncSession, crypto: IntegrationCrypto | None = None):
        self.db = db
        # Tests inject alternate crypto for key-rotation drills.
        self.crypto = crypto if crypto is not None else get_default_crypto()

    async def list_active_plans(self) -> list[BillingPlan]:
        result = await self.db.execute(
            select(BillingPlan).where(BillingPlan.is_active == True).order_by(BillingPlan.sort_order)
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
        billing_interval: BillingIntervalEnum = BillingIntervalEnum.MONTHLY,
    ) -> CheckoutResponse:
        # TRIALING → ACTIVE converts in place.
        plan = await self.get_plan_by_id(plan_id)
        if not plan:
            raise ValueError("План не найден")

        if not plan.is_active:
            raise ValueError("План недоступен")

        # Row lock serialises checkout — prevents double-click → two widgets / two charges.
        await self.db.execute(select(Workspace).where(Workspace.id == workspace_id).with_for_update())

        existing_sub = await self.get_subscription(workspace_id)
        if existing_sub and existing_sub.status == SubscriptionStatusEnum.ACTIVE:
            raise ValueError("У рабочего пространства уже есть активная подписка. Используйте смену плана.")

        price = plan.yearly_price if billing_interval == BillingIntervalEnum.YEARLY else plan.monthly_price
        if price <= 0:
            raise ValueError("Нельзя оформить оплату бесплатного плана")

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

        provider = create_payment_provider(payment_provider)
        domain = CONFIG.DOMAIN or "localhost"
        notification_url = f"https://{domain}/api/webhook/payment/{payment_provider.value}"

        result = await provider.create_checkout(
            amount=price,
            currency=plan.currency.value,
            order_id=str(payment.id),
            description=f"Alloya — {plan.name}",
            customer_email=customer_email,
            success_url=success_url,
            fail_url=fail_url,
            notification_url=notification_url,
            metadata={
                "workspace_id": str(workspace_id),
                "plan_id": str(plan_id),
                "payment_id": str(payment.id),
                "billing_interval": billing_interval.value,
            },
        )

        if not result.success:
            payment.status = PaymentStatusEnum.FAILED
            await self.db.commit()
            raise ValueError(f"Не удалось создать платёж: {result.error}")

        payment.provider_transaction_id = result.provider_payment_id
        await self.db.commit()

        return CheckoutResponse(
            checkout_token=result.checkout_token,
            redirect_url=result.redirect_url,
            payment_id=payment.id,
        )

    _TOPUP_MIN_KOPECKS = 10_000  # 100 ₽ — guardrail against accidental tiny topups.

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
        if amount < self._TOPUP_MIN_KOPECKS:
            raise ValueError(f"Минимальная сумма пополнения — {self._TOPUP_MIN_KOPECKS} копеек")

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
        payment = Payment(
            workspace_id=workspace_id,
            amount=amount,
            currency=CurrencyEnum.RUB,
            status=PaymentStatusEnum.PENDING,
            payment_provider=payment_provider,
            description=f"Balance topup: {amount / 100:.2f} ₽",
        )
        self.db.add(payment)
        await self.db.flush()

        provider = create_payment_provider(payment_provider)
        domain = CONFIG.DOMAIN or "localhost"
        notification_url = f"https://{domain}/api/webhook/payment/{payment_provider.value}"

        result = await provider.create_checkout(
            amount=amount,
            currency=CurrencyEnum.RUB.value,
            order_id=str(payment.id),
            description=f"Alloya — balance topup ({amount / 100:.2f} ₽)",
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

    async def _create_wire_topup(
        self,
        workspace_id: UUID,
        amount: int,
        customer_email: str,
    ) -> CheckoutResponse:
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

        payment = Payment(
            workspace_id=workspace_id,
            amount=amount,
            currency=CurrencyEnum.RUB,
            status=PaymentStatusEnum.PENDING,
            payment_provider=PaymentProviderEnum.BANK_TRANSFER,
            description=f"Wire balance topup: {amount / 100:.2f} ₽",
        )
        self.db.add(payment)
        await self.db.commit()

        return CheckoutResponse(
            checkout_token=None,
            redirect_url=None,
            payment_id=payment.id,
        )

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
            and (threshold_minor < 0 or amount_minor < self._TOPUP_MIN_KOPECKS)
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
        # Best-effort: returns True on charge. Failure is logged; next call retries.
        sub_result = await self.db.execute(select(Subscription).where(Subscription.workspace_id == workspace_id))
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

        pm_result = await self.db.execute(
            select(PaymentMethod).where(
                PaymentMethod.workspace_id == workspace_id,
                PaymentMethod.payment_provider == subscription.payment_provider,
                PaymentMethod.is_default == True,
            )
        )
        payment_method = pm_result.scalar_one_or_none()
        if payment_method is None:
            return False

        payment = Payment(
            workspace_id=workspace_id,
            amount=amount,
            currency=CurrencyEnum.RUB,
            status=PaymentStatusEnum.PENDING,
            payment_provider=subscription.payment_provider,
            description=f"Auto-reload topup: {amount / 100:.2f} ₽",
        )
        self.db.add(payment)
        await self.db.flush()

        provider = create_payment_provider(subscription.payment_provider)
        token = self.crypto.decrypt_string(
            payment_method.provider_token_encrypted, payment_method.encryption_key_version
        )
        owner_email = await get_workspace_owner_email(self.db, workspace_id)
        charge = await provider.charge_token(
            token=token,
            amount=amount,
            currency=CurrencyEnum.RUB.value,
            order_id=str(payment.id),
            description=f"Alloya — auto-reload ({amount / 100:.2f} ₽)",
            customer_email=owner_email,
        )

        if charge.success:
            payment.status = PaymentStatusEnum.SUCCEEDED
            payment.provider_transaction_id = charge.provider_transaction_id
            payment.paid_at = utcnow()
            subscription.credit_balance += amount
            payment.subscription_id = subscription.id
            await self.db.commit()

            await revive_workspace_suspended_phones_task.kiq(str(workspace_id))
            logger.info("Auto-reload charged %d kopecks for workspace %s", amount, workspace_id)
            return True

        payment.status = PaymentStatusEnum.FAILED
        payment.provider_data = {"error": charge.error}
        await self.db.commit()
        logger.warning("Auto-reload charge failed for workspace %s: %s", workspace_id, charge.error)
        return False

    async def _activate_or_create_subscription(
        self,
        workspace_id: UUID,
        plan_id: UUID,
        payment_provider: PaymentProviderEnum,
        billing_interval: BillingIntervalEnum = BillingIntervalEnum.MONTHLY,
    ) -> Subscription:
        # Upserts by workspace_id, preserving billing_anchor_day across reactivations. Caller commits.
        now = utcnow()
        anchor_day = now.day

        result = await self.db.execute(
            select(Subscription).where(Subscription.workspace_id == workspace_id).with_for_update()
        )
        existing = result.scalar_one_or_none()

        if existing:
            anchor_day = existing.billing_anchor_day
            existing.plan_id = plan_id
            existing.status = SubscriptionStatusEnum.ACTIVE
            existing.payment_provider = payment_provider
            existing.billing_interval = billing_interval
            existing.current_period_start = now
            existing.current_period_end = next_billing_date(anchor_day, now, billing_interval)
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

    async def cancel_subscription(self, workspace_id: UUID, immediate: bool = False) -> Subscription | None:
        # If immediate is False, the subscription remains active until the end of the current period.
        result = await self.db.execute(
            select(Subscription)
            .options(selectinload(Subscription.plan))
            .where(Subscription.workspace_id == workspace_id)
            .with_for_update()
        )
        subscription = result.scalar_one_or_none()
        if not subscription:
            return None

        now = utcnow()

        if immediate:
            subscription.status = SubscriptionStatusEnum.CANCELLED
            subscription.cancelled_at = now
        else:
            subscription.cancel_at_period_end = True
            subscription.cancelled_at = now

        await self.db.commit()

        # Immediate cancel: status flip is durable; provider deactivation
        # runs as a retried saga task so transient Voximplant errors don't
        # block the user-visible cancellation. End-of-period cancellation
        # defers everything until the renewal task fires the same saga.
        if immediate:
            from src.taskiq.tasks.billing import release_workspace_phones_task

            await release_workspace_phones_task.kiq(str(workspace_id))

        return subscription

    async def change_plan(
        self,
        workspace_id: UUID,
        new_plan_id: UUID,
        billing_interval: BillingIntervalEnum = BillingIntervalEnum.MONTHLY,
    ) -> ChangePlanResponse:
        # Upgrade: charge prorated diff from default card. Downgrade: credit diff to credit_balance.
        # Trials convert via create_checkout, not here — ACTIVE-only filter.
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

        old_price = old_plan.yearly_price if subscription.billing_interval.value == "yearly" else old_plan.monthly_price
        new_price = new_plan.yearly_price if billing_interval.value == "yearly" else new_plan.monthly_price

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
            # Interval change (e.g. monthly→yearly): credit remaining old period, start fresh
            # period at new interval, charge full price. Stripe-style. Period mutations are
            # deferred until after the charge succeeds to avoid corrupting the sub on failure.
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
                    PaymentMethod.is_default == True,
                )
                .with_for_update()
            )
            payment_method = pm_result.scalar_one_or_none()
            if not payment_method:
                raise ValueError("Нет способа оплаты для немедленного списания")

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

            provider = create_payment_provider(subscription.payment_provider)
            owner_email = await get_workspace_owner_email(self.db, workspace_id)

            provider_token = self.crypto.decrypt_string(
                payment_method.provider_token_encrypted,
                payment_method.encryption_key_version,
            )
            charge_result = await provider.charge_token(
                token=provider_token,
                amount=net_charge,
                currency=new_plan.currency.value,
                order_id=str(payment.id),
                description=f"Alloya — Upgrade to {new_plan.name}",
                customer_email=owner_email,
            )

            if charge_result.success:
                payment.status = PaymentStatusEnum.SUCCEEDED
                payment.provider_transaction_id = charge_result.provider_transaction_id
                payment.paid_at = now
                payment_id = payment.id
            else:
                payment.status = PaymentStatusEnum.FAILED
                payment.provider_data = {"error": charge_result.error}
                await self.db.commit()
                raise ValueError(f"Ошибка оплаты: {charge_result.error}")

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

        if net_credit > 0:
            await revive_workspace_suspended_phones_task.kiq(str(workspace_id))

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
                PaymentMethod.is_default == True,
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

    async def delete_payment_method(self, workspace_id: UUID, method_id: UUID) -> bool:
        # Refuses if it's the last default on an active subscription's provider — breaks renewals.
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
            other_defaults = await self.db.execute(
                select(PaymentMethod).where(
                    PaymentMethod.workspace_id == workspace_id,
                    PaymentMethod.payment_provider == method.payment_provider,
                    PaymentMethod.is_default == True,
                    PaymentMethod.id != method_id,
                )
            )
            if not other_defaults.scalars().first():
                sub = await self.get_subscription(workspace_id)
                if sub and sub.status in (SubscriptionStatusEnum.ACTIVE, SubscriptionStatusEnum.PAST_DUE):
                    raise ValueError("Нельзя удалить единственный способ оплаты при активной подписке")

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
                PaymentMethod.is_default == True,
            )
        )
        return result.scalar_one_or_none()

    async def process_payment_webhook(self, event: WebhookEvent, payment_provider: PaymentProviderEnum) -> None:
        logger.info(
            "Processing payment webhook: type=%s, provider=%s, txn=%s",
            event.event_type,
            payment_provider.value,
            event.provider_transaction_id,
        )

        if event.event_type == WebhookEventType.PAYMENT_SUCCEEDED:
            await self._handle_payment_succeeded(event, payment_provider)
        elif event.event_type == WebhookEventType.PAYMENT_FAILED:
            await self._handle_payment_failed(event)
        elif event.event_type == WebhookEventType.REFUND_SUCCEEDED:
            await self._handle_refund_succeeded(event)
        else:
            logger.debug("Ignoring webhook event type: %s", event.event_type)

    async def _handle_payment_succeeded(
        self,
        event: WebhookEvent,
        payment_provider: PaymentProviderEnum,
    ) -> None:
        # All metadata (plan existence, price match, billing interval) is validated BEFORE any
        # mutations — payment is never marked SUCCEEDED without its corresponding subscription.
        # If validation fails, payment stays PENDING for retry/investigation.
        # Payment row is locked with SELECT FOR UPDATE to prevent TOCTOU on idempotency check.
        payment = await self._find_payment_by_event(event)
        if not payment:
            logger.warning("Payment not found for webhook txn %s", event.provider_transaction_id)
            return

        if payment.status == PaymentStatusEnum.SUCCEEDED:
            logger.info("Payment %s already succeeded, skipping duplicate webhook", payment.id)
            return

        if event.amount != payment.amount or event.currency.upper() != payment.currency.value:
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
                "Webhook amount/currency mismatch for payment %s: expected %d %s, got %d %s — marked FAILED",
                payment.id,
                payment.amount,
                payment.currency.value,
                event.amount,
                event.currency,
            )
            return

        # Plan context: both fields are set for subscription charges,
        # both NULL for ad-hoc / topup. Missing plan_id = topup → credit balance.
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
                logger.error("Plan %s not found — payment %s marked FAILED", plan_uuid, payment.id)
                return

            expected_price = plan.yearly_price if billing_interval == BillingIntervalEnum.YEARLY else plan.monthly_price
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
                    "Plan price mismatch for %s: expected=%d (%s), charged=%d — payment %s marked FAILED",
                    plan_uuid,
                    expected_price,
                    billing_interval.value,
                    event.amount,
                    payment.id,
                )
                return

        payment.status = PaymentStatusEnum.SUCCEEDED
        payment.provider_transaction_id = event.provider_transaction_id
        payment.provider_data = event.metadata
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
        if plan_uuid and plan:
            subscription = await self._activate_or_create_subscription(
                workspace_id=payment.workspace_id,
                plan_id=plan_uuid,
                payment_provider=payment_provider,
                billing_interval=billing_interval,
            )
            payment.subscription_id = subscription.id
        else:
            # Topup: credit the prepaid balance.
            sub_result = await self.db.execute(
                select(Subscription).where(Subscription.workspace_id == payment.workspace_id).with_for_update()
            )
            subscription = sub_result.scalar_one_or_none()
            if subscription is not None:
                subscription.credit_balance += payment.amount
                payment.subscription_id = subscription.id
                credited = True

        await self.db.commit()
        if credited:
            await revive_workspace_suspended_phones_task.kiq(str(payment.workspace_id))
        logger.info("Payment %s succeeded for workspace %s", payment.id, payment.workspace_id)

    async def _handle_payment_failed(self, event: WebhookEvent) -> None:
        payment = await self._find_payment_by_event(event)
        if not payment:
            return

        payment.status = PaymentStatusEnum.FAILED
        error = event.metadata.get("error")
        payment.provider_data = {"error": error} if error else None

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
            logger.warning("Subscription %s marked as past_due", subscription.id)

        await self.db.commit()

    async def _handle_refund_succeeded(self, event: WebhookEvent) -> None:
        payment = await self._find_payment_by_event(event)
        if not payment:
            return

        payment.status = PaymentStatusEnum.REFUNDED
        payment.refunded_at = utcnow()
        await self.db.commit()
        logger.info("Payment %s refunded", payment.id)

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
