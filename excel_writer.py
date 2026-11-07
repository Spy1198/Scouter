"""
Excel workbook generator for Pokémon Showdown / Smogon tournament scouting reports.
Generates styled .xlsx workbooks with embedded Pokémon sprites.
"""

import logging
import os
import re
from datetime import datetime
from typing import Any

import openpyxl
from openpyxl.drawing.image import Image as OpenpyxlImage
from openpyxl.styles import Alignment, Font, PatternFill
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

# Hyperlink and body styling
HYPERLINK_FONT = Font(name="Calibri", size=11, color="FF0563C1", underline="single")
REGULAR_FONT = Font(name="Calibri", size=11)
LEFT_ALIGN = Alignment(horizontal="left", vertical="center")
CENTER_ALIGN = Alignment(horizontal="center", vertical="center")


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

    Shows the cleaned thread_title (falling back to round_label, then '(no forum label)').
    Hyperlinked to post_url (falling back to replay_url).
    """
    raw_title = record.get("thread_title")
    cleaned_title = clean_thread_title(raw_title) if raw_title else ""

    if cleaned_title:
        label = cleaned_title
    elif record.get("round_label") and str(record.get("round_label")).strip():
        label = str(record.get("round_label")).strip()
    else:
        label = "(no forum label)"

    post_url = record.get("post_url")
    replay_url = record.get("replay_url", "")
    url = post_url or replay_url

    return label, url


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


def embed_sprite(ws, species: str, cell_coord: str) -> None:
    """Attempts to download/fetch sprite and embed it into the worksheet cell."""
    if not species:
        return
    try:
        path = get_sprite_path(species)
        if path and os.path.exists(path):
            img = OpenpyxlImage(path)
            img.width = 40
            img.height = 30
            ws.add_image(img, cell_coord)
    except Exception as exc:
        logger.warning("Failed to embed sprite for species %r at %s: %s", species, cell_coord, exc)


def style_header_row(ws, row_idx: int, col_start: int, col_end: int) -> None:
    """Applies dark fill and bold white text across header cells."""
    ws.row_dimensions[row_idx].height = 25
    for c in range(col_start, col_end + 1):
        cell = ws.cell(row=row_idx, column=c)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = HEADER_ALIGN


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
    ]

    for col_idx, header in enumerate(headers, start=1):
        ws.cell(row=1, column=col_idx, value=header)
    style_header_row(ws, 1, 1, len(headers))

    target_player = results.get("target_player") or ""
    tier = results.get("format") or ""
    alts = results.get("scouted_alts") or []
    alts_str = ", ".join(str(a) for a in alts) if isinstance(alts, list) else str(alts)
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
    ]

    ws.row_dimensions[2].height = 20
    for col_idx, val in enumerate(row_data, start=1):
        cell = ws.cell(row=2, column=col_idx, value=val)
        cell.font = REGULAR_FONT
        cell.alignment = CENTER_ALIGN if col_idx in (2, 5, 6, 7, 8, 9) else LEFT_ALIGN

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
    }
    for col_letter, width in col_widths.items():
        ws.column_dimensions[col_letter].width = width


def build_replay_summary(ws, results: dict) -> None:
    """Sheet 2: Replay Summary (newest first)."""
    # Write Row 1 headers
    ws.cell(row=1, column=1, value="Tournament/Week")
    ws.cell(row=1, column=2, value="Date")
    ws.cell(row=1, column=3, value="Format")
    ws.cell(row=1, column=4, value="Turns")
    ws.cell(row=1, column=5, value="Scouted Team")
    ws.merge_cells(start_row=1, start_column=5, end_row=1, end_column=10)
    ws.cell(row=1, column=11, value="Scouted Player")
    ws.cell(row=1, column=12, value="vs")
    ws.cell(row=1, column=13, value="Opponent")
    ws.cell(row=1, column=14, value="Opponent Team")
    ws.merge_cells(start_row=1, start_column=14, end_row=1, end_column=19)
    ws.cell(row=1, column=20, value="Result")
    ws.cell(row=1, column=21, value="Why it counts")

    style_header_row(ws, 1, 1, 21)

    # Set column widths
    sprite_cols = [5, 6, 7, 8, 9, 10, 14, 15, 16, 17, 18, 19]
    for c in sprite_cols:
        ws.column_dimensions[get_column_letter(c)].width = 7.0

    fixed_widths = {
        1: 25.0,
        2: 13.0,
        3: 12.0,
        4: 8.0,
        11: 18.0,
        12: 5.0,
        13: 18.0,
        20: 10.0,
        21: 40.0,
    }
    for col_num, width in fixed_widths.items():
        ws.column_dimensions[get_column_letter(col_num)].width = width

    confirmed = sort_matches_newest_first(results.get("confirmed") or [])

    for idx, m in enumerate(confirmed):
        r = idx + 2
        ws.row_dimensions[r].height = 28.0

        res_upper = (m.get("result") or "").upper()
        if res_upper == "WIN":
            row_fill = WIN_FILL
        elif res_upper == "LOSS":
            row_fill = LOSS_FILL
        else:
            row_fill = GREY_FILL

        for c in range(1, 22):
            cell = ws.cell(row=r, column=c)
            cell.fill = row_fill
            cell.font = REGULAR_FONT
            cell.alignment = CENTER_ALIGN if c in (2, 3, 4, 12, 20) else LEFT_ALIGN

        # Col 1: Tournament/Week
        label, link = get_forum_label(m)
        c1 = ws.cell(row=r, column=1, value=label)
        if link:
            c1.hyperlink = link
            c1.font = HYPERLINK_FONT

        # Col 2: Date
        ws.cell(row=r, column=2, value=m.get("date", ""))

        # Col 3: Format
        ws.cell(row=r, column=3, value=m.get("formatid") or results.get("format", ""))

        # Col 4: Turns
        ws.cell(row=r, column=4, value=m.get("turn_count", ""))

        # Cols 5..10: Scouted Team sprites
        target_team = m.get("target_team") or m.get("p1_team") or []
        for slot in range(6):
            col_num = 5 + slot
            c_sprite = ws.cell(row=r, column=col_num, value=None)
            if slot < len(target_team):
                sp = extract_species(target_team[slot])
                if sp:
                    embed_sprite(ws, sp, c_sprite.coordinate)

        # Col 11: Scouted Player
        ws.cell(row=r, column=11, value=m.get("player", ""))

        # Col 12: vs
        ws.cell(row=r, column=12, value="vs")

        # Col 13: Opponent
        ws.cell(row=r, column=13, value=m.get("opponent", ""))

        # Cols 14..19: Opponent Team sprites
        opponent_team = m.get("opponent_team") or m.get("p2_team") or []
        for slot in range(6):
            col_num = 14 + slot
            c_sprite = ws.cell(row=r, column=col_num, value=None)
            if slot < len(opponent_team):
                sp = extract_species(opponent_team[slot])
                if sp:
                    embed_sprite(ws, sp, c_sprite.coordinate)

        # Col 20: Result
        ws.cell(row=r, column=20, value=m.get("result", ""))

        # Col 21: Why it counts
        ws.cell(row=r, column=21, value=m.get("why_it_counts", ""))


def build_replay_links(ws, results: dict) -> None:
    """Sheet 3: Replay Links."""
    ws.cell(row=1, column=1, value="Replay")
    style_header_row(ws, 1, 1, 1)
    ws.column_dimensions["A"].width = 55.0

    confirmed = sort_matches_newest_first(results.get("confirmed") or [])
    for idx, m in enumerate(confirmed, start=2):
        url = m.get("replay_url") or (
            f"https://replay.pokemonshowdown.com/{m.get('replay_id')}" if m.get("replay_id") else ""
        )
        c = ws.cell(row=idx, column=1, value=url)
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
        "A": 25.0,
        "B": 13.0,
        "C": 12.0,
        "D": 25.0,
        "E": 35.0,
        "F": 35.0,
    }
    for col_letter, width in col_widths.items():
        ws.column_dimensions[col_letter].width = width

    unconfirmed = results.get("unconfirmed") or []
    for idx, u in enumerate(unconfirmed, start=2):
        ws.row_dimensions[idx].height = 20

        # Col 1: Tournament/Week
        label, link = get_forum_label(u)
        c1 = ws.cell(row=idx, column=1, value=label)
        if link:
            c1.hyperlink = link
            c1.font = HYPERLINK_FONT
        else:
            c1.font = REGULAR_FONT

        # Col 2: Date
        c2 = ws.cell(row=idx, column=2, value=u.get("date", ""))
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
        c4.alignment = LEFT_ALIGN

        # Col 5: Forum Text Said
        text_said = (
            u.get("forum_text_said")
            or u.get("forum_text")
            or u.get("content")
            or u.get("text_raw")
            or ""
        )
        c5 = ws.cell(row=idx, column=5, value=text_said)
        c5.font = REGULAR_FONT
        c5.alignment = LEFT_ALIGN

        # Col 6: Why Not Counted
        c6 = ws.cell(row=idx, column=6, value=u.get("why_not_counted", ""))
        c6.font = REGULAR_FONT
        c6.alignment = LEFT_ALIGN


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
        ws.column_dimensions[get_column_letter(c)].width = 7.0

    fixed_widths = {
        7: 45.0,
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
        ws.row_dimensions[r].height = 28.0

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
            cell.alignment = LEFT_ALIGN if c in (7, 13) else CENTER_ALIGN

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
    ws.column_dimensions["A"].width = 25.0
    for c in range(2, 8):
        ws.column_dimensions[get_column_letter(c)].width = 16.0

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

        # Header row (row 1 of block)
        ws.row_dimensions[start_row].height = 25.0

        label, link = get_forum_label(m)
        cell_a = ws.cell(row=start_row, column=1, value=label)
        if link:
            cell_a.hyperlink = link
            cell_a.font = HYPERLINK_FONT
        else:
            cell_a.font = REGULAR_FONT
        cell_a.alignment = LEFT_ALIGN

        date_str = str(m.get("date") or "")
        fmt_str = str(m.get("formatid") or results.get("format") or "")
        header_parts = [f"{p_first} vs {p_second}"]
        if date_str:
            header_parts.append(date_str)
        if fmt_str:
            header_parts.append(fmt_str)
        header_text = "  ".join(header_parts)

        ws.merge_cells(start_row=start_row, start_column=2, end_row=start_row, end_column=6)
        for c in range(2, 7):
            c_hdr = ws.cell(row=start_row, column=c)
            c_hdr.fill = HEADER_FILL
            c_hdr.font = HEADER_FONT
            c_hdr.alignment = HEADER_ALIGN
        ws.cell(row=start_row, column=2, value=header_text)

        c_tag = ws.cell(row=start_row, column=7, value=tag_text)
        c_tag.fill = tag_fill
        c_tag.font = tag_font
        c_tag.alignment = CENTER_ALIGN

        # Row 2 of block: Sprites
        sprite_row = start_row + 1
        ws.row_dimensions[sprite_row].height = 28.0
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
            ws.row_dimensions[r].height = 20.0

            lbl_cell = ws.cell(row=r, column=1, value=row_label)
            lbl_cell.font = REGULAR_FONT
            lbl_cell.alignment = LEFT_ALIGN

            for slot in range(6):
                col_num = 2 + slot
                val = getter(slots_data[slot])
                slot_cell = ws.cell(row=r, column=col_num, value=val if val else None)
                slot_cell.font = REGULAR_FONT
                slot_cell.alignment = CENTER_ALIGN

        start_row += 11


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
