"""Welcome, goodbye, boost, autorole, and verification ORM models."""

from __future__ import annotations

from sqlalchemy import JSON, BigInteger, Boolean, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from database.base import Base, GuildScopedMixin, TimestampMixin


class WelcomeConfig(Base, TimestampMixin):
    """Per-guild welcome, goodbye, boost, and onboarding configuration."""

    __tablename__ = "welcome_configs"

    guild_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("guilds.guild_id", ondelete="CASCADE"),
        primary_key=True,
        autoincrement=False,
    )
    welcome_channel_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    welcome_title: Mapped[str] = mapped_column(
        String(200), nullable=False, default="Welcome to {server}"
    )
    welcome_message: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default=(
            "Welcome {user}! You are member **#{member_count}**.\n"
            "Account created {account_age_days} days ago."
        ),
    )
    welcome_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    welcome_dm_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    goodbye_channel_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    goodbye_title: Mapped[str] = mapped_column(String(200), nullable=False, default="Member Left")
    goodbye_message: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="{username} has left {server}. Members remaining: **{member_count}**.",
    )
    goodbye_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    boost_channel_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    boost_message: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="Thank you {user} for boosting **{server}**!",
    )
    boost_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    show_account_age: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    min_account_age_days: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    autorole_ids: Mapped[list[int]] = mapped_column(JSON, nullable=False, default=list)


class VerificationConfig(Base, TimestampMixin):
    """Per-guild rules acceptance and interactive verification settings."""

    __tablename__ = "verification_configs"

    guild_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("guilds.guild_id", ondelete="CASCADE"),
        primary_key=True,
        autoincrement=False,
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    channel_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    panel_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    verified_role_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    unverified_role_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    rules_title: Mapped[str] = mapped_column(
        String(200), nullable=False, default="Community Rules & Verification"
    )
    rules_body: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="Please read and accept the server rules to gain access to the community.",
    )
    button_label: Mapped[str] = mapped_column(String(80), nullable=False, default="Accept Rules")


class MemberVerification(Base, GuildScopedMixin, TimestampMixin):
    """Records when a member accepted rules / passed verification."""

    __tablename__ = "member_verifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    verified_via: Mapped[str] = mapped_column(String(32), nullable=False, default="button")
