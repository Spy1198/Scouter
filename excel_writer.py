"""
Excel workbook generator for Pokémon Showdown / Smogon tournament scouting reports.
Generates styled .xlsx workbooks with embedded Pokémon sprites.
"""

import itertools
import logging
import os
import re

from alt_names import is_plausible_alt_name
from datetime import datetime
from typing import Any

import openpyxl
from openpyxl.drawing.image import Image as OpenpyxlImage
from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, OneCellAnchor
from openpyxl.drawing.xdr import XDRPositiveSize2D
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from sprites import get_sprite_path

logger = logging.getLogger("scout.excel")

# Header styling: dark fill, bold white text
HEADER_FILL = PatternFill(start_color="FF1F2937", end_color="FF1F2937", fill_type="solid")
HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFFFF")
HEADER_ALIGN = Alignment(horizontal="center", vertical="center", wrap_text=True)

# Row fills for match results in Replay Summary
WIN_FILL = PatternFill(start_color="FFD1E7DD", end_color="FFD1E7DD", fill_type="solid")
LOSS_FILL = PatternFill(start_color="FFF8D7DA", end_color="FFF8D7DA", fill_type="solid")
GREY_FILL = PatternFill(start_color="FFE2E3E5", end_color="FFE2E3E5", fill_type="solid")

# Stronger shade of the row tint, used on the winner's player cell
WIN_STRONG_FILL = PatternFill(start_color="FF8FD3AE", end_color="FF8FD3AE", fill_type="solid")
LOSS_STRONG_FILL = PatternFill(start_color="FFEFA1AB", end_color="FFEFA1AB", fill_type="solid")
GREY_STRONG_FILL = PatternFill(start_color="FFC4C7CB", end_color="FFC4C7CB", fill_type="solid")

# Blue "vs" cell
VS_FILL = PatternFill(start_color="FF2563EB", end_color="FF2563EB", fill_type="solid")
VS_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFFFF")

LEFT_WRAP_ALIGN = Alignment(horizontal="left", vertical="center", wrap_text=True)

# Label shown in the Tournament column when a game has no forum thread / round label
NO_FORUM_LABEL = "Ladder"

# Sprite cells: square image, row tall enough to hold it, column just wider than it.
# Every sheet with sprites (Replay Summary, Teams Used, both Teams Details, both Usage Stats) shares these.
SPRITE_PX = 60
SPRITE_ROW_HEIGHT = 48.0  # points (64 px)
SPRITE_COL_WIDTH = 8.6  # characters (~65 px)

# Uniform row heights (points) and cell borders for every sheet
HEADER_HEIGHT = 28.0
BODY_HEIGHT = 22.0
LINE_HEIGHT = 15.0  # one wrapped line of Calibri 11
MAX_TEXT_ROW_HEIGHT = 120.0
_BORDER_SIDE = Side(style="thin", color="FFBFC5CC")
CELL_BORDER = Border(left=_BORDER_SIDE, right=_BORDER_SIDE, top=_BORDER_SIDE, bottom=_BORDER_SIDE)
SPACER_WIDTH = 3.0  # empty separator columns between tables

# Hyperlink and body styling
HYPERLINK_FONT = Font(name="Calibri", size=11, color="FF0563C1", underline="single")
REGULAR_FONT = Font(name="Calibri", size=11)
BOLD_FONT = Font(name="Calibri", size=11, bold=True)
LEFT_ALIGN = Alignment(horizontal="left", vertical="center")
CENTER_ALIGN = Alignment(horizontal="center", vertical="center")

# Display mapping for replay match source provenance
SOURCE_DISPLAY_MAP = {
    "forum": "Forum",
    "search": "Showdown-only",
    "both": "Both",
}


def extract_species(mon: Any) -> str:
    """Extracts species string from a team member dict or string."""
    if isinstance(mon, dict):
        return str(mon.get("species") or mon.get("name") or "").strip()
    if isinstance(mon, str):
        return mon.strip()
    return ""


# Trailing status tags pattern: matches tags like [SUBS CLOSED], [SIGNUPS CLOSED], [OPEN], etc.
# at the end of the string, while keeping score brackets like [4-2] and round text like "Round 7".
STATUS_TAG_PATTERN = re.compile(
    r"\s*\[\s*(?:"
    r"(?:(?:SUB(?:S|MISSIONS?)?|SIGN[\s-]?UP(?:S)?|REGISTRATION(?:S)?)\s*[:\-–]?\s*)?(?:CLOSED|OPEN)"
    r"|(?:SUB(?:S|MISSIONS?)?|SIGN[\s-]?UP(?:S)?)"
    r"|IN\s+PROGRESS|COMPLETED|FINISHED|CANCELLED|ONGOING|ARCHIVED"
    r")\s*\]\s*$",
    re.IGNORECASE,
)


def clean_thread_title(title: str | None) -> str:
    """Cleans a forum thread title by stripping trailing status tags and collapsing whitespace.

    Keeps score brackets like [4-2] and round text like 'Round 7'.
    Strips trailing status tags like [SUBS CLOSED], [SIGNUPS CLOSED], [OPEN].
    Collapses internal whitespace and strips leading/trailing whitespace.
    """
    if not title:
        return ""
    text = str(title).strip()
    if not text:
        return ""

    while True:
        new_text = STATUS_TAG_PATTERN.sub("", text).rstrip()
        if new_text == text:
            break
        text = new_text

    return re.sub(r"\s+", " ", text).strip()


def get_forum_label(record: dict) -> tuple[str, str]:
    """Returns (display_text, url) for the Tournament/Week column.

    Shows the cleaned thread_title (falling back to round_label, then 'Ladder').
    Hyperlinked to post_url (falling back to replay_url).
    """
    raw_title = record.get("thread_title")
    cleaned_title = clean_thread_title(raw_title) if raw_title else ""

    if cleaned_title:
        label = cleaned_title
    elif record.get("round_label") and str(record.get("round_label")).strip():
        label = str(record.get("round_label")).strip()
    else:
        label = NO_FORUM_LABEL

    post_url = record.get("post_url")
    replay_url = record.get("replay_url", "")
    url = post_url or replay_url

    return label, url


def format_date_display(raw: Any) -> str:
    """'2026-11-08' -> 'Nov 08, 2026'. Unparseable or empty values are returned as-is (empty -> '')."""
    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        return datetime.strptime(text[:10], "%Y-%m-%d").strftime("%b %d, %Y")
    except ValueError:
        return text


def get_replay_url(m: dict) -> str:
    """Replay URL of a match, built from replay_id when replay_url is missing ('' if neither)."""
    return m.get("replay_url") or (
        f"https://replay.pokemonshowdown.com/{m.get('replay_id')}" if m.get("replay_id") else ""
    )


def result_fills(result: str) -> tuple[PatternFill, PatternFill]:
    """(row tint, stronger winner-cell tint) for WIN / LOSS; grey for TIE / UNKNOWN / anything else."""
    res = (result or "").upper()
    if res == "WIN":
        return WIN_FILL, WIN_STRONG_FILL
    if res == "LOSS":
        return LOSS_FILL, LOSS_STRONG_FILL
    return GREY_FILL, GREY_STRONG_FILL


def link_cell(cell, url: str | None) -> None:
    """Hyperlinks the cell (blue underlined) when there is a URL; otherwise leaves it untouched."""
    if url:
        cell.hyperlink = url
        cell.font = HYPERLINK_FONT


def sort_matches_newest_first(matches: list[dict]) -> list[dict]:
    """Sorts matches descending by date/uploadtime (newest first)."""
    def sort_key(m: dict):
        ut = m.get("uploadtime")
        try:
            if ut is not None and int(ut) > 0:
                return (int(ut), str(m.get("date") or ""))
        except (ValueError, TypeError):
            pass
        return (0, str(m.get("date") or ""))

    return sorted(matches, key=sort_key, reverse=True)


def _centered_anchor(ws, cell_coord: str):
    """OneCellAnchor that centres a SPRITE_PX image in the cell, or the plain coordinate if sizes are unknown."""
    cell = ws[cell_coord]
    col_dim = ws.column_dimensions.get(get_column_letter(cell.column))
    row_dim = ws.row_dimensions.get(cell.row)
    col_w = getattr(col_dim, "width", None)
    row_h = getattr(row_dim, "height", None)
    if not col_w or not row_h:
        return cell_coord
    col_px = col_w * 7 + 5
    row_px = row_h * 96 / 72
    off_x = max(0, int((col_px - SPRITE_PX) / 2)) * 9525
    off_y = max(0, int((row_px - SPRITE_PX) / 2)) * 9525
    marker = AnchorMarker(col=cell.column - 1, colOff=off_x, row=cell.row - 1, rowOff=off_y)
    return OneCellAnchor(_from=marker, ext=XDRPositiveSize2D(SPRITE_PX * 9525, SPRITE_PX * 9525))


def embed_sprite(ws, species: str, cell_coord: str) -> None:
    """Attempts to download/fetch sprite and embed it (centred) into the worksheet cell."""
    if not species:
        return
    try:
        path = get_sprite_path(species)
        if path and os.path.exists(path):
            img = OpenpyxlImage(path)
            img.width = SPRITE_PX
            img.height = SPRITE_PX
            ws.add_image(img, _centered_anchor(ws, cell_coord))
    except Exception as exc:
        logger.warning("Failed to embed sprite for species %r at %s: %s", species, cell_coord, exc)


def style_header_row(ws, row_idx: int, col_start: int, col_end: int) -> None:
    """Applies dark fill and bold white text across header cells."""
    ws.row_dimensions[row_idx].height = HEADER_HEIGHT
    for c in range(col_start, col_end + 1):
        cell = ws.cell(row=row_idx, column=c)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = HEADER_ALIGN


def wrapped_row_height(texts_and_widths) -> float:
    """Row height (points) that fits the longest wrapped text; texts_and_widths = [(text, column width), ...]."""
    lines = 1
    for text, width in texts_and_widths:
        if not text:
            continue
        per_line = max(1, int(width * 0.78))
        n = sum(max(1, -(-len(part) // per_line)) for part in str(text).split("\n"))
        lines = max(lines, n)
    return min(MAX_TEXT_ROW_HEIGHT, max(BODY_HEIGHT, lines * LINE_HEIGHT + 7))


def apply_borders(ws) -> None:
    """Thin border on every cell that has content or styling (blank spacer columns stay unbordered)."""
    for row in ws.iter_rows():
        for cell in row:
            if cell.value is not None or cell.has_style:
                cell.border = CELL_BORDER


def build_player_resume(ws, results: dict) -> None:
    """Sheet 1: Player Resume."""
    headers = [
        "Primary User",
        "Tier",
        "Scouted Alts",
        "Showdown Names Used",
        "Total Games",
        "Wins",
        "Losses",
        "Unknown",
        "Win %",
        "Showdown-only",
        "Ties",
    ]

    for col_idx, header in enumerate(headers, start=1):
        ws.cell(row=1, column=col_idx, value=header)
    style_header_row(ws, 1, 1, len(headers))

    target_player = results.get("target_player") or ""
    tier = results.get("format") or ""
    alts = results.get("scouted_alts") or []
    tags = {c.get("name"): c["counted"] for c in results.get("alt_candidates") or [] if c.get("counted")}
    tags.update({o.get("name"): o.get("label") or "inferred (guard override)" for o in results.get("guard_overrides") or []})
    if isinstance(alts, list):
        formatted_alts = []
        for a in alts:
            if not is_plausible_alt_name(a.get("name", "") if isinstance(a, dict) else str(a)):
                continue  # never display score/percentage junk as an alt
            if isinstance(a, dict):
                name = a.get("name", "")
                if a.get("source") == "user":
                    formatted_alts.append(f"{name} (user-asserted)")
                else:
                    formatted_alts.append(str(name))
            else:
                formatted_alts.append(str(a))
            name = a.get("name", "") if isinstance(a, dict) else str(a)
            if name in tags:
                formatted_alts[-1] = f"{name} [{tags[name]}]"
        alts_str = ", ".join(formatted_alts)
    else:
        alts_str = str(alts)
    sd_names = results.get("showdown_names_used") or []
    sd_names_str = ", ".join(str(n) for n in sd_names) if isinstance(sd_names, list) else str(sd_names)

    stats = results.get("stats") or {}
    confirmed = results.get("confirmed") or []
    unconfirmed = results.get("unconfirmed") or []

    total_games = stats.get("total_games")
    if total_games is None:
        total_games = len(confirmed)

    wins = stats.get("wins")
    if wins is None:
        wins = sum(1 for m in confirmed if (m.get("result") or "").upper() == "WIN")

    losses = stats.get("losses")
    if losses is None:
        losses = sum(1 for m in confirmed if (m.get("result") or "").upper() == "LOSS")

    unknown = stats.get("unknown")
    if unknown is None:
        unknown = sum(1 for m in unconfirmed if (m.get("result") or "").upper() == "UNKNOWN")

    win_pct_str = f"{(wins / total_games * 100):.1f}%" if total_games > 0 else "0.0%"

    ties = stats.get("ties")
    if ties is None:
        ties = sum(1 for m in confirmed if (m.get("result") or "").upper() == "TIE")

    showdown_only = stats.get("showdown_only")
    if showdown_only is None:
        showdown_only = sum(1 for m in confirmed if m.get("source") == "search")

    row_data = [
        target_player,
        tier,
        alts_str,
        sd_names_str,
        total_games,
        wins,
        losses,
        unknown,
        win_pct_str,
        showdown_only,
        ties,
    ]

    for col_idx, val in enumerate(row_data, start=1):
        cell = ws.cell(row=2, column=col_idx, value=val)
        cell.font = REGULAR_FONT
        if col_idx in (2, 5, 6, 7, 8, 9, 10, 11):
            cell.alignment = CENTER_ALIGN
        else:
            cell.alignment = LEFT_WRAP_ALIGN

    col_widths = {
        "A": 18,
        "B": 12,
        "C": 25,
        "D": 25,
        "E": 14,
        "F": 10,
        "G": 10,
        "H": 10,
        "I": 12,
        "J": 16,
        "K": 8,
    }
    for col_letter, width in col_widths.items():
        ws.column_dimensions[col_letter].width = width
    ws.row_dimensions[2].height = wrapped_row_height(
        [(target_player, col_widths["A"]), (alts_str, col_widths["C"]), (sd_names_str, col_widths["D"])])
    _candidate_blocks(ws, results.get("alt_candidates") or [], 4)


def _candidate_blocks(ws, candidates, row: int) -> None:
    """Below the resume row: names promoted or left out by the forum pairing rule (alt_teammatch). Team overlap is
    shown for information. A name that plays against the target can never be its alt, so it is only counted."""
    opponents = [c for c in candidates if c.get("why") == "plays against the target"]
    candidates = [c for c in candidates if c not in opponents]
    blocks = (
        ("Promoted alts: inferred (forum pairing)",
         [c for c in candidates if c.get("promoted") and c.get("label") != "inferred (poster and result)"]),
        ("Promoted alts: inferred (poster and result)",
         [c for c in candidates if c.get("promoted") and c.get("label") == "inferred (poster and result)"]),
        ("Probable alts (not counted)", [c for c in candidates if not c.get("promoted") and not c.get("counted")]),
        ("Probable alts counted on request: probable alt (unconfirmed)",
         [c for c in candidates if not c.get("promoted") and c.get("counted")]),
    )
    headers = ["Name", "Games", "Threads", "Best overlap", "Teams >= 4/6", "Pairing replays", "Why not promoted"]
    for title, found in blocks:
        if not found:
            continue
        ws.cell(row=row, column=1, value=title).font = BOLD_FONT
        for col, header in enumerate(headers, start=1):
            ws.cell(row=row + 1, column=col, value=header)
        style_header_row(ws, row + 1, 1, len(headers) + 4)
        ws.merge_cells(start_row=row + 1, start_column=7, end_row=row + 1, end_column=11)   # the reason is a sentence
        for i, c in enumerate(found, start=row + 2):
            na = lambda v, fmt="{}": "n/a" if v is None else fmt.format(v)  # noqa: E731  (not computed)
            values = [c["name"], c["games"], na(c.get("threads")), na(c.get("best"), "{}/6"), na(c.get("teams4")),
                      na(c.get("evidence")), c["why"]]
            for col, value in enumerate(values, start=1):
                cell = ws.cell(row=i, column=col, value=value)
                cell.font = REGULAR_FONT
                cell.alignment = LEFT_WRAP_ALIGN if col in (1, 7) else CENTER_ALIGN
            ws.merge_cells(start_row=i, start_column=7, end_row=i, end_column=11)
        row += len(found) + 3
    if opponents:
        n = len(opponents)
        ws.cell(row=row, column=1, value=f"{n} more name{'s' if n > 1 else ''} not listed: "
                f"{'they play' if n > 1 else 'it plays'} against this player.").font = REGULAR_FONT


def build_replay_summary(ws, results: dict) -> None:
    """Sheet 2: Replay Summary (newest first).

    Columns: 1 Date | 2 Tournament | 3-8 Scouted Team | 9 Player | 10 vs | 11 Opponent
             | 12-17 Opponent Team | 18 Turns | 19 Why it counts (hidden) | 20 Source (hidden)
    """
    last_col = 20
    ws.cell(row=1, column=1, value="Date")
    ws.cell(row=1, column=2, value="Tournament")
    ws.cell(row=1, column=3, value="Scouted Team")
    ws.merge_cells(start_row=1, start_column=3, end_row=1, end_column=8)
    ws.cell(row=1, column=9, value="Player")
    ws.cell(row=1, column=10, value="vs")
    ws.cell(row=1, column=11, value="Opponent")
    ws.cell(row=1, column=12, value="Opponent Team")
    ws.merge_cells(start_row=1, start_column=12, end_row=1, end_column=17)
    ws.cell(row=1, column=18, value="Turns")
    ws.cell(row=1, column=19, value="Why it counts")
    ws.cell(row=1, column=20, value="Source")

    style_header_row(ws, 1, 1, last_col)

    for c in [*range(3, 9), *range(12, 18)]:
        ws.column_dimensions[get_column_letter(c)].width = SPRITE_COL_WIDTH

    fixed_widths = {
        1: 13.0,
        2: 30.0,
        9: 16.0,
        10: 5.0,
        11: 16.0,
        18: 8.0,
        19: 60.0,
        20: 16.0,
    }
    for col_num, width in fixed_widths.items():
        ws.column_dimensions[get_column_letter(col_num)].width = width

    # Kept for filtering/auditing, hidden from the visible layout (and from rendered PNGs)
    ws.column_dimensions["S"].hidden = True
    ws.column_dimensions["T"].hidden = True

    confirmed = sort_matches_newest_first(results.get("confirmed") or [])

    for idx, m in enumerate(confirmed):
        r = idx + 2
        ws.row_dimensions[r].height = SPRITE_ROW_HEIGHT

        res_upper = (m.get("result") or "").upper()
        row_fill, strong_fill = result_fills(res_upper)

        for c in range(1, last_col + 1):
            cell = ws.cell(row=r, column=c)
            cell.fill = row_fill
            cell.font = REGULAR_FONT
            cell.alignment = CENTER_ALIGN if c in (1, 10, 18, 20) else LEFT_ALIGN

        # Col 1: Date, linked to the replay
        c1 = ws.cell(row=r, column=1, value=format_date_display(m.get("date")))
        link_cell(c1, get_replay_url(m))

        # Col 2: Tournament, linked to the forum post (replay as fallback)
        label, link = get_forum_label(m)
        c2 = ws.cell(row=r, column=2, value=label)
        c2.alignment = LEFT_WRAP_ALIGN  # long thread titles wrap instead of spilling over the sprites
        link_cell(c2, link)

        # Cols 3..8: Scouted Team sprites
        target_team = m.get("target_team") or m.get("p1_team") or []
        for slot in range(6):
            c_sprite = ws.cell(row=r, column=3 + slot, value=None)
            if slot < len(target_team):
                sp = extract_species(target_team[slot])
                if sp:
                    embed_sprite(ws, sp, c_sprite.coordinate)

        # Col 9: Player, Col 10: vs, Col 11: Opponent
        ws.cell(row=r, column=9, value=m.get("player", ""))
        c_vs = ws.cell(row=r, column=10, value="vs")
        c_vs.fill = VS_FILL
        c_vs.font = VS_FONT
        ws.cell(row=r, column=11, value=m.get("opponent", ""))

        # Winner's player cell gets the stronger shade (nobody on TIE / UNKNOWN)
        if res_upper == "WIN":
            winner_cell = ws.cell(row=r, column=9)
        elif res_upper == "LOSS":
            winner_cell = ws.cell(row=r, column=11)
        else:
            winner_cell = None
        if winner_cell is not None:
            winner_cell.fill = strong_fill
            winner_cell.font = Font(name="Calibri", size=11, bold=True)

        # Cols 12..17: Opponent Team sprites
        opponent_team = m.get("opponent_team") or m.get("p2_team") or []
        for slot in range(6):
            c_sprite = ws.cell(row=r, column=12 + slot, value=None)
            if slot < len(opponent_team):
                sp = extract_species(opponent_team[slot])
                if sp:
                    embed_sprite(ws, sp, c_sprite.coordinate)

        # Col 18: Turns
        ws.cell(row=r, column=18, value=m.get("turn_count", ""))

        # Col 19: Why it counts (hidden)
        c19 = ws.cell(row=r, column=19, value=m.get("why_it_counts", ""))
        link_cell(c19, m.get("post_url"))

        # Col 20: Source (hidden)
        raw_source = m.get("source")
        display_source = SOURCE_DISPLAY_MAP.get(raw_source, raw_source if raw_source is not None else "")
        ws.cell(row=r, column=20, value=display_source)


def build_replay_links(ws, results: dict) -> None:
    """Sheet 3: Replay Links."""
    ws.cell(row=1, column=1, value="Replay")
    style_header_row(ws, 1, 1, 1)
    ws.column_dimensions["A"].width = 80.0

    confirmed = sort_matches_newest_first(results.get("confirmed") or [])
    for idx, m in enumerate(confirmed, start=2):
        url = get_replay_url(m)
        c = ws.cell(row=idx, column=1, value=url)
        ws.row_dimensions[idx].height = BODY_HEIGHT
        c.font = REGULAR_FONT
        c.alignment = LEFT_ALIGN
        if url:
            c.hyperlink = url
            c.font = HYPERLINK_FONT


def build_unconfirmed(ws, results: dict) -> None:
    """Sheet 9: Unconfirmed matches."""
    headers = [
        "Tournament/Week",
        "Date",
        "Format",
        "Log Players",
        "Forum Text Said",
        "Why Not Counted",
    ]
    for col_idx, header in enumerate(headers, start=1):
        ws.cell(row=1, column=col_idx, value=header)
    style_header_row(ws, 1, 1, len(headers))

    col_widths = {
        "A": 26.0,
        "B": 22.0,
        "C": 12.0,
        "D": 24.0,
        "E": 60.0,
        "F": 44.0,
    }
    for col_letter, width in col_widths.items():
        ws.column_dimensions[col_letter].width = width

    unconfirmed = results.get("unconfirmed") or []
    for idx, u in enumerate(unconfirmed, start=2):
        # Col 1: Tournament/Week
        label, link = get_forum_label(u)
        c1 = ws.cell(row=idx, column=1, value=label)
        c1.alignment = LEFT_WRAP_ALIGN
        if link:
            c1.hyperlink = link
            c1.font = HYPERLINK_FONT
        else:
            c1.font = REGULAR_FONT

        # Col 2: Date
        date_val = u.get("date")
        c2 = ws.cell(row=idx, column=2, value=date_val if date_val else None)
        c2.font = REGULAR_FONT
        c2.alignment = CENTER_ALIGN

        # Col 3: Format
        fmt_val = u.get("formatid") or results.get("format", "")
        c3 = ws.cell(row=idx, column=3, value=fmt_val)
        c3.font = REGULAR_FONT
        c3.alignment = CENTER_ALIGN

        # Col 4: Log Players
        players = u.get("players", [])
        val = ", ".join(str(p) for p in players) if isinstance(players, list) else str(players or "")
        c4 = ws.cell(row=idx, column=4, value=val)
        c4.font = REGULAR_FONT
        c4.alignment = LEFT_WRAP_ALIGN

        # Col 5: Forum Text Said
        raw_text = u.get("forum_text")
        if raw_text is None and "forum_text" not in u:
            raw_text = u.get("forum_text_said")
        if raw_text:
            cleaned_text = re.sub(r"\s+", " ", str(raw_text)).strip()
            text_said = cleaned_text if cleaned_text else None
        else:
            text_said = None
        c5 = ws.cell(row=idx, column=5, value=text_said)
        c5.font = REGULAR_FONT
        c5.alignment = LEFT_WRAP_ALIGN

        # Col 6: Why Not Counted
        c6 = ws.cell(row=idx, column=6, value=u.get("why_not_counted", ""))
        c6.font = REGULAR_FONT
        c6.alignment = LEFT_WRAP_ALIGN

        ws.row_dimensions[idx].height = wrapped_row_height([
            (label, col_widths["A"]), (val, col_widths["D"]),
            (text_said, col_widths["E"]), (u.get("why_not_counted", ""), col_widths["F"]),
        ])


def build_teams_used(ws, results: dict) -> None:
    """Sheet 4: Teams Used."""
    # Write Row 1 headers
    ws.cell(row=1, column=1, value="Team")
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=6)
    ws.cell(row=1, column=7, value="Pokemon")
    ws.cell(row=1, column=8, value="Games")
    ws.cell(row=1, column=9, value="Wins")
    ws.cell(row=1, column=10, value="Losses")
    ws.cell(row=1, column=11, value="Win %")
    ws.cell(row=1, column=12, value="Last Used")
    ws.cell(row=1, column=13, value="Formats")

    style_header_row(ws, 1, 1, 13)

    # Set column widths
    for c in range(1, 7):
        ws.column_dimensions[get_column_letter(c)].width = SPRITE_COL_WIDTH

    fixed_widths = {
        7: 40.0,
        8: 10.0,
        9: 10.0,
        10: 10.0,
        11: 12.0,
        12: 13.0,
        13: 18.0,
    }
    for col_num, width in fixed_widths.items():
        ws.column_dimensions[get_column_letter(col_num)].width = width

    confirmed = results.get("confirmed") or []

    def match_recency_key(m: dict) -> tuple[int, str]:
        ut = m.get("uploadtime")
        try:
            if ut is not None and int(ut) > 0:
                return (int(ut), str(m.get("date") or ""))
        except (ValueError, TypeError):
            pass
        return (0, str(m.get("date") or ""))

    # Group confirmed matches by distinct team (set of species, order-insensitive)
    teams_map: dict[frozenset[str], list[dict]] = {}
    for m in confirmed:
        target_team = m.get("target_team") or []
        species_list = [extract_species(mon) for mon in target_team]
        species_list = [s for s in species_list if s]
        team_key = frozenset(species_list)
        if team_key not in teams_map:
            teams_map[team_key] = []
        teams_map[team_key].append(m)

    team_rows = []
    for team_key, matches in teams_map.items():
        games = len(matches)
        wins = sum(1 for m in matches if (m.get("result") or "").upper() == "WIN")
        losses = sum(1 for m in matches if (m.get("result") or "").upper() == "LOSS")
        decided = wins + losses
        win_pct_str = f"{(wins / decided * 100):.1f}%" if decided > 0 else "0.0%"

        # Most recent game for this team determines species order and Last Used
        most_recent_match = max(matches, key=match_recency_key)
        most_recent_team = most_recent_match.get("target_team") or []
        species_order = [extract_species(mon) for mon in most_recent_team]
        species_order = [s for s in species_order if s]

        last_used_date = most_recent_match.get("date", "")
        last_used_key = match_recency_key(most_recent_match)

        # Formats: distinct per-game formatid values, comma-separated
        formats_list = []
        for m in matches:
            fid = m.get("formatid") or results.get("format", "")
            if fid and str(fid) not in formats_list:
                formats_list.append(str(fid))
        formats_str = ", ".join(formats_list)

        team_rows.append({
            "species_order": species_order,
            "games": games,
            "wins": wins,
            "losses": losses,
            "win_pct_str": win_pct_str,
            "last_used_date": last_used_date,
            "last_used_key": last_used_key,
            "formats_str": formats_str,
        })

    # Sort by Games descending, then Last Used oldest first
    team_rows.sort(key=lambda t: (-t["games"], t["last_used_key"]))

    for idx, t in enumerate(team_rows):
        r = idx + 2
        ws.row_dimensions[r].height = SPRITE_ROW_HEIGHT

        wins = t["wins"]
        losses = t["losses"]
        if wins > losses:
            row_fill = WIN_FILL
        elif losses > wins:
            row_fill = LOSS_FILL
        else:
            row_fill = GREY_FILL

        for c in range(1, 14):
            cell = ws.cell(row=r, column=c)
            cell.fill = row_fill
            cell.font = REGULAR_FONT
            cell.alignment = LEFT_WRAP_ALIGN if c in (7, 13) else CENTER_ALIGN

        # Cols 1..6: Sprites under Team header
        species_order = t["species_order"]
        for slot in range(6):
            col_num = 1 + slot
            c_sprite = ws.cell(row=r, column=col_num, value=None)
            if slot < len(species_order):
                sp = species_order[slot]
                if sp:
                    embed_sprite(ws, sp, c_sprite.coordinate)

        # Col 7: Pokemon
        ws.cell(row=r, column=7, value=" / ".join(species_order))

        # Col 8: Games
        ws.cell(row=r, column=8, value=t["games"])

        # Col 9: Wins
        ws.cell(row=r, column=9, value=t["wins"])

        # Col 10: Losses
        ws.cell(row=r, column=10, value=t["losses"])

        # Col 11: Win %
        ws.cell(row=r, column=11, value=t["win_pct_str"])

        # Col 12: Last Used
        ws.cell(row=r, column=12, value=t["last_used_date"])

        # Col 13: Formats
        ws.cell(row=r, column=13, value=t["formats_str"])


def build_teams_details(ws, results: dict, side: str = "target_team") -> None:
    """Sheet 5 & 6: Teams Details (target_team) and Opponent Teams Details (opponent_team)."""
    ws.column_dimensions["A"].width = 24.0
    for c in range(2, 8):
        ws.column_dimensions[get_column_letter(c)].width = 17.0

    confirmed = sort_matches_newest_first(results.get("confirmed") or [])
    tag_font = Font(name="Calibri", size=11, bold=True)

    field_rows = [
        ("Pokemon", lambda m: m.get("species")),
        ("Ability", lambda m: m.get("ability")),
        ("Item", lambda m: m.get("item")),
        ("Tera", lambda m: m.get("tera")),
        ("Move 1", lambda m: m.get("move1")),
        ("Move 2", lambda m: m.get("move2")),
        ("Move 3", lambda m: m.get("move3")),
        ("Move 4", lambda m: m.get("move4")),
    ]

    start_row = 1
    for m in confirmed:
        if side == "opponent_team":
            p_first = str(m.get("opponent") or "")
            p_second = str(m.get("player") or "")
            team = m.get("opponent_team") or m.get("p2_team") or []
        else:
            p_first = str(m.get("player") or "")
            p_second = str(m.get("opponent") or "")
            team = m.get("target_team") or m.get("p1_team") or []

        res_raw = (m.get("result") or "").upper()
        if side == "opponent_team":
            if res_raw == "WIN":
                tag_text = "LOSS"
                tag_fill = LOSS_FILL
            elif res_raw == "LOSS":
                tag_text = "WIN"
                tag_fill = WIN_FILL
            elif res_raw == "TIE":
                tag_text = "TIE"
                tag_fill = GREY_FILL
            else:
                tag_text = "UNKNOWN"
                tag_fill = GREY_FILL
        else:
            if res_raw == "WIN":
                tag_text = "WIN"
                tag_fill = WIN_FILL
            elif res_raw == "LOSS":
                tag_text = "LOSS"
                tag_fill = LOSS_FILL
            elif res_raw == "TIE":
                tag_text = "TIE"
                tag_fill = GREY_FILL
            else:
                tag_text = "UNKNOWN"
                tag_fill = GREY_FILL

        # Header row (row 1 of block): Tournament | Date | Player | vs | Opponent | Turns | result tag
        row_fill, strong_fill = result_fills(tag_text)
        ws.row_dimensions[start_row].height = HEADER_HEIGHT + 6  # room for a wrapped tournament title
        for c in range(1, 8):
            cell = ws.cell(row=start_row, column=c)
            cell.fill = row_fill
            cell.font = REGULAR_FONT
            if c in (2, 4, 6):
                cell.alignment = CENTER_ALIGN
            elif c == 1:
                cell.alignment = LEFT_WRAP_ALIGN
            else:
                cell.alignment = LEFT_ALIGN

        label, link = get_forum_label(m)
        link_cell(ws.cell(row=start_row, column=1, value=label), link)
        link_cell(ws.cell(row=start_row, column=2, value=format_date_display(m.get("date"))),
                  get_replay_url(m))

        c_first = ws.cell(row=start_row, column=3, value=p_first)
        c_vs = ws.cell(row=start_row, column=4, value="vs")
        c_vs.fill = VS_FILL
        c_vs.font = VS_FONT
        c_second = ws.cell(row=start_row, column=5, value=p_second)
        winner_cell = c_first if tag_text == "WIN" else c_second if tag_text == "LOSS" else None
        if winner_cell is not None:
            winner_cell.fill = strong_fill
            winner_cell.font = tag_font
        ws.cell(row=start_row, column=6, value=m.get("turn_count") or None)

        c_tag = ws.cell(row=start_row, column=7, value=tag_text)
        c_tag.fill = tag_fill
        c_tag.font = tag_font
        c_tag.alignment = CENTER_ALIGN

        # Row 2 of block: Sprites
        sprite_row = start_row + 1
        ws.row_dimensions[sprite_row].height = SPRITE_ROW_HEIGHT
        for c in range(1, 8):
            ws.cell(row=sprite_row, column=c).fill = row_fill
        ws.cell(row=sprite_row, column=1, value=None)

        slots_data = []
        for slot in range(6):
            col_num = 2 + slot
            c_sprite = ws.cell(row=sprite_row, column=col_num, value=None)
            if slot < len(team):
                mon = team[slot]
                if isinstance(mon, dict):
                    sp = extract_species(mon)
                    moves = mon.get("moves") or []
                    slots_data.append({
                        "species": sp,
                        "ability": str(mon.get("ability") or "").strip() or None,
                        "item": str(mon.get("item") or "").strip() or None,
                        "tera": str(mon.get("tera_type") or mon.get("tera") or "").strip() or None,
                        "move1": str(moves[0]).strip() if len(moves) > 0 and moves[0] else None,
                        "move2": str(moves[1]).strip() if len(moves) > 1 and moves[1] else None,
                        "move3": str(moves[2]).strip() if len(moves) > 2 and moves[2] else None,
                        "move4": str(moves[3]).strip() if len(moves) > 3 and moves[3] else None,
                    })
                elif isinstance(mon, str):
                    sp = extract_species(mon)
                    slots_data.append({
                        "species": sp,
                        "ability": None,
                        "item": None,
                        "tera": None,
                        "move1": None,
                        "move2": None,
                        "move3": None,
                        "move4": None,
                    })
                else:
                    sp = ""
                    slots_data.append({
                        "species": None,
                        "ability": None,
                        "item": None,
                        "tera": None,
                        "move1": None,
                        "move2": None,
                        "move3": None,
                        "move4": None,
                    })
                if sp:
                    embed_sprite(ws, sp, c_sprite.coordinate)
            else:
                slots_data.append({
                    "species": None,
                    "ability": None,
                    "item": None,
                    "tera": None,
                    "move1": None,
                    "move2": None,
                    "move3": None,
                    "move4": None,
                })

        # Rows 3..10 of block: Pokemon, Ability, Item, Tera, Move 1..4
        for offset, (row_label, getter) in enumerate(field_rows, start=2):
            r = start_row + offset
            ws.row_dimensions[r].height = BODY_HEIGHT

            lbl_cell = ws.cell(row=r, column=1, value=row_label)
            lbl_cell.font = REGULAR_FONT
            lbl_cell.alignment = LEFT_ALIGN
            lbl_cell.fill = row_fill

            for slot in range(6):
                col_num = 2 + slot
                val = getter(slots_data[slot])
                slot_cell = ws.cell(row=r, column=col_num, value=val if val else None)
                slot_cell.font = REGULAR_FONT
                slot_cell.alignment = CENTER_ALIGN
                slot_cell.fill = row_fill
            ws.cell(row=r, column=7).fill = row_fill

        start_row += 11


def build_usage_stats(ws, results: dict, side: str = "target_team") -> None:
    """Sheet 7 & 8: Player Usage Stats and Opponent Usage Stats (Brought Against <player>)."""
    player = str(results.get("target_player") or "").strip()
    col2_header = "Pokemon"
    if side == "opponent_team":
        col2_header = f"Brought Against {player}" if player else "Brought Against <player>"

    # Table 1: Left Table headers (Cols 1..9)
    ws.cell(row=1, column=1, value="Sprite")
    ws.cell(row=1, column=2, value=col2_header)
    ws.cell(row=1, column=3, value="Games On Team")
    ws.cell(row=1, column=4, value="Usage %")
    ws.cell(row=1, column=5, value="Times Brought")
    ws.cell(row=1, column=6, value="Brought %")
    ws.cell(row=1, column=7, value="Wins")
    ws.cell(row=1, column=8, value="Losses")
    ws.cell(row=1, column=9, value="Win %")
    style_header_row(ws, 1, 1, 9)

    # Table 2: Common Pairings headers (Cols 11..18)
    ws.cell(row=1, column=11, value="Sprite")
    ws.cell(row=1, column=12, value="Sprite")
    ws.cell(row=1, column=13, value="Common Pairings")
    ws.cell(row=1, column=14, value="Games Together")
    ws.cell(row=1, column=15, value="Usage %")
    ws.cell(row=1, column=16, value="Wins")
    ws.cell(row=1, column=17, value="Losses")
    ws.cell(row=1, column=18, value="Win %")
    style_header_row(ws, 1, 11, 18)

    # Table 3: Common Trios headers (Cols 20..28)
    ws.cell(row=1, column=20, value="Sprite")
    ws.cell(row=1, column=21, value="Sprite")
    ws.cell(row=1, column=22, value="Sprite")
    ws.cell(row=1, column=23, value="Common Trios")
    ws.cell(row=1, column=24, value="Games Together")
    ws.cell(row=1, column=25, value="Usage %")
    ws.cell(row=1, column=26, value="Wins")
    ws.cell(row=1, column=27, value="Losses")
    ws.cell(row=1, column=28, value="Win %")
    style_header_row(ws, 1, 20, 28)

    # Set column widths
    col_widths = {
        1: SPRITE_COL_WIDTH,
        2: max(28.0, float(len(col2_header) + 3)) if side == "opponent_team" else 18.0,
        3: 15.0,
        4: 10.0,
        5: 14.0,
        6: 12.0,
        7: 8.0,
        8: 8.0,
        9: 10.0,
        10: SPACER_WIDTH,
        11: SPRITE_COL_WIDTH,
        12: SPRITE_COL_WIDTH,
        13: 30.0,
        14: 15.0,
        15: 10.0,
        16: 8.0,
        17: 8.0,
        18: 10.0,
        19: SPACER_WIDTH,
        20: SPRITE_COL_WIDTH,
        21: SPRITE_COL_WIDTH,
        22: SPRITE_COL_WIDTH,
        23: 42.0,
        24: 15.0,
        25: 10.0,
        26: 8.0,
        27: 8.0,
        28: 10.0,
    }
    for col_idx, width in col_widths.items():
        ws.column_dimensions[get_column_letter(col_idx)].width = width

    confirmed = results.get("confirmed") or []
    total_games = len(confirmed)

    mon_stats: dict[str, dict[str, Any]] = {}
    pair_stats: dict[tuple[str, str], dict[str, int]] = {}
    trio_stats: dict[tuple[str, str, str], dict[str, int]] = {}

    for m in confirmed:
        if side == "opponent_team":
            team = m.get("opponent_team") or m.get("p2_team") or []
        else:
            team = m.get("target_team") or m.get("p1_team") or []

        res_raw = (m.get("result") or "").upper()
        if side == "opponent_team":
            is_win = (res_raw == "LOSS")
            is_loss = (res_raw == "WIN")
        else:
            is_win = (res_raw == "WIN")
            is_loss = (res_raw == "LOSS")

        species_entries: dict[str, list[Any]] = {}
        for entry in team:
            sp = extract_species(entry)
            if not sp:
                continue
            if sp not in species_entries:
                species_entries[sp] = []
            species_entries[sp].append(entry)

        for sp, entries in species_entries.items():
            if sp not in mon_stats:
                mon_stats[sp] = {
                    "games_on_team": 0,
                    "times_brought": 0,
                    "has_known_brought": False,
                    "wins": 0,
                    "losses": 0,
                }
            st = mon_stats[sp]
            st["games_on_team"] += 1
            if is_win:
                st["wins"] += 1
            elif is_loss:
                st["losses"] += 1

            brought_flags = [e.get("brought") for e in entries if isinstance(e, dict) and "brought" in e]
            if any(b is True for b in brought_flags):
                st["times_brought"] += 1
                st["has_known_brought"] = True
            elif any(b is False for b in brought_flags):
                st["has_known_brought"] = True

        unique_species = sorted(species_entries.keys())

        for p in itertools.combinations(unique_species, 2):
            if p not in pair_stats:
                pair_stats[p] = {"games": 0, "wins": 0, "losses": 0}
            pair_stats[p]["games"] += 1
            if is_win:
                pair_stats[p]["wins"] += 1
            elif is_loss:
                pair_stats[p]["losses"] += 1

        for t in itertools.combinations(unique_species, 3):
            if t not in trio_stats:
                trio_stats[t] = {"games": 0, "wins": 0, "losses": 0}
            trio_stats[t]["games"] += 1
            if is_win:
                trio_stats[t]["wins"] += 1
            elif is_loss:
                trio_stats[t]["losses"] += 1

    left_rows = []
    for sp, st in mon_stats.items():
        got = st["games_on_team"]
        usage_pct_str = f"{(got / total_games * 100):.1f}%" if total_games > 0 else "0.0%"
        if st["has_known_brought"]:
            tb_val = st["times_brought"]
            bp_val = f"{(tb_val / got * 100):.1f}%" if got > 0 else "0.0%"
        else:
            tb_val = None
            bp_val = None

        w = st["wins"]
        l = st["losses"]
        decided = w + l
        win_pct_str = f"{(w / decided * 100):.1f}%" if decided > 0 else "0.0%"

        left_rows.append({
            "species": sp,
            "games_on_team": got,
            "usage_pct_str": usage_pct_str,
            "times_brought": tb_val,
            "brought_pct_str": bp_val,
            "wins": w,
            "losses": l,
            "win_pct_str": win_pct_str,
        })
    left_rows.sort(key=lambda x: (-x["games_on_team"], x["species"].lower()))

    pair_rows = []
    for p, st in pair_stats.items():
        if st["games"] < 2:
            continue
        g = st["games"]
        usage_pct_str = f"{(g / total_games * 100):.1f}%" if total_games > 0 else "0.0%"
        w = st["wins"]
        l = st["losses"]
        decided = w + l
        win_pct_str = f"{(w / decided * 100):.1f}%" if decided > 0 else "0.0%"
        pair_rows.append({
            "pair": p,
            "name": f"{p[0]} / {p[1]}",
            "games": g,
            "usage_pct_str": usage_pct_str,
            "wins": w,
            "losses": l,
            "win_pct_str": win_pct_str,
        })
    pair_rows.sort(key=lambda x: (-x["games"], x["name"].lower()))
    pair_rows = pair_rows[:30]

    trio_rows = []
    for t, st in trio_stats.items():
        if st["games"] < 2:
            continue
        g = st["games"]
        usage_pct_str = f"{(g / total_games * 100):.1f}%" if total_games > 0 else "0.0%"
        w = st["wins"]
        l = st["losses"]
        decided = w + l
        win_pct_str = f"{(w / decided * 100):.1f}%" if decided > 0 else "0.0%"
        trio_rows.append({
            "trio": t,
            "name": f"{t[0]} / {t[1]} / {t[2]}",
            "games": g,
            "usage_pct_str": usage_pct_str,
            "wins": w,
            "losses": l,
            "win_pct_str": win_pct_str,
        })
    trio_rows.sort(key=lambda x: (-x["games"], x["name"].lower()))
    trio_rows = trio_rows[:30]

    num_data_rows = max(len(left_rows), len(pair_rows), len(trio_rows))
    for i in range(num_data_rows):
        r = i + 2
        ws.row_dimensions[r].height = SPRITE_ROW_HEIGHT

        if i < len(left_rows):
            item = left_rows[i]
            sp = item["species"]
            embed_sprite(ws, sp, f"A{r}")

            c1 = ws.cell(row=r, column=1)
            c1.font = REGULAR_FONT
            c1.alignment = CENTER_ALIGN

            c2 = ws.cell(row=r, column=2, value=sp)
            c2.font = REGULAR_FONT
            c2.alignment = LEFT_ALIGN

            c3 = ws.cell(row=r, column=3, value=item["games_on_team"])
            c3.font = REGULAR_FONT
            c3.alignment = CENTER_ALIGN

            c4 = ws.cell(row=r, column=4, value=item["usage_pct_str"])
            c4.font = REGULAR_FONT
            c4.alignment = CENTER_ALIGN

            c5 = ws.cell(row=r, column=5, value=item["times_brought"])
            c5.font = REGULAR_FONT
            c5.alignment = CENTER_ALIGN

            c6 = ws.cell(row=r, column=6, value=item["brought_pct_str"])
            c6.font = REGULAR_FONT
            c6.alignment = CENTER_ALIGN

            c7 = ws.cell(row=r, column=7, value=item["wins"])
            c7.font = REGULAR_FONT
            c7.alignment = CENTER_ALIGN

            c8 = ws.cell(row=r, column=8, value=item["losses"])
            c8.font = REGULAR_FONT
            c8.alignment = CENTER_ALIGN

            c9 = ws.cell(row=r, column=9, value=item["win_pct_str"])
            c9.font = REGULAR_FONT
            c9.alignment = CENTER_ALIGN

        if i < len(pair_rows):
            p_item = pair_rows[i]
            p = p_item["pair"]
            embed_sprite(ws, p[0], f"K{r}")
            embed_sprite(ws, p[1], f"L{r}")

            c11 = ws.cell(row=r, column=11)
            c11.font = REGULAR_FONT
            c11.alignment = CENTER_ALIGN

            c12 = ws.cell(row=r, column=12)
            c12.font = REGULAR_FONT
            c12.alignment = CENTER_ALIGN

            c13 = ws.cell(row=r, column=13, value=p_item["name"])
            c13.font = REGULAR_FONT
            c13.alignment = LEFT_ALIGN

            c14 = ws.cell(row=r, column=14, value=p_item["games"])
            c14.font = REGULAR_FONT
            c14.alignment = CENTER_ALIGN

            c15 = ws.cell(row=r, column=15, value=p_item["usage_pct_str"])
            c15.font = REGULAR_FONT
            c15.alignment = CENTER_ALIGN

            c16 = ws.cell(row=r, column=16, value=p_item["wins"])
            c16.font = REGULAR_FONT
            c16.alignment = CENTER_ALIGN

            c17 = ws.cell(row=r, column=17, value=p_item["losses"])
            c17.font = REGULAR_FONT
            c17.alignment = CENTER_ALIGN

            c18 = ws.cell(row=r, column=18, value=p_item["win_pct_str"])
            c18.font = REGULAR_FONT
            c18.alignment = CENTER_ALIGN

        if i < len(trio_rows):
            t_item = trio_rows[i]
            t = t_item["trio"]
            embed_sprite(ws, t[0], f"T{r}")
            embed_sprite(ws, t[1], f"U{r}")
            embed_sprite(ws, t[2], f"V{r}")

            c20 = ws.cell(row=r, column=20)
            c20.font = REGULAR_FONT
            c20.alignment = CENTER_ALIGN

            c21 = ws.cell(row=r, column=21)
            c21.font = REGULAR_FONT
            c21.alignment = CENTER_ALIGN

            c22 = ws.cell(row=r, column=22)
            c22.font = REGULAR_FONT
            c22.alignment = CENTER_ALIGN

            c23 = ws.cell(row=r, column=23, value=t_item["name"])
            c23.font = REGULAR_FONT
            c23.alignment = LEFT_ALIGN

            c24 = ws.cell(row=r, column=24, value=t_item["games"])
            c24.font = REGULAR_FONT
            c24.alignment = CENTER_ALIGN

            c25 = ws.cell(row=r, column=25, value=t_item["usage_pct_str"])
            c25.font = REGULAR_FONT
            c25.alignment = CENTER_ALIGN

            c26 = ws.cell(row=r, column=26, value=t_item["wins"])
            c26.font = REGULAR_FONT
            c26.alignment = CENTER_ALIGN

            c27 = ws.cell(row=r, column=27, value=t_item["losses"])
            c27.font = REGULAR_FONT
            c27.alignment = CENTER_ALIGN

            c28 = ws.cell(row=r, column=28, value=t_item["win_pct_str"])
            c28.font = REGULAR_FONT
            c28.alignment = CENTER_ALIGN


# Fixed ordered list of sheet builders so sheets 4-8 can be inserted later.
# Final sheet order:
# 1. Player Resume
# 2. Replay Summary
# 3. Replay Links
# 4. Teams Used
# 5. Teams Details
# 6. Opponent Teams Details
# 7. Player Usage Stats
# 8. Opponent Usage Stats
# 9. Unconfirmed
SHEET_BUILDERS = [
    ("Player Resume", build_player_resume),
    ("Replay Summary", build_replay_summary),
    ("Replay Links", build_replay_links),
    ("Teams Used", build_teams_used),
    ("Teams Details", lambda ws, res: build_teams_details(ws, res, side="target_team")),
    ("Opponent Teams Details", lambda ws, res: build_teams_details(ws, res, side="opponent_team")),
    ("Player Usage Stats", lambda ws, res: build_usage_stats(ws, res, side="target_team")),
    ("Opponent Usage Stats", lambda ws, res: build_usage_stats(ws, res, side="opponent_team")),
    ("Unconfirmed", build_unconfirmed),
]


def build_workbook(results: dict, out_dir: str = "output") -> str:
    """Builds the Excel scouting report workbook and saves it to out_dir.

    Returns the absolute or relative path to the generated workbook.
    """
    player = results.get("target_player") or "unknown"
    fmt = results.get("format") or "unknown"
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"{player}_{fmt}_{timestamp}.xlsx"

    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, filename)

    wb = openpyxl.Workbook()
    default_sheet = wb.active

    for sheet_name, builder_func in SHEET_BUILDERS:
        ws = wb.create_sheet(title=sheet_name)
        builder_func(ws, results)
        apply_borders(ws)

    if results.get("team_finder"):  # one row per distinct team (team_finder.py)
        from team_finder import add_sheet
        add_sheet(wb, results["team_finder"])

    if results.get("ev_infer"):  # scout-cli --ev-infer: add the "EV Inference" and "Paste" sheets (off by default)
        from ev_sheet import add_ev_sheets
        add_ev_sheets(wb, results["ev_infer"])

    if default_sheet is not None:
        wb.remove(default_sheet)

    wb.save(out_path)
    return out_path


if __name__ == "__main__":
    import json
    import sys

    if len(sys.argv) < 2:
        print("Usage: python excel_writer.py <results.json> [out_dir]", file=sys.stderr)
        sys.exit(1)

    json_path = sys.argv[1]
    output_dir = sys.argv[2] if len(sys.argv) > 2 else "output"

    if not os.path.exists(json_path):
        print(f"Error: file not found: {json_path}", file=sys.stderr)
        sys.exit(1)

    with open(json_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    written_path = build_workbook(data, out_dir=output_dir)
    print(f"Workbook successfully written to: {written_path}")
