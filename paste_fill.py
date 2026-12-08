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
LABEL = {"hp": "HP", "atk": "Atk", "def": "Def", "spa": "SpA", "spd": "SpD", "spe": "Spe"}
FORMAT_BONUS = 1.5                       # a set published for the tier being scouted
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


@lru_cache(maxsize=1)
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


def ranked_sets(gen: int, member: Dict[str, Any], fmt: str) -> List[Tuple[float, dict]]:
    by_species, species = _table(PATH).get(str(gen), {}), member["species"]
    base = family(species)               # cosmetic and battle formes share one id: their sets are the base's
    keys = (ev_spreads.species_key(species), base, "keldeoresolute" if base == "keldeo" else base)
    rows = next((by_species[k] for k in keys if k in by_species), [])
    tier = to_id(fmt)
    tier = tier[4:] if tier.startswith("gen") else tier
    item, ability, tera = (_top(member[k]) for k in ("items", "abilities", "teras"))
    out = []
    for weight, formats, slots, items, abilities, teras, spreads, ivs in rows:
        offered = [m for slot in slots for m in slot]
        score = math.log(weight) + FORMAT_BONUS * (tier in formats)
        score -= MOVE_MISS * sum(not any(_same_move(seen, m) for m in offered) for seen in member["moves"])
        score -= ITEM_MISS * bool(item and item not in items)
        score -= OTHER_MISS * (bool(ability and abilities and ability not in abilities)
                               + bool(tera and teras and tera not in teras))
        out.append((score, {"slots": slots, "items": items, "abilities": abilities, "teras": teras,
                            "spreads": spreads, "ivs": ivs}))
    out.sort(key=lambda pair: -pair[0])
    return out


def _moves(member: Dict[str, Any], sets: List[Tuple[float, dict]]) -> Tuple[List[str], int]:
    """The moves seen (the four most used), then the best set's other slots, then whatever the sets run most."""
    moves = [m for m, _ in member["moves"].most_common(4)]
    seen = len(moves)
    if sets:
        best = sets[0][1]["slots"]
        for i, move in enumerate(moves):                    # the exact Hidden Power
            if to_id(move) == "hiddenpower":
                moves[i] = next((m for s in best for m in s if _same_move(move, m)), move)
        for slot in best:
            if len(moves) < 4 and not any(_same_move(have, m) for have in moves for m in slot):
                moves.append(slot[0])
        common: collections.Counter = collections.Counter()
        for score, entry in sets:
            for slot in entry["slots"]:
                for move in slot:
                    common[move] += math.exp(score - sets[0][0]) / len(slot)
        for move, _ in common.most_common():
            if len(moves) < 4 and not any(_same_move(move, have) for have in moves):
                moves.append(move)
    return moves, len(moves) - seen


def _category(gen: int, move: str) -> Optional[str]:
    try:
        return E.move_info(gen, "Hidden Power" if move.startswith("Hidden Power") else move)["cat"]
    except E.Unsupported:
        return None


def _item(gen: int, member: Dict[str, Any], sets, moves: List[str]) -> Optional[str]:
    """The best published item that what was seen does not rule out."""
    status = {to_id(m) for m in moves if _category(gen, m) == "N"}

    def possible(item: str) -> bool:
        if item == BOOTS and member.get("hurt_by_hazards"):
            return False
        if item == "Assault Vest" and status:
            return False
        return not (item.startswith("Choice ") and status - _ON_CHOICE)

    for _, entry in sets:
        for item in entry["items"]:
            if possible(item):
                return item
    return next((i for i in (BOOTS if gen >= 8 else None, "Leftovers", "Life Orb") if i and possible(i)), None)


def _ability(gen: int, species: str, sets) -> Optional[str]:
    legal = E.species_abilities(gen, species)
    for _, entry in sets:
        for ability in entry["abilities"]:                   # a Mega set names the Mega's ability: not importable
            if not legal or ability in legal:
                return ability
    return legal[0] if legal else None


def _fallback_spread(gen: int, species: str) -> Tuple[str, Dict[str, int]]:
    """No evidence and no published set: max the better attack and Speed."""
    try:
        base = E.species_info(gen, species)[0]
    except E.Unsupported:
        base = (0, 1, 0, 0, 0, 0)
    physical = base[1] >= base[3]
    return ("Jolly" if physical else "Timid"), {"atk" if physical else "spa": 252, "spe": 252, "hp": 4}


def _ivs(gen: int, sets, moves: List[str], evs: Dict[str, int]) -> Dict[str, int]:
    """Lowered IVs the set needs: those of its Hidden Power type, else the best published set's low Atk / Speed."""
    physical = any(_category(gen, m) == "P" and to_id(m) != "foulplay" and not m.startswith("Hidden Power")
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


def fill_set(member: Dict[str, Any], solution: Optional[Dict[str, Any]], gen: int, fmt: str) -> Tuple[str, List[str]]:
    """(export text of one Pokemon, what had to be filled in)."""
    species = member["species"]
    if species == "Keldeo-Resolute" and "Secret Sword" not in member["moves"]:
        species = "Keldeo"                                   # the forme needs the move to be importable
    sets = ranked_sets(gen, member, fmt)
    filled: List[str] = []
    moves, added = _moves(member, sets)
    item, ability, tera = (_top(member[k]) for k in ("items", "abilities", "teras"))
    if gen >= 2 and not item:
        item = _item(gen, member, sets, moves)
        filled += ["item"] if item else []
    legal = E.species_abilities(gen, species)
    if ability and legal and ability not in legal:           # one it only gets in battle (Embody Aspect, a Mega's)
        ability = None
    if gen >= 3 and not ability:
        ability = _ability(gen, species, sets)
        if ability and len(E.species_abilities(gen, species)) != 1:
            filled.append("ability")
    if gen == 9 and not tera:
        tera = _OGERPON_TERA.get(species) or next((t for _, entry in sets for t in entry["teras"]), None)
        if not tera:
            try:
                tera = E.species_info(gen, species)[1][0]
            except E.Unsupported:
                pass
        filled += ["Tera type"] if tera else []
    if added:
        filled.append(f"{added} move{'s' if added > 1 else ''}")
    if len(moves) < 4 and not sets:
        filled.append(f"only {len(moves)} moves known (no published set)")
    if solution and solution.get("spread"):                  # fits everything the replays showed
        nature, evs = solution["spread_nature"], solution["spread"]
    else:
        nature, evs = sets[0][1]["spreads"][0] if sets else _fallback_spread(gen, species)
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
    ivs = _ivs(gen, sets, moves, evs)
    if ivs:
        lines.append("IVs: " + " / ".join(f"{ivs[s]} {LABEL[s]}" for s in LABEL if s in ivs))
    lines += [f"- {move}" for move in moves]
    return "\n".join(lines), filled


def team_export(members: List[Dict[str, Any]], solution: Optional[Dict[str, Any]], gen: int, fmt: str
                ) -> Tuple[str, str]:
    """(importable team, a note listing what was filled in)."""
    blocks, notes = [], []
    for member in members:
        text, filled = fill_set(member, (solution or {}).get(member["family"]), gen, fmt)
        blocks.append(text)
        if filled:
            notes.append(f"{member['species']}: {', '.join(filled)}")
    note = "Inferred from public replays: a best guess, not exact. EVs and natures are estimates."
    if notes:
        note += "\nNot seen in the replays, filled from published sets:\n" + "\n".join(notes)
    return "\n\n".join(blocks) + "\n", note
