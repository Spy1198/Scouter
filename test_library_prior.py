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


class Importable(unittest.TestCase):
    def test_gaps_come_from_the_library_and_the_report_is_marked_private(self):
        sets = [mon("Melmetal", "Careful", BULKY, moves=("Protect", "Earthquake", "Toxic", "Body Press"))] * 6
        row = {"format": "gen8ou", "gen": 8, "members": [member(items=())], "solution": {}, "paste": "solver paste",
               "library_matches": 0}
        row["solution"] = {family("Melmetal"): solution()}
        out = P.apply({"rows": [row]}, lib(sets))["rows"][0]
        self.assertIn("Melmetal @ Leftovers", out["importable"])
        self.assertIn("- Body Press", out["importable"])
        self.assertIn("Careful Nature", out["importable"])
        self.assertTrue(out["import_note"].startswith("PRIVATE"))


class Prior(unittest.TestCase):
    teams = lib([mon("Melmetal", "Careful", BULKY)] * 10 + [mon("Melmetal", "Jolly", FAST)] * 5
                + [mon("Melmetal", "Adamant", FAST, item="Choice Band"), mon("Melmetal", "Bold", {})]
                ) + lib([mon("Melmetal", "Impish", {"hp": 252, "def": 252})] * 20, "gen9ou")

    def test_counts_compatible_sets_of_this_format_once_per_team(self):
        entries = P.index(self.teams, "gen8ou")[family("Melmetal")]
        counts = P.prior(member(), entries + entries[:1])                # a repeated entry is one team
        self.assertEqual(sorted(counts.values()), [5, 10])               # no Choice Band, no set without EVs, no gen 9

    def test_most_common_spread_labelled_typical(self):
        text = paste(self.teams, solution())
        self.assertIn("EVs: 252 HP / 4 Atk / 252 SpD", text)
        self.assertIn("Careful Nature", text)
        self.assertIn("252 HP: typical (not proven), n=10", text)
        self.assertIn("Careful nature: typical (not proven)", text)
        self.assertIn("n=10 of 15 library team(s)", text)
        self.assertNotIn("alternative", text)                            # 5 of 10 is not close
        close = paste(self.teams[:5] + self.teams[10:15], solution())
        self.assertIn("alternative, typical (not proven):", close)

    def test_evidence_removes_spreads_and_labels_stats(self):
        sol = solution(hp=range(0, 124, 4))                              # 252 HP is ruled out
        text = paste(self.teams, sol)
        self.assertIn("EVs: 252 Atk / 4 SpD / 252 Spe", text)
        self.assertIn("0 HP: constrained (feasible 0-120)", text)
        self.assertIn("252 Atk: typical (not proven), n=5", text)
        self.assertIn("252 HP: proven (locked 240-252)", paste(self.teams, solution(hp=range(240, 256, 4))))
        self.assertEqual(sol["ranges"]["hp"]["hi"], 120)                 # the solver's ranges are not touched

    def test_a_locked_nature_must_match(self):
        self.assertIn("Jolly Nature", paste(self.teams, solution(nature="Jolly")))

    def test_nothing_fits_falls_back_to_the_solver_never_a_template(self):
        text = paste(self.teams, solution(hp=[128], evs={"hp": 128}))
        self.assertIn("no library spread fits the evidence (15 matching library team(s))", text)
        self.assertIn("EVs: 128 HP", text)
        self.assertNotIn("252 Atk", text)
        blank = paste(self.teams, solution(hp=[128]))
        self.assertNotIn("\nEVs:", blank)

    def test_a_spread_with_under_five_teams_is_not_shown(self):
        few = lib([mon("Melmetal", "Careful", BULKY)] * 4 + [mon("Melmetal", "Jolly", FAST)] * 3)
        text = paste(few, solution())
        self.assertIn("under 5 teams for each one that fits (best n=4)", text)
        self.assertNotIn("\nEVs:", text)
        self.assertNotIn("252", text.split("// feasible")[0])
        self.assertIn("EVs: 252 HP", paste(few + lib([mon("Melmetal", "Careful", BULKY)]), solution()))

    def test_boxes_do_not_count(self):
        box = L.Team([mon("Melmetal", "Careful", BULKY)] * 7, "gen8ou", "box")
        self.assertEqual(P.index([box], "gen8ou"), {})

    def test_format_without_teams(self):
        text = paste(self.teams, solution(), fmt="gen7ou")
        self.assertIn("no library data for gen7ou", text)
        self.assertNotIn("\nEVs:", text)

    def test_fallback_to_the_most_used_moves_is_only_a_library_guess(self):
        shown = member(moves=())
        shown["moves"] = collections.Counter({"Protect": 9, "Earthquake": 8, "Double Iron Bash": 7,
                                              "Thunder Punch": 6, "Toxic": 1})
        sol = solution(hp=range(240, 256, 4), nature="Careful")
        row = {"format": "gen8ou", "gen": 8, "members": [shown], "solution": {family("Melmetal"): sol},
               "paste": "solver paste", "library_matches": 0}
        block = P.apply({"rows": [row]}, self.teams)["rows"][0]["paste"].split("\n\n")[-1]
        self.assertIn("EVs: 252 HP / 4 Atk / 252 SpD", block)
        self.assertIn("// spread: library guess, n=10 of 15 library team(s) with its 4 most-used moves (it showed 5)", block)
        self.assertIn("252 HP: library guess, n=10", block)
        self.assertIn("Careful nature: library guess, n=10", block)
        self.assertNotIn("typical", block)
        self.assertNotIn("proven", block)
        entries = P.index(self.teams, "gen8ou")[family("Melmetal")]
        self.assertFalse(P.matching(member(), entries)[1])               # every move found: not a guess
        self.assertEqual(P.choose(P.matching(shown, entries)[0], solution(hp=[128]), 8), [])
        other = P.index(self.teams, "gen9ou")[family("Melmetal")]
        self.assertEqual(sum(P.matching(shown, other)[0].values()), 20)  # each format only sees its own teams

    def test_a_team_without_solved_evs_keeps_its_importable_paste(self):
        row = {"format": "gen3ou", "gen": 3, "members": [], "paste": "// no EVs", "importable": "public team",
               "library_matches": 0}
        self.assertEqual(P.apply({"rows": [row]}, self.teams)["rows"][0]["importable"], "public team")

    def test_one_exact_match_and_unsolved_rows_are_left_alone(self):
        row = {"format": "gen8ou", "gen": 8, "members": [], "paste": "kept", "library_matches": 1, "solution": {}}
        other = dict(row, paste="", library_matches=0)
        self.assertEqual([r["paste"] for r in P.apply({"rows": [row, other]}, self.teams)["rows"]], ["kept", ""])


class TestKnownOpponents(unittest.TestCase):
    NAMES = ("Gengar", "Corviknight", "Garchomp", "Clefable", "Toxapex", "Kingambit")

    def team(self, evs="252 Atk / 4 Def / 252 Spe"):
        text = "\n\n".join(f"{n} @ Leftovers\nAbility: Pressure\nEVs: {evs}\nAdamant Nature\n- Protect\n- Toxic\n- Recover\n- Surf"
                           for n in self.NAMES)
        return L.parse_team_text(text, "gen9ou")

    def match(self, rid="r1"):
        return {"replay_id": rid, "opponent_team": [{"species": n, "moves": ["Protect"]} for n in self.NAMES]}

    def test_one_fitting_library_team_gives_every_opponent_spread(self):
        known = P.known_opponents([self.match()], self.team(), "gen9ou", 9)
        self.assertEqual(len(known), 6)
        spread = known[("r1", "garchomp")]
        self.assertEqual((spread["nature"], spread["evs"]["atk"]), ("Adamant", 252))

    def test_a_re_solved_team_says_so_in_its_evidence_text(self):
        from unittest import mock
        import team_finder
        row = {"format": "gen9ou", "gen": 9, "members": [], "paste": "old", "solution": {"x": 1}, "replay_ids": ["r1"]}
        results = {"confirmed": [self.match()]}
        with mock.patch("ev_solve.solve_team", return_value={}), \
                mock.patch.object(team_finder, "inferred_paste", return_value="// INFERRED\nGengar"):
            out = P.refine({"rows": [row]}, results, lambda rid: None, self.team())["rows"][0]
        self.assertEqual(out["opponents_known"], 1)
        self.assertTrue(out["paste"].startswith("// PRIVATE: re-solved with the exact spreads of opponents your"
                                                " library identified (1 game). Not proof: about 1 in 15 is a variant with other EVs\n// INFERRED"))
        self.assertIn("PRIVATE: re-solved", out["paste_note"])

    def test_the_note_survives_the_library_paste_rebuild(self):
        from unittest import mock
        row = {"format": "gen9ou", "gen": 9, "members": [], "paste": "old", "solution": {"x": 1}, "library_matches": 0,
               "resolve_note": "// PRIVATE: re-solved"}
        with mock.patch.object(P, "team_paste", return_value="// LIBRARY"), \
                mock.patch.object(P, "importable", return_value=("", "")), mock.patch.object(P, "index", return_value={}):
            out = P.apply({"rows": [row]}, [])["rows"][0]
        self.assertEqual(out["paste"], "// PRIVATE: re-solved\n// LIBRARY")

    def test_refine_counts_what_happened(self):
        rows = [{"format": "gen9ou", "gen": 9, "members": [], "paste": "", "solution": None, "replay_ids": []},
                {"format": "gen9ou", "gen": 9, "members": [], "paste": "x", "solution": {"x": 1}, "replay_ids": ["gone"]}]
        out = P.refine({"rows": rows}, {"confirmed": []}, lambda rid: None, self.team())
        self.assertEqual(out["library_resolve"], {"not solved": 1, "no games": 1})

    def test_a_game_that_rules_out_a_library_spread_is_not_used(self):
        from unittest import mock
        log = ("|player|p1|Me|1\n|player|p2|Them|2\n|gen|9\n" +
               "".join(f"|poke|p2|{n}, M|\n" for n in self.NAMES))
        match = dict(self.match(), player="Me")
        # the library says 252 Atk Adamant Garchomp: 394 Atk
        sol = lambda atk: {"garchomp": {"species": "Garchomp", "counts": {}, "allowed": {"atk": atk}}}
        with mock.patch("ev_solve.solve_team", return_value=sol([380, 394])):
            self.assertEqual(len(P.known_opponents([match], self.team(), "gen9ou", 9, None, {"r1": log}.get)), 6)
        with mock.patch("ev_solve.solve_team", return_value=sol([300, 320])):
            self.assertEqual(P.known_opponents([match], self.team(), "gen9ou", 9, None, {"r1": log}.get), {})
        with mock.patch("ev_solve.solve_team", return_value=sol([394])):
            self.assertEqual(P.known_opponents([match], self.team(), "gen9ou", 9, None, {"r1": log}.get, deadline=0.0), {})

    def test_two_fitting_library_teams_or_no_team_give_nothing(self):
        twice = self.team() + self.team("252 SpA / 4 Def / 252 Spe")
        self.assertEqual(P.known_opponents([self.match()], twice, "gen9ou", 9), {})
        self.assertEqual(P.known_opponents([self.match()], [], "gen9ou", 9), {})

    def test_a_known_spread_gives_one_offence_value(self):
        import ev_infer
        import ev_solve
        obs = {"gen": 9, "att": {"species": "Garchomp", "level": 100}}
        value, same, points = ev_solve.known_offence(obs, "atk", {"nature": "Adamant", "evs": {"atk": 252}, "ivs": {}})
        base = ev_infer.species_info(9, "Garchomp")[0][1]
        self.assertEqual((value, same, points), (ev_infer.calc_stat(base, 252, 31, 100, 1.1),) * 2 + ([(value, 1.0)],))
        self.assertIsNone(ev_solve.known_offence(obs, "atk", {"nature": "Adamant", "evs": {}}))
        self.assertIsNone(ev_solve.known_offence(obs, "atk", None))


if __name__ == "__main__":
    unittest.main()
