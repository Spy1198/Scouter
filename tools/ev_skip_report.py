"""Read-only report: how many real hits from the cache can ev_infer use, and why the rest are skipped.

Usage: .venv/bin/python tools/ev_skip_report.py PLAYER FORMAT [scout.db]
Opens scout.db read-only. Writes nothing.
"""
import collections
import json
import os
import re
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ev_infer as E      # noqa: E402
import ev_log             # noqa: E402


def norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


def main() -> int:
    player, fmt = sys.argv[1], sys.argv[2]
    db = sys.argv[3] if len(sys.argv) > 3 else os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scout.db")
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    want = norm(player)
    games = exact = 0
    parse_skips: collections.Counter = collections.Counter()
    by_species = collections.defaultdict(list)
    for rid, players, log_data in con.execute("select id, players, log_data from replays where format = ?", (fmt,)):
        try:
            names = [norm(n) for n in json.loads(players)]
        except Exception:
            continue
        if want not in names:
            continue
        games += 1
        ld = json.loads(log_data)
        g = ev_log.parse_game(ld["log"] if isinstance(ld, dict) else ld)
        side = None
        for s, n in g.players.items():
            if norm(n) == want:
                side = s
        if side is None:
            continue
        exact += g.exact_hp
        parse_skips.update(g.skips)
        for obs in g.observations:
            if obs["def_side"] == side:
                obs["_game"] = rid
                by_species[ev_log.base_species(obs["dfn"]["species"])].append(obs)
    infer_skips: collections.Counter = collections.Counter()
    used = total = with_data = 0
    for species, observations in by_species.items():
        res = E.infer_bulk(observations)
        total += len(observations)
        used += res.used
        with_data += bool(res.clusters)
        infer_skips.update(res.skipped)
    print(f"{player} {fmt}: {games} games in cache, {exact} with exact HP")
    print(f"hits on the target's Pokemon that survive parsing: {total}; usable by the inference: {used}")
    print(f"species with at least one usable hit: {with_data} of {len(by_species)}")
    print("\nDropped while reading the logs (all hits, both sides):")
    for k, v in parse_skips.most_common():
        print(f"  {v:6d}  {k}")
    print("\nDropped by the inference (hits on the target):")
    for k, v in infer_skips.most_common(40):
        print(f"  {v:6d}  {k}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
