"""MURTADD Discord bot bootstrap with minimal intents and modular cog loading."""

from __future__ import annotations

import logging

import discord
from discord.ext import commands

from core.config import Settings, get_settings
from core.logging import configure_logging
from database.session import DatabaseManager, get_db_manager
from services.scheduler import JobScheduler

logger = logging.getLogger(__name__)

# Extensions loaded in order. Subsequent phases append new cogs here.
INITIAL_EXTENSIONS: tuple[str, ...] = (
    "bot.cogs.core_cog",
    "bot.cogs.logging_cog",
    "bot.cogs.welcome",
    "bot.cogs.moderation",
    "bot.cogs.automod",
)


def build_intents(settings: Settings) -> discord.Intents:
    """Build least-privilege Discord intents from validated settings."""
    intents = discord.Intents.default()
    intents.guilds = True
    intents.message_content = settings.enable_message_content_intent
    intents.members = settings.enable_members_intent
    intents.presences = settings.enable_presence_intent
    return intents


class MurtaddBot(commands.Bot):
    """Modular discord.py Bot wired to the shared DatabaseManager."""

    def __init__(
        self,
        settings: Settings | None = None,
        db_manager: DatabaseManager | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        configure_logging(
            level=self.settings.log_level,
            log_format=self.settings.log_format,
            settings=self.settings,
        )
        self.db_manager = db_manager or get_db_manager()
        self.scheduler = JobScheduler(self.db_manager)
        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=build_intents(self.settings),
            help_command=None,
            allowed_mentions=discord.AllowedMentions(
                everyone=False,
                roles=False,
                users=True,
                replied_user=False,
            ),
        )

    async def setup_hook(self) -> None:
        """Load cogs, start persistent scheduler, and synchronize slash commands safely."""
        for extension in INITIAL_EXTENSIONS:
            await self.load_extension(extension)
            logger.info("Loaded extension: %s", extension)

        self.scheduler.start()

        if self.settings.discord_dev_guild_id:
            guild = discord.Object(id=self.settings.discord_dev_guild_id)
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
            logger.info("Synced slash commands to dev guild %s", self.settings.discord_dev_guild_id)
        else:
            await self.tree.sync()
            logger.info("Synced global slash commands.")

    async def close(self) -> None:
        await self.scheduler.stop()
        await super().close()

    async def on_ready(self) -> None:
        user_label = f"{self.user} ({self.user.id})" if self.user else "unknown"
        logger.info("MURTADD bot ready as %s across %d guild(s).", user_label, len(self.guilds))

    async def on_app_command_error(
        self,
        interaction: discord.Interaction,
        error: discord.app_commands.AppCommandError,
    ) -> None:
        logger.exception("Unhandled slash command error: %s", error)
        msg = "Something went wrong while running that command."
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)


def create_bot(
    settings: Settings | None = None,
    db_manager: DatabaseManager | None = None,
) -> MurtaddBot:
    """Factory creating a configured MurtaddBot instance."""
    return MurtaddBot(settings=settings, db_manager=db_manager)
