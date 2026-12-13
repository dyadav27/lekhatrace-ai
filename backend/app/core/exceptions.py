"""Domain exceptions and FastAPI exception handlers with consistent JSON envelopes."""

import logging
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)


class DomainError(Exception):
    """Base exception for all domain and business-rule errors."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 400,
        code: str = "DOMAIN_ERROR",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.details = details


class UnauthorizedError(DomainError):
    """Raised when authentication credentials are missing or invalid."""

    def __init__(
        self,
        message: str = "Authentication required.",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, status_code=401, code="UNAUTHORIZED", details=details)


class NotFoundError(DomainError):
    """Raised when a requested entity does not exist within the tenant scope."""

    def __init__(self, message: str = "Resource not found.", details: dict[str, Any] | None = None) -> None:
        super().__init__(message, status_code=404, code="NOT_FOUND", details=details)


class ForbiddenError(DomainError):
    """Raised when an actor lacks authorization or tenant access."""

    def __init__(self, message: str = "Access forbidden.", details: dict[str, Any] | None = None) -> None:
        super().__init__(message, status_code=403, code="FORBIDDEN", details=details)


class ValidationError(DomainError):
    """Raised when domain validation fails."""

    def __init__(self, message: str = "Validation failed.", details: dict[str, Any] | None = None) -> None:
        super().__init__(message, status_code=422, code="VALIDATION_ERROR", details=details)


class ConflictError(DomainError):
    """Raised on uniqueness or state conflicts."""

    def __init__(self, message: str = "Resource conflict.", details: dict[str, Any] | None = None) -> None:
        super().__init__(message, status_code=409, code="CONFLICT", details=details)


class UploadCapacityError(DomainError):
    def __init__(self) -> None:
        super().__init__("Upload capacity is currently full. Please retry shortly.", status_code=429, code="UPLOAD_CAPACITY")


class StorageQuotaError(DomainError):
    def __init__(self, quota_bytes: int) -> None:
        super().__init__("Company storage quota would be exceeded.", status_code=413, code="STORAGE_QUOTA", details={"quota_bytes": quota_bytes})


class ImmutabilityError(DomainError):
    """Raised when attempting to modify or delete append-only accounting/audit records."""

    def __init__(
        self,
        message: str = "Posted accounting records are immutable; use a reversal entry.",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, status_code=409, code="IMMUTABILITY_VIOLATION", details=details)


def _error_payload(error_code: str, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "error_code": error_code,
        "message": message,
        "details": details,
    }


async def domain_error_handler(_request: Request, exc: DomainError) -> JSONResponse:
    """Serialize DomainError exceptions into consistent JSON responses."""
    return JSONResponse(
        status_code=exc.status_code,
        content=_error_payload(exc.code, exc.message, exc.details),
    )


async def http_exception_handler(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
    """Serialize HTTPException into the standard error envelope."""
    error_code = "UNAUTHORIZED" if exc.status_code == 401 else f"HTTP_{exc.status_code}"
    message = exc.detail if isinstance(exc.detail, str) else "Request failed."
    details = exc.detail if isinstance(exc.detail, dict) else None
    return JSONResponse(
        status_code=exc.status_code,
        content=_error_payload(error_code, message, details),
        headers=getattr(exc, "headers", None),
    )


async def validation_exception_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
    """Serialize request validation errors without exposing internal traces."""
    return JSONResponse(
        status_code=422,
        content=_error_payload(
            "VALIDATION_ERROR",
            "Request validation failed.",
            {"errors": jsonable_encoder(exc.errors())},
        ),
    )


async def unhandled_exception_handler(_request: Request, exc: Exception) -> JSONResponse:
    """Return a sanitized 500 response without leaking stack traces or internals."""
    logger.exception("Unhandled server exception: %s", type(exc).__name__)
    return JSONResponse(
        status_code=500,
        content=_error_payload(
            "INTERNAL_SERVER_ERROR",
            "An unexpected internal error occurred.",
            None,
        ),
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Register domain and standard HTTP exception handlers on the FastAPI application."""
    app.add_exception_handler(DomainError, domain_error_handler)
    app.add_exception_handler(HTTPException, http_exception_handler)
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)
