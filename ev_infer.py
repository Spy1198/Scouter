"""Reverse EV inference: pure functions, no network, no database.

Stage A (this part): static data access, stat formulas and the damage formula for gens 6-8.
Everything here is validated against the real Pokemon Showdown sim by test_ev_damage.py.

Anything this module cannot calculate exactly raises Unsupported; callers must treat that as
"skip, say so", never as a guess.
"""
from __future__ import annotations

import functools
import itertools
import json
import math
import os
import dataclasses
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Dict, List, Optional, Tuple

DATA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ev_data.json")
SUPPORTED_GENS = (6, 7, 8, 9)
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


@functools.lru_cache(maxsize=None)
def nature_effect(nature: str) -> Tuple[Optional[str], Optional[str]]:
    row = _raw()["natures"].get(nature)
    if row is None:
        raise Unsupported(f"unknown nature {nature!r}")
    return row[0], row[1]


def type_steps(gen: int, move_type: str, def_types: Tuple[str, ...]) -> Tuple[int, bool]:
    """(effectiveness steps, immune by the type chart). Steps are the sim's: +1 per super-effective type,
    -1 per resisting type; an immune type counts 0 here, because the sim decides immunity separately
    (Ground moves also depend on whether the target is grounded)."""
    chart = _chart(gen)
    total, immune = 0, False
    for t in def_types:
        if t not in chart or move_type not in chart[t]:
            raise Unsupported(f"type {t!r} / {move_type!r} not in the type chart")   # e.g. '???' after Burn Up
        code = chart[t][move_type]
        if code == 3:
            immune = True
        else:
            total += {0: 0, 1: 1, 2: -1}[code]
    return total, immune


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
    types_override: Optional[Tuple[str, ...]] = None   # Soak, Protean, Roost... (from the log)
    forced_grounded: bool = False      # Ingrain / Smack Down (shown in the log)
    lifted: bool = False               # Magnet Rise / Telekinesis (shown in the log)
    tera: Optional[str] = None         # Tera type once terastallized
    paradox: Optional[str] = None      # stat raised by Protosynthesis / Quark Drive
    flash_fire: bool = False           # Flash Fire has been triggered
    fallen: int = 0                    # Supreme Overlord
    pinch: Optional[bool] = False      # at 1/3 HP or less; None when the percentage shown cannot say
    moved_last: bool = False           # Analytic
    pursuit: bool = False              # Pursuit catching a switch
    hp_type: Optional[str] = None      # Hidden Power's type, tried one at a time
    hit_no: int = 1                    # Triple Axel
    gender: Optional[str] = None       # M / F, None when genderless: Rivalry
    target_hurt: Optional[bool] = None    # Assurance: the target was damaged this turn
    target_first: Optional[bool] = None   # Bolt Beak / Fishious Rend: the target had not acted, or came in, this turn
    exact_hp: Optional[Tuple[int, int]] = None   # (HP, max HP) when the log shows real numbers: Eruption / Water Spout

    def stat(self, gen: int, name: str) -> int:
        base = species_info(gen, self.species)[0][STATS.index(name)]
        ev = self.evs.get(name, 0)
        iv = self.ivs.get(name, 31)
        if name == "hp":
            return calc_hp(base, ev, iv, self.level)
        return calc_stat(base, ev, iv, self.level, nature_mult(self.nature, name))

    def base_types(self, gen: int) -> Tuple[str, ...]:
        return self.types_override or species_info(gen, self.species)[1]

    def types(self, gen: int) -> Tuple[str, ...]:
        return (self.tera,) if self.tera and self.tera != "Stellar" else self.base_types(gen)

    def is_grounded(self, gen: int, gravity: bool = False) -> bool:
        """Showdown's Pokemon.isGrounded for what the log can show (no Magnet Rise / Telekinesis / Ingrain)."""
        if gravity or self.forced_grounded or self.item == "Iron Ball":
            return True
        if "Flying" in self.types(gen) or self.ability == "Levitate" or self.lifted:
            return False
        return self.item != "Air Balloon"


@dataclass
class Field_:
    weather: Optional[str] = None      # "sun" | "rain" | "sand" | "hail" | None
    reflect: bool = False              # on the defender's side
    light_screen: bool = False
    aurora_veil: bool = False
    terrain: Optional[str] = None      # "electric" | "grassy" | "misty" | "psychic" | None
    gravity: bool = False
    knock_boost: bool = False          # Knock Off hit a target holding a removable item (x1.5 base power)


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
                                      "Muscle Band", "Wise Glasses", "Assault Vest", "Eviolite", "Iron Ball", "Soul Dew",
                                      "Wellspring Mask", "Hearthflame Mask", "Cornerstone Mask"}
SUPPORTED_ABILITIES = {"Huge Power", "Pure Power", "Guts", "Technician", "Adaptability", "Thick Fat",
                       "Fur Coat", "Marvel Scale", "Multiscale", "Shadow Shield", "Solid Rock", "Filter",
                       "Prism Armor", "Tinted Lens", "Unaware", "Fairy Aura", "Dark Aura", "Aura Break",
                       "Tough Claws", "Sharpness", "Strong Jaw", "Mega Launcher", "Reckless", "Mold Breaker", "Teravolt",
                       "Turboblaze", "Vessel of Ruin", "Sword of Ruin", "Tablets of Ruin", "Beads of Ruin",
                       "Pixilate", "Aerilate", "Refrigerate", "Galvanize", "Liquid Voice", "Punk Rock", "Water Bubble",
                       "Heatproof", "Purifying Salt", "Ice Scales", "Blaze", "Torrent", "Overgrow", "Swarm",
                       "Sand Force", "Sheer Force", "Analytic", "Iron Fist", "Rivalry"}
# only act after the log says so; the calculator reads that state from the Pokemon, not from the ability
STATE_ABILITIES = {"Protosynthesis", "Quark Drive", "Flash Fire", "Supreme Overlord"}
# a Pokemon with one of these says so as it enters: not announced means it does not have it
_MOLD_BREAKERS = ("Mold Breaker", "Teravolt", "Turboblaze")
_ANNOUNCED = _MOLD_BREAKERS + ("Vessel of Ruin", "Sword of Ruin", "Tablets of Ruin", "Beads of Ruin")
_POWER_BY_FLAG = {"Tough Claws": ("contact", 5325), "Sharpness": ("slicing", 6144), "Strong Jaw": ("bite", 6144),
                  "Mega Launcher": ("pulse", 6144), "Reckless": ("recoil", 4915),
                  "Iron Fist": ("punch", 4915)}
_HITS_DEF = ("Psyshock", "Psystrike", "Secret Sword")
_IVY_CUDGEL = {"Wellspring": "Water", "Hearthflame": "Fire", "Cornerstone": "Rock"}
_FALLEN = (4096, 4506, 4915, 5325, 5734, 6144)
# Tagged by Showdown, but they never change the damage of a hit that landed in gens 6-8 (accuracy, ordering, doubles only...)
HARMLESS_ITEMS = {"Choice Scarf", "King's Rock", "Razor Fang", "Pink Bow", "Polkadot Bow", "Loaded Dice", "Punching Glove"}
HARMLESS_ABILITIES = {"Scrappy", "Keen Eye", "Mind's Eye", "Illuminate", "Long Reach", "Stench", "Serene Grace",
                      "Skill Link", "Mycelium Might", "Propeller Tail", "Stalwart", "Unseen Fist", "Battle Bond",
                      "Disguise", "Ice Face", "Stance Change", "Plus", "Minus", "Friend Guard", "Power Spot", "Battery",
                      "Steely Spirit", "Aura Guard"}
_WEATHER_CANCEL = ("Cloud Nine", "Air Lock")
# moves Showdown tags as special only for accuracy / item handling; their damage is the plain formula (+ Knock Off's boost)
_SPECIAL_BUT_PLAIN = {"Hurricane", "Thunder", "Blizzard", "Knock Off", "Bleakwind Storm", "Wildbolt Storm",
                      "Sandsear Storm", "Fusion Bolt", "Fusion Flare"}
# moves whose power, type or boost handling is worked out in _power_and_type
_WORKED_OUT = {"Hex", "Venoshock", "Sacred Sword", "Darkest Lariat", "Freeze-Dry", "Hidden Power", "Pursuit", "Return",
               "Frustration", "Low Kick", "Grass Knot", "Heavy Slam", "Heat Crash", "Triple Axel", "Water Shuriken",
               "Stored Power", "Power Trip", "Eruption", "Water Spout", "Acrobatics", "Weather Ball",
               "Bolt Beak", "Fishious Rend", "Assurance"}
_ATE = {"Pixilate": "Fairy", "Aerilate": "Flying", "Refrigerate": "Ice", "Galvanize": "Electric"}
_WEATHER_BALL = {"sun": "Fire", "rain": "Water", "sand": "Rock", "hail": "Ice", "snow": "Ice"}
_WEIGHT_MOVES = ("Low Kick", "Grass Knot", "Heavy Slam", "Heat Crash")
_GRASSY_WEAK = ("Earthquake", "Bulldoze", "Magnitude")


# every ability the calculator reads: the damage ones plus grounding (Levitate) and weather cancelling
ENGINE_ABILITIES = SUPPORTED_ABILITIES | {"Levitate", "Cloud Nine", "Air Lock"}


def item_roles() -> Dict[str, str]:
    """Items that can change a damage roll -> 'a' (attacker holds it), 'd' (defender), 'ad'."""
    return _raw()["items"]


def ability_roles() -> Dict[str, str]:
    return _raw()["abilities"]


def species_abilities(gen: int, species: str) -> List[str]:
    """Every ability the species can have in this generation."""
    raw = _raw()["abil"]
    table = raw.get(str(gen), {})
    if species in table:
        val = table[species]
        return list(val) if val else []
    return list(raw["9"].get(species, []))


def species_bound_items(gen: int) -> Dict[str, List[str]]:
    """Items only some species can use (Light Ball, Thick Club, orbs...) that exist in this generation."""
    return {item: v["users"] for item, v in _raw()["users"].items() if gen in v["gens"]}


def _off_type_berry(item: Optional[str], move_type: Optional[str]) -> bool:
    """A resist berry only weakens a hit of its own type (a Hidden Power's real type is not the listed Normal)."""
    return item in _RESIST_BERRIES and move_type not in (_RESIST_BERRIES[item], "Normal", None)


def _check_supported(mon: Mon, role: str, move_type: Optional[str] = None) -> None:
    """role: 'a' (this mon is the attacker) or 'd' (the defender)."""
    tag = item_roles().get(mon.item or "")
    if tag and role in tag and not _off_type_berry(mon.item, move_type) and mon.item not in SUPPORTED_ITEMS and mon.item not in HARMLESS_ITEMS:
        raise Unsupported(f"{'attacker' if role == 'a' else 'defender'} item {mon.item} affects damage and is not modelled")
    tag = ability_roles().get(mon.ability or "")
    if tag and role in tag and mon.ability not in SUPPORTED_ABILITIES | HARMLESS_ABILITIES | STATE_ABILITIES:
        raise Unsupported(f"{'attacker' if role == 'a' else 'defender'} ability {mon.ability} affects damage and is not modelled")


_UNSUPPORTED_FLAGS = {"cb", "fixed", "ohko", "multi", "special", "offmon", "offstat", "defstat", "ignoredef"}


# ----------------------------------------------------------------------------- damage
@dataclass
class _Prep:
    """Everything about one hit except the two raw stats, so many (attack, defence) pairs can be tried fast."""
    level: int
    a_stat: str
    d_stat: str
    steps: Optional[int]               # None: immune
    a_boost: int
    d_boost: int
    a_mod: int                         # chained 4096-based modifier on the boosted attack
    d_mod: int
    sand_spd: bool
    snow_def: bool
    bp: int
    weather_mod: Optional[int]         # 4096-based, applied to the base damage
    crit: bool
    has_stab: bool
    stab_mod: int
    burn: bool
    fin_orders: List[List[int]]        # final-modifier chains (several only when the order is ambiguous)


def _weight(species: str) -> int:
    weight = _raw()["weights"].get(species)
    if not weight:
        raise Unsupported(f"no weight for {species}")
    return weight


def _power_and_type(move: str, mv: dict, atk: Mon, dfn: Mon, weather: Optional[str]) -> Tuple[int, str]:
    """The move's own power and type for this hit, before items and abilities."""
    bp, mtype = mv["bp"], mv["type"]
    if move == "Hex" and dfn.status:
        bp *= 2
    elif move == "Pursuit" and atk.pursuit:
        bp *= 2
    elif move in ("Return", "Frustration"):
        bp = 102                           # sets run the happiness that gives full power
    elif move in ("Low Kick", "Grass Knot"):
        heavy = _weight(dfn.species)
        bp = next((p for limit, p in ((2000, 120), (1000, 100), (500, 80), (250, 60), (100, 40)) if heavy >= limit), 20)
    elif move in ("Heavy Slam", "Heat Crash"):
        mine, theirs = _weight(atk.species), _weight(dfn.species)
        bp = next((p for times, p in ((5, 120), (4, 100), (3, 80), (2, 60)) if mine >= theirs * times), 40)
    elif move == "Triple Axel":
        bp = 20 * atk.hit_no
    elif move == "Water Shuriken":
        bp = 20 if atk.species == "Greninja-Ash" else 15
    elif move in ("Stored Power", "Power Trip"):
        bp += 20 * sum(v for v in atk.boosts.values() if v > 0)
    elif move in ("Eruption", "Water Spout"):
        if atk.exact_hp:
            bp = max(1, bp * atk.exact_hp[0] // atk.exact_hp[1])    # floor(150 * HP / max HP), at least 1
        elif not atk.full_hp:
            raise Unsupported(f"{move} below full HP: the power depends on the exact HP")
    elif move == "Assurance":
        if atk.target_hurt is None:
            raise Unsupported("Assurance: whether the target was hurt this turn is not known")
        if atk.target_hurt:
            bp *= 2
    elif move in ("Bolt Beak", "Fishious Rend"):
        if atk.target_first is None:
            raise Unsupported(f"{move}: whether the target had acted is not known")
        if atk.target_first:
            bp *= 2
    elif move == "Acrobatics" and not atk.item:
        bp *= 2
    elif move == "Weather Ball" and weather in _WEATHER_BALL:
        bp, mtype = 100, _WEATHER_BALL[weather]
    elif move == "Hidden Power":
        if not atk.hp_type:
            raise Unsupported("Hidden Power: type unknown")
        mtype = atk.hp_type
    elif move == "Ivy Cudgel":
        mtype = next((t for form, t in _IVY_CUDGEL.items() if form in atk.species), "Grass")
    return bp, mtype


def _prepare(gen: int, atk: Mon, dfn: Mon, move: str, f: Field_, crit: bool, all_orders: bool,
             allow_flags: frozenset = frozenset()) -> _Prep:
    if gen not in SUPPORTED_GENS:
        raise Unsupported(f"gen{gen} not supported yet")
    if f.weather not in (None, "sun", "rain", "sand", "hail", "snow"):
        raise Unsupported(f"weather {f.weather}")
    if f.terrain not in (None, "electric", "grassy", "misty", "psychic") or (f.terrain == "psychic" and gen < 7):
        raise Unsupported(f"terrain {f.terrain} in gen{gen}")
    if atk.ability in _MOLD_BREAKERS and dfn.ability in _raw()["breakable"]:
        dfn = dataclasses.replace(dfn, ability=None)
    _check_supported(atk, "a")
    _check_supported(dfn, "d", _move_table(gen).get(move, [None, None])[1])
    for mon in (atk, dfn):
        if mon.species.startswith(("Arceus", "Silvally")):
            raise Unsupported(f"{mon.species}: type depends on a plate/memory not visible here")
    mv = move_info(gen, move)
    if mv["cat"] == "N" or (mv["bp"] <= 0 and move not in _WORKED_OUT):
        raise Unsupported(f"{move} is not a plain damaging move")
    bad = (mv["flags"] & _UNSUPPORTED_FLAGS) - allow_flags      # ev_solve reads multi-hit moves one hit at a time
    if move in _SPECIAL_BUT_PLAIN or move in ("Facade", "Ivy Cudgel"):
        bad = bad - {"special"}
    if move in _WORKED_OUT:
        bad = bad - {"cb", "special", "ignoredef"}
    if move in _HITS_DEF:
        bad = bad - {"defstat"}
    if move == "Body Press":
        bad = bad - {"offstat"}
    if move == "Tera Blast" and not atk.tera:            # without Terastallizing: a plain Normal special move
        bad = bad - {"cb", "special"}
    if bad:
        raise Unsupported(f"{move} has variable damage ({','.join(sorted(bad))})")
    # always-crit moves (Frost Breath...) still do not crit through Battle Armor / Shell Armor: the log's own crit flag decides

    weather = f.weather
    if atk.ability in _WEATHER_CANCEL or dfn.ability in _WEATHER_CANCEL:
        weather = None
    power, mtype = _power_and_type(move, mv, atk, dfn, weather)
    converted = False
    if atk.ability in _ATE and mtype == "Normal" and move != "Weather Ball":
        mtype, converted = _ATE[atk.ability], True
    elif atk.ability == "Liquid Voice" and "sound" in mv["flags"]:
        mtype = "Water"
    if atk.pinch is None and _PINCH.get(atk.ability) == mtype:
        raise Unsupported(f"{atk.ability}: the HP shown cannot say whether it is active")
    physical = mv["cat"] == "P"
    if atk.tera == "Stellar":
        raise Unsupported("Stellar Tera attacker")
    category_stat = "atk" if physical else "spa"          # what boosting items and abilities act on
    a_stat = "def" if move == "Body Press" else category_stat
    d_stat = "def" if physical or move in _HITS_DEF else "spd"
    atk_types, def_types = atk.types(gen), dfn.types(gen)
    steps, chart_immune = type_steps(gen, mtype, def_types)
    if move == "Freeze-Dry" and "Water" in def_types:
        steps += 1 - type_steps(gen, mtype, ("Water",))[0]          # super effective on Water instead of resisted
    immune = (not dfn.is_grounded(gen, f.gravity)) if mtype == "Ground" else chart_immune
    if immune:
        steps = None
    elif mtype == "Ground" and dfn.item == "Iron Ball" and "Flying" in def_types and not f.gravity:
        steps = 0                          # Iron Ball sets every type's effectiveness to neutral for a Flying holder

    a_boost = atk.boosts.get(a_stat, 0)
    d_boost = dfn.boosts.get(d_stat, 0)
    if dfn.ability == "Unaware":
        a_boost = 0                        # the target ignores the attacker's Attack / Sp. Atk changes
    if move in ("Sacred Sword", "Darkest Lariat"):
        d_boost = 0
    if atk.ability == "Unaware":
        d_boost = 0                        # the attacker ignores the target's Defense / Sp. Def changes
    if crit:
        a_boost = max(a_boost, 0)
        d_boost = min(d_boost, 0)

    a_mods: List[int] = []
    if atk.paradox == category_stat:
        a_mods.append(5325)
    if atk.flash_fire and mtype == "Fire":
        a_mods.append(_frac(1.5))
    if atk.pinch and _PINCH.get(atk.ability) == mtype:
        a_mods.append(_frac(1.5))
    if atk.ability == "Water Bubble" and mtype == "Water":
        a_mods.append(_frac(2))
    if mtype == "Fire" and (dfn.ability == "Water Bubble" or dfn.ability == "Heatproof" and gen >= 9):
        a_mods.append(_frac(0.5))
    if mtype == "Ghost" and dfn.ability == "Purifying Salt":
        a_mods.append(_frac(0.5))
    ruin = "Tablets of Ruin" if physical else "Vessel of Ruin"
    if dfn.ability == ruin and atk.ability != ruin:
        a_mods.append(3072)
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
    soul_dew_atk = atk.item == "Soul Dew" and atk.species.startswith(("Latios", "Latias"))
    if soul_dew_atk and gen <= 6 and not physical:
        a_mods.append(_frac(1.5))                      # up to gen 6 Soul Dew raises Sp. Atk and Sp. Def by half

    d_mods: List[int] = []
    if dfn.paradox == d_stat:
        d_mods.append(5325)
    ruin = "Sword of Ruin" if d_stat == "def" else "Beads of Ruin"
    if atk.ability == ruin and dfn.ability != ruin:
        d_mods.append(3072)
    if dfn.ability == "Fur Coat" and d_stat == "def":
        d_mods.append(_frac(2))
    if dfn.ability == "Marvel Scale" and dfn.status and d_stat == "def":
        d_mods.append(_frac(1.5))
    sand_spd = weather == "sand" and "Rock" in def_types and d_stat == "spd"  # rounded on its own, before the chain
    snow_def = weather == "snow" and "Ice" in def_types and d_stat == "def"        # gen 9: Ice types get the same in snow
    if dfn.item == "Eviolite" and dfn.species in _nfe(gen):
        d_mods.append(_frac(1.5))
    if dfn.item == "Assault Vest" and d_stat == "spd":
        d_mods.append(_frac(1.5))
    if dfn.item == "Soul Dew" and dfn.species.startswith(("Latios", "Latias")) and gen <= 6 and d_stat == "spd":
        d_mods.append(_frac(1.5))

    bp_mods: List[int] = []
    if mtype == "Fire" and dfn.ability == "Heatproof" and gen < 9:
        bp_mods.append(2048)
    if converted:
        bp_mods.append(4915 if gen >= 7 else 5325)
    if atk.ability == "Punk Rock" and "sound" in mv["flags"]:
        bp_mods.append(5325)
    if atk.ability == "Sand Force" and weather == "sand" and mtype in ("Rock", "Ground", "Steel"):
        bp_mods.append(5325)
    if atk.ability == "Sheer Force" and "secondary" in mv["flags"]:
        bp_mods.append(5325)
    if atk.ability == "Analytic" and atk.moved_last:
        bp_mods.append(5325)
    if move == "Venoshock" and dfn.status in ("psn", "tox"):
        bp_mods.append(8192)
    if atk.ability == "Technician" and power <= 60:
        bp_mods.append(_frac(1.5))
    if atk.ability == "Rivalry" and atk.gender and dfn.gender:
        bp_mods.append(5120 if atk.gender == dfn.gender else 3072)     # (after Technician, before items: Showdown's order)
    if atk.item in _TYPE_ITEMS and _TYPE_ITEMS[atk.item] == mtype:
        bp_mods.append(4915)
    if atk.item and atk.item.endswith(" Mask") and atk.species.startswith("Ogerpon"):
        bp_mods.append(4915)
    if atk.ability in _POWER_BY_FLAG and _POWER_BY_FLAG[atk.ability][0] in mv["flags"]:
        bp_mods.append(_POWER_BY_FLAG[atk.ability][1])
    if atk.fallen:
        bp_mods.append(_FALLEN[min(atk.fallen, 5)])
    if move == "Facade" and atk.status and atk.status != "slp":
        bp_mods.append(8192)
    if atk.item == "Muscle Band" and physical:
        bp_mods.append(4505)
    if atk.item == "Wise Glasses" and not physical:
        bp_mods.append(4505)
    if soul_dew_atk and gen >= 7 and mtype in ("Psychic", "Dragon"):
        bp_mods.append(4915)                           # from gen 7 Soul Dew boosts Psychic and Dragon moves instead
    if f.terrain:
        boost = 5325 if gen >= 8 else 6144
        a_gr = atk.is_grounded(gen, f.gravity)
        d_gr = dfn.is_grounded(gen, f.gravity)
        if f.terrain == "electric" and mtype == "Electric" and a_gr:
            bp_mods.append(boost)
        elif f.terrain == "psychic" and mtype == "Psychic" and a_gr:
            bp_mods.append(boost)
        elif f.terrain == "grassy":
            if move in _GRASSY_WEAK and d_gr:
                bp_mods.append(2048)
            if mtype == "Grass" and a_gr:
                bp_mods.append(boost)
        elif f.terrain == "misty" and mtype == "Dragon" and d_gr:
            bp_mods.append(2048)
    # Fairy Aura / Dark Aura boost that type's moves for EVERY Pokemon on the field; Aura Break reverses it
    abilities_here = (atk.ability, dfn.ability)
    for aura, aura_type in (("Fairy Aura", "Fairy"), ("Dark Aura", "Dark")):
        if mtype == aura_type and aura in abilities_here:
            if atk.ability == "Technician":
                raise Unsupported("Technician together with an aura: the sim's order is not reproduced")
            bp_mods.append(3072 if "Aura Break" in abilities_here else 5448)
    if move == "Knock Off" and f.knock_boost:
        bp_mods.append(6144)
    if len(a_mods) > 2 or len(d_mods) > 2 or len(bp_mods) > 2:
        raise Unsupported("three or more stacked stat/power modifiers: rounding depends on handler order")
    bp = max(1, _modify(power, _chain(bp_mods)))
    set_by_situation = mv["bp"] in (0, 150) and "cb" in mv["flags"]       # such moves get no Tera floor
    if atk.tera == mtype and bp < 60 and mv["priority"] <= 0 and "multi" not in mv["flags"] and not set_by_situation:
        bp = 60
    stab = 1.5
    if atk.tera == mtype and mtype in atk.base_types(gen):
        stab = 2
    if atk.ability == "Adaptability" and mtype in atk_types:
        stab = 2.25 if stab == 2 else 2

    weather_mod = None
    if weather == "sun" and not (dfn.item == "Utility Umbrella"):
        weather_mod = _frac(1.5) if (mtype == "Fire" or move == "Hydro Steam") else _frac(0.5) if mtype == "Water" else None
    elif weather == "rain" and not (dfn.item == "Utility Umbrella"):
        weather_mod = _frac(1.5) if mtype == "Water" else _frac(0.5) if mtype == "Fire" else None

    fin: List[int] = []
    if steps is not None:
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
        if dfn.ability == "Punk Rock" and "sound" in mv["flags"]:
            fin.append(_frac(0.5))
        if dfn.ability == "Ice Scales" and not physical:
            fin.append(_frac(0.5))
        if dfn.ability in ("Multiscale", "Shadow Shield") and dfn.full_hp:
            fin.append(_frac(0.5))
    orders = [fin]
    if len(fin) >= 3 and all_orders:
        orders = [list(p) for p in set(itertools.permutations(fin))]

    return _Prep(
        level=atk.level, a_stat=a_stat, d_stat=d_stat, steps=steps, a_boost=a_boost, d_boost=d_boost,
        a_mod=_chain(a_mods), d_mod=_chain(d_mods), sand_spd=sand_spd, snow_def=snow_def, bp=bp, weather_mod=weather_mod, crit=crit,
        has_stab=mtype in atk_types or mtype in atk.base_types(gen), stab_mod=_frac(stab),
        burn=bool(atk.status == "brn" and physical and atk.ability != "Guts" and move != "Facade"),
        fin_orders=orders)


def _roll_values(p: _Prep, a_raw: int, d_raw: int, roll: int) -> frozenset:
    """Damage for one roll index (0 = 100%, 15 = 85%) given the two raw (unboosted) stats."""
    if p.steps is None:
        return frozenset({0})
    attack = _modify(apply_boost(a_raw, p.a_boost), p.a_mod)
    defense = apply_boost(d_raw, p.d_boost)
    if p.sand_spd or p.snow_def:
        defense = _modify(defense, _frac(1.5))
    defense = _modify(defense, p.d_mod)
    base = (((2 * p.level // 5 + 2) * p.bp * attack) // defense) // 50 + 2
    if p.weather_mod is not None:
        base = _modify(base, p.weather_mod)
    if p.crit:
        base = int(base * 1.5)
    d = base * (100 - roll) // 100
    if p.has_stab:
        d = _modify(d, p.stab_mod)
    if p.steps > 0:
        d *= 2 ** p.steps
    else:
        for _ in range(-p.steps):
            d //= 2
    if p.burn:
        d = _modify(d, _frac(0.5))
    return frozenset(max(1, _modify(d, _chain(order)) if order else d) for order in p.fin_orders)


def damage_rolls(gen: int, atk: Mon, dfn: Mon, move: str, field_: Optional[Field_] = None,
                 crit: bool = False) -> List[int]:
    """The 16 damage values (rolls 100%..85%) for one hit, singles, in the default modifier order.

    Raises Unsupported for anything not reproduced exactly."""
    p = _prepare(gen, atk, dfn, move, field_ or Field_(), crit, all_orders=False)
    a_raw, d_raw = atk.stat(gen, p.a_stat), dfn.stat(gen, p.d_stat)
    return [next(iter(_roll_values(p, a_raw, d_raw, r))) for r in range(16)]


def damage_roll_sets(gen: int, atk: Mon, dfn: Mon, move: str, field_: Optional[Field_] = None,
                     crit: bool = False) -> List[frozenset]:
    """Per roll, every value the sim could give. Normally one value; when three or more final
    damage modifiers stack, the sim's handler order (which depends on speeds) can change the rounding
    by 1, so all orderings are returned. Use this for matching observed damage."""
    p = _prepare(gen, atk, dfn, move, field_ or Field_(), crit, all_orders=True)
    a_raw, d_raw = atk.stat(gen, p.a_stat), dfn.stat(gen, p.d_stat)
    return [_roll_values(p, a_raw, d_raw, r) for r in range(16)]


# ============================================================================= Stage B: bulk inference
# For each hit the target's Pokemon took, the set of (Def or SpD EV, nature multiplier) that could have produced
# exactly that much HP loss, over EVERYTHING the log does not show about the attacker (its Attack/Sp. Atk from
# its minimum to its maximum, its unrevealed item and ability) and about the target (unrevealed item/ability).
# That is the "possible" set: it must contain the truth. Ranking inside it ("likely") is separate.
EV_VALUES = tuple(range(0, 253, 4))
NATURE_MULTS = (0.9, 1.0, 1.1)
SPREAD_IVS = 31                      # assumed for HP, Def, SpD and the attacker's offence
LIKELIHOOD_FLOOR = 1e-3              # a possible candidate is never ranked as impossible

# defender abilities that only matter for one kind of move
_DEF_ABILITY_ONLY_FOR = {"Dry Skin": lambda t, ph: t == "Fire", "Heatproof": lambda t, ph: t == "Fire",
                         "Water Bubble": lambda t, ph: t == "Fire", "Purifying Salt": lambda t, ph: t == "Ghost",
                         "Ice Scales": lambda t, ph: not ph}
_CHOICE_BY_CAT = {True: ("Choice Band", "Muscle Band"), False: ("Choice Specs", "Wise Glasses")}


def _mask_of(species: str) -> Optional[str]:
    """Ogerpon's other formes cannot exist without their mask."""
    return next((f"{f} Mask" for f in _IVY_CUDGEL if species.startswith(f"Ogerpon-{f}")), None)


def _type_item(move_type: str) -> Optional[str]:
    for name, t in _TYPE_ITEMS.items():
        if t == move_type:
            return name
    return None


def _raw_range(gen: int, species: str, stat: str, level: int) -> Tuple[int, int]:
    base = species_info(gen, species)[0][STATS.index(stat)]
    return (calc_stat(base, 0, SPREAD_IVS, level, 0.9), calc_stat(base, 252, SPREAD_IVS, level, 1.1))


def _grid(gen: int, species: str, stat: str, level: int) -> List[Tuple[int, int, float]]:
    """(raw stat, EV, nature multiplier) for every EV step and nature multiplier, ascending by raw stat."""
    base = species_info(gen, species)[0][STATS.index(stat)]
    out = [(calc_stat(base, ev, SPREAD_IVS, level, m), ev, m) for ev in EV_VALUES for m in NATURE_MULTS]
    out.sort()
    return out


def _attacker_low_hp(obs: dict) -> bool:
    hp, mx = obs["att"].get("hp"), obs["att"].get("maxhp")
    return hp is None or mx is None or hp * 3 <= mx


_PINCH = {"Blaze": "Fire", "Torrent": "Water", "Overgrow": "Grass", "Swarm": "Bug"}


def _attacker_ability_matters(name: str, move: dict, physical: bool, obs: dict) -> bool:
    """For attacker abilities the calculator does not model: could this ability change THIS hit?"""
    if name in _PINCH:
        return move["type"] == _PINCH[name] and _attacker_low_hp(obs)       # only at 1/3 HP or less
    if name == "Infiltrator":
        sc = set(obs.get("screens_def") or ())
        return bool(("Reflect" in sc and physical) or ("Light Screen" in sc and not physical) or "Aurora Veil" in sc)
    if name == "Sand Force":
        return obs.get("weather") == "sand" and move["type"] in ("Rock", "Ground", "Steel")
    if name == "Flash Fire":
        return move["type"] == "Fire"
    if name == "Sniper":
        return bool(obs.get("crit"))
    return True


_RESIST_BERRIES = {b + " Berry": t for b, t in (
    ("Occa", "Fire"), ("Passho", "Water"), ("Wacan", "Electric"), ("Rindo", "Grass"), ("Yache", "Ice"),
    ("Chople", "Fighting"), ("Kebia", "Poison"), ("Shuca", "Ground"), ("Coba", "Flying"), ("Payapa", "Psychic"),
    ("Tanga", "Bug"), ("Charti", "Rock"), ("Kasib", "Ghost"), ("Haban", "Dragon"), ("Colbur", "Dark"),
    ("Babiri", "Steel"), ("Roseli", "Fairy"))}


def _unmodelled(kind: str, name: str, role: str, move: dict, physical: bool, obs: Optional[dict] = None) -> bool:
    """True when this item/ability may change THIS hit's damage and the calculator does not model it."""
    tags = (item_roles() if kind == "item" else ability_roles()).get(name)
    if not tags or role not in tags:
        return False
    if kind == "item":
        if _off_type_berry(name, move.get("type")):
            return False
        return name not in SUPPORTED_ITEMS and name not in HARMLESS_ITEMS
    if name in SUPPORTED_ABILITIES or name in HARMLESS_ABILITIES or name in STATE_ABILITIES:
        return False
    if role == "d":
        cond = _DEF_ABILITY_ONLY_FOR.get(name)
        return True if cond is None else cond(move["type"], physical)
    return True if obs is None else _attacker_ability_matters(name, move, physical, obs)


def _abilities_of(gen: int, side: dict) -> List[str]:
    shown = side.get("ability")
    forme = side["species"]
    if ("-Mega" in forme or "-Primal" in forme) and shown != "(suppressed)":
        return species_abilities(gen, forme) or ([shown] if shown else [])    # the old ability is gone
    if shown:
        return [shown]
    options = species_abilities(gen, forme)
    return [a for a in options if a not in _ANNOUNCED] or options


_ATT_ITEM_PRIOR = {"Soul Dew": 0.30, "Air Balloon": 0.02, "Iron Ball": 0.01, None: 0.50, "Choice Band": 0.15, "Choice Specs": 0.15, "Life Orb": 0.08, "Expert Belt": 0.03,
                   "Muscle Band": 0.02, "Wise Glasses": 0.02}
_DEF_ITEM_PRIOR = {"Soul Dew": 0.30, None: 0.80, "Assault Vest": 0.12, "Eviolite": 0.30, "Air Balloon": 0.02, "Iron Ball": 0.01,
                   "Utility Umbrella": 0.02}
_ATT_OFFENCE_PRIOR = ((1.1, 252, 0.35), (1.0, 252, 0.25), (1.0, 0, 0.30), (1.0, 4, 0.10))   # (nature, EVs, weight)


def _weighted(items: List[Optional[str]], prior: Dict[Optional[str], float], default: float = 0.05) -> List[Tuple[Optional[str], float]]:
    w = [(i, prior.get(i, default)) for i in items]
    total = sum(x for _, x in w)
    return [(i, x / total) for i, x in w]


def _variants(gen: int, obs: dict, move: dict, physical: bool):
    """The (item, ability, weight) options the log leaves open for the attacker and for the defender.
    Weights are a rough prior used only by the "likely" ranking; the possible set uses every option."""
    att, dfn = obs["att"], obs["dfn"]
    a_abils, d_abils = _abilities_of(gen, att), _abilities_of(gen, dfn)
    name = obs.get("move")
    if name == "Acrobatics" and not att.get("item") and not att.get("item_gone"):
        raise Unsupported("Acrobatics: whether the attacker holds an item is not shown")
    if name in _WEIGHT_MOVES and (att.get("autotomized") or dfn.get("autotomized") or "Float Stone" in (att.get("item"), dfn.get("item"))
                                  or {"Heavy Metal", "Light Metal"} & set(a_abils + d_abils)):
        raise Unsupported(f"{name}: a weight may have been changed")
    if not a_abils or not d_abils:
        raise Unsupported(f"no ability data for {att['species'] if not a_abils else dfn['species']}")
    if len(a_abils) == 1 and a_abils[0] in _MOLD_BREAKERS:
        broken = set(_raw()["breakable"])
        d_abils = ["(ignored)" if a in broken else a for a in d_abils]
    for ab in a_abils:
        if _unmodelled("ability", ab, "a", move, physical, obs):
            raise Unsupported(f"attacker may have {ab}")
    for ab in d_abils:
        if _unmodelled("ability", ab, "d", move, physical, obs):
            raise Unsupported(f"defender may have {ab}")

    def abil_options(abils: List[str]) -> List[Tuple[Optional[str], float]]:
        counts: Dict[Optional[str], int] = {}
        for a in abils:       # abilities with no effect on this hit collapse into one "neutral" option
            key = a if a in ENGINE_ABILITIES else None
            counts[key] = counts.get(key, 0) + 1
        return [(k, v / len(abils)) for k, v in sorted(counts.items(), key=lambda kv: kv[0] or "")]

    magic = {"Magic Guard", "Sheer Force"} & set(a_abils)
    if att.get("item"):
        a_items = [(att["item"], 1.0)]
    elif _mask_of(att["species"]) and not att.get("item_gone"):
        a_items = [(_mask_of(att["species"]), 1.0)]
    elif att.get("item_gone"):
        a_items = [(None, 1.0)]
    else:
        opts = [None, _CHOICE_BY_CAT[physical][0], _CHOICE_BY_CAT[physical][1], "Expert Belt"]
        if not obs.get("att_recoil_life_orb") and magic:
            opts.append("Life Orb")          # no recoil seen, but Magic Guard / Sheer Force would hide it
        kinds = {move["type"]} | {_ATE[a] for a in a_abils if a in _ATE and move["type"] == "Normal"}
        if "Liquid Voice" in a_abils:
            kinds.add("Water")
        opts += [ti for ti in map(_type_item, sorted(kinds)) if ti]
        if obs.get("terrain"):                          # who is grounded changes what the terrain does
            opts += ["Air Balloon", "Iron Ball"]
        for item, users in species_bound_items(gen).items():     # species-bound items (Light Ball, Thick Club, orbs...)
            if att["species"] in users:
                if _unmodelled("item", item, "a", move, physical):
                    raise Unsupported(f"attacker may hold {item}")
                if item in SUPPORTED_ITEMS and item not in opts:
                    opts.append(item)
        if att.get("repeat", 0) >= 1:
            raise Unsupported("attacker may hold Metronome (same move used twice in a row)")
        if att.get("no_choice"):
            opts = [o for o in opts if o not in ("Choice Band", "Choice Specs")]
        a_items = _weighted(opts, _ATT_ITEM_PRIOR)
    if dfn.get("item"):
        d_items = [(dfn["item"], 1.0)]
    elif dfn.get("item_gone"):
        d_items = [(None, 1.0)]
    else:
        opts = [None] + ([] if physical else ["Assault Vest"]) + (["Eviolite"] if dfn["species"] in _nfe(gen) else [])
        if obs.get("terrain"):
            opts += ["Air Balloon", "Iron Ball"]
        if obs.get("weather") in ("sun", "rain") and gen == 8:
            opts.append("Utility Umbrella")             # the holder is not affected by sun / rain
        for item, users in species_bound_items(gen).items():
            if dfn["species"] in users:
                if _unmodelled("item", item, "d", move, physical):
                    raise Unsupported(f"defender may hold {item}")
                if item in SUPPORTED_ITEMS and item not in opts:
                    opts.append(item)
        if dfn.get("no_vest"):
            opts = [o for o in opts if o != "Assault Vest"]
        d_items = _weighted(opts, _DEF_ITEM_PRIOR)
    if att.get("item") and _unmodelled("item", att["item"], "a", move, physical):
        raise Unsupported(f"attacker holds {att['item']}")
    if dfn.get("item") and _unmodelled("item", dfn["item"], "d", move, physical):
        raise Unsupported(f"defender holds {dfn['item']}")
    a_opts = [(i, ab, wi * wa) for i, wi in a_items for ab, wa in abil_options(a_abils)]
    d_opts = [(i, ab, wi * wa) for i, wi in d_items for ab, wa in abil_options(d_abils)]
    return a_opts, d_opts


@dataclass
class HitConstraint:
    stat: str                          # "def" or "spd": the target's stat this hit tells us about
    feasible: frozenset                # {(EV, nature multiplier)} that could have produced the damage
    hp_evs: Optional[frozenset]        # HP EVs matching the max HP seen (exact-HP logs)
    variants: int
    obs: dict
    loglike: Dict[Tuple[int, float], float] = field(default_factory=dict)   # ranking weight per candidate
    loose: bool = False                # from a percent-only log: wide ranges, HP unknown


def _field_of(obs: dict) -> Field_:
    sc = set(obs.get("screens_def") or ())
    return Field_(weather=obs.get("weather"), reflect="Reflect" in sc, light_screen="Light Screen" in sc,
                  aurora_veil="Aurora Veil" in sc, terrain=obs.get("terrain"), gravity=bool(obs.get("gravity")),
                  knock_boost=bool(obs.get("knock_off_item")))


def _pinch_of(side: dict) -> Optional[bool]:
    hp, mx = side.get("hp"), side.get("maxhp")
    if hp is None or not mx:
        return None
    if mx != 100:                          # exact HP
        return hp * 3 <= mx
    return True if hp <= 33 else False if hp >= 35 else None


def _mon_of(side: dict, gen: int, item: Optional[str], ability: Optional[str], full_hp: bool = False) -> Mon:
    types = tuple(side["types"]) if side.get("types") else None
    if side.get("roost") and side.get("tera_type") in (None, "Stellar"):   # Roost: no Flying type until the end of the turn
        base = types or species_info(gen, side["species"])[1]
        types = tuple(t for t in base if t != "Flying")
        if not types:
            raise Unsupported("a pure Flying-type used Roost this turn (typeless)")
    full_hp = full_hp or bool(side.get("maxhp")) and side.get("hp") == side.get("maxhp") and side.get("attacking", False)
    return Mon(side["species"], side.get("level", 100), item=item, ability=ability, boosts=dict(side.get("boosts") or {}),
               status=side.get("status"), full_hp=full_hp, types_override=types,
               forced_grounded=bool(side.get("forced_grounded")), lifted=bool(side.get("lifted")), tera=side.get("tera_type"),
               paradox=side.get("paradox"), flash_fire=bool(side.get("flash_fire")), fallen=side.get("fallen") or 0, pinch=_pinch_of(side),
               moved_last=bool(side.get("moved_last")), pursuit=bool(side.get("pursuit")), hp_type=side.get("hp_type"),
               hit_no=side.get("hit_no") or 1, exact_hp=side.get("exact_hp"), gender=side.get("gender"), target_first=side.get("target_first"), target_hurt=side.get("target_hurt"))


def _first_index(n: int, pred) -> int:
    """Smallest i in [0, n) with pred(i) true, for a predicate that is false...false true...true; n if none."""
    lo, hi = 0, n
    while lo < hi:
        mid = (lo + hi) // 2
        if pred(mid):
            hi = mid
        else:
            lo = mid + 1
    return lo


def analyse_hit(obs: dict) -> HitConstraint:
    """What one observed hit on the target says about its Def/SpD. Raises Unsupported when it cannot be used."""
    gen = obs["gen"]
    if gen not in SUPPORTED_GENS:
        raise Unsupported(f"gen{gen} not supported yet")
    exact = obs.get("exact", True)
    move = move_info(gen, obs["move"])
    physical = move["cat"] == "P"
    stat = "def" if physical or obs["move"] in _HITS_DEF else "spd"          # Psyshock and the like
    a_stat = "def" if obs["move"] == "Body Press" else "atk" if physical else "spa"
    att, dfn = obs["att"], obs["dfn"]
    if exact:
        d_lo_hp = d_hi_hp = obs["dmg"]
    else:
        # percent-only log: each reading is rounded to a whole percent, and the max HP is unknown (any HP EVs), so the
        # damage in HP points is only known as a band; this makes the result "loose"
        hp_base0 = species_info(gen, dfn["species"])[0][0]
        lvl = dfn.get("level", 100)
        delta = obs["hp_before"] - obs["hp_after"]
        h_min, h_max = calc_hp(hp_base0, 0, SPREAD_IVS, lvl), calc_hp(hp_base0, 252, SPREAD_IVS, lvl)
        d_lo_hp = max(1, math.ceil((delta - 1) * h_min / 100 - 1e-9))
        d_hi_hp = max(d_lo_hp, math.floor((delta + 1) * h_max / 100 + 1e-9))
    if obs["move"] == "Knock Off":
        # the log tells us whether Knock Off found an item: if it removed one, that item is what the target held
        if obs.get("sticky_hold"):
            raise Unsupported("Knock Off against Sticky Hold")
        dfn = dict(dfn)
        if obs.get("knock_off_item"):
            dfn["item"], dfn["item_gone"] = obs["knock_off_item"], False
        else:
            dfn["item"], dfn["item_gone"] = None, True
        obs = dict(obs, dfn=dfn)
    a_opts, d_opts = _variants(gen, obs, move, physical)
    field_ = _field_of(obs)
    full_options = [obs["hp_before"] == obs["maxhp"]] if exact else ([True, False] if obs["hp_before"] >= 99 else [False])
    a_level = att.get("level", 100)

    a_lo, a_hi = _raw_range(gen, att["species"], a_stat, a_level)
    a_base = species_info(gen, att["species"])[0][STATS.index(a_stat)]
    # common attacker offence, only used to weight the "likely" ranking (never to exclude a candidate)
    points = [(calc_stat(a_base, ev, SPREAD_IVS, a_level, nat), w) for nat, ev, w in _ATT_OFFENCE_PRIOR]
    grid = _grid(gen, dfn["species"], stat, dfn.get("level", 100))
    uniq = sorted({g[0] for g in grid})
    n = len(uniq)
    ok_possible = set()
    like = [0.0] * n                    # probability that this raw defence gives exactly `dmg` under the weights
    for a_item, a_abil, wa_v in a_opts:
        atk = _mon_of(att, gen, a_item, a_abil)
        for d_item, d_abil, wd_v in d_opts:
          for full_hp in full_options:
            dmon = _mon_of(dfn, gen, d_item, d_abil, full_hp)
            prep = _prepare(gen, atk, dmon, obs["move"], field_, bool(obs["crit"]), all_orders=True)
            if prep.steps is None:
                raise Unsupported("damage dealt to a target the calculator thinks is immune")
            wv = wa_v * wd_v / len(full_options)
            for roll in range(16):
                # lowest damage this roll can give at the weakest attacker, highest at the strongest; both fall as D rises
                lo_i = _first_index(n, lambda i: min(_roll_values(prep, a_lo, uniq[i], roll)) <= d_hi_hp)
                hi_i = _first_index(n, lambda i: max(_roll_values(prep, a_hi, uniq[i], roll)) < d_lo_hp) - 1
                ok_possible.update(uniq[lo_i:hi_i + 1])
                for a_raw, wp in points:
                    pl = _first_index(n, lambda i: min(_roll_values(prep, a_raw, uniq[i], roll)) <= d_hi_hp)
                    ph = _first_index(n, lambda i: max(_roll_values(prep, a_raw, uniq[i], roll)) < d_lo_hp) - 1
                    for i in range(pl, ph + 1):
                        like[i] += wv * wp / 16.0
    like_by_raw = {uniq[i]: like[i] for i in range(n)}
    feasible = frozenset((ev, m) for raw, ev, m in grid if raw in ok_possible)
    loglike = {(ev, m): math.log(max(like_by_raw[raw], LIKELIHOOD_FLOOR)) for raw, ev, m in grid if raw in ok_possible}

    hp_base = species_info(gen, dfn["species"])[0][0]
    hp_evs = frozenset(ev for ev in EV_VALUES if calc_hp(hp_base, ev, SPREAD_IVS, dfn.get("level", 100)) == obs["maxhp"]) if exact else None
    return HitConstraint(stat, feasible, hp_evs, len(a_opts) * len(d_opts), obs, loglike, loose=not exact)


def _viable(hp_evs: Optional[frozenset], def_set: Optional[frozenset], spd_set: Optional[frozenset]) -> bool:
    """Can some real spread exist? (Def/SpD multipliers must come from one nature; HP + Def + SpD EVs <= 510.)"""
    hp_min = min(hp_evs) if hp_evs else 0
    for d_m in NATURE_MULTS:
        for s_m in NATURE_MULTS:
            if not natures_for(d_m, s_m):
                continue
            d_ev = [ev for ev, m in def_set if m == d_m] if def_set is not None else [0]
            s_ev = [ev for ev, m in spd_set if m == s_m] if spd_set is not None else [0]
            if d_ev and s_ev and hp_min + min(d_ev) + min(s_ev) <= 510:
                return True
    return False


@dataclass
class Cluster:
    """Hits that are consistent with one single spread (a species may run several sets across games)."""
    hp_evs: Optional[frozenset] = None
    sets: Dict[str, Optional[frozenset]] = field(default_factory=lambda: {"def": None, "spd": None})
    hits: List[HitConstraint] = field(default_factory=list)
    loglike: Dict[str, Dict[Tuple[int, float], float]] = field(default_factory=lambda: {"def": {}, "spd": {}})

    def fits(self, c: HitConstraint) -> bool:
        cur = self.sets[c.stat]
        if cur is not None and not (cur & c.feasible):
            return False
        if self.hp_evs is not None and c.hp_evs is not None and not (self.hp_evs & c.hp_evs):
            return False
        if not c.feasible:
            return False
        # one real spread must still exist: HP + Def + SpD within 510 EVs and a nature that fits both multipliers
        sets = dict(self.sets)
        sets[c.stat] = c.feasible if cur is None else cur & c.feasible
        hp = self.hp_evs if c.hp_evs is None else (c.hp_evs if self.hp_evs is None else self.hp_evs & c.hp_evs)
        return _viable(hp, sets["def"], sets["spd"])

    def add(self, c: HitConstraint) -> None:
        cur = self.sets[c.stat]
        self.sets[c.stat] = c.feasible if cur is None else cur & c.feasible
        if c.hp_evs is not None:
            self.hp_evs = c.hp_evs if self.hp_evs is None else self.hp_evs & c.hp_evs
        acc = self.loglike[c.stat]
        for key, v in c.loglike.items():
            acc[key] = acc.get(key, 0.0) + v
        self.hits.append(c)

    def hits_on(self, stat: str) -> int:
        return sum(1 for h in self.hits if h.stat == stat)

    def contains(self, hp_ev: int, def_ev: int, def_mult: float, spd_ev: int, spd_mult: float) -> bool:
        """Is this spread inside the possible set? (EVs are rounded down to the 4-EV steps the stat uses.)"""
        q = lambda e: (min(e, 252) // 4) * 4
        if self.hp_evs is not None and q(hp_ev) not in self.hp_evs:
            return False
        if self.sets["def"] is not None and (q(def_ev), def_mult) not in self.sets["def"]:
            return False
        if self.sets["spd"] is not None and (q(spd_ev), spd_mult) not in self.sets["spd"]:
            return False
        return True


@dataclass
class BulkResult:
    clusters: List[Cluster]
    used: int
    skipped: Dict[str, int]
    loose: Optional[Cluster] = None     # percent-only hits for this species, kept apart from the exact ones
    loose_used: int = 0
    loose_conflict: bool = False


def infer_bulk(observations: List[dict]) -> BulkResult:
    """Combine every usable hit on ONE target species into candidate sets (one cluster per consistent set)."""
    clusters: List[Cluster] = []
    skipped: Dict[str, int] = {}
    used = 0
    loose: Optional[Cluster] = None
    loose_used = 0
    loose_conflict = False
    for obs in observations:
        try:
            c = analyse_hit(obs)
        except Unsupported as e:
            key = str(e)
            skipped[key] = skipped.get(key, 0) + 1
            continue
        if not c.feasible:
            skipped["no spread explains this hit (assumption broken)"] = skipped.get("no spread explains this hit (assumption broken)", 0) + 1
            continue
        if c.loose:
            if loose is None:
                loose = Cluster()
            if loose.sets[c.stat] is not None and not (loose.sets[c.stat] & c.feasible):
                loose_conflict = True          # percent-only hits disagree: several sets, or a wrong assumption
                continue
            loose.add(c)
            loose_used += 1
            continue
        for cl in clusters:
            if cl.fits(c):
                cl.add(c)
                break
        else:
            cl = Cluster()
            cl.add(c)
            clusters.append(cl)
        used += 1
    return BulkResult(clusters, used, skipped, loose, loose_used, loose_conflict)


# ----------------------------------------------------------------------------- "likely" ranking
_COMMON_EVS = (0, 4, 8, 128, 248, 252)
USUAL_TRUST = 0.85        # share of the weight a usage-statistics assumption gets; the rest stays on any other spread


def usual_mix(usual: list, other: list) -> list:
    """[(value, weight)]: the usual values at USUAL_TRUST of the weight, the general ones at the rest. A Pokemon the
    statistics show nearly always with these EVs still sometimes runs another set (16% of sample-team checks)."""
    return [(v, w * USUAL_TRUST) for v, w in usual] + \
        [(v, w * (1 - USUAL_TRUST) / (sum(x for _, x in other) or 1)) for v, w in other]


PRIOR_WEIGHT = 0.01                  # score lost per EV of distance from usual spreads


def _ev_cost(ev: int) -> int:
    return min(abs(ev - c) for c in _COMMON_EVS)


def _mult_cost(m: float) -> int:
    return {1.1: 0, 1.0: 4, 0.9: 12}[m]


def natures_for(def_mult: float, spd_mult: float) -> List[str]:
    """Natures with this Def / SpD multiplier pair (neutral pairs include the five neutral natures)."""
    return [n for n in _raw()["natures"] if nature_mult(n, "def") == def_mult and nature_mult(n, "spd") == spd_mult]


def likely_spreads(cluster: Cluster, top: int = 5) -> List[dict]:
    """Best candidates INSIDE the possible set, ranked by log-likelihood of the observed hits under a rough prior
    over the attacker's offence and items, with a weak pull toward usual competitive EVs. A ranking, not a claim:
    the possible set is the honest answer."""
    hp_opts = sorted(cluster.hp_evs, key=lambda e: (_ev_cost(e), e)) if cluster.hp_evs is not None else \
        sorted(EV_VALUES, key=lambda e: (_ev_cost(e), e))
    hp_opts = hp_opts[:3]

    def axis(stat: str, mult: float) -> List[Tuple[int, float]]:
        s_ = cluster.sets[stat]
        cand = [c for c in (s_ if s_ is not None else [(ev, m) for ev in EV_VALUES for m in NATURE_MULTS]) if c[1] == mult]
        ll = cluster.loglike[stat]
        cand.sort(key=lambda c: (-(ll.get(c, 0.0)) + PRIOR_WEIGHT * (_ev_cost(c[0]) + _mult_cost(c[1])), c))
        return cand[:24]

    out = []
    for d_m in NATURE_MULTS:
        for s_m in NATURE_MULTS:
            if not natures_for(d_m, s_m):              # no nature raises (or lowers) both Def and SpD
                continue
            d_list, s_list = axis("def", d_m), axis("spd", s_m)
            for hp in hp_opts:
                for d_ev, _ in d_list:
                    for s_ev, _ in s_list:
                        if hp + d_ev + s_ev > 510:
                            continue
                        ll_d = cluster.loglike["def"].get((d_ev, d_m), 0.0)
                        ll_s = cluster.loglike["spd"].get((s_ev, s_m), 0.0)
                        cost = _ev_cost(hp) + _ev_cost(d_ev) + _ev_cost(s_ev) + _mult_cost(d_m) + _mult_cost(s_m)
                        score = ll_d + ll_s - PRIOR_WEIGHT * cost
                        out.append(((-score, hp, d_ev, s_ev, d_m, s_m), {
                            "hp_ev": hp, "def_ev": d_ev, "spd_ev": s_ev, "def_mult": d_m, "spd_mult": s_m,
                            "natures": natures_for(d_m, s_m), "score": round(score, 3),
                            "hits_def": cluster.hits_on("def"), "hits_spd": cluster.hits_on("spd")}))
    out.sort(key=lambda x: x[0])
    return [o[1] for o in out[:top]]


# ============================================================================= Stage C: speed from move order
# In a turn, the first two actions tell us who was faster when the turn began. With the opponent's Speed only
# known as a range, a hit of "target moved first" gives a LOWER bound on the target's Speed and "target moved
# second" an UPPER bound (reversed under Trick Room). Same-priority moves only. The possible set must contain the
# truth, so every unknown (opponent spread, items, speed abilities) is allowed to take its most unfavourable value.
SPEED_RAW_MAX = 900
_SPEED_WEATHER_ABILITY = {"Chlorophyll": "sun", "Swift Swim": "rain", "Sand Rush": "sand", "Slush Rush": "hail"}
_ORDER_BREAKER_ABILITIES = {"Stall", "Quick Draw", "Triage"}
_HALVING_ITEMS = {"Iron Ball", "Macho Brace", "Power Anklet", "Power Band", "Power Belt", "Power Bracer",
                  "Power Lens", "Power Weight"}
_SPEED_ITEM_ASSUMPTION = "Lagging Tail and Full Incense (move last whatever the speed) are assumed not held"


def _eff_speed(raw: int, boost: int, mods: List[int]) -> int:
    base = apply_boost(raw, boost)
    return _modify(base, _chain(mods)) if mods else base


def _speed_options(gen: int, view: dict, snap: dict, side: str, move_cat: str, move_type: str, full_hp: bool) -> List[Tuple[List[int], float]]:
    """Every combination of speed modifiers (4096-based lists) this Pokemon could have, given the log, each with a
    rough prior weight (weights add up to 1; used only for the likelihood ranking)."""
    if not view.get("boosts_known", True) or view.get("dynamaxed"):
        raise Unsupported("speed boosts unknown or Dynamax")
    if view.get("transformed"):
        raise Unsupported("a transformed Pokemon (its Speed is the copied one)")
    abilities = _abilities_of(gen, view)
    if not abilities:
        raise Unsupported(f"no ability data for {view['species']}")
    for ab in abilities:
        if ab in _ORDER_BREAKER_ABILITIES:
            raise Unsupported(f"{view['species']} may have {ab} (turn order not speed alone)")
        if ab == "Prankster" and move_cat == "N":
            raise Unsupported(f"{view['species']} may have Prankster with a status move")
        if ab == "Gale Wings" and move_type == "Flying" and (gen == 6 or full_hp):
            raise Unsupported(f"{view['species']} may have Gale Wings with a Flying move")
    status = view.get("status")
    common: List[int] = []
    if snap["tailwind"].get(side):
        common.append(_frac(2))
    if view.get("paradox_spe"):             # Protosynthesis / Quark Drive on Speed, from sun, terrain or Booster Energy
        common.append(_frac(1.5))
    ab_opts: List[List[int]] = []
    for ab in sorted(set(abilities)):
        par_mod = [_frac(0.25 if gen == 6 else 0.5)] if status == "par" else []
        if ab == "Quick Feet" and status:
            ab_opts.append([_frac(1.5)])
            continue
        mods = list(par_mod)
        if ab in _SPEED_WEATHER_ABILITY and (snap.get("weather") == _SPEED_WEATHER_ABILITY[ab]
                                              or (ab == "Slush Rush" and snap.get("weather") == "snow")):
            ab_opts += [mods + [_frac(2)], mods]            # Cloud Nine nearby could cancel it: allow both
        elif ab == "Surge Surfer" and snap.get("terrain") == "electric":
            ab_opts += [mods + [_frac(2)], mods]
        elif ab == "Slow Start":
            ab_opts += [mods + [_frac(0.5)], mods]
        elif ab == "Unburden":
            ab_opts += [mods + [_frac(2)], mods]
        else:
            ab_opts.append(mods)
    if view.get("item"):
        item_opts = [([_frac(1.5)] if view["item"] == "Choice Scarf" else [_frac(0.5)] if view["item"] in _HALVING_ITEMS else [], 1.0)]
    elif view.get("item_gone"):
        item_opts = [([], 1.0)]
    else:
        item_opts = [([], 0.90), ([_frac(1.5)], 0.07), ([_frac(0.5)], 0.03)]
        if view.get("no_choice"):
            item_opts = [([], 0.97), ([_frac(0.5)], 0.03)]
    out = []
    for a in ab_opts:
        for it, w in item_opts:
            out.append((common + a + it, w / len(ab_opts)))
    return out


def _raw_speed_range(gen: int, species: str, level: int) -> Tuple[int, int]:
    base = species_info(gen, species)[0][5]
    return calc_stat(base, 0, 0, level, 0.9), calc_stat(base, 252, 31, level, 1.1)


@functools.lru_cache(maxsize=None)
def _same_spread(base_a: int, base_b: int, level: int) -> frozenset:
    """(Speed with base_a, Speed with base_b) for every EV, IV and nature."""
    return frozenset((calc_stat(base_a, ev, iv, level, m), calc_stat(base_b, ev, iv, level, m))
                     for ev in EV_VALUES for iv in range(32) for m in NATURE_MULTS)


def analyse_order(ev: dict, target_side: str) -> Optional[Tuple[frozenset, Dict[int, float]]]:
    """(possible raw Speed stats of the target, likelihood per stat) from one turn's move order.
    None means the order carries no speed information (priority decided it). Raises Unsupported otherwise."""
    gen = ev["gen"]
    if gen not in SUPPORTED_GENS:
        raise Unsupported(f"gen{gen} not supported yet")
    snap = ev["snap"]
    opp_side = "p2" if target_side == "p1" else "p1"
    tgt, opp = snap[target_side], snap[opp_side]
    if snap.get("weather_unknown"):
        raise Unsupported("unsupported weather")
    import ev_log
    home = ev_log.base_species(tgt["species"])       # the answer is wanted as the base forme's Speed
    tmove, omove = ev["moves"][target_side], ev["moves"][opp_side]
    tm, om = move_info(gen, tmove), move_info(gen, omove)
    if "prio" in tm["flags"] or "prio" in om["flags"]:
        raise Unsupported("a move with conditional priority")
    target_first = ev["first_side"] == target_side
    if tm["priority"] != om["priority"]:
        if (tm["priority"] > om["priority"]) == target_first:
            return None                                   # priority alone explains the order
        raise Unsupported("order contradicts move priority (an unmodelled priority change)")

    t_full = tgt.get("hp") is not None and tgt.get("hp") == tgt.get("maxhp")
    o_full = opp.get("hp") is not None and opp.get("hp") == opp.get("maxhp")
    t_w = _speed_options(gen, tgt, snap, target_side, tm["cat"], tm["type"], t_full)
    o_w = _speed_options(gen, opp, snap, opp_side, om["cat"], om["type"], o_full)
    t_opts, o_opts = [m for m, _ in t_w], [m for m, _ in o_w]
    usual = opp.get("usual_spe")            # (lowest, highest, [(stat, weight)]): its usage statistics' Speed
    o_lo_raw, o_hi_raw = _raw_speed_range(gen, opp["species"], opp.get("level", 100))   # usual: weights only
    known = opp.get("known_spe")             # its real Speed, when its spread is known (ev_solve.known_value)
    if known:
        o_lo_raw = o_hi_raw = known
    o_boost = opp["boosts"].get("spe", 0)
    o_lo = min(_eff_speed(o_lo_raw, o_boost, m) for m in o_opts)
    o_hi = max(_eff_speed(o_hi_raw, o_boost, m) for m in o_opts)
    t_boost = tgt["boosts"].get("spe", 0)
    need_high = target_first != bool(snap.get("trick_room"))      # moved first normally / second under Trick Room: eff >= opponent's slowest
    t_lo, t_hi = _raw_speed_range(gen, tgt["species"], tgt.get("level", 100))
    ok = set()
    for raw in range(max(1, t_lo - 1), t_hi + 2):
        for m in t_opts:
            eff = _eff_speed(raw, t_boost, m)
            if (need_high and eff >= o_lo) or (not need_high and eff <= o_hi):
                ok.add(raw)
                break
    # likelihood of this order for each possible stat, over plausible opponent speeds (ranking only)
    o_base = species_info(gen, opp["species"])[0][5]
    o_level = opp.get("level", 100)
    points = [(calc_stat(o_base, ev, iv, o_level, m), w) for m, ev, iv, w in
              ((1.1, 252, 31, 0.35), (1.0, 252, 31, 0.25), (1.0, 0, 31, 0.25), (0.9, 0, 0, 0.05), (1.0, 4, 31, 0.10))]
    if known:
        points = [(known, 1.0)]
    elif usual:                             # mostly its usage statistics' Speed, a little of any other
        points = usual_mix(usual[2], points)
    o_effs = [(_eff_speed(raw_o, o_boost, m), wp * wm) for raw_o, wp in points for m, wm in o_w]
    like: Dict[int, float] = {}
    for raw in ok:
        total = 0.0
        for m, wt in t_w:
            eff = _eff_speed(raw, t_boost, m)
            total += wt * sum(w for e, w in o_effs if (eff >= e if need_high else eff <= e))
        like[raw] = total
    if home != tgt["species"]:
        theirs = species_info(gen, tgt["species"])[0][5]
        mine = species_info(gen, home)[0][5]
        if mine != theirs:                       # a Mega: the same EVs, IV and nature give another number
            moved: Dict[int, float] = {}
            for here, there in _same_spread(theirs, mine, tgt.get("level", 100)):
                if here in like:
                    moved[there] = max(moved.get(there, 0.0), like[here])
            return frozenset(moved), moved
    return frozenset(ok), like


@dataclass
class SpeedResult:
    possible: Optional[frozenset]          # raw Speed stats still possible (None: no usable turn)
    loglike: Dict[int, float] = field(default_factory=dict)
    used: int = 0
    informative: int = 0                   # turns that actually had a speed comparison
    skipped: Dict[str, int] = field(default_factory=dict)
    conflict: bool = False                 # the turns contradict each other (several sets, or an assumption broke)

    @property
    def lo(self) -> Optional[int]:
        return min(self.possible) if self.possible else None

    @property
    def hi(self) -> Optional[int]:
        return max(self.possible) if self.possible else None


def infer_speed(items: List[Tuple[dict, str]], gen: Optional[int] = None, species: Optional[str] = None,
                level: int = 100) -> SpeedResult:
    """items: (turn-order event, the target's side in that game). All turns must be for one target species/set."""
    possible: Optional[frozenset] = None
    loglike: Dict[int, float] = {}
    used = informative = 0
    skipped: Dict[str, int] = {}
    conflict = False
    for ev, side in items:
        try:
            s = analyse_order(ev, side)
        except Unsupported as e:
            skipped[str(e)] = skipped.get(str(e), 0) + 1
            continue
        used += 1
        if s is None:
            continue
        informative += 1
        stats, like = s
        nxt = stats if possible is None else possible & stats
        if not nxt:
            conflict = True
            continue
        possible = nxt
        for raw, p in like.items():
            loglike[raw] = loglike.get(raw, 0.0) + math.log(max(p, LIKELIHOOD_FLOOR))
    return SpeedResult(possible, loglike, used, informative, skipped, conflict)


def likely_speed(result: SpeedResult, gen: int, species: str, level: int = 100, top: int = 5) -> List[dict]:
    """Best (Speed EVs, nature multiplier, IV) inside the possible set, by likelihood then closeness to usual spreads."""
    if not result.possible:
        return []
    base = species_info(gen, species)[0][5]
    rows = []
    for iv in (31, 0):
        for ev in EV_VALUES:
            for m in NATURE_MULTS:
                raw = calc_stat(base, ev, iv, level, m)
                if raw in result.possible:
                    score = result.loglike.get(raw, 0.0) - PRIOR_WEIGHT * (_ev_cost(ev) + _mult_cost(m) + (30 if iv == 0 else 0))
                    rows.append((-score, ev, m, iv, raw))
    rows.sort()
    return [{"spe_ev": ev, "spe_mult": m, "iv": iv, "stat": raw, "score": round(-neg, 3)} for neg, ev, m, iv, raw in rows[:top]]


def speed_candidates(possible: frozenset, gen: int, species: str, level: int = 100) -> List[Tuple[int, float, int]]:
    """(Speed EVs, nature multiplier, IV) combinations whose stat is in the possible set (IV 31 and IV 0)."""
    base = species_info(gen, species)[0][5]
    out = []
    for iv in (31, 0):
        for ev in EV_VALUES:
            for m in NATURE_MULTS:
                if calc_stat(base, ev, iv, level, m) in possible:
                    out.append((ev, m, iv))
    return out
