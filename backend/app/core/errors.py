"""The single error envelope every API error uses (TDD §6).

    {"error": {"code": "...", "message": "...", "details": ..., "request_id": "..."}}

Rules:
- `code` is a stable, application-owned identifier that clients may branch on.
- `message` is safe to show a user. It never contains secrets, prompts or raw
  provider/SDK payloads.
- Validation details name the field and the problem, but never echo the
  submitted value, which could be a prompt or an API key.
"""

import math
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.context import current_request_id


class ErrorBody(BaseModel):
    code: str
    message: str
    details: Any | None = None
    request_id: str | None = None


class ErrorEnvelope(BaseModel):
    error: ErrorBody


class AppError(Exception):
    """Base class for expected, client-facing errors raised by application code."""

    status_code: int = 500
    code: str = "internal_error"
    message: str = "An unexpected error occurred."
    # Extra response headers, e.g. WWW-Authenticate on a 401 (RFC 9110 requires it).
    headers: dict[str, str] | None = None

    def __init__(self, message: str | None = None, *, details: Any | None = None) -> None:
        super().__init__(message or self.message)
        self.message = message or self.message
        self.details = details


class UnauthenticatedError(AppError):
    """No credentials, or credentials that don't verify (401).

    Deliberately vague: the message never says *why* a token was rejected
    (expired? wrong signature? unknown user?), because that helps attackers
    probe the verifier. The reason goes to server logs instead.
    """

    status_code = 401
    code = "unauthenticated"
    message = "Authentication required."
    headers = {"WWW-Authenticate": "Bearer"}  # noqa: RUF012  (read-only class constant)


class NotFoundError(AppError):
    # Also used for resources owned by another user, so a response never reveals
    # whether someone else's ID exists (TDD §6).
    status_code = 404
    code = "not_found"
    message = "The requested resource was not found."


class BadRequestError(AppError):
    status_code = 400
    code = "bad_request"
    message = "The request is invalid."


class ConflictError(AppError):
    status_code = 409
    code = "conflict"
    message = "The request conflicts with the current state."


class UnprocessableError(AppError):
    """Well-formed, but breaks a business rule (e.g. a parameter the model doesn't support)."""

    status_code = 422
    code = "validation_failed"
    message = "The request could not be processed."


class TooManyRequestsError(AppError):
    status_code = 429
    code = "rate_limited"
    message = "Too many attempts. Try again shortly."

    def __init__(self, retry_after_seconds: float) -> None:
        super().__init__()
        self.headers = {"Retry-After": str(max(1, math.ceil(retry_after_seconds)))}


class ServiceUnavailableError(AppError):
    status_code = 503
    code = "service_unavailable"
    message = "This feature is temporarily unavailable."


class AuthUnavailableHttpError(ServiceUnavailableError):
    code = "auth_unavailable"
    message = "Sign-in can't be checked right now. Please try again shortly."

    def __init__(self) -> None:
        super().__init__()
        self.headers = {"Retry-After": "30"}


def error_response(
    status_code: int,
    code: str,
    message: str,
    details: Any | None = None,
    request_id: str | None = None,
) -> JSONResponse:
    body = ErrorEnvelope(
        error=ErrorBody(
            code=code,
            message=message,
            details=details,
            request_id=request_id or current_request_id(),
        )
    )
    return JSONResponse(status_code=status_code, content=body.model_dump(mode="json"))


def internal_error_response(request_id: str | None) -> JSONResponse:
    return error_response(500, AppError.code, AppError.message, request_id=request_id)


_HTTP_CODES = {
    400: "bad_request",
    401: "unauthenticated",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "payload_too_large",
    429: "rate_limited",
}


async def _handle_app_error(_: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, AppError):  # narrows the type for mypy
        raise exc
    response = error_response(exc.status_code, exc.code, exc.message, exc.details)
    if exc.headers:
        response.headers.update(exc.headers)
    return response


async def _handle_http_exception(_: Request, exc: Exception) -> JSONResponse:
    # Framework-raised errors, e.g. unknown route (404) or wrong method (405).
    if not isinstance(exc, StarletteHTTPException):  # narrows the type for mypy
        raise exc
    code = _HTTP_CODES.get(exc.status_code, "http_error")
    message = exc.detail if isinstance(exc.detail, str) else "Request failed."
    response = error_response(exc.status_code, code, message)
    if exc.headers:
        response.headers.update(exc.headers)
    return response


async def _handle_validation_error(_: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, RequestValidationError):  # narrows the type for mypy
        raise exc
    # Deliberately drop Pydantic's "input" and "ctx" keys: they echo the submitted value.
    details = [
        {"loc": list(err.get("loc", ())), "type": err.get("type"), "msg": err.get("msg")}
        for err in exc.errors()
    ]
    return error_response(422, "validation_error", "Request validation failed.", details)


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, _handle_app_error)
    app.add_exception_handler(StarletteHTTPException, _handle_http_exception)
    app.add_exception_handler(RequestValidationError, _handle_validation_error)
    # Unhandled exceptions are caught by RequestContextMiddleware (see middleware.py).
