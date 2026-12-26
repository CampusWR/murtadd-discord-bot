"""Moderation cases, moderator notes, warnings, and appeals ORM models."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from database.base import Base, GuildScopedMixin, TimestampMixin


class ChannelLockState(Base):
    """Persist the @everyone send_messages value captured before a channel lock."""

    __tablename__ = "channel_lock_states"
    __table_args__ = (
        ForeignKeyConstraint(
            ["guild_id"],
            ["guilds.guild_id"],
            ondelete="CASCADE",
        ),
    )

    guild_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    channel_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    original_send_messages: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)


class ModerationCase(Base, GuildScopedMixin, TimestampMixin):
    """Sequential per-guild moderation case providing a complete audit history."""

    __tablename__ = "moderation_cases"
    __table_args__ = (
        UniqueConstraint("guild_id", "case_number", name="uq_mod_cases_guild_number"),
        Index("ix_mod_cases_guild_target", "guild_id", "target_id"),
        Index("ix_mod_cases_guild_action", "guild_id", "action"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    case_number: Mapped[int] = mapped_column(Integer, nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    target_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    moderator_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="No reason provided.")
    duration_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    revocation_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    appeals: Mapped[list[Appeal]] = relationship(
        back_populates="case",
        cascade="all, delete-orphan",
    )


class ModeratorNote(Base, GuildScopedMixin, TimestampMixin):
    """Private internal moderator notes attached to a guild member."""

    __tablename__ = "mod_notes"
    __table_args__ = (Index("ix_mod_notes_guild_target", "guild_id", "target_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    target_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    author_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)


class Appeal(Base, GuildScopedMixin, TimestampMixin):
    """Member appeal against a moderation case."""

    __tablename__ = "appeals"
    __table_args__ = (Index("ix_appeals_guild_status", "guild_id", "status"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    case_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("moderation_cases.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    appellant_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    reviewer_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    case: Mapped[ModerationCase] = relationship(back_populates="appeals")
