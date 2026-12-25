"""Core system slash commands (ping, status) for MURTADD."""

from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from bot.ui.embeds import crimson_embed, warning_embed
from core.constants import COMMUNITY_NAME, PROJECT_NAME, PROJECT_VERSION
from core.i18n import translate


class CoreCog(commands.Cog, name="Core"):
    """Lightweight diagnostic and status commands."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="ping", description="Check MURTADD latency and database health.")
    async def ping(self, interaction: discord.Interaction) -> None:
        db = getattr(self.bot, "db_manager", None)
        db_ok = await db.ping() if db is not None else False
        latency_ms = round(self.bot.latency * 1000)

        embed_fn = crimson_embed if db_ok else warning_embed
        embed = embed_fn(
            title=f"{PROJECT_NAME} · Status",
            description=translate("status.online", locale="en"),
        )
        embed.add_field(name="Gateway Latency", value=f"`{latency_ms} ms`", inline=True)
        embed.add_field(
            name="Database",
            value="Healthy" if db_ok else "Unavailable",
            inline=True,
        )
        embed.add_field(name="Version", value=f"`v{PROJECT_VERSION}`", inline=True)
        embed.add_field(name="Community", value=COMMUNITY_NAME, inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(CoreCog(bot))
