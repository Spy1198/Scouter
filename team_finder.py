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
from typing import Any, Callable, Dict, List, Optional, Tuple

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
CHAMPIONS_NOTE = "no paste for Pokemon Champions (its stats work differently); see what was revealed"


def _gen(format_id: str) -> int:
    m = re.match(r"gen(\d+)", format_id or "")
    return int(m.group(1)) if m else 0


def _champions(format_id: str) -> bool:
    """Pokemon Champions: stat points instead of EVs and no Tera, so nothing here can be solved or filled in."""
    return "champions" in format_id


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
            try:
                scarves = item_clues.scarf_seen(log, reveals)[side]
            except Exception as exc:             # an extra clue: it must never cost the team
                logger.warning("move order not read for a game: %s", type(exc).__name__)
                scarves = set()
            return [dict(m, not_items=ruled_out.get(family(m["species"]), set()),
                         outran=family(m["species"]) in scarves) for m in reveals[side]]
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
                                           "formes": set(), "hurt_by_hazards": False, "not_items": set(),
                                           "leads": 0})
            if mon.get("brought"):
                agg["seen_in"] += 1
                agg["formes"].add(mon["species"])
                agg["species"] = mon["species"]
            agg["leads"] += bool(mon.get("lead"))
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
            elif not mon.get("item") and mon.get("outran"):          # moved too early for anything but a Scarf
                agg["items"]["Choice Scarf"] += 1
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


def habits_note(members: List[Dict[str, Any]], games: int) -> str:
    """Which Pokemon they started with and which one they Terastallized, as counts of this team's games."""
    lines = []
    for title, count in (("Leads", lambda m: m.get("leads", 0)), ("Tera used", lambda m: sum(m["teras"].values()))):
        used = sorted(((count(m), m["species"]) for m in members if count(m)), key=lambda pair: (-pair[0], pair[1]))
        if used:
            lines.append(f"{title} ({games} game{'s' if games != 1 else ''}):")
            lines += [f"  {species} {n}x" for n, species in used]
    return "\n".join(lines)


def revealed_set(m: Dict[str, Any]) -> str:
    item = " / ".join(v for v, _ in m["items"].most_common())
    lines = [f"{m['species']} @ {item}" if item else m["species"]]
    if m["abilities"]:
        lines.append("Ability: " + " / ".join(v for v, _ in m["abilities"].most_common()))
    if m["teras"]:
        lines.append("Tera Type: " + " / ".join(v for v, _ in m["teras"].most_common()))
    lines += [f"- {move}" for move, _ in m["moves"].most_common()]
    return "\n".join(lines)


def _export(row: Dict[str, Any], solution: Optional[Dict[str, Any]], posted: Optional[Dict[Any, Any]]
            ) -> Tuple[str, str]:
    import paste_fill
    members, filled = apply_posted(row, posted or {}, solution)
    text, note = paste_fill.team_export(members, filled, row["gen"], row["format"])
    return text, f"{posted_note(row)}\n{note}" if row.get("posted") else note


def inferred_paste(row: Dict[str, Any], matches: List[Dict[str, Any]], fetch_log: Callable[[str], Optional[str]],
                   cache_dir: Optional[str] = None, deadline: Optional[float] = None,
                   solution: Optional[Dict[str, Any]] = None, posted: Optional[Dict[Any, Any]] = None) -> str:
    """The paste with its evidence notes, EVs solved from the team's games (ev_solve; gens 1-5 are not solved), or ""
    for an unknown generation. Also sets row["importable"] (the complete team, gaps filled) and row["import_note"]."""
    import ev_infer
    import ev_solve
    import paste_fill
    if row["gen"] not in ev_infer.SUPPORTED_GENS:
        if not 1 <= row["gen"] < min(ev_infer.SUPPORTED_GENS):
            return ""
        row["importable"], row["import_note"] = _export(row, None, posted)
        return "\n\n".join([ev_solve.HEADER, f"// EVs are not calculated for gen {row['gen']}"]
                             + [ev_solve.set_text(m, None) for m in row["members"]])
    if solution is None:
        solution = ev_solve.team_solution(row["gen"], row["members"], matches, fetch_log, cache_dir, deadline)
    row["importable"], row["import_note"] = _export(row, solution, posted)
    if solution is None:                        # out of time before this team: the sets, with no EVs at all
        return "\n\n".join([ev_solve.HEADER, "// EVs not worked out (time limit); a later run will add them"]
                             + [ev_solve.set_text(m, None, row["gen"]) for m in row["members"]])
    row["solution"] = solution                  # not shown by itself; scout-cli's private report builds on it
    return ev_solve.team_paste(row["members"], solution, row["gen"])


def add_habits(rows: List[Dict[str, Any]]) -> None:
    """For each Pokemon: the items, abilities and moves the same player's OTHER teams of the format showed on it
    (paste_fill uses them)."""
    seen: Dict[Any, List[Any]] = collections.defaultdict(list)
    for i, row in enumerate(rows):
        for m in row["members"]:
            seen[(row["format"], m["family"])].append((i, set(m["items"]), set(m["abilities"]), set(m["moves"])))
    for i, row in enumerate(rows):
        for m in row["members"]:
            others = [entry for entry in seen[(row["format"], m["family"])] if entry[0] != i]
            for field_, column in (("habit_items", 1), ("habit_abilities", 2), ("habit_moves", 3)):
                counts = collections.Counter(value for entry in others for value in entry[column])
                m[field_] = {value: n / len(others) for value, n in counts.items()}


def apply_posted(row: Dict[str, Any], index: Dict[Any, Any], solution: Optional[Dict[str, Any]]
                 ) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """(members, solution) with the gaps pointed at a team posted on the forum with these six that fits the replays.
    A posted spread is used only when it lies inside everything the solver proved. Sets row["posted"]."""
    import posted_teams
    members = row["members"]
    found = posted_teams.match(index, members, row["gen"], [row["players"], *row["alts"]]) if index else None
    if not found:
        return members, solution
    row["posted"] = {"own": found["own"], "teams": len(found["teams"]),
                     "link": f"https://pokepast.es/{found['teams'][0]['id']}"}
    members = [dict(m, preferred=posted_teams.preferences(found, m["family"])) for m in members]
    solutions = dict(solution or {})
    for m in members:
        solved = solutions.get(m["family"])
        for nature, evs in posted_teams.spreads(found, m["family"]):
            if solved is None or _fits(solved, nature, evs, row["gen"]):
                solutions[m["family"]] = dict(solved or {}, spread=evs, spread_nature=nature)
                break
    return members, solutions


def _fits(solved: Dict[str, Any], nature: str, evs: Dict[str, int], gen: int) -> bool:
    import ev_infer
    import ev_log
    import ev_solve
    try:
        plus, minus = ev_infer.nature_effect(nature)
        species = ev_log.base_species(solved["species"])
        for stat, ev in evs.items():
            allowed = solved.get("allowed", {}).get(stat)
            if allowed is None:
                continue
            mult = 1.0 if plus == minus else 1.1 if stat == plus else 0.9 if stat == minus else 1.0
            ev = min(252, ev) // 4 * 4
            value = ev if stat == "hp" else ev_solve._stat_value(gen, species, stat, ev, mult, 100)
            if value not in allowed:
                return False
    except (ev_infer.Unsupported, KeyError, ValueError):
        return False
    return True


def posted_note(row: Dict[str, Any]) -> str:
    posted = row.get("posted")
    if not posted:
        return ""
    who = "this player posted" if posted["own"] else f"someone posted ({posted['teams']} fitting)"
    return f"Matches a team {who} on the forum: {posted['link']}"


def build(results: Dict[str, Any], fetch_log: Callable[[str], Optional[str]],
          cache_dir: Optional[str] = None, posted_folder: Optional[str] = None) -> Dict[str, Any]:
    """Rows sorted by games (most used first). Every confirmed game counts, forfeits included."""
    player = results.get("target_player") or "?"
    groups: Dict[Any, List[Dict[str, Any]]] = collections.OrderedDict()
    for match in results.get("confirmed") or []:
        team = game_team(match, fetch_log)
        fmt = to_id(match.get("formatid") or results.get("format"))
        if _champions(fmt):                       # the item clues assume gen 9 items and stats
            team = [dict(m, dodged_hazards=False, outran=False, not_items=set()) for m in team]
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
        row["leads_tera"] = habits_note(members, len(matches))
        if _champions(fmt):
            row["paste_note"] = CHAMPIONS_NOTE
        elif len(members) != SLOTS:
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
    posted: Dict[Any, Any] = {}
    if posted_folder:
        import posted_teams
        posted = posted_teams.load(posted_folder)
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
            row["paste"] = inferred_paste(row, matches, fetch_log, cache_dir, deadline, ready.get(index), posted)
            if not row["paste"]:
                row["paste_note"] = f"no paste for gen {row['gen']}"
        except Exception as exc:   # inference is an extra: it must never cost the sheet
            logger.warning("EV inference failed for a team: %s", type(exc).__name__)
            row["paste_note"] = "EV inference failed"
    for row in rows:                  # teams too little revealed for a paste still get the link to a posted match
        if not row["paste"] and len(row["members"]) == SLOTS and posted and not _champions(row["format"]):
            apply_posted(row, posted, None)
            if row.get("posted"):
                row["paste_note"] += f". {posted_note(row)}"
    return {"player": player, "rows": rows, "library": False}


def cache_dir_for(db_path: str) -> str:
    """Solved teams are kept next to the database, one small file each."""
    return os.path.join(os.path.dirname(os.path.abspath(db_path)), "solver_cache")


def attach(results: Dict[str, Any], db_path: str, links: bool = False) -> Dict[str, Any]:
    """results plus "team_finder", read from the cached logs (read-only). On any failure: results unchanged.
    links: also upload each inferred paste to pokepast.es (public) and put its link in the sheet."""
    try:
        import ev_report
        import posted_teams
        data = build(results, ev_report.db_log_fetcher(db_path), cache_dir_for(db_path),
                     posted_teams.folder_for(db_path))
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
    played = any(row.get("leads_tera") for row in data.get("rows") or [])
    if played:
        heads.insert(heads.index("variants") + 1, "leads / Tera")
    widths = [16, 18, 8, 9] + [SPRITE_COL_WIDTH] * SLOTS + ([30] if linked else []) + ([48, 48] if importable else [48]) + [40, 30] + (
        [44] if library else [])
    if played:
        widths.insert(heads.index("leads / Tera"), 22)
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
                row["revealed"], "\n".join(row["variants"])] + ([row.get("leads_tera")] if played else [])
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
