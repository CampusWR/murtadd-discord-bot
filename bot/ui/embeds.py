"""Consistent dark charcoal / restrained crimson Discord embed design system."""

from __future__ import annotations

from datetime import UTC, datetime

import discord

from core.constants import (
    COLOR_CHARCOAL_INT,
    COLOR_CRIMSON_INT,
    COLOR_DANGER_INT,
    COLOR_INFO_INT,
    COLOR_SUCCESS_INT,
    COLOR_WARNING_INT,
)
from core.i18n import translate


class MurtaddEmbed(discord.Embed):
    """Branded base embed enforcing a unified minimalist visual language."""

    def __init__(
        self,
        *,
        title: str | None = None,
        description: str | None = None,
        color: int = COLOR_CRIMSON_INT,
        locale: str = "en",
        timestamp: datetime | None = None,
        footer_text: str | None = None,
    ) -> None:
        super().__init__(
            title=title,
            description=description,
            color=color,
            timestamp=timestamp or datetime.now(UTC),
        )
        self.set_footer(text=footer_text or translate("common.footer", locale=locale))


def neutral_embed(
    title: str, description: str | None = None, *, locale: str = "en"
) -> MurtaddEmbed:
    """Dark charcoal neutral embed for informational cards."""
    return MurtaddEmbed(
        title=title, description=description, color=COLOR_CHARCOAL_INT, locale=locale
    )


def crimson_embed(
    title: str, description: str | None = None, *, locale: str = "en"
) -> MurtaddEmbed:
    """Primary crimson-accented embed for key brand moments."""
    return MurtaddEmbed(
        title=title, description=description, color=COLOR_CRIMSON_INT, locale=locale
    )


def success_embed(
    title: str, description: str | None = None, *, locale: str = "en"
) -> MurtaddEmbed:
    return MurtaddEmbed(
        title=title, description=description, color=COLOR_SUCCESS_INT, locale=locale
    )


def warning_embed(
    title: str, description: str | None = None, *, locale: str = "en"
) -> MurtaddEmbed:
    return MurtaddEmbed(
        title=title, description=description, color=COLOR_WARNING_INT, locale=locale
    )


def error_embed(title: str, description: str | None = None, *, locale: str = "en") -> MurtaddEmbed:
    return MurtaddEmbed(title=title, description=description, color=COLOR_DANGER_INT, locale=locale)


def info_embed(title: str, description: str | None = None, *, locale: str = "en") -> MurtaddEmbed:
    return MurtaddEmbed(title=title, description=description, color=COLOR_INFO_INT, locale=locale)
