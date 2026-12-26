"""Enforce leveling XP consistency and make grant work recoverable.

Revision ID: d8b3f604a2c1
Revises: c4e8a1f2d907
Create Date: 2026-12-26 14:55:00
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "d8b3f604a2c1"
down_revision: str | None = "c4e8a1f2d907"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MAX_LEVEL = 10000


def _base_xp(settings: Any) -> int:
    if settings is None:
        settings = {}
    if not isinstance(settings, dict) or set(settings) - {"base_xp"}:
        raise RuntimeError("Cannot migrate leveling data with unsupported progression settings.")
    base_xp = settings.get("base_xp", 100)
    if isinstance(base_xp, bool) or not isinstance(base_xp, int) or base_xp <= 0:
        raise RuntimeError("Cannot migrate leveling data with invalid progression_settings.base_xp.")
    return base_xp


def _threshold(level: int, formula: str, base_xp: int, custom: dict[int, int]) -> int:
    if level in custom:
        return custom[level]
    return base_xp * level**2 if formula == "quadratic" else base_xp * level


def _validate_thresholds(
    max_level: int, formula: str, base_xp: int, custom: dict[int, int]
) -> None:
    if formula not in {"linear", "quadratic", "custom"}:
        raise RuntimeError(f"Cannot migrate unknown progression formula {formula!r}.")
    if any(level < 1 or level > max_level for level in custom):
        raise RuntimeError("Cannot migrate custom XP requirements outside max_level.")

    previous_level = 0
    previous_xp = 0
    for level, xp in sorted(custom.items()):
        if xp <= previous_xp:
            raise RuntimeError("Cannot migrate non-increasing custom XP requirements.")
        if level > previous_level + 1 and _threshold(
            level - 1, formula, base_xp, custom
        ) >= xp:
            raise RuntimeError("Cannot migrate custom thresholds that conflict with formula gaps.")
        if level > previous_level + 1 and previous_level:
            if _threshold(previous_level + 1, formula, base_xp, custom) <= previous_xp:
                raise RuntimeError(
                    "Cannot migrate custom thresholds that conflict with formula gaps."
                )
        previous_level = level
        previous_xp = xp
    if previous_level < max_level and _threshold(
        previous_level + 1, formula, base_xp, custom
    ) <= previous_xp:
        raise RuntimeError("Cannot migrate custom thresholds that conflict with formula gaps.")


def _level_for_xp(
    total_xp: int, max_level: int, formula: str, base_xp: int, custom: dict[int, int]
) -> int:
    low, high, answer = 1, max_level, 0
    while low <= high:
        level = (low + high) // 2
        if total_xp >= _threshold(level, formula, base_xp, custom):
            answer = level
            low = level + 1
        else:
            high = level - 1
    return answer


def _normalize_existing_progress(bind: sa.Connection) -> None:
    configs = sa.table(
        "leveling_configs",
        sa.column("guild_id", sa.BigInteger()),
        sa.column("max_level", sa.Integer()),
        sa.column("progression_formula", sa.String()),
        sa.column("progression_settings", sa.JSON()),
    )
    requirements = sa.table(
        "level_requirements",
        sa.column("guild_id", sa.BigInteger()),
        sa.column("level", sa.Integer()),
        sa.column("total_xp_required", sa.BigInteger()),
    )
    progress = sa.table(
        "member_level_progress",
        sa.column("guild_id", sa.BigInteger()),
        sa.column("member_id", sa.BigInteger()),
        sa.column("total_xp", sa.BigInteger()),
        sa.column("current_level", sa.Integer()),
        sa.column("message_xp", sa.BigInteger()),
        sa.column("voice_xp", sa.BigInteger()),
        sa.column("manual_xp", sa.BigInteger()),
    )

    config_by_guild = {
        row.guild_id: row
        for row in bind.execute(
            sa.select(
                configs.c.guild_id,
                configs.c.max_level,
                configs.c.progression_formula,
                configs.c.progression_settings,
            )
        ).mappings()
    }
    custom_by_guild: dict[int, dict[int, int]] = {}
    for row in bind.execute(
        sa.select(
            requirements.c.guild_id,
            requirements.c.level,
            requirements.c.total_xp_required,
        )
    ).mappings():
        custom_by_guild.setdefault(row.guild_id, {})[row.level] = row.total_xp_required

    for row in bind.execute(sa.select(progress)).mappings():
        source_sum = row.message_xp + row.voice_xp + row.manual_xp
        total_xp = max(row.total_xp, source_sum)
        manual_xp = total_xp - row.message_xp - row.voice_xp
        bind.execute(
            progress.update()
            .where(
                progress.c.guild_id == row.guild_id,
                progress.c.member_id == row.member_id,
            )
            .values(total_xp=total_xp, manual_xp=manual_xp)
        )

        config = config_by_guild.get(row.guild_id)
        max_level = config.max_level if config is not None else 100
        formula = config.progression_formula if config is not None else "quadratic"
        settings = config.progression_settings if config is not None else {}
        if not 1 <= max_level <= MAX_LEVEL:
            raise RuntimeError(
                f"Guild {row.guild_id} has max_level outside the supported 1..{MAX_LEVEL} range."
            )
        base_xp = _base_xp(settings)
        custom = custom_by_guild.get(row.guild_id, {})
        _validate_thresholds(max_level, formula, base_xp, custom)
        bind.execute(
            progress.update()
            .where(
                progress.c.guild_id == row.guild_id,
                progress.c.member_id == row.member_id,
            )
            .values(
                current_level=_level_for_xp(
                    total_xp, max_level, formula, base_xp, custom
                )
            )
        )

    for guild_id, config in config_by_guild.items():
        if not 1 <= config.max_level <= MAX_LEVEL:
            raise RuntimeError(
                f"Guild {guild_id} has max_level outside the supported 1..{MAX_LEVEL} range."
            )
        base_xp = _base_xp(config.progression_settings)
        _validate_thresholds(
            config.max_level,
            config.progression_formula,
            base_xp,
            custom_by_guild.get(guild_id, {}),
        )


def upgrade() -> None:
    bind = op.get_bind()
    _normalize_existing_progress(bind)

    with op.batch_alter_table("member_level_progress") as batch_op:
        batch_op.create_check_constraint(
            op.f("ck_member_level_progress_xp_sources_match_total"),
            "total_xp = message_xp + voice_xp + manual_xp",
        )

    with op.batch_alter_table("leveling_configs") as batch_op:
        batch_op.create_check_constraint(
            op.f("ck_leveling_configs_max_level_upper_bound"),
            f"max_level <= {MAX_LEVEL}",
        )

    with op.batch_alter_table("level_role_reward_grants") as batch_op:
        batch_op.drop_constraint(
            op.f("ck_level_role_reward_grants_reward_grant_status_valid"),
            type_="check",
        )
        batch_op.create_check_constraint(
            op.f("ck_level_role_reward_grants_reward_grant_status_valid"),
            "status IN ("
            "'pending', 'assigning', 'active', 'failed', "
            "'removal_pending', 'removing', 'removal_failed', 'expired', 'revoked'"
            ")",
        )
        batch_op.add_column(sa.Column("claim_token", sa.String(length=36), nullable=True))
        batch_op.add_column(sa.Column("removal_reason", sa.String(length=16), nullable=True))
        batch_op.add_column(
            sa.Column("removal_attempt_count", sa.Integer(), server_default="0", nullable=False)
        )
        batch_op.create_check_constraint(
            op.f("ck_level_role_reward_grants_removal_attempt_count_nonnegative"),
            "removal_attempt_count >= 0",
        )
        batch_op.create_check_constraint(
            op.f("ck_level_role_reward_grants_reward_grant_removal_reason_valid"),
            "("
            "status IN ('removal_pending', 'removing', 'removal_failed') "
            "AND removal_reason IN ('expired', 'revoked')"
            ") OR ("
            "status NOT IN ('removal_pending', 'removing', 'removal_failed') "
            "AND removal_reason IS NULL"
            ")",
        )
    op.execute(
        "UPDATE level_role_reward_grants "
        "SET status = 'pending', claim_token = NULL "
        "WHERE status = 'assigning'"
    )


def downgrade() -> None:
    with op.batch_alter_table("level_role_reward_grants") as batch_op:
        batch_op.execute(
            "UPDATE level_role_reward_grants "
            "SET status = 'revoked', revoked_at = COALESCE(revoked_at, CURRENT_TIMESTAMP), "
            "claim_token = NULL, removal_reason = NULL "
            "WHERE status IN ("
            "'pending', 'assigning', 'failed', 'removal_pending', 'removing', 'removal_failed'"
            ")"
        )
        batch_op.drop_constraint(
            op.f("ck_level_role_reward_grants_reward_grant_removal_reason_valid"),
            type_="check",
        )
        batch_op.drop_column("removal_reason")
        batch_op.drop_column("claim_token")
        batch_op.drop_constraint(
            op.f("ck_level_role_reward_grants_removal_attempt_count_nonnegative"),
            type_="check",
        )
        batch_op.drop_column("removal_attempt_count")
        batch_op.drop_constraint(
            op.f("ck_level_role_reward_grants_reward_grant_status_valid"),
            type_="check",
        )
        batch_op.create_check_constraint(
            op.f("ck_level_role_reward_grants_reward_grant_status_valid"),
            "status IN ('active', 'expired', 'revoked')",
        )

    with op.batch_alter_table("leveling_configs") as batch_op:
        batch_op.drop_constraint(
            op.f("ck_leveling_configs_max_level_upper_bound"),
            type_="check",
        )

    with op.batch_alter_table("member_level_progress") as batch_op:
        batch_op.drop_constraint(
            op.f("ck_member_level_progress_xp_sources_match_total"),
            type_="check",
        )
