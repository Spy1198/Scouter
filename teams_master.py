"""One private spreadsheet of every team the scouts found: teams_library/teams_master.xlsx (teams_library/ is gitignored).

add_report() reads the "Team Finder" sheet of a scout report and adds one row per team; a team already there (same
format, same six species, same scouted player) is updated instead of repeated. The report file is only read."""
from __future__ import annotations

import datetime
import os
import re
from typing import Any, Dict, List, Optional, Tuple

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

SHEET_NAME = "Team Finder"
MASTER_NAME = "teams_master.xlsx"
HEADS = ["added", "scouted player", "format", "players", "alts", "games", "W-L", "mon 1", "mon 2", "mon 3", "mon 4",
         "mon 5", "mon 6", "paste (importable)", "filled in / EV evidence", "revealed only", "leads / Tera",
         "library match", "report"]
WIDTHS = [11, 16, 14, 16, 18, 7, 9, 13, 13, 13, 13, 13, 13, 50, 50, 40, 22, 40, 34]
_CELL_LIMIT = 32000
SURE_SHEET = "95% sure"
SURE_MIN = 95.0
SURE_HEADS = ["scouted player", "format", "games", "W-L", "mon 1", "mon 2", "mon 3", "mon 4", "mon 5", "mon 6",
              "% EVs + nature pinned", "paste (importable)", "report"]
SURE_WIDTHS = [16, 14, 7, 9, 13, 13, 13, 13, 13, 13, 12, 60, 34]


def ev_certainty(evidence: Any) -> float:
    """Percent of a team's 42 EV and nature slots (six Pokemon x six EV stats + a nature) that the evidence pins: an EV
    stat whose proven range is at most 8 wide (one stat point at level 100), a nature not marked "typical" or guessed.
    A replay bounds EVs and almost never proves a nature, so a team reaching 95% is rare."""
    text = str(evidence or "")
    ranges = re.findall(r"feasible (\d+)-(\d+)", text)
    if not ranges:
        return 0.0
    pinned = sum(1 for a, b in ranges if int(b) - int(a) <= 8)
    unproven_natures = len(re.findall(r"nature: (?:typical|library guess)", text))
    return round(100.0 * (pinned + max(0, 6 - unproven_natures)) / 42, 1)


def _key(player: str, fmt: str, species: List[str]) -> Tuple[str, str, Tuple[str, ...]]:
    return (re.sub(r"\W", "", player.lower()), fmt, tuple(sorted(re.sub(r"\W", "", s.lower()) for s in species if s)))


def read_rows(report: str) -> List[Dict[str, Any]]:
    """The Team Finder rows of a report as {header: value}; [] when it has no such sheet."""
    wb = openpyxl.load_workbook(report, read_only=True, data_only=True)
    try:
        if SHEET_NAME not in wb.sheetnames:
            return []
        rows = wb[SHEET_NAME].iter_rows(values_only=True)
        head = [str(v or "").strip() for v in next(rows, ())]
        return [dict(zip(head, r)) for r in rows if any(v is not None for v in r)]
    finally:
        wb.close()


def _sure_sheet(wb: "openpyxl.Workbook", rows: List[List[Any]]) -> None:
    """A second sheet: the teams whose EV spreads and natures are 95%+ pinned by the evidence, with that percentage."""
    sure = []
    for v in rows:
        share = ev_certainty(v[14])
        if share >= SURE_MIN:
            sure.append((share, v))
    ws = wb.create_sheet(SURE_SHEET)
    ws.append(SURE_HEADS)
    for col, (head, width) in enumerate(zip(SURE_HEADS, SURE_WIDTHS), 1):
        cell = ws.cell(row=1, column=col)
        cell.font = Font(bold=True, color="FFFFFFFF")
        cell.fill = PatternFill("solid", fgColor="FF548235")
        ws.column_dimensions[get_column_letter(col)].width = width
    wrap = Alignment(vertical="top", wrap_text=True)
    for share, v in sorted(sure, key=lambda t: (-t[0], -(t[1][5] or 0), str(t[1][1]).lower())):
        ws.append([v[1], v[2], v[5], v[6]] + list(v[7:13]) + [share, str(v[13] or "")[:_CELL_LIMIT], v[18]])
        for cell in ws[ws.max_row]:
            cell.alignment = wrap
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions


def add_report(report: str, player: str, fmt: str, folder: str, today: Optional[str] = None) -> Tuple[int, int]:
    """(new teams, updated teams). Creates folder/teams_master.xlsx when it is not there yet."""
    path = os.path.join(folder, MASTER_NAME)
    existing: Dict[Tuple, List[Any]] = {}
    if os.path.exists(path):
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            for r in list(wb.active.iter_rows(values_only=True))[1:]:
                if r and r[0]:
                    existing[_key(str(r[1] or ""), str(r[2] or ""), [str(x or "") for x in r[7:13]])] = list(r)
        finally:
            wb.close()
    today = today or datetime.date.today().isoformat()
    new = updated = 0
    for row in read_rows(report):
        species = [str(row.get(f"mon {i}") or "") for i in range(1, 7)]
        paste = row.get("paste (importable)") or row.get("paste (inferred)") or ""
        paste = "" if str(paste).startswith("(") else paste        # "(only 4 species seen)" and the like is not a team
        values = [today, player, fmt, row.get("players"), row.get("alts"), row.get("games"), row.get("W-L")] + species + [
            paste, row.get("filled in / EV evidence"), row.get("revealed only"), row.get("leads / Tera"),
            row.get("library match"), os.path.basename(report)]
        key = _key(player, fmt, species)
        if key in existing:
            old = existing[key]
            # a re-scout that saw fewer games has less evidence: the richer row stays
            if (values[5] or 0) < (old[5] or 0):
                continue
            updated += 1
            values[0] = old[0]
        else:
            new += 1
        existing[key] = values
    os.makedirs(folder, exist_ok=True)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Teams"
    ws.append(HEADS)
    for col, (head, width) in enumerate(zip(HEADS, WIDTHS), 1):
        cell = ws.cell(row=1, column=col)
        cell.font = Font(bold=True, color="FFFFFFFF")
        cell.fill = PatternFill("solid", fgColor="FF305496")
        ws.column_dimensions[get_column_letter(col)].width = width
    wrap = Alignment(vertical="top", wrap_text=True)
    for values in sorted(existing.values(), key=lambda v: (str(v[1]).lower(), str(v[2]), -(v[5] or 0))):
        ws.append([v[:_CELL_LIMIT] if isinstance(v, str) else v for v in values])
        for cell in ws[ws.max_row]:
            cell.alignment = wrap
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    _sure_sheet(wb, list(existing.values()))
    tmp = path + ".tmp"
    wb.save(tmp)
    os.replace(tmp, path)
    return new, updated
