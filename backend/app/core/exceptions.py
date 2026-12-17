"""Centralised application exceptions and FastAPI exception handlers."""

import logging
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.logging import get_request_id

logger = logging.getLogger("ztest.exceptions")


class ZTestException(Exception):
    """Base domain exception for Z-Test."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = status.HTTP_500_INTERNAL_SERVER_ERROR,
        error_code: str = "INTERNAL_ERROR",
        details: Any = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.error_code = error_code
        self.details = details


class NotFoundError(ZTestException):
    """Raised when a requested resource does not exist."""

    def __init__(self, message: str = "Resource not found", details: Any = None) -> None:
        super().__init__(
            message,
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="NOT_FOUND",
            details=details,
        )


class ValidationError(ZTestException):
    """Raised when domain or configuration validation fails."""

    def __init__(
        self,
        message: str = "Validation error",
        details: Any = None,
        error_code: str = "VALIDATION_ERROR",
    ) -> None:
        super().__init__(
            message,
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            error_code=error_code,
            details=details,
        )


class EvidenceQuotaExceededError(ValidationError):
    """Raised when artifact, execution, or global evidence storage quota is exceeded."""

    def __init__(self, message: str = "Evidence storage quota exceeded", details: Any = None) -> None:
        super().__init__(message, details=details, error_code="EVIDENCE_QUOTA_EXCEEDED")


class ConfigurationError(ZTestException):
    """Raised when required application configuration is invalid or missing."""

    def __init__(self, message: str = "Configuration error", details: Any = None) -> None:
        super().__init__(
            message,
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            error_code="CONFIGURATION_ERROR",
            details=details,
        )


class TargetNotAuthorisedError(ZTestException):
    """Raised when a target URL violates authorised target restrictions."""

    def __init__(self, message: str = "Target URL is not authorised", details: Any = None) -> None:
        super().__init__(
            message,
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="TARGET_NOT_AUTHORISED",
            details=details,
        )


class ExecutionBoundExceededError(ZTestException):
    """Raised when a bounded agent execution limit is exceeded."""

    def __init__(self, message: str = "Execution bound exceeded", details: Any = None) -> None:
        super().__init__(
            message,
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            error_code="EXECUTION_BOUND_EXCEEDED",
            details=details,
        )


class BrowserError(ZTestException):
    """Base exception for browser automation engine failures."""

    def __init__(
        self,
        message: str = "Browser automation error",
        *,
        status_code: int = status.HTTP_500_INTERNAL_SERVER_ERROR,
        error_code: str = "BROWSER_ERROR",
        details: Any = None,
    ) -> None:
        super().__init__(
            message,
            status_code=status_code,
            error_code=error_code,
            details=details,
        )


class BrowserUnavailableError(BrowserError):
    """Raised when the Playwright browser instance is not available or crashed."""

    def __init__(self, message: str = "Browser engine is unavailable", details: Any = None) -> None:
        super().__init__(
            message,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            error_code="BROWSER_UNAVAILABLE",
            details=details,
        )


class SessionNotFoundError(NotFoundError):
    """Raised when a requested browser session does not exist or has expired."""

    def __init__(self, session_id: str) -> None:
        super().__init__(
            f"Browser session '{session_id}' was not found.",
            details={"session_id": session_id},
        )
        self.error_code = "SESSION_NOT_FOUND"


class SessionAccessDeniedError(ZTestException):
    """Raised when a caller attempts to access a browser session it does not own."""

    def __init__(self, session_id: str) -> None:
        super().__init__(
            f"Caller is not authorised to access browser session '{session_id}'.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="SESSION_ACCESS_DENIED",
            details={"session_id": session_id},
        )


class SessionLimitExceededError(ZTestException):
    """Raised when maximum concurrent browser sessions limit is reached."""

    def __init__(self, max_sessions: int) -> None:
        super().__init__(
            f"Maximum concurrent browser sessions limit ({max_sessions}) reached.",
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            error_code="SESSION_LIMIT_EXCEEDED",
            details={"max_concurrent_sessions": max_sessions},
        )


class ActionTimeoutError(BrowserError):
    """Raised when a browser navigation or element action exceeds its configured timeout."""

    def __init__(self, message: str = "Browser action timed out", details: Any = None) -> None:
        super().__init__(
            message,
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            error_code="ACTION_TIMEOUT",
            details=details,
        )


class AmbiguousLocatorError(BrowserError):
    """Raised when a locator resolves to multiple matching DOM elements."""

    def __init__(self, message: str, details: Any = None) -> None:
        super().__init__(
            message,
            status_code=status.HTTP_409_CONFLICT,
            error_code="AMBIGUOUS_LOCATOR",
            details=details,
        )


class StaleElementReferenceError(BrowserError):
    """Raised when an observation element reference is stale after navigation or DOM change."""

    def __init__(self, ref_id: str, details: Any = None) -> None:
        super().__init__(
            f"Element reference '{ref_id}' is stale. Re-observe the page before retrying.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="STALE_ELEMENT_REFERENCE",
            details=details,
        )


class LLMError(ZTestException):
    """Base exception for centralised LLM provider errors."""

    def __init__(
        self,
        message: str = "LLM generation error",
        *,
        status_code: int = status.HTTP_502_BAD_GATEWAY,
        error_code: str = "LLM_ERROR",
        details: Any = None,
    ) -> None:
        super().__init__(
            message,
            status_code=status_code,
            error_code=error_code,
            details=details,
        )


class LLMConfigurationError(ConfigurationError):
    """Raised when required LLM credentials or model configuration are missing."""

    def __init__(self, message: str = "LLM configuration is invalid or incomplete", details: Any = None) -> None:
        super().__init__(message, details=details)
        self.error_code = "LLM_CONFIGURATION_ERROR"


class LLMRateLimitError(LLMError):
    """Raised when the LLM provider throttles requests."""

    def __init__(
        self,
        message: str = "LLM provider rate limit exceeded",
        *,
        retry_after_seconds: float | None = None,
        details: Any = None,
    ) -> None:
        super().__init__(
            message,
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            error_code="LLM_RATE_LIMIT",
            details=details,
        )
        self.retry_after_seconds = retry_after_seconds


class LLMTimeoutError(LLMError):
    """Raised when an LLM request exceeds its configured timeout."""

    def __init__(self, message: str = "LLM request timed out", details: Any = None) -> None:
        super().__init__(
            message,
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            error_code="LLM_TIMEOUT",
            details=details,
        )


class LLMStructuredOutputError(LLMError):
    """Raised when LLM output cannot be parsed into the strict required schema."""

    def __init__(
        self,
        message: str = "LLM returned invalid structured output",
        details: Any = None,
    ) -> None:
        super().__init__(
            message,
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            error_code="LLM_STRUCTURED_OUTPUT_ERROR",
            details=details,
        )


class PlanValidationError(ValidationError):
    """Raised when a test plan fails deterministic validation."""

    def __init__(self, message: str = "Test plan validation failed", details: Any = None) -> None:
        super().__init__(message, details=details)
        self.error_code = "PLAN_VALIDATION_ERROR"


class PlanApprovalError(ZTestException):
    """Raised when a test plan approval or immutable-version transition is invalid."""

    def __init__(self, message: str = "Test plan approval transition is invalid", details: Any = None) -> None:
        super().__init__(
            message,
            status_code=status.HTTP_409_CONFLICT,
            error_code="PLAN_APPROVAL_ERROR",
            details=details,
        )


class ExecutionAccessDeniedError(ZTestException):
    """Raised when a caller attempts to access an execution they do not own."""

    def __init__(self, execution_id: str) -> None:
        super().__init__(
            f"Caller is not authorised to access execution '{execution_id}'.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="EXECUTION_ACCESS_DENIED",
            details={"execution_id": execution_id},
        )


class ExecutionStateError(ZTestException):
    """Raised when an execution lifecycle transition or resume is invalid."""

    def __init__(self, message: str = "Invalid execution state transition", details: Any = None) -> None:
        super().__init__(
            message,
            status_code=status.HTTP_409_CONFLICT,
            error_code="EXECUTION_STATE_ERROR",
            details=details,
        )


class ExecutionLimitError(ZTestException):
    """Raised when maximum concurrent executions limit is reached."""

    def __init__(self, max_executions: int) -> None:
        super().__init__(
            f"Maximum concurrent executions limit ({max_executions}) reached.",
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            error_code="CONCURRENT_EXECUTION_LIMIT_EXCEEDED",
            details={"max_concurrent_executions": max_executions},
        )


def _error_response(
    *,
    status_code: int,
    error_code: str,
    message: str,
    request: Request,
    details: Any = None,
) -> JSONResponse:
    request_id = getattr(request.state, "request_id", None) or get_request_id()
    body: dict[str, Any] = {
        "error": {
            "code": error_code,
            "message": message,
        },
        "request_id": request_id,
    }
    if details is not None:
        body["error"]["details"] = details
    return JSONResponse(status_code=status_code, content=body)


async def ztest_exception_handler(request: Request, exc: ZTestException) -> JSONResponse:
    """Handle custom ZTestException instances."""
    logger.warning(
        "Handled domain exception",
        extra={"error_code": exc.error_code, "status_code": exc.status_code, "path": request.url.path},
    )
    return _error_response(
        status_code=exc.status_code,
        error_code=exc.error_code,
        message=exc.message,
        request=request,
        details=exc.details,
    )


async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    """Handle framework HTTP exceptions in the standard error envelope."""
    return _error_response(
        status_code=exc.status_code,
        error_code=f"HTTP_{exc.status_code}",
        message=str(exc.detail),
        request=request,
    )


async def validation_exception_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    """Handle FastAPI request validation errors."""
    return _error_response(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        error_code="REQUEST_VALIDATION_ERROR",
        message="Request validation failed",
        request=request,
        details=exc.errors(),
    )


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Catch-all handler ensuring internal traces are not leaked to clients."""
    logger.exception("Unhandled application error", extra={"path": request.url.path})
    return _error_response(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        error_code="INTERNAL_SERVER_ERROR",
        message="An unexpected internal error occurred.",
        request=request,
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Register all centralised exception handlers on the FastAPI app."""
    app.add_exception_handler(ZTestException, ztest_exception_handler)  # type: ignore[arg-type]
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)  # type: ignore[arg-type]
    app.add_exception_handler(RequestValidationError, validation_exception_handler)  # type: ignore[arg-type]
    app.add_exception_handler(Exception, unhandled_exception_handler)
