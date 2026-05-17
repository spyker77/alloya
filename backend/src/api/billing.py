import logging
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, status

from src.dependencies import CurrentUser, InvoiceSvc, PaymentSvc, WorkspaceMember, WorkspaceOwner
from src.schemas.billing import (
    AutoReloadUpdateRequest,
    BillingOverviewResponse,
    BillingPlanResponse,
    ChangePlanRequest,
    ChangePlanResponse,
    CheckoutResponse,
    InvoiceResponse,
    PaymentMethodResponse,
    PaymentResponse,
    SpendCapUpdateRequest,
    SubscribeRequest,
    SubscriptionWithPlanResponse,
    TopupRequest,
    TrialSummaryResponse,
)
from src.services.billing import get_period_billed_minor, get_period_usage_seconds
from src.services.trial import get_trial_summary

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/billing", tags=["billing"])


@router.get("/plans")
async def list_plans(payment_service: PaymentSvc) -> list[BillingPlanResponse]:
    """Возвращает каталог активных тарифов с ценами, включёнными минутами и стоимостью сверхлимитной минуты. Публичный эндпоинт."""
    return await payment_service.list_active_plans()


@router.get("/overview")
async def get_billing_overview(ws: WorkspaceOwner, payment_service: PaymentSvc) -> BillingOverviewResponse:
    """
    Возвращает сводную информацию по биллингу рабочего пространства: подписка,
    сохранённые карты, последние платежи, триал, использование и списания за
    текущий период. Один запрос вместо нескольких для отрисовки страницы
    биллинга.
    """
    subscription = await payment_service.get_subscription(ws.workspace_id)
    payment_methods = await payment_service.list_payment_methods(ws.workspace_id)
    recent_payments = await payment_service.list_payments(ws.workspace_id, limit=10)

    period_billed = 0
    period_seconds = 0
    if subscription:
        period_billed = await get_period_billed_minor(subscription)
        period_seconds = await get_period_usage_seconds(subscription)

    return BillingOverviewResponse(
        subscription=subscription,
        payment_methods=payment_methods,
        recent_payments=recent_payments,
        trial=await get_trial_summary(ws.workspace_id),
        period_billed_minor=period_billed,
        period_seconds_used=period_seconds,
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
    user: CurrentUser,
    ws: WorkspaceOwner,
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
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e


@router.post("/topup", status_code=status.HTTP_201_CREATED)
async def topup_balance(
    data: TopupRequest,
    user: CurrentUser,
    ws: WorkspaceOwner,
    payment_service: PaymentSvc,
) -> CheckoutResponse:
    """
    Пополняет предоплаченный баланс рабочего пространства. Возвращает
    `redirect_url`; баланс зачисляется после подтверждения оплаты. Карта при
    первой оплате сохраняется для автопополнений. Минимальная сумма задана
    в схеме запроса.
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
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e


@router.put("/auto-reload")
async def set_auto_reload(
    data: AutoReloadUpdateRequest,
    ws: WorkspaceOwner,
    payment_service: PaymentSvc,
) -> SubscriptionWithPlanResponse:
    """
    Включает или меняет настройки автопополнения баланса. Требует наличия
    сохранённой карты (появляется после первого ручного пополнения).
    """
    try:
        subscription = await payment_service.set_auto_reload(
            workspace_id=ws.workspace_id,
            enabled=data.enabled,
            threshold_minor=data.threshold_minor,
            amount_minor=data.amount_minor,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    if not subscription:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Подписка не найдена")
    return subscription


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


@router.get("/payments")
async def list_payments(ws: WorkspaceMember, payment_service: PaymentSvc) -> list[PaymentResponse]:
    """Возвращает историю платежей рабочего пространства (подписки и пополнения) в обратном хронологическом порядке."""
    return await payment_service.list_payments(ws.workspace_id)


@router.get("/payment-methods")
async def list_payment_methods(ws: WorkspaceMember, payment_service: PaymentSvc) -> list[PaymentMethodResponse]:
    """Возвращает сохранённые способы оплаты (карты) с маскированными данными. Полный номер карты не хранится."""
    return await payment_service.list_payment_methods(ws.workspace_id)


@router.delete("/payment-methods/{method_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_payment_method(method_id: UUID, ws: WorkspaceOwner, payment_service: PaymentSvc) -> None:
    """Удаляет сохранённую карту. Перед удалением отключите автопополнение на этой карте — иначе запрос будет отклонён."""
    try:
        success = await payment_service.delete_payment_method(ws.workspace_id, method_id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e
    if not success:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Способ оплаты не найден")


@router.patch("/payment-methods/{method_id}/set-default")
async def set_default_payment_method(
    method_id: UUID,
    ws: WorkspaceOwner,
    payment_service: PaymentSvc,
) -> PaymentMethodResponse:
    """Делает указанную карту способом оплаты по умолчанию. В рамках одного провайдера может быть только одна карта по умолчанию."""
    try:
        method = await payment_service.set_default_payment_method(ws.workspace_id, method_id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e
    return method


@router.post("/change-plan")
async def change_plan(
    data: ChangePlanRequest,
    ws: WorkspaceOwner,
    payment_service: PaymentSvc,
) -> ChangePlanResponse:
    """
    Меняет тариф активной подписки с проратацией. Повышение списывается с
    сохранённой карты сразу; понижение зачисляется остатком на баланс
    рабочего пространства. Для перехода с триала используется subscribe.
    """
    try:
        return await payment_service.change_plan(
            workspace_id=ws.workspace_id,
            new_plan_id=data.new_plan_id,
            billing_interval=data.billing_interval,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e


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
