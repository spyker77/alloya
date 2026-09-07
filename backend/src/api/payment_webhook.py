import logging

from fastapi import APIRouter, HTTPException, Request, Response, status

from src.dependencies import PaymentSvc
from src.enums.billing import PaymentProviderEnum
from src.infrastructure.payments.base import PAYMENT_WEBHOOK_PATHS
from src.infrastructure.payments.factory import create_payment_provider

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/webhook/payment", tags=["payment-webhook"])


async def _process_provider_webhook(
    request: Request,
    provider_enum: PaymentProviderEnum,
    payment_service: PaymentSvc,
) -> None:
    body = await request.body()
    headers = dict(request.headers)

    provider = create_payment_provider(provider_enum)
    event = await provider.verify_webhook(body, headers)

    if event is None:
        logger.warning(f"Invalid {provider_enum.value} webhook: verification failed")
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="invalid_webhook")

    try:
        await payment_service.process_payment_webhook(event, provider_enum)
    except Exception as e:
        logger.exception(f"Error processing {provider_enum.value} webhook")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="processing_error") from e


@router.post(PAYMENT_WEBHOOK_PATHS[PaymentProviderEnum.CLOUDPAYMENTS])
async def handle_cloudpayments_webhook(request: Request, payment_service: PaymentSvc) -> Response:
    """Принимает уведомление об оплате от CloudPayments и обновляет статус платежа. При успехе зачисляет средства на баланс."""
    await _process_provider_webhook(request, PaymentProviderEnum.CLOUDPAYMENTS, payment_service)
    return Response(content='{"code":0}', media_type="application/json")


@router.post(PAYMENT_WEBHOOK_PATHS[PaymentProviderEnum.BEPAID], status_code=status.HTTP_200_OK, response_class=Response)
async def handle_bepaid_webhook(request: Request, payment_service: PaymentSvc) -> None:
    """Принимает уведомление об оплате от bePaid и обновляет статус платежа. При успехе зачисляет средства на баланс."""
    await _process_provider_webhook(request, PaymentProviderEnum.BEPAID, payment_service)


@router.post(
    PAYMENT_WEBHOOK_PATHS[PaymentProviderEnum.TBANK_BUSINESS],
    status_code=status.HTTP_200_OK,
    response_class=Response,
)
async def handle_tbank_webhook(request: Request, payment_service: PaymentSvc) -> None:
    """Принимает уведомление об оплате по счёту от Т-Банка и обновляет статус платежа. При успехе зачисляет средства на баланс."""
    await _process_provider_webhook(request, PaymentProviderEnum.TBANK_BUSINESS, payment_service)


@router.post(
    PAYMENT_WEBHOOK_PATHS[PaymentProviderEnum.TOCHKA_BUSINESS],
    status_code=status.HTTP_200_OK,
    response_class=Response,
)
async def handle_tochka_webhook(request: Request, payment_service: PaymentSvc) -> None:
    """Принимает уведомление об оплате по счёту от банка «Точка» и обновляет статус платежа. При успехе зачисляет средства на баланс."""
    await _process_provider_webhook(request, PaymentProviderEnum.TOCHKA_BUSINESS, payment_service)
