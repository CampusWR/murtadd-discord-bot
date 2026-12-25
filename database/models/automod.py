"""Automod configuration and violation tracking ORM models."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from database.base import Base, GuildScopedMixin, TimestampMixin, utc_now


class AutomodConfig(Base, TimestampMixin):
    """Comprehensive per-guild automod rules, exemptions, and escalation chain."""

    __tablename__ = "automod_configs"

    guild_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("guilds.guild_id", ondelete="CASCADE"),
        primary_key=True,
        autoincrement=False,
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # Anti-spam
    anti_spam_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    spam_max_messages: Mapped[int] = mapped_column(Integer, nullable=False, default=6)
    spam_window_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=5)

    # Duplicate messages
    anti_duplicate_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    duplicate_max_repeats: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    duplicate_window_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=20)

    # Mention spam
    mention_spam_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    max_mentions: Mapped[int] = mapped_column(Integer, nullable=False, default=5)

    # Invite & link filters
    block_invites: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    block_links: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    allowed_domains: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    blocked_domains: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)

    # Forbidden words (case-insensitive, supports Arabic/French/English)
    forbidden_words_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    forbidden_words: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)

    # Suspicious accounts
    suspicious_account_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    min_account_age_days: Mapped[int] = mapped_column(Integer, nullable=False, default=3)

    # Raid detection
    raid_detection_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    raid_join_threshold: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    raid_window_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=15)

    # Escalation steps: e.g. ["warn", "timeout:300", "timeout:3600", "kick"]
    escalation_actions: Mapped[list[str]] = mapped_column(
        JSON,
        nullable=False,
        default=lambda: ["warn", "timeout:300", "timeout:1800", "kick"],
    )
    escalation_reset_hours: Mapped[int] = mapped_column(Integer, nullable=False, default=24)

    # Exemptions
    exempt_role_ids: Mapped[list[int]] = mapped_column(JSON, nullable=False, default=list)
    exempt_channel_ids: Mapped[list[int]] = mapped_column(JSON, nullable=False, default=list)
    delete_offending_message: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class AutomodViolation(Base, GuildScopedMixin):
    """Persisted record of automod rule triggers used for escalation and analytics."""

    __tablename__ = "automod_violations"
    __table_args__ = (
        Index("ix_automod_violations_guild_user_time", "guild_id", "user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    channel_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    rule_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    action_taken: Mapped[str] = mapped_column(String(32), nullable=False, default="warn")
    details: Mapped[str | None] = mapped_column(Text, nullable=True)
    metadata_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
