import logging
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, status

from src.config import CONFIG
from src.dependencies import (
    InvoiceSvc,
    JwtUser,
    PaymentSvc,
    VerifiedOwner,
    WorkspaceMember,
    WorkspaceOwner,
)
from src.enums.billing import SubscriptionStatusEnum
from src.infrastructure.payments.base import wire_provider_configured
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
    renewal_credit_applied,
    renewal_price,
    resolve_entitlement,
)
from src.services.payment_errors import PaymentRequestError
from src.services.trial import get_trial_summary

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/billing", tags=["billing"])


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
    if subscription:
        cycle_billed = await get_cycle_billed_minor(subscription)
        cycle_seconds = await get_cycle_usage_seconds(subscription)

    entitlement = await resolve_entitlement(subscription)

    renewal_price_minor = 0
    renewal_credit_minor = 0
    if (
        subscription
        and subscription.plan
        and subscription.status == SubscriptionStatusEnum.ACTIVE
        and not subscription.cancel_at_period_end
    ):
        renewal_price_minor = renewal_price(subscription)
        renewal_credit_minor = renewal_credit_applied(subscription)

    return BillingOverviewResponse(
        subscription=subscription,
        recent_payments=recent_payments,
        trial=await get_trial_summary(ws.workspace_id),
        cycle_billed_minor=cycle_billed,
        cycle_seconds_used=cycle_seconds,
        monthly_burn_minor=(await compute_balance_runway(ws.workspace_id)).monthly_burn_minor,
        calls_admitted=entitlement.admits,
        calls_blocked_i18n_key=entitlement.blocked_i18n_key,
        renewal_price_minor=renewal_price_minor,
        renewal_credit_minor=renewal_credit_minor,
        autopay_enabled=bool(subscription and subscription.provider_token),
        card_provider=CONFIG.PRIMARY_CARD_PROVIDER,
    )


@router.get("/trial")
async def get_workspace_trial(ws: WorkspaceMember) -> TrialSummaryResponse | None:
    """Возвращает состояние триала: включённые минуты и остаток. `null`, если триала нет. Доступно всем участникам рабочего пространства."""
    return await get_trial_summary(ws.workspace_id)


@router.get("/subscription")
async def get_subscription(ws: WorkspaceMember, payment_service: PaymentSvc) -> SubscriptionWithPlanResponse | None:
    """Возвращает текущую подписку рабочего пространства. `null`, если пользователь ещё не оплачивал."""
    return await payment_service.get_subscription(ws.workspace_id)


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
    try:
        return await payment_service.create_checkout(
            workspace_id=ws.workspace_id,
            plan_id=data.plan_id,
            payment_provider=data.payment_provider,
            customer_email=user.email,
            success_url=data.success_url,
            fail_url=data.fail_url,
            billing_interval=data.billing_interval,
        )
    except PaymentRequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=exc.detail,
        ) from exc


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
    try:
        return await payment_service.create_topup(
            workspace_id=ws.workspace_id,
            amount=data.amount,
            payment_provider=data.payment_provider,
            customer_email=user.email,
            success_url=data.success_url,
            fail_url=data.fail_url,
        )
    except PaymentRequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=exc.detail,
        ) from exc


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
    try:
        payment = await payment_service.create_invoice_for_topup(ws.workspace_id, data.amount)
    except PaymentRequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=exc.detail,
        ) from exc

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
    try:
        payment, deeplink = await payment_service.create_sbp_payment_for_topup(ws.workspace_id, data.amount)
    except PaymentRequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=exc.detail,
        ) from exc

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
    # Admit blocks new calls once period-to-date billed reaches the ceiling.
    subscription = await payment_service.set_spend_cap(ws.workspace_id, data.spend_cap)
    if not subscription:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Подписка не найдена")
    return subscription


@router.post("/cancel")
async def cancel_subscription(ws: WorkspaceOwner, payment_service: PaymentSvc) -> SubscriptionWithPlanResponse:
    """Отменяет активную подписку. Подписка действует до конца оплаченного периода."""
    subscription = await payment_service.cancel_subscription(ws.workspace_id)
    if not subscription:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Активная подписка не найдена")
    return subscription


@router.post("/resume")
async def resume_subscription(ws: WorkspaceOwner, payment_service: PaymentSvc) -> SubscriptionWithPlanResponse:
    """Отменяет запланированное завершение подписки — она продолжит продлеваться в конце периода."""
    try:
        subscription = await payment_service.resume_subscription(ws.workspace_id)
    except PaymentRequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=exc.detail,
        ) from exc
    if not subscription:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Активная подписка не найдена")
    return subscription


@router.get("/payments")
async def list_payments(ws: WorkspaceMember, payment_service: PaymentSvc) -> list[PaymentResponse]:
    """Возвращает историю платежей рабочего пространства (подписки и пополнения) в обратном хронологическом порядке."""
    return await payment_service.list_payments(ws.workspace_id)


@router.post("/change-plan")
async def change_plan(
    data: ChangePlanRequest,
    ws: WorkspaceOwner,
    payment_service: PaymentSvc,
) -> ChangePlanResponse:
    """
    Меняет тариф активной подписки с проратацией. Понижение зачисляется остатком
    на баланс рабочего пространства. Повышение с доплатой списывает разницу с
    баланса сразу; если баланса не хватает — запрос отклоняется с суммой нехватки
    (нужно пополнить баланс). Для перехода с триала — subscribe.
    """
    try:
        return await payment_service.change_plan(
            workspace_id=ws.workspace_id,
            new_plan_id=data.new_plan_id,
            billing_interval=data.billing_interval,
        )
    except PaymentRequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=exc.detail,
        ) from exc


@router.post("/change-plan/preview")
async def preview_change_plan(
    data: ChangePlanRequest,
    ws: WorkspaceOwner,
    payment_service: PaymentSvc,
) -> PlanChangePreviewResponse:
    """
    Показывает точную сумму смены тарифа без применения: направление (повышение/
    понижение), списание с баланса или зачисление, и сколько не хватает, если
    баланса мало. Используется формой смены тарифа перед подтверждением.
    """
    try:
        return await payment_service.preview_plan_change(
            workspace_id=ws.workspace_id,
            new_plan_id=data.new_plan_id,
            billing_interval=data.billing_interval,
        )
    except PaymentRequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=exc.detail,
        ) from exc


@router.get("/invoices")
async def get_invoices(
    ws: WorkspaceMember,
    invoice_service: InvoiceSvc,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> list[InvoiceResponse]:
    """Возвращает выставленные счета рабочего пространства (подписка и смены тарифа). Используется offset-пагинация."""
    return await invoice_service.list_invoices(ws.workspace_id, limit=limit, offset=offset)


@router.get("/invoices/{invoice_id}")
async def get_invoice(invoice_id: UUID, ws: WorkspaceMember, invoice_service: InvoiceSvc) -> InvoiceResponse:
    """Возвращает полную информацию по счёту: позиции, суммы, статус оплаты, связанные платежи."""
    invoice = await invoice_service.get_invoice_by_id(invoice_id, ws.workspace_id)
    if not invoice:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Счёт не найден")
    return invoice
