"""Synthetic scouting scenarios with a KNOWN target spread, for testing ev_infer.

A scenario is one target Pokemon with a hidden true spread, plus several observed hits on it from random
attackers (hidden items / abilities / spreads). The damage comes from ev_infer's own calculator, so this checks
the inference logic and rounding handling; ev_infer is separately validated against the real Showdown sim
(test_ev_damage.py) and against real sim battles (test_ev_truth_battles.py).
"""
from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import ev_infer as E

NATURES = list(E._raw()["natures"])
_ATTACKER_ITEMS = [None, None, "Leftovers", "Choice Band", "Choice Specs", "Life Orb", "Expert Belt", "Muscle Band",
                   "Wise Glasses", "Charcoal", "Mystic Water", "Black Glasses", "Assault Vest", "Eviolite", "Air Balloon", "Iron Ball"]
_TARGET_ITEMS = [None, None, "Leftovers", "Assault Vest", "Eviolite", "Rocky Helmet", "Heavy-Duty Boots", "Air Balloon",
                 "Iron Ball", "Utility Umbrella"]
_WEATHERS = [None, None, None, "sun", "rain", "sand", "hail"]
_TERRAINS = [None, None, None, None, "electric", "grassy", "misty", "psychic"]


@dataclass
class Truth:
    species: str
    gen: int
    level: int
    hp_ev: int
    def_ev: int
    spd_ev: int
    nature: str

    @property
    def def_mult(self) -> float:
        return E.nature_mult(self.nature, "def")

    @property
    def spd_mult(self) -> float:
        return E.nature_mult(self.nature, "spd")


def _spread(rng: random.Random) -> Tuple[int, int, int]:
    """HP / Def / SpD EVs: a mix of typical and random spreads, total at most 510."""
    r = rng.random()
    if r < 0.5:
        hp, d, s = rng.choice([(252, 252, 4), (252, 4, 252), (252, 0, 0), (0, 0, 0), (248, 8, 252), (252, 128, 128),
                               (4, 0, 0), (252, 252, 0), (252, 0, 252), (100, 200, 100)])
    else:
        hp, d, s = (4 * rng.randrange(64) for _ in range(3))
    total = hp + d + s
    while total > 510:
        hp = max(0, hp - 4)
        total = hp + d + s
    return hp, d, s


def make_scenario(rng: random.Random, gen: int, n_hits: int, *, level: int = 100,
                  species_pool: Optional[List[str]] = None) -> Optional[Tuple[Truth, List[dict]]]:
    """One target and `n_hits` observation dicts (the same shape ev_log produces). None if no valid scenario."""
    pool = species_pool or [s for s in E._species_table(gen) if "-Mega" not in s and "-Totem" not in s
                            and not s.startswith(("Arceus", "Silvally"))
                            and E.species_info(gen, s)[0][0] > 1]
    tgt_species = rng.choice(pool)
    hp_ev, def_ev, spd_ev = _spread(rng)
    nature = rng.choice(NATURES)
    truth = Truth(tgt_species, gen, level, hp_ev, def_ev, spd_ev, nature)
    t_abilities = E.species_abilities(gen, tgt_species)
    if not t_abilities:
        return None
    t_ability = rng.choice(t_abilities)
    t_item = rng.choice(_TARGET_ITEMS)
    if t_item == "Utility Umbrella" and gen != 8:
        t_item = None                      # the item only exists in gen 8
    maxhp = E.calc_hp(E.species_info(gen, tgt_species)[0][0], hp_ev, 31, level)
    tmon_base = dict(species=tgt_species, level=level, evs={"hp": hp_ev, "def": def_ev, "spd": spd_ev}, nature=nature)

    obs_list: List[dict] = []
    tries = 0
    while len(obs_list) < n_hits and tries < n_hits * 40:
        tries += 1
        a_species = rng.choice(pool)
        a_abils = E.species_abilities(gen, a_species)
        if not a_abils:
            continue
        a_ability = rng.choice(a_abils)
        a_item = rng.choice(_ATTACKER_ITEMS)
        a_nature = rng.choice(NATURES)
        a_evs = {"atk": rng.choice([0, 0, 252, 252, 4 * rng.randrange(64)]), "spa": rng.choice([0, 0, 252, 252, 4 * rng.randrange(64)])}
        move = rng.choice(_DAMAGING)
        mv = E.move_info(gen, move)
        status = rng.choice([None, None, None, "brn"])
        boosts = {"atk": rng.choice([0, 0, 0, 1, 2, -1]), "spa": rng.choice([0, 0, 0, 1, 2, -1])}
        d_boosts = {"def": rng.choice([0, 0, 0, 1, -1]), "spd": rng.choice([0, 0, 0, 1, -1])}
        crit = rng.random() < 0.15
        weather = rng.choice(_WEATHERS)
        terrain = rng.choice(_TERRAINS)
        if terrain == "psychic" and gen < 7:
            terrain = None
        screens = [s for s in ("Reflect", "Light Screen", "Aurora Veil") if rng.random() < 0.1]
        hp_before = maxhp if rng.random() < 0.5 else rng.randint(max(2, maxhp // 2), maxhp)
        # what the log reveals: a Life Orb always shows itself by its recoil; other items/abilities only sometimes
        reveal_item = a_item == "Life Orb" or rng.random() < 0.25
        reveal_abil = rng.random() < 0.3
        t_status = rng.choice([None, None, None, "par"])

        atk_true = E.Mon(a_species, level, evs=a_evs, nature=a_nature, item=a_item, ability=a_ability, boosts=boosts,
                         status=status)
        dfn_true = E.Mon(tgt_species, level, evs={"hp": hp_ev, "def": def_ev, "spd": spd_ev}, nature=nature,
                         item=t_item, ability=t_ability, boosts=d_boosts, status=t_status, full_hp=hp_before == maxhp)
        f = E.Field_(weather=weather, terrain=terrain, reflect="Reflect" in screens, light_screen="Light Screen" in screens,
                     aurora_veil="Aurora Veil" in screens)
        try:
            rolls = E.damage_rolls(gen, atk_true, dfn_true, move, f, crit)
        except E.Unsupported:
            continue
        roll = rng.randrange(16)
        dmg = rolls[roll]
        if dmg <= 0 or dmg >= hp_before:       # immune, or a KO (the parser drops KOs)
            continue
        # a hidden item that is known not to be Life Orb when no recoil showed: only true if the attacker's item isn't LO
        obs_list.append({
            "gen": gen, "turn": len(obs_list) + 1, "att_side": "p2", "def_side": "p1", "exact": True,
            "att": {"species": a_species, "level": level, "item": a_item if reveal_item else None, "item_gone": False,
                    "ability": a_ability if reveal_abil else None, "status": status, "boosts": dict(boosts), "types": None,
                    "hp": None, "maxhp": None, "repeat": 0},
            "dfn": {"species": tgt_species, "level": level, "item": t_item if rng.random() < 0.25 else None, "item_gone": False,
                    "ability": t_ability if rng.random() < 0.25 else None, "status": t_status, "boosts": dict(d_boosts),
                    "types": None, "hp": hp_before, "maxhp": maxhp, "repeat": 0},
            "move": move, "crit": crit, "weather": weather, "terrain": terrain, "gravity": False,
            "screens_def": screens, "dmg": dmg, "hp_before": hp_before, "hp_after": hp_before - dmg, "maxhp": maxhp,
            "att_recoil_life_orb": a_item == "Life Orb", "att_hp": None, "att_maxhp": None,
            "_truth_roll": roll,
            "_truth_att": {"species": a_species, "evs": a_evs, "nature": a_nature, "item": a_item, "ability": a_ability},
            "_truth_dfn": {"item": t_item, "ability": t_ability},
        })
    if not obs_list:
        return None
    return truth, obs_list


_DAMAGING: List[str] = []


def _init_moves() -> None:
    table = E._move_table(8)
    for name, row in table.items():
        bp, _typ, cat, _pri, flags = row
        if cat in ("P", "S") and bp >= 40 and not (set(flags.split(",")) & E._UNSUPPORTED_FLAGS):
            _DAMAGING.append(name)
    _DAMAGING.sort()


_init_moves()
