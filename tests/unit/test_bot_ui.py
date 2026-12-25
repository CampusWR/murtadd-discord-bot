"""Unit tests for Discord bot UI components and least-privilege intents."""

from __future__ import annotations

from bot.main import build_intents
from bot.ui.embeds import (
    crimson_embed,
    error_embed,
    info_embed,
    neutral_embed,
    success_embed,
    warning_embed,
)
from bot.ui.views import ConfirmView, PaginatorView
from core.config import Settings
from core.constants import COLOR_CHARCOAL_INT, COLOR_CRIMSON_INT


def test_build_intents_defaults_least_privilege() -> None:
    intents = build_intents(Settings(app_env="test"))
    assert intents.guilds is True
    assert intents.message_content is False
    assert intents.members is False
    assert intents.presences is False


def test_murtadd_embed_palette_and_localization() -> None:
    e_crimson = crimson_embed("Title", "Desc", locale="en")
    assert e_crimson.color is not None and e_crimson.color.value == COLOR_CRIMSON_INT
    assert e_crimson.footer.text == "MURTADD · Tunis Al-Murtadd"

    e_neutral = neutral_embed("Info", locale="ar")
    assert e_neutral.color is not None and e_neutral.color.value == COLOR_CHARCOAL_INT
    assert e_neutral.footer.text is not None and "تونس" in e_neutral.footer.text

    assert success_embed("OK").color is not None
    assert warning_embed("Warn").color is not None
    assert error_embed("Err").color is not None
    assert info_embed("Meta").color is not None


async def test_confirm_and_paginator_views_initialize() -> None:
    confirm = ConfirmView(author_id=123, locale="fr")
    assert confirm.confirm_button.label == "Confirmer"
    assert confirm.cancel_button.label == "Annuler"

    pages = [crimson_embed("P1"), neutral_embed("P2")]
    paginator = PaginatorView(pages, author_id=123, locale="en")
    assert paginator.prev_button.disabled is True
    assert paginator.next_button.disabled is False
    assert "Page 1 of 2" in (paginator.current_embed.footer.text or "")


async def test_all_extensions_load_cleanly(test_settings: object, db_manager: object) -> None:
    from bot.main import INITIAL_EXTENSIONS, create_bot

    bot = create_bot(settings=test_settings, db_manager=db_manager)  # type: ignore[arg-type]
    for ext in INITIAL_EXTENSIONS:
        await bot.load_extension(ext)
    loaded = set(bot.extensions.keys())
    assert set(INITIAL_EXTENSIONS).issubset(loaded)
    command_names = {cmd.name for cmd in bot.tree.get_commands()}
    for expected in ("ping", "welcome", "verify", "logging", "warn", "ban", "tempban", "automod"):
        assert expected in command_names
    await bot.close()
