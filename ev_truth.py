"""Ground-truth evaluation of ev_infer on real Showdown-sim battles (see tools/gen_truth_battles.js).

Each fixture player has a fixed team with KNOWN spreads and plays several battles; the omniscient logs go through
ev_log (parser) and ev_infer exactly as cached replays would. The question: is the true spread inside the
candidate set, and how wide is that set?
"""
from __future__ import annotations

import collections
import json
import re
import statistics
from typing import Dict, List

import ev_infer as E
import ev_log


_HP_TOKEN = re.compile(r"\b(\d+)/(\d+)\b")


def to_percent_log(log: str) -> str:
    """The same battle as a spectator replay with HP Percentage Mod shows it: round up, 99% until fully healed.
    (Showdown: Math.ceil(100 * hp / maxhp), and 99 when hp < maxhp.)"""
    def conv(m):
        hp, mx = int(m.group(1)), int(m.group(2))
        pct = -(-100 * hp // mx)
        if pct == 100 and hp < mx:
            pct = 99
        return f"{pct}/100"
    return "\n".join(_HP_TOKEN.sub(conv, l) if l.startswith(("|switch|", "|drag|", "|-damage|", "|-heal|", "|-sethp|")) else l
                     for l in log.split("\n"))


def _q(ev: int) -> int:
    return (min(ev, 252) // 4) * 4


def _med(values):
    return round(statistics.median(values), 3) if values else None


def evaluate(fixture: dict, *, top_n: int = 5, percent_only: bool = False) -> dict:
    """Run the inference for every player/species in the fixture and compare with the truth.
    percent_only=True feeds the same battles as percent-only logs (the loose path)."""
    rows: List[dict] = []
    skips: collections.Counter = collections.Counter()
    parse_skips: collections.Counter = collections.Counter()
    hits_total = hits_used = 0
    speed_rows: List[dict] = []
    speed_skips: collections.Counter = collections.Counter()
    for player in fixture["players"]:
        gen = player["gen"]
        truth = {ev_log.base_species(m["species"]): m for m in player["team"]}
        by_species: Dict[str, List[dict]] = collections.defaultdict(list)
        speed_by_species: Dict[str, List[tuple]] = collections.defaultdict(list)
        for bi, battle in enumerate(player["battles"]):
            g = ev_log.parse_game(to_percent_log(battle["log"]) if percent_only else battle["log"], game_id=str(bi))
            parse_skips.update(g.skips)
            for obs in g.observations:
                if obs["def_side"] == "p1":
                    by_species[ev_log.base_species(obs["dfn"]["species"])].append(obs)
            for ev in g.speed_events:
                speed_by_species[ev_log.base_species(ev["snap"]["p1"]["species"])].append((ev, "p1"))
        for species, items in speed_by_species.items():
            m = truth.get(species)
            if m is None:
                continue
            base_spe = E.species_info(gen, species)[0][5]
            true_spe = E.calc_stat(base_spe, m["evs"].get("spe", 0), 31, 100, E.nature_mult(m["nature"], "spe"))
            sr = E.infer_speed(items)
            for k, v in sr.skipped.items():
                speed_skips[k] += v
            lo_all, hi_all = E._raw_speed_range(gen, species, 100)
            speed_rows.append({"species": species, "gen": gen, "events": len(items), "used": sr.used,
                               "informative": sr.informative, "conflict": sr.conflict,
                               "inside": sr.possible is None or true_spe in sr.possible,
                               "likely_err": (lambda ls: abs(ls[0]["stat"] - true_spe) / true_spe if ls else None)(
                                   E.likely_speed(sr, gen, species, 100, 1)),
                               "width": None if sr.possible is None else (len(sr.possible) / max(1, hi_all - lo_all + 1))})
        for species, observations in by_species.items():
            m = truth.get(species)
            if m is None:
                continue
            res = E.infer_bulk(observations)
            if percent_only:                     # judge the loose set exactly like an exact cluster
                res.clusters = [res.loose] if res.loose is not None else []
                res.used = res.loose_used
            hits_total += len(observations)
            hits_used += res.used
            for k, v in res.skipped.items():
                skips[k] += v
            if not res.clusters:
                rows.append({"species": species, "gen": gen, "status": "no data", "hits": len(observations)})
                continue
            nat = m["nature"]
            evs = m["evs"]
            t = (evs.get("hp", 0), evs.get("def", 0), E.nature_mult(nat, "def"), evs.get("spd", 0), E.nature_mult(nat, "spd"))
            inside = [cl.contains(*t) for cl in res.clusters]
            cl = res.clusters[0]
            ranked = E.likely_spreads(cl, top=top_n)
            hit = [x["hp_ev"] == _q(t[0]) and x["def_ev"] == _q(t[1]) and x["def_mult"] == t[2]
                   and x["spd_ev"] == _q(t[3]) and x["spd_mult"] == t[4] for x in ranked]
            base = E.species_info(gen, species)[0]
            def stat_of(ev, mult, idx):
                return E.calc_stat(base[idx], ev, 31, 100, mult)
            top = ranked[0] if ranked else None
            def_err = spd_err = None
            if top and cl.hits_on("def"):
                tv = stat_of(evs.get("def", 0), t[2], 2)
                def_err = abs(stat_of(top["def_ev"], top["def_mult"], 2) - tv) / tv
            if top and cl.hits_on("spd"):
                tv = stat_of(evs.get("spd", 0), t[4], 4)
                spd_err = abs(stat_of(top["spd_ev"], top["spd_mult"], 4) - tv) / tv
            rows.append({
                "def_stat_error": def_err, "spd_stat_error": spd_err,
                "hp_candidates": None if cl.hp_evs is None else len(cl.hp_evs), "loose_conflict": res.loose_conflict,
                "species": species, "gen": gen, "status": "ok", "hits": len(observations), "used": res.used,
                "clusters": len(res.clusters), "inside_all": all(inside), "inside_any": any(inside),
                "def_frac": None if cl.sets["def"] is None else len(cl.sets["def"]) / 192,
                "spd_frac": None if cl.sets["spd"] is None else len(cl.sets["spd"]) / 192,
                "def_hits": cl.hits_on("def"), "spd_hits": cl.hits_on("spd"),
                "likely_top1": bool(hit and hit[0]), "likely_top5": any(hit),
            })
    ok = [r for r in rows if r["status"] == "ok"]
    summary = {
        "species_total": len(rows), "with_data": len(ok), "no_data": len(rows) - len(ok),
        "truth_inside_all_clusters": sum(r["inside_all"] for r in ok),
        "truth_inside_some_cluster": sum(r["inside_any"] for r in ok),
        "split_into_several_clusters": sum(r["clusters"] > 1 for r in ok),
        "likely_top1": sum(r["likely_top1"] for r in ok), "likely_top5": sum(r["likely_top5"] for r in ok),
        "median_likely_def_stat_error": _med([r["def_stat_error"] for r in ok if r["def_stat_error"] is not None]),
        "median_likely_spd_stat_error": _med([r["spd_stat_error"] for r in ok if r["spd_stat_error"] is not None]),
        "hp_candidates_median": _med([r["hp_candidates"] for r in ok if r["hp_candidates"] is not None]),
        "hp_exactly_one_ev_value": sum(1 for r in ok if r["hp_candidates"] == 1),
        "hits_total": hits_total, "hits_used": hits_used,
        "median_def_fraction": _med([r["def_frac"] for r in ok if r["def_frac"] is not None]),
        "median_spd_fraction": _med([r["spd_frac"] for r in ok if r["spd_frac"] is not None]),
        "skips": skips.most_common(), "parse_skips": parse_skips.most_common(),
    }
    informative = [r for r in speed_rows if r["informative"]]
    summary.update({
        "speed_species": len(speed_rows), "speed_informative": len(informative),
        "speed_truth_inside": sum(r["inside"] for r in speed_rows), "speed_conflicts": sum(r["conflict"] for r in speed_rows),
        "speed_median_width": _med([r["width"] for r in informative if r["width"] is not None]),
        "speed_narrowed_10pct": sum(1 for r in informative if r["width"] is not None and r["width"] <= 0.9),
        "speed_narrowed_50pct": sum(1 for r in informative if r["width"] is not None and r["width"] <= 0.5),
        "speed_likely_median_error": _med([r["likely_err"] for r in informative if r.get("likely_err") is not None]),
        "speed_skips": speed_skips.most_common(),
    })
    return {"rows": rows, "summary": summary, "speed_rows": speed_rows}


if __name__ == "__main__":      # python ev_truth.py fixtures/ev_truth_battles.json
    import sys
    result = evaluate(json.load(open(sys.argv[1])), percent_only="--percent" in sys.argv)
    for k, v in result["summary"].items():
        print(f"{k}: {v}")
    bad = [r for r in result["rows"] if r["status"] == "ok" and not r["inside_all"]]
    print("truth outside:", [(r["species"], r["gen"]) for r in bad])
    print("speed truth outside:", [(r["species"], r["gen"]) for r in result["speed_rows"] if not r["inside"]])
