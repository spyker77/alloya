from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from src.services.call import CallSearchTimeout


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: Any | None = None


class ErrorResponse(BaseModel):
    error: ErrorDetail


def setup_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
        details: Any | None = None
        if isinstance(exc.detail, dict):
            code = exc.detail.get("code", "error")
            message = exc.detail.get("message", str(exc.detail))
            # Non-reserved keys are surfaced under `details` for structured context (e.g. quota info).
            extras = {k: v for k, v in exc.detail.items() if k not in ("code", "message")}
            if extras:
                details = extras
        else:
            # e.g. 404 → "not_found".
            try:
                code = HTTPStatus(exc.status_code).phrase.lower().replace(" ", "_")
            except ValueError:
                code = "error"

            message = str(exc.detail)

        error_response = ErrorResponse(error=ErrorDetail(code=code, message=message, details=details))

        return JSONResponse(
            status_code=exc.status_code,
            content=error_response.model_dump(exclude_none=True),
            # Preserve any headers the raiser set (e.g. Retry-After on 429).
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

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Strip `ctx` — Pydantic V2 may stash non-serializable ValueError instances there.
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
