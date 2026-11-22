"""Ground truth on REAL Showdown-sim battles: players with known spreads play, the omniscient logs go through the
parser and the inference exactly like cached replays, and the true spread must be inside every candidate set.

fixtures/ev_truth_battles.json.gz comes from tools/gen_truth_battles.js (rebuild a bigger set with it and run
`python ev_truth.py <file>` to print the full numbers)."""
import gzip
import json
import os
import unittest

import ev_truth

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "ev_truth_battles.json.gz")


class TestRealSimBattles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with gzip.open(FIXTURE, "rt", encoding="utf-8") as fh:
            cls.fixture = json.load(fh)
        cls.result = ev_truth.evaluate(cls.fixture)
        cls.summary = cls.result["summary"]

    def test_fixture_is_real_and_covers_all_gens(self):
        self.assertEqual({p["gen"] for p in self.fixture["players"]}, {6, 7, 8})
        self.assertGreaterEqual(sum(len(p["battles"]) for p in self.fixture["players"]), 60)
        self.assertTrue(all("|-damage|" in b["log"] for p in self.fixture["players"] for b in p["battles"]))

    def test_enough_species_had_usable_hits(self):
        self.assertGreaterEqual(self.summary["with_data"], 60)

    def test_true_spread_is_always_inside_the_candidates(self):
        bad = [(r["species"], r["gen"]) for r in self.result["rows"] if r["status"] == "ok" and not r["inside_all"]]
        self.assertEqual(bad, [])
        self.assertEqual(self.summary["truth_inside_all_clusters"], self.summary["with_data"])

    def test_one_set_per_species_is_not_split(self):
        self.assertEqual(self.summary["split_into_several_clusters"], 0)

    def test_hp_is_pinned_to_one_ev_value(self):
        self.assertEqual(self.summary["hp_exactly_one_ev_value"], self.summary["with_data"])

    def test_speed_bounds_always_contain_the_true_speed(self):
        s = self.summary
        self.assertGreaterEqual(s["speed_species"], 60)
        self.assertEqual(s["speed_truth_inside"], s["speed_species"])
        self.assertEqual(s["speed_conflicts"], 0)

    def test_unmodelled_hits_are_skipped_not_guessed(self):
        self.assertLess(self.summary["hits_used"], self.summary["hits_total"])

    def test_percent_only_version_of_the_same_logs_yields_no_hits(self):
        import re
        import ev_log
        log = self.fixture["players"][0]["battles"][0]["log"]
        to_pct = lambda m: f"{max(1, round(int(m.group(1)) * 100 / int(m.group(2))))}/100"
        pct = "\n".join(re.sub(r"\b(\d+)/(\d+)\b", to_pct, l) if l.startswith(("|switch|", "|-damage|", "|-heal|")) else l
                        for l in log.split("\n"))
        self.assertTrue(ev_log.parse_game(log).observations)
        g = ev_log.parse_game(pct)
        self.assertFalse(g.exact_hp)
        self.assertEqual(g.observations, [])


if __name__ == "__main__":
    unittest.main()
