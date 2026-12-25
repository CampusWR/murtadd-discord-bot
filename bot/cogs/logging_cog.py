"""Categorized Discord audit logging cog (message content disabled by default)."""

from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from bot.ui.embeds import neutral_embed, success_embed, warning_embed
from core.constants import LogCategory
from database.repositories.audit_repo import AuditRepository
from database.repositories.guild_repo import GuildRepository
from services.logging_service import LoggingService


class LoggingCog(commands.Cog, name="Logging"):
    """Listens to guild events and routes them to per-category log channels."""

    logging_group = app_commands.Group(
        name="logging",
        description="Configure categorized server logging channels and privacy.",
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, bot: commands.Bot, logging_service: LoggingService) -> None:
        self.bot = bot
        self.logging_service = logging_service

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message) -> None:
        if before.guild is None or before.author.bot or before.content == after.content:
            return
        channel_id, include_content, locale = await self.logging_service.get_route_and_privacy(
            before.guild.id, LogCategory.MESSAGES
        )
        if not channel_id:
            return
        embed = self.logging_service.build_message_edit_embed(
            author_label=str(before.author),
            author_id=before.author.id,
            channel_mention=before.channel.mention if hasattr(before.channel, "mention") else "?",
            message_id=before.id,
            before_content=before.content,
            after_content=after.content,
            include_content=include_content,
            locale=locale,
        )
        await self.logging_service.dispatch(before.guild, LogCategory.MESSAGES, embed)

    @commands.Cog.listener()
    async def on_message_delete(self, message: discord.Message) -> None:
        if message.guild is None or message.author.bot:
            return
        channel_id, include_content, locale = await self.logging_service.get_route_and_privacy(
            message.guild.id, LogCategory.MESSAGES
        )
        if not channel_id:
            return
        embed = self.logging_service.build_message_delete_embed(
            author_label=str(message.author),
            author_id=message.author.id,
            channel_mention=message.channel.mention if hasattr(message.channel, "mention") else "?",
            message_id=message.id,
            content=message.content,
            include_content=include_content,
            locale=locale,
        )
        await self.logging_service.dispatch(message.guild, LogCategory.MESSAGES, embed)

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        embed = success_embed(
            "Member Joined",
            f"{member.mention} (`{member.id}`) joined **{member.guild.name}**.",
        )
        await self.logging_service.dispatch(member.guild, LogCategory.MEMBERS, embed)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        embed = warning_embed(
            "Member Left",
            f"{member} (`{member.id}`) left **{member.guild.name}**.",
        )
        await self.logging_service.dispatch(member.guild, LogCategory.MEMBERS, embed)

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        if before.nick != after.nick:
            embed = neutral_embed(
                "Nickname Changed",
                f"{after.mention} (`{after.id}`)\nBefore: `{before.nick or before.name}`\n"
                f"After: `{after.nick or after.name}`",
            )
            await self.logging_service.dispatch(after.guild, LogCategory.MEMBERS, embed)

        added = set(after.roles) - set(before.roles)
        removed = set(before.roles) - set(after.roles)
        if added or removed:
            embed = neutral_embed(
                "Member Roles Updated",
                f"{after.mention} (`{after.id}`)",
            )
            if added:
                embed.add_field(
                    name="Added", value=", ".join(r.mention for r in added)[:1000], inline=False
                )
            if removed:
                embed.add_field(
                    name="Removed", value=", ".join(r.mention for r in removed)[:1000], inline=False
                )
            await self.logging_service.dispatch(after.guild, LogCategory.ROLES, embed)

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        if before.channel == after.channel:
            return
        if before.channel is None and after.channel is not None:
            desc = f"{member.mention} joined **{after.channel.name}**."
        elif before.channel is not None and after.channel is None:
            desc = f"{member.mention} left **{before.channel.name}**."
        else:
            desc = f"{member.mention} moved **{before.channel}** -> **{after.channel}**."
        await self.logging_service.dispatch(
            member.guild, LogCategory.VOICE, neutral_embed("Voice Activity", desc)
        )

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel: discord.abc.GuildChannel) -> None:
        await self.logging_service.dispatch(
            channel.guild,
            LogCategory.CHANNELS,
            success_embed("Channel Created", f"`#{channel.name}` (`{channel.id}`)"),
        )

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel) -> None:
        await self.logging_service.dispatch(
            channel.guild,
            LogCategory.CHANNELS,
            warning_embed("Channel Deleted", f"`#{channel.name}` (`{channel.id}`)"),
        )

    @commands.Cog.listener()
    async def on_member_ban(
        self, guild: discord.Guild, user: discord.User | discord.Member
    ) -> None:
        await self.logging_service.dispatch(
            guild,
            LogCategory.MODERATION,
            warning_embed("Member Banned", f"{user} (`{user.id}`)"),
        )

    @commands.Cog.listener()
    async def on_member_unban(self, guild: discord.Guild, user: discord.User) -> None:
        await self.logging_service.dispatch(
            guild,
            LogCategory.MODERATION,
            success_embed("Member Unbanned", f"{user} (`{user.id}`)"),
        )

    @commands.Cog.listener()
    async def on_app_command_completion(
        self,
        interaction: discord.Interaction,
        command: app_commands.Command[object, ..., object] | app_commands.ContextMenu,
    ) -> None:
        if interaction.guild is None:
            return
        await self.logging_service.dispatch(
            interaction.guild,
            LogCategory.COMMANDS,
            neutral_embed(
                "Command Executed",
                f"`/{command.qualified_name}` by {interaction.user.mention} "
                f"(`{interaction.user.id}`).",
            ),
        )

    @logging_group.command(name="set", description="Assign a log channel to a category.")
    @app_commands.choices(
        category=[app_commands.Choice(name=c.value.title(), value=c.value) for c in LogCategory]
    )
    async def logging_set(
        self,
        interaction: discord.Interaction,
        category: app_commands.Choice[str],
        channel: discord.TextChannel,
        enabled: bool = True,
    ) -> None:
        if interaction.guild is None:
            return
        await self.logging_service.configure_route(
            interaction.guild.id,
            LogCategory(category.value),
            channel.id,
            actor_id=interaction.user.id,
            enabled=enabled,
        )
        await interaction.response.send_message(
            embed=success_embed(
                "Log Route Saved",
                f"`{category.value}` logs -> {channel.mention} (enabled: `{enabled}`).",
            ),
            ephemeral=True,
        )

    @logging_group.command(
        name="privacy",
        description="Toggle message content logging (disabled by default for privacy).",
    )
    async def logging_privacy(
        self,
        interaction: discord.Interaction,
        log_message_content: bool,
    ) -> None:
        if interaction.guild is None:
            return
        async with self.logging_service.db_manager.session_factory() as session:
            guilds = GuildRepository(session)
            await guilds.get_or_create_guild(interaction.guild.id)
            cfg = await guilds.get_config(interaction.guild.id)
            if cfg is not None:
                cfg.log_message_content = log_message_content
            await AuditRepository(session).record(
                interaction.guild.id,
                "logging.privacy_updated",
                actor_id=interaction.user.id,
                after_json={"log_message_content": log_message_content},
            )
            await session.commit()

        state = "ENABLED" if log_message_content else "DISABLED (privacy-safe)"
        await interaction.response.send_message(
            embed=warning_embed(
                "Privacy Setting Updated",
                f"Message content logging is now **{state}**.",
            ),
            ephemeral=True,
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(LoggingCog(bot, LoggingService(bot.db_manager)))  # type: ignore[attr-defined]
