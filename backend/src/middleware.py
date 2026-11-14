import logging
import re
from http import HTTPStatus
from typing import Any

import orjson
from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from src.integrations.base import (
    IntegrationAuthError,
    IntegrationConfigError,
    IntegrationError,
    IntegrationTransientError,
)
from src.services.call import CallSearchTimeout
from src.services.knowledge import KnowledgeDeletionError
from src.services.numbers import (
    InsufficientBalanceError,
    PhoneNumberAlreadyRegistered,
    PhoneNumberProvisioningError,
    RentalCategoryUnavailableError,
    RentalRegionNotFoundError,
    SipInventoryUnavailable,
    SipRouteChangedError,
    UnsupportedCountryError,
)
from src.services.payment_errors import PaymentRequestError
from src.services.workspace import WorkspaceNotFound

logger = logging.getLogger(__name__)


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: Any | None = None


class ErrorResponse(BaseModel):
    error: ErrorDetail


def error_response(status_code: int, message: str) -> JSONResponse:
    try:
        code = HTTPStatus(status_code).phrase.lower().replace(" ", "_")
    except ValueError:
        code = "error"

    return JSONResponse(
        status_code=status_code,
        content=ErrorResponse(error=ErrorDetail(code=code, message=message)).model_dump(exclude_none=True),
    )


def setup_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
        details: Any | None = None
        if isinstance(exc.detail, dict):
            code = exc.detail.get("code", "error")
            message = exc.detail.get("message", str(exc.detail))
            extras = {k: v for k, v in exc.detail.items() if k not in ("code", "message")}
            if extras:
                details = extras
        else:
            try:
                code = HTTPStatus(exc.status_code).phrase.lower().replace(" ", "_")
            except ValueError:
                code = "error"

            message = str(exc.detail)

        error_response = ErrorResponse(error=ErrorDetail(code=code, message=message, details=details))

        return JSONResponse(
            status_code=exc.status_code,
            content=error_response.model_dump(exclude_none=True),
            headers=dict(exc.headers) if exc.headers else None,
        )

    @app.exception_handler(CallSearchTimeout)
    async def call_search_timeout_handler(request: Request, exc: CallSearchTimeout) -> JSONResponse:
        error_response = ErrorResponse(
            error=ErrorDetail(
                code="search_too_expensive",
                message="Поиск занял слишком много времени. Уточните запрос и попробуйте ещё раз.",
            )
        )

        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content=error_response.model_dump(exclude_none=True),
        )

    @app.exception_handler(PaymentRequestError)
    async def payment_request_error_handler(request: Request, exc: PaymentRequestError) -> JSONResponse:
        return error_response(status.HTTP_400_BAD_REQUEST, exc.detail)

    @app.exception_handler(IntegrationError)
    async def integration_error_handler(request: Request, exc: IntegrationError) -> JSONResponse:
        match exc:
            case IntegrationAuthError():
                status_code, message = status.HTTP_401_UNAUTHORIZED, "integration_auth_failed"
            case IntegrationConfigError():
                status_code, message = status.HTTP_400_BAD_REQUEST, "integration_config_invalid"
            case IntegrationTransientError():
                status_code, message = status.HTTP_503_SERVICE_UNAVAILABLE, "integration_transient"
            case _:
                status_code, message = status.HTTP_502_BAD_GATEWAY, "integration_error"
        logger.log(
            logging.ERROR if status_code >= 500 else logging.INFO,
            f"Integration request failed: {type(exc).__name__} ({request.method} {request.url.path})",
        )
        return error_response(status_code, message)

    @app.exception_handler(KnowledgeDeletionError)
    async def knowledge_deletion_error_handler(request: Request, exc: KnowledgeDeletionError) -> JSONResponse:
        return error_response(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Не удалось обновить базу знаний. Повторите попытку",
        )

    @app.exception_handler(WorkspaceNotFound)
    async def workspace_not_found_handler(request: Request, exc: WorkspaceNotFound) -> JSONResponse:
        return error_response(status.HTTP_404_NOT_FOUND, "Рабочее пространство не найдено")

    @app.exception_handler(PhoneNumberAlreadyRegistered)
    async def phone_number_registered_handler(request: Request, exc: PhoneNumberAlreadyRegistered) -> JSONResponse:
        return error_response(status.HTTP_409_CONFLICT, f"Номер телефона {exc} уже зарегистрирован")

    @app.exception_handler(PhoneNumberProvisioningError)
    async def phone_provisioning_handler(request: Request, exc: PhoneNumberProvisioningError) -> JSONResponse:
        return error_response(status.HTTP_409_CONFLICT, "Номер ещё подключается — подождите минуту и попробуйте снова")

    @app.exception_handler(SipInventoryUnavailable)
    async def sip_inventory_unavailable_handler(request: Request, exc: SipInventoryUnavailable) -> JSONResponse:
        return error_response(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Не удалось проверить настройки SIP-транка. Попробуйте позже",
        )

    @app.exception_handler(SipRouteChangedError)
    async def sip_route_changed_handler(request: Request, exc: SipRouteChangedError) -> JSONResponse:
        return error_response(
            status.HTTP_409_CONFLICT,
            "Настройки SIP-транка отличаются от сохранённых. Проверьте их перед переподключением номера",
        )

    @app.exception_handler(UnsupportedCountryError)
    async def unsupported_country_handler(request: Request, exc: UnsupportedCountryError) -> JSONResponse:
        return error_response(status.HTTP_400_BAD_REQUEST, "Аренда номеров в выбранной стране недоступна")

    @app.exception_handler(RentalRegionNotFoundError)
    async def rental_region_missing_handler(request: Request, exc: RentalRegionNotFoundError) -> JSONResponse:
        return error_response(status.HTTP_404_NOT_FOUND, "Выбранный регион не найден в каталоге")

    @app.exception_handler(RentalCategoryUnavailableError)
    async def rental_category_unavailable_handler(
        request: Request,
        exc: RentalCategoryUnavailableError,
    ) -> JSONResponse:
        return error_response(
            status.HTTP_409_CONFLICT,
            "В выбранной категории нет свободных номеров. Попробуйте другую категорию или регион",
        )

    @app.exception_handler(InsufficientBalanceError)
    async def insufficient_balance_handler(request: Request, exc: InsufficientBalanceError) -> JSONResponse:
        return error_response(
            status.HTTP_402_PAYMENT_REQUIRED,
            f"Недостаточно средств. Нужно {exc.required_minor / 100:.0f} ₽, "
            f"на балансе {exc.available_minor / 100:.0f} ₽. Пополните баланс",
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [{k: v for k, v in e.items() if k != "ctx"} for e in exc.errors()]
        first_error = errors[0] if errors else {}
        field = ".".join(str(loc) for loc in first_error.get("loc", ["unknown"]))
        msg = first_error.get("msg", "Validation error")

        error_response = ErrorResponse(
            error=ErrorDetail(
                code="validation_error",
                message=f"{field}: {msg}",
                details=errors if len(errors) > 1 else None,
            )
        )

        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content=error_response.model_dump(exclude_none=True),
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        error_response = ErrorResponse(
            error=ErrorDetail(
                code="internal_error",
                message="Произошла непредвиденная ошибка",
            )
        )

        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=error_response.model_dump(exclude_none=True),
        )


MULTIPART_OVERHEAD_BYTES = 64 * 1024
DEFAULT_MAX_BODY_BYTES = 1024 * 1024
CALL_LIST_BYTES_PER_CONTACT = 512


def declared_length(scope: Scope) -> int | None:
    for name, value in scope.get("headers", []):
        if name == b"content-length":
            try:
                return int(value)
            except ValueError:
                return None
    return None


def too_large(limit: int) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
        detail=f"Запрос слишком большой. Максимум: {limit // 1024 // 1024} МБ",
    )


class BodySizeLimitMiddleware:
    def __init__(self, app: ASGIApp, default_limit: int, route_limits: tuple[tuple[re.Pattern[str], int], ...]) -> None:
        self.app = app
        self.default_limit = default_limit
        self.route_limits = route_limits

    def limit_for(self, path: str) -> int:
        for pattern, limit in self.route_limits:
            if pattern.match(path):
                return limit
        return self.default_limit

    async def reject(self, send: Send, limit: int, path: str) -> None:
        detail = too_large(limit).detail
        logger.warning(f"Refused an oversized request body on {path} (limit {limit} bytes)")
        error = ErrorResponse(
            error=ErrorDetail(
                code=HTTPStatus.CONTENT_TOO_LARGE.phrase.lower().replace(" ", "_"),
                message=detail,
            )
        )
        body = orjson.dumps(error.model_dump(exclude_none=True))
        await send(
            {
                "type": "http.response.start",
                "status": status.HTTP_413_CONTENT_TOO_LARGE,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        limit = self.limit_for(path)
        declared = declared_length(scope)
        if declared is not None and declared > limit:
            await self.reject(send, limit, path)
            return

        received = 0

        async def counted_receive() -> Message:
            nonlocal received
            message = await receive()
            if message.get("type") == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    logger.warning(f"Streamed body passed the limit on {path} ({received} > {limit} bytes)")
                    raise too_large(limit)
            return message

        await self.app(scope, counted_receive, send)
