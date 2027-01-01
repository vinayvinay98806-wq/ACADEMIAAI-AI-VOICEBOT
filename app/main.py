"""FastAPI application entry point for Team SDE 7 (W5)."""

from contextlib import asynccontextmanager
from typing import AsyncGenerator, Optional
from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.config import Settings, get_settings
from app.core.exceptions import AppException, RateLimitExceededError
from app.core.logging import logger, setup_logging
from app.core.middleware import RequestCorrelationMiddleware
from app.models.errors import ErrorDetail, ErrorEnvelope
from app.routers import health, sessions


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Application lifespan context manager for startup validation and shutdown events."""
    settings = getattr(getattr(app, "state", None), "settings", None) or get_settings()

    # Configure structured logger according to settings
    setup_logging(level=settings.log_level, format_type=settings.log_format)

    # Startup configuration validation
    logger.info(
        f"Validating startup configuration for {settings.app_name} [Team: {settings.team}] "
        f"[Workstream: {settings.workstream}] [Mode: {'MOCK' if settings.mock_mode else 'PROD'}]"
    )
    settings.validate_startup_configuration()
    logger.info("Startup configuration validated successfully.")

    yield

    logger.info(f"Shutting down {settings.app_name}")


def create_app(settings: Optional[Settings] = None) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    app_settings = settings or get_settings()

    app = FastAPI(
        title=app_settings.app_name,
        description=(
            "Academiaai AI Voicebot Backend - Team SDE 7\n"
            "Workstream W5: Backend, Sessions and Observability "
            "(Week 4: Concurrency Hardening, Log Hygiene, OpenAPI Examples & Runbook)"
        ),
        version=app_settings.version,
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
    )

    app.state.settings = app_settings
    if settings is not None:
        app.dependency_overrides[get_settings] = lambda: app_settings

    # 1. Register Request, Correlation ID, Payload Limit, Rate Limiting, and Auth Middleware
    app.add_middleware(RequestCorrelationMiddleware, settings=app_settings)

    # 2. Register Global Exception Handlers for Typed Error Envelope

    @app.exception_handler(AppException)
    async def app_exception_handler(request: Request, exc: AppException) -> JSONResponse:
        """Handle custom application domain exceptions."""
        request_id = getattr(request.state, "request_id", None)
        envelope = ErrorEnvelope(
            success=False,
            error=ErrorDetail(
                code=exc.code,
                message=exc.message,
                request_id=request_id,
                details=exc.details,
            ),
        )
        headers = {}
        if isinstance(exc, RateLimitExceededError):
            headers["Retry-After"] = str(exc.retry_after)

        return JSONResponse(
            status_code=exc.status_code,
            content=envelope.model_dump(mode="json"),
            headers=headers if headers else None,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        """Handle Pydantic request validation errors (HTTP 422)."""
        request_id = getattr(request.state, "request_id", None)
        # Format field error details safely
        error_details = []
        for err in exc.errors():
            loc = " -> ".join(str(item) for item in err.get("loc", []))
            error_details.append({
                "field": loc,
                "issue": err.get("msg", "Invalid value"),
                "type": err.get("type", "value_error"),
            })

        envelope = ErrorEnvelope(
            success=False,
            error=ErrorDetail(
                code="VALIDATION_ERROR",
                message="Request payload validation failed.",
                request_id=request_id,
                details=error_details,
            ),
        )
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content=envelope.model_dump(mode="json"),
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        """Handle standard HTTPExceptions including Starlette 404s."""
        request_id = getattr(request.state, "request_id", None)
        code_map = {
            400: "BAD_REQUEST",
            401: "UNAUTHORIZED",
            403: "FORBIDDEN",
            404: "NOT_FOUND",
            405: "METHOD_NOT_ALLOWED",
            409: "CONFLICT",
            413: "PAYLOAD_TOO_LARGE",
            429: "RATE_LIMIT_EXCEEDED",
            500: "INTERNAL_ERROR",
            502: "GATEWAY_ERROR",
            503: "SERVICE_UNAVAILABLE",
            504: "GATEWAY_TIMEOUT",
        }
        code = code_map.get(exc.status_code, f"HTTP_{exc.status_code}")
        envelope = ErrorEnvelope(
            success=False,
            error=ErrorDetail(
                code=code,
                message=str(exc.detail),
                request_id=request_id,
                details=None,
            ),
        )
        return JSONResponse(
            status_code=exc.status_code,
            content=envelope.model_dump(mode="json"),
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        """Catch-all handler for unhandled exceptions to prevent leaking stack traces."""
        request_id = getattr(request.state, "request_id", None)
        logger.error(
            "Unhandled exception on %s %s [error_type=%s]",
            request.method,
            request.url.path,
            exc.__class__.__name__,
        )

        envelope = ErrorEnvelope(
            success=False,
            error=ErrorDetail(
                code="INTERNAL_SERVER_ERROR",
                message="An internal server error occurred. Please contact support with the request ID.",
                request_id=request_id,
                details=None,
            ),
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=envelope.model_dump(mode="json"),
        )

    # 3. Mount Routers
    # Health checks available at root and versioned prefix
    app.include_router(health.router)
    app.include_router(health.router, prefix=app_settings.api_v1_prefix)

    # Session routes under versioned prefix /api/v1/sessions and unversioned /sessions
    app.include_router(sessions.router, prefix=app_settings.api_v1_prefix)
    app.include_router(sessions.router)

    return app


app = create_app()

if __name__ == "__main__":
    import uvicorn

    settings = get_settings()
    uvicorn.run(
        "app.main:app",
        host=settings.host,
        port=settings.port,
        reload=False,
    )