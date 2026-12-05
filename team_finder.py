"""The "Team Finder" sheet: one row per distinct team of the scouted player (and their alts).

Games are grouped by the six species (any order or lead). "Revealed only" is exactly what the cached replay logs
showed; "paste" adds inferred EVs / nature and appears only when enough of the team was revealed. This module is
used by every report, the Discord bot's included, so it knows nothing about the private team library: library
matches are added by library_match.py, which only scout-cli imports.
"""
from __future__ import annotations

import collections
import logging
import re
from typing import Any, Callable, Dict, List, Optional

from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from team_reveals import extract_reveals, family, strip_battle_forme, to_id

logger = logging.getLogger("scout.team_finder")

SHEET = "Team Finder"
PASTE_MIN_REVEALED = 0.8
SLOTS = 6
_CELL_LIMIT = 32000


def _gen(format_id: str) -> int:
    m = re.match(r"gen(\d+)", format_id or "")
    return int(m.group(1)) if m else 0


def _entry_to_member(entry: Dict[str, Any]) -> Dict[str, Any]:
    """A stored target_team entry in the reveal shape, for a game whose log is not cached."""
    return {"species": strip_battle_forme(entry.get("species", "")), "brought": bool(entry.get("brought", True)),
            "moves": list(entry.get("moves") or []), "item": entry.get("item"), "ability": entry.get("ability"),
            "tera": entry.get("tera_type")}


def game_team(match: Dict[str, Any], fetch_log: Callable[[str], Optional[str]]) -> List[Dict[str, Any]]:
    """The scouted side of one game, as the log showed it."""
    rid = match.get("replay_id")
    reveals = extract_reveals(fetch_log(rid)) if rid else None
    if reveals:
        wanted = to_id(match.get("player"))
        side = next((s for s, name in reveals["players"].items() if to_id(name) == wanted), None)
        if side:
            return reveals[side]
    return [_entry_to_member(e) for e in match.get("target_team") or [] if isinstance(e, dict) and e.get("species")]


def aggregate(games: List[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """Per Pokemon: every value any game of this team showed, with how often. Order of first appearance."""
    members: Dict[str, Dict[str, Any]] = {}
    for team in games:
        for mon in team:
            key = family(mon["species"])
            agg = members.setdefault(key, {"species": mon["species"], "family": key, "seen_in": 0,
                                           "moves": collections.Counter(), "items": collections.Counter(),
                                           "abilities": collections.Counter(), "teras": collections.Counter(),
                                           "formes": set()})
            if mon.get("brought"):
                agg["seen_in"] += 1
                agg["formes"].add(mon["species"])
                agg["species"] = mon["species"]
            agg["moves"].update(mon.get("moves") or [])
            for field_, counter in (("item", "items"), ("ability", "abilities"), ("tera", "teras")):
                if mon.get(field_):
                    agg[counter][mon[field_]] += 1
    return list(members.values())


def revealed_fraction(members: List[Dict[str, Any]], gen: int) -> float:
    """Share of the team's move, item (gen 2+) and Tera type (gen 9) slots that any replay showed."""
    per_mon = 4 + (gen >= 2 or gen == 0) + (gen == 9)
    shown = sum(min(4, len(m["moves"])) + bool(m["items"] and (gen >= 2 or gen == 0)) + bool(gen == 9 and m["teras"])
                for m in members)
    return shown / (SLOTS * per_mon)


def variant_notes(members: List[Dict[str, Any]]) -> List[str]:
    notes = []
    for m in members:
        parts = []
        for counter, label in ((m["items"], "item"), (m["teras"], "tera"), (m["abilities"], "ability")):
            if len(counter) > 1:
                parts.append(f"{label} " + " / ".join(f"{v} ({n}x)" for v, n in counter.most_common()))
        if len(m["moves"]) > 4:
            parts.append(f"{len(m['moves'])} different moves seen")
        if len(m["formes"]) > 1:
            parts.append("formes " + " / ".join(sorted(m["formes"])))
        if parts:
            notes.append(f"{m['species']}: " + "; ".join(parts))
    return notes


def revealed_set(m: Dict[str, Any]) -> str:
    item = " / ".join(v for v, _ in m["items"].most_common())
    lines = [f"{m['species']} @ {item}" if item else m["species"]]
    if m["abilities"]:
        lines.append("Ability: " + " / ".join(v for v, _ in m["abilities"].most_common()))
    if m["teras"]:
        lines.append("Tera Type: " + " / ".join(v for v, _ in m["teras"].most_common()))
    lines += [f"- {move}" for move, _ in m["moves"].most_common()]
    return "\n".join(lines)


def inferred_paste(row: Dict[str, Any], matches: List[Dict[str, Any]],
                   fetch_log: Callable[[str], Optional[str]]) -> str:
    """The full paste with inferred EVs / nature (ev_report), or "" for a generation the calculator lacks."""
    import ev_report
    results = {"format": row["format"], "target_player": row["players"], "confirmed": matches}
    report = ev_report.collect(results, fetch_log)
    if report.unsupported_gen:
        return ""
    by = {s.species: s for s in report.species}
    blocks = [f"// {ev_report.INFERRED_HEADER}"]
    for m in row["members"]:
        shown = {"item": m["items"].most_common(1)[0][0] if m["items"] else None,
                 "ability": m["abilities"].most_common(1)[0][0] if m["abilities"] else None,
                 "tera_type": m["teras"].most_common(1)[0][0] if m["teras"] else None,
                 "moves": [v for v, _ in m["moves"].most_common(4)]}
        key = ev_report.ev_log.base_species
        sr = next((s for name, s in by.items() if family(name) == m["family"] or name == key(m["species"])), None)
        if sr is None:                          # never brought: nothing to infer from
            blocks.append(revealed_set(m) + "\n// never sent out: nothing to infer")
            continue
        blocks.append(ev_report.set_paste(sr, game=shown).replace(f"// {ev_report.INFERRED_HEADER}\n", ""))
    return "\n\n".join(blocks)


def build(results: Dict[str, Any], fetch_log: Callable[[str], Optional[str]]) -> Dict[str, Any]:
    """Rows sorted by games (most used first). Every confirmed game counts, forfeits included."""
    player = results.get("target_player") or "?"
    groups: Dict[Any, List[Dict[str, Any]]] = collections.OrderedDict()
    for match in results.get("confirmed") or []:
        team = game_team(match, fetch_log)
        fmt = to_id(match.get("formatid") or results.get("format"))
        key = (fmt, frozenset(family(m["species"]) for m in team))
        groups.setdefault(key, []).append({"match": match, "team": team})

    rows = []
    for (fmt, species), games in groups.items():
        matches = [g["match"] for g in games]
        members = aggregate([g["team"] for g in games])
        outcome = collections.Counter(str(m.get("result") or "").upper() for m in matches)
        row = {
            "format": fmt, "gen": _gen(fmt), "players": player,
            "alts": [name for name, _ in collections.Counter(str(m.get("player") or "?") for m in matches).most_common()],
            "games": len(matches), "wins": outcome["WIN"], "losses": outcome["LOSS"],
            "other": len(matches) - outcome["WIN"] - outcome["LOSS"],
            "last": max(str(m.get("date") or "") for m in matches),
            "members": members, "replay_ids": [m.get("replay_id") for m in matches],
            "variants": variant_notes(members), "fraction": revealed_fraction(members, _gen(fmt)),
            "paste": "", "paste_note": "",
        }
        row["revealed"] = "\n\n".join(revealed_set(m) for m in members)
        if len(members) != SLOTS:
            row["paste_note"] = f"only {len(members)} species seen" if members else "no team seen in the log"
        elif row["fraction"] >= PASTE_MIN_REVEALED:
            try:
                row["paste"] = inferred_paste(row, matches, fetch_log)
                if not row["paste"]:
                    row["paste_note"] = f"EV inference does not support gen {row['gen']}"
            except Exception as exc:   # inference is an extra: it must never cost the sheet
                logger.warning("EV inference failed for a team: %s", type(exc).__name__)
                row["paste_note"] = "EV inference failed"
        else:
            row["paste_note"] = (f"{row['fraction']:.0%} of moves/items{'/Tera' if row['gen'] == 9 else ''} revealed"
                                 f" (needs {PASTE_MIN_REVEALED:.0%})")
        rows.append(row)
    rows.sort(key=lambda r: r["last"], reverse=True)
    rows.sort(key=lambda r: r["games"], reverse=True)      # stable: most recent first among equals
    return {"player": player, "rows": rows, "library": False}


def attach(results: Dict[str, Any], db_path: str) -> Dict[str, Any]:
    """results plus "team_finder", read from the cached logs (read-only). On any failure: results unchanged."""
    try:
        import ev_report
        return dict(results, team_finder=build(results, ev_report.db_log_fetcher(db_path)))
    except Exception as exc:
        logger.warning("Team Finder skipped: %s: %s", type(exc).__name__, exc)
        return results


def add_sheet(wb, data: Dict[str, Any]) -> None:
    """Called by excel_writer.build_workbook when results["team_finder"] is set."""
    from excel_writer import (BODY_HEIGHT, CENTER_ALIGN, GREY_FILL, LOSS_FILL, REGULAR_FONT, SPRITE_COL_WIDTH,
                              WIN_FILL, apply_borders, embed_sprite, style_header_row)
    ws = wb.create_sheet(title=SHEET)
    library = bool(data.get("library"))
    heads = ["players", "alts", "games", "W-L"] + [f"mon {i}" for i in range(1, SLOTS + 1)] + [
        "paste (inferred)", "revealed only", "variants"] + (["library match"] if library else [])
    widths = [16, 18, 8, 9] + [SPRITE_COL_WIDTH] * SLOTS + [48, 40, 30] + ([44] if library else [])
    for col, (head, width) in enumerate(zip(heads, widths), 1):
        ws.cell(row=1, column=col, value=head)
        ws.column_dimensions[get_column_letter(col)].width = width
    style_header_row(ws, 1, 1, len(heads))
    wrap = Alignment(horizontal="left", vertical="top", wrap_text=True)
    inferred = PatternFill("solid", fgColor="FFFFF2CC")
    for r, row in enumerate(data.get("rows") or [], 2):
        fill = WIN_FILL if row["wins"] > row["losses"] else LOSS_FILL if row["losses"] > row["wins"] else GREY_FILL
        record = f"{row['wins']}-{row['losses']}" + (f" (+{row['other']} other)" if row["other"] else "")
        paste = row.get("paste") or f"({row.get('paste_note') or 'not enough revealed'})"
        values = [row["players"], ", ".join(row["alts"]), row["games"], record] + [None] * SLOTS + [
            paste, row["revealed"], "\n".join(row["variants"])]
        if library:
            values.append(row.get("library") or "no match")
        for col, value in enumerate(values, 1):
            cell = ws.cell(row=r, column=col, value=value[:_CELL_LIMIT] if isinstance(value, str) else value)
            cell.font = REGULAR_FONT
            cell.fill = fill if col <= 4 + SLOTS else PatternFill()
            cell.alignment = CENTER_ALIGN if 3 <= col <= 4 + SLOTS else wrap
        if row.get("paste"):
            ws.cell(row=r, column=5 + SLOTS).fill = inferred
        # tall enough for the species names plus part of the sets; the cell itself holds the whole paste
        ws.row_dimensions[r].height = max(BODY_HEIGHT * 6, 180.0)
        for slot, member in enumerate(row["members"][:SLOTS]):
            cell = ws.cell(row=r, column=5 + slot)
            cell.value = member["species"]
            cell.alignment = Alignment(horizontal="center", vertical="bottom", wrap_text=True)
            cell.font = Font(name="Calibri", size=8)
            embed_sprite(ws, member["species"], cell.coordinate)
    ws.freeze_panes = "A2"
    apply_borders(ws)
