"""API process entrypoint.

Uses an app *factory* rather than a module-level `app = FastAPI()`. Importing
this module therefore has no side effects: tests build apps with explicit
settings, and nothing reads the environment at import time.

Run locally:  uv run uvicorn --factory app.main:create_app --reload
"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import execution_events, executions, experiments, health, models, providers
from app.core.auth.factory import build_auth_verifier
from app.core.config import Settings, get_settings
from app.core.errors import ErrorEnvelope, register_exception_handlers
from app.core.http_security import RequestBodyLimitMiddleware, SecurityHeadersMiddleware
from app.core.logging import configure_logging
from app.core.middleware import RequestContextMiddleware
from app.core.rate_limit import SlidingWindowLimiter
from app.infrastructure.crypto import build_credential_cipher
from app.infrastructure.crypto.factory import CredentialKeysNotConfiguredError
from app.infrastructure.events.notifier import ExecutionNotifier
from app.infrastructure.persistence.database import (
    create_engine,
    create_session_factory,
    listen_dsn,
)
from app.infrastructure.provider_adapters.registry import (
    build_adapter_registry,
    build_credential_validators,
)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # One engine (connection pool) per process. It is created here rather than at
    # import time, and disposed on shutdown so connections close cleanly.
    # Startup does not require the database to be up: the API starts and
    # /health/ready reports the outage. That matters during rolling deploys and
    # database restarts.
    settings: Settings = app.state.settings
    engine = create_engine(settings)
    app.state.db_engine = engine
    app.state.db_sessions = create_session_factory(engine)
    # One LISTEN connection for the whole process, shared by every SSE stream.
    notifier = ExecutionNotifier(
        listen_dsn(settings), connect_timeout_seconds=settings.db_connect_timeout_seconds
    )
    app.state.notifier = notifier
    notifier.start()
    try:
        yield
    finally:
        await notifier.stop()
        await engine.dispose()


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    # Interactive API docs are a convenience for development. They are off in
    # production so the attack surface isn't published.
    docs_enabled = not settings.is_production
    app = FastAPI(
        title="AI Engineering Workbench API",
        version="0.1.0",
        docs_url="/docs" if docs_enabled else None,
        redoc_url=None,
        openapi_url="/openapi.json" if docs_enabled else None,
        responses={422: {"model": ErrorEnvelope}, 500: {"model": ErrorEnvelope}},
        lifespan=lifespan,
    )
    app.state.settings = settings
    # Built here, before serving any traffic: a bad AUTH_MODE fails the deploy.
    app.state.auth_verifier = build_auth_verifier(settings)
    # Which providers this deployment can run; the API validates against it so a
    # run is never queued for a provider no worker could serve.
    app.state.adapters = build_adapter_registry(settings)
    # Provider keys (FR-02/03). Without master keys the API still starts (every
    # other feature works); saving a key returns 503 until they're configured.
    app.state.credential_validators = build_credential_validators(settings)
    try:
        app.state.credential_cipher = build_credential_cipher(settings)
    except CredentialKeysNotConfiguredError:
        logging.getLogger(__name__).warning("credential_storage_not_configured")
        app.state.credential_cipher = None
    app.state.provider_key_limiter = SlidingWindowLimiter(
        settings.provider_key_saves_per_minute, window_seconds=60
    )
    app.state.experiment_limiter = SlidingWindowLimiter(
        settings.experiment_starts_per_minute, window_seconds=60
    )

    register_exception_handlers(app)

    # Middleware order: the last one added is the outermost. RequestContext
    # wraps everything that can produce a response, so even a CORS preflight or
    # a 500 gets a request ID. SecurityHeaders sits outside it for the same
    # reason: the 500 that RequestContext writes needs the headers too.
    app.add_middleware(RequestBodyLimitMiddleware, max_bytes=settings.max_request_body_bytes)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_allowed_origins,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "Last-Event-ID"],
        expose_headers=["X-Request-ID", "Retry-After"],
    )
    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(SecurityHeadersMiddleware, hsts=settings.is_production)

    app.include_router(health.router)
    app.include_router(models.router)
    app.include_router(experiments.router)
    app.include_router(executions.router)
    app.include_router(execution_events.router)
    app.include_router(providers.router)
    return app
