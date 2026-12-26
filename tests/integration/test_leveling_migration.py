"""Isolated Alembic upgrade/downgrade coverage for leveling tables."""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from core.config import BASE_DIR


def test_leveling_migration_upgrade_and_downgrade(tmp_path: Path) -> None:
    db_path = tmp_path / "leveling_migration.db"
    env = os.environ.copy()
    env["APP_ENV"] = "test"
    env["DATABASE_URL"] = f"sqlite+aiosqlite:///{db_path}"
    alembic_bin = shutil.which("alembic")
    if alembic_bin is None:
        windows_script = Path(sys.executable).parent / "Scripts" / "alembic.exe"
        if windows_script.is_file():
            alembic_bin = str(windows_script)
    if alembic_bin is None:
        pytest.fail("Alembic executable was not found on PATH or in the Python Scripts directory.")

    def run_migration(*args: str) -> None:
        proc = subprocess.run(  # noqa: S603
            [str(alembic_bin), *args],
            cwd=str(BASE_DIR),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"alembic {' '.join(args)} failed:\n{proc.stderr}"

    run_migration("upgrade", "c4e8a1f2d907")
    with sqlite3.connect(db_path) as connection:
        head = connection.execute("SELECT version_num FROM alembic_version").fetchone()
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
    assert head == ("c4e8a1f2d907",)
    assert {
        "leveling_configs",
        "member_level_progress",
        "level_requirements",
        "level_role_rewards",
        "level_role_reward_grants",
        "leveling_exclusions",
        "leveling_xp_multipliers",
    }.issubset(tables)
    assert {"moderation_cases", "audit_logs", "scheduled_jobs"}.issubset(tables)

    with sqlite3.connect(db_path) as connection:
        for member_id, total, message, voice, manual in (
            (1001, 100, 80, 30, 10),
            (1002, 250, 100, 50, 20),
        ):
            connection.execute(
                "INSERT INTO member_level_progress "
                "(guild_id, member_id, total_xp, current_level, message_xp, voice_xp, "
                "manual_xp, message_count, voice_seconds, created_at, updated_at) "
                "VALUES (?, ?, ?, 99, ?, ?, ?, 0, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)",
                (7001, member_id, total, message, voice, manual),
            )
        for member_id, status in enumerate(
            ("pending", "assigning", "active", "failed", "expired", "revoked"),
            start=1,
        ):
            connection.execute(
                "INSERT INTO level_role_reward_grants "
                "(guild_id, member_id, reward_id, status, granted_at, created_at, "
                "updated_at, attempt_count) "
                "VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, "
                "CURRENT_TIMESTAMP, 1)",
                (7001, member_id, 9001, status),
            )

    run_migration("upgrade", "head")
    with sqlite3.connect(db_path) as connection:
        head = connection.execute("SELECT version_num FROM alembic_version").fetchone()
        grant_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(level_role_reward_grants)")
        }
        progress_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(member_level_progress)")
        }
        reward_fk = [
            row
            for row in connection.execute("PRAGMA foreign_key_list(level_role_reward_grants)")
            if row[2] == "level_role_rewards"
        ]
        guild_fk = [
            row
            for row in connection.execute("PRAGMA foreign_key_list(level_role_reward_grants)")
            if row[2] == "guilds"
        ]
        grant_statuses = dict(
            connection.execute("SELECT member_id, status FROM level_role_reward_grants").fetchall()
        )
        progress_rows = {
            row[0]: row[1:]
            for row in connection.execute(
                "SELECT member_id, total_xp, current_level, message_xp, voice_xp, manual_xp "
                "FROM member_level_progress"
            )
        }
    assert head == ("d8b3f604a2c1",)
    assert {
        "attempt_count",
        "removal_attempt_count",
        "claim_token",
        "removal_reason",
    }.issubset(grant_columns)
    assert "total_xp" in progress_columns
    assert reward_fk and reward_fk[0][6] == "NO ACTION"
    assert guild_fk and guild_fk[0][6] == "CASCADE"
    assert grant_statuses == {
        1: "pending",
        2: "pending",
        3: "active",
        4: "failed",
        5: "expired",
        6: "revoked",
    }
    assert progress_rows == {
        1001: (120, 1, 80, 30, 10),
        1002: (250, 1, 100, 50, 100),
    }

    with sqlite3.connect(db_path) as connection:
        connection.execute(
            "UPDATE level_role_reward_grants SET status='removal_pending', "
            "removal_reason='expired' WHERE member_id=1"
        )
        connection.execute(
            "UPDATE level_role_reward_grants SET status='removing', "
            "removal_reason='revoked' WHERE member_id=2"
        )
        connection.execute(
            "UPDATE level_role_reward_grants SET status='removal_failed', "
            "removal_reason='expired' WHERE member_id=5"
        )

    run_migration("downgrade", "c4e8a1f2d907")
    with sqlite3.connect(db_path) as connection:
        grant_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(level_role_reward_grants)")
        }
        grant_statuses = dict(
            connection.execute("SELECT member_id, status FROM level_role_reward_grants").fetchall()
        )
    assert {"claim_token", "removal_reason", "removal_attempt_count"}.isdisjoint(grant_columns)
    assert grant_statuses == {
        1: "revoked",
        2: "revoked",
        3: "active",
        4: "revoked",
        5: "revoked",
        6: "revoked",
    }

    run_migration("downgrade", "b1a47d3e9c20")
    with sqlite3.connect(db_path) as connection:
        old_grant_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(level_role_reward_grants)")
        }
        old_reward_fk = [
            row
            for row in connection.execute("PRAGMA foreign_key_list(level_role_reward_grants)")
            if row[2] == "level_role_rewards"
        ]
    assert "attempt_count" not in old_grant_columns
    assert old_reward_fk and old_reward_fk[0][6] == "RESTRICT"

    run_migration("upgrade", "head")
    run_migration("downgrade", "a3f9c6d2e810")
    with sqlite3.connect(db_path) as connection:
        head = connection.execute("SELECT version_num FROM alembic_version").fetchone()
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
    assert head == ("a3f9c6d2e810",)
    assert (
        not {
            "leveling_configs",
            "member_level_progress",
            "level_requirements",
            "level_role_rewards",
            "level_role_reward_grants",
            "leveling_exclusions",
            "leveling_xp_multipliers",
        }
        & tables
    )
    assert {"moderation_cases", "audit_logs", "scheduled_jobs"}.issubset(tables)

    run_migration("upgrade", "head")
