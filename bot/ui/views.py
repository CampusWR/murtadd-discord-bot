"""Reusable interactive Discord views: confirmation dialogs and paginators."""

from __future__ import annotations

from collections.abc import Sequence

import discord

from core.i18n import translate


class ConfirmView(discord.ui.View):
    """Owner-restricted confirmation dialog for sensitive or destructive actions."""

    def __init__(
        self,
        *,
        author_id: int,
        locale: str = "en",
        timeout: float = 60.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self.author_id = author_id
        self.locale = locale
        self.confirmed: bool | None = None

        self.confirm_button.label = translate("common.confirm", locale=locale)
        self.cancel_button.label = translate("common.cancel", locale=locale)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                translate("common.unauthorized", locale=self.locale),
                ephemeral=True,
            )
            return False
        return True

    def _disable_all(self) -> None:
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.danger)
    async def confirm_button(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button[ConfirmView],
    ) -> None:
        self.confirmed = True
        self._disable_all()
        await interaction.response.edit_message(view=self)
        self.stop()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel_button(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button[ConfirmView],
    ) -> None:
        self.confirmed = False
        self._disable_all()
        await interaction.response.edit_message(view=self)
        self.stop()


class PaginatorView(discord.ui.View):
    """Clean owner-restricted embed paginator."""

    def __init__(
        self,
        pages: Sequence[discord.Embed],
        *,
        author_id: int,
        locale: str = "en",
        timeout: float = 120.0,
    ) -> None:
        super().__init__(timeout=timeout)
        if not pages:
            raise ValueError("PaginatorView requires at least one page.")
        self.pages = list(pages)
        self.author_id = author_id
        self.locale = locale
        self.index = 0
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        self.prev_button.label = translate("common.previous", locale=self.locale)
        self.next_button.label = translate("common.next", locale=self.locale)
        self.close_button.label = translate("common.close", locale=self.locale)
        self.prev_button.disabled = self.index <= 0
        self.next_button.disabled = self.index >= len(self.pages) - 1

    @property
    def current_embed(self) -> discord.Embed:
        embed = self.pages[self.index]
        footer = translate(
            "common.page_indicator",
            locale=self.locale,
            page=self.index + 1,
            total=len(self.pages),
        )
        base_footer = translate("common.footer", locale=self.locale)
        embed.set_footer(text=f"{base_footer} · {footer}")
        return embed

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                translate("common.unauthorized", locale=self.locale),
                ephemeral=True,
            )
            return False
        return True

    @discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary)
    async def prev_button(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button[PaginatorView],
    ) -> None:
        self.index = max(0, self.index - 1)
        self._sync_buttons()
        await interaction.response.edit_message(embed=self.current_embed, view=self)

    @discord.ui.button(label="Next", style=discord.ButtonStyle.secondary)
    async def next_button(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button[PaginatorView],
    ) -> None:
        self.index = min(len(self.pages) - 1, self.index + 1)
        self._sync_buttons()
        await interaction.response.edit_message(embed=self.current_embed, view=self)

    @discord.ui.button(label="Close", style=discord.ButtonStyle.danger)
    async def close_button(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button[PaginatorView],
    ) -> None:
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True
        await interaction.response.edit_message(view=self)
        self.stop()
