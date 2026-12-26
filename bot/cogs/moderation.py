"""Comprehensive moderation cog with Case IDs, hierarchy checks, notes, appeals & tempbans."""

from __future__ import annotations

import logging
from datetime import timedelta

import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy.exc import SQLAlchemyError

from bot.ui.embeds import (
    crimson_embed,
    error_embed,
    neutral_embed,
    success_embed,
    warning_embed,
)
from bot.utils.checks import can_manage_role, check_moderation_hierarchy
from bot.utils.durations import (
    DISCORD_MAX_TIMEOUT_SECONDS,
    MAX_TEMPBAN_SECONDS,
    format_duration,
    parse_duration,
)
from core.constants import LogCategory
from database.base import utc_now
from database.models.ops import ScheduledJob
from services.logging_service import LoggingService
from services.moderation import ChannelLockStateError, ModerationService
from services.scheduler import JobScheduler

logger = logging.getLogger(__name__)


class TemporaryGuildUnavailableError(RuntimeError):
    """Raised when a temporary-ban expiration cannot reach its Discord guild."""


class ModerationCog(commands.Cog, name="Moderation"):
    """Moderation commands backed by sequential Case IDs and immutable AuditLog records."""

    note_group = app_commands.Group(
        name="note",
        description="Manage private moderator notes for a member.",
        default_permissions=discord.Permissions(moderate_members=True),
    )
    appeal_group = app_commands.Group(
        name="appeal",
        description="Submit or review moderation case appeals.",
    )
    role_group = app_commands.Group(
        name="modrole",
        description="Add or remove a role from a member with hierarchy validation.",
        default_permissions=discord.Permissions(manage_roles=True),
    )

    def __init__(
        self,
        bot: commands.Bot,
        mod_service: ModerationService,
        logging_service: LoggingService,
        scheduler: JobScheduler,
    ) -> None:
        self.bot = bot
        self.mod_service = mod_service
        self.logging_service = logging_service
        self.scheduler = scheduler
        self.scheduler.register_handler("tempban_expire", self._handle_tempban_expire)

    async def _handle_tempban_expire(self, job: ScheduledJob) -> None:
        guild = self.bot.get_guild(job.guild_id)
        if guild is None:
            raise TemporaryGuildUnavailableError(f"Discord guild {job.guild_id} is unavailable.")
        user_id = int(job.payload["user_id"])
        case_number = int(job.payload.get("case_number", 0))
        try:
            await guild.unban(
                discord.Object(id=user_id),
                reason=f"Temporary ban Case #{case_number} expired.",
            )
        except discord.NotFound:
            logger.info("Tempban user %s already unbanned in guild %s.", user_id, guild.id)
        except (discord.Forbidden, discord.HTTPException) as exc:
            raise TemporaryGuildUnavailableError(
                f"Discord guild {guild.id} could not process tempban expiration."
            ) from exc

        await self.mod_service.create_case(
            guild.id,
            action="unban",
            target_id=user_id,
            moderator_id=self.bot.user.id if self.bot.user else 0,
            reason=f"Automatic unban after tempban Case #{case_number}.",
        )

    async def _emit_mod_log(
        self,
        guild: discord.Guild,
        *,
        case_number: int,
        action: str,
        target: discord.User | discord.Member,
        moderator: discord.Member | discord.User,
        reason: str,
        duration_label: str | None = None,
    ) -> None:
        embed = self.logging_service.build_moderation_embed(
            case_number=case_number,
            action=action,
            target_label=str(target),
            target_id=target.id,
            moderator_label=str(moderator),
            moderator_id=moderator.id,
            reason=reason,
            duration_label=duration_label,
        )
        await self.logging_service.dispatch(guild, LogCategory.MODERATION, embed)

    def _hierarchy_ok(
        self, interaction: discord.Interaction, target: discord.Member
    ) -> tuple[bool, str]:
        assert interaction.guild is not None
        assert isinstance(interaction.user, discord.Member)
        res = check_moderation_hierarchy(
            guild=interaction.guild,
            moderator=interaction.user,
            target=target,
            bot_member=interaction.guild.me,
        )
        return res.allowed, res.reason

    @staticmethod
    async def _set_everyone_send_messages(
        channel: discord.TextChannel,
        everyone: discord.Role,
        value: bool | None,
        *,
        reason: str,
    ) -> None:
        overwrite = channel.overwrites_for(everyone)
        overwrite.send_messages = value
        await channel.set_permissions(
            everyone,
            overwrite=None if overwrite.is_empty() else overwrite,
            reason=reason,
        )

    @app_commands.command(name="warn", description="Issue a formal warning with a Case ID.")
    @app_commands.default_permissions(moderate_members=True)
    async def warn(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        reason: str = "No reason provided.",
    ) -> None:
        if interaction.guild is None:
            return
        ok, err = self._hierarchy_ok(interaction, member)
        if not ok:
            await interaction.response.send_message(
                embed=error_embed("Denied", err), ephemeral=True
            )
            return

        case = await self.mod_service.create_case(
            interaction.guild.id,
            action="warn",
            target_id=member.id,
            moderator_id=interaction.user.id,
            reason=reason,
        )
        await self._emit_mod_log(
            interaction.guild,
            case_number=case.case_number,
            action="warn",
            target=member,
            moderator=interaction.user,
            reason=case.reason,
        )
        await interaction.response.send_message(
            embed=warning_embed(
                f"Warned · Case #{case.case_number}",
                f"{member.mention} has been warned.\n**Reason:** {case.reason}",
            )
        )

    @app_commands.command(name="warnings", description="View a member's warning history.")
    @app_commands.default_permissions(moderate_members=True)
    async def warnings(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        include_revoked: bool = False,
    ) -> None:
        if interaction.guild is None:
            return
        items = await self.mod_service.list_warnings(
            interaction.guild.id, member.id, active_only=not include_revoked
        )
        if not items:
            await interaction.response.send_message(
                embed=neutral_embed("No Warnings", f"{member.mention} has no matching warnings."),
                ephemeral=True,
            )
            return

        lines = [
            f"`#{c.case_number}` {'(active)' if c.active else '(revoked)'} — {c.reason[:120]}"
            for c in items[:15]
        ]
        await interaction.response.send_message(
            embed=crimson_embed(f"Warnings · {member.display_name}", "\n".join(lines)),
            ephemeral=True,
        )

    @app_commands.command(name="case", description="Inspect a moderation case by Case ID.")
    @app_commands.default_permissions(moderate_members=True)
    async def case_lookup(self, interaction: discord.Interaction, case_number: int) -> None:
        if interaction.guild is None:
            return
        case = await self.mod_service.get_case_by_number(interaction.guild.id, case_number)
        if case is None:
            await interaction.response.send_message(
                embed=error_embed("Not Found", f"Case #{case_number} does not exist."),
                ephemeral=True,
            )
            return
        embed = crimson_embed(f"Case #{case.case_number} · {case.action.upper()}")
        embed.add_field(name="Target ID", value=f"`{case.target_id}`", inline=True)
        embed.add_field(name="Moderator ID", value=f"`{case.moderator_id}`", inline=True)
        embed.add_field(name="Status", value="Active" if case.active else "Revoked", inline=True)
        embed.add_field(name="Reason", value=case.reason, inline=False)
        if case.revocation_reason:
            embed.add_field(name="Revocation Note", value=case.revocation_reason, inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="revoke-case", description="Mark a moderation case as revoked.")
    @app_commands.default_permissions(moderate_members=True)
    async def revoke_case(
        self,
        interaction: discord.Interaction,
        case_number: int,
        reason: str = "Revoked by moderator.",
    ) -> None:
        if interaction.guild is None:
            return
        case = await self.mod_service.revoke_case(
            interaction.guild.id,
            case_number,
            moderator_id=interaction.user.id,
            reason=reason,
        )
        if case is None:
            await interaction.response.send_message(
                embed=error_embed("Not Found", f"Case #{case_number} does not exist."),
                ephemeral=True,
            )
            return
        await interaction.response.send_message(
            embed=success_embed("Case Revoked", f"Case #{case_number} has been marked revoked."),
            ephemeral=True,
        )

    @app_commands.command(name="timeout", description="Temporarily time out a member.")
    @app_commands.default_permissions(moderate_members=True)
    async def timeout(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        duration: str,
        reason: str = "No reason provided.",
    ) -> None:
        if interaction.guild is None:
            return
        ok, err = self._hierarchy_ok(interaction, member)
        if not ok:
            await interaction.response.send_message(
                embed=error_embed("Denied", err), ephemeral=True
            )
            return
        try:
            seconds = parse_duration(duration, max_seconds=DISCORD_MAX_TIMEOUT_SECONDS)
        except ValueError as exc:
            await interaction.response.send_message(
                embed=error_embed("Invalid Duration", str(exc)), ephemeral=True
            )
            return
        try:
            await member.timeout(utc_now() + timedelta(seconds=seconds), reason=reason)
        except discord.Forbidden:
            await interaction.response.send_message(
                embed=error_embed("Permission Error", "I lack permission to time out this member."),
                ephemeral=True,
            )
            return

        label = format_duration(seconds)
        case = await self.mod_service.create_case(
            interaction.guild.id,
            action="timeout",
            target_id=member.id,
            moderator_id=interaction.user.id,
            reason=reason,
            duration_seconds=seconds,
        )
        await self._emit_mod_log(
            interaction.guild,
            case_number=case.case_number,
            action="timeout",
            target=member,
            moderator=interaction.user,
            reason=case.reason,
            duration_label=label,
        )
        await interaction.response.send_message(
            embed=warning_embed(
                f"Timeout · Case #{case.case_number}",
                f"{member.mention} timed out for `{label}`.\n**Reason:** {case.reason}",
            )
        )

    @app_commands.command(name="untimeout", description="Remove an active timeout from a member.")
    @app_commands.default_permissions(moderate_members=True)
    async def untimeout(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        reason: str = "Timeout lifted.",
    ) -> None:
        if interaction.guild is None:
            return
        if not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                embed=error_embed("Denied", "This command requires a guild moderator."),
                ephemeral=True,
            )
            return
        bot_member = interaction.guild.me
        if not interaction.user.guild_permissions.moderate_members:
            await interaction.response.send_message(
                embed=error_embed("Denied", "You need the Moderate Members permission."),
                ephemeral=True,
            )
            return
        if bot_member is None or not bot_member.guild_permissions.moderate_members:
            await interaction.response.send_message(
                embed=error_embed("Permission Error", "I need the Moderate Members permission."),
                ephemeral=True,
            )
            return
        ok, err = self._hierarchy_ok(interaction, member)
        if not ok:
            await interaction.response.send_message(
                embed=error_embed("Denied", err), ephemeral=True
            )
            return
        try:
            await member.timeout(None, reason=reason)
        except discord.Forbidden:
            await interaction.response.send_message(
                embed=error_embed("Permission Error", "I lack permission to remove timeout."),
                ephemeral=True,
            )
            return
        except discord.HTTPException:
            await interaction.response.send_message(
                embed=error_embed(
                    "Timeout Removal Failed",
                    "Discord could not remove this timeout. No moderation case was recorded.",
                ),
                ephemeral=True,
            )
            return
        case = await self.mod_service.create_case(
            interaction.guild.id,
            action="untimeout",
            target_id=member.id,
            moderator_id=interaction.user.id,
            reason=reason,
        )
        await self._emit_mod_log(
            interaction.guild,
            case_number=case.case_number,
            action="untimeout",
            target=member,
            moderator=interaction.user,
            reason=case.reason,
        )
        await interaction.response.send_message(
            embed=success_embed(
                f"Timeout Removed · Case #{case.case_number}",
                f"{member.mention} can now participate again.",
            )
        )

    @app_commands.command(name="kick", description="Kick a member from the server.")
    @app_commands.default_permissions(kick_members=True)
    async def kick(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        reason: str = "No reason provided.",
    ) -> None:
        if interaction.guild is None:
            return
        ok, err = self._hierarchy_ok(interaction, member)
        if not ok:
            await interaction.response.send_message(
                embed=error_embed("Denied", err), ephemeral=True
            )
            return
        try:
            await member.kick(reason=reason)
        except discord.Forbidden:
            await interaction.response.send_message(
                embed=error_embed("Permission Error", "I lack permission to kick this member."),
                ephemeral=True,
            )
            return
        case = await self.mod_service.create_case(
            interaction.guild.id,
            action="kick",
            target_id=member.id,
            moderator_id=interaction.user.id,
            reason=reason,
        )
        await self._emit_mod_log(
            interaction.guild,
            case_number=case.case_number,
            action="kick",
            target=member,
            moderator=interaction.user,
            reason=case.reason,
        )
        await interaction.response.send_message(
            embed=warning_embed(
                f"Kicked · Case #{case.case_number}",
                f"{member} was kicked.\n**Reason:** {case.reason}",
            )
        )

    @app_commands.command(name="ban", description="Permanently ban a member from the server.")
    @app_commands.default_permissions(ban_members=True)
    async def ban(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        reason: str = "No reason provided.",
        delete_message_days: app_commands.Range[int, 0, 7] = 0,
    ) -> None:
        if interaction.guild is None:
            return
        ok, err = self._hierarchy_ok(interaction, member)
        if not ok:
            await interaction.response.send_message(
                embed=error_embed("Denied", err), ephemeral=True
            )
            return
        try:
            await member.ban(reason=reason, delete_message_seconds=delete_message_days * 86400)
        except discord.Forbidden:
            await interaction.response.send_message(
                embed=error_embed("Permission Error", "I lack permission to ban this member."),
                ephemeral=True,
            )
            return
        case = await self.mod_service.create_case(
            interaction.guild.id,
            action="ban",
            target_id=member.id,
            moderator_id=interaction.user.id,
            reason=reason,
        )
        await self._emit_mod_log(
            interaction.guild,
            case_number=case.case_number,
            action="ban",
            target=member,
            moderator=interaction.user,
            reason=case.reason,
        )
        await interaction.response.send_message(
            embed=error_embed(
                f"Banned · Case #{case.case_number}",
                f"{member} was banned.\n**Reason:** {case.reason}",
            )
        )

    @app_commands.command(name="tempban", description="Temporarily ban a member (auto-unbans).")
    @app_commands.default_permissions(ban_members=True)
    async def tempban(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        duration: str,
        reason: str = "No reason provided.",
    ) -> None:
        if interaction.guild is None:
            return
        ok, err = self._hierarchy_ok(interaction, member)
        if not ok:
            await interaction.response.send_message(
                embed=error_embed("Denied", err), ephemeral=True
            )
            return
        try:
            seconds = parse_duration(duration, max_seconds=MAX_TEMPBAN_SECONDS)
        except ValueError as exc:
            await interaction.response.send_message(
                embed=error_embed("Invalid Duration", str(exc)), ephemeral=True
            )
            return
        try:
            await member.ban(reason=f"Tempban ({format_duration(seconds)}): {reason}")
        except discord.Forbidden:
            await interaction.response.send_message(
                embed=error_embed("Permission Error", "I lack permission to ban this member."),
                ephemeral=True,
            )
            return

        label = format_duration(seconds)
        case = await self.mod_service.create_case(
            interaction.guild.id,
            action="tempban",
            target_id=member.id,
            moderator_id=interaction.user.id,
            reason=reason,
            duration_seconds=seconds,
        )
        await self.scheduler.schedule(
            interaction.guild.id,
            "tempban_expire",
            utc_now() + timedelta(seconds=seconds),
            {"user_id": member.id, "case_number": case.case_number},
        )
        await self._emit_mod_log(
            interaction.guild,
            case_number=case.case_number,
            action="tempban",
            target=member,
            moderator=interaction.user,
            reason=case.reason,
            duration_label=label,
        )
        await interaction.response.send_message(
            embed=error_embed(
                f"Tempbanned · Case #{case.case_number}",
                f"{member} banned for `{label}`.\n**Reason:** {case.reason}",
            )
        )

    @app_commands.command(name="unban", description="Unban a user by Discord user ID.")
    @app_commands.default_permissions(ban_members=True)
    async def unban(
        self,
        interaction: discord.Interaction,
        user_id: str,
        reason: str = "Unbanned by staff.",
    ) -> None:
        if interaction.guild is None:
            return
        if not user_id.isdigit():
            await interaction.response.send_message(
                embed=error_embed("Invalid User ID", "Provide a numeric Discord user ID."),
                ephemeral=True,
            )
            return
        uid = int(user_id)
        try:
            await interaction.guild.unban(discord.Object(id=uid), reason=reason)
        except (discord.NotFound, discord.Forbidden) as exc:
            await interaction.response.send_message(
                embed=error_embed("Unban Failed", str(exc)), ephemeral=True
            )
            return

        await self.scheduler.cancel_matching(interaction.guild.id, "tempban_expire", "user_id", uid)
        case = await self.mod_service.create_case(
            interaction.guild.id,
            action="unban",
            target_id=uid,
            moderator_id=interaction.user.id,
            reason=reason,
        )
        await interaction.response.send_message(
            embed=success_embed(
                f"Unbanned · Case #{case.case_number}",
                f"User `{uid}` has been unbanned.",
            )
        )

    @app_commands.command(name="purge", description="Delete recent messages in this channel.")
    @app_commands.default_permissions(manage_messages=True)
    async def purge(
        self,
        interaction: discord.Interaction,
        amount: app_commands.Range[int, 1, 100],
        reason: str = "Channel cleanup.",
    ) -> None:
        if interaction.guild is None or not isinstance(interaction.channel, discord.TextChannel):
            return
        await interaction.response.defer(ephemeral=True)
        deleted = await interaction.channel.purge(limit=amount)
        await self.mod_service.create_case(
            interaction.guild.id,
            action="purge",
            target_id=interaction.channel.id,
            moderator_id=interaction.user.id,
            reason=f"{reason} (deleted {len(deleted)} messages)",
        )
        await interaction.followup.send(
            embed=success_embed("Purge Complete", f"Deleted `{len(deleted)}` messages."),
            ephemeral=True,
        )

    @app_commands.command(name="slowmode", description="Set channel slowmode delay (0 to disable).")
    @app_commands.default_permissions(manage_channels=True)
    async def slowmode(
        self,
        interaction: discord.Interaction,
        seconds: app_commands.Range[int, 0, 21600],
        channel: discord.TextChannel | None = None,
    ) -> None:
        if interaction.guild is None:
            return
        target = channel or interaction.channel
        if not isinstance(target, discord.TextChannel):
            return
        await target.edit(slowmode_delay=seconds, reason=f"Slowmode set by {interaction.user}")
        await self.mod_service.create_case(
            interaction.guild.id,
            action="slowmode",
            target_id=target.id,
            moderator_id=interaction.user.id,
            reason=f"Set slowmode to {seconds}s.",
        )
        await interaction.response.send_message(
            embed=success_embed(
                "Slowmode Updated",
                f"{target.mention} slowmode set to `{seconds}s`.",
            ),
            ephemeral=True,
        )

    @app_commands.command(name="lock", description="Lock a channel for @everyone.")
    @app_commands.default_permissions(manage_channels=True)
    async def lock(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | None = None,
        reason: str = "Channel locked by moderator.",
    ) -> None:
        if interaction.guild is None:
            return
        target = channel or interaction.channel
        if not isinstance(target, discord.TextChannel):
            return
        everyone = interaction.guild.default_role
        original_send_messages = target.overwrites_for(everyone).send_messages
        try:
            await self.mod_service.begin_channel_lock(
                interaction.guild.id,
                target.id,
                original_send_messages,
            )
        except ChannelLockStateError:
            await interaction.response.send_message(
                embed=error_embed(
                    "Channel Lock Unavailable",
                    "This channel is already locked or a previous lock operation needs review.",
                ),
                ephemeral=True,
            )
            return
        except SQLAlchemyError:
            logger.exception("Unable to save original permissions for channel %s.", target.id)
            await interaction.response.send_message(
                embed=error_embed(
                    "Channel Lock Failed",
                    "The original channel permissions could not be saved; no lock was applied.",
                ),
                ephemeral=True,
            )
            return

        try:
            await self._set_everyone_send_messages(target, everyone, False, reason=reason)
        except discord.Forbidden:
            cleanup_failed = False
            try:
                await self.mod_service.cancel_channel_lock(interaction.guild.id, target.id)
            except SQLAlchemyError:
                cleanup_failed = True
                logger.exception("Unable to clear pending lock state for channel %s.", target.id)
            message = (
                "I cannot lock this channel. The saved state could not be cleared and needs "
                "manual review."
                if cleanup_failed
                else "I cannot lock this channel."
            )
            await interaction.response.send_message(
                embed=error_embed("Permission Error", message),
                ephemeral=True,
            )
            return
        except discord.HTTPException:
            try:
                await self._set_everyone_send_messages(
                    target, everyone, original_send_messages, reason=reason
                )
                await self.mod_service.cancel_channel_lock(interaction.guild.id, target.id)
            except (discord.HTTPException, SQLAlchemyError):
                logger.exception(
                    "Lock failed and compensation was incomplete for channel %s.", target.id
                )
                await interaction.response.send_message(
                    embed=error_embed(
                        "Channel Lock Needs Review",
                        "Discord could not confirm the lock, and automatic restoration was "
                        "incomplete. The saved state was retained for manual review.",
                    ),
                    ephemeral=True,
                )
                return
            await interaction.response.send_message(
                embed=error_embed("Channel Lock Failed", "Discord could not lock this channel."),
                ephemeral=True,
            )
            return

        try:
            await self.mod_service.record_channel_lock(
                interaction.guild.id,
                target.id,
                moderator_id=interaction.user.id,
                reason=reason,
            )
        except (SQLAlchemyError, ChannelLockStateError):
            logger.exception(
                "Unable to record channel lock for guild %s channel %s.",
                interaction.guild.id,
                target.id,
            )
            try:
                await self._set_everyone_send_messages(
                    target, everyone, original_send_messages, reason=reason
                )
                await self.mod_service.cancel_channel_lock(interaction.guild.id, target.id)
            except (discord.HTTPException, SQLAlchemyError, ChannelLockStateError):
                logger.exception(
                    "Channel lock compensation was incomplete for guild %s channel %s.",
                    interaction.guild.id,
                    target.id,
                )
                await interaction.response.send_message(
                    embed=error_embed(
                        "Channel Lock Needs Review",
                        "The lock could not be recorded and automatic restoration was "
                        "incomplete. The saved state was retained for manual review.",
                    ),
                    ephemeral=True,
                )
                return
            await interaction.response.send_message(
                embed=error_embed(
                    "Channel Lock Failed",
                    "The lock could not be recorded; the original permissions were restored.",
                ),
                ephemeral=True,
            )
            return
        await interaction.response.send_message(
            embed=warning_embed("Channel Locked", f"{target.mention} is now locked.\n{reason}")
        )

    @app_commands.command(name="unlock", description="Unlock a channel for @everyone.")
    @app_commands.default_permissions(manage_channels=True)
    async def unlock(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | None = None,
        reason: str = "Channel unlocked by moderator.",
    ) -> None:
        if interaction.guild is None:
            return
        target = channel or interaction.channel
        if not isinstance(target, discord.TextChannel):
            return
        try:
            snapshot = await self.mod_service.begin_channel_unlock(interaction.guild.id, target.id)
        except ChannelLockStateError:
            try:
                state = await self.mod_service.get_channel_lock_state(
                    interaction.guild.id, target.id
                )
            except SQLAlchemyError:
                logger.exception("Unable to verify lock state for channel %s.", target.id)
                await interaction.response.send_message(
                    embed=error_embed(
                        "Channel Unlock Failed",
                        "The saved permission state could not be checked; no permission changed.",
                    ),
                    ephemeral=True,
                )
                return
            if state is None:
                message = (
                    "No saved original permission exists for this channel. It may have been "
                    "locked before safe restoration was available; its previous setting cannot "
                    "be inferred, so no permission was changed."
                )
            else:
                message = (
                    "A previous lock operation is incomplete or already being changed. "
                    "No permission was changed; review this channel before retrying."
                )
            await interaction.response.send_message(
                embed=error_embed("Unsafe Unlock Refused", message),
                ephemeral=True,
            )
            return
        except SQLAlchemyError:
            logger.exception("Unable to read saved lock state for channel %s.", target.id)
            await interaction.response.send_message(
                embed=error_embed(
                    "Channel Unlock Failed",
                    "The saved permission state could not be read; no permission was changed.",
                ),
                ephemeral=True,
            )
            return

        try:
            await self._set_everyone_send_messages(
                target,
                interaction.guild.default_role,
                snapshot.original_send_messages,
                reason=reason,
            )
        except discord.Forbidden:
            reset_failed = False
            try:
                await self.mod_service.reset_channel_unlock(interaction.guild.id, target.id)
            except (SQLAlchemyError, ChannelLockStateError):
                reset_failed = True
                logger.exception("Unable to reset unlock state for channel %s.", target.id)
            message = (
                "I cannot restore this channel's permissions. Its saved state could not be "
                "reset and needs manual review."
                if reset_failed
                else "I cannot restore this channel's permissions."
            )
            await interaction.response.send_message(
                embed=error_embed("Permission Error", message),
                ephemeral=True,
            )
            return
        except discord.HTTPException:
            try:
                await self._set_everyone_send_messages(
                    target, interaction.guild.default_role, False, reason=reason
                )
                await self.mod_service.reset_channel_unlock(interaction.guild.id, target.id)
            except (discord.HTTPException, SQLAlchemyError, ChannelLockStateError):
                logger.exception(
                    "Unlock failed and compensation was incomplete for channel %s.", target.id
                )
                await interaction.response.send_message(
                    embed=error_embed(
                        "Channel Unlock Needs Review",
                        "Discord could not confirm the unlock, and automatic restoration was "
                        "incomplete. The saved state was retained for manual review.",
                    ),
                    ephemeral=True,
                )
                return
            await interaction.response.send_message(
                embed=error_embed(
                    "Channel Unlock Failed", "Discord could not unlock this channel."
                ),
                ephemeral=True,
            )
            return

        try:
            await self.mod_service.record_channel_unlock(
                interaction.guild.id,
                target.id,
                moderator_id=interaction.user.id,
                reason=reason,
            )
        except (SQLAlchemyError, ChannelLockStateError):
            logger.exception(
                "Unable to record channel unlock for guild %s channel %s.",
                interaction.guild.id,
                target.id,
            )
            try:
                await self._set_everyone_send_messages(
                    target, interaction.guild.default_role, False, reason=reason
                )
                await self.mod_service.reset_channel_unlock(interaction.guild.id, target.id)
            except (discord.HTTPException, SQLAlchemyError, ChannelLockStateError):
                logger.exception(
                    "Channel unlock compensation was incomplete for guild %s channel %s.",
                    interaction.guild.id,
                    target.id,
                )
                await interaction.response.send_message(
                    embed=error_embed(
                        "Channel Unlock Needs Review",
                        "The unlock could not be recorded and automatic restoration was "
                        "incomplete. The saved state was retained for manual review.",
                    ),
                    ephemeral=True,
                )
                return
            await interaction.response.send_message(
                embed=error_embed(
                    "Channel Unlock Failed",
                    "The unlock could not be recorded; the channel was re-locked.",
                ),
                ephemeral=True,
            )
            return
        await interaction.response.send_message(
            embed=success_embed(
                "Channel Unlocked",
                f"Restored {target.mention}'s original @everyone message permission.",
            )
        )

    @app_commands.command(name="nick", description="Change or reset a member's nickname.")
    @app_commands.default_permissions(manage_nicknames=True)
    async def nick(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        nickname: str | None = None,
    ) -> None:
        if interaction.guild is None:
            return
        ok, err = self._hierarchy_ok(interaction, member)
        if not ok:
            await interaction.response.send_message(
                embed=error_embed("Denied", err), ephemeral=True
            )
            return
        await member.edit(nick=nickname, reason=f"Updated by {interaction.user}")
        await self.mod_service.create_case(
            interaction.guild.id,
            action="nick",
            target_id=member.id,
            moderator_id=interaction.user.id,
            reason=f"Nickname set to '{nickname or '[reset]'}'.",
        )
        await interaction.response.send_message(
            embed=success_embed(
                "Nickname Updated",
                f"{member.mention} nickname set to `{nickname or 'default'}`.",
            ),
            ephemeral=True,
        )

    @role_group.command(name="add", description="Assign a role to a member safely.")
    async def modrole_add(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        role: discord.Role,
    ) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            return
        check = can_manage_role(
            guild=interaction.guild,
            moderator=interaction.user,
            role=role,
            bot_member=interaction.guild.me,
        )
        if not check.allowed:
            await interaction.response.send_message(
                embed=error_embed("Denied", check.reason), ephemeral=True
            )
            return
        await member.add_roles(role, reason=f"Added by {interaction.user}")
        await self.mod_service.create_case(
            interaction.guild.id,
            action="role_add",
            target_id=member.id,
            moderator_id=interaction.user.id,
            reason=f"Added role {role.name} ({role.id}).",
        )
        await interaction.response.send_message(
            embed=success_embed("Role Added", f"Added {role.mention} to {member.mention}."),
            ephemeral=True,
        )

    @role_group.command(name="remove", description="Remove a role from a member safely.")
    async def modrole_remove(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        role: discord.Role,
    ) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            return
        check = can_manage_role(
            guild=interaction.guild,
            moderator=interaction.user,
            role=role,
            bot_member=interaction.guild.me,
        )
        if not check.allowed:
            await interaction.response.send_message(
                embed=error_embed("Denied", check.reason), ephemeral=True
            )
            return
        await member.remove_roles(role, reason=f"Removed by {interaction.user}")
        await self.mod_service.create_case(
            interaction.guild.id,
            action="role_remove",
            target_id=member.id,
            moderator_id=interaction.user.id,
            reason=f"Removed role {role.name} ({role.id}).",
        )
        await interaction.response.send_message(
            embed=success_embed("Role Removed", f"Removed {role.mention} from {member.mention}."),
            ephemeral=True,
        )

    @note_group.command(name="add", description="Attach an internal moderator note to a member.")
    async def note_add(
        self, interaction: discord.Interaction, member: discord.Member, content: str
    ) -> None:
        if interaction.guild is None:
            return
        note = await self.mod_service.add_note(
            interaction.guild.id,
            target_id=member.id,
            author_id=interaction.user.id,
            content=content,
        )
        await interaction.response.send_message(
            embed=success_embed("Note Saved", f"Note `#{note.id}` recorded for {member.mention}."),
            ephemeral=True,
        )

    @note_group.command(name="list", description="View internal moderator notes for a member.")
    async def note_list(self, interaction: discord.Interaction, member: discord.Member) -> None:
        if interaction.guild is None:
            return
        notes = await self.mod_service.list_notes(interaction.guild.id, member.id)
        if not notes:
            await interaction.response.send_message(
                embed=neutral_embed("No Notes", f"No internal notes found for {member.mention}."),
                ephemeral=True,
            )
            return
        body = "\n".join(f"`#{n.id}` by <@{n.author_id}>: {n.content[:150]}" for n in notes[:10])
        await interaction.response.send_message(
            embed=crimson_embed(f"Notes · {member.display_name}", body),
            ephemeral=True,
        )

    @appeal_group.command(name="submit", description="Appeal one of your moderation cases.")
    async def appeal_submit(
        self, interaction: discord.Interaction, case_number: int, message: str
    ) -> None:
        if interaction.guild is None:
            return
        try:
            appeal = await self.mod_service.submit_appeal(
                interaction.guild.id,
                case_number=case_number,
                appellant_id=interaction.user.id,
                message=message,
            )
        except (ValueError, PermissionError) as exc:
            await interaction.response.send_message(
                embed=error_embed("Appeal Rejected", str(exc)), ephemeral=True
            )
            return
        await interaction.response.send_message(
            embed=success_embed(
                "Appeal Submitted",
                f"Appeal `#{appeal.id}` submitted for Case `#{case_number}`. Staff will review it.",
            ),
            ephemeral=True,
        )

    @appeal_group.command(name="review", description="Accept or deny a pending moderation appeal.")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.choices(
        decision=[
            app_commands.Choice(name="Accept", value="accepted"),
            app_commands.Choice(name="Deny", value="denied"),
        ]
    )
    async def appeal_review(
        self,
        interaction: discord.Interaction,
        appeal_id: int,
        decision: app_commands.Choice[str],
        note: str = "",
    ) -> None:
        if interaction.guild is None:
            return
        try:
            appeal = await self.mod_service.review_appeal(
                interaction.guild.id,
                appeal_id,
                reviewer_id=interaction.user.id,
                decision=decision.value,
                review_note=note,
            )
        except ValueError as exc:
            await interaction.response.send_message(
                embed=error_embed("Review Failed", str(exc)), ephemeral=True
            )
            return
        await interaction.response.send_message(
            embed=success_embed(
                "Appeal Reviewed",
                f"Appeal `#{appeal.id}` marked **{appeal.status}**.",
            ),
            ephemeral=True,
        )


async def setup(bot: commands.Bot) -> None:
    mod_service = ModerationService(bot.db_manager)  # type: ignore[attr-defined]
    logging_service = LoggingService(bot.db_manager)  # type: ignore[attr-defined]
    scheduler = bot.scheduler  # type: ignore[attr-defined]
    await bot.add_cog(ModerationCog(bot, mod_service, logging_service, scheduler))
