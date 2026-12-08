"""Builds ev_spreads.json, paste_sets.json and paste_usage.json from Smogon's public data, downloaded beforehand (this tool does not use the network).

Usage: python tools/build_ev_spreads.py DOWNLOAD_DIR [--holdout]
  DOWNLOAD_DIR/sets/gen1.json ... gen9.json       https://pkmn.github.io/smogon/data/sets/genN.json
  DOWNLOAD_DIR/stats/<format>.json                https://pkmn.github.io/smogon/data/stats/<format>.json
  DOWNLOAD_DIR/teams/<format>.json                https://pkmn.github.io/smogon/data/teams/<format>.json
--holdout leaves out every second sample team of each file, so those can be used to score the solver.
"""
import collections
import glob
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import ev_infer as E  # noqa: E402
import ev_spreads  # noqa: E402
import paste_fill  # noqa: E402
from team_reveals import to_id  # noqa: E402

GENS = (6, 7, 8, 9)              # EV spreads: the generations the calculator handles
SET_GENS = tuple(range(1, 10))   # whole sets and usage numbers: every generation a paste is made for
# Level 5 and doubles-style formats build spreads differently from the singles games being scouted.
SKIP = re.compile(r"lc|littlecup|doubles|vgc|1v1|2v2|triples|rotation|battlestadium|bss")


# For whole sets only the standard singles tiers: other formats allow moves and items that do not import here.
STANDARD = frozenset("ou uu ru nu pu zu ubers ubersuu nfe monotype anythinggoes".split()
                     + "nationaldex nationaldexuu nationaldexru nationaldexubers nationaldexmonotype".split())


def _list(value):
    return value if isinstance(value, list) else [value]


def _flat(values):
    for v in values or []:
        yield from _flat(v) if isinstance(v, list) else (v,)


def _add(table, gen, species, entry, weight):
    """One set or team member. Alternatives (two natures, two spreads) share its weight."""
    natures = _list(entry.get("nature"))
    spreads = _list(entry.get("evs"))
    if not all(isinstance(n, str) for n in natures) or not all(isinstance(s, dict) and s for s in spreads):
        return
    pairs = (list(zip(natures, spreads)) if len(natures) == len(spreads)
             else [(n, s) for n in natures for s in spreads])
    moves = {to_id(m) for m in _flat(entry.get("moves"))}
    items = {to_id(i) for i in _flat(_list(entry.get("item"))) if i}
    for nature, spread in pairs:
        try:
            E.nature_effect(nature)
        except E.Unsupported:
            continue
        evs = tuple(min(252, int(spread.get(s, 0))) // 4 * 4 for s in ev_spreads.STATS)
        if sum(evs) > 508:
            continue
        row = table[gen][ev_spreads.species_key(species)][(nature, evs)]
        row[0] += weight / len(pairs)
        row[1] |= moves
        row[2] |= items


def _add_set(table, gen, species, fmt, entry, mates):
    """One whole set or team member, for filling the gaps of an inferred paste (paste_fill)."""
    if fmt not in STANDARD:
        return
    slots = [[m for m in _list(slot) if isinstance(m, str)] for slot in entry.get("moves") or []]
    slots = sorted(s for s in slots if s)[:4]
    natures, spreads = _list(entry.get("nature")), _list(entry.get("evs"))
    pairs = []
    for i, spread in enumerate(spreads):
        nature = natures[min(i, len(natures) - 1)]
        if isinstance(spread, dict) and spread and isinstance(nature, str):
            evs = {s: min(252, int(spread[s])) // 4 * 4 for s in ev_spreads.STATS if spread.get(s)}
            if sum(evs.values()) <= 508:
                pairs.append((nature, evs))
    if not slots or (gen >= 3 and not pairs):
        return
    names = lambda key: [v for v in _flat(_list(entry.get(key))) if isinstance(v, str) and v]
    ivs = next((v for v in _list(entry.get("ivs")) if isinstance(v, dict)), {})
    key = json.dumps([slots, names("item"), names("ability"), names("teraType"), pairs, ivs], sort_keys=True)
    row = table[gen][ev_spreads.species_key(species)][key]
    row[0] += 1
    row[1].add(fmt)
    row[2] |= mates


def build_sets(source: str, holdout: bool = False) -> dict:
    table = collections.defaultdict(lambda: collections.defaultdict(
        lambda: collections.defaultdict(lambda: [0, set(), set()])))
    for gen, species, fmt, entry, mates in _entries(source, holdout, SET_GENS):
        _add_set(table, gen, species, fmt, entry, mates)
    return {str(gen): {species: [[w, sorted(formats), *json.loads(key), sorted(mates)]
                                 for key, (w, formats, mates) in sorted(rows.items())]
                       for species, rows in sorted(by_species.items())}
            for gen, by_species in sorted(table.items())}


def _top(values, least, most):
    """{name: percent} of the common ones."""
    if not isinstance(values, dict):
        return {}
    ranked = sorted(values.items(), key=lambda kv: -kv[1])[:most]
    return {k: round(v * 100) for k, v in ranked if v >= least and k and k != "Nothing"}


def build_usage(source: str) -> dict:
    """What Smogon's usage statistics say each Pokemon of a tier usually runs."""
    out = collections.defaultdict(dict)
    for path in sorted(glob.glob(os.path.join(source, "stats", "gen*.json"))):
        found = re.match(r"gen(\d)([a-z]+)\.json$", os.path.basename(path))
        if not found or found.group(2) not in STANDARD:
            continue
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        table = {}
        for species, row in (data.get("pokemon") or {}).items():
            if (row.get("usage") or {}).get("weighted", 0) < 0.002:
                continue
            spreads = []
            for text, share in sorted((row.get("spreads") or {}).items(), key=lambda kv: -kv[1])[:3]:
                nature, _, evs = text.partition(":")
                values = [int(x) for x in evs.split("/")] if evs else []
                if len(values) == 6:
                    spreads.append([nature, values, round(share * 100)])
            table[ev_spreads.species_key(species)] = {
                "i": _top(row.get("items"), 0.02, 10), "m": _top(row.get("moves"), 0.04, 14),
                "a": _top(row.get("abilities"), 0.02, 4), "t": _top(row.get("teraTypes"), 0.04, 6), "s": spreads}
        out[found.group(1)][found.group(2)] = table
    return dict(out)


def _entries(source: str, holdout: bool, gens=GENS):
    """(gen, species, format without "genN", set, teammates) for every published set and sample team member."""
    for gen in gens:
        with open(os.path.join(source, "sets", f"gen{gen}.json"), encoding="utf-8") as fh:
            for species, formats in json.load(fh).items():
                for fmt, sets in formats.items():
                    if not SKIP.search(fmt):
                        for entry in sets.values():
                            yield gen, species, fmt, entry, set()
        for path in sorted(glob.glob(os.path.join(source, "teams", f"gen{gen}*.json"))):
            if SKIP.search(os.path.basename(path)):
                continue
            with open(path, encoding="utf-8") as fh:
                teams = json.load(fh)
            fmt = os.path.basename(path)[len(f"gen{gen}"):-len(".json")]
            for index, team in enumerate(teams):
                if holdout and index % 2:
                    continue
                members = team.get("data") or []
                keys = {ev_spreads.species_key(m.get("species", "")) for m in members}
                for entry in members:
                    mine = ev_spreads.species_key(entry.get("species", ""))
                    yield gen, entry.get("species", ""), fmt, entry, keys - {mine}


def build(source: str, holdout: bool = False) -> dict:
    table = collections.defaultdict(lambda: collections.defaultdict(
        lambda: collections.defaultdict(lambda: [0.0, set(), set()])))
    for gen, species, _, entry, _mates in _entries(source, holdout):
        _add(table, gen, species, entry, 1.0)
    return {str(gen): {species: [[n, list(evs), round(w, 2), sorted(moves), sorted(items)]
                                 for (n, evs), (w, moves, items) in sorted(rows.items())]
                       for species, rows in sorted(by_species.items())}
            for gen, by_species in sorted(table.items())}


if __name__ == "__main__":
    data = build(sys.argv[1], "--holdout" in sys.argv[2:])
    with open(ev_spreads.PATH, "w", encoding="utf-8") as fh:
        json.dump(data, fh, separators=(",", ":"), sort_keys=True)
    for gen, species in data.items():
        print(f"gen{gen}: {len(species)} species, {sum(map(len, species.values()))} spreads")
    print(ev_spreads.PATH, os.path.getsize(ev_spreads.PATH), "bytes")
    with open(paste_fill.PATH, "w", encoding="utf-8") as fh:
        json.dump(build_sets(sys.argv[1], "--holdout" in sys.argv[2:]), fh, separators=(",", ":"), sort_keys=True)
    print(paste_fill.PATH, os.path.getsize(paste_fill.PATH), "bytes")
    with open(paste_fill.USAGE_PATH, "w", encoding="utf-8") as fh:
        json.dump(build_usage(sys.argv[1]), fh, separators=(",", ":"), sort_keys=True)
    print(paste_fill.USAGE_PATH, os.path.getsize(paste_fill.USAGE_PATH), "bytes")
