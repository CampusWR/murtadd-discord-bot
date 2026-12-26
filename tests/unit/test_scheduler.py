"""Unit tests for scheduler retry behavior and tempban guild recovery."""

from __future__ import annotations

from types import SimpleNamespace

import pytest


async def test_tempban_expiration_retries_when_guild_is_unavailable() -> None:
    from bot.cogs.moderation import ModerationCog

    cog = ModerationCog.__new__(ModerationCog)
    cog.bot = SimpleNamespace(get_guild=lambda _guild_id: None)
    cog.mod_service = SimpleNamespace()
    job = SimpleNamespace(guild_id=12345, payload={"user_id": 99, "case_number": 7})

    with pytest.raises(RuntimeError, match="guild 12345 is unavailable"):
        await cog._handle_tempban_expire(job)
