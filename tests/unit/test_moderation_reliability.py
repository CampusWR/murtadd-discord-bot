"""Focused tests for safe channel lock restoration and timeout authorization."""

from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest
from sqlalchemy.exc import SQLAlchemyError

from bot.cogs.moderation import ModerationCog
from services.moderation import ModerationService


class _Role:
    def __init__(self, position: int) -> None:
        self.position = position

    def __le__(self, other: _Role) -> bool:
        return self.position <= other.position


def _member(
    member_id: int,
    position: int,
    *,
    moderate_members: bool = True,
) -> Mock:
    member = Mock(spec=discord.Member)
    member.id = member_id
    member.top_role = _Role(position)
    member.guild_permissions = discord.Permissions(moderate_members=moderate_members)
    return member


def _interaction(
    *,
    moderator: Mock | None = None,
    bot_member: Mock | None = None,
    target_channel: Mock | None = None,
    everyone: Mock | None = None,
) -> SimpleNamespace:
    everyone = everyone or Mock(spec=discord.Role)
    guild = SimpleNamespace(
        id=1001,
        owner_id=1,
        me=bot_member or _member(99, 10),
        default_role=everyone,
    )
    return SimpleNamespace(
        guild=guild,
        user=moderator or _member(2, 5),
        channel=target_channel,
        response=SimpleNamespace(send_message=AsyncMock()),
    )


def _channel(
    *,
    channel_id: int = 2001,
    send_messages: bool | None = None,
) -> tuple[Mock, Mock, dict[Mock, discord.PermissionOverwrite]]:
    channel = Mock(spec=discord.TextChannel)
    channel.id = channel_id
    channel.mention = f"<#{channel_id}>"
    everyone = Mock(spec=discord.Role)
    unrelated_role = Mock(spec=discord.Role)
    overwrites = {
        everyone: discord.PermissionOverwrite(send_messages=send_messages, embed_links=False),
        unrelated_role: discord.PermissionOverwrite(attach_files=False),
    }
    channel.overwrites_for.side_effect = lambda role: deepcopy(overwrites[role])

    async def set_permissions(
        role: discord.Role,
        *,
        overwrite: discord.PermissionOverwrite | None = None,
        reason: str | None = None,
    ) -> None:
        assert role is everyone
        assert reason is not None
        overwrites[role] = (
            deepcopy(overwrite) if overwrite is not None else discord.PermissionOverwrite()
        )

    channel.set_permissions = AsyncMock(side_effect=set_permissions)
    return channel, everyone, overwrites


def _cog(db_manager: object) -> ModerationCog:
    scheduler = SimpleNamespace(register_handler=Mock())
    return ModerationCog(
        bot=SimpleNamespace(),
        mod_service=ModerationService(db_manager),  # type: ignore[arg-type]
        logging_service=SimpleNamespace(
            build_moderation_embed=Mock(),
            dispatch=AsyncMock(),
        ),
        scheduler=scheduler,
    )


@pytest.mark.parametrize("original_value", [True, False, None])
async def test_lock_unlock_restores_original_bit_and_preserves_other_overwrites(
    db_manager: object,
    original_value: bool | None,
) -> None:
    cog = _cog(db_manager)
    channel, everyone, overwrites = _channel(send_messages=original_value)
    unrelated_role = next(role for role in overwrites if role is not everyone)
    unrelated_overwrite = deepcopy(overwrites[unrelated_role])
    interaction = _interaction(target_channel=channel, everyone=everyone)

    await ModerationCog.lock.callback(cog, interaction, channel=channel, reason="maintenance")
    assert overwrites[everyone].send_messages is False
    assert overwrites[everyone].embed_links is False
    state = await cog.mod_service.get_channel_lock_state(1001, channel.id)
    assert state is not None and state.status == "locked"

    await ModerationCog.unlock.callback(cog, interaction, channel=channel, reason="complete")
    assert overwrites[everyone].send_messages is original_value
    assert overwrites[everyone].embed_links is False
    assert overwrites[unrelated_role] == unrelated_overwrite
    assert await cog.mod_service.get_channel_lock_state(1001, channel.id) is None
    cases = await cog.mod_service.list_cases(1001)
    assert {case.action for case in cases} == {"lock", "unlock"}


async def test_unlock_refuses_channel_without_saved_original_state(db_manager: object) -> None:
    cog = _cog(db_manager)
    channel, _everyone, overwrites = _channel(send_messages=False)
    interaction = _interaction(target_channel=channel, everyone=_everyone)

    await ModerationCog.unlock.callback(cog, interaction, channel=channel)

    channel.set_permissions.assert_not_awaited()
    assert overwrites[_everyone].send_messages is False
    assert await cog.mod_service.list_cases(1001) == []
    response = interaction.response.send_message.await_args.kwargs
    assert "cannot be inferred" in response["embed"].description


async def test_failed_lock_case_creation_restores_permission_and_removes_snapshot(
    db_manager: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cog = _cog(db_manager)
    channel, everyone, overwrites = _channel(send_messages=True)
    interaction = _interaction(target_channel=channel, everyone=everyone)

    async def fail_record(*args: object, **kwargs: object) -> None:
        assert args and kwargs
        raise SQLAlchemyError("database unavailable")

    monkeypatch.setattr(cog.mod_service, "record_channel_lock", fail_record)
    await ModerationCog.lock.callback(cog, interaction, channel=channel)

    assert overwrites[everyone].send_messages is True
    assert await cog.mod_service.get_channel_lock_state(1001, channel.id) is None
    assert await cog.mod_service.list_cases(1001) == []


async def test_lock_api_failure_discards_pending_snapshot(db_manager: object) -> None:
    cog = _cog(db_manager)
    channel, everyone, overwrites = _channel(send_messages=True)
    channel.set_permissions.side_effect = discord.Forbidden(
        SimpleNamespace(status=403, reason="Forbidden", headers={}),
        "Missing Manage Channels permission",
    )
    interaction = _interaction(target_channel=channel, everyone=everyone)

    await ModerationCog.lock.callback(cog, interaction, channel=channel)

    assert await cog.mod_service.get_channel_lock_state(1001, channel.id) is None
    assert overwrites[everyone].send_messages is True
    assert await cog.mod_service.list_cases(1001) == []


async def test_unlock_api_failure_keeps_permission_locked_and_state_reusable(
    db_manager: object,
) -> None:
    cog = _cog(db_manager)
    channel, everyone, overwrites = _channel(send_messages=True)
    interaction = _interaction(target_channel=channel, everyone=everyone)
    await ModerationCog.lock.callback(cog, interaction, channel=channel)
    channel.set_permissions.assert_awaited_once()
    assert overwrites[everyone].send_messages is False
    channel.set_permissions.side_effect = discord.Forbidden(
        SimpleNamespace(status=403, reason="Forbidden", headers={}),
        "Missing Manage Channels permission",
    )

    await ModerationCog.unlock.callback(cog, interaction, channel=channel)

    assert overwrites[everyone].send_messages is False
    state = await cog.mod_service.get_channel_lock_state(1001, channel.id)
    assert state is not None and state.status == "locked"
    cases = await cog.mod_service.list_cases(1001)
    assert [case.action for case in cases] == ["lock"]


async def test_failed_unlock_case_creation_relocks_and_retains_snapshot(
    db_manager: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cog = _cog(db_manager)
    channel, everyone, overwrites = _channel(send_messages=True)
    interaction = _interaction(target_channel=channel, everyone=everyone)
    await ModerationCog.lock.callback(cog, interaction, channel=channel)

    async def fail_record(*args: object, **kwargs: object) -> None:
        assert args and kwargs
        raise SQLAlchemyError("database unavailable")

    monkeypatch.setattr(cog.mod_service, "record_channel_unlock", fail_record)
    await ModerationCog.unlock.callback(cog, interaction, channel=channel)

    assert overwrites[everyone].send_messages is False
    state = await cog.mod_service.get_channel_lock_state(1001, channel.id)
    assert state is not None and state.status == "locked"
    cases = await cog.mod_service.list_cases(1001)
    assert [case.action for case in cases] == ["lock"]


async def test_untimeout_denies_missing_moderator_permission(db_manager: object) -> None:
    cog = _cog(db_manager)
    moderator = _member(2, 5, moderate_members=False)
    target = _member(3, 1)
    target.timeout = AsyncMock()
    interaction = _interaction(moderator=moderator)

    await ModerationCog.untimeout.callback(cog, interaction, target)

    target.timeout.assert_not_awaited()
    assert await cog.mod_service.list_cases(1001) == []


async def test_untimeout_denies_target_above_moderator_or_bot(db_manager: object) -> None:
    cog = _cog(db_manager)
    moderator = _member(2, 5)
    target = _member(3, 6)
    target.timeout = AsyncMock()
    interaction = _interaction(moderator=moderator)

    await ModerationCog.untimeout.callback(cog, interaction, target)

    target.timeout.assert_not_awaited()
    assert await cog.mod_service.list_cases(1001) == []


async def test_untimeout_denies_target_above_bot(db_manager: object) -> None:
    cog = _cog(db_manager)
    moderator = _member(2, 12)
    target = _member(3, 11)
    target.timeout = AsyncMock()
    interaction = _interaction(moderator=moderator, bot_member=_member(99, 10))

    await ModerationCog.untimeout.callback(cog, interaction, target)

    target.timeout.assert_not_awaited()
    assert await cog.mod_service.list_cases(1001) == []


async def test_untimeout_denies_when_bot_lacks_moderate_members(db_manager: object) -> None:
    cog = _cog(db_manager)
    target = _member(3, 1)
    target.timeout = AsyncMock()
    interaction = _interaction(bot_member=_member(99, 10, moderate_members=False))

    await ModerationCog.untimeout.callback(cog, interaction, target)

    target.timeout.assert_not_awaited()
    assert await cog.mod_service.list_cases(1001) == []


async def test_untimeout_records_case_only_after_discord_success(db_manager: object) -> None:
    cog = _cog(db_manager)
    target = _member(3, 1)
    target.timeout = AsyncMock()
    interaction = _interaction()

    await ModerationCog.untimeout.callback(cog, interaction, target)

    target.timeout.assert_awaited_once_with(None, reason="Timeout lifted.")
    cases = await cog.mod_service.list_cases(1001)
    assert len(cases) == 1 and cases[0].action == "untimeout"


async def test_untimeout_api_failure_does_not_create_case(db_manager: object) -> None:
    cog = _cog(db_manager)
    target = _member(3, 1)
    target.timeout = AsyncMock(
        side_effect=discord.HTTPException(
            SimpleNamespace(status=500, reason="Server Error", headers={}),
            "Discord request failed",
        )
    )
    interaction = _interaction()

    await ModerationCog.untimeout.callback(cog, interaction, target)

    target.timeout.assert_awaited_once()
    assert await cog.mod_service.list_cases(1001) == []
