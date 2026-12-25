"""Shared pytest fixtures for MURTADD."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from core.config import Settings, reset_settings_cache
from dashboard.backend.main import create_app
from database.models import Base
from database.session import DatabaseManager


@pytest.fixture
def test_settings(tmp_path: Path) -> Settings:
    reset_settings_cache()
    db_file = tmp_path / "test_murtadd.db"
    return Settings(
        app_env="test",
        database_url=f"sqlite+aiosqlite:///{db_file}",
        discord_bot_token="",
        frontend_origin="http://localhost:5173",
        cookie_secure=False,
        secret_key="test-secret-key-long-enough-for-all-checks",
    )


@pytest.fixture
async def db_manager(test_settings: Settings) -> AsyncIterator[DatabaseManager]:
    manager = DatabaseManager(database_url=test_settings.database_url)
    async with manager.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield manager
    finally:
        await manager.dispose()


@pytest.fixture
async def api_client(
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> AsyncIterator[AsyncClient]:
    app = create_app(settings=test_settings, db_manager=db_manager)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
