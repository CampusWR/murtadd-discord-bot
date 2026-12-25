"""Guild and GuildConfig async repository enforcing explicit guild_id tenancy."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.constants import LogCategory
from database.models.guild import Guild, GuildConfig, LogChannelRoute


class GuildRepository:
    """Data access helpers for guilds, configs, and log routes."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_or_create_guild(
        self,
        guild_id: int,
        *,
        name: str = "Unknown Guild",
        owner_id: int | None = None,
        icon_hash: str | None = None,
        default_locale: str = "en",
    ) -> Guild:
        """Fetch an existing guild or initialize it with privacy-safe default config."""
        guild = await self.session.get(Guild, guild_id)
        if guild is None:
            guild = Guild(
                guild_id=guild_id,
                name=name,
                owner_id=owner_id,
                icon_hash=icon_hash,
                is_active=True,
            )
            config = GuildConfig(guild_id=guild_id, default_locale=default_locale)
            self.session.add(guild)
            self.session.add(config)
            await self.session.flush()
            return guild

        if name and name != "Unknown Guild":
            guild.name = name
        if owner_id is not None:
            guild.owner_id = owner_id
        if icon_hash is not None:
            guild.icon_hash = icon_hash
        guild.is_active = True

        config = await self.session.get(GuildConfig, guild_id)
        if config is None:
            self.session.add(GuildConfig(guild_id=guild_id, default_locale=default_locale))
        await self.session.flush()
        return guild

    async def get_config(self, guild_id: int) -> GuildConfig | None:
        return await self.session.get(GuildConfig, guild_id)

    async def set_log_route(
        self,
        guild_id: int,
        category: LogCategory | str,
        channel_id: int,
        *,
        enabled: bool = True,
    ) -> LogChannelRoute:
        cat_value = category.value if isinstance(category, LogCategory) else category
        stmt = select(LogChannelRoute).where(
            LogChannelRoute.guild_id == guild_id,
            LogChannelRoute.category == cat_value,
        )
        route = (await self.session.execute(stmt)).scalar_one_or_none()
        if route is None:
            route = LogChannelRoute(
                guild_id=guild_id,
                category=cat_value,
                channel_id=channel_id,
                enabled=enabled,
            )
            self.session.add(route)
        else:
            route.channel_id = channel_id
            route.enabled = enabled
        await self.session.flush()
        return route

    async def list_log_routes(self, guild_id: int) -> list[LogChannelRoute]:
        stmt = (
            select(LogChannelRoute)
            .where(LogChannelRoute.guild_id == guild_id)
            .order_by(LogChannelRoute.category.asc())
        )
        return list((await self.session.execute(stmt)).scalars().all())

    async def delete_guild(self, guild_id: int) -> bool:
        guild = await self.session.get(Guild, guild_id)
        if guild is None:
            return False
        await self.session.delete(guild)
        await self.session.flush()
        return True
