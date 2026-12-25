"""Welcome, goodbye, boost, autoroles, and persistent verification cog."""

from __future__ import annotations

import contextlib
import logging

import discord
from discord import app_commands
from discord.ext import commands

from bot.ui.embeds import crimson_embed, error_embed, neutral_embed, success_embed, warning_embed
from core.constants import LogCategory
from services.logging_service import LoggingService
from services.onboarding import (
    OnboardingService,
    compute_account_age_days,
    render_onboarding_template,
)

logger = logging.getLogger(__name__)


class VerificationButtonView(discord.ui.View):
    """Persistent rules-acceptance button surviving bot restarts."""

    def __init__(self, onboarding: OnboardingService, logging_service: LoggingService) -> None:
        super().__init__(timeout=None)
        self.onboarding = onboarding
        self.logging_service = logging_service

    @discord.ui.button(
        label="Accept Rules",
        style=discord.ButtonStyle.success,
        custom_id="murtadd:verify:accept",
    )
    async def accept_rules(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button[VerificationButtonView],
    ) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                "This button can only be used inside a server.", ephemeral=True
            )
            return

        cfg = await self.onboarding.get_verification_config(interaction.guild.id)
        if cfg is None or not cfg.enabled or not cfg.verified_role_id:
            await interaction.response.send_message(
                embed=warning_embed("Verification Unavailable", "Verification is not configured."),
                ephemeral=True,
            )
            return

        verified_role = interaction.guild.get_role(cfg.verified_role_id)
        if verified_role is None:
            await interaction.response.send_message(
                embed=error_embed("Configuration Error", "Configured verified role was not found."),
                ephemeral=True,
            )
            return

        if verified_role in interaction.user.roles:
            await interaction.response.send_message(
                embed=neutral_embed("Already Verified", "You already have access to this server."),
                ephemeral=True,
            )
            return

        try:
            await interaction.user.add_roles(verified_role, reason="MURTADD rules acceptance")
            if cfg.unverified_role_id:
                unverified = interaction.guild.get_role(cfg.unverified_role_id)
                if unverified and unverified in interaction.user.roles:
                    await interaction.user.remove_roles(
                        unverified, reason="MURTADD verification complete"
                    )
        except discord.Forbidden:
            await interaction.response.send_message(
                embed=error_embed(
                    "Permission Error",
                    "I lack permissions to update your roles. Please contact staff.",
                ),
                ephemeral=True,
            )
            return

        await self.onboarding.record_verification(interaction.guild.id, interaction.user.id)
        await self.logging_service.dispatch(
            interaction.guild,
            LogCategory.MEMBERS,
            success_embed(
                "Member Verified",
                f"{interaction.user.mention} (`{interaction.user.id}`) accepted the rules.",
            ),
        )
        await interaction.response.send_message(
            embed=success_embed("Verified", "Thank you for accepting the rules. Welcome!"),
            ephemeral=True,
        )


class WelcomeCog(commands.Cog, name="Welcome"):
    """Handles member onboarding, autoroles, boost announcements, and verification."""

    welcome_group = app_commands.Group(
        name="welcome",
        description="Configure welcome, goodbye, boost, and onboarding settings.",
        default_permissions=discord.Permissions(manage_guild=True),
    )
    verify_group = app_commands.Group(
        name="verify",
        description="Configure interactive rules-acceptance verification.",
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(
        self,
        bot: commands.Bot,
        onboarding: OnboardingService,
        logging_service: LoggingService,
    ) -> None:
        self.bot = bot
        self.onboarding = onboarding
        self.logging_service = logging_service

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        if member.bot:
            return
        cfg = await self.onboarding.get_welcome_config(member.guild.id)
        if cfg is None:
            return

        # Apply configured autoroles gracefully
        if cfg.autorole_ids:
            roles_to_add = [
                role
                for role_id in cfg.autorole_ids
                if (role := member.guild.get_role(int(role_id))) is not None and not role.managed
            ]
            if roles_to_add:
                try:
                    await member.add_roles(*roles_to_add, reason="MURTADD autorole")
                except (discord.Forbidden, discord.HTTPException) as exc:
                    logger.warning("Autorole failed in guild %s: %s", member.guild.id, exc)

        age_days = compute_account_age_days(member.created_at)
        if cfg.welcome_enabled and cfg.welcome_channel_id:
            channel = member.guild.get_channel(cfg.welcome_channel_id)
            if isinstance(channel, discord.TextChannel):
                desc = render_onboarding_template(
                    cfg.welcome_message,
                    user_mention=member.mention,
                    username=member.display_name,
                    server_name=member.guild.name,
                    member_count=member.guild.member_count or 0,
                    account_age_days=age_days,
                    created_at_iso=member.created_at.strftime("%Y-%m-%d"),
                )
                title = render_onboarding_template(
                    cfg.welcome_title,
                    user_mention=member.mention,
                    username=member.display_name,
                    server_name=member.guild.name,
                    member_count=member.guild.member_count or 0,
                    account_age_days=age_days,
                )
                embed = crimson_embed(title=title, description=desc)
                embed.set_thumbnail(url=member.display_avatar.url)
                if cfg.show_account_age:
                    embed.add_field(name="Account Age", value=f"{age_days} days", inline=True)
                embed.add_field(
                    name="Members", value=f"{member.guild.member_count or 0}", inline=True
                )
                if cfg.min_account_age_days > 0 and age_days < cfg.min_account_age_days:
                    embed.add_field(
                        name="Security Notice",
                        value="New account flagged for staff review.",
                        inline=False,
                    )
                try:
                    await channel.send(embed=embed)
                except (discord.Forbidden, discord.HTTPException):
                    logger.warning("Failed to send welcome embed in guild %s", member.guild.id)

        if cfg.welcome_dm_enabled:
            with contextlib.suppress(discord.Forbidden):
                await member.send(
                    embed=crimson_embed(
                        title=f"Welcome to {member.guild.name}",
                        description=render_onboarding_template(
                            cfg.welcome_message,
                            user_mention=member.mention,
                            username=member.display_name,
                            server_name=member.guild.name,
                            member_count=member.guild.member_count or 0,
                            account_age_days=age_days,
                        ),
                    )
                )

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        if member.bot:
            return
        cfg = await self.onboarding.get_welcome_config(member.guild.id)
        if cfg is None or not cfg.goodbye_enabled or not cfg.goodbye_channel_id:
            return
        channel = member.guild.get_channel(cfg.goodbye_channel_id)
        if not isinstance(channel, discord.TextChannel):
            return
        desc = render_onboarding_template(
            cfg.goodbye_message,
            user_mention=member.mention,
            username=member.display_name,
            server_name=member.guild.name,
            member_count=member.guild.member_count or 0,
        )
        try:
            await channel.send(embed=neutral_embed(title=cfg.goodbye_title, description=desc))
        except (discord.Forbidden, discord.HTTPException):
            logger.warning("Failed to send goodbye embed in guild %s", member.guild.id)

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        if before.premium_since is None and after.premium_since is not None:
            cfg = await self.onboarding.get_welcome_config(after.guild.id)
            if cfg and cfg.boost_enabled and cfg.boost_channel_id:
                channel = after.guild.get_channel(cfg.boost_channel_id)
                if isinstance(channel, discord.TextChannel):
                    desc = render_onboarding_template(
                        cfg.boost_message,
                        user_mention=after.mention,
                        username=after.display_name,
                        server_name=after.guild.name,
                        member_count=after.guild.member_count or 0,
                    )
                    with contextlib.suppress(discord.Forbidden, discord.HTTPException):
                        await channel.send(
                            embed=crimson_embed(title="Server Boost", description=desc)
                        )

    @welcome_group.command(name="setup", description="Configure the welcome channel and toggle.")
    async def welcome_setup(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        enabled: bool = True,
        goodbye_channel: discord.TextChannel | None = None,
        autorole: discord.Role | None = None,
    ) -> None:
        if interaction.guild is None:
            return
        updates: dict[str, object] = {
            "welcome_channel_id": channel.id,
            "welcome_enabled": enabled,
        }
        if goodbye_channel is not None:
            updates["goodbye_channel_id"] = goodbye_channel.id
            updates["goodbye_enabled"] = True
        if autorole is not None:
            updates["autorole_ids"] = [autorole.id]
        await self.onboarding.upsert_welcome_config(
            interaction.guild.id, actor_id=interaction.user.id, **updates
        )
        await interaction.response.send_message(
            embed=success_embed(
                "Onboarding Updated",
                f"Welcome channel set to {channel.mention} (enabled: `{enabled}`).",
            ),
            ephemeral=True,
        )

    @verify_group.command(
        name="setup",
        description="Post an interactive rules-acceptance verification panel.",
    )
    async def verify_setup(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        verified_role: discord.Role,
        title: str = "Community Rules & Verification",
        rules: str = "Read and accept the rules below to unlock server channels.",
    ) -> None:
        if interaction.guild is None:
            return
        embed = crimson_embed(title=title, description=rules)
        view = VerificationButtonView(self.onboarding, self.logging_service)
        try:
            msg = await channel.send(embed=embed, view=view)
        except discord.Forbidden:
            await interaction.response.send_message(
                embed=error_embed(
                    "Permission Error", f"Cannot send messages in {channel.mention}."
                ),
                ephemeral=True,
            )
            return

        await self.onboarding.upsert_verification_config(
            interaction.guild.id,
            actor_id=interaction.user.id,
            enabled=True,
            channel_id=channel.id,
            panel_message_id=msg.id,
            verified_role_id=verified_role.id,
            rules_title=title,
            rules_body=rules,
        )
        await interaction.response.send_message(
            embed=success_embed(
                "Verification Panel Published",
                f"Panel posted in {channel.mention} assigning {verified_role.mention}.",
            ),
            ephemeral=True,
        )


async def setup(bot: commands.Bot) -> None:
    onboarding = OnboardingService(bot.db_manager)  # type: ignore[attr-defined]
    logging_service = LoggingService(bot.db_manager)  # type: ignore[attr-defined]
    bot.add_view(VerificationButtonView(onboarding, logging_service))
    await bot.add_cog(WelcomeCog(bot, onboarding, logging_service))
