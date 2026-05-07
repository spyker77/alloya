import logging

from fastapi import APIRouter, HTTPException, Request, Response, status
from sqlalchemy.exc import IntegrityError

from src.dependencies import PaymentSvc
from src.enums.billing import PaymentProviderEnum
from src.infrastructure.payments import create_payment_provider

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
    event = provider.verify_webhook(body, headers)

    if event is None:
        logger.warning(f"Invalid {provider_enum.value} webhook: verification failed")
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="invalid_webhook")

    try:
        await payment_service.process_payment_webhook(event, provider_enum)
    except IntegrityError:
        # Duplicate (e.g. same sub) — don't retry.
        logger.warning(f"Integrity error processing {provider_enum.value} webhook (likely duplicate), ignoring")
    except Exception as exc:
        logger.exception(f"Error processing {provider_enum.value} webhook")
        # 500 → provider retries. Payment processing is atomic so partial state is impossible.
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="processing_error") from exc


@router.post("/cloudpayments")
async def handle_cloudpayments_webhook(request: Request, payment_service: PaymentSvc) -> Response:
    # CloudPayments specifically requires a `{"code":0}` JSON body to acknowledge,
    # so this handler returns a custom Response rather than the decorator-status pattern.
    await _process_provider_webhook(request, PaymentProviderEnum.CLOUDPAYMENTS, payment_service)
    return Response(content='{"code":0}', media_type="application/json")


@router.post("/bepaid", status_code=status.HTTP_200_OK, response_class=Response)
async def handle_bepaid_webhook(request: Request, payment_service: PaymentSvc) -> None:
    # bePaid expects plain empty 200 (no JSON body). response_class=Response suppresses
    # FastAPI's default JSON serialization that would otherwise emit "null".
    await _process_provider_webhook(request, PaymentProviderEnum.BEPAID, payment_service)
