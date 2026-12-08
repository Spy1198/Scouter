"""Renders one sheet of a scouting workbook to PNG pages (no Discord imports).

xlsx -> single-sheet xlsx (other sheets deleted in place, landscape, fit to one page wide)
     -> PDF (LibreOffice headless, its own throw-away profile, with a timeout)
     -> PNG pages (pdftoppm -r 150) -> Pillow cap at 1600 px wide.

copy_worksheet() is deliberately not used: it cannot copy between workbooks and drops images. Deleting
the other sheets in place keeps the embedded sprites. All external tools run as argv lists, never via a shell.
"""

import asyncio
import logging
import os
import re
import shutil
import signal
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import openpyxl
from openpyxl.worksheet.properties import PageSetupProperties
from PIL import Image

logger = logging.getLogger("scout.render")

# Same names and order as excel_writer.SHEET_BUILDERS, then the Team Finder (a test guards against drift).
SHEET_NAMES: Tuple[str, ...] = (
    "Player Resume",
    "Replay Summary",
    "Replay Links",
    "Teams Used",
    "Teams Details",
    "Opponent Teams Details",
    "Player Usage Stats",
    "Opponent Usage Stats",
    "Unconfirmed",
    "Team Finder",
)

TEAM_FINDER = "Team Finder"
TEAM_FINDER_NOTE = ("Items, abilities and moves were seen in replays. \"EVs (est.)\" are estimates, not exact; "
                    "full pastes and ranges are in the Excel report.")
_MON_WIDTH = 17          # characters
_SPRITE_ROOM = 48.0      # points above the text for the sprite

DPI = 150
MAX_WIDTH = 1600
MAX_PAGES = 10  # one Discord message holds at most 10 attachments
# Long, repetitive sheets get a smaller page cap in the menu (the Excel report has the rest).
SHEET_PAGE_CAPS = {"Unconfirmed": 2}
WIDE_COLUMNS = 15  # sheets wider than this are flagged as hard to read as an image
CONVERT_TIMEOUT = 120  # seconds per LibreOffice conversion
PDFTOPPM_TIMEOUT = 60


class RenderError(Exception):
    """Rendering failed. The message is safe to show to users (no paths, no tool output)."""


@dataclass(frozen=True)
class SheetRender:
    pngs: Tuple[str, ...]
    truncated: bool  # the sheet has more pages than were rendered
    wide: bool  # more than WIDE_COLUMNS columns: may be illegible at this width


def _child_env() -> Dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith("SCOUT_")}


def _kill_group(proc: Any) -> None:
    """Kill the tool and everything it started (LibreOffice spawns soffice.bin as a child)."""
    pid = getattr(proc, "pid", None)
    if isinstance(pid, int) and pid > 0:
        try:
            pgid = os.getpgid(pid)
            if pgid != os.getpgrp():  # never signal our own process group
                os.killpg(pgid, signal.SIGKILL)
                return
        except OSError:
            pass
    try:
        proc.kill()
    except ProcessLookupError:
        pass


async def _run_tool(argv: List[str], timeout: float, spawn: Callable[..., Any], what: str) -> None:
    """Run one external tool to completion. Raises RenderError on spawn failure, timeout or non-zero exit."""
    proc = None
    try:
        proc = await spawn(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            env=_child_env(),
            start_new_session=True,  # own process group, so a timeout can kill the whole tree
        )
        try:
            await asyncio.wait_for(proc.wait(), timeout)
        except asyncio.TimeoutError:
            logger.warning("%s timed out after %ss", what, timeout)
            _kill_group(proc)
            await proc.wait()
            raise RenderError(f"{what} timed out.") from None
        if proc.returncode != 0:
            logger.warning("%s failed (exit code %s)", what, proc.returncode)
            raise RenderError(f"{what} failed.")
    except OSError as e:
        logger.warning("%s could not start: %s", what, type(e).__name__)
        raise RenderError(f"{what} is not available.") from None
    finally:
        if proc is not None and proc.returncode is None:
            _kill_group(proc)  # also covers cancellation


def _blocks(text: Any) -> Dict[str, List[str]]:
    """Species -> lines of its set in a paste / "revealed only" cell."""
    out = {}
    for block in str(text or "").split("\n\n"):
        lines = [x for x in block.split("\n") if x and not x.startswith("//")]
        if lines:
            out[lines[0].split(" @ ")[0].strip()] = lines
    return out


def _mon_text(species: str, revealed: List[str], paste: List[str]) -> str:
    item = revealed[0].split(" @ ", 1)[1] if revealed and " @ " in revealed[0] else "item ?"
    lines = [species, item]
    lines += [x[len("Ability: "):] for x in revealed if x.startswith("Ability: ")]
    lines += [f"Tera {x[len('Tera Type: '):]}" for x in revealed if x.startswith("Tera Type: ")]
    lines += [x for x in revealed if x.startswith("- ")]
    evs = next((x[len("EVs: "):] for x in paste if x.startswith("EVs: ")), "")
    if evs:
        lines.append(f"EVs (est.): {evs}")
    lines += [x for x in paste if x.endswith(" Nature")]
    return "\n".join(lines)


def layout_team_finder(ws) -> None:
    """For images only: the long paste cells cannot be shown whole, so each Pokemon's set goes under its sprite."""
    from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, OneCellAnchor
    from openpyxl.drawing.xdr import XDRPositiveSize2D
    from openpyxl.styles import Alignment, Font
    from openpyxl.utils import get_column_letter

    head = {str(c.value): c.column for c in ws[1] if c.value}
    mons = [head[f"mon {i}"] for i in range(1, 7) if f"mon {i}" in head]
    paste_col = head.get("paste (importable)") or head.get("paste (inferred)")
    revealed_col = head.get("revealed only")
    if not mons or not paste_col or not revealed_col:
        return
    for name, column in head.items():
        if name in ("players", "paste (importable)", "filled in / EV evidence", "paste (inferred)", "revealed only",
                    "library match"):
            ws.column_dimensions[get_column_letter(column)].hidden = True
    for column in mons:
        ws.column_dimensions[get_column_letter(column)].width = _MON_WIDTH
    for name, width in (("alts", 13), ("games", 8), ("W-L", 7), ("variants", 22)):
        if name in head:
            ws.column_dimensions[get_column_letter(head[name])].width = width
    for r in range(2, ws.max_row + 1):
        revealed = _blocks(ws.cell(row=r, column=revealed_col).value)
        paste = _blocks(ws.cell(row=r, column=paste_col).value)
        longest = 1
        for column in mons:
            cell = ws.cell(row=r, column=column)
            if not cell.value:
                continue
            species = str(cell.value)
            cell.value = _mon_text(species, revealed.get(species, []), paste.get(species, []))
            cell.font = Font(name="Calibri", size=8)
            cell.alignment = Alignment(horizontal="center", vertical="bottom", wrap_text=True)
            per_line = int(_MON_WIDTH * 1.15)
            longest = max(longest, sum(max(1, -(-len(x) // per_line)) for x in cell.value.split("\n")))
        ws.row_dimensions[r].height = min(409.0, _SPRITE_ROOM + longest * 11.0)
    for image in ws._images:                                    # sprites to the top of their (now taller) cells
        marker = getattr(image.anchor, "_from", None)
        if marker is None:
            continue
        offset = int((_MON_WIDTH * 7 + 5 - 48) / 2) * 9525
        image.anchor = OneCellAnchor(_from=AnchorMarker(col=marker.col, colOff=offset, row=marker.row, rowOff=2 * 9525),
                                     ext=XDRPositiveSize2D(48 * 9525, 48 * 9525))


def prepare_single_sheet(xlsx_path: str, sheet_name: str, out_path: str) -> int:
    """Write out_path = the workbook with only `sheet_name`, landscape and one page wide. Returns max_column.

    Blocking (openpyxl); call through asyncio.to_thread. The source file is never modified.
    """
    try:
        wb = openpyxl.load_workbook(xlsx_path)
    except FileNotFoundError:
        raise RenderError("The workbook file is no longer on the host.") from None
    except Exception as e:
        logger.warning("could not open workbook: %s", type(e).__name__)
        raise RenderError("The workbook could not be opened.") from None
    if sheet_name not in wb.sheetnames:
        raise RenderError(f"The workbook has no sheet named {sheet_name}.")
    for name in list(wb.sheetnames):
        if name != sheet_name:
            del wb[name]
    ws = wb[sheet_name]
    if sheet_name == TEAM_FINDER:
        layout_team_finder(ws)
        ws.print_title_rows = "1:1"
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0  # as many pages tall as needed
    ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    max_column = ws.max_column
    wb.save(out_path)
    return max_column


async def convert_to_pdf(
    xlsx_path: str,
    out_dir: str,
    *,
    soffice: str = "soffice",
    timeout: float = CONVERT_TIMEOUT,
    spawn: Optional[Callable[..., Any]] = None,
) -> str:
    """LibreOffice headless xlsx -> PDF with a fresh profile per conversion. Returns the PDF path."""
    spawn = spawn or asyncio.create_subprocess_exec
    with tempfile.TemporaryDirectory(prefix="lo_profile_") as profile_dir:
        argv = [
            soffice,
            f"-env:UserInstallation={Path(profile_dir).as_uri()}",
            "--headless",
            "--infilter=Calc MS Excel 2007 XML",
            "--convert-to", "pdf",
            "--outdir", out_dir,
            xlsx_path,
        ]
        await _run_tool(argv, timeout, spawn, "LibreOffice conversion")
    pdf_path = os.path.join(out_dir, os.path.splitext(os.path.basename(xlsx_path))[0] + ".pdf")
    if not os.path.isfile(pdf_path):
        raise RenderError("LibreOffice conversion produced no PDF.")
    return pdf_path


def _page_number(path: str) -> int:
    m = re.search(r"-(\d+)\.png$", path)
    return int(m.group(1)) if m else 0


async def pdf_to_pngs(
    pdf_path: str,
    out_dir: str,
    *,
    pdftoppm: str = "pdftoppm",
    dpi: int = DPI,
    max_pages: int = MAX_PAGES,
    timeout: float = PDFTOPPM_TIMEOUT,
    spawn: Optional[Callable[..., Any]] = None,
) -> Tuple[List[str], bool]:
    """pdftoppm -r <dpi> -png. Renders one page more than max_pages so truncation can be detected.

    Returns (png paths in page order, at most max_pages; truncated).
    """
    spawn = spawn or asyncio.create_subprocess_exec
    os.makedirs(out_dir, exist_ok=True)
    prefix = os.path.join(out_dir, "page")
    argv = [pdftoppm, "-r", str(dpi), "-f", "1", "-l", str(max_pages + 1), "-png", pdf_path, prefix]
    await _run_tool(argv, timeout, spawn, "PDF to PNG conversion")
    pngs = sorted((str(p) for p in Path(out_dir).glob("page-*.png")), key=_page_number)
    if not pngs:
        raise RenderError("The sheet produced no pages.")
    return pngs[:max_pages], len(pngs) > max_pages


def cap_width(png_path: str, max_width: int = MAX_WIDTH) -> Tuple[int, int]:
    """Scale the PNG down to max_width (aspect preserved) if it is wider. Blocking (Pillow)."""
    with Image.open(png_path) as im:
        width, height = im.size
        if width <= max_width:
            return width, height
        new_height = max(1, round(height * max_width / width))
        resized = im.resize((max_width, new_height), Image.Resampling.LANCZOS)
    resized.save(png_path, optimize=True)
    return max_width, new_height


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "sheet"


class SheetRenderer:
    """Renders sheets one at a time (a lock serialises the heavy work: openpyxl load plus LibreOffice)."""

    def __init__(
        self,
        *,
        soffice: str = "soffice",
        pdftoppm: str = "pdftoppm",
        dpi: int = DPI,
        max_width: int = MAX_WIDTH,
        max_pages: int = MAX_PAGES,
        convert_timeout: float = CONVERT_TIMEOUT,
        pdftoppm_timeout: float = PDFTOPPM_TIMEOUT,
        spawn: Optional[Callable[..., Any]] = None,
    ):
        self.soffice, self.pdftoppm = soffice, pdftoppm
        self.dpi, self.max_width, self.max_pages = dpi, max_width, max_pages
        self.convert_timeout, self.pdftoppm_timeout = convert_timeout, pdftoppm_timeout
        self.spawn = spawn
        self._lock = asyncio.Lock()

    async def render(self, xlsx_path: str, sheet_name: str, out_dir: str) -> SheetRender:
        """Render `sheet_name` into PNG files inside out_dir (the caller owns and cleans out_dir)."""
        if sheet_name not in SHEET_NAMES:
            raise RenderError("Unknown sheet.")
        if not xlsx_path or not os.path.isfile(xlsx_path):
            raise RenderError("The workbook file is no longer on the host.")
        async with self._lock:
            with tempfile.TemporaryDirectory(prefix="scout_render_") as work:
                prepared = os.path.join(work, "prepared.xlsx")
                max_column = await asyncio.to_thread(prepare_single_sheet, xlsx_path, sheet_name, prepared)
                pdf = await convert_to_pdf(prepared, work, soffice=self.soffice,
                                           timeout=self.convert_timeout, spawn=self.spawn)
                page_cap = min(self.max_pages, SHEET_PAGE_CAPS.get(sheet_name, self.max_pages))
                pages, truncated = await pdf_to_pngs(
                    pdf, os.path.join(work, "png"), pdftoppm=self.pdftoppm, dpi=self.dpi,
                    max_pages=page_cap, timeout=self.pdftoppm_timeout, spawn=self.spawn)
                final: List[str] = []
                for n, page in enumerate(pages, start=1):
                    await asyncio.to_thread(cap_width, page, self.max_width)
                    dest = os.path.join(out_dir, f"{_slug(sheet_name)}_{n}.png")
                    shutil.move(page, dest)
                    final.append(dest)
        return SheetRender(pngs=tuple(final), truncated=truncated, wide=max_column > WIDE_COLUMNS)
