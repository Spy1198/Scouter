"""A complete, importable Showdown export of an inferred team: what the replays showed, with every gap filled.

Gaps are filled from Smogon's public sets and sample teams (paste_sets.json, built by tools/build_ev_spreads.py; never
the private team library): the published set that best agrees with what was seen. EVs and nature come from ev_solve
when the replays gave any evidence about them. Every filled part is listed, so a guess is never passed off as seen.
"""
from __future__ import annotations

import collections
import json
import math
import os
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple

import ev_infer as E
import ev_spreads
from team_reveals import family, to_id

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "paste_sets.json")
USAGE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "paste_usage.json")
LABEL = {"hp": "HP", "atk": "Atk", "def": "Def", "spa": "SpA", "spd": "SpD", "spe": "Spe"}
FORMAT_BONUS = 1.5                       # a set published for the tier being scouted
MATE_BONUS = 0.5                         # per teammate shared with a sample team that ran the set
# usage statistics against published sets, per part, when both say something (tuned on held-out sample teams)
USAGE_SHARE = {"m": 0.25, "i": 0.25, "a": 0.3, "t": 0.6}
HABIT_WEIGHT = 2.0                       # what this player gave the same Pokemon on their other teams
SOFTEN = 0.7                             # <1 leans on the sets that agree best
MOVE_MISS, ITEM_MISS, OTHER_MISS = 2.0, 2.0, 1.0
BOOTS = "Heavy-Duty Boots"
# status moves that are still run on a Choice item
_ON_CHOICE = frozenset(("trick", "switcheroo", "healingwish", "memento", "partingshot", "sleeptalk"))
# IVs that give each Hidden Power type (the others are 31)
_OGERPON_TERA = {"Ogerpon": "Grass", "Ogerpon-Wellspring": "Water", "Ogerpon-Hearthflame": "Fire",
                 "Ogerpon-Cornerstone": "Rock"}       # the only Tera type each of them can have
_HP_IVS = {"Bug": "atk def spd", "Dark": "", "Dragon": "atk", "Electric": "spa", "Fighting": "def spa spd spe",
           "Fire": "atk spa spe", "Flying": "hp atk def spa spd", "Ghost": "def spd", "Grass": "atk spa",
           "Ground": "spa spd", "Ice": "atk def", "Poison": "def spa spd", "Psychic": "atk spe", "Rock": "def spd spe",
           "Steel": "spd", "Water": "atk def spa"}


@lru_cache(maxsize=None)
def _table(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _top(counter) -> Optional[str]:
    return counter.most_common(1)[0][0] if counter else None


def _same_move(a: str, b: str) -> bool:
    """'Hidden Power' as a replay prints it is 'Hidden Power Ice' in a set."""
    a, b = to_id(a), to_id(b)
    return a == b or (a == "hiddenpower" and b.startswith(a)) or (b == "hiddenpower" and a.startswith(b))


def _tier(fmt: str) -> str:
    tier = to_id(fmt)
    return tier[4:] if tier.startswith("gen") else tier


def _keys(species: str) -> Tuple[str, ...]:
    base = family(species)               # cosmetic and battle formes share one id: their sets are the base's
    return (ev_spreads.species_key(species), base, "keldeoresolute" if base == "keldeo" else base)


def ranked_sets(gen: int, member: Dict[str, Any], fmt: str, mates=()) -> List[Tuple[float, dict]]:
    by_species = _table(PATH).get(str(gen), {})
    rows = next((by_species[k] for k in _keys(member["species"]) if k in by_species), [])
    tier, mates = _tier(fmt), set(mates)
    item, ability, tera = (_top(member[k]) for k in ("items", "abilities", "teras"))
    out = []
    for weight, formats, slots, items, abilities, teras, spreads, ivs, with_ in rows:
        offered = [m for slot in slots for m in slot]
        score = math.log(weight) + FORMAT_BONUS * (tier in formats) + MATE_BONUS * len(mates.intersection(with_))
        score -= MOVE_MISS * sum(not any(_same_move(seen, m) for m in offered) for seen in member["moves"])
        score -= ITEM_MISS * bool(item and item not in items)
        score -= OTHER_MISS * (bool(ability and abilities and ability not in abilities)
                               + bool(tera and teras and tera not in teras))
        out.append((score, {"slots": slots, "items": items, "abilities": abilities, "teras": teras,
                            "spreads": spreads, "ivs": ivs}))
    out.sort(key=lambda pair: -pair[0])
    return out


def usage_row(gen: int, species: str, fmt: str) -> Dict[str, Any]:
    """The usage statistics of this Pokemon in the scouted tier, else in the biggest tier that has it."""
    tiers = _table(USAGE_PATH).get(str(gen), {})
    for tier in (_tier(fmt), "ou", "uu", "ru", "nu", "pu", "zu", "ubers", "anythinggoes"):
        table = tiers.get(tier) or {}
        for key in _keys(species):
            if key in table:
                return table[key]
    return {}


def ranked(sets: List[Tuple[float, dict]], usage: Dict[str, Any], field: str, part: str) -> List[str]:
    """Every value of one part (item, ability, Tera type or move), likeliest first: the published sets that agree
    with what was seen, blended with how often the tier runs it."""
    votes: collections.Counter = collections.Counter()
    for score, entry in sets:
        weight = math.exp((score - sets[0][0]) / SOFTEN)
        groups = entry["slots"] if part == "m" else [entry[field]]
        for group in groups:
            for value in group:
                votes[value] += weight / len(group)
    total = sum(math.exp((score - sets[0][0]) / SOFTEN) for score, _ in sets) or 1.0
    used = usage.get(part) or {}
    share = (USAGE_SHARE[part] if sets else 1.0) if used else 0.0
    names = {to_id(v): v for v in votes}
    value = collections.Counter({v: (1 - share) * votes[v] / total for v in votes})
    for name, percent in used.items():
        value[names.get(to_id(name), name)] += share * percent / 100
    return [v for v, _ in sorted(value.items(), key=lambda kv: (-kv[1], kv[0]))]


def _moves(member: Dict[str, Any], sets: List[Tuple[float, dict]], usage: Dict[str, Any]) -> Tuple[List[str], int]:
    """The moves seen (the four most used), then the likeliest of the rest."""
    moves = [m for m, _ in member["moves"].most_common(4)]
    seen = len(moves)
    likely = _preferred(member, "m", ranked(sets, usage, "slots", "m"))
    for i, move in enumerate(moves):                    # the exact Hidden Power
        if to_id(move) == "hiddenpower":
            moves[i] = next((m for m in likely if m.startswith("Hidden Power ")), move)
    # moves the best set offers instead of each other ("Roost or Recover") are not both added
    either = [set(slot) for slot in sets[0][1]["slots"] if len(slot) > 1] if sets else []
    for move in likely:
        if len(moves) >= 4:
            break
        if any(_same_move(move, have) or (move.startswith("Hidden Power") and have.startswith("Hidden Power"))
               for have in moves):
            continue
        if any(move in group and group.intersection(moves) for group in either):
            continue
        moves.append(move)
    return moves, len(moves) - seen


def _category(gen: int, move: str) -> Optional[str]:
    try:                 # the move data starts at gen 6; status or not is the same before it
        return E.move_info(max(gen, 6), "Hidden Power" if move.startswith("Hidden Power") else move)["cat"]
    except E.Unsupported:
        return None


def _with_habits(likely: List[str], habits: Dict[str, float]) -> List[str]:
    """habits: {item: share of the player's other teams with this Pokemon that showed it}."""
    if not habits:
        return likely
    score = {item: 1.0 / (1 + rank) for rank, item in enumerate(likely)}
    for item, share in habits.items():
        score[item] = score.get(item, 0.0) + HABIT_WEIGHT * share
    return sorted(score, key=lambda item: -score[item])


def _preferred(member: Dict[str, Any], part: str, likely: List[str]) -> List[str]:
    """member["preferred"][part] goes first (library_prior: what the private team library runs; never the bot)."""
    first = (member.get("preferred") or {}).get(part) or []
    return first + [value for value in likely if value not in first]


def _item(gen: int, member: Dict[str, Any], likely: List[str], moves: List[str]) -> Optional[str]:
    """The likeliest item that what was seen does not rule out."""
    status = {to_id(m) for m in moves if _category(gen, m) == "N"}

    def possible(item: str) -> bool:
        if item == BOOTS and member.get("hurt_by_hazards"):
            return False
        if item in member.get("not_items", ()):
            return False
        if item == "Assault Vest" and status:
            return False
        return not (item.startswith("Choice ") and status - _ON_CHOICE)

    fallback = [i for i, since in ((BOOTS, 8), ("Leftovers", 2), ("Life Orb", 4)) if gen >= since]
    return next((item for item in likely + fallback if possible(item)), None)


def _ability(gen: int, species: str, likely: List[str]) -> Optional[str]:
    legal = E.species_abilities(gen, species) if gen >= 6 else []
    for ability in likely:                   # a Mega set names the Mega's ability: not importable
        if not legal or ability in legal:
            return ability
    known = legal or E.species_abilities(6, species)     # nothing published: its first ability
    return known[0] if known else None


def _fallback_spread(gen: int, species: str) -> Tuple[str, Dict[str, int]]:
    """No evidence and no published set: max the better attack and Speed."""
    try:
        base = E.species_info(max(gen, 6), species)[0]
    except E.Unsupported:
        base = (0, 1, 0, 0, 0, 0)
    physical = base[1] >= base[3]
    return ("Jolly" if physical else "Timid"), {"atk" if physical else "spa": 252, "spe": 252, "hp": 4}


def _ivs(gen: int, sets, moves: List[str], evs: Dict[str, int]) -> Dict[str, int]:
    """Lowered IVs the set needs: those of its Hidden Power type, else the best published set's low Atk / Speed."""
    physical = gen >= 4 and any(_category(gen, m) == "P" and to_id(m) != "foulplay" and not m.startswith("Hidden Power")
                   for m in moves)
    published = sets[0][1]["ivs"] if sets else {}
    low_atk = published.get("atk", 31) < 31 and not physical and not evs.get("atk")
    kind = next((m[len("Hidden Power "):] for m in moves if m.startswith("Hidden Power ")), None)
    if kind in _HP_IVS:
        ivs = {s: 30 for s in _HP_IVS[kind].split()}
        if low_atk:
            ivs["atk"] = 0 if "atk" in ivs else 1             # same parity, so the type stays
        return ivs
    ivs = {"atk": published["atk"]} if low_atk else {}
    if published.get("spe", 31) < 31 and not evs.get("spe"):
        ivs["spe"] = published["spe"]
    return ivs


def fill_set(member: Dict[str, Any], solution: Optional[Dict[str, Any]], gen: int, fmt: str, mates=(),
             taken=()) -> Tuple[str, List[str]]:
    """(export text of one Pokemon, what had to be filled in). mates: the team's other species; taken: items a
    teammate already holds that a team has only one of."""
    species = member["species"]
    if species == "Keldeo-Resolute" and "Secret Sword" not in member["moves"]:
        species = "Keldeo"                                   # the forme needs the move to be importable
    sets = ranked_sets(gen, member, fmt, [ev_spreads.species_key(m) for m in mates])
    usage = usage_row(gen, species, fmt)
    filled: List[str] = []
    moves, added = _moves(member, sets, usage)
    item, ability, tera = (_top(member[k]) for k in ("items", "abilities", "teras"))
    if gen >= 2 and not item:
        likely = _preferred(member, "i", _with_habits(ranked(sets, usage, "items", "i"),
                                                      member.get("habit_items") or {}))
        item = _item(gen, member, [i for i in likely if not (_one_per_team(i) & set(taken))], moves)
        filled += ["item"] if item else []
    legal = E.species_abilities(gen, species) if gen >= 6 else []
    if ability and legal and ability not in legal:           # one it only gets in battle (Embody Aspect, a Mega's)
        ability = None
    if gen >= 3 and not ability:
        ability = _ability(gen, species, _preferred(member, "a", ranked(sets, usage, "abilities", "a")))
        if ability and len(legal) != 1:
            filled.append("ability")
    if gen == 9 and not tera:
        tera = _OGERPON_TERA.get(species) or next(iter(_preferred(member, "t", ranked(sets, usage, "teras", "t"))), None)
        if not tera:
            try:
                tera = E.species_info(gen, species)[1][0]
            except E.Unsupported:
                pass
        filled += ["Tera type"] if tera else []
    if added:
        filled.append(f"{added} move{'s' if added > 1 else ''}")
    if len(moves) < 4 and not sets and not usage:
        filled.append(f"only {len(moves)} moves known (no published set)")
    nature, evs = None, {}
    if gen >= 3:                                             # gens 1 and 2 have neither natures nor an EV limit
        if solution and solution.get("spread"):              # fits everything the replays showed
            nature, evs = solution["spread_nature"], solution["spread"]
        else:
            published = sets[0][1]["spreads"] if sets else []
            if published:
                nature, evs = published[0]
            elif usage.get("s"):
                nature, evs = usage["s"][0][0], dict(zip(LABEL, usage["s"][0][1]))
            else:
                nature, evs = _fallback_spread(gen, species)
            filled.append("EVs and nature")

    lines = [f"{species} @ {item}" if item else species]
    if ability:
        lines.append(f"Ability: {ability}")
    if tera:
        lines.append(f"Tera Type: {tera}")
    spent = [f"{evs[s]} {LABEL[s]}" for s in LABEL if evs.get(s)]
    if spent:
        lines.append("EVs: " + " / ".join(spent))
    if nature:
        lines.append(f"{nature} Nature")
    ivs = _ivs(gen, sets, moves, evs) if gen >= 3 else {}
    if ivs:
        lines.append("IVs: " + " / ".join(f"{ivs[s]} {LABEL[s]}" for s in LABEL if s in ivs))
    lines += [f"- {move}" for move in moves]
    return "\n".join(lines), filled


def _one_per_team(item: Optional[str]) -> set:
    """A team runs one Mega Stone and one Z-Crystal."""
    if not item:
        return set()
    if item.endswith("ium Z"):
        return {"Z-Crystal"}
    mega = item != "Eviolite" and (item.endswith("ite") or item.endswith(("ite X", "ite Y")))
    return {"Mega Stone"} if mega else set()


def team_export(members: List[Dict[str, Any]], solution: Optional[Dict[str, Any]], gen: int, fmt: str
                ) -> Tuple[str, str]:
    """(importable team, a note listing what was filled in)."""
    blocks, notes = [], []
    taken: set = set()
    for member in members:
        taken |= _one_per_team(_top(member["items"]))
    for member in members:
        mates = [m["species"] for m in members if m is not member]
        text, filled = fill_set(member, (solution or {}).get(member["family"]), gen, fmt, mates, taken)
        if "item" in filled:
            taken |= _one_per_team(text.split("\n")[0].split(" @ ")[-1])
        blocks.append(text)
        if filled:
            notes.append(f"{member['species']}: {', '.join(filled)}")
    note = "Inferred from public replays: a best guess, not exact."
    if gen >= 3:
        note += " EVs and natures are estimates."
    if notes:
        note += "\nNot seen in the replays, filled from published sets:\n" + "\n".join(notes)
    return "\n\n".join(blocks) + "\n", note
