"""Create persistent guild leveling configuration and progression tables.

Revision ID: b1a47d3e9c20
Revises: a3f9c6d2e810
Create Date: 2026-12-26 03:45:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b1a47d3e9c20"
down_revision: str | None = "a3f9c6d2e810"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "leveling_configs",
        sa.Column("guild_id", sa.BigInteger(), nullable=False),
        sa.Column("text_xp_enabled", sa.Boolean(), nullable=False),
        sa.Column("voice_xp_enabled", sa.Boolean(), nullable=False),
        sa.Column("min_xp_per_message", sa.Integer(), nullable=False),
        sa.Column("max_xp_per_message", sa.Integer(), nullable=False),
        sa.Column("message_cooldown_seconds", sa.Integer(), nullable=False),
        sa.Column("min_message_length", sa.Integer(), nullable=False),
        sa.Column("voice_xp_amount", sa.Integer(), nullable=False),
        sa.Column("voice_xp_interval_seconds", sa.Integer(), nullable=False),
        sa.Column("max_level", sa.Integer(), nullable=False),
        sa.Column("progression_formula", sa.String(length=24), nullable=False),
        sa.Column("progression_settings", sa.JSON(), nullable=False),
        sa.Column("level_up_announcements_enabled", sa.Boolean(), nullable=False),
        sa.Column("level_up_channel_id", sa.BigInteger(), nullable=True),
        sa.Column("level_up_message", sa.Text(), nullable=False),
        sa.Column("rank_card_settings", sa.JSON(), nullable=False),
        sa.Column("leaderboard_enabled", sa.Boolean(), nullable=False),
        sa.Column("leaderboard_page_size", sa.Integer(), nullable=False),
        sa.Column("leaderboard_settings", sa.JSON(), nullable=False),
        sa.Column("xp_multiplier", sa.Float(), nullable=False),
        sa.Column("remove_previous_rewards", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "min_xp_per_message >= 0",
            name=op.f("ck_leveling_configs_min_message_xp_nonnegative"),
        ),
        sa.CheckConstraint(
            "max_xp_per_message >= min_xp_per_message",
            name=op.f("ck_leveling_configs_message_xp_range_valid"),
        ),
        sa.CheckConstraint(
            "message_cooldown_seconds >= 0",
            name=op.f("ck_leveling_configs_message_cooldown_nonnegative"),
        ),
        sa.CheckConstraint(
            "voice_xp_amount >= 0",
            name=op.f("ck_leveling_configs_voice_xp_nonnegative"),
        ),
        sa.CheckConstraint(
            "voice_xp_interval_seconds > 0",
            name=op.f("ck_leveling_configs_voice_interval_positive"),
        ),
        sa.CheckConstraint(
            "min_message_length >= 0",
            name=op.f("ck_leveling_configs_message_length_nonnegative"),
        ),
        sa.CheckConstraint("max_level > 0", name=op.f("ck_leveling_configs_max_level_positive")),
        sa.CheckConstraint(
            "leaderboard_page_size BETWEEN 1 AND 100",
            name=op.f("ck_leveling_configs_leaderboard_page_size"),
        ),
        sa.CheckConstraint(
            "xp_multiplier > 0", name=op.f("ck_leveling_configs_xp_multiplier_positive")
        ),
        sa.ForeignKeyConstraint(
            ["guild_id"],
            ["guilds.guild_id"],
            name=op.f("fk_leveling_configs_guild_id_guilds"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("guild_id", name=op.f("pk_leveling_configs")),
    )

    op.create_table(
        "member_level_progress",
        sa.Column("guild_id", sa.BigInteger(), nullable=False),
        sa.Column("member_id", sa.BigInteger(), nullable=False),
        sa.Column("total_xp", sa.BigInteger(), nullable=False),
        sa.Column("current_level", sa.Integer(), nullable=False),
        sa.Column("message_xp", sa.BigInteger(), nullable=False),
        sa.Column("voice_xp", sa.BigInteger(), nullable=False),
        sa.Column("manual_xp", sa.BigInteger(), nullable=False),
        sa.Column("message_count", sa.BigInteger(), nullable=False),
        sa.Column("voice_seconds", sa.BigInteger(), nullable=False),
        sa.Column("last_message_xp_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_voice_xp_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "total_xp >= 0", name=op.f("ck_member_level_progress_total_xp_nonnegative")
        ),
        sa.CheckConstraint(
            "current_level >= 0", name=op.f("ck_member_level_progress_current_level_nonnegative")
        ),
        sa.CheckConstraint(
            "message_xp >= 0", name=op.f("ck_member_level_progress_message_xp_nonnegative")
        ),
        sa.CheckConstraint(
            "voice_xp >= 0", name=op.f("ck_member_level_progress_voice_xp_nonnegative")
        ),
        sa.CheckConstraint(
            "manual_xp >= 0", name=op.f("ck_member_level_progress_manual_xp_nonnegative")
        ),
        sa.CheckConstraint(
            "message_count >= 0", name=op.f("ck_member_level_progress_message_count_nonnegative")
        ),
        sa.CheckConstraint(
            "voice_seconds >= 0", name=op.f("ck_member_level_progress_voice_seconds_nonnegative")
        ),
        sa.ForeignKeyConstraint(
            ["guild_id"],
            ["guilds.guild_id"],
            name=op.f("fk_member_level_progress_guild_id_guilds"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("guild_id", "member_id", name=op.f("pk_member_level_progress")),
    )
    op.create_index(
        "ix_member_level_progress_guild_xp",
        "member_level_progress",
        ["guild_id", "total_xp"],
        unique=False,
    )
    op.create_index(
        "ix_member_level_progress_guild_level_xp",
        "member_level_progress",
        ["guild_id", "current_level", "total_xp"],
        unique=False,
    )

    op.create_table(
        "level_requirements",
        sa.Column("guild_id", sa.BigInteger(), nullable=False),
        sa.Column("level", sa.Integer(), nullable=False),
        sa.Column("total_xp_required", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("level > 0", name=op.f("ck_level_requirements_level_positive")),
        sa.CheckConstraint(
            "total_xp_required > 0",
            name=op.f("ck_level_requirements_xp_requirement_positive"),
        ),
        sa.ForeignKeyConstraint(
            ["guild_id"],
            ["guilds.guild_id"],
            name="fk_level_requirements_guild_id_guilds",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("guild_id", "level", name=op.f("pk_level_requirements")),
        sa.UniqueConstraint(
            "guild_id",
            "total_xp_required",
            name="uq_level_requirements_guild_xp",
        ),
    )

    op.create_table(
        "level_role_rewards",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("guild_id", sa.BigInteger(), nullable=False),
        sa.Column("level", sa.Integer(), nullable=False),
        sa.Column("role_id", sa.BigInteger(), nullable=False),
        sa.Column("duration_seconds", sa.Integer(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.CheckConstraint("level > 0", name=op.f("ck_level_role_rewards_level_positive")),
        sa.CheckConstraint(
            "duration_seconds IS NULL OR duration_seconds > 0",
            name=op.f("ck_level_role_rewards_reward_duration_positive"),
        ),
        sa.ForeignKeyConstraint(
            ["guild_id"],
            ["guilds.guild_id"],
            name=op.f("fk_level_role_rewards_guild_id_guilds"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_level_role_rewards")),
        sa.UniqueConstraint(
            "guild_id",
            "level",
            "role_id",
            name="uq_level_role_rewards_level_role",
        ),
        sa.UniqueConstraint(
            "guild_id",
            "id",
            name="uq_level_role_rewards_guild_id_id",
        ),
    )
    op.create_index(
        "ix_level_role_rewards_guild_level",
        "level_role_rewards",
        ["guild_id", "level"],
        unique=False,
    )

    op.create_table(
        "leveling_exclusions",
        sa.Column("guild_id", sa.BigInteger(), nullable=False),
        sa.Column("target_type", sa.String(length=16), nullable=False),
        sa.Column("target_id", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "target_type IN ('channel', 'category', 'role')",
            name=op.f("ck_leveling_exclusions_exclusion_type_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["guild_id"],
            ["guilds.guild_id"],
            name="fk_leveling_exclusions_guild_id_guilds",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "guild_id",
            "target_type",
            "target_id",
            name=op.f("pk_leveling_exclusions"),
        ),
    )

    op.create_table(
        "leveling_xp_multipliers",
        sa.Column("guild_id", sa.BigInteger(), nullable=False),
        sa.Column("target_type", sa.String(length=16), nullable=False),
        sa.Column("target_id", sa.BigInteger(), nullable=False),
        sa.Column("multiplier", sa.Float(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "target_type IN ('channel', 'role')",
            name=op.f("ck_leveling_xp_multipliers_multiplier_type_valid"),
        ),
        sa.CheckConstraint(
            "multiplier > 0",
            name=op.f("ck_leveling_xp_multipliers_multiplier_positive"),
        ),
        sa.ForeignKeyConstraint(
            ["guild_id"],
            ["guilds.guild_id"],
            name="fk_leveling_xp_multipliers_guild_id_guilds",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "guild_id",
            "target_type",
            "target_id",
            name=op.f("pk_leveling_xp_multipliers"),
        ),
    )

    op.create_table(
        "level_role_reward_grants",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("guild_id", sa.BigInteger(), nullable=False),
        sa.Column("member_id", sa.BigInteger(), nullable=False),
        sa.Column("reward_id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("granted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('active', 'expired', 'revoked')",
            name=op.f("ck_level_role_reward_grants_reward_grant_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["guild_id", "member_id"],
            ["member_level_progress.guild_id", "member_level_progress.member_id"],
            name="fk_level_reward_grants_member",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["guild_id", "reward_id"],
            ["level_role_rewards.guild_id", "level_role_rewards.id"],
            name="fk_level_reward_grants_reward",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_level_role_reward_grants")),
        sa.UniqueConstraint(
            "guild_id",
            "member_id",
            "reward_id",
            name="uq_level_reward_grants_member_reward",
        ),
    )
    op.create_index(
        "ix_level_reward_grants_guild_status_expiry",
        "level_role_reward_grants",
        ["guild_id", "status", "expires_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_level_reward_grants_guild_status_expiry",
        table_name="level_role_reward_grants",
    )
    op.drop_table("level_role_reward_grants")
    op.drop_table("leveling_xp_multipliers")
    op.drop_table("leveling_exclusions")
    op.drop_index("ix_level_role_rewards_guild_level", table_name="level_role_rewards")
    op.drop_table("level_role_rewards")
    op.drop_table("level_requirements")
    op.drop_index(
        "ix_member_level_progress_guild_level_xp",
        table_name="member_level_progress",
    )
    op.drop_index("ix_member_level_progress_guild_xp", table_name="member_level_progress")
    op.drop_table("member_level_progress")
    op.drop_table("leveling_configs")
