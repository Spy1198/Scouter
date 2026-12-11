"""Reverse EV solver for the Team Finder paste: one constraint problem per Pokemon per team, over all its games.

Evidence, from cached replay logs only (no network, no database writes, nothing from the team library):
  * hits taken (KOs and every hit of a multi-hit move included): limit HP and Def / SpD,
  * hits dealt: limit Atk / SpA (weakly, since the target's own spread is unknown),
  * turn order: limits Speed (ev_infer.infer_speed),
  * HP changes of a known share of max HP (Leftovers, recovery moves, Stealth Rock...): limit max HP.
Replays show HP as a rounded-up percentage, so every reading is a range of HP values. Damage uses ev_infer's
engine, which is tested against the real Showdown simulator and cross-checked against @smogon/calc.

Two answers per stat: the FEASIBLE range (every EV value that fits all evidence under the stated assumptions) and
the most likely value inside it (a ranking under usual competitive spreads). A stat nothing limits is left blank.
For the most likely value, a published Smogon spread of that Pokemon that fits all the evidence is preferred
(ev_spreads); without one, a general preference for common EV values decides. Neither changes a feasible range.
Assumed: IVs 31, EVs in steps of 4, at most 508; opponents' own spreads are unknown within usual limits (their
attacking IVs may be 0 when no attack of theirs says otherwise). A hit made or taken in another forme (Mega, Aegislash-Blade) uses that forme's stats.
"""
from __future__ import annotations

import collections
import concurrent.futures
import dataclasses
import hashlib
import json
import logging
import math
import multiprocessing
import os
import threading
import time
from bisect import bisect_left
from functools import lru_cache
from typing import Any, Callable, Dict, List, Optional, Tuple

import ev_infer as E
import ev_log
import ev_spreads
from team_reveals import extract_reveals, family, to_id

VERSION = 28
HEADER = "// INFERRED - best guess, not exact"
STATS = E.STATS
LABEL = {"hp": "HP", "atk": "Atk", "def": "Def", "spa": "SpA", "spd": "SpD", "spe": "Spe"}
logger = logging.getLogger("scout.ev_solve")

EVS = E.EV_VALUES
MULTS = E.NATURE_MULTS
MAX_TOTAL = 508
LOCKED_WIDTH = 36
FLOOR = 1e-3
WORKERS = max(1, min(8, (os.cpu_count() or 1) // 2))      # teams solved at the same time
GUESS_SHARE = 0.9      # published spreads that fit must agree this far before a nature is guessed
# Likelihoods (ranking only, never the feasible ranges) are computed on a coarser grid and shared with neighbours.
_HP_GRID = 4          # every 4th HP EV step
_OFF_GRID = 4         # every 4th attack value
# damaging moves also run by sets that put nothing into the stat, 0 IVs included
_LOW_IV_MOVES = frozenset(("knockoff", "uturn", "rapidspin", "seismictoss", "nightshade", "bodypress", "foulplay",
                           "dragontail", "circlethrow"))
_HP_TYPES = ("Bug", "Dark", "Dragon", "Electric", "Fighting", "Fire", "Flying", "Ghost", "Grass", "Ground", "Ice",
             "Poison", "Psychic", "Rock", "Steel", "Water")
_CHOICE_OFFENCE = ("Choice Band", "Choice Specs", "Life Orb")
_BULKY_ITEMS = ("Leftovers", "Rocky Helmet", "Black Sludge")
_UTILITY = frozenset(("stealthrock", "defog", "spikes", "toxic", "recover", "roost", "softboiled", "slackoff", "wish",
                      "protect", "willowisp", "rapidspin", "leechseed", "toxicspikes", "synthesis", "moonlight"))
_HALF_HEALS = frozenset(("recover", "softboiled", "slackoff", "roost", "milkdrink", "healorder"))


# ----------------------------------------------------------------------------- what a shown HP value means
def hp_window(shown: int, max_hp: int, exact: bool, floor: bool = False) -> Tuple[int, int]:
    """The HP values behind a reading. Replays show ceil(100 * hp / max), and 99 while hp is not full; a few (about 2%,
    see rounds_down) show floor(100 * hp / max), and 1 for under 1%."""
    if exact:
        return shown, shown
    if shown >= 100:
        return max_hp, max_hp
    if shown <= 0:
        return 0, 0
    if floor:
        return (1 if shown == 1 else -(-shown * max_hp // 100)), -(-(shown + 1) * max_hp // 100) - 1
    if shown == 99:
        return 98 * max_hp // 100 + 1, max_hp - 1
    return (shown - 1) * max_hp // 100 + 1, shown * max_hp // 100


_RIPEN = ("Applin", "Flapple", "Appletun", "Dipplin", "Hydrapple")    # Ripen doubles a berry's heal


_SELF_COST = {"substitute": lambda h: h // 4, "curse": lambda h: h // 2, "bellydrum": lambda h: h // 2,
              "filletaway": lambda h: h // 2, "clangoroussoul": lambda h: h * 33 // 100, "shedtail": lambda h: (h + 1) // 2}


def passive_amount(kind: str, max_hp: int, gen: int, types: Tuple[str, ...], species: str = "") -> Optional[int]:
    """HP points a logged heal / chip damage is worth for this max HP; None when the log does not fix it."""
    what = to_id(kind.split(":", 1)[-1])
    ripen = species.startswith(_RIPEN) and gen >= 8
    if what == "unchanged":                         # ev_log: switched back in showing the same HP as when it left
        return 0
    if kind.startswith("cost:"):                    # ev_log: HP a move costs its own user (Showdown rounds down)
        cost = _SELF_COST.get(what)
        return max(1, cost(max_hp)) if cost else None
    if what in ("trap8", "trap6"):                  # ev_log: partial trapping, by the trapper's item
        return max(1, max_hp // int(what[-1]))
    if what == "selfwish":                          # ev_log: its own Wish heals half its max HP
        return max(1, max_hp // 2)
    if what in ("raindish", "icebody"):
        return max(1, max_hp // 16)
    if what in ("voltabsorb", "waterabsorb", "eartheater"):
        return max(1, max_hp // 4)
    if what in ("steelbeam", "mindblown"):          # Math.round(max HP / 2)
        return (max_hp + 1) // 2
    if what == "regenerator":                       # ev_log: switched back in higher than it left
        return max(1, max_hp // 3)
    if what.startswith("tox") and what[3:].isdigit():   # ev_log counts Toxic's turns: n times 1/16 (rounded down)
        return max(1, max_hp // 16) * int(what[3:])
    if what in ("leechseed", "poisonheal"):
        return max(1, max_hp // (16 if gen == 1 else 8))
    if what == "hail":
        return max(1, max_hp // 16)
    if what == "saltcure":
        return max(1, max_hp // (4 if {"Water", "Steel"} & set(types) else 8))
    if what == "sitrusberry" and gen >= 4 and not ripen:
        return max(1, max_hp // 4)
    if what in ("figyberry", "wikiberry", "magoberry", "aguavberry", "iapapaberry") and gen >= 4 and not ripen:
        return max(1, max_hp // (3 if gen >= 8 else 2 if gen == 7 else 8))
    if what in ("spikes1", "spikes2", "spikes3"):   # ev_log counts the layers: 1/8, 1/6, 1/4
        return max(1, max_hp // (8, 6, 4)[int(what[-1]) - 1])
    if kind.startswith("move:") and "@" in kind:     # Synthesis, Moonlight, Morning Sun with the weather (ev_log)
        weather = to_id(kind.split("@", 1)[1])
        share = 2732 if weather == "sun" else 2048 if weather == "none" else 1024
        return max(1, (max_hp * share + 2047) // 4096)           # Showdown's modify(): 0.667, 0.5 or 0.25
    if kind.startswith("move:"):
        return (max_hp + 1) // 2 if what in _HALF_HEALS else None
    if what in ("leftovers", "grassyterrain", "sandstorm"):
        return max(1, max_hp // 16)
    if what == "blacksludge":
        return max(1, max_hp // (16 if "Poison" in types else 8))
    if what == "lifeorb":
        return max(1, max_hp // 10)
    if what == "rockyhelmet":
        return max(1, max_hp // 6)
    if what in ("roughskin", "ironbarbs", "psn", "stickybarb", "solarpower", "baddreams"):
        return max(1, max_hp // 8)
    if what == "brn":
        return max(1, max_hp // (16 if gen >= 7 else 8))
    if what == "stealthrock":
        try:
            steps, _ = E.type_steps(gen, "Rock", types)
        except E.Unsupported:
            return None
        return max(1, int(max_hp * 2.0 ** steps / 8))
    return None


def passive_fits(event: dict, max_hp: int, types: Tuple[str, ...]) -> Optional[bool]:
    amount = passive_amount(event["kind"], max_hp, event["gen"], types, event.get("species") or "")
    if amount is None:
        return None
    exact = event.get("exact", False)
    if exact and event["maxhp"] != max_hp:
        return False
    a, b, c, d = windows(event, max_hp, types)
    if a > b or c > d:
        return False
    sign = 1 if event["heal"] else -1
    lo, hi = (min(max_hp, max(0, x + sign * amount)) for x in (a, b))
    return max(lo, c) <= min(hi, d)


def _halved(hp: int) -> int:
    """HP left after Super Fang / Nature's Madness / Ruination: they take half, rounded down, at least 1."""
    return max(0, hp - max(1, hp // 2))


def chain(trail: list, max_hp: int, exact: bool, gen: int, types: Tuple[str, ...] = ()) -> List[Tuple[int, int]]:
    """The exact HP each reading of one Pokemon's trail (ev_log.Trail) allows at this max HP: every reading's own
    window, narrowed forwards and backwards through the changes whose size the max HP fixes (a Stealth Rock hit, a
    Leftovers heal, poison...). Turn 34: switched in at 88%, Stealth Rock to 76%, Spikes to 64%: the exact HP at 64% is
    then known far closer than "63-64%". An empty window (low > high) means this max HP cannot explain the trail."""
    memo = getattr(trail, "memo", None)
    floor = getattr(trail, "floor", False)
    key = (max_hp, exact, gen, types, floor)
    if memo is not None and key in memo:
        return memo[key]
    iv = [list(hp_window(r["shown"], max_hp, exact, floor)) if r["shown"] is not None else [0, max_hp] for r in trail]
    if not types and getattr(trail, "species", ""):
        try:
            types = tuple(E.species_info(gen, trail.species)[1])
        except Exception:          # an unknown species: hazards sized by type are left unchained below
            types = None
    steps = []
    for r in trail:
        via, step = r.get("via"), None
        if via:
            kind, heal, own_types = via
            if kind == "halved":
                steps.append(("halved", False))
                continue
            if not own_types and types is None and "stealth" in to_id(kind):
                continue_step = None
                steps.append(continue_step)
                continue
            amount = passive_amount(kind, max_hp, gen, tuple(own_types or types or ()), getattr(trail, "species", ""))
            if amount is not None:
                step = (amount, heal)
        steps.append(step)
    for _ in range(2):
        for i in range(1, len(iv)):                # forwards: what the reading before allows, moved by the change
            if steps[i] is None:
                continue
            amount, heal = steps[i]
            lo, hi = iv[i - 1]
            if amount == "halved":
                lo, hi = _halved(lo), _halved(hi)
            else:
                lo, hi = (min(max_hp, lo + amount), min(max_hp, hi + amount)) if heal else \
                    (max(0, lo - amount), max(0, hi - amount))
            iv[i] = [max(iv[i][0], lo), min(iv[i][1], hi)]
        for i in range(len(iv) - 1, 0, -1):        # backwards, where no capping at full HP or 0 can hide the size
            if steps[i] is None:
                continue
            amount, heal = steps[i]
            lo, hi = iv[i]
            if amount == "halved":
                # before: every HP that halving leaves inside [lo, hi] (1 -> 0, 2 -> 1, then h -> h - h // 2)
                first = 1 if lo <= 0 else 2 if lo == 1 else 2 * lo - 1
                last = 1 if hi <= 0 else 2 * hi
                iv[i - 1] = [max(iv[i - 1][0], first), min(iv[i - 1][1], last)]
            elif heal and hi < max_hp:
                iv[i - 1] = [max(iv[i - 1][0], lo - amount), min(iv[i - 1][1], hi - amount)]
            elif not heal and lo > 0:
                iv[i - 1] = [max(iv[i - 1][0], lo + amount), min(iv[i - 1][1], hi + amount)]
    out = [(a, b) for a, b in iv]
    if memo is not None:
        memo[key] = out
    return out


def windows(obs: dict, max_hp: int, types: Tuple[str, ...] = ()) -> Tuple[int, int, int, int]:
    """(before low, before high, after low, after high): the exact HP behind an event's two readings, followed through
    its Pokemon's trail when the log parse gave one, else from the two readings alone."""
    exact = obs.get("exact", False)
    trail, at = obs.get("trail"), obs.get("at")
    if trail is not None and at is not None and 0 < at < len(trail):
        # each step carries its own types when they are not the trail's species' (Tera, a Mega, a type change):
        # this event's types must not stand in for the other steps (a Mega's resisted Stealth Rock before it evolved)
        iv = chain(trail, max_hp, exact, obs.get("gen", 9))
        (a, b), (c, d) = iv[at - 1], iv[at]
        return a, b, c, d
    floor = obs.get("floor", False)
    return hp_window(obs["hp_before"], max_hp, exact, floor) + hp_window(obs["hp_after"], max_hp, exact, floor)


def rounds_down(game) -> bool:
    """Does this replay show HP rounded down? (A few do, about 2% of cached ones.) Rounded up, a 1/8 hit from full
    shows at least 88% and a 1/16 hit at least 94%; 87% or 93% after one means rounded down."""
    for e in game.passive:
        if e.get("exact") or e["heal"] or e["hp_before"] != 100:
            continue
        what = to_id(e["kind"].split(":", 1)[-1])
        if what == "stealthrock":
            try:
                types = tuple(e.get("types") or E.species_info(e["gen"], ev_log.base_species(e["species"]))[1])
                steps, _ = E.type_steps(e["gen"], "Rock", types)
            except (E.Unsupported, KeyError):
                continue
            share = {0: 8, -1: 16}.get(steps)
        else:
            share = {"psn": 8, "spikes1": 8, "leechseed": 8, "tox1": 16, "sandstorm": 16, "hail": 16,
                     "brn": 16 if e["gen"] >= 7 else 8, "rockyhelmet": 6, "roughskin": 8, "ironbarbs": 8,
                     "blacksludge": 8, "stickybarb": 8, "solarpower": 8, "dryskin": 8, "baddreams": 8}.get(what)
        if share and e["hp_after"] == {6: 83, 8: 87, 16: 93}[share]:
            return True
    return False


def fixed_fits(obs: dict, max_hp: int) -> bool:
    exact = obs.get("exact", False)
    if exact and obs["maxhp"] != max_hp:
        return False
    damage = obs["att"].get("level", 100)
    a, b, c, d = windows(obs, max_hp)
    if a > b:
        return False
    if obs["hp_after"] <= 0:
        return a <= damage
    return max(a - damage, c) <= min(b - damage, d)


# ----------------------------------------------------------------------------- one hit
def _rolls(prep, base: int) -> Tuple[int, ...]:
    """ev_infer._roll_values after the base damage, all 16 rolls (first modifier order)."""
    if prep.steps is None:
        return (0,) * 16
    shared = getattr(prep, "_after_base", None)
    if shared is None:
        chain = E._chain(prep.fin_orders[0]) if prep.fin_orders[0] else None
        shared = prep._after_base = (prep.weather_mod, prep.crit, prep.stab_mod if prep.has_stab else None, prep.steps,
                                     prep.burn, chain)
    return _finish(base, shared)


@lru_cache(maxsize=1 << 17)
def _finish(base: int, after: tuple) -> Tuple[int, ...]:
    """The same few modifiers meet the same base damage over and over, so each pair is worked out once."""
    weather_mod, crit, stab_mod, steps, burn, chain = after
    if weather_mod is not None:
        base = E._modify(base, weather_mod)
    if crit:
        base = int(base * 1.5)
    out = []
    for roll in range(16):
        d = base * (100 - roll) // 100
        if stab_mod is not None:
            d = E._modify(d, stab_mod)
        if steps > 0:
            d *= 2 ** steps
        else:
            for _ in range(-steps):
                d //= 2
        if burn:
            d = E._modify(d, 2048)
        if chain:
            d = E._modify(d, chain)
        out.append(d if d > 1 else 1)
    return tuple(out)


def _base(prep, a_raw: int, d_raw: int) -> int:
    attack = E._modify(E.apply_boost(a_raw, prep.a_boost) if prep.a_boost else a_raw, prep.a_mod)
    defense = E.apply_boost(d_raw, prep.d_boost) if prep.d_boost else d_raw
    if prep.sand_spd or prep.snow_def:
        defense = E._modify(defense, E._frac(1.5))
    defense = E._modify(defense, prep.d_mod)
    return (((2 * prep.level // 5 + 2) * prep.bp * attack) // defense) // 50 + 2


def prepare(gen: int, atk: "E.Mon", dfn: "E.Mon", move: str, field_: "E.Field_", crit: bool):
    return E._prepare(gen, atk, dfn, move, field_, crit, all_orders=False, allow_flags=frozenset(("multi",)))


def damage_values(prep, a_raw: int, d_raw: int) -> List[int]:
    return _rolls(prep, _base(prep, a_raw, d_raw))


@dataclasses.dataclass
class Hit:
    """A hit reduced to its attacker/defender options; the unknown stat is filled in by the caller."""
    stat: str                              # the scouted Pokemon's unknown stat: def, spd, atk or spa
    preps: List[Tuple[Any, float]]         # (prepared situation, weight)
    obs: dict


def _setup(obs: dict) -> Tuple[List[Tuple[Any, float]], bool]:
    """Every (item, ability) combination the log leaves open, prepared. Raises E.Unsupported."""
    gen, name = obs["gen"], obs["move"]
    move = E.move_info(gen, name)
    if move["cat"] == "N":
        raise E.Unsupported(f"{name} is not a damaging move")
    physical = move["cat"] == "P"
    att, dfn = dict(obs["att"]), dict(obs["dfn"])
    if "Mimicry" in (att.get("ability"), dfn.get("ability")):
        raise E.Unsupported("Mimicry changes types with the terrain")
    att["repeat"] = 0                      # Metronome is assumed not held unless the log shows it
    if name == "Knock Off":
        if obs.get("sticky_hold"):
            raise E.Unsupported("Knock Off against Sticky Hold")
        knocked = obs.get("knock_off_item")
        if not knocked and not dfn.get("item_gone"):
            # the log only names Knock Off when it removes something it can show: not on a KO, nor when the hit
            # popped an Air Balloon first. The 1.5x power applied all the same.
            if dfn.get("item") == "Air Balloon":
                knocked = dfn["item"]
            elif obs["hp_after"] <= 0:
                raise E.Unsupported("Knock Off KO: whether the target held an item is not shown")
            elif obs.get("att_fainted"):
                raise E.Unsupported("Knock Off: its user fainted before it could remove an item")
        dfn["item"], dfn["item_gone"] = knocked, not knocked
        obs = dict(obs, knock_off_item=knocked)
    att["attacking"], att["hit_no"] = True, obs.get("hit_no", 1)
    powers: List[Any] = [None]
    if name in ("Eruption", "Water Spout") and att.get("hp") and att.get("maxhp"):
        if obs.get("exact") and att["maxhp"] != 100:
            powers = [(att["hp"], att["maxhp"])]          # real numbers (a tournament log): the power is known
        elif att["hp"] < att["maxhp"]:
            # a percentage: shown rounded up (floored in a few replays; see hp_values). Every power the HP that
            # could show it allows, as (power, 150) so that 150 * HP / max HP gives that power
            low, high = max(0.0, (att["hp"] - 1) / 100), min((att["hp"] + 1) / 100, 0.999999)
            powers = [(bp, 150) for bp in range(max(1, int(150 * low)), int(150 * high) + 1)]
    work = dict(obs, att=att, dfn=dfn)
    field_ = E._field_of(work)
    full = obs["hp_before"] >= obs["maxhp"]
    hidden = name == "Hidden Power"
    found: Dict[str, List[Any]] = {}                  # options that calculate the same are tried once
    for hp_type, power in ((t, p) for t in (_HP_TYPES if hidden else (None,)) for p in powers):
        att["hp_type"], att["exact_hp"] = hp_type, power
        a_opts, d_opts = E._variants(gen, work, dict(move, type=hp_type) if hp_type else move, physical)
        for a_item, a_abil, wa in a_opts:
            a = E._mon_of(att, gen, a_item, a_abil)
            for d_item, d_abil, wd in d_opts:
                d = E._mon_of(dfn, gen, d_item, d_abil, full)
                prep = prepare(gen, a, d, name, field_, bool(obs["crit"]))
                if prep.steps is None:
                    continue                          # the hit landed, so the target did not have this option
                if hidden and (prep.steps > 0) - (prep.steps < 0) != obs.get("eff", 0):
                    continue                          # not what the log said about effectiveness
                weight = wa * wd / (len(_HP_TYPES) if hidden else 1) / len(powers)
                found.setdefault(repr(prep), [prep, 0.0])[1] += weight
    if not found:
        raise E.Unsupported("the calculator thinks the target is immune")
    return [(prep, weight) for prep, weight in found.values()], physical


def make_hit(obs: dict, taken: bool) -> Hit:
    if obs["move"] == "Hidden Power" and not taken:
        raise E.Unsupported("Hidden Power dealt: its user may not run 31 IVs")
    preps, _ = _setup(obs)
    stat = preps[0][0].d_stat if taken else preps[0][0].a_stat
    return Hit(stat, preps, obs)


@lru_cache(maxsize=None)
def _stat_value(gen: int, species: str, stat: str, ev: int, mult: float, level: int) -> int:
    base = E.species_info(gen, species)[0][STATS.index(stat)]
    return E.calc_hp(base, ev, 31, level) if stat == "hp" else E.calc_stat(base, ev, 31, level, mult)


NEAR_EVS, NEAR_WEIGHT = 8, 0.05    # usual_stat also allows this many EVs either side, at this weight each
MAXED_LISTED = 80.0     # the usage statistics' listed spreads must cover this much (percent) of the Pokemon's use ...
MAXED_SHARE = 0.9       # ... and this share of that must put the same EVs in the stat, to assume those EVs


def usual_stat(gen: int, fmt: str, species: str, stat: str, level: int = 100):
    """(lowest, highest, [(value, weight)]) when the format's usage statistics show nearly every set of this Pokemon
    puts the same EVs in this stat (Weavile: 252 Attack, 252 Speed, 0 HP, 0 Def in 93% of its use); None otherwise,
    and then the whole range stays allowed (Buzzwole's Attack varies). Only the natures those spreads use count, so
    the range has an upper limit as well as a lower one. Attack, Special Attack and Speed at 0 EVs are not assumed:
    such a set may also run 0 IVs, which the statistics do not show."""
    if not fmt or stat not in STATS:
        return None
    try:
        import paste_fill
        tier = paste_fill._tier(fmt)
        table = paste_fill._table(paste_fill.USAGE_PATH).get(str(gen), {}).get(tier) or {}
        # the scouted tier's own statistics only: a Pokemon borrowed from a lower tier's statistics (Armaldo in OU)
        # is run differently when it shows up here
        row = next((table[k] for k in paste_fill._keys(species) if k in table), {})
        rows = row.get("s") or []
    except Exception:
        return None
    i = STATS.index(stat)
    listed = sum(row[2] for row in rows)
    shares: Dict[int, float] = collections.Counter()
    for row in rows:
        shares[row[1][i]] += row[2]
    if not rows or listed < MAXED_LISTED:
        return None
    ev, share = max(shares.items(), key=lambda kv: kv[1])
    if share < MAXED_SHARE * listed or (ev == 0 and stat in ("atk", "spa", "spe")):
        return None
    try:
        # a few EVs either side as well (0 or 4 left over, 248 or 252): spreads that differ only by those are common
        # and the statistics list only the top few spreads
        points = [(_stat_value(gen, species, stat, near, 1.0 if stat == "hp" else E.nature_mult(row[0], stat), level),
                   row[2] * (1.0 if near == ev else NEAR_WEIGHT))
                  for row in rows if row[1][i] == ev
                  for near in range(max(0, ev - NEAR_EVS), min(252, ev + NEAR_EVS) + 1, 4)]
    except (E.Unsupported, KeyError, ValueError):
        return None
    total = sum(p for _, p in points)
    merged: Dict[int, float] = collections.defaultdict(float)
    for value, p in points:
        merged[value] += p / total
    return min(merged), max(merged), sorted(merged.items())


def usual_offence(gen: int, fmt: str, species: str, stat: str, level: int = 100):
    """usual_stat for Attack and Special Attack only (what an attacker hit the scouted Pokemon with)."""
    return usual_stat(gen, fmt, species, stat, level) if stat in ("atk", "spa") else None


def attacker_points(obs: dict, stat: str, opp_moves: List[str], opp_item: Optional[str]):
    """(lowest, highest, [(value, weight)]) for an opponent's offence stat. The limits cover every EV and nature (an
    assumed minimum investment gave wrong ranges in testing); signs of attacking only change the weights. IVs of 0
    are allowed unless it shows an attack that a 0 IV set would not run. A Pokemon the usage statistics show maxing
    this stat nearly always (usual_offence) and showing no sign of a bulky set gets most of the weight on those values;
    the limits stay, as some sets differ (an Impish Charizard)."""
    gen, side = obs["gen"], obs["att"]
    species, level = side["species"], side.get("level", 100)
    base = E.species_info(gen, species)[0]
    own, other = base[STATS.index(stat)], base[STATS.index("spa" if stat == "atk" else "atk")]
    bulky = opp_item in _BULKY_ITEMS or any(to_id(m) in _UTILITY for m in opp_moves)
    offensive = opp_item in _CHOICE_OFFENCE or (not bulky and own >= 100 and own >= other
                                                and own >= max(base[2], base[4]))
    usual = None
    if not bulky and _attacks_with(gen, stat, list(opp_moves) + [obs.get("move")]):
        usual = usual_offence(gen, obs.get("format") or "", species, stat, level)
    lo, hi, points = _attacker_default(gen, stat, species, level, base, own, offensive, opp_moves, obs)
    return (lo, hi, E.usual_mix(usual[2], points)) if usual else (lo, hi, points)


def _attacker_default(gen, stat, species, level, base, own, offensive, opp_moves, obs):
    value = lambda ev, mult: _stat_value(gen, species, stat, ev, mult, level)
    if stat == "def":                      # Body Press
        points = [(value(252, 1.1), .35), (value(252, 1.0), .35), (value(0, 1.0), .3)]
        return E.calc_stat(base[2], 0, 31, level, 0.9), value(252, 1.1), points
    if offensive:
        points = [(value(252, 1.1), .45), (value(252, 1.0), .45), (value(128, 1.0), .1)]
    else:
        points = [(value(0, 1.0), .5), (value(0, 0.9), .1), (value(128, 1.0), .1), (value(252, 1.0), .2),
                  (value(252, 1.1), .1)]
    iv = 31 if _attacks_with(gen, stat, list(opp_moves) + [obs.get("move")]) else 0
    return E.calc_stat(own, 0, iv, level, 0.9), value(252, 1.1), points


def _attacks_with(gen: int, stat: str, moves: List[Optional[str]]) -> bool:
    """Does any of these moves show that the set relies on this stat?"""
    for move in moves:
        if not move or to_id(move) in _LOW_IV_MOVES:
            continue
        try:
            if E.move_info(gen, move)["cat"] == ("P" if stat == "atk" else "S"):
                return True
        except E.Unsupported:
            continue
    return False


class Taken:
    """A hit on the scouted Pokemon: for each of its Def/SpD values, the damage the attacker could do."""

    def __init__(self, hit: Hit, d_values: List[int], attacker: Tuple[int, int, list]):
        lo_a, hi_a, self._points = attacker
        self.obs = hit.obs
        self._preps, self._d_values = hit.preps, d_values
        self._by_bases: Dict[tuple, Dict[int, float]] = {}
        self._hist: Dict[int, Dict[int, float]] = {}
        self._spans: Dict[int, Tuple[int, int, int, int, bool]] = {}
        self.d_min, self.d_max = [], []
        for d_raw in d_values:
            low, high = 10 ** 9, 0
            for prep, _ in hit.preps:
                least = _rolls(prep, _base(prep, lo_a, d_raw))[15]
                most = _rolls(prep, _base(prep, hi_a, d_raw))[0]
                if least < low:
                    low = least
                if most > high:
                    high = most
            self.d_min.append(low)
            self.d_max.append(high)
        self._neg_min = [-x for x in self.d_min]       # ascending, for bisect
        self._neg_max = [-x for x in self.d_max]

    def hist(self, index: int) -> Dict[int, float]:
        """How likely each damage value is against this Def / SpD value."""
        found = self._hist.get(index)
        if found is None:
            d_raw = self._d_values[index]
            bases = tuple(_base(prep, a_raw, d_raw) for prep, _ in self._preps for a_raw, _ in self._points)
            found = self._by_bases.get(bases)           # neighbouring values often give the same damage
            if found is None:
                found = self._by_bases[bases] = {}
                next_base = iter(bases)
                for prep, weight in self._preps:
                    for _, w in self._points:
                        share = weight * w / 16
                        for dmg in _rolls(prep, next(next_base)):
                            found[dmg] = found.get(dmg, 0.0) + share
            self._hist[index] = found
        return found

    def span(self, max_hp: int) -> Tuple[int, int, int, int, bool]:
        obs = self.obs
        a, b, c, e = windows(obs, max_hp, tuple(obs["dfn"].get("types") or ()))
        if obs["hp_after"] <= 0:
            c, e = 0, 0
        return a, b, c, e, obs["hp_after"] <= 0

    def fit(self, max_hp: int) -> Tuple[int, int]:
        """The index range [first, last) of d_values (ascending) that can explain the hit at this max HP."""
        if self.obs.get("exact") and self.obs["maxhp"] != max_hp:
            return 0, 0
        a, b, c, e, ko = self.span(max_hp)
        if a > b or (not ko and c > e):
            return 0, 0
        need_lo, need_hi = (a, 10 ** 9) if ko else (max(1, a - e), b - c)
        if need_hi < need_lo:
            return 0, 0
        first = bisect_left(self._neg_min, -need_hi)          # first d whose lowest damage is <= need_hi
        last = bisect_left(self._neg_max, -need_lo + 1)       # after the last d whose highest damage is >= need_lo
        return first, max(first, last)

    def likelihood(self, max_hp: int, index: int) -> float:
        span = self._spans.get(max_hp)
        if span is None:
            span = self._spans[max_hp] = self.span(max_hp)
        a, b, c, e, ko = span
        if a > b or (not ko and c > e):
            return 0.0
        hist = self.hist(index)
        total = 0.0
        if ko:
            for dmg, weight in hist.items():
                if dmg >= a:
                    total += weight * ((b if b < dmg else dmg) - a + 1)
        else:
            get = hist.get
            for dmg in range(a - e, b - c + 1):          # outside this the two HP readings cannot both be met
                weight = get(dmg)
                if weight is not None:
                    high, low = e + dmg, c + dmg
                    total += weight * ((b if b < high else high) - (a if a > low else low) + 1)
        return total / (b - a + 1)


def known_value(gen: int, species: str, stat: str, spread: Optional[dict], level: int = 100) -> Optional[int]:
    """One stat of a Pokemon whose real spread is known ({"nature", "evs", "ivs"}); None when it does not say."""
    if not spread or not spread.get("evs"):
        return None
    try:
        base = E.species_info(gen, species)[0][STATS.index(stat)]
    except (E.Unsupported, KeyError):
        return None
    ev, iv = spread["evs"].get(stat, 0), (spread.get("ivs") or {}).get(stat, 31)
    if stat == "hp":
        return E.calc_hp(base, ev, iv, level)
    return E.calc_stat(base, ev, iv, level, E.nature_mult(spread["nature"], stat) if spread.get("nature") else 1.0)


def dealt_constraint(hit: Hit, a_values: List[int], known: Optional[dict] = None) -> Tuple[List[bool], List[float]]:
    """For each of the scouted Pokemon's Atk/SpA values: can it explain the damage done, and how well?
    The target's max HP and Def are unknown: any value for "can", usual spreads for "how well". Where the format's
    usage statistics show nearly every set with the same HP or Def EVs (usual_stat), mostly those values. known: the
    target's real spread, when the private library has it: then its exact HP and Def."""
    obs = hit.obs
    gen, side = obs["gen"], obs["dfn"]
    species, level = side["species"], side.get("level", 100)
    d_stat = hit.preps[0][0].d_stat
    value = lambda stat, ev, mult: _stat_value(gen, species, stat, ev, mult, level)
    d_lo, d_hi = value(d_stat, 0, 0.9), value(d_stat, 252, 1.1)
    d_points = [(value(d_stat, 0, 1.0), .45), (value(d_stat, 252, 1.0), .3), (value(d_stat, 252, 1.1), .25)]
    hp_all = [value("hp", ev, 1.0) for ev in (0, 252)]
    fmt = obs.get("format") or ""
    usual_d, usual_hp = usual_stat(gen, fmt, species, d_stat, level), usual_stat(gen, fmt, species, "hp", level)
    # a target whose usage statistics nearly always show these EVs: mostly those values (weights only: the limits
    # stay, as the assumption is wrong for some sets)
    if usual_d:
        d_points = E.usual_mix(usual_d[2], d_points)
    hp_like = [(usual_hp[0], E.USUAL_TRUST), (usual_hp[1], E.USUAL_TRUST)] if usual_hp else []
    d_known = known_value(gen, species, d_stat, known, level) if species == ev_log.base_species(species) else None
    hp_known = known_value(gen, species, "hp", known, level) if d_known else None
    if d_known and hp_known:
        d_lo = d_hi = d_known
        d_points = [(d_known, 1.0)]
        hp_all, hp_like = [hp_known, hp_known], []
    exact = obs.get("exact", False)
    ko = obs["hp_after"] <= 0

    def window(max_hp):
        a, b, c, e = windows(obs, max_hp, tuple(side.get("types") or ()))
        return (a, b, 0, 0) if ko else (a, b, c, e)

    maxes = [obs["maxhp"]] if exact else range(hp_all[0], hp_all[1] + 1)
    spans = [w for w in (window(h) for h in maxes) if w[0] <= w[1] and w[2] <= w[3]] or \
        [window(h) for h in maxes]
    need_lo = min((a if ko else max(1, a - e)) for a, b, c, e in spans)
    need_hi = 10 ** 9 if ko else max(b - c for a, b, c, e in spans)
    hp_pick = sorted({h for h, _ in hp_like}) if hp_like else hp_all
    points = [w for w in ([window(obs["maxhp"])] if exact else [window(h) for h in hp_pick]) if w[0] <= w[1]] or \
        [hp_window(obs["hp_before"], h, exact) + hp_window(obs["hp_after"], h, exact) for h in hp_pick]
    cache: Dict[Tuple[int, int], List[int]] = {}

    def rolls(i: int, prep, base: int) -> List[int]:
        if (i, base) not in cache:
            cache[(i, base)] = _rolls(prep, base)
        return cache[(i, base)]

    ok = []
    for a_raw in a_values:
        low = min(rolls(i, p, _base(p, a_raw, d_hi))[15] for i, (p, _) in enumerate(hit.preps))
        high = max(rolls(i, p, _base(p, a_raw, d_lo))[0] for i, (p, _) in enumerate(hit.preps))
        ok.append(low <= need_hi and high >= need_lo)

    def likelihood(a_raw: int) -> float:
        hist: Dict[int, float] = collections.defaultdict(float)
        for i, (prep, weight) in enumerate(hit.preps):
            for d_raw, wd in d_points:
                for dmg in rolls(i, prep, _base(prep, a_raw, d_raw)):
                    hist[dmg] += weight * wd / 16
        total = 0.0
        for a, b, c, e in points:
            for dmg, weight in hist.items():
                count = (min(b, dmg) - a + 1) if ko else (min(b, e + dmg) - max(a, c + dmg) + 1)
                if count > 0:
                    total += weight * count / (b - a + 1) / len(points)
        return total

    sampled = {i: likelihood(a_values[i]) for i in range(0, len(a_values), _OFF_GRID)}
    return ok, [sampled[i - i % _OFF_GRID] for i in range(len(a_values))]


# ----------------------------------------------------------------------------- one Pokemon
class Solver:
    def __init__(self, gen: int, species: str, level: int = 100, used: Optional[set] = None,
                 known: Optional[list] = None):
        self.gen, self.species, self.level = gen, species, level
        self.used = used or set()                       # {"atk", "spa"}: offence stats its moves use
        self.known = known or []                        # [(nature, EVs, log weight)] from ev_spreads
        self.hp_of = [_stat_value(gen, species, "hp", ev, 1.0, level) for ev in EVS]
        self.hp_ok = [True] * len(EVS)
        self.values = {s: sorted({_stat_value(gen, species, s, ev, m, level) for ev in EVS for m in MULTS})
                       for s in ("atk", "def", "spa", "spd", "spe")}
        full = lambda s: (1 << len(self.values[s])) - 1
        self.masks = {s: [full(s)] * len(EVS) for s in ("def", "spd")}     # per HP EV index
        self.hp_like = {s: [[0.0] * len(self.values[s]) for _ in EVS] for s in ("def", "spd")}
        self.masks_off = {s: full(s) for s in ("atk", "spa", "spe")}
        self.like_off = {s: [0.0] * len(self.values[s]) for s in ("atk", "spa", "spe")}
        self.seen = collections.Counter()               # evidence used, per stat
        self.counts = collections.Counter()             # taken / dealt / speed / passive / conflict / skipped
        self.guess: Optional[str] = None                # a nature the published spreads agree on, after pick()

    # ---- evidence
    def add_fixed(self, obs: dict) -> None:
        """Seismic Toss / Night Shade take exactly the attacker's level, so the HP shown bounds this Pokemon's HP."""
        self._add_hp([fixed_fits(obs, h) for h in self.hp_of], "taken")

    def _add_hp(self, fits: List[Optional[bool]], kind: str) -> None:
        if all(f is None for f, ok in zip(fits, self.hp_ok) if ok):
            return
        new = [ok and f is not False for f, ok in zip(fits, self.hp_ok)]
        if not self._alive(new, self.masks["def"], self.masks["spd"]):
            self.counts["conflict"] += 1
            return
        self.hp_ok = new
        self.seen["hp"] += 1
        self.counts[kind] += 1

    def add_passive(self, event: dict, types: Tuple[str, ...]) -> None:
        fits = [passive_fits(event, h, types) if ok else False for h, ok in zip(self.hp_of, self.hp_ok)]
        self._add_hp(fits, "passive")

    @staticmethod
    def _alive(hp_ok, def_masks, spd_masks) -> bool:
        return any(ok and d and s for ok, d, s in zip(hp_ok, def_masks, spd_masks))

    def forme_values(self, forme: str, stat: str) -> Optional[Tuple[List[int], List[List[int]]]]:
        """For a hit in another forme: (that forme's possible stat values, per own value index the indices into them
        that the same EVs and nature give). None when the stat is the same as the base forme's."""
        if forme == self.species:
            return None
        mine, theirs = E.species_info(self.gen, self.species)[0], E.species_info(self.gen, forme)[0]
        if mine[0] != theirs[0]:
            raise E.Unsupported(f"{forme} has a different HP stat")
        if mine[STATS.index(stat)] == theirs[STATS.index(stat)]:
            return None
        found: List[set] = [set() for _ in self.values[stat]]
        for ev in EVS:
            for m in MULTS:
                found[self._index(stat, ev, m)].add(_stat_value(self.gen, forme, stat, ev, m, self.level))
        values = sorted(set().union(*found))
        return values, [sorted(bisect_left(values, v) for v in group) for group in found]

    def add_taken(self, taken: Taken, stat: str, of: Optional[List[List[int]]] = None) -> None:
        """of: for a hit in another forme, own value index -> indices into the values `taken` was built on."""
        plain = of is None
        if of is None:
            of = [[i] for i in range(len(self.values[stat]))]
        fits, masks = [], []
        for h, max_hp in enumerate(self.hp_of):
            first, last = taken.fit(max_hp) if self.hp_ok[h] else (0, 0)
            fits.append((first, last))
            reach = ((1 << last) - 1) ^ ((1 << first) - 1) if plain else \
                sum(1 << i for i, js in enumerate(of) if any(first <= j < last for j in js))
            masks.append(self.masks[stat][h] & reach)
        other = "spd" if stat == "def" else "def"
        new_hp = [ok and bool(m) for ok, m in zip(self.hp_ok, masks)]
        pair = (masks, self.masks[other]) if stat == "def" else (self.masks[other], masks)
        if not self._alive(new_hp, *pair):
            self.counts["conflict"] += 1
            return
        self.hp_ok, self.masks[stat] = new_hp, masks
        memo: Dict[Tuple[int, int], float] = {}
        for h, max_hp in enumerate(self.hp_of):
            if not self.hp_ok[h]:
                continue
            mask = masks[h]
            near = self.hp_of[h - h % _HP_GRID]
            if plain:
                row = self.hp_like[stat][h]
                for i in range(*fits[h]):
                    if mask >> i & 1:
                        value = memo.get((near, i))
                        if value is None:
                            value = memo[(near, i)] = math.log(max(taken.likelihood(near, i), FLOOR))
                        row[i] += value
                continue
            for i, js in enumerate(of):
                if mask >> i & 1:
                    best = -math.inf
                    for j in js:
                        if fits[h][0] <= j < fits[h][1]:
                            if (near, j) not in memo:
                                memo[(near, j)] = math.log(max(taken.likelihood(near, j), FLOOR))
                            best = max(best, memo[(near, j)])
                    self.hp_like[stat][h][i] += best
        self.seen[stat] += 1
        self.counts["taken"] += 1

    def add_offence(self, stat: str, ok: List[bool], like: List[float], kind: str = "dealt") -> None:
        mask = self.masks_off[stat] & sum(1 << i for i, v in enumerate(ok) if v)
        if not mask:
            self.counts["conflict"] += 1
            return
        self.masks_off[stat] = mask
        for i, p in enumerate(like):
            self.like_off[stat][i] += math.log(max(p, FLOOR))
        self.seen[stat] += 1
        self.counts[kind] += 1

    def set_speed(self, result: "E.SpeedResult") -> None:
        if not result.possible:
            return
        values = self.values["spe"]
        mask = sum(1 << i for i, v in enumerate(values) if v in result.possible)
        if not mask:
            return
        self.masks_off["spe"] = mask
        self.like_off["spe"] = [result.loglike.get(v, 0.0) for v in values]
        self.seen["spe"] += result.informative
        self.counts["speed"] += result.informative

    def allowed(self) -> Dict[str, List[int]]:
        """Exactly what is still possible, for stats with evidence: HP as EVs, the others as final stat values."""
        out = {}
        for stat in STATS:
            if not self.seen[stat]:
                continue
            if stat == "hp":
                out[stat] = [ev for ev, ok in zip(EVS, self.hp_ok) if ok]
            elif stat in self.masks:
                mask = 0
                for ok, m in zip(self.hp_ok, self.masks[stat]):
                    mask |= m if ok else 0
                out[stat] = [v for i, v in enumerate(self.values[stat]) if mask >> i & 1]
            else:
                out[stat] = [v for i, v in enumerate(self.values[stat]) if self.masks_off[stat] >> i & 1]
        return out

    # ---- answers
    def _index(self, stat: str, ev: int, mult: float) -> int:
        return bisect_left(self.values[stat], _stat_value(self.gen, self.species, stat, ev, mult, self.level))

    def by_nature(self) -> Dict[str, list]:
        """What each nature allows, for stats with evidence where the nature matters: {stat: [(HP EVs or None,
        {mult: (lo, hi) or None})]}. Def and SpD come per group of HP EVs that allow the same (HP x Def), the others
        once. Shown under the separate ranges, which merge every nature and HP together."""
        out: Dict[str, list] = {}
        for stat in STATS[1:]:
            if not self.seen[stat]:
                continue
            if stat in self.masks:
                rows = []
                for h, ok in enumerate(self.hp_ok):
                    if not ok:
                        continue
                    got = {}
                    for m in MULTS:
                        evs = [ev for ev in EVS if self.masks[stat][h] >> self._index(stat, ev, m) & 1]
                        got[m] = (evs[0], evs[-1]) if evs else None
                    if rows and rows[-1][1] == got:
                        rows[-1][0].append(EVS[h])
                    else:
                        rows.append(([EVS[h]], got))
                rows = [(hps, got) for hps, got in rows if any(got.values())]
            else:
                got = {}
                for m in MULTS:
                    evs = [ev for ev in EVS if self.masks_off[stat] >> self._index(stat, ev, m) & 1]
                    got[m] = (evs[0], evs[-1]) if evs else None
                rows = [(None, got)]
            if any(len({v for v in got.values()}) > 1 or any(v != (0, 252) for v in got.values()) for _, got in rows):
                out[stat] = rows
        return out

    def fits(self, stat: str, ev: int, mult: float) -> bool:
        i = self._index(stat, ev, mult)
        if stat in self.masks:
            return any(ok and m >> i & 1 for ok, m in zip(self.hp_ok, self.masks[stat]))
        return bool(self.masks_off[stat] >> i & 1)

    def ranges(self) -> Dict[str, Dict[str, Any]]:
        out = {}
        for stat in STATS:
            if stat == "hp":
                pairs = [(ev, 1.0) for ev, ok in zip(EVS, self.hp_ok) if ok]
            else:
                pairs = [(ev, m) for ev in EVS for m in MULTS if self.fits(stat, ev, m)]
            evs = [ev for ev, _ in pairs]
            info = {"lo": min(evs, default=0), "hi": max(evs, default=252), "label": "no evidence"}
            if pairs and self.seen[stat]:
                full = (info["lo"], info["hi"]) == (0, 252)
                if not full:
                    info["label"] = "locked" if info["hi"] - info["lo"] <= LOCKED_WIDTH else "constrained"
                elif stat == "hp":
                    # every value from 0 to 252 is still there: narrowed only if most of those between are ruled out
                    if len(pairs) <= len(EVS) // 2:
                        info["label"], info["gaps"] = "constrained", True
                else:
                    # full EV range: only the final stat can still be limited (some natures no longer fit)
                    got = [_stat_value(self.gen, self.species, stat, ev, m, self.level) for ev, m in pairs]
                    if (min(got), max(got)) != (self.values[stat][0], self.values[stat][-1]):
                        info["label"], info["stat"] = "constrained", (min(got), max(got))
            out[stat] = info
        self._cap_to_total(out)
        return out

    @staticmethod
    def _cap_to_total(ranges: Dict[str, Dict[str, Any]]) -> None:
        """A set has 508 EVs to spend: no stat can take what the others are already shown to need."""
        needed = {s: r["lo"] for s, r in ranges.items() if r["label"] != "no evidence"}
        for stat in needed:
            r = ranges[stat]
            left = MAX_TOTAL - sum(v for s, v in needed.items() if s != stat)
            if r["lo"] <= left < r["hi"]:
                r["hi"] = left
                r.pop("stat", None)
                r["label"] = "locked" if r["hi"] - r["lo"] <= LOCKED_WIDTH else "constrained"

    def _prior(self, stat: str, ev: int) -> float:
        usual = {252: 0.0, 0: -0.2, 4: -1.0, 248: -1.2, 8: -1.5, 128: -2.5}.get(ev, -3.5)
        if stat == "hp":
            return {252: 0.0, 248: -0.4, 0: -0.5}.get(ev, usual)
        if stat in ("atk", "spa"):
            if stat not in self.used:
                return 0.0 if ev == 0 else -6.0
            return {252: 0.0, 0: -2.0}.get(ev, usual)
        return usual

    def _nature_prior(self, plus: Optional[str], minus: Optional[str]) -> float:
        if plus is None:
            return -3.0
        score = 0.0
        if minus in ("atk", "spa"):
            score += -4.0 if minus in self.used else 0.0
        else:
            score += -2.5                                 # lowering Def / SpD / Spe is the less common choice
        if plus in ("atk", "spa") and plus not in self.used:
            score += -5.0
        return score

    def pick(self) -> Optional[Tuple[Optional[str], Dict[str, int]]]:
        """The most likely (nature, EVs) inside the feasible ranges, total at most 508. The nature is None unless it is
        the only one the evidence still allows: ranking natures by likelihood was right too rarely to print."""
        published = self._published()
        ranges = self.ranges()
        cands: Dict[str, List[int]] = {}
        for stat in STATS:
            lo, hi = ranges[stat]["lo"], ranges[stat]["hi"]
            wanted = {0, 4, 252, 248, 128, lo, hi, (lo + hi) // 8 * 4}
            if self.seen[stat] and stat != "hp":
                like = self._flat_like(stat)
                wanted |= set(sorted(EVS, key=lambda ev: -like(ev))[:2])
            if stat == "hp" and (self.seen["def"] or self.seen["spd"]):
                wanted |= set(self._likely_hp(2))   # the HP values the hits taken favour, not only the usual ones
            cands[stat] = sorted(ev for ev in wanted if lo <= ev <= hi)
        hp_index = [h for h in (EVS.index(ev) for ev in cands["hp"]) if self.hp_ok[h]]
        hp_index = hp_index or [h for h, ok in enumerate(self.hp_ok) if ok][:1]
        natures = {}
        for name in E._raw()["natures"]:
            plus, minus = E.nature_effect(name)
            natures.setdefault((None, None) if plus == minus else (plus, minus), name)
        best = None
        by_nature: Dict[str, float] = {}
        budget = MAX_TOTAL // 4
        for (plus, minus), name in natures.items():
            mult = {s: 1.1 if s == plus else 0.9 if s == minus else 1.0 for s in STATS}
            offence = {}
            for stat in ("atk", "spa", "spe"):
                offence[stat] = [(ev // 4, self._prior(stat, ev) + self.like_off[stat][i], ev) for ev in cands[stat]
                                 for i in (self._index(stat, ev, mult[stat]),) if self.masks_off[stat] >> i & 1]
            if not all(offence.values()):
                continue
            base = self._knapsack([offence[s] for s in ("atk", "spa", "spe")], budget)
            for h in hp_index:
                bulk = []
                for stat in ("def", "spd"):
                    options = lambda evs: [(ev // 4, self._prior(stat, ev) + self.hp_like[stat][h][i], ev) for ev in evs
                                           for i in (self._index(stat, ev, mult[stat]),) if self.masks[stat][h] >> i & 1]
                    fitting = options(cands[stat])
                    if not fitting:             # none of the usual values fits at this HP: take the edges of what does
                        every = options(EVS)
                        fitting = every[:2] + every[-2:]
                    bulk.append(fitting)
                if not all(bulk):
                    continue
                table = self._knapsack(bulk, budget, base)
                hp_cost = EVS[h] // 4
                head = self._nature_prior(plus, minus) + self._prior("hp", EVS[h])
                for used, (score, chosen) in table.items():
                    if used + hp_cost > budget:
                        continue
                    total = score + head - 0.08 * (budget - used - hp_cost)    # unspent EVs are unusual
                    by_nature[name] = max(total, by_nature.get(name, -math.inf))
                    if best is None or total > best[0]:
                        evs = dict(zip(("atk", "spa", "spe", "def", "spd"), chosen))
                        best = (total, name, dict(evs, hp=EVS[h]))
        if best is None:
            return None
        self.spread_nature = self.published_nature if published else best[1]   # goes with the whole spread
        return (best[1] if len(by_nature) == 1 else None), (published or best[2])

    def _likely_hp(self, top: int) -> List[int]:
        """The HP EVs whose best Def and SpD fit explains the hits taken best (ties: fewer EVs first)."""
        scored = []
        for h, ok in enumerate(self.hp_ok):
            if not ok:
                continue
            total = 0.0
            for stat in ("def", "spd"):
                mask, row = self.masks[stat][h], self.hp_like[stat][h]
                fits = [row[i] for i in range(len(row)) if mask >> i & 1]
                if not fits:
                    total = -math.inf
                    break
                total += max(fits)
            scored.append((-total, EVS[h]))
        return [ev for _, ev in sorted(scored)[:top]]

    def _published(self) -> Optional[Dict[str, int]]:
        """The likeliest published spread that fits every piece of evidence, or None."""
        best, self.guess = None, None
        fitting: List[Tuple[float, str]] = []
        for nature, evs, weight in self.known:
            plus, minus = E.nature_effect(nature)
            mult = {s: 1.0 if plus == minus else 1.1 if s == plus else 0.9 if s == minus else 1.0 for s in STATS}
            h = EVS.index(evs["hp"])
            if not self.hp_ok[h]:
                continue
            score = weight
            for stat in ("atk", "def", "spa", "spd", "spe"):
                i = self._index(stat, evs[stat], mult[stat])
                mask = self.masks[stat][h] if stat in self.masks else self.masks_off[stat]
                if not mask >> i & 1:
                    break
                score += self.hp_like[stat][h][i] if stat in self.masks else self.like_off[stat][i]
            else:
                fitting.append((score, nature))
                if best is None or score > best[0]:
                    best = (score, evs, nature)
        self.published_nature = best[2] if best else None
        if best is None:
            return None
        # how much of the weight of all fitting published spreads goes with the chosen spread's nature
        shares = [(math.exp(score - best[0]), E.nature_effect(nature)) for score, nature in fitting]
        mine = E.nature_effect(best[2])
        if mine[0] != mine[1] and sum(w for w, effect in shares if effect == mine) >= GUESS_SHARE * sum(w for w, _ in shares):
            self.guess = best[2]
        return best[1]

    def _flat_like(self, stat: str):
        if stat in self.masks:
            alive = [h for h, ok in enumerate(self.hp_ok) if ok]
            return lambda ev: max(self.hp_like[stat][h][self._index(stat, ev, 1.0)] for h in alive)
        return lambda ev: self.like_off[stat][self._index(stat, ev, 1.0)]

    @staticmethod
    def _knapsack(groups, budget, start=None):
        table = start or {0: (0.0, ())}
        for options in groups:
            nxt: Dict[int, Tuple[float, tuple]] = {}
            for used, (score, chosen) in table.items():
                for cost, value, ev in options:
                    total = used + cost
                    if total <= budget and (total not in nxt or score + value > nxt[total][0]):
                        nxt[total] = (score + value, chosen + (ev,))
            table = nxt
        return table


# ----------------------------------------------------------------------------- one team over all its games
def _augment(view: dict, known: Optional[dict]) -> dict:
    """Fill an unknown item / ability with what the whole game (or team) revealed."""
    view = dict(view)
    if known:
        if not view.get("item") and not view.get("item_gone") and known.get("item"):
            view["item"] = known["item"]
        if not view.get("ability") and known.get("ability"):
            view["ability"] = known["ability"]
    return view


def known_offence(obs: dict, stat: str, spread: Optional[dict]):
    """attacker_points for an opponent whose real spread is known ({"nature", "evs", "ivs"}): one value, no guessing.
    None when the spread does not say (no EVs listed), so the usual range is used instead."""
    if not spread or not spread.get("evs"):
        return None
    side = obs["att"]
    try:
        base = E.species_info(obs["gen"], side["species"])[0]
    except E.Unsupported:
        return None
    ivs = spread.get("ivs") or {}
    value = E.calc_stat(base[STATS.index(stat)], spread["evs"].get(stat, 0), ivs.get(stat, 31), side.get("level", 100),
                        E.nature_mult(spread["nature"], stat) if spread.get("nature") else 1.0)
    return value, value, [(value, 1.0)]


def _newest_key(match: dict) -> Tuple[int, str]:
    try:
        upload = int(match.get("uploadtime") or 0)
    except (TypeError, ValueError):
        upload = 0
    return upload, str(match.get("date") or "")


def solve_team(gen: int, members: List[dict], matches: List[dict], fetch_log: Callable[[str], Optional[str]],
               deadline: Optional[float] = None,
               known_opponents: Optional[Dict[Tuple[str, str], dict]] = None) -> Dict[str, Any]:
    """{family: {"species", "ranges", "nature", "evs", "counts"}} from every game of one team.

    known_opponents: {(replay id, opponent family): {"nature", "evs", "ivs"}} for opponents whose exact spread is known
    from somewhere else. Their hits then tighten the team's defences. Never cached (see team_solution)."""
    team: Dict[str, dict] = {}
    for m in members:
        one = lambda counter: next(iter(counter)) if len(counter) == 1 else None
        team[m["family"]] = {"species": m["species"], "item": one(m["items"]), "ability": one(m["abilities"]),
                             "moves": list(m["moves"])}
    taken: Dict[str, List[dict]] = collections.defaultdict(list)
    dealt: Dict[str, List[dict]] = collections.defaultdict(list)
    passive: Dict[str, List[dict]] = collections.defaultdict(list)
    speed: Dict[str, List[tuple]] = collections.defaultdict(list)
    opponents: Dict[Tuple[str, str], dict] = {}
    fmt = next((str(m["formatid"]) for m in matches if m.get("formatid")), "")
    # newest game first: where a player changed a spread, the evidence that no longer fits is the older games'
    matches = sorted(matches, key=_newest_key, reverse=True)
    for match in matches:
        log = fetch_log(match.get("replay_id")) if match.get("replay_id") else None
        reveals = extract_reveals(log) if log else None
        if not reveals:
            continue
        side = next((s for s, n in reveals["players"].items() if to_id(n) == to_id(match.get("player"))), None)
        if side is None:
            continue
        rid = match["replay_id"]
        for mon in reveals["p2" if side == "p1" else "p1"]:
            opponents[(rid, family(mon["species"]))] = mon
        game = ev_log.parse_game(log, game_id=rid)
        if rounds_down(game):
            for event in game.hits + game.passive:
                event["floor"] = True
                event["trail"].floor = True
        for hit in game.hits:
            mine, theirs = ("def_side", "att") if hit["def_side"] == side else ("att_side", "dfn")
            if hit[mine] != side:
                continue
            own_key = "dfn" if mine == "def_side" else "att"
            fam = family(hit[own_key]["species"])
            if fam not in team:
                continue
            obs = dict(hit, format=fmt)
            obs[own_key] = _augment(hit[own_key], team[fam])
            obs[theirs] = _augment(hit[theirs], opponents.get((rid, family(hit[theirs]["species"]))))
            (taken if mine == "def_side" else dealt)[fam].append(obs)
        for event in game.passive:
            if event["side"] == side and family(event["species"]) in team:
                passive[family(event["species"])].append(dict(event, game=rid))
        for event in game.speed_events:
            snap = dict(event["snap"])
            fam = family(snap[side]["species"])
            other = "p2" if side == "p1" else "p1"
            snap[side] = _augment(snap[side], team.get(fam))
            snap[other] = _augment(snap[other], opponents.get((rid, family(snap[other]["species"]))))
            try:
                usual = usual_stat(gen, fmt, ev_log.base_species(snap[other]["species"]), "spe",
                                   snap[other].get("level", 100))
            except E.Unsupported:
                usual = None
            if usual and snap[other]["species"] == ev_log.base_species(snap[other]["species"]):
                snap[other] = dict(snap[other], usual_spe=usual)
            spe = known_value(gen, snap[other]["species"], "spe",
                              (known_opponents or {}).get((rid, family(snap[other]["species"]))),
                              snap[other].get("level", 100))
            if spe and snap[other]["species"] == ev_log.base_species(snap[other]["species"]):
                snap[other] = dict(snap[other], known_spe=spe)      # its real Speed (private library)
            if fam in team:
                speed[fam].append((dict(event, snap=snap), side))

    out = {}
    for fam, info in team.items():
        species = info["species"]
        try:
            used = set()
            for move in info["moves"]:
                try:
                    cat = E.move_info(gen, move)["cat"]
                except E.Unsupported:
                    continue
                if cat != "N" and to_id(move) not in _LOW_IV_MOVES:
                    used.add("atk" if cat == "P" else "spa")
            solver = Solver(gen, ev_log.base_species(species), used=used,
                            known=ev_spreads.lookup(gen, species, info["moves"], info["item"]))
        except E.Unsupported:
            continue
        try:
            types = E.species_info(gen, solver.species)[1]
        except E.Unsupported:
            continue
        # game by game, newest first (each game: its HP changes, then hits taken, then hits dealt)
        evidence = [(e, None) for e in passive[fam]] + [(o, True) for o in taken[fam]] + [(o, False) for o in dealt[fam]]
        rank = {m["replay_id"]: i for i, m in enumerate(matches)}
        evidence.sort(key=lambda item: rank.get(item[0].get("game"), len(rank)))
        for obs, is_taken in evidence:
            if is_taken is None:
                solver.add_passive(obs, tuple(obs.get("types") or types))
                continue
            if deadline is not None and time.monotonic() > deadline:
                solver.counts["out of time"] += 1
                continue
            if is_taken and obs["move"] in ("Seismic Toss", "Night Shade"):
                solver.add_fixed(obs)
                continue
            try:
                hit = make_hit(obs, is_taken)
                if not is_taken and hit.stat not in used:
                    solver.counts["skipped"] += 1    # only Knock Off, U-turn and the like: the set may run 0 IVs
                    continue
                forme = solver.forme_values(obs["dfn" if is_taken else "att"]["species"], hit.stat)
                values, of = forme if forme else (solver.values[hit.stat], None)
                if is_taken:
                    other = opponents.get((obs["game"], family(obs["att"]["species"]))) or {}
                    stat = hit.preps[0][0].a_stat
                    points = (known_offence(obs, stat, (known_opponents or {}).get((obs["game"], family(obs["att"]["species"]))))
                              or attacker_points(obs, stat, other.get("moves") or [], obs["att"].get("item")))
                    solver.add_taken(Taken(hit, values, points), hit.stat, of)
                else:
                    ok, like = dealt_constraint(hit, values, (known_opponents or {}).get(
                        (obs["game"], family(obs["dfn"]["species"]))))
                    if of:
                        ok, like = [any(ok[j] for j in js) for js in of], [max(like[j] for j in js) for js in of]
                    solver.add_offence(hit.stat, ok, like)
            except E.Unsupported:
                solver.counts["skipped"] += 1
        if speed[fam]:
            solver.set_speed(E.infer_speed(speed[fam]))
        ranges = solver.ranges()
        picked = solver.pick() if any(r["label"] != "no evidence" for r in ranges.values()) else None
        known = [s for s in STATS if ranges[s]["label"] != "no evidence"]
        out[fam] = {"species": species, "ranges": ranges, "counts": dict(solver.counts), "allowed": solver.allowed(),
                    "by_nature": {s: rows for s, rows in solver.by_nature().items()
                                  if ranges[s]["label"] != "no evidence"},
                    "nature": picked[0] if picked else None,
                    "nature_guess": solver.guess if picked and not picked[0] else None,
                    "evs": {s: picked[1][s] for s in known} if picked else {},
                    "spread": dict(picked[1]) if picked else None,       # all six, for the importable paste
                    "spread_nature": solver.spread_nature if picked else None}
    return out


# ----------------------------------------------------------------------------- text
def range_text(solution: dict) -> str:
    shown, blank = [], []
    for stat in STATS:
        r = solution["ranges"][stat]
        if r["label"] == "no evidence":
            blank.append(LABEL[stat])
            continue
        span = f"{r['lo']}" if r["lo"] == r["hi"] else f"{r['lo']}-{r['hi']}"
        if "stat" in r:
            span += f" (stat {r['stat'][0]}-{r['stat'][1]})"
        if r.get("gaps"):
            span += " (some values only)"
        shown.append(f"{LABEL[stat]} {span} {r['label']}")
    lines = []
    if solution["evs"] and not solution["nature"]:
        lines.append("// nature: a guess from published sets, not shown by the replays" if solution.get("nature_guess")
                     else "// nature: not settled by the evidence")
    if shown:
        lines.append("// feasible: " + ", ".join(shown))
    lines += nature_lines(solution)
    if blank:
        lines.append("// no evidence (left blank): " + ", ".join(blank))
    c = solution["counts"]
    n = lambda count, one, many: f"{count} {one if count == 1 else many}"
    lines.append(f"// from {n(c.get('taken', 0), 'hit', 'hits')} taken, {c.get('dealt', 0)} dealt,"
                 f" {n(c.get('speed', 0), 'speed turn', 'speed turns')}, {n(c.get('passive', 0), 'HP change', 'HP changes')}"
                 + (f"; {c['conflict']} did not fit" if c.get("conflict") else "")
                 + ("; time limit reached" if c.get("out of time") else ""))
    return "\n".join(lines)


def _ev_span(span) -> str:
    return "none" if span is None else str(span[0]) if span[0] == span[1] else f"{span[0]}-{span[1]}"


def _hp_span(hps: List[int]) -> str:
    """HP EVs as short runs: 192-208, 240."""
    runs, start = [], hps[0]
    for a, b in zip(hps, hps[1:] + [None]):
        if b != a + 4:
            runs.append(str(start) if start == a else f"{start}-{a}")
            start = b
    return ", ".join(runs)


NATURE_ROWS = 4      # at most this many HP groups per stat in the text


def nature_lines(solution: dict) -> List[str]:
    """// by nature: what a +, neutral and - nature allow (Heatran: + SpA 60-252, neutral 184-252, - none), and for
    Def / SpD per group of HP EVs: the separate ranges above merge all of these."""
    lines = []
    names = {1.1: "+", 1.0: "neutral", 0.9: "-"}
    for stat, rows in (solution.get("by_nature") or {}).items():
        if not rows:
            continue
        def one(got):
            got = {float(k): v for k, v in got.items()}       # a cached (JSON) solution has the keys as text
            return ", ".join(f"{names[m]} {_ev_span(got.get(m))}" for m in (1.1, 1.0, 0.9) if m in got)
        if rows[0][0] is None:
            lines.append(f"// by nature, {LABEL[stat]}: {one(rows[0][1])}")
            continue
        if (solution.get("ranges") or {}).get("hp", {}).get("label") == "no evidence":
            # HP itself unknown: every HP group is still open, so one line over all of them says the same
            merged: Dict[float, Any] = {}
            for _, got in rows:
                for m, span in got.items():
                    m = float(m)
                    old = merged.get(m)
                    merged[m] = span if old is None else old if span is None else \
                        (min(old[0], span[0]), max(old[1], span[1]))
            lines.append(f"// by nature, {LABEL[stat]} (any HP): {one(merged)}")
            continue
        parts = [f"HP {_hp_span(hps)}: {one(got)}" for hps, got in rows[:NATURE_ROWS]]
        more = f" (+{len(rows) - NATURE_ROWS} more HP groups)" if len(rows) > NATURE_ROWS else ""
        lines.append(f"// HP x {LABEL[stat]} by nature: " + "; ".join(parts) + more)
    return lines


def head_lines(member: dict, gen: Optional[int] = None) -> List[str]:
    """Name, item, ability and Tera type as the replays showed them."""
    first = lambda counter: counter.most_common(1)[0][0] if counter else None
    item, ability, tera = (first(member[k]) for k in ("items", "abilities", "teras"))
    lines = [f"{member['species']} @ {item}" if item else member["species"]]
    if ability:
        lines.append(f"Ability: {ability}")
    elif gen:
        try:
            only = E.species_abilities(gen, member["species"])
        except E.Unsupported:
            only = []
        if len(only) == 1:
            lines.append(f"Ability: {only[0]}  // only one possible")
    if tera:
        lines.append(f"Tera Type: {tera}")
    return lines


def move_lines(member: dict) -> List[str]:
    return [f"- {move}" for move, _ in member["moves"].most_common(4)]


def set_text(member: dict, solution: Optional[dict], gen: Optional[int] = None) -> str:
    lines = head_lines(member, gen)
    if solution and solution["evs"]:
        lines.append("EVs: " + " / ".join(f"{solution['evs'][s]} {LABEL[s]}" for s in STATS if s in solution["evs"]))
        nature = solution["nature"] or solution.get("nature_guess")
        if nature:
            lines.append(f"{nature} Nature")
    lines += move_lines(member)
    lines.append(range_text(solution) if solution else "// EVs: left blank")
    return "\n".join(lines)


def _cache_key(gen: int, members: List[dict], matches: List[dict]) -> str:
    what = [VERSION, gen, sorted((str(m.get("replay_id")), to_id(m.get("player"))) for m in matches),
            sorted((m["family"], sorted(m["moves"]), sorted(m["items"]), sorted(m["abilities"])) for m in members)]
    return hashlib.sha256(json.dumps(what).encode()).hexdigest()[:24]


def team_solution(gen: int, members: List[dict], matches: List[dict], fetch_log: Callable[[str], Optional[str]],
                  cache_dir: Optional[str] = None, deadline: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """solve_team with a per-team cache file. None: generation not supported, or no time left."""
    if gen not in E.SUPPORTED_GENS:
        return None
    path = os.path.join(cache_dir, _cache_key(gen, members, matches) + ".json") if cache_dir else None
    if path and os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            pass
    if deadline is not None and time.monotonic() > deadline:
        return None
    solution = solve_team(gen, members, matches, fetch_log, deadline)
    if path and not any(s["counts"].get("out of time") for s in solution.values()):
        try:
            os.makedirs(cache_dir, exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(solution, fh)
        except OSError:
            pass
    return solution


def _leave_with_parent() -> None:
    """Runs in each worker. The bot kills a scout that takes too long; its workers must not stay behind."""
    parent = multiprocessing.parent_process()
    if parent is not None:
        threading.Thread(target=lambda: (parent.join(), os._exit(0)), daemon=True).start()


def solve_together(jobs: List[Tuple[int, List[dict], List[dict]]], fetch_log: Callable[[str], Optional[str]],
                   cache_dir: Optional[str] = None, deadline: Optional[float] = None) -> Dict[int, Dict[str, Any]]:
    """team_solution for the (gen, members, matches) jobs that need solving, several processes at once, first jobs first.
    Returns {job index: solution}. Whatever is missing (cached, out of time, or anything went wrong) is left to the
    caller, so this can only add speed."""
    waiting = collections.deque(
        i for i, (gen, members, matches) in enumerate(jobs) if gen in E.SUPPORTED_GENS and not (
            cache_dir and os.path.exists(os.path.join(cache_dir, _cache_key(gen, members, matches) + ".json"))))
    workers = min(len(waiting), WORKERS)
    done: Dict[int, Dict[str, Any]] = {}
    if workers < 2:
        return done
    try:
        with concurrent.futures.ProcessPoolExecutor(workers, initializer=_leave_with_parent) as pool:
            running: Dict[Any, int] = {}
            while waiting or running:
                while waiting and len(running) < workers and (deadline is None or time.monotonic() <= deadline):
                    i = waiting.popleft()
                    gen, members, matches = jobs[i]
                    logs = {m["replay_id"]: fetch_log(m["replay_id"]) for m in matches if m.get("replay_id")}
                    running[pool.submit(team_solution, gen, members, matches, logs.get, cache_dir, deadline)] = i
                if not running:
                    break
                finished, _ = concurrent.futures.wait(running, return_when=concurrent.futures.FIRST_COMPLETED)
                for future in finished:
                    i = running.pop(future)
                    if future.exception() is None and future.result() is not None:
                        done[i] = future.result()
    except Exception as exc:
        logger.warning("solving teams side by side failed: %s", type(exc).__name__)
    return done


def team_paste(members: List[dict], solution: Dict[str, Any], gen: Optional[int] = None) -> str:
    return "\n\n".join([HEADER] + [set_text(m, solution.get(m["family"]), gen) for m in members])
