"""The "pick sheets to view as images" dropdown posted under a scout report."""

import logging
import os
import tempfile
from typing import Any, FrozenSet, List, Optional, Sequence, Tuple

import discord

from sheet_render import SHEET_NAMES, TEAM_FINDER, TEAM_FINDER_NOTE, RenderError, SheetRender, SheetRenderer

logger = logging.getLogger("scout.menu")

MENU_TIMEOUT = 300  # seconds the menu keeps working
MAX_FILES_PER_MESSAGE = 10
MAX_PNG_BYTES = 9 * 1024 * 1024  # stay under Discord's 10 MiB per-file design target
WIDE_NOTE = "This sheet is wide — download the Excel report for best readability."


class SheetSelect(discord.ui.Select):
    def __init__(self):
        super().__init__(
            placeholder="Choose sheets to view as images",
            min_values=1,
            max_values=len(SHEET_NAMES),
            options=[discord.SelectOption(label=name, value=name) for name in SHEET_NAMES],
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.view.on_select(interaction, list(self.values))


class SheetSelectView(discord.ui.View):
    def __init__(self, xlsx_path: str, renderer: SheetRenderer, allowed_user_ids: FrozenSet[int],
                 *, timeout: float = MENU_TIMEOUT, requester_id: Optional[int] = None):
        super().__init__(timeout=timeout)
        self.xlsx_path = xlsx_path
        self.renderer = renderer
        self.allowed_user_ids = frozenset(allowed_user_ids)
        self.requester_id = requester_id  # who ran the scout: may use this menu without being an owner
        self.message: Optional[Any] = None  # set by the poster, so on_timeout can grey the menu out
        self.select = SheetSelect()
        self.add_item(self.select)
        self._no_mentions = discord.AllowedMentions.none()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id in self.allowed_user_ids or (
                self.requester_id is not None and interaction.user.id == self.requester_id):
            return True
        await interaction.response.send_message("Not authorised.", ephemeral=True)
        return False

    async def on_timeout(self) -> None:
        self.select.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException as e:
                logger.warning("could not disable expired sheet menu: %s", type(e).__name__)

    async def on_select(self, interaction: discord.Interaction, names: Sequence[str]) -> None:
        await interaction.response.defer(thinking=True)
        wanted = set(names)
        for name in SHEET_NAMES:  # fixed workbook order, whatever order the user clicked in
            if name in wanted:
                await self._send_sheet(interaction, name)

    async def _send_sheet(self, interaction: discord.Interaction, name: str) -> None:
        try:
            with tempfile.TemporaryDirectory(prefix="scout_png_") as out_dir:
                rendered = await self.renderer.render(self.xlsx_path, name, out_dir)
                await self._post_pages(interaction, name, rendered)
        except RenderError as e:
            await self._say(interaction, f"Could not render **{name}**: {e}")
        except discord.HTTPException as e:
            logger.warning("could not post sheet images: %s", type(e).__name__)
        except Exception as e:
            logger.exception("unexpected error rendering a sheet (%s)", type(e).__name__)
            await self._say(interaction, f"Could not render **{name}** (unexpected error).")

    async def _say(self, interaction: discord.Interaction, text: str) -> None:
        try:
            await interaction.followup.send(text, allowed_mentions=self._no_mentions)
        except discord.HTTPException as e:
            logger.warning("followup failed: %s", type(e).__name__)

    async def _post_pages(self, interaction: discord.Interaction, name: str, rendered: SheetRender) -> None:
        header, paths = describe_pages(name, rendered)
        if not paths:
            await interaction.followup.send(header, allowed_mentions=self._no_mentions)
            return
        for start in range(0, len(paths), MAX_FILES_PER_MESSAGE):
            chunk = paths[start:start + MAX_FILES_PER_MESSAGE]
            content = header if start == 0 else f"**{name}** (continued)"
            files = [discord.File(p) for p in chunk]
            try:
                await interaction.followup.send(content, files=files, allowed_mentions=self._no_mentions)
            finally:
                for f in files:
                    f.close()  # never leave handles open, whatever happened inside send()


def describe_pages(name: str, rendered: SheetRender) -> Tuple[str, List[str]]:
    """(message text, the pages small enough to upload) for one rendered sheet."""
    paths: List[str] = []
    skipped = 0
    for p in rendered.pngs:
        if os.path.getsize(p) > MAX_PNG_BYTES:
            skipped += 1
        else:
            paths.append(p)

    notes = []
    if rendered.truncated:
        notes.append(f"Showing the first {len(rendered.pngs)} pages; see the Excel report for the rest.")
    if skipped:
        notes.append(f"{skipped} page(s) were too large to upload.")
    if rendered.wide:
        notes.append(WIDE_NOTE)
    if name == TEAM_FINDER:
        notes.append(TEAM_FINDER_NOTE)
    return f"**{name}**" + ("\n" + " ".join(notes) if notes else ""), paths


def make_sheet_menu(xlsx_path: str, *, renderer: SheetRenderer, allowed_user_ids: FrozenSet[int],
                    requester_id: Optional[int] = None) -> Optional[SheetSelectView]:
    """The dropdown for a finished report, or None when the workbook is not on disk."""
    if not xlsx_path or not os.path.isfile(xlsx_path):
        return None
    return SheetSelectView(xlsx_path, renderer, allowed_user_ids, requester_id=requester_id)
