"""Guild-scoped leveling configuration, progression, requirements, and role rewards."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from database.base import Base, TimestampMixin, utc_now


class LevelingConfig(Base, TimestampMixin):
    """Persistent per-guild settings for text/voice XP and presentation."""

    __tablename__ = "leveling_configs"
    __table_args__ = (
        CheckConstraint("min_xp_per_message >= 0", name="min_message_xp_nonnegative"),
        CheckConstraint("max_xp_per_message >= min_xp_per_message", name="message_xp_range_valid"),
        CheckConstraint("message_cooldown_seconds >= 0", name="message_cooldown_nonnegative"),
        CheckConstraint("voice_xp_amount >= 0", name="voice_xp_nonnegative"),
        CheckConstraint("voice_xp_interval_seconds > 0", name="voice_interval_positive"),
        CheckConstraint("min_message_length >= 0", name="message_length_nonnegative"),
        CheckConstraint("max_level > 0", name="max_level_positive"),
        CheckConstraint("max_level <= 10000", name="max_level_upper_bound"),
        CheckConstraint("leaderboard_page_size BETWEEN 1 AND 100", name="leaderboard_page_size"),
        CheckConstraint("xp_multiplier > 0", name="xp_multiplier_positive"),
    )

    guild_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("guilds.guild_id", ondelete="CASCADE"),
        primary_key=True,
        autoincrement=False,
    )
    text_xp_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    voice_xp_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    min_xp_per_message: Mapped[int] = mapped_column(Integer, nullable=False, default=15)
    max_xp_per_message: Mapped[int] = mapped_column(Integer, nullable=False, default=25)
    message_cooldown_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    min_message_length: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    voice_xp_amount: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    voice_xp_interval_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    max_level: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    progression_formula: Mapped[str] = mapped_column(
        String(24), nullable=False, default="quadratic"
    )
    progression_settings: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    level_up_announcements_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    level_up_channel_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    level_up_message: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="Congratulations {user}, you reached level {level}!",
    )
    rank_card_settings: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    leaderboard_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    leaderboard_page_size: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    leaderboard_settings: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    xp_multiplier: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    remove_previous_rewards: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class MemberLevelProgress(Base, TimestampMixin):
    """Current XP, level, source statistics, and cooldown timestamps for a member."""

    __tablename__ = "member_level_progress"
    __table_args__ = (
        Index("ix_member_level_progress_guild_xp", "guild_id", "total_xp"),
        Index("ix_member_level_progress_guild_level_xp", "guild_id", "current_level", "total_xp"),
        CheckConstraint("total_xp >= 0", name="total_xp_nonnegative"),
        CheckConstraint("current_level >= 0", name="current_level_nonnegative"),
        CheckConstraint("message_xp >= 0", name="message_xp_nonnegative"),
        CheckConstraint("voice_xp >= 0", name="voice_xp_nonnegative"),
        CheckConstraint("manual_xp >= 0", name="manual_xp_nonnegative"),
        CheckConstraint("message_count >= 0", name="message_count_nonnegative"),
        CheckConstraint("voice_seconds >= 0", name="voice_seconds_nonnegative"),
        CheckConstraint(
            "total_xp = message_xp + voice_xp + manual_xp",
            name="xp_sources_match_total",
        ),
    )

    guild_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("guilds.guild_id", ondelete="CASCADE"),
        primary_key=True,
        autoincrement=False,
    )
    member_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    total_xp: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    current_level: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    message_xp: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    voice_xp: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    manual_xp: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    message_count: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    voice_seconds: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    last_message_xp_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_voice_xp_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LevelRequirement(Base):
    """Custom cumulative XP threshold for reaching a specific level."""

    __tablename__ = "level_requirements"
    __table_args__ = (
        ForeignKeyConstraint(
            ["guild_id"],
            ["guilds.guild_id"],
            name="fk_level_requirements_guild_id_guilds",
            ondelete="CASCADE",
        ),
        CheckConstraint("level > 0", name="level_positive"),
        CheckConstraint("total_xp_required > 0", name="xp_requirement_positive"),
        UniqueConstraint("guild_id", "total_xp_required", name="uq_level_requirements_guild_xp"),
    )

    guild_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    level: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    total_xp_required: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )


class LevelRoleReward(Base, TimestampMixin):
    """A role awarded at a level, optionally expiring after a duration."""

    __tablename__ = "level_role_rewards"
    __table_args__ = (
        UniqueConstraint("guild_id", "level", "role_id", name="uq_level_role_rewards_level_role"),
        UniqueConstraint("guild_id", "id", name="uq_level_role_rewards_guild_id_id"),
        Index("ix_level_role_rewards_guild_level", "guild_id", "level"),
        CheckConstraint("level > 0", name="level_positive"),
        CheckConstraint(
            "duration_seconds IS NULL OR duration_seconds > 0",
            name="reward_duration_positive",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    guild_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("guilds.guild_id", ondelete="CASCADE"),
        nullable=False,
    )
    level: Mapped[int] = mapped_column(Integer, nullable=False)
    role_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    duration_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class LevelRoleRewardGrant(Base, TimestampMixin):
    """Idempotency record for one member's grant of a configured level reward."""

    __tablename__ = "level_role_reward_grants"
    __table_args__ = (
        ForeignKeyConstraint(
            ["guild_id", "member_id"],
            ["member_level_progress.guild_id", "member_level_progress.member_id"],
            name="fk_level_reward_grants_member",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["guild_id"],
            ["guilds.guild_id"],
            name="fk_level_reward_grants_guild",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["guild_id", "reward_id"],
            ["level_role_rewards.guild_id", "level_role_rewards.id"],
            name="fk_level_reward_grants_reward",
            ondelete="NO ACTION",
            deferrable=True,
            initially="DEFERRED",
        ),
        UniqueConstraint(
            "guild_id", "member_id", "reward_id", name="uq_level_reward_grants_member_reward"
        ),
        Index("ix_level_reward_grants_guild_status_expiry", "guild_id", "status", "expires_at"),
        CheckConstraint(
            "status IN ("
            "'pending', 'assigning', 'active', 'failed', "
            "'removal_pending', 'removing', 'removal_failed', 'expired', 'revoked'"
            ")",
            name="reward_grant_status_valid",
        ),
        CheckConstraint("attempt_count >= 0", name="attempt_count_nonnegative"),
        CheckConstraint(
            "removal_attempt_count >= 0",
            name="removal_attempt_count_nonnegative",
        ),
        CheckConstraint(
            "("
            "status IN ('removal_pending', 'removing', 'removal_failed') "
            "AND removal_reason IN ('expired', 'revoked')"
            ") OR ("
            "status NOT IN ('removal_pending', 'removing', 'removal_failed') "
            "AND removal_reason IS NULL"
            ")",
            name="reward_grant_removal_reason_valid",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    guild_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    member_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    reward_id: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    attempt_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    removal_attempt_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    claim_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    removal_reason: Mapped[str | None] = mapped_column(String(16), nullable=True)
    granted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LevelingExclusion(Base):
    """Channel, category, or role excluded from XP in one guild."""

    __tablename__ = "leveling_exclusions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["guild_id"],
            ["guilds.guild_id"],
            name="fk_leveling_exclusions_guild_id_guilds",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "target_type IN ('channel', 'category', 'role')", name="exclusion_type_valid"
        ),
    )

    guild_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    target_type: Mapped[str] = mapped_column(String(16), primary_key=True)
    target_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class LevelingXPMultiplier(Base):
    """Per-role or per-channel XP multiplier, scoped to one guild."""

    __tablename__ = "leveling_xp_multipliers"
    __table_args__ = (
        ForeignKeyConstraint(
            ["guild_id"],
            ["guilds.guild_id"],
            name="fk_leveling_xp_multipliers_guild_id_guilds",
            ondelete="CASCADE",
        ),
        CheckConstraint("target_type IN ('channel', 'role')", name="multiplier_type_valid"),
        CheckConstraint("multiplier > 0", name="multiplier_positive"),
    )

    guild_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    target_type: Mapped[str] = mapped_column(String(16), primary_key=True)
    target_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    multiplier: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )
