"""Matches Team Finder rows against the PRIVATE team library. Imported by scout-cli only, never by the bot.

A library team matches when it has the same format, holds every species the replays showed, and every revealed
move, item, ability and Tera type fits its set. One match fills the paste column with its unrevealed parts, each
marked; several matches are listed and nothing is filled. The "revealed only" column is never touched.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import team_library
from team_reveals import STRICT_FORMES, family, move_id, strip_battle_forme, to_id

FROM_LIBRARY = "from library, not revealed"
LISTED = 10
_STAT_LABEL = {"hp": "HP", "atk": "Atk", "def": "Def", "spa": "SpA", "spd": "SpD", "spe": "Spe"}


def _options(value: Optional[str], norm=to_id) -> set:
    """'Leftovers / Rocky Helmet' -> both ids. Empty means the library does not say."""
    return {norm(part) for part in str(value or "").split(" / ") if norm(part)}


def _move_options(moves: List[str]) -> set:
    return {mid for move in moves for mid in _options(move, move_id)}


def pair_sets(members: List[Dict[str, Any]], sets: List[Dict[str, Any]]) -> Optional[List[Dict[str, Any]]]:
    """The library set for each revealed member, or None when some member or revealed detail does not fit."""
    by_family: Dict[str, List[Dict[str, Any]]] = {}
    for s in sets:
        by_family.setdefault(family(s["species"]), []).append(s)
    paired = []
    for m in members:
        candidates = by_family.get(m["family"]) or []
        chosen = next((s for s in candidates if s not in paired and compatible(m, s)), None)
        if chosen is None:
            return None
        paired.append(chosen)
    return paired


def compatible(member: Dict[str, Any], s: Dict[str, Any]) -> bool:
    if member["family"] in STRICT_FORMES and member["seen_in"]:
        if to_id(strip_battle_forme(s["species"])) not in {to_id(f) for f in member["formes"]}:
            return False
    if member["moves"] and not {move_id(x) for x in member["moves"]} <= _move_options(s.get("moves") or []):
        return False
    mega = to_id(s["species"]).endswith(("mega", "megax", "megay"))
    for seen, listed in (("items", s.get("item")), ("abilities", s.get("ability")), ("teras", s.get("tera"))):
        options = _options(listed)
        if seen == "abilities" and mega:
            continue                       # the paste names the mega's ability, the log the one before it
        if options and member[seen] and not {to_id(v) for v in member[seen]} <= options:
            return False
    return True


def confidence(members: List[Dict[str, Any]], gen: int) -> str:
    """How much agreed: revealed moves, item, ability and Tera out of all a six-Pokemon team has."""
    per_mon = 4 + (gen == 0 or gen >= 2) + (gen == 0 or gen >= 3) + (gen == 9)
    seen = sum(min(4, len(m["moves"])) + bool(m["items"]) + bool(m["abilities"]) + bool(m["teras"]) for m in members)
    share = seen / (6 * per_mon)
    level = "high" if share >= 0.6 and len(members) == 6 else "medium" if share >= 0.3 and len(members) == 6 else "low"
    unseen = f"; the {6 - len(members)} unseen Pokemon are this library team's guess" if len(members) < 6 else ""
    return f"{level}: {len(members)}/6 species, {seen}/{6 * per_mon} details revealed, all agree{unseen}"


def find(row: Dict[str, Any], teams: List[team_library.Team]) -> List[Any]:
    """[(team, sets paired with row["members"])] for every library team that fits."""
    members = row["members"]
    if not members:
        return []
    out = []
    for team in teams:
        if team.format != row["format"] or len(team.sets) > 6:     # more than six is a box, not a team
            continue
        paired = pair_sets(members, team.sets)
        if paired is not None:
            out.append((team, paired))
    return out


def label(team: team_library.Team) -> str:
    return f"{team.name or '(no name)'} [{team.source} #{team.position} of {team.total}]"


def _spread(values: Dict[str, int]) -> str:
    return " / ".join(f"{values[k]} {_STAT_LABEL[k]}" for k in team_library.STAT_ORDER if k in values)


def merged_set(member: Optional[Dict[str, Any]], s: Dict[str, Any]) -> str:
    """One paste block: revealed values, then the library's for what was not revealed, named in a comment."""
    added: List[str] = []

    def pick(seen_key: str, listed: Optional[str], what: str) -> str:
        if member and member[seen_key]:
            return member[seen_key].most_common(1)[0][0]
        if listed:
            added.append(what)
        return listed or ""

    species = member["species"] if member else s["species"]
    item = pick("items", s.get("item"), "item")
    ability = pick("abilities", s.get("ability"), "ability")
    tera = pick("teras", s.get("tera"), "Tera type")
    shown = [v for v, _ in member["moves"].most_common(4)] if member else []
    taken = {move_id(v) for v in shown}
    extra = [v for v in s.get("moves") or [] if not _options(v, move_id) & taken][:max(0, 4 - len(shown))]
    if extra:
        added.append("moves " + ", ".join(extra))
    lines = [f"{species} @ {item}" if item else species]
    if ability:
        lines.append(f"Ability: {ability}")
    if tera:
        lines.append(f"Tera Type: {tera}")
    if s.get("evs"):
        lines.append(f"EVs: {_spread(s['evs'])}")
        added.append("EVs")
    if s.get("nature"):
        lines.append(f"{s['nature']} Nature")
        added.append("nature")
    if s.get("ivs"):
        lines.append(f"IVs: {_spread(s['ivs'])}")
        added.append("IVs")
    lines += [f"- {v}" for v in shown + extra]
    note = f"// {FROM_LIBRARY}: {', '.join(added)}" if added else "// everything here was revealed"
    if member is None:
        note = f"// {FROM_LIBRARY}: this whole Pokemon"
    return "\n".join([note] + lines)


def annotate(data: Dict[str, Any], teams: List[team_library.Team]) -> Dict[str, Any]:
    """A copy of the Team Finder data with the "library match" column (and a filled paste on a single match)."""
    rows = []
    for row in data["rows"]:
        row = dict(row)
        found = find(row, teams)
        if len(found) == 1:
            team, paired = found[0]
            row["library"] = f"{label(team)}\n{confidence(row['members'], row['gen'])}"
            rest = [s for s in team.sets if s not in paired]
            row["paste"] = "\n\n".join([merged_set(m, s) for m, s in zip(row["members"], paired)]
                                       + [merged_set(None, s) for s in rest])
            row["library_matches"] = 1
        else:
            row["library_matches"] = len(found)
            if found:
                names = [label(t) for t, _ in found[:LISTED]]
                if len(found) > LISTED:
                    names.append(f"... and {len(found) - LISTED} more")
                row["library"] = (f"{len(found)} library teams fit, none chosen\n{confidence(row['members'], row['gen'])}\n"
                                  + "\n".join(names))
            else:
                row["library"] = "no match"
        rows.append(row)
    return dict(data, rows=rows, library=True)
