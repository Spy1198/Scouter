"""Typical spreads from the PRIVATE team library for the Team Finder paste, kept inside what the replays prove.

Imported by scout-cli (--use-team-library) only, never by the bot. For each Pokemon of a solved team, the prior is the
EV spreads and natures that library teams of the same format give a set compatible with what was revealed, counted
once per distinct team. Spreads the EV solver rules out are dropped; the solver's ranges are never changed.
A spread is shown only when MIN_TEAMS or more library teams have it, with that number (n=).
Every EV / nature line says how it is known: proven (locked by evidence), constrained (inside the feasible range)
or typical (library prior, not proven). When no library set holds every move the Pokemon showed, sets holding its
most-used moves are tried instead, and everything taken from them is labelled library guess.
"""
from __future__ import annotations

import collections
import math
import time
from typing import Any, Dict, List, Optional, Tuple

import ev_infer as E
import ev_log
import ev_solve
import library_match
import paste_fill
import team_library
from team_reveals import family

CLOSE = 0.6          # another spread this share as popular as the first is shown as an alternative
SHOWN = 3
MIN_TEAMS = 5        # a spread with fewer library teams behind it is not shown
MIN_FILL = 2         # an item / move / ability / Tera type needs this many to fill a gap of the importable team
TOP_MOVES = 4
HEADER = "// EVs / natures marked typical or library guess come from your library, not from the replays"

Spread = Tuple[str, Tuple[int, ...]]        # (nature or "" for neutral, EVs in STATS order)


def index(teams: List[team_library.Team], fmt: str) -> Dict[str, List[Tuple[int, Dict[str, Any]]]]:
    """family -> [(team number, set)] for every library team of this format. More than six sets is a box, not a team."""
    out: Dict[str, List[Tuple[int, Dict[str, Any]]]] = collections.defaultdict(list)
    for number, team in enumerate(teams):
        if team.format == fmt and len(team.sets) <= 6:
            for s in team.sets:
                out[family(s["species"])].append((number, s))
    return out


def spread_of(s: Dict[str, Any]) -> Optional[Spread]:
    evs = s.get("evs") or {}
    if not evs:
        return None                         # the library does not say
    nature = s.get("nature") or ""
    try:
        if nature:
            plus, minus = E.nature_effect(nature)
            if plus == minus:
                nature = ""                 # all neutral natures are the same spread
    except E.Unsupported:
        return None
    return nature, tuple(min(252, int(evs.get(k, 0))) // 4 * 4 for k in ev_solve.STATS)


def prior(member: Dict[str, Any], entries: List[Tuple[int, Dict[str, Any]]]) -> collections.Counter:
    """Spread -> number of distinct library teams with it, over sets that fit everything the replays revealed."""
    seen = set()
    for number, s in entries:
        spread = spread_of(s)
        if spread is not None and library_match.compatible(member, s):
            seen.add((number, spread))
    return collections.Counter(spread for _, spread in seen)


def matching(member: Dict[str, Any], entries: List[Tuple[int, Dict[str, Any]]]) -> Tuple[collections.Counter, bool]:
    """(spread counts, is it a guess). A guess: no set holds every move shown, so only the most-used ones are asked."""
    counts = prior(member, entries)
    if counts or len(member["moves"]) <= TOP_MOVES:
        return counts, False
    top = collections.Counter(dict(member["moves"].most_common(TOP_MOVES)))
    return prior(dict(member, moves=top), entries), True


def _mult(nature: str, stat: str) -> float:
    return E.nature_mult(nature, stat) if nature else 1.0


def fits(spread: Spread, solution: Dict[str, Any], gen: int) -> bool:
    """Is this spread inside everything the solver proved? Stat by stat, plus the nature when only one is possible."""
    nature, evs = spread
    if solution.get("nature"):
        want, got = E.nature_effect(solution["nature"]), E.nature_effect(nature) if nature else (None, None)
        if (want if want[0] != want[1] else (None, None)) != got:
            return False
    species = ev_log.base_species(solution["species"])
    for stat, ev in zip(ev_solve.STATS, evs):
        allowed = solution.get("allowed", {}).get(stat)
        if allowed is None:
            continue
        value = ev if stat == "hp" else ev_solve._stat_value(gen, species, stat, ev, _mult(nature, stat), 100)
        if value not in allowed:
            return False
    return True


def choose(counts: collections.Counter, solution: Dict[str, Any], gen: int) -> List[Tuple[Spread, int]]:
    """The most popular spreads that fit the evidence and have MIN_TEAMS: the first, plus any close behind it."""
    fitting = sorted(((n, spread) for spread, n in counts.items() if n >= MIN_TEAMS and fits(spread, solution, gen)),
                     key=lambda item: (-item[0], item[1]))
    if not fitting:
        return []
    needed = math.ceil(CLOSE * fitting[0][0])
    return [(spread, n) for n, spread in fitting if n >= needed][:SHOWN]


def _evs_text(evs: Tuple[int, ...]) -> str:
    return " / ".join(f"{ev} {ev_solve.LABEL[s]}" for s, ev in zip(ev_solve.STATS, evs) if ev) or "none"


def _stat_label(stat: str, solution: Dict[str, Any]) -> str:
    r = solution["ranges"][stat]
    if r["label"] == "no evidence":
        return ""
    span = f"{r['lo']}-{r['hi']}" if r["lo"] != r["hi"] else str(r["lo"])
    if "stat" in r:
        span += f", stat {r['stat'][0]}-{r['stat'][1]}"
    return f"proven (locked {span})" if r["label"] == "locked" else f"constrained (feasible {span})"


def block(member: Dict[str, Any], solution: Optional[Dict[str, Any]], counts: collections.Counter, gen: int,
          fmt: str, has_format: bool, guess: bool = False) -> str:
    if solution is None:
        return ev_solve.set_text(member, None, gen)
    chosen = choose(counts, solution, gen) if has_format else []
    lines = ev_solve.head_lines(member, gen)
    notes: List[str] = []
    total = sum(counts.values())
    kind = "library guess" if guess else "typical (not proven)"
    among = f" with its {TOP_MOVES} most-used moves (it showed {len(member['moves'])})" if guess else ""
    if chosen:
        (nature, evs), n = chosen[0]
        lines.append(f"EVs: {_evs_text(evs)}")
        if nature:
            lines.append(f"{nature} Nature")
        what = "library guess" if guess else "typical (library prior, not proven)"
        notes.append(f"// spread: {what}, n={n} of {total} library team(s){among or ' that match'}")
        for stat, ev in zip(ev_solve.STATS, evs):
            proved = "" if guess else _stat_label(stat, solution)      # a guess is never called proven
            if ev or _stat_label(stat, solution):
                notes.append(f"//   {ev} {ev_solve.LABEL[stat]}: {proved or f'{kind}, n={n}'}")
        how = "proven (the only nature the evidence allows)" if solution.get("nature") and not guess \
            else f"{kind}, n={n}"
        notes.append(f"//   {nature or 'neutral'} nature: {how}")
        for (other_nature, other_evs), other_n in chosen[1:]:
            notes.append(f"// alternative, {kind}: {_evs_text(other_evs)}, "
                         f"{other_nature or 'neutral'} nature, n={other_n}")
    else:
        fitting = [n for spread, n in counts.items() if has_format and fits(spread, solution, gen)]
        if not has_format:
            notes.append(f"// no library data for {fmt}")
        elif fitting:
            notes.append(f"// no library spread shown: under {MIN_TEAMS} teams for each one that fits "
                         f"(best n={max(fitting)}{among})")
        elif total:
            notes.append(f"// no library spread fits the evidence ({total} matching library team(s){among})")
        else:
            notes.append("// no library set with these moves / item / ability for this Pokemon")
        if solution["evs"]:                      # the solver's own answer, never a template
            lines.append("EVs: " + " / ".join(f"{solution['evs'][s]} {ev_solve.LABEL[s]}"
                                              for s in ev_solve.STATS if s in solution["evs"]))
            if solution.get("nature"):
                lines.append(f"{solution['nature']} Nature")
            notes.append("// the solver's most likely spread:")
            notes += [f"//   {solution['evs'][s]} {ev_solve.LABEL[s]}: {_stat_label(s, solution)}"
                      for s in ev_solve.STATS if s in solution["evs"]]
    ranges = [x for x in ev_solve.range_text(solution).split("\n") if not x.startswith("// nature:")]
    return "\n".join(lines + ev_solve.move_lines(member) + notes + ranges)


def team_paste(row: Dict[str, Any], by_family: Dict[str, List[Tuple[int, Dict[str, Any]]]]) -> str:
    gen, solution = row["gen"], row["solution"]
    blocks = [ev_solve.HEADER, HEADER]
    if not by_family:
        blocks.append(f"// no library data for {row['format']}")
    for m in row["members"]:
        counts, guess = matching(m, by_family.get(m["family"], []))
        blocks.append(block(m, solution.get(m["family"]), counts, gen, row["format"], bool(by_family), guess))
    return "\n\n".join(blocks)


def preferences(member: Dict[str, Any], entries: List[Tuple[int, Dict[str, Any]]]) -> Dict[str, List[str]]:
    """What the library's sets that fit the replays run, most common first: items, moves, abilities, Tera types.
    Only values at least MIN_FILL distinct library teams have."""
    seen: Dict[str, set] = {part: set() for part in "imat"}
    for number, s in entries:
        if not library_match.compatible(member, s):
            continue
        for part, values in (("i", [s.get("item")]), ("m", s.get("moves") or []), ("a", [s.get("ability")]),
                             ("t", [s.get("tera")])):
            seen[part].update((number, value) for value in values if value)
    counts = {part: collections.Counter(value for _, value in pairs) for part, pairs in seen.items()}
    return {part: [v for v, n in sorted(c.items(), key=lambda kv: (-kv[1], kv[0])) if n >= MIN_FILL]
            for part, c in counts.items()}


def importable(row: Dict[str, Any], by_family: Dict[str, List[Tuple[int, Dict[str, Any]]]]) -> Tuple[str, str]:
    """The complete team for the PRIVATE report: gaps from the library where it has the set, else public sets."""
    members, solutions = [], {}
    for m in row["members"]:
        entries = by_family.get(m["family"], [])
        members.append(dict(m, preferred=preferences(m, entries)))
        solved = row["solution"].get(m["family"])
        if solved is None:
            continue
        chosen = choose(matching(m, entries)[0], solved, row["gen"]) if by_family else []
        if chosen:
            (nature, evs), _ = chosen[0]
            solved = dict(solved, spread=dict(zip(ev_solve.STATS, evs)), spread_nature=nature or None)
        solutions[m["family"]] = solved
    text, note = paste_fill.team_export(members, solutions, row["gen"], row["format"])
    return text, "PRIVATE: filled from your library where it has the set. Do not share.\n" + note


def known_opponents(matches: List[Dict[str, Any]], teams: List[team_library.Team], fmt: str, gen: int,
                    seen: Optional[Dict[Any, Any]] = None, fetch_log=None,
                    deadline: Optional[float] = None) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """{(replay id, family): {"nature", "evs", "ivs"}} for the opponents whose six species fit exactly one library team.

    Only a full six-species side that exactly one library team fits is used, and only the sets that list EVs. That
    is not proof: on exact-HP tournament replays the library spread gave the opponent's real max HP 88% of the time
    (the player ran a variant of a library team). So with fetch_log, each game's library spreads are checked against
    what that game itself shows about the opponent (its own EV solve), and a game where any of them is ruled out is
    not used at all (a variant). That halved the wrong ones (11% -> 6.5%). A game not checked in time is not used.
    `seen` memoises the library search by revealed sets."""
    import team_finder
    known: Dict[Tuple[str, str], Dict[str, Any]] = {}
    seen = {} if seen is None else seen
    for match in matches:
        rid = match.get("replay_id")
        entries = [e for e in match.get("opponent_team") or [] if isinstance(e, dict) and e.get("species") and not e.get("seen_only")]
        if not rid or not entries:
            continue
        members = team_finder.aggregate([[team_finder._entry_to_member(e) for e in entries]])
        if len(members) != 6:
            continue
        key = (fmt, tuple(sorted((m["family"], tuple(sorted(m["moves"])), tuple(sorted(m["items"])),
                                  tuple(sorted(m["abilities"])), tuple(sorted(m["teras"]))) for m in members)))
        if key not in seen:
            found = library_match.find({"members": members, "format": fmt, "gen": gen}, teams)
            seen[key] = ([(m["family"], s) for m, s in zip(members, found[0][1])] if len(found) == 1 else [])
        game = {(rid, fam): {"nature": s.get("nature") or "", "evs": dict(s["evs"]), "ivs": dict(s.get("ivs") or {})}
                for fam, s in seen[key] if s.get("evs")}
        if game and fetch_log is not None:
            if deadline is not None and time.monotonic() > deadline:
                continue
            try:
                if contradicted(game, match, fetch_log, gen, fmt, deadline):
                    continue
            except Exception:                      # not checked: not used
                continue
        known.update(game)
    return known


def contradicted(game: Dict[Tuple[str, str], Dict[str, Any]], match: Dict[str, Any], fetch_log, gen: int, fmt: str,
                 deadline: Optional[float] = None) -> bool:
    """Does the game itself rule out any of these library spreads for the opponent? (The opponent's side of the game
    solved as if it were the one scouted: a library stat outside what it allows cannot be the real one.)"""
    import team_finder
    from team_reveals import extract_reveals, to_id
    rid = match["replay_id"]
    log = fetch_log(rid)
    reveals = extract_reveals(log) if log else None
    if not reveals:
        return False                               # no log: the re-solve cannot use this game's hits either
    side = next((s for s, name in reveals["players"].items() if to_id(name) != to_id(match.get("player"))), None)
    if side is None:
        return True
    members = team_finder.aggregate([reveals[side]])
    solution = ev_solve.solve_team(gen, members, [{"replay_id": rid, "player": reveals["players"][side],
                                                   "formatid": fmt}], fetch_log, deadline)
    if any(s["counts"].get("out of time") for s in solution.values()):
        return True                                # only partly checked
    for (_, fam), spread in game.items():
        got = solution.get(fam)
        if not got:
            continue
        species = ev_log.base_species(got["species"])
        for stat, allowed in got["allowed"].items():
            mine = ev_solve.known_value(gen, species, stat, spread)
            if stat == "hp":
                base = E.species_info(gen, species)[0][0]
                allowed = [E.calc_hp(base, ev) for ev in allowed]
            if mine is not None and mine not in set(allowed):
                return True
    return False


def refine(data: Dict[str, Any], results: Dict[str, Any], fetch_log, teams: List[team_library.Team],
           posted: Optional[Dict[Any, Any]] = None, deadline: Optional[float] = None) -> Dict[str, Any]:
    """A copy of the Team Finder data where each solved team is solved again with the exact spreads of the opponents
    the library identifies, which tightens the team's own EV ranges. Rows with no identified opponent, or whose
    new solution contradicts nothing but also adds nothing, keep their rows. Adds "opponents_known" (games) to a row."""
    import team_finder
    by_id = {m.get("replay_id"): m for m in results.get("confirmed") or [] if m.get("replay_id")}
    seen: Dict[Any, Any] = {}
    rows = []
    tally: collections.Counter = collections.Counter()      # what happened, for the scout-cli console line
    for row in data["rows"]:
        row = dict(row)
        matches = [by_id[r] for r in row.get("replay_ids") or [] if r in by_id]
        if not row.get("solution"):
            tally["not solved"] += 1
        elif not matches:
            tally["no games"] += 1
        elif deadline is not None and time.monotonic() >= deadline:
            tally["out of time"] += 1
        else:
            known = known_opponents(matches, teams, row["format"], row["gen"], seen, fetch_log, deadline)
            tally["no opponent identified" if not known else "re-solved"] += 1
            if known:
                try:
                    solution = ev_solve.solve_team(row["gen"], row["members"], matches, fetch_log, deadline, known)
                    old_paste = row["paste"]
                    row["paste"] = team_finder.inferred_paste(row, matches, fetch_log, None, deadline, solution, posted)
                    row["opponents_known"] = len({rid for rid, _ in known})
                    note = (f"// PRIVATE: re-solved with the exact spreads of opponents your library identified"
                            f" ({row['opponents_known']} game{'' if row['opponents_known'] == 1 else 's'})."
                            f" Not proof: about 1 in 15 is a variant with other EVs")
                    row["paste_note"] = ((row.get("paste_note") or "") + "\n" if row.get("paste_note") else "") + note[3:]
                    # the sheet shows paste_note only when there is no paste: the note goes in the evidence text too
                    row["resolve_note"] = note           # apply() rebuilds the paste: it puts this back on top
                    row["paste"] = f"{note}\n{row['paste']}" if row["paste"] else old_paste
                except Exception as exc:           # an extra: the normal solution stays
                    tally["re-solved"] -= 1
                    tally[f"failed ({type(exc).__name__})"] += 1
        rows.append(row)
    return dict(data, rows=rows, library_resolve=dict(+tally))


def apply(data: Dict[str, Any], teams: List[team_library.Team]) -> Dict[str, Any]:
    """A copy of the annotated Team Finder data with library priors in the paste column.

    Rows that matched exactly one library team keep that team's paste; rows without a solved paste are left alone."""
    indexes: Dict[str, Dict[str, List[Tuple[int, Dict[str, Any]]]]] = {}
    rows = []
    for row in data["rows"]:
        row = dict(row)
        if row.get("library_matches") == 1:
            row.pop("importable", None)      # the paste column then holds the library team
        if row.get("paste") and row.get("solution") and row.get("library_matches") != 1:
            fmt = row["format"]
            if fmt not in indexes:
                indexes[fmt] = index(teams, fmt)
            row["paste"] = team_paste(row, indexes[fmt])
            if row.get("resolve_note"):
                row["paste"] = f"{row['resolve_note']}\n{row['paste']}"
            row["importable"], row["import_note"] = importable(row, indexes[fmt])
        rows.append(row)
    return dict(data, rows=rows)
