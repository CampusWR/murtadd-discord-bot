"""FastAPI application factory with security headers, CORS, and graceful lifecycle."""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.base import RequestResponseEndpoint

from core.config import Settings, get_settings
from core.constants import PROJECT_NAME, PROJECT_VERSION
from core.logging import configure_logging
from dashboard.backend.routers import health
from database.session import DatabaseManager, init_db_manager

logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    db_manager: DatabaseManager | None = None,
) -> FastAPI:
    """Build and configure the MURTADD FastAPI application."""
    cfg = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging(
            level=cfg.log_level,
            log_format=cfg.log_format,
            extra_secrets=(
                cfg.discord_bot_token.get_secret_value(),
                cfg.discord_client_secret.get_secret_value(),
                cfg.secret_key.get_secret_value(),
                cfg.ai_api_key.get_secret_value(),
            ),
        )
        manager = db_manager or init_db_manager(cfg.database_url)
        app.state.settings = cfg
        app.state.db_manager = manager
        logger.info(
            "MURTADD API starting (env=%s, db=%s)",
            cfg.app_env,
            cfg.safe_summary()["database_dialect"],
        )
        try:
            yield
        finally:
            if db_manager is None:
                await manager.dispose()
            logger.info("MURTADD API shutdown complete.")

    app = FastAPI(
        title=f"{PROJECT_NAME} API",
        version=PROJECT_VERSION,
        description="Backend API for the Tunis Al-Murtadd community management dashboard.",
        lifespan=lifespan,
        docs_url=None if cfg.is_production else "/api/docs",
        redoc_url=None,
        openapi_url=None if cfg.is_production else "/api/openapi.json",
    )

    app.state.settings = cfg
    if db_manager is not None:
        app.state.db_manager = db_manager

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[cfg.frontend_origin],
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "X-CSRF-Token", "X-Request-ID"],
    )

    @app.middleware("http")
    async def security_and_request_id_middleware(
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
        request.state.request_id = request_id
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "img-src 'self' https://cdn.discordapp.com data:; "
            "style-src 'self' 'unsafe-inline'; "
            "script-src 'self'; "
            "frame-ancestors 'none'"
        )
        if cfg.is_production:
            response.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains"
        return response

    app.include_router(health.router, prefix="/api/v1")
    return app


def get_app() -> FastAPI:
    """ASGI factory entrypoint for uvicorn (`uvicorn dashboard.backend.main:get_app --factory`)."""
    return create_app()
