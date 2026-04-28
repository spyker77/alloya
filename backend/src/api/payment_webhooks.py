import logging

from fastapi import APIRouter, Request, Response, status
from sqlalchemy.exc import IntegrityError

from src.dependencies import PaymentSvc
from src.enums.billing import PaymentProviderEnum
from src.infrastructure.payments import create_payment_provider

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/webhook/payment", tags=["payment-webhook"])


def _provider_ok_response(provider_enum: PaymentProviderEnum) -> Response:
    # CloudPayments expects {"code": 0}; bePaid expects plain HTTP 200.
    if provider_enum == PaymentProviderEnum.CLOUDPAYMENTS:
        return Response(
            content='{"code":0}',
            media_type="application/json",
            status_code=status.HTTP_200_OK,
        )
    return Response(status_code=status.HTTP_200_OK)


async def _handle_provider_webhook(
    request: Request,
    provider_enum: PaymentProviderEnum,
    payment_service: PaymentSvc,
) -> Response:
    body = await request.body()
    headers = dict(request.headers)

    provider = create_payment_provider(provider_enum)
    event = provider.verify_webhook(body, headers)

    if event is None:
        logger.warning("Invalid %s webhook: verification failed", provider_enum.value)
        return Response(status_code=status.HTTP_400_BAD_REQUEST)

    try:
        await payment_service.process_payment_webhook(event, provider_enum)
    except IntegrityError:
        # Duplicate (e.g. same sub) — don't retry.
        logger.warning("Integrity error processing %s webhook (likely duplicate), ignoring", provider_enum.value)
    except Exception:
        logger.exception("Error processing %s webhook", provider_enum.value)
        # 500 → provider retries. Payment processing is atomic so partial state is impossible.
        return Response(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR)

    return _provider_ok_response(provider_enum)


@router.post("/cloudpayments")
async def handle_cloudpayments_webhook(request: Request, payment_service: PaymentSvc) -> Response:
    return await _handle_provider_webhook(request, PaymentProviderEnum.CLOUDPAYMENTS, payment_service)


@router.post("/bepaid")
async def handle_bepaid_webhook(request: Request, payment_service: PaymentSvc) -> Response:
    return await _handle_provider_webhook(request, PaymentProviderEnum.BEPAID, payment_service)
