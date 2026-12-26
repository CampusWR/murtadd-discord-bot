"""Integration tests for async SQLite WAL mode, guild tenancy, cascades, and Alembic."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import text

from core.config import BASE_DIR
from core.constants import AuditSource, LogCategory
from database.repositories.audit_repo import AuditRepository
from database.repositories.guild_repo import GuildRepository
from database.session import DatabaseManager


async def test_sqlite_pragmas_enabled(db_manager: DatabaseManager) -> None:
    async with db_manager.engine.connect() as conn:
        fk = (await conn.execute(text("PRAGMA foreign_keys"))).scalar_one()
        journal = (await conn.execute(text("PRAGMA journal_mode"))).scalar_one()
        assert fk == 1
        assert str(journal).lower() == "wal"


async def test_guild_privacy_defaults_and_tenancy_isolation(db_manager: DatabaseManager) -> None:
    async with db_manager.session_factory() as session:
        guilds = GuildRepository(session)
        audits = AuditRepository(session)

        await guilds.get_or_create_guild(1001, name="Tunis Al-Murtadd", default_locale="ar")
        await guilds.get_or_create_guild(2002, name="Other Server", default_locale="en")

        cfg = await guilds.get_config(1001)
        assert cfg is not None
        assert cfg.default_locale == "ar"
        assert cfg.log_message_content is False
        assert cfg.ticket_transcripts_enabled is False
        assert cfg.ai_enabled is False
        assert cfg.ai_data_consent is False

        await guilds.set_log_route(1001, LogCategory.MODERATION, 555001)
        await guilds.set_log_route(2002, LogCategory.MODERATION, 999002)

        await audits.record(1001, "config.updated", actor_id=42, source=AuditSource.DASHBOARD)
        await audits.record(2002, "config.updated", actor_id=99, source=AuditSource.BOT)
        await session.commit()

    async with db_manager.session_factory() as session:
        guilds = GuildRepository(session)
        audits = AuditRepository(session)

        routes_1001 = await guilds.list_log_routes(1001)
        assert len(routes_1001) == 1
        assert routes_1001[0].channel_id == 555001

        logs_1001 = await audits.list_recent(1001)
        assert len(logs_1001) == 1
        assert logs_1001[0].actor_id == 42

        # Cascade delete removes scoped routes and audit entries for guild 1001 only
        assert await guilds.delete_guild(1001) is True
        await session.commit()

        assert await guilds.list_log_routes(1001) == []
        assert await audits.list_recent(1001) == []
        assert len(await guilds.list_log_routes(2002)) == 1
        assert len(await audits.list_recent(2002)) == 1


def test_alembic_upgrade_downgrade_round_trip(tmp_path: Path) -> None:
    db_path = tmp_path / "alembic_roundtrip.db"
    env = os.environ.copy()
    env["DATABASE_URL"] = f"sqlite+aiosqlite:///{db_path}"
    alembic_bin = shutil.which("alembic")
    if alembic_bin is None:
        windows_script = Path(sys.executable).parent / "Scripts" / "alembic.exe"
        if windows_script.is_file():
            alembic_bin = str(windows_script)
    if alembic_bin is None:
        pytest.fail("Alembic executable was not found on PATH or in the Python Scripts directory.")

    for args in (["upgrade", "head"], ["downgrade", "base"], ["upgrade", "head"]):
        proc = subprocess.run(  # noqa: S603
            [str(alembic_bin), *args],
            cwd=str(BASE_DIR),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"alembic {' '.join(args)} failed:\n{proc.stderr}"
