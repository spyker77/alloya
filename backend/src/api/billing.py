import logging
from math import ceil
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, status

from src.config import CONFIG
from src.dependencies import (
    InvoiceSvc,
    JwtUser,
    PaymentSvc,
    VerifiedOwner,
    WorkspaceOwner,
    WorkspaceViewer,
)
from src.enums.billing import SubscriptionStatusEnum
from src.infrastructure.payments.base import SAVED_CARD_CHARGE_PROVIDERS, wire_provider_configured
from src.infrastructure.rate_limiter import RateLimiter
from src.models.billing import Subscription
from src.schemas.billing import (
    BillingOverviewResponse,
    BillingPlanResponse,
    ChangePlanRequest,
    ChangePlanResponse,
    CheckoutResponse,
    InvoiceResponse,
    PaymentResponse,
    PlanChangePreviewResponse,
    SpendCapUpdateRequest,
    SubscribeRequest,
    SubscriptionWithPlanResponse,
    TopupInvoiceResponse,
    TopupRequest,
    TrialSummaryResponse,
    WireTopupRequest,
)
from src.schemas.workspace import SbpPaymentResponse
from src.services.billing import (
    compute_balance_runway,
    get_cycle_billed_minor,
    get_cycle_usage_seconds,
    has_paid_coverage,
    renewal_credit_for,
    renewal_price,
    resolve_entitlement,
)
from src.services.payment_plan_change import cancellation_is_immediate
from src.services.payment_recovery import payment_response
from src.services.phone_number import PhoneNumberService
from src.services.plan_catalog import plan_price
from src.services.subscription_period import effective_plan, period_is_prepaid
from src.services.subscription_renewal import WIRE_RENEWAL_GRACE_DAYS
from src.services.subscription_state import termination_at
from src.services.trial import get_trial_summary
from src.services.usage_cycle import cycle_allowance_seconds, cycle_end_for
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/billing", tags=["billing"])


def subscription_response(subscription: Subscription) -> SubscriptionWithPlanResponse:
    plan = effective_plan(subscription, utcnow())
    return SubscriptionWithPlanResponse.model_validate(subscription).model_copy(
        update={"plan_id": plan.id, "plan": BillingPlanResponse.model_validate(plan)}
    )


@router.get("/plans")
async def list_plans(payment_service: PaymentSvc) -> list[BillingPlanResponse]:
    """Возвращает каталог активных тарифов с ценами, включёнными минутами и стоимостью сверхлимитной минуты. Публичный эндпоинт."""
    return await payment_service.list_active_plans()


@router.get("/overview")
async def get_billing_overview(ws: WorkspaceOwner, payment_service: PaymentSvc) -> BillingOverviewResponse:
    """Возвращает сводку по биллингу: подписку, последние платежи, триал, использование и списания за текущий период."""
    subscription = await payment_service.get_subscription(ws.workspace_id)
    recent_payments = await payment_service.list_payments(ws.workspace_id, limit=10)

    cycle_billed = 0
    cycle_seconds = 0
    cycle_allowance = 0
    if subscription:
        cycle_billed = await get_cycle_billed_minor(subscription)
        cycle_seconds = await get_cycle_usage_seconds(subscription)
        cycle_allowance = cycle_allowance_seconds(subscription, effective_plan(subscription, utcnow()), utcnow())

    entitlement = await resolve_entitlement(subscription)
    paid_through = subscription is not None and has_paid_coverage(subscription, utcnow())
    managed_subscription = subscription is not None and subscription.status in (
        SubscriptionStatusEnum.ACTIVE,
        SubscriptionStatusEnum.PAST_DUE,
    )
    pending_renewal = await payment_service.pending_renewal(subscription) if subscription else None
    renewal_awaiting_customer = await payment_service.renewal_awaiting_customer(subscription) if subscription else None
    unresolved_card_payment = await payment_service.unresolved_card_payment(ws.workspace_id)
    blocking_payment = unresolved_card_payment or pending_renewal
    scheduled_change = (
        await payment_service.scheduled_plan_change(subscription, pending_renewal) if subscription else None
    )

    renewal_price_minor = 0
    renewal_credit_minor = 0
    if subscription and subscription.plan and managed_subscription and not subscription.cancel_at_period_end:
        renewal_price_minor = plan_price(scheduled_change.plan) if scheduled_change else renewal_price(subscription)
        renewal_credit_minor = renewal_credit_for(subscription, renewal_price_minor)

    return BillingOverviewResponse(
        subscription=subscription_response(subscription) if subscription else None,
        recent_payments=[payment_response(payment, utcnow()) for payment in recent_payments],
        blocking_payment=payment_response(blocking_payment, utcnow()) if blocking_payment else None,
        trial=get_trial_summary(subscription),
        cycle_billed_minor=cycle_billed,
        cycle_seconds_used=cycle_seconds,
        included_seconds_remaining=entitlement.included_seconds_remaining,
        included_seconds_total=cycle_allowance,
        monthly_burn_minor=(await compute_balance_runway(payment_service.db, ws.workspace_id)).monthly_burn_minor,
        calls_admitted=entitlement.admits,
        calls_blocked_i18n_key=entitlement.blocked_i18n_key,
        renewal_price_minor=renewal_price_minor,
        renewal_credit_minor=renewal_credit_minor,
        autopay_enabled=bool(
            subscription
            and subscription.provider_token
            and subscription.payment_provider in SAVED_CARD_CHARGE_PROVIDERS
        ),
        card_provider=CONFIG.PRIMARY_CARD_PROVIDER,
        can_change_plan=bool(
            subscription
            and subscription.status == SubscriptionStatusEnum.ACTIVE
            and paid_through
            and not pending_renewal
            and not period_is_prepaid(subscription, utcnow())
        ),
        can_subscribe=not (managed_subscription and paid_through)
        and not renewal_awaiting_customer
        and not unresolved_card_payment,
        can_topup=bool(
            subscription
            and subscription.status not in (SubscriptionStatusEnum.TRIALING, SubscriptionStatusEnum.CANCELLED)
            and unresolved_card_payment is None
        ),
        can_cancel_scheduled_change=bool(
            subscription
            and subscription.pending_plan_id is not None
            and not pending_renewal
            and not period_is_prepaid(subscription, utcnow())
        ),
        can_cancel=bool(managed_subscription and not subscription.cancel_at_period_end),
        can_resume=bool(
            subscription
            and subscription.status == SubscriptionStatusEnum.ACTIVE
            and paid_through
            and subscription.cancel_at_period_end
        ),
        cancel_is_immediate=bool(subscription and cancellation_is_immediate(subscription, utcnow())),
        numbers_released_by_cancel=await PhoneNumberService(payment_service.db).count_releasable_phones(
            ws.workspace_id
        ),
        scheduled_change=scheduled_change,
        usage_cycle_end=cycle_end_for(subscription, utcnow()) if subscription else None,
        wire_invoice_term_days=WIRE_RENEWAL_GRACE_DAYS,
        access_terminates_at=termination_at(subscription) if subscription else None,
    )


@router.get("/trial")
async def get_workspace_trial(ws: WorkspaceViewer, payment_service: PaymentSvc) -> TrialSummaryResponse | None:
    """Возвращает состояние триала: включённые минуты и остаток. `null`, если триала нет. Доступно всем участникам рабочего пространства."""
    return get_trial_summary(await payment_service.get_subscription(ws.workspace_id))


@router.get("/subscription")
async def get_subscription(ws: WorkspaceViewer, payment_service: PaymentSvc) -> SubscriptionWithPlanResponse | None:
    """Возвращает текущую подписку рабочего пространства. `null`, если пользователь ещё не оплачивал."""
    subscription = await payment_service.get_subscription(ws.workspace_id)
    return subscription_response(subscription) if subscription else None


@router.post("/subscribe", status_code=status.HTTP_201_CREATED)
async def subscribe(
    data: SubscribeRequest,
    user: JwtUser,
    ws: VerifiedOwner,
    payment_service: PaymentSvc,
) -> CheckoutResponse:
    """
    Начинает оплату подписки через платёжного провайдера. Возвращает
    `redirect_url` — перенаправьте пользователя туда; подписка активируется
    после подтверждения оплаты. Для смены тарифа уже активной подписки —
    отдельный эндпоинт change-plan.
    """
    return await payment_service.create_checkout(
        workspace_id=ws.workspace_id,
        plan_id=data.plan_id,
        payment_provider=data.payment_provider,
        customer_email=user.email,
        success_url=data.success_url,
        fail_url=data.fail_url,
    )


@router.post("/topup", status_code=status.HTTP_201_CREATED)
async def topup_balance(
    data: TopupRequest,
    user: JwtUser,
    ws: VerifiedOwner,
    payment_service: PaymentSvc,
) -> CheckoutResponse:
    """
    Пополняет предоплаченный баланс рабочего пространства. Возвращает
    `redirect_url`; баланс зачисляется после подтверждения оплаты. Каждое
    пополнение — отдельная оплата на хостинговой странице провайдера; карта не
    сохраняется. Минимальная сумма задана в схеме запроса.
    """
    return await payment_service.create_topup(
        workspace_id=ws.workspace_id,
        amount=data.amount,
        payment_provider=data.payment_provider,
        customer_email=user.email,
        success_url=data.success_url,
        fail_url=data.fail_url,
    )


@router.post("/topup/invoice", status_code=status.HTTP_201_CREATED)
async def topup_by_invoice(
    data: WireTopupRequest,
    ws: VerifiedOwner,
    payment_service: PaymentSvc,
) -> TopupInvoiceResponse:
    """
    Выставляет счёт на пополнение баланса по безналу. Требует заполненных
    реквизитов юр. лица. Баланс зачисляется автоматически после поступления
    средств на расчётный счёт.
    """
    if not wire_provider_configured(CONFIG.PRIMARY_WIRE_PROVIDER):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Выставление счетов временно недоступно. Используйте оплату картой",
        )
    payment = await payment_service.create_invoice_for_topup(ws.workspace_id, data.amount)

    metadata = payment.provider_data or {}
    return TopupInvoiceResponse(
        payment_id=payment.id,
        amount=payment.amount,
        invoice_number=metadata.get("invoice_number"),
        pdf_url=metadata.get("pdf_url"),
        incoming_invoice_url=metadata.get("incoming_invoice_url"),
    )


@router.post("/topup/sbp", status_code=status.HTTP_201_CREATED)
async def topup_by_sbp(
    data: WireTopupRequest,
    ws: VerifiedOwner,
    payment_service: PaymentSvc,
) -> SbpPaymentResponse:
    """
    Возвращает ссылку и QR-код СБП (B2B) для пополнения баланса с расчётного
    счёта организации. Баланс зачисляется автоматически после оплаты.
    """
    if not wire_provider_configured(CONFIG.PRIMARY_WIRE_PROVIDER):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Оплата через СБП временно недоступна. Используйте оплату картой",
        )
    payment, deeplink = await payment_service.create_sbp_payment_for_topup(ws.workspace_id, data.amount)

    if payment.provider_transaction_id is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Не удалось подтвердить создание платежа через СБП. Повторите попытку",
        )

    return SbpPaymentResponse(
        payment_id=payment.id,
        qr_id=payment.provider_transaction_id,
        deeplink=deeplink,
        amount=payment.amount,
    )


@router.put("/spend-cap")
async def set_spend_cap(
    data: SpendCapUpdateRequest,
    ws: WorkspaceOwner,
    payment_service: PaymentSvc,
) -> SubscriptionWithPlanResponse:
    """
    Устанавливает лимит расходов на текущий период. По достижении лимита
    система блокирует новые звонки до конца периода. `null` снимает ограничение.
    """
    subscription = await payment_service.set_spend_cap(ws.workspace_id, data.spend_cap)
    if not subscription:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Подписка не найдена")
    return subscription_response(subscription)


@router.post("/cancel")
async def cancel_subscription(ws: WorkspaceOwner, payment_service: PaymentSvc) -> SubscriptionWithPlanResponse:
    """Отменяет подписку. Пока оплаченный период идёт, подписка действует до его конца; если он уже закончился,
    отмена наступает сразу и арендованные номера отключаются. Что именно произойдёт, заранее сообщает сводка
    `/billing/overview` в полях `cancel_is_immediate` и `numbers_released_by_cancel`."""
    subscription = await payment_service.cancel_subscription(ws.workspace_id)
    if not subscription:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Активная подписка не найдена")
    return subscription_response(subscription)


@router.post("/resume")
async def resume_subscription(ws: WorkspaceOwner, payment_service: PaymentSvc) -> SubscriptionWithPlanResponse:
    """Отменяет запланированное завершение подписки — она продолжит продлеваться в конце периода."""
    subscription = await payment_service.resume_subscription(ws.workspace_id)
    if not subscription:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Активная подписка не найдена")
    return subscription_response(subscription)


@router.get("/payments")
async def list_payments(ws: WorkspaceViewer, payment_service: PaymentSvc) -> list[PaymentResponse]:
    """Возвращает историю платежей рабочего пространства (подписки и пополнения) в обратном хронологическом порядке."""
    return [payment_response(payment, utcnow()) for payment in await payment_service.list_payments(ws.workspace_id)]


@router.post("/payments/{payment_id}/check-status")
async def check_payment_status(payment_id: UUID, ws: WorkspaceOwner, payment_service: PaymentSvc) -> PaymentResponse:
    """Проверяет существующую попытку оплаты у её провайдера. Не создаёт платёж и не списывает деньги повторно."""
    allowed, retry_after = await RateLimiter.acquire(f"payment-status:{ws.workspace_id}", rate=1 / 15, capacity=3)
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Статус недавно проверяли. Повторите проверку чуть позже",
            headers={"Retry-After": str(max(1, ceil(retry_after)))},
        )
    payment = await payment_service.check_payment_status(ws.workspace_id, payment_id)
    if payment is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Платёж не найден")
    return payment_response(payment, utcnow())


@router.post("/change-plan")
async def change_plan(
    data: ChangePlanRequest,
    ws: WorkspaceOwner,
    payment_service: PaymentSvc,
) -> ChangePlanResponse:
    """
    Повышает тариф сразу с доплатой за оставшуюся часть периода из баланса.
    Если средств не хватает, возвращает сумму нехватки. Понижение действует
    со следующего периода: до его начала сохраняются оплаченные условия,
    баланс при планировании понижения не меняется. Для триала нужна оплата подписки.
    """
    return await payment_service.change_plan(workspace_id=ws.workspace_id, new_plan_id=data.new_plan_id)


@router.post("/change-plan/cancel-scheduled")
async def cancel_scheduled_plan_change(ws: WorkspaceOwner, payment_service: PaymentSvc) -> SubscriptionWithPlanResponse:
    """Отменяет запланированную на конец периода смену тарифа — подписка продлится на текущем тарифе."""
    subscription = await payment_service.cancel_scheduled_plan_change(ws.workspace_id)
    if not subscription:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Активная подписка не найдена")
    return subscription_response(subscription)


@router.post("/change-plan/preview")
async def preview_change_plan(
    data: ChangePlanRequest,
    ws: WorkspaceOwner,
    payment_service: PaymentSvc,
) -> PlanChangePreviewResponse:
    """
    Показывает направление, дату применения и доплату из баланса без смены тарифа.
    Для понижения все суммы равны нулю: оно запланировано на следующий период,
    возврата за текущий период нет. Для повышения указывает недостающую сумму.
    """
    return await payment_service.preview_plan_change(workspace_id=ws.workspace_id, new_plan_id=data.new_plan_id)


@router.get("/invoices")
async def get_invoices(
    ws: WorkspaceViewer,
    invoice_service: InvoiceSvc,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> list[InvoiceResponse]:
    """Возвращает выставленные счета рабочего пространства (подписка и смены тарифа). Используется offset-пагинация."""
    return await invoice_service.list_invoices(ws.workspace_id, limit=limit, offset=offset)


@router.get("/invoices/{invoice_id}")
async def get_invoice(invoice_id: UUID, ws: WorkspaceViewer, invoice_service: InvoiceSvc) -> InvoiceResponse:
    """Возвращает полную информацию по счёту: позиции, суммы, статус оплаты, связанные платежи."""
    invoice = await invoice_service.get_invoice_by_id(invoice_id, ws.workspace_id)
    if not invoice:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Счёт не найден")
    return invoice
