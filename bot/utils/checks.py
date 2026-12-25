"""Role hierarchy and permission validation helpers for safe moderation."""

from __future__ import annotations

from dataclasses import dataclass

import discord


@dataclass(frozen=True, slots=True)
class HierarchyCheckResult:
    allowed: bool
    reason: str = ""


def check_moderation_hierarchy(
    *,
    guild: discord.Guild,
    moderator: discord.Member,
    target: discord.Member,
    bot_member: discord.Member | None,
) -> HierarchyCheckResult:
    """Validate that both moderator and bot can safely moderate the target member."""
    if target.id == moderator.id:
        return HierarchyCheckResult(False, "You cannot moderate yourself.")
    if target.id == guild.owner_id:
        return HierarchyCheckResult(False, "Cannot moderate the server owner.")
    if bot_member is not None and target.id == bot_member.id:
        return HierarchyCheckResult(False, "I cannot moderate myself.")

    # Server owner bypasses moderator role comparison, but bot hierarchy still applies
    if moderator.id != guild.owner_id and moderator.top_role <= target.top_role:
        return HierarchyCheckResult(
            False,
            "You cannot moderate a member with an equal or higher role than yours.",
        )

    if bot_member is not None and bot_member.top_role <= target.top_role:
        return HierarchyCheckResult(
            False,
            "My highest role must be above the target member's highest role.",
        )

    return HierarchyCheckResult(True)


def can_manage_role(
    *,
    guild: discord.Guild,
    moderator: discord.Member,
    role: discord.Role,
    bot_member: discord.Member | None,
) -> HierarchyCheckResult:
    """Validate role assignment/removal safety against managed roles and hierarchy."""
    if role.is_default():
        return HierarchyCheckResult(False, "Cannot manage the @everyone role.")
    if role.managed:
        return HierarchyCheckResult(False, "Cannot manage an integration or booster role.")
    if moderator.id != guild.owner_id and moderator.top_role <= role:
        return HierarchyCheckResult(
            False, "You cannot manage a role equal to or higher than your highest role."
        )
    if bot_member is not None and bot_member.top_role <= role:
        return HierarchyCheckResult(
            False, "My highest role must be above the role you are trying to manage."
        )
    return HierarchyCheckResult(True)
