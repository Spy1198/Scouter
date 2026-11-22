"""Reverse EV inference: pure functions, no network, no database.

Stage A (this part): static data access, stat formulas and the damage formula for gens 6-8.
Everything here is validated against the real Pokemon Showdown sim by test_ev_damage.py.

Anything this module cannot calculate exactly raises Unsupported; callers must treat that as
"skip, say so", never as a guess.
"""
from __future__ import annotations

import itertools
import json
import math
import os
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Dict, List, Optional, Tuple

DATA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ev_data.json")
SUPPORTED_GENS = (6, 7, 8)          # gen 9 is added in a later stage
STATS = ("hp", "atk", "def", "spa", "spd", "spe")


class Unsupported(Exception):
    """The situation cannot be calculated reliably; skip it."""


# ----------------------------------------------------------------------------- data
@lru_cache(maxsize=1)
def _raw() -> dict:
    with open(DATA_PATH, encoding="utf-8") as fh:
        return json.load(fh)


@lru_cache(maxsize=None)
def _species_table(gen: int) -> dict:
    raw = _raw()["species"]
    table = dict(raw["9"])
    if gen != 9:
        for name, val in raw[str(gen)].items():
            if val is None:
                table.pop(name, None)
            else:
                table[name] = val
    return table


@lru_cache(maxsize=None)
def _move_table(gen: int) -> dict:
    raw = _raw()["moves"]
    table = dict(raw["9"])
    if gen != 9:
        for name, val in raw[str(gen)].items():
            if val is None:
                table.pop(name, None)
            else:
                table[name] = val
    return table


@lru_cache(maxsize=None)
def _chart(gen: int) -> dict:
    c = _raw()["chart"][str(gen)]
    return _raw()["chart"]["9"] if c == "same" else c


@lru_cache(maxsize=None)
def _nfe(gen: int) -> frozenset:
    nfe = _raw()["nfe"]
    s = set(nfe["9"])
    if gen != 9:
        s |= set(nfe[str(gen)]["add"])
        s -= set(nfe[str(gen)]["remove"])
    return frozenset(s)


def species_info(gen: int, species: str) -> Tuple[Tuple[int, ...], Tuple[str, ...]]:
    row = _species_table(gen).get(species)
    if row is None:
        raise Unsupported(f"unknown species {species!r} in gen{gen}")
    return tuple(row[:6]), tuple(row[6:])


def move_info(gen: int, move: str) -> dict:
    row = _move_table(gen).get(move)
    if row is None:
        raise Unsupported(f"unknown move {move!r} in gen{gen}")
    return {"bp": row[0], "type": row[1], "cat": row[2], "priority": row[3],
            "flags": set(f for f in row[4].split(",") if f)}


def nature_effect(nature: str) -> Tuple[Optional[str], Optional[str]]:
    row = _raw()["natures"].get(nature)
    if row is None:
        raise Unsupported(f"unknown nature {nature!r}")
    return row[0], row[1]


def type_steps(gen: int, move_type: str, def_types: Tuple[str, ...]) -> Optional[int]:
    """Effectiveness as the sim stores it: sum of +1 (super effective) / -1 (resisted) per type.
    None means immune."""
    chart = _chart(gen)
    total = 0
    for t in def_types:
        code = chart[t][move_type]
        if code == 3:
            return None
        total += {0: 0, 1: 1, 2: -1}[code]
    return total


# ----------------------------------------------------------------------------- stats
def calc_hp(base: int, ev: int, iv: int = 31, level: int = 100) -> int:
    if base == 1:                      # Shedinja
        return 1
    return (2 * base + iv + ev // 4) * level // 100 + level + 10


def calc_stat(base: int, ev: int, iv: int, level: int, nature_mult: float) -> int:
    raw = (2 * base + iv + ev // 4) * level // 100 + 5
    return math.floor(raw * nature_mult)       # 1.1 / 0.9 / 1.0, same as the sim


def nature_mult(nature: str, stat: str) -> float:
    plus, minus = nature_effect(nature)
    if plus == minus:
        return 1.0
    if stat == plus:
        return 1.1
    if stat == minus:
        return 0.9
    return 1.0


_BOOST_UP = [1, 1.5, 2, 2.5, 3, 3.5, 4]


def apply_boost(stat: int, stage: int) -> int:
    stage = max(-6, min(6, stage))
    if stage >= 0:
        return math.floor(stat * _BOOST_UP[stage])
    return math.floor(stat / _BOOST_UP[-stage])


# ----------------------------------------------------------------------------- Showdown rounding
def _modify(value: int, modifier_4096: int) -> int:
    """battle.modify(value, numerator/4096)."""
    return (value * modifier_4096 + 2048 - 1) // 4096


def _frac(x: float) -> int:
    return int(x * 4096)


def _chain(mods: List[int]) -> int:
    """battle.chainModify: successive 4096-based products, each rounded."""
    cur = 4096
    for m in mods:
        cur = (cur * m + 2048) >> 12
    return cur


def _apply_chain(value: int, mods: List[int]) -> int:
    if len(mods) >= 3:
        raise Unsupported("three or more stacked stat/power modifiers: rounding depends on handler order")
    return _modify(value, _chain(mods)) if mods else value


# ----------------------------------------------------------------------------- the situation
@dataclass
class Mon:
    species: str
    level: int = 100
    evs: Dict[str, int] = field(default_factory=dict)
    ivs: Dict[str, int] = field(default_factory=dict)
    nature: str = "Hardy"
    item: Optional[str] = None
    ability: Optional[str] = None
    boosts: Dict[str, int] = field(default_factory=dict)
    status: Optional[str] = None
    full_hp: bool = False              # only matters for Multiscale / Shadow Shield

    def stat(self, gen: int, name: str) -> int:
        base = species_info(gen, self.species)[0][STATS.index(name)]
        ev = self.evs.get(name, 0)
        iv = self.ivs.get(name, 31)
        if name == "hp":
            return calc_hp(base, ev, iv, self.level)
        return calc_stat(base, ev, iv, self.level, nature_mult(self.nature, name))

    def types(self, gen: int) -> Tuple[str, ...]:
        return species_info(gen, self.species)[1]


@dataclass
class Field_:
    weather: Optional[str] = None      # "sun" | "rain" | "sand" | "hail" | None
    reflect: bool = False              # on the defender's side
    light_screen: bool = False
    aurora_veil: bool = False
    terrain: Optional[str] = None


# ----------------------------------------------------------------------------- items / abilities
_TYPE_ITEMS = {
    "Charcoal": "Fire", "Mystic Water": "Water", "Magnet": "Electric", "Miracle Seed": "Grass",
    "Never-Melt Ice": "Ice", "Black Belt": "Fighting", "Poison Barb": "Poison", "Soft Sand": "Ground",
    "Sharp Beak": "Flying", "Twisted Spoon": "Psychic", "Silver Powder": "Bug", "Hard Stone": "Rock",
    "Spell Tag": "Ghost", "Dragon Fang": "Dragon", "Black Glasses": "Dark", "Metal Coat": "Steel",
    "Silk Scarf": "Normal", "Pixie Plate": "Fairy", "Fairy Feather": "Fairy",
    "Flame Plate": "Fire", "Splash Plate": "Water", "Zap Plate": "Electric", "Meadow Plate": "Grass",
    "Icicle Plate": "Ice", "Fist Plate": "Fighting", "Toxic Plate": "Poison", "Earth Plate": "Ground",
    "Sky Plate": "Flying", "Mind Plate": "Psychic", "Insect Plate": "Bug", "Stone Plate": "Rock",
    "Spooky Plate": "Ghost", "Draco Plate": "Dragon", "Dread Plate": "Dark", "Iron Plate": "Steel",
    "Sea Incense": "Water", "Wave Incense": "Water", "Odd Incense": "Psychic", "Rock Incense": "Rock",
    "Rose Incense": "Grass",
}
# Items/abilities whose damage effect is implemented here (and verified by the sim fixtures).
SUPPORTED_ITEMS = set(_TYPE_ITEMS) | {"Choice Band", "Choice Specs", "Life Orb", "Expert Belt",
                                      "Muscle Band", "Wise Glasses", "Assault Vest", "Eviolite"}
SUPPORTED_ABILITIES = {"Huge Power", "Pure Power", "Guts", "Technician", "Adaptability", "Thick Fat",
                       "Fur Coat", "Marvel Scale", "Multiscale", "Shadow Shield", "Solid Rock", "Filter",
                       "Prism Armor", "Tinted Lens"}


@lru_cache(maxsize=None)
def _relevant(kind: str, gen: int) -> frozenset:
    return frozenset(_raw()[kind][str(gen)])


def _check_supported(gen: int, mon: Mon, role: str) -> None:
    if mon.item and mon.item in _relevant("items", gen) and mon.item not in SUPPORTED_ITEMS:
        raise Unsupported(f"{role} item {mon.item} affects damage and is not modelled")
    if mon.ability and mon.ability in _relevant("abilities", gen) and mon.ability not in SUPPORTED_ABILITIES:
        raise Unsupported(f"{role} ability {mon.ability} affects damage and is not modelled")


_UNSUPPORTED_FLAGS = {"cb", "fixed", "ohko", "multi", "special", "offmon", "offstat", "defstat", "ignoredef"}


# ----------------------------------------------------------------------------- damage
def damage_rolls(gen: int, atk: Mon, dfn: Mon, move: str, field_: Optional[Field_] = None,
                 crit: bool = False) -> List[int]:
    """The 16 damage values (rolls 100%..85%) for one hit, singles, in the default modifier order.

    Raises Unsupported for anything not reproduced exactly."""
    return [next(iter(s)) for s in _roll_sets(gen, atk, dfn, move, field_, crit, default_only=True)]


def damage_roll_sets(gen: int, atk: Mon, dfn: Mon, move: str, field_: Optional[Field_] = None,
                     crit: bool = False) -> List[frozenset]:
    """Per roll, every value the sim could give. Normally one value; when three or more final
    damage modifiers stack, the sim's handler order (which depends on speeds) can change the rounding
    by 1, so all orderings are returned. Use this for matching observed damage."""
    return _roll_sets(gen, atk, dfn, move, field_, crit, default_only=False)


def _roll_sets(gen, atk, dfn, move, field_, crit, default_only):
    if gen not in SUPPORTED_GENS:
        raise Unsupported(f"gen{gen} not supported yet")
    f = field_ or Field_()
    if f.terrain:
        raise Unsupported("terrain not modelled yet")
    if f.weather not in (None, "sun", "rain", "sand", "hail"):
        raise Unsupported(f"weather {f.weather}")
    _check_supported(gen, atk, "attacker")
    _check_supported(gen, dfn, "defender")

    for mon in (atk, dfn):
        if mon.species.startswith(("Arceus", "Silvally")):
            raise Unsupported(f"{mon.species}: type depends on a plate/memory not visible here")
    mv = move_info(gen, move)
    if mv["cat"] == "N" or mv["bp"] <= 0:
        raise Unsupported(f"{move} is not a plain damaging move")
    bad = mv["flags"] & _UNSUPPORTED_FLAGS
    if bad:
        raise Unsupported(f"{move} has variable damage ({','.join(sorted(bad))})")
    if "alwayscrit" in mv["flags"]:
        crit = True

    mtype = mv["type"]
    physical = mv["cat"] == "P"
    a_stat, d_stat = ("atk", "def") if physical else ("spa", "spd")
    atk_types, def_types = atk.types(gen), dfn.types(gen)

    steps = type_steps(gen, mtype, def_types)
    if steps is None:
        return [frozenset({0})] * 16

    # --- offence / defence stats
    a_boost = atk.boosts.get(a_stat, 0)
    d_boost = dfn.boosts.get(d_stat, 0)
    if crit:
        a_boost = max(a_boost, 0)
        d_boost = min(d_boost, 0)
    attack = apply_boost(atk.stat(gen, a_stat), a_boost)
    defense = apply_boost(dfn.stat(gen, d_stat), d_boost)

    a_mods: List[int] = []
    if atk.ability in ("Huge Power", "Pure Power") and physical:
        a_mods.append(_frac(2))
    if atk.ability == "Guts" and atk.status and physical:
        a_mods.append(_frac(1.5))
    if atk.item == "Choice Band" and physical:
        a_mods.append(_frac(1.5))
    if atk.item == "Choice Specs" and not physical:
        a_mods.append(_frac(1.5))
    if dfn.ability == "Thick Fat" and mtype in ("Fire", "Ice"):
        a_mods.append(_frac(0.5))
    attack = _apply_chain(attack, a_mods)

    d_mods: List[int] = []
    if dfn.ability == "Fur Coat" and physical:
        d_mods.append(_frac(2))
    if dfn.ability == "Marvel Scale" and dfn.status and physical:
        d_mods.append(_frac(1.5))
    if f.weather == "sand" and "Rock" in def_types and not physical:
        d_mods.append(_frac(1.5))
    if dfn.item == "Eviolite" and dfn.species in _nfe(gen):
        d_mods.append(_frac(1.5))
    if dfn.item == "Assault Vest" and not physical:
        d_mods.append(_frac(1.5))
    defense = _apply_chain(defense, d_mods)

    # --- base power
    bp = mv["bp"]
    bp_mods: List[int] = []
    if atk.ability == "Technician" and bp <= 60:
        bp_mods.append(_frac(1.5))
    if atk.item in _TYPE_ITEMS and _TYPE_ITEMS[atk.item] == mtype:
        bp_mods.append(4915)
    if atk.item == "Muscle Band" and physical:
        bp_mods.append(4505)
    if atk.item == "Wise Glasses" and not physical:
        bp_mods.append(4505)
    bp = max(1, _apply_chain(bp, bp_mods))

    level = atk.level
    base = (((2 * level // 5 + 2) * bp * attack) // defense) // 50
    base += 2

    # --- weather
    if (f.weather == "sun" and mtype == "Fire") or (f.weather == "rain" and mtype == "Water"):
        base = _modify(base, _frac(1.5))
    elif (f.weather == "sun" and mtype == "Water") or (f.weather == "rain" and mtype == "Fire"):
        base = _modify(base, _frac(0.5))

    if crit:
        base = int(base * 1.5)

    stab_mult = 1.5
    if atk.ability == "Adaptability":
        stab_mult = 2
    has_stab = mtype in atk_types

    # --- final modifiers (ModifyDamage chain)
    fin: List[int] = []
    if f.reflect and physical and not crit:
        fin.append(_frac(0.5))
    if f.light_screen and not physical and not crit:
        fin.append(_frac(0.5))
    if f.aurora_veil and not crit and not (f.reflect and physical) and not (f.light_screen and not physical):
        fin.append(_frac(0.5))          # Aurora Veil does not stack with Reflect / Light Screen
    if atk.item == "Life Orb":
        fin.append(5324)
    if atk.item == "Expert Belt" and steps > 0:
        fin.append(4915)
    if atk.ability == "Tinted Lens" and steps < 0:
        fin.append(_frac(2))
    if dfn.ability in ("Solid Rock", "Filter", "Prism Armor") and steps > 0:
        fin.append(_frac(0.75))
    if dfn.ability in ("Multiscale", "Shadow Shield") and dfn.full_hp:
        fin.append(_frac(0.5))

    orders = [fin]
    if len(fin) >= 3 and not default_only:
        orders = [list(p) for p in set(itertools.permutations(fin))]
    out = []
    for roll in range(16):
        d = base * (100 - roll) // 100
        if has_stab:
            d = _modify(d, _frac(stab_mult))
        if steps > 0:
            d = d * (2 ** steps)
        elif steps < 0:
            for _ in range(-steps):
                d = d // 2
        if atk.status == "brn" and physical and atk.ability != "Guts":
            d = _modify(d, _frac(0.5))
        vals = set()
        for order in orders:
            vals.add(max(1, _modify(d, _chain(order)) if order else d))
        out.append(frozenset(vals))
    return out
