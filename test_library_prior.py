"""Library priors for the Team Finder paste (made-up teams only)."""
import test_support  # noqa: F401  (stdin guard)
import collections
import unittest

import ev_solve
import library_prior as P
import team_library as L
from team_reveals import family


def mon(species, nature, evs, item="Leftovers", moves=("Protect", "Earthquake", "Double Iron Bash", "Thunder Punch")):
    return {"species": species, "item": item, "ability": "Iron Fist", "tera": "", "nature": nature, "evs": evs,
            "ivs": {}, "moves": list(moves)}


def lib(sets, fmt="gen8ou"):
    return [L.Team([s], fmt, f"t{i}") for i, s in enumerate(sets)]


BULKY = {"hp": 252, "atk": 4, "spd": 252}
FAST = {"atk": 252, "spd": 4, "spe": 252}


def member(items=("Leftovers",), moves=("Protect", "Earthquake")):
    return {"species": "Melmetal", "family": family("Melmetal"), "items": collections.Counter(items),
            "moves": collections.Counter(moves), "abilities": collections.Counter(), "teras": collections.Counter(),
            "formes": {"Melmetal"}, "seen_in": 1}


def solution(hp=None, nature=None, evs=None):
    """A solved Melmetal; hp = the HP EVs still possible (None: no evidence)."""
    ranges = {s: {"lo": 0, "hi": 252, "label": "no evidence"} for s in ev_solve.STATS}
    allowed = {}
    if hp is not None:
        allowed["hp"] = list(hp)
        ranges["hp"] = {"lo": min(hp), "hi": max(hp),
                        "label": "locked" if max(hp) - min(hp) <= ev_solve.LOCKED_WIDTH else "constrained"}
    return {"species": "Melmetal", "ranges": ranges, "allowed": allowed, "nature": nature, "evs": evs or {},
            "counts": {}}


def paste(teams, sol, fmt="gen8ou"):
    row = {"format": fmt, "gen": 8, "members": [member()], "solution": {family("Melmetal"): sol},
           "paste": "solver paste", "library_matches": 0}
    return P.apply({"rows": [row]}, teams)["rows"][0]["paste"]


class Prior(unittest.TestCase):
    teams = lib([mon("Melmetal", "Careful", BULKY), mon("Melmetal", "Careful", BULKY), mon("Melmetal", "Jolly", FAST),
                 mon("Melmetal", "Adamant", FAST, item="Choice Band"), mon("Melmetal", "Bold", {})]
                ) + lib([mon("Melmetal", "Impish", {"hp": 252, "def": 252})], "gen9ou")

    def test_counts_compatible_sets_of_this_format_once_per_team(self):
        entries = P.index(self.teams, "gen8ou")[family("Melmetal")]
        counts = P.prior(member(), entries + entries[:1])                # a repeated entry is one team
        self.assertEqual(sorted(counts.values()), [1, 2])                # no Choice Band, no set without EVs, no gen 9

    def test_most_common_spread_labelled_typical(self):
        text = paste(self.teams, solution())
        self.assertIn("EVs: 252 HP / 4 Atk / 252 SpD", text)
        self.assertIn("Careful Nature", text)
        self.assertIn("252 HP: typical (not proven), 2 library team(s)", text)
        self.assertIn("Careful nature: typical (not proven)", text)
        self.assertNotIn("alternative", text)                            # 1 of 2 teams is not close
        close = paste(self.teams[1:3], solution())
        self.assertIn("alternative, typical (not proven):", close)

    def test_evidence_removes_spreads_and_labels_stats(self):
        sol = solution(hp=range(0, 124, 4))                              # 252 HP is ruled out
        text = paste(self.teams, sol)
        self.assertIn("EVs: 252 Atk / 4 SpD / 252 Spe", text)
        self.assertIn("0 HP: constrained (feasible 0-120)", text)
        self.assertIn("252 Atk: typical (not proven), 1 library team(s)", text)
        self.assertIn("252 HP: proven (locked 240-252)", paste(self.teams, solution(hp=range(240, 256, 4))))
        self.assertEqual(sol["ranges"]["hp"]["hi"], 120)                 # the solver's ranges are not touched

    def test_a_locked_nature_must_match(self):
        self.assertIn("Jolly Nature", paste(self.teams, solution(nature="Jolly")))

    def test_nothing_fits_falls_back_to_the_solver_never_a_template(self):
        text = paste(self.teams, solution(hp=[128], evs={"hp": 128}))
        self.assertIn("no library spread fits the evidence (3 matching library team(s))", text)
        self.assertIn("EVs: 128 HP", text)
        self.assertNotIn("252 Atk", text)
        blank = paste(self.teams, solution(hp=[128]))
        self.assertNotIn("\nEVs:", blank)

    def test_format_without_teams(self):
        text = paste(self.teams, solution(), fmt="gen7ou")
        self.assertIn("no library data for gen7ou", text)
        self.assertNotIn("\nEVs:", text)

    def test_one_exact_match_and_unsolved_rows_are_left_alone(self):
        row = {"format": "gen8ou", "gen": 8, "members": [], "paste": "kept", "library_matches": 1, "solution": {}}
        other = dict(row, paste="", library_matches=0)
        self.assertEqual([r["paste"] for r in P.apply({"rows": [row, other]}, self.teams)["rows"]], ["kept", ""])


if __name__ == "__main__":
    unittest.main()
