"""Welcome, goodbye, boost, autorole, and verification onboarding service."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from database.models.onboarding import MemberVerification, VerificationConfig, WelcomeConfig
from database.repositories.audit_repo import AuditRepository
from database.repositories.guild_repo import GuildRepository
from database.session import DatabaseManager


def compute_account_age_days(created_at: datetime, *, now: datetime | None = None) -> int:
    """Return whole days since a Discord account was created."""
    ref = now or datetime.now(UTC)
    created = created_at if created_at.tzinfo else created_at.replace(tzinfo=UTC)
    delta = ref - created
    return max(0, delta.days)


def render_onboarding_template(
    template: str,
    *,
    user_mention: str,
    username: str,
    server_name: str,
    member_count: int,
    account_age_days: int = 0,
    created_at_iso: str = "",
) -> str:
    """Safely render onboarding placeholders without allowing arbitrary attribute access."""
    replacements = {
        "{user}": user_mention,
        "{username}": username,
        "{server}": server_name,
        "{member_count}": str(member_count),
        "{account_age_days}": str(account_age_days),
        "{created_at}": created_at_iso,
    }
    output = template
    for key, val in replacements.items():
        output = output.replace(key, val)
    return output


class OnboardingService:
    """Guild-scoped persistence for welcome/goodbye/boost and verification settings."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self.db_manager = db_manager

    async def get_welcome_config(self, guild_id: int) -> WelcomeConfig | None:
        async with self.db_manager.session_factory() as session:
            return await session.get(WelcomeConfig, guild_id)

    async def upsert_welcome_config(
        self,
        guild_id: int,
        *,
        actor_id: int | None = None,
        **updates: Any,
    ) -> WelcomeConfig:
        allowed_fields = {
            "welcome_channel_id",
            "welcome_title",
            "welcome_message",
            "welcome_enabled",
            "welcome_dm_enabled",
            "goodbye_channel_id",
            "goodbye_title",
            "goodbye_message",
            "goodbye_enabled",
            "boost_channel_id",
            "boost_message",
            "boost_enabled",
            "show_account_age",
            "min_account_age_days",
            "autorole_ids",
        }
        filtered = {k: v for k, v in updates.items() if k in allowed_fields}

        async with self.db_manager.session_factory() as session:
            guilds = GuildRepository(session)
            await guilds.get_or_create_guild(guild_id)
            cfg = await session.get(WelcomeConfig, guild_id)
            if cfg is None:
                cfg = WelcomeConfig(guild_id=guild_id, **filtered)
                session.add(cfg)
            else:
                for key, val in filtered.items():
                    setattr(cfg, key, val)

            guild_cfg = await guilds.get_config(guild_id)
            if guild_cfg is not None and "welcome_enabled" in filtered:
                guild_cfg.welcome_enabled = bool(filtered["welcome_enabled"])

            await AuditRepository(session).record(
                guild_id,
                "onboarding.welcome_updated",
                actor_id=actor_id,
                target_type="welcome_config",
                after_json=filtered,
            )
            await session.commit()
            await session.refresh(cfg)
            return cfg

    async def get_verification_config(self, guild_id: int) -> VerificationConfig | None:
        async with self.db_manager.session_factory() as session:
            return await session.get(VerificationConfig, guild_id)

    async def upsert_verification_config(
        self,
        guild_id: int,
        *,
        actor_id: int | None = None,
        **updates: Any,
    ) -> VerificationConfig:
        allowed_fields = {
            "enabled",
            "channel_id",
            "panel_message_id",
            "verified_role_id",
            "unverified_role_id",
            "rules_title",
            "rules_body",
            "button_label",
        }
        filtered = {k: v for k, v in updates.items() if k in allowed_fields}

        async with self.db_manager.session_factory() as session:
            await GuildRepository(session).get_or_create_guild(guild_id)
            cfg = await session.get(VerificationConfig, guild_id)
            if cfg is None:
                cfg = VerificationConfig(guild_id=guild_id, **filtered)
                session.add(cfg)
            else:
                for key, val in filtered.items():
                    setattr(cfg, key, val)

            await AuditRepository(session).record(
                guild_id,
                "onboarding.verification_updated",
                actor_id=actor_id,
                target_type="verification_config",
                after_json=filtered,
            )
            await session.commit()
            await session.refresh(cfg)
            return cfg

    async def record_verification(
        self, guild_id: int, user_id: int, *, verified_via: str = "button"
    ) -> MemberVerification:
        async with self.db_manager.session_factory() as session:
            await GuildRepository(session).get_or_create_guild(guild_id)
            entry = MemberVerification(
                guild_id=guild_id,
                user_id=user_id,
                verified_via=verified_via,
            )
            session.add(entry)
            await AuditRepository(session).record(
                guild_id,
                "onboarding.member_verified",
                actor_id=user_id,
                target_type="user",
                target_id=str(user_id),
            )
            await session.commit()
            await session.refresh(entry)
            return entry
