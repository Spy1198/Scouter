"""The "Team Finder" sheet: one row per distinct team of the scouted player (and their alts).

Games are grouped by the six species (any order or lead). "Revealed only" is exactly what the cached replay logs
showed; "paste" adds EVs solved from the team's games (ev_solve) and appears only when enough of the team was
revealed. This module is
used by every report, the Discord bot's included, so it knows nothing about the private team library: library
matches are added by library_match.py, which only scout-cli imports.
"""
from __future__ import annotations

import collections
import logging
import os
import re
import time
from typing import Any, Callable, Dict, List, Optional

from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

import item_clues
from team_reveals import extract_reveals, family, strip_battle_forme, to_id

logger = logging.getLogger("scout.team_finder")

SHEET = "Team Finder"
PASTE_MIN_REVEALED = 0.8
SOLVE_SECONDS = 30.0      # EV solving may add at most about this much to a report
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
    log = fetch_log(rid) if rid else None
    reveals = extract_reveals(log) if log else None
    if reveals:
        wanted = to_id(match.get("player"))
        side = next((s for s, name in reveals["players"].items() if to_id(name) == wanted), None)
        if side:
            ruled_out = item_clues.not_items(log)[side]
            return [dict(m, not_items=ruled_out.get(family(m["species"]), set())) for m in reveals[side]]
    return [_entry_to_member(e) for e in match.get("target_team") or [] if isinstance(e, dict) and e.get("species")]


BOOTS = "Heavy-Duty Boots"


def _boots(mon: Dict[str, Any], shown: collections.Counter) -> bool:
    """This game it switched into hazards unhurt. That means Boots unless Magic Guard explains it: for a species that
    can have Magic Guard, a different ability must have been seen first (in this game, or in every game that showed
    one)."""
    if not mon.get("dodged_hazards"):
        return False
    import ev_infer
    possible = ev_infer.species_abilities(9, mon["species"]) or ev_infer.species_abilities(8, mon["species"])
    if not possible:
        return False                     # unknown species: nothing can be ruled out
    if "Magic Guard" not in possible:
        return True
    seen = [mon["ability"]] if mon.get("ability") else list(shown)
    return bool(seen) and "Magic Guard" not in seen


def aggregate(games: List[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """Per Pokemon: every value any game of this team showed, with how often. Order of first appearance."""
    members: Dict[str, Dict[str, Any]] = {}
    for team in games:
        for mon in team:
            key = family(mon["species"])
            agg = members.setdefault(key, {"species": mon["species"], "family": key, "seen_in": 0,
                                           "moves": collections.Counter(), "items": collections.Counter(),
                                           "abilities": collections.Counter(), "teras": collections.Counter(),
                                           "formes": set(), "hurt_by_hazards": False, "not_items": set()})
            if mon.get("brought"):
                agg["seen_in"] += 1
                agg["formes"].add(mon["species"])
                agg["species"] = mon["species"]
            agg["hurt_by_hazards"] |= bool(mon.get("hurt_by_hazards"))
            agg["not_items"] |= set(mon.get("not_items") or ())
            agg["moves"].update(mon.get("moves") or [])
            for field_, counter in (("item", "items"), ("ability", "abilities"), ("tera", "teras")):
                if mon.get(field_):
                    agg[counter][mon[field_]] += 1
    for team in games:                   # after the loop above: an ability from any game can rule Magic Guard out
        for mon in team:
            agg = members[family(mon["species"])]
            if not mon.get("item") and _boots(mon, agg["abilities"]):
                agg["items"][BOOTS] += 1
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


def inferred_paste(row: Dict[str, Any], matches: List[Dict[str, Any]], fetch_log: Callable[[str], Optional[str]],
                   cache_dir: Optional[str] = None, deadline: Optional[float] = None,
                   solution: Optional[Dict[str, Any]] = None) -> str:
    """The paste with its evidence notes, EVs solved from the team's games (ev_solve; gens 1-5 are not solved), or ""
    for an unknown generation. Also sets row["importable"] (the complete team, gaps filled) and row["import_note"]."""
    import ev_infer
    import ev_solve
    import paste_fill
    if row["gen"] not in ev_infer.SUPPORTED_GENS:
        if not 1 <= row["gen"] < min(ev_infer.SUPPORTED_GENS):
            return ""
        row["importable"], row["import_note"] = paste_fill.team_export(row["members"], None, row["gen"], row["format"])
        return "\n\n".join([ev_solve.HEADER, f"// EVs are not calculated for gen {row['gen']}"]
                             + [ev_solve.set_text(m, None) for m in row["members"]])
    if solution is None:
        solution = ev_solve.team_solution(row["gen"], row["members"], matches, fetch_log, cache_dir, deadline)
    row["importable"], row["import_note"] = paste_fill.team_export(row["members"], solution, row["gen"], row["format"])
    if solution is None:                        # out of time before this team: the sets, with no EVs at all
        return "\n\n".join([ev_solve.HEADER, "// EVs not worked out (time limit); a later run will add them"]
                             + [ev_solve.set_text(m, None, row["gen"]) for m in row["members"]])
    row["solution"] = solution                  # not shown by itself; scout-cli's private report builds on it
    return ev_solve.team_paste(row["members"], solution, row["gen"])


def add_habits(rows: List[Dict[str, Any]]) -> None:
    """For each Pokemon: the items the same player's OTHER teams of the format showed on it (paste_fill uses them)."""
    seen: Dict[Any, List[Any]] = collections.defaultdict(list)
    for i, row in enumerate(rows):
        for m in row["members"]:
            seen[(row["format"], m["family"])].append((i, set(m["items"])))
    for i, row in enumerate(rows):
        for m in row["members"]:
            others = [items for j, items in seen[(row["format"], m["family"])] if j != i]
            counts = collections.Counter(item for items in others for item in items)
            m["habit_items"] = {item: n / len(others) for item, n in counts.items()}


def build(results: Dict[str, Any], fetch_log: Callable[[str], Optional[str]],
          cache_dir: Optional[str] = None) -> Dict[str, Any]:
    """Rows sorted by games (most used first). Every confirmed game counts, forfeits included."""
    player = results.get("target_player") or "?"
    groups: Dict[Any, List[Dict[str, Any]]] = collections.OrderedDict()
    for match in results.get("confirmed") or []:
        team = game_team(match, fetch_log)
        fmt = to_id(match.get("formatid") or results.get("format"))
        key = (fmt, frozenset(family(m["species"]) for m in team))
        groups.setdefault(key, []).append({"match": match, "team": team})

    rows, to_solve = [], []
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
            to_solve.append((row, matches))
        else:
            row["paste_note"] = (f"{row['fraction']:.0%} of moves/items{'/Tera' if row['gen'] == 9 else ''} revealed"
                                 f" (needs {PASTE_MIN_REVEALED:.0%})")
        rows.append(row)
    rows.sort(key=lambda r: r["last"], reverse=True)
    rows.sort(key=lambda r: r["games"], reverse=True)      # stable: most recent first among equals
    add_habits(rows)
    deadline = time.monotonic() + SOLVE_SECONDS            # one budget for the report; most used teams go first
    to_solve.sort(key=lambda item: -item[0]["games"])
    ready: Dict[int, Dict[str, Any]] = {}
    try:
        import ev_infer
        import ev_solve
        solvable = [i for i, (row, _) in enumerate(to_solve) if row["gen"] in ev_infer.SUPPORTED_GENS]
        solved = ev_solve.solve_together([(to_solve[i][0]["gen"], to_solve[i][0]["members"], to_solve[i][1])
                                          for i in solvable], fetch_log, cache_dir, deadline)
        ready = {solvable[k]: value for k, value in solved.items()}
    except Exception as exc:
        logger.warning("EV inference failed side by side: %s", type(exc).__name__)
    for index, (row, matches) in enumerate(to_solve):
        try:
            row["paste"] = inferred_paste(row, matches, fetch_log, cache_dir, deadline, ready.get(index))
            if not row["paste"]:
                row["paste_note"] = f"no paste for gen {row['gen']}"
        except Exception as exc:   # inference is an extra: it must never cost the sheet
            logger.warning("EV inference failed for a team: %s", type(exc).__name__)
            row["paste_note"] = "EV inference failed"
    return {"player": player, "rows": rows, "library": False}


def cache_dir_for(db_path: str) -> str:
    """Solved teams are kept next to the database, one small file each."""
    return os.path.join(os.path.dirname(os.path.abspath(db_path)), "solver_cache")


def attach(results: Dict[str, Any], db_path: str, links: bool = False) -> Dict[str, Any]:
    """results plus "team_finder", read from the cached logs (read-only). On any failure: results unchanged.
    links: also upload each inferred paste to pokepast.es (public) and put its link in the sheet."""
    try:
        import ev_report
        data = build(results, ev_report.db_log_fetcher(db_path), cache_dir_for(db_path))
    except Exception as exc:
        logger.warning("Team Finder skipped: %s: %s", type(exc).__name__, exc)
        return results
    if links and not results.get("replay_fetch_truncated"):      # more games are coming: the pastes would change
        try:
            import pokepaste
            pokepaste.add_links(data["rows"], cache_dir_for(db_path))
        except Exception as exc:
            logger.warning("pokepaste links skipped: %s", type(exc).__name__)
    return dict(results, team_finder=data)


def add_sheet(wb, data: Dict[str, Any]) -> None:
    """Called by excel_writer.build_workbook when results["team_finder"] is set."""
    from excel_writer import (BODY_HEIGHT, CENTER_ALIGN, GREY_FILL, LOSS_FILL, REGULAR_FONT, SPRITE_COL_WIDTH,
                              WIN_FILL, apply_borders, embed_sprite, style_header_row)
    ws = wb.create_sheet(title=SHEET)
    library = bool(data.get("library"))
    linked = any(row.get("link") for row in data.get("rows") or [])
    importable = any(row.get("importable") for row in data.get("rows") or [])
    heads = ["players", "alts", "games", "W-L"] + [f"mon {i}" for i in range(1, SLOTS + 1)] + (
        ["pokepaste"] if linked else []) + (["paste (importable)", "filled in / EV evidence"] if importable else
                                            ["paste (inferred)"]) + ["revealed only", "variants"] + (
        ["library match"] if library else [])
    widths = [16, 18, 8, 9] + [SPRITE_COL_WIDTH] * SLOTS + ([30] if linked else []) + ([48, 48] if importable else [48]) + [40, 30] + (
        [44] if library else [])
    for col, (head, width) in enumerate(zip(heads, widths), 1):
        ws.cell(row=1, column=col, value=head)
        ws.column_dimensions[get_column_letter(col)].width = width
    style_header_row(ws, 1, 1, len(heads))
    wrap = Alignment(horizontal="left", vertical="top", wrap_text=True)
    inferred = PatternFill("solid", fgColor="FFFFF2CC")
    for r, row in enumerate(data.get("rows") or [], 2):
        fill = WIN_FILL if row["wins"] > row["losses"] else LOSS_FILL if row["losses"] > row["wins"] else GREY_FILL
        record = f"{row['wins']}-{row['losses']}" + (f" (+{row['other']} other)" if row["other"] else "")
        paste = row.get("importable") or row.get("paste") or f"({row.get('paste_note') or 'not enough revealed'})"
        evidence = f"{row['import_note']}\n\n{row['paste']}" if row.get("importable") else None
        values = [row["players"], ", ".join(row["alts"]), row["games"], record] + [None] * SLOTS + (
            [row.get("link")] if linked else []) + [paste] + ([evidence] if importable else []) + [
                row["revealed"], "\n".join(row["variants"])]
        if library:
            values.append(row.get("library") or "no match")
        for col, value in enumerate(values, 1):
            cell = ws.cell(row=r, column=col, value=value[:_CELL_LIMIT] if isinstance(value, str) else value)
            cell.font = REGULAR_FONT
            cell.fill = fill if col <= 4 + SLOTS else PatternFill()
            cell.alignment = CENTER_ALIGN if 3 <= col <= 4 + SLOTS else wrap
        if row.get("paste"):
            ws.cell(row=r, column=5 + SLOTS + linked).fill = inferred
        if row.get("link"):
            cell = ws.cell(row=r, column=5 + SLOTS)
            cell.hyperlink = row["link"]
            cell.font = Font(name="Calibri", size=11, color="FF0563C1", underline="single")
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
