"""Published spreads (ev_spreads) only choose the "most likely" value; they never move a feasible range."""
import json
import os
import tempfile
import unittest
from unittest import mock

import ev_solve
import ev_spreads
from tools import build_ev_spreads

_ODD = {"hp": 200, "atk": 0, "def": 100, "spa": 0, "spd": 208, "spe": 0}


class PickTests(unittest.TestCase):
    def _solver(self, known=None):
        return ev_solve.Solver(9, "Skarmory", known=known)

    def test_fitting_published_spread_is_preferred(self):
        self.assertEqual(self._solver([("Careful", _ODD, -1.0)]).pick()[1], _ODD)

    def test_heavier_spread_wins(self):
        other = dict(_ODD, hp=240, spd=168)
        known = [("Careful", _ODD, -2.0), ("Careful", other, -0.5)]
        self.assertEqual(self._solver(known).pick()[1], other)

    def test_spread_the_evidence_rules_out_is_ignored(self):
        plain = self._solver()
        solver = self._solver([("Careful", _ODD, 0.0)])
        for s in (plain, solver):
            s.hp_ok = [ev == 252 for ev in ev_solve.EVS]
            s.seen["hp"] = 1
        self.assertEqual(solver.pick(), plain.pick())

    def test_ranges_and_nature_rule_unchanged(self):
        plain, solver = self._solver(), self._solver([("Careful", _ODD, 0.0)])
        self.assertEqual(solver.ranges(), plain.ranges())
        self.assertIsNone(solver.pick()[0])


class TableTests(unittest.TestCase):
    def test_shipped_table_has_every_supported_generation(self):
        for gen, species in ((6, "Skarmory"), (7, "Toxapex"), (8, "Clefable"), (9, "Great Tusk")):
            self.assertTrue(ev_spreads.lookup(gen, species), (gen, species))
        self.assertEqual(ev_spreads.lookup(9, "Not A Pokemon"), [])

    def test_megas_share_the_base_entry(self):
        self.assertEqual(ev_spreads.species_key("Charizard-Mega-X"), "charizard")

    def test_revealed_moves_and_item_lower_other_sets(self):
        rows = [["Calm", [252, 0, 0, 0, 252, 0], 1.0, ["roost"], ["leftovers"]],
                ["Jolly", [0, 252, 0, 0, 0, 252], 1.0, ["bravebird"], ["choiceband"]]]
        with mock.patch.object(ev_spreads, "_table", return_value={"9": {"skarmory": rows}}):
            calm, jolly = ev_spreads.lookup(9, "Skarmory", ["Roost"], "Leftovers")
        self.assertGreater(calm[2], jolly[2])

    def test_missing_file_means_no_spreads(self):
        with mock.patch.object(ev_spreads, "PATH", os.path.join(tempfile.gettempdir(), "no-such-spreads.json")):
            self.assertEqual(ev_spreads.lookup(9, "Skarmory"), [])


class BuildTests(unittest.TestCase):
    def test_alternatives_split_weight_and_other_styles_are_left_out(self):
        entry = {"moves": ["Roost", ["Whirlwind", "Spikes"]], "item": "Leftovers",
                 "nature": ["Impish", "Careful"], "evs": {"hp": 252, "def": 252, "spe": 4}}
        with tempfile.TemporaryDirectory() as tmp:
            os.mkdir(os.path.join(tmp, "sets"))
            os.mkdir(os.path.join(tmp, "teams"))
            for gen in build_ev_spreads.GENS:
                with open(os.path.join(tmp, "sets", f"gen{gen}.json"), "w") as fh:
                    json.dump({"Skarmory": {"ou": {"Wall": entry}, "lc": {"Cup": entry},
                                            "doublesou": {"Pair": entry}}} if gen == 9 else {}, fh)
            data = build_ev_spreads.build(tmp)
        rows = data["9"]["skarmory"]
        self.assertEqual([(r[0], r[2]) for r in rows], [("Careful", 0.5), ("Impish", 0.5)])
        self.assertEqual(rows[0][3], ["roost", "spikes", "whirlwind"])


class TestNatureGuess(unittest.TestCase):
    def solution(self, known):
        solver = ev_solve.Solver(8, "Toxapex", known=known)
        solver.add_passive({"kind": "item: Black Sludge", "heal": True, "gen": 8, "hp_before": 50, "hp_after": 56,
                            "maxhp": 100, "exact": False}, ("Poison", "Water"))
        solver.pick()
        return solver.guess

    def test_agreement_gives_a_guess_and_disagreement_does_not(self):
        evs = {"hp": 252, "atk": 0, "def": 252, "spa": 0, "spd": 4, "spe": 0}
        self.assertEqual(self.solution([("Bold", evs, 0.0)]), "Bold")
        self.assertIsNone(self.solution([("Bold", evs, 0.0), ("Calm", evs, 0.0)]))
        self.assertIsNone(self.solution([]))


if __name__ == "__main__":
    unittest.main()
