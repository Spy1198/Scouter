"""Known competitive spreads per Pokemon, used only to RANK the "most likely" answer of ev_solve.

ev_spreads.json is built by tools/build_ev_spreads.py from Smogon's public sets and sample teams (pkmn.github.io/smogon).
It is not the private team library. Nothing here narrows a feasible range. (Gaps of the importable paste are filled by
paste_fill, from the same public data.)
"""
from __future__ import annotations

import json
import math
import os
from functools import lru_cache
from typing import Dict, Iterable, List, Optional, Tuple

import ev_log
from team_reveals import to_id

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ev_spreads.json")
STATS = ("hp", "atk", "def", "spa", "spd", "spe")
MOVE_MISS = 2.0         # log-weight lost per revealed move the set does not have
ITEM_MISS = 2.0         # ... and for a revealed item it does not have


@lru_cache(maxsize=1)
def _table(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def species_key(species: str) -> str:
    return to_id(ev_log.base_species(species))


def lookup(gen: int, species: str, moves: Iterable[str] = (), item: Optional[str] = None
           ) -> List[Tuple[str, Dict[str, int], float]]:
    """[(nature, EVs, log weight)] for one Pokemon; empty when nothing is known about it."""
    rows = _table(PATH).get(str(gen), {}).get(species_key(species)) or []
    if not rows:
        return []
    seen = {to_id(m) for m in moves}
    held = to_id(item)
    total = sum(row[2] for row in rows)
    out = []
    for nature, evs, weight, set_moves, set_items in rows:
        score = math.log(weight / total) - MOVE_MISS * len(seen - set(set_moves))
        if held and held not in set_items:
            score -= ITEM_MISS
        out.append((nature, dict(zip(STATS, evs)), score))
    return out
