"""Automod listener and configuration cog."""

from __future__ import annotations

import contextlib
import logging
from datetime import timedelta

import discord
from discord import app_commands
from discord.ext import commands

from bot.ui.embeds import crimson_embed, error_embed, neutral_embed, success_embed, warning_embed
from core.constants import AuditSource, LogCategory
from database.base import utc_now
from services.automod import AutomodService
from services.logging_service import LoggingService
from services.moderation import ModerationService
from services.onboarding import compute_account_age_days

logger = logging.getLogger(__name__)


class AutomodCog(commands.Cog, name="Automod"):
    """Enforces spam, duplicate, mention, invite, link, word, age, and raid rules."""

    automod_group = app_commands.Group(
        name="automod",
        description="Configure automated moderation rules and exemptions.",
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(
        self,
        bot: commands.Bot,
        automod: AutomodService,
        mod_service: ModerationService,
        logging_service: LoggingService,
    ) -> None:
        self.bot = bot
        self.automod = automod
        self.mod_service = mod_service
        self.logging_service = logging_service

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if (
            message.guild is None
            or message.author.bot
            or not isinstance(message.author, discord.Member)
        ):
            return
        if message.author.guild_permissions.administrator:
            return

        cfg = await self.automod.get_config(message.guild.id)
        if cfg is None or not cfg.enabled:
            return

        role_ids = {r.id for r in message.author.roles}
        mention_count = len(message.mentions) + len(message.role_mentions)
        decision = self.automod.engine.check_message(
            cfg,
            guild_id=message.guild.id,
            user_id=message.author.id,
            channel_id=message.channel.id,
            content=message.content or "",
            mention_count=mention_count,
            role_ids=role_ids,
        )
        if not decision.triggered:
            return

        if decision.delete_message:
            with contextlib.suppress(discord.Forbidden, discord.NotFound):
                await message.delete()

        _, escalation = await self.automod.record_violation_and_escalate(
            message.guild.id,
            message.author.id,
            decision,
            cfg,
            channel_id=message.channel.id,
        )

        # Execute escalation action safely
        try:
            if escalation.action == "timeout" and escalation.duration_seconds:
                await message.author.timeout(
                    utc_now() + timedelta(seconds=escalation.duration_seconds),
                    reason=f"Automod ({decision.rule_type}): {decision.details}",
                )
            elif escalation.action == "kick":
                await message.author.kick(reason=f"Automod ({decision.rule_type}): escalation")
            elif escalation.action == "ban":
                await message.author.ban(reason=f"Automod ({decision.rule_type}): escalation")
        except discord.Forbidden:
            logger.warning("Automod lacked permissions to apply %s.", escalation.action)

        case = await self.mod_service.create_case(
            message.guild.id,
            action=escalation.action,
            target_id=message.author.id,
            moderator_id=self.bot.user.id if self.bot.user else 0,
            reason=f"[Automod:{decision.rule_type}] {decision.details}",
            duration_seconds=escalation.duration_seconds,
            source=AuditSource.AUTOMOD,
        )

        await self.logging_service.dispatch(
            message.guild,
            LogCategory.MODERATION,
            warning_embed(
                f"Automod Triggered · Case #{case.case_number}",
                f"**Member:** {message.author.mention} (`{message.author.id}`)\n"
                f"**Rule:** `{decision.rule_type}`\n"
                f"**Action:** `{escalation.action}`\n"
                f"**Details:** {decision.details}",
            ),
        )

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        if member.bot:
            return
        cfg = await self.automod.get_config(member.guild.id)
        if cfg is None or not cfg.enabled:
            return

        age_days = compute_account_age_days(member.created_at)
        decisions = self.automod.engine.check_member_join(
            cfg,
            guild_id=member.guild.id,
            account_age_days=age_days,
        )
        for decision in decisions:
            await self.automod.record_violation_and_escalate(
                member.guild.id, member.id, decision, cfg
            )
            title = "RAID ALERT" if decision.rule_type == "raid" else "Suspicious Account"
            await self.logging_service.dispatch(
                member.guild,
                LogCategory.MODERATION,
                error_embed(
                    title,
                    f"{member.mention} (`{member.id}`)\n{decision.details}",
                ),
            )

    @automod_group.command(name="toggle", description="Enable or disable automod for this server.")
    async def automod_toggle(self, interaction: discord.Interaction, enabled: bool) -> None:
        if interaction.guild is None:
            return
        await self.automod.upsert_config(
            interaction.guild.id, actor_id=interaction.user.id, enabled=enabled
        )
        await interaction.response.send_message(
            embed=success_embed(
                "Automod Updated",
                f"Automod is now **{'ENABLED' if enabled else 'DISABLED'}**.",
            ),
            ephemeral=True,
        )

    @automod_group.command(name="status", description="Show current automod configuration.")
    async def automod_status(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            return
        cfg = await self.automod.get_config(interaction.guild.id)
        if cfg is None:
            await interaction.response.send_message(
                embed=neutral_embed("Automod Not Configured", "Use `/automod toggle true` first."),
                ephemeral=True,
            )
            return
        embed = crimson_embed("Automod Configuration")
        embed.add_field(name="Enabled", value=f"`{cfg.enabled}`", inline=True)
        embed.add_field(
            name="Spam",
            value=f"`{cfg.spam_max_messages}/{cfg.spam_window_seconds}s`",
            inline=True,
        )
        embed.add_field(name="Max Mentions", value=f"`{cfg.max_mentions}`", inline=True)
        embed.add_field(name="Block Invites", value=f"`{cfg.block_invites}`", inline=True)
        embed.add_field(name="Block Links", value=f"`{cfg.block_links}`", inline=True)
        embed.add_field(
            name="Forbidden Words",
            value=f"`{len(cfg.forbidden_words or [])}` term(s)",
            inline=True,
        )
        embed.add_field(
            name="Raid Threshold",
            value=f"`{cfg.raid_join_threshold} joins/{cfg.raid_window_seconds}s`",
            inline=True,
        )
        embed.add_field(
            name="Escalation",
            value=" -> ".join(f"`{s}`" for s in (cfg.escalation_actions or [])),
            inline=False,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @automod_group.command(
        name="words", description="Add or remove a forbidden word/phrase (AR/FR/EN)."
    )
    @app_commands.choices(
        action=[
            app_commands.Choice(name="Add", value="add"),
            app_commands.Choice(name="Remove", value="remove"),
        ]
    )
    async def automod_words(
        self,
        interaction: discord.Interaction,
        action: app_commands.Choice[str],
        word: str,
    ) -> None:
        if interaction.guild is None:
            return
        clean = word.strip().lower()
        cfg = await self.automod.get_config(interaction.guild.id)
        words = list(cfg.forbidden_words) if cfg and cfg.forbidden_words else []
        if action.value == "add" and clean and clean not in words:
            words.append(clean)
        elif action.value == "remove" and clean in words:
            words.remove(clean)
        await self.automod.upsert_config(
            interaction.guild.id, actor_id=interaction.user.id, forbidden_words=words
        )
        await interaction.response.send_message(
            embed=success_embed("Word List Updated", f"Total forbidden terms: `{len(words)}`."),
            ephemeral=True,
        )


async def setup(bot: commands.Bot) -> None:
    automod = AutomodService(bot.db_manager)  # type: ignore[attr-defined]
    mod_service = ModerationService(bot.db_manager)  # type: ignore[attr-defined]
    logging_service = LoggingService(bot.db_manager)  # type: ignore[attr-defined]
    await bot.add_cog(AutomodCog(bot, automod, mod_service, logging_service))
