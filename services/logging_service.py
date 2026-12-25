"""Privacy-aware categorized logging service.

Message content logging is STRICTLY disabled unless GuildConfig.log_message_content is True.
"""

from __future__ import annotations

import logging
from typing import Any

import discord
from sqlalchemy import select

from bot.ui.embeds import crimson_embed, neutral_embed, warning_embed
from core.constants import LogCategory
from database.models.guild import GuildConfig, LogChannelRoute
from database.session import DatabaseManager

logger = logging.getLogger(__name__)


class LoggingService:
    """Routes categorized guild events to configured Discord log channels."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self.db_manager = db_manager

    async def get_route_and_privacy(
        self, guild_id: int, category: LogCategory
    ) -> tuple[int | None, bool, str]:
        """Return (channel_id, log_message_content, locale) for a guild + log category."""
        async with self.db_manager.session_factory() as session:
            cfg = await session.get(GuildConfig, guild_id)
            if cfg is None or not cfg.logging_enabled:
                return None, False, "en"

            stmt = select(LogChannelRoute).where(
                LogChannelRoute.guild_id == guild_id,
                LogChannelRoute.category == category.value,
                LogChannelRoute.enabled.is_(True),
            )
            route = (await session.execute(stmt)).scalar_one_or_none()
            if route is None:
                return None, cfg.log_message_content, cfg.default_locale
            return route.channel_id, cfg.log_message_content, cfg.default_locale

    @staticmethod
    def build_message_edit_embed(
        *,
        author_label: str,
        author_id: int,
        channel_mention: str,
        message_id: int,
        before_content: str | None,
        after_content: str | None,
        include_content: bool,
        locale: str = "en",
    ) -> discord.Embed:
        embed = neutral_embed(title="Message Edited", locale=locale)
        embed.add_field(name="Author", value=f"{author_label} (`{author_id}`)", inline=True)
        embed.add_field(name="Channel", value=channel_mention, inline=True)
        embed.add_field(name="Message ID", value=f"`{message_id}`", inline=True)
        if include_content:
            before_text = (before_content or "*empty*")[:1000]
            after_text = (after_content or "*empty*")[:1000]
            embed.add_field(name="Before", value=before_text, inline=False)
            embed.add_field(name="After", value=after_text, inline=False)
        else:
            embed.description = (
                "Message content logging is **disabled** for privacy. Only metadata is recorded."
            )
        return embed

    @staticmethod
    def build_message_delete_embed(
        *,
        author_label: str,
        author_id: int,
        channel_mention: str,
        message_id: int,
        content: str | None,
        include_content: bool,
        locale: str = "en",
    ) -> discord.Embed:
        embed = warning_embed(title="Message Deleted", locale=locale)
        embed.add_field(name="Author", value=f"{author_label} (`{author_id}`)", inline=True)
        embed.add_field(name="Channel", value=channel_mention, inline=True)
        embed.add_field(name="Message ID", value=f"`{message_id}`", inline=True)
        if include_content:
            embed.add_field(
                name="Content",
                value=(content or "*empty or uncached*")[:1000],
                inline=False,
            )
        else:
            embed.description = (
                "Message content logging is **disabled** for privacy. Only metadata is recorded."
            )
        return embed

    @staticmethod
    def build_moderation_embed(
        *,
        case_number: int,
        action: str,
        target_label: str,
        target_id: int,
        moderator_label: str,
        moderator_id: int,
        reason: str,
        duration_label: str | None = None,
        locale: str = "en",
    ) -> discord.Embed:
        embed = crimson_embed(title=f"Case #{case_number} · {action.upper()}", locale=locale)
        embed.add_field(name="Target", value=f"{target_label} (`{target_id}`)", inline=True)
        embed.add_field(
            name="Moderator", value=f"{moderator_label} (`{moderator_id}`)", inline=True
        )
        if duration_label:
            embed.add_field(name="Duration", value=f"`{duration_label}`", inline=True)
        embed.add_field(name="Reason", value=reason[:1000], inline=False)
        return embed

    async def dispatch(
        self,
        guild: discord.Guild,
        category: LogCategory,
        embed: discord.Embed,
    ) -> bool:
        """Send an embed to the guild's configured log channel, failing gracefully."""
        channel_id, _, _ = await self.get_route_and_privacy(guild.id, category)
        if not channel_id:
            return False
        channel = guild.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel | discord.Thread):
            return False
        try:
            await channel.send(
                embed=embed,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return True
        except (discord.Forbidden, discord.HTTPException) as exc:
            logger.warning(
                "Failed to emit %s log to channel %s in guild %s: %s",
                category.value,
                channel_id,
                guild.id,
                exc,
            )
            return False

    async def configure_route(
        self,
        guild_id: int,
        category: LogCategory,
        channel_id: int,
        *,
        actor_id: int | None = None,
        enabled: bool = True,
    ) -> dict[str, Any]:
        """Enable logging and assign a channel route for a category."""
        from database.repositories.audit_repo import AuditRepository
        from database.repositories.guild_repo import GuildRepository

        async with self.db_manager.session_factory() as session:
            guilds = GuildRepository(session)
            audits = AuditRepository(session)
            await guilds.get_or_create_guild(guild_id)
            cfg = await guilds.get_config(guild_id)
            if cfg is not None:
                cfg.logging_enabled = True
            route = await guilds.set_log_route(guild_id, category, channel_id, enabled=enabled)
            await audits.record(
                guild_id,
                "logging.route_updated",
                actor_id=actor_id,
                target_type="log_route",
                target_id=category.value,
                after_json={"channel_id": channel_id, "enabled": enabled},
            )
            await session.commit()
            return {"category": route.category, "channel_id": route.channel_id, "enabled": enabled}
