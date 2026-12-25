"""Core guild registry, guild configuration, and log routing ORM models."""

from __future__ import annotations

from sqlalchemy import BigInteger, Boolean, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from core.constants import DEFAULT_DATA_RETENTION_DAYS
from database.base import Base, GuildScopedMixin, TimestampMixin


class Guild(Base, TimestampMixin):
    """Registered Discord guild (tenant root)."""

    __tablename__ = "guilds"

    guild_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False, default="Unknown Guild")
    icon_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    owner_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    config: Mapped[GuildConfig | None] = relationship(
        back_populates="guild",
        uselist=False,
        cascade="all, delete-orphan",
    )
    log_routes: Mapped[list[LogChannelRoute]] = relationship(
        back_populates="guild",
        cascade="all, delete-orphan",
    )


class GuildConfig(Base, TimestampMixin):
    """Guild-level configuration with strict privacy-by-default flags."""

    __tablename__ = "guild_configs"

    guild_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("guilds.guild_id", ondelete="CASCADE"),
        primary_key=True,
        autoincrement=False,
    )
    default_locale: Mapped[str] = mapped_column(String(8), nullable=False, default="en")

    # Privacy-first defaults: explicitly disabled until a guild admin opts in
    log_message_content: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    ticket_transcripts_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    ai_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    ai_data_consent: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    data_retention_days: Mapped[int] = mapped_column(
        Integer, nullable=False, default=DEFAULT_DATA_RETENTION_DAYS
    )

    # Emergency raid protection state
    panic_mode_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # Staff permission role anchors (Discord snowflake IDs)
    admin_role_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    moderator_role_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    helper_role_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    # Module master switches
    welcome_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    leveling_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    automod_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    logging_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    tickets_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    guild: Mapped[Guild] = relationship(back_populates="config")


class LogChannelRoute(Base, GuildScopedMixin, TimestampMixin):
    """Maps a log category (e.g. 'moderation', 'members') to a Discord channel."""

    __tablename__ = "log_channel_routes"
    __table_args__ = (
        UniqueConstraint("guild_id", "category", name="uq_log_routes_guild_category"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    channel_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    guild: Mapped[Guild] = relationship(back_populates="log_routes")
