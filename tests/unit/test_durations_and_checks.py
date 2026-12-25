"""Unit tests for duration parsing and moderation role-hierarchy validation."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from bot.utils.checks import can_manage_role, check_moderation_hierarchy
from bot.utils.durations import DISCORD_MAX_TIMEOUT_SECONDS, format_duration, parse_duration


def test_parse_and_format_durations() -> None:
    assert parse_duration("45s") == 45
    assert parse_duration("10m") == 600
    assert parse_duration("2h30m") == 9000
    assert parse_duration("1w2d") == 9 * 86400
    assert parse_duration("120") == 120
    assert format_duration(9000) == "2h 30m"
    assert format_duration(0) == "0s"

    with pytest.raises(ValueError, match="empty"):
        parse_duration("   ")
    with pytest.raises(ValueError, match="greater than zero"):
        parse_duration("0m")
    with pytest.raises(ValueError, match="Invalid duration"):
        parse_duration("5x")
    with pytest.raises(ValueError, match="exceeds maximum"):
        parse_duration("30d", max_seconds=DISCORD_MAX_TIMEOUT_SECONDS)


def _fake_role(position: int, *, default: bool = False, managed: bool = False) -> object:
    return SimpleNamespace(
        position=position,
        is_default=lambda: default,
        managed=managed,
        __le__=lambda self, other: self.position <= other.position,
        __lt__=lambda self, other: self.position < other.position,
    )


class _ComparableRole:
    def __init__(self, position: int, *, default: bool = False, managed: bool = False) -> None:
        self.position = position
        self._default = default
        self.managed = managed

    def is_default(self) -> bool:
        return self._default

    def __le__(self, other: object) -> bool:
        return self.position <= other.position  # type: ignore[attr-defined]


def test_moderation_hierarchy_checks() -> None:
    guild = SimpleNamespace(owner_id=1)
    bot_member = SimpleNamespace(id=99, top_role=_ComparableRole(10))
    mod = SimpleNamespace(id=2, top_role=_ComparableRole(5))
    peer = SimpleNamespace(id=3, top_role=_ComparableRole(5))
    high = SimpleNamespace(id=4, top_role=_ComparableRole(12))
    low = SimpleNamespace(id=5, top_role=_ComparableRole(2))
    owner = SimpleNamespace(id=1, top_role=_ComparableRole(20))

    assert not check_moderation_hierarchy(
        guild=guild, moderator=mod, target=mod, bot_member=bot_member
    ).allowed
    assert not check_moderation_hierarchy(
        guild=guild, moderator=mod, target=owner, bot_member=bot_member
    ).allowed
    assert not check_moderation_hierarchy(
        guild=guild, moderator=mod, target=bot_member, bot_member=bot_member
    ).allowed
    assert not check_moderation_hierarchy(
        guild=guild, moderator=mod, target=peer, bot_member=bot_member
    ).allowed
    assert not check_moderation_hierarchy(
        guild=guild, moderator=owner, target=high, bot_member=bot_member
    ).allowed
    assert check_moderation_hierarchy(
        guild=guild, moderator=mod, target=low, bot_member=bot_member
    ).allowed


def test_can_manage_role_checks() -> None:
    guild = SimpleNamespace(owner_id=1)
    mod = SimpleNamespace(id=2, top_role=_ComparableRole(6))
    bot_member = SimpleNamespace(id=99, top_role=_ComparableRole(8))

    assert not can_manage_role(
        guild=guild,
        moderator=mod,
        role=_ComparableRole(0, default=True),
        bot_member=bot_member,
    ).allowed
    assert not can_manage_role(
        guild=guild,
        moderator=mod,
        role=_ComparableRole(3, managed=True),
        bot_member=bot_member,
    ).allowed
    assert not can_manage_role(
        guild=guild, moderator=mod, role=_ComparableRole(6), bot_member=bot_member
    ).allowed
    assert can_manage_role(
        guild=guild, moderator=mod, role=_ComparableRole(3), bot_member=bot_member
    ).allowed
