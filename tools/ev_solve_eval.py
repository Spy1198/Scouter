"""Scores ev_solve on real Showdown-sim battles with KNOWN spreads (fixtures/ev_truth_battles.json.gz), shown as
public replays show them (HP in percent). Usage: .venv/bin/python tools/ev_solve_eval.py [players] [fixture]
(EVAL_FORMAT=1 marks the battles as genNou, so usage-statistics assumptions about opponents apply;
EVAL_KNOWN=1 gives the solver the opponents' real spreads, as the private library does for teams it has)

The fixture teams have random EVs, so "most likely" is not expected to be close there; "inside the feasible
range" is the claim being tested. fixtures/ev_truth_meta_battles.json.gz uses real sample-team spreads, so there the
"most likely" error is meaningful (rebuild ev_spreads.json with --holdout first, or it has seen those teams).
"""
import collections
import gzip
import json
import os
import statistics
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import ev_solve  # noqa: E402
import ev_truth  # noqa: E402
import team_finder  # noqa: E402
from team_reveals import extract_reveals, family, to_id  # noqa: E402


def score(solutions, truths, tally):
    """truths: {family: {stat: true EV}}. Adds to the tally per stat."""
    for fam, truth in truths.items():
        sol = solutions.get(fam)
        if not sol:
            continue
        for stat, ev in truth.items():
            ev = min(252, ev) // 4 * 4
            r = sol["ranges"][stat]
            t = tally[stat]
            t["total"] += 1
            if r["label"] == "no evidence":
                t["blank"] += 1
                continue
            t[r["label"]] += 1
            inside = r["lo"] <= ev <= r["hi"]
            t["inside"] += inside
            t[r["label"] + " inside"] += inside
            t["width"] += r["hi"] - r["lo"]
            if stat in sol["evs"]:
                t["errors"].append(abs(sol["evs"][stat] - ev))
                t["exact"] += sol["evs"][stat] == ev


class _Tally(collections.Counter):
    def __missing__(self, key):
        if key == "errors":
            self[key] = []
            return self[key]
        return 0


def report(tally, title):
    print(title)
    print("  stat  mons  blank  shown  true EV inside  locked(inside)  mean width  most likely: median / mean EV error")
    total = _Tally()
    for stat in list(ev_solve.STATS) + ["all"]:
        t = total if stat == "all" else tally.get(stat)
        if not t or not t["total"]:
            continue
        if stat != "all":
            for k, v in t.items():
                total[k] = total[k] + v
        shown = t["total"] - t["blank"]
        errors = t["errors"]
        print(f"  {stat:4} {t['total']:5} {t['blank']:6} {shown:6}  {t['inside']:4} ({t['inside'] / max(1, shown):.0%})"
              f"      {t['locked']:3} ({t['locked inside']})      {t['width'] / max(1, shown):6.0f}"
              + (f"      {statistics.median(errors):.0f} / {statistics.mean(errors):.0f}"
                 f"   exact {t['exact'] / len(errors):.0%}" if errors else ""))


def main(players: int, name: str = "ev_truth_battles.json.gz") -> None:
    with gzip.open(os.path.join(HERE, "fixtures", name)) as fh:
        fixture = json.load(fh)
    tally = collections.defaultdict(_Tally)
    start = time.time()
    for player in fixture["players"][:players]:
        gen = player["gen"]
        logs = {str(i): ev_truth.to_percent_log(b["log"]) for i, b in enumerate(player["battles"])}
        matches, teams = [], []
        for rid, battle in enumerate(player["battles"]):
            reveals = extract_reveals(logs[str(rid)])
            wanted = {family(m["species"]) for m in player["team"]}
            side = max(("p1", "p2"), key=lambda s: len({family(m["species"]) for m in reveals[s]} & wanted))
            matches.append({"replay_id": str(rid), "player": reveals["players"][side],
                            **({"formatid": f"gen{gen}ou"} if os.environ.get("EVAL_FORMAT") else {})})
            teams.append(reveals[side])
        members = team_finder.aggregate(teams)
        known = None
        if os.environ.get("EVAL_KNOWN"):        # the opponents' real spreads (they are other fixture teams)
            by_team = {(p["gen"], frozenset(m["species"] for m in p["team"])): p["team"] for p in fixture["players"]}
            known = {}
            for rid, battle in enumerate(player["battles"]):
                for m in by_team.get((gen, frozenset(battle.get("opp") or ())), []):
                    known[(str(rid), family(m["species"]))] = {"nature": m["nature"], "evs": m["evs"], "ivs": m["ivs"]}
        solutions = ev_solve.solve_team(gen, members, matches, logs.get, known_opponents=known)
        truths = {family(m["species"]): m["evs"] for m in player["team"]}
        score(solutions, truths, tally)
    report(tally, f"sim battles, percent HP: {min(players, len(fixture['players']))} teams, "
                  f"{time.time() - start:.0f}s")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 24, *sys.argv[2:3])
