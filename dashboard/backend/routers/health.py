"""Health, readiness, and non-sensitive metadata endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Request, Response, status

from core.config import get_settings
from core.constants import COMMUNITY_NAME, PROJECT_NAME, PROJECT_VERSION, SUPPORTED_LOCALES
from database.session import get_db_manager

router = APIRouter(tags=["health"])


@router.get("/health")
async def liveness() -> dict[str, str]:
    """Lightweight liveness probe (does not hit external dependencies)."""
    return {"status": "ok", "service": PROJECT_NAME, "version": PROJECT_VERSION}


@router.get("/ready")
async def readiness(request: Request, response: Response) -> dict[str, object]:
    """Readiness probe verifying database connectivity."""
    db_manager = getattr(request.app.state, "db_manager", None) or get_db_manager()
    db_ok = await db_manager.ping()
    bot = getattr(request.app.state, "bot", None)
    bot_ready = bool(bot.is_ready()) if bot is not None else None

    if not db_ok:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return {
        "status": "ready" if db_ok else "degraded",
        "database": "healthy" if db_ok else "unavailable",
        "bot_ready": bot_ready,
    }


@router.get("/meta")
async def meta() -> dict[str, object]:
    """Public non-sensitive metadata (NEVER exposes secrets or bot token)."""
    settings = get_settings()
    return {
        "project": PROJECT_NAME,
        "community": COMMUNITY_NAME,
        "version": PROJECT_VERSION,
        "locales": list(SUPPORTED_LOCALES),
        "economy_enabled": False,
        "runtime": settings.safe_summary(),
    }
