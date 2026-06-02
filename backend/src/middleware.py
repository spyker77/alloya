import uuid
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.types import ASGIApp, Message, Receive, Scope, Send


class ErrorDetail(BaseModel):
    code: str
    message: str
    request_id: str | None = None
    details: Any | None = None


class ErrorResponse(BaseModel):
    error: ErrorDetail


class RequestIDMiddleware:
    # Honours client-provided X-Request-ID header; otherwise generates a UUID.
    # Stored on request.state.request_id and echoed in response X-Request-ID.
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers", []))
        request_id = (headers.get(b"x-request-id", b"") or b"").decode() or str(uuid.uuid4())

        scope.setdefault("state", {})
        scope["state"]["request_id"] = request_id

        async def send_with_request_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                response_headers = list(message.get("headers", []))
                response_headers.append((b"x-request-id", request_id.encode()))
                message["headers"] = response_headers
            await send(message)

        await self.app(scope, receive, send_with_request_id)


def get_request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


def setup_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
        request_id = get_request_id(request)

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

        error_response = ErrorResponse(
            error=ErrorDetail(code=code, message=message, request_id=request_id, details=details)
        )

        # Preserve any headers the raiser set (e.g. Retry-After on 429) alongside the request id.
        response_headers = dict(exc.headers or {})
        if request_id:
            response_headers["X-Request-ID"] = request_id

        return JSONResponse(
            status_code=exc.status_code,
            content=error_response.model_dump(exclude_none=True),
            headers=response_headers or None,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        request_id = get_request_id(request)

        # Strip `ctx` — Pydantic V2 may stash non-serializable ValueError instances there.
        errors = [{k: v for k, v in e.items() if k != "ctx"} for e in exc.errors()]
        first_error = errors[0] if errors else {}
        field = ".".join(str(loc) for loc in first_error.get("loc", ["unknown"]))
        msg = first_error.get("msg", "Validation error")

        error_response = ErrorResponse(
            error=ErrorDetail(
                code="validation_error",
                message=f"{field}: {msg}",
                request_id=request_id,
                details=errors if len(errors) > 1 else None,
            )
        )

        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content=error_response.model_dump(exclude_none=True),
            headers={"X-Request-ID": request_id} if request_id else None,
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        request_id = get_request_id(request)

        error_response = ErrorResponse(
            error=ErrorDetail(
                code="internal_error",
                message="An unexpected error occurred",
                request_id=request_id,
            )
        )

        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=error_response.model_dump(exclude_none=True),
            headers={"X-Request-ID": request_id} if request_id else None,
        )
