"""Alts from forum match pairings (alt_teammatch). Made-up players and teams."""
import test_support  # noqa: F401  (stdin guard)
import os
import tempfile
import unittest
from datetime import date

import openpyxl

import alt_teammatch as T
from db import ScoutingDB
from excel_writer import build_workbook
from pipeline import run_pipeline
from result_cache import ResultCache
from scout_runner import build_argv
from validation import validate_request

URL = "https://replay.pokemonshowdown.com/"
TEAM = ["Garchomp", "Ferrothorn", "Heatran", "Clefable", "Toxapex", "Blissey"]
OTHER = ["Pelipper", "Barraskewda", "Zapdos", "Swampert", "Tornadus", "Kartana"]
FOE = ["Dragapult", "Tyranitar", "Excadrill", "Corviknight", "Rotom", "Weavile"]


def log(p1, p2, team1, team2):
    lines = [f"|player|p1|{p1}|1", f"|player|p2|{p2}|2"]
    lines += [f"|poke|p1|{s}, M|" for s in team1] + [f"|poke|p2|{s}, M|" for s in team2]
    lines += ["|start", f"|switch|p1a: A|{team1[0]}|100/100", f"|switch|p2a: B|{team2[0]}|100/100", f"|win|{p1}"]
    return {"id": "x", "players": [p1, p2], "log": "\n".join(lines)}


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = ScoutingDB(os.path.join(self.tmp.name, "t.db"))
        self.n = 0
        self.replay("Embery", "Zed", TEAM)                       # the target's confirmed teams
        self.replay("Embery", "Zed", TEAM[:4] + OTHER[:2])

    def replay(self, p1, p2, team):
        self.n += 1
        rid = f"gen9ou-{1000 + self.n}"
        data = dict(log(p1, p2, team, FOE), id=rid)
        self.db.save_replay(rid, "gen9ou", 1776000000 + self.n, [p1, p2], p1, data)
        return rid

    def thread(self, tid, pairing, p1, p2, team):
        rid = self.replay(p1, p2, team)
        self.db.save_thread(tid, f"OST Round {tid}", f"/forums/threads/t.{tid}/", 1776000000)
        for pid, text, links in ((f"{tid}a", pairing, []), (f"{tid}b", "gg", [URL + rid])):
            self.db.save_post(post_id=pid, thread_id=tid, author="Host", date="2026-04-01", content=text,
                              replay_links=links, round_label="Round 1", text_raw=text)

    def run_it(self, **kw):
        return run_pipeline(player="Embery", format_tier="gen9ou", db=self.db, auto_confirm=True,
                            search_fetcher=lambda **k: self.db.find_cached_replays_for_players(
                                {"".join(c for c in k["player"].lower() if c.isalnum())}, "gen9ou", 0),
                            log_fetcher=lambda *a, **k: {}, **kw)

    def row(self, res, name="Spare Name"):
        return next((r for r in res.get("alt_candidates", []) if r["name"] == name), None)

    def played(self, res):
        return {m["player"] for m in res["confirmed"]}

    def sheet(self, res):
        wb = openpyxl.load_workbook(build_workbook(res, out_dir=self.tmp.name))
        return [str(c.value) for line in wb["Player Resume"].iter_rows() for c in line if c.value is not None]

    def test_one_replay_against_the_paired_opponent_promotes_without_storing(self):
        self.thread("1", "Embery vs Bob", "Spare Name", "Bob", OTHER)    # a completely different team
        self.replay("Spare Name", "Zed", OTHER)                          # its other games count too
        res = self.run_it()
        row = self.row(res)
        self.assertEqual((row["promoted"], row["games"], row["threads"], row["evidence"], row["best"], row["counted"]),
                         (True, 2, 1, 1, 2, "inferred (forum pairing)"))
        why = [m["why_it_counts"] for m in res["confirmed"] if m["player"] == "Spare Name"]
        self.assertEqual(len(why), 2)
        self.assertTrue(all(w.startswith("inferred (forum pairing): ") for w in why))
        self.assertNotIn("Spare Name", self.db.get_player_alts("Embery"))
        cells = self.sheet(res)
        self.assertIn("Promoted alts: inferred (forum pairing)", cells)
        self.assertIn("2/6", cells)                                      # overlap: information only
        self.assertTrue(any("Spare Name [inferred (forum pairing)]" in c for c in cells))
        manual = self.run_it(user_alts=["Spare Name"])
        self.assertIsNone(self.row(manual))
        self.assertTrue(all(m["why_it_counts"].startswith("manual alt") for m in manual["confirmed"]
                            if m["player"] == "Spare Name"))
        self.assertNotIn("Spare Name", self.played(self.run_it(exclude_alts=["Spare Name"], include_probable=True)))

    def test_the_opponent_being_paired_elsewhere_is_no_conflict(self):
        self.thread("1", "Embery vs Bob", "Spare Name", "Bob", TEAM)
        self.thread("2", "Dora vs Bob", "Dora", "Bob", TEAM)             # the name is not in that match
        self.assertTrue(self.row(self.run_it())["promoted"])

    def not_promoted(self, why):
        res = self.run_it()
        row = self.row(res)
        self.assertEqual((row["promoted"], row["why"], row["counted"]), (False, why, ""))
        self.assertNotIn("Spare Name", self.played(res))
        self.assertIn("Probable alts (not counted)", self.sheet(res))

    def test_an_opponent_paired_with_several_entrants_in_a_thread_says_nothing(self):
        # a thread holding several weeks: the same opponent meets the target and two others
        self.thread("1", "Embery vs Bob\nCarl vs Bob\nDora vs Bob", "Spare Name", "Bob", TEAM)
        self.not_promoted("its opponent is paired with several entrants in the thread")

    def test_such_a_name_claimed_by_one_of_those_entrants_elsewhere(self):
        self.thread("1", "Embery vs Bob\nCarl vs Bob\nDora vs Bob", "Spare Name", "Bob", TEAM)
        self.thread("2", "Carl vs Finn", "Spare Name", "Finn", TEAM)
        self.not_promoted("another entrant's pairing claims it too")

    def test_a_name_two_targets_claim_is_promoted_for_neither(self):
        self.thread("1", "Embery vs Bob", "Spare Name", "Bob", TEAM)
        self.thread("2", "Carl vs Finn", "Spare Name", "Finn", TEAM)
        self.not_promoted("another entrant's pairing claims it too")
        other = T.find_candidates(self.db, "Carl", [], ["Carl"], {}, {}, "gen9ou")
        self.assertEqual([(r["name"], r["promoted"]) for r in other], [("Spare Name", False)])

    def test_an_entrant_written_with_look_alike_characters_is_still_an_entrant(self):
        self.thread("1", "Embery vs Bob", "Spare Name", "Bob", TEAM)
        self.db.save_thread("2", "OST Round 2", "/forums/threads/t.2/", 1776000000)
        self.db.save_post(post_id="2a", thread_id="2", author="Host", date="2026-04-01", content="x", replay_links=[],
                          round_label="Round 1", text_raw="$pare-N4me vs Eve")
        self.assertFalse(any(r["promoted"] for r in self.run_it().get("alt_candidates", [])))

    def test_an_opponent_spelled_with_look_alikes_still_meets_its_paired_entrant(self):
        # the forum pairs "Lonelyvoices"; the replay shows "l0nelyv0ices" (zeros)
        self.thread("1", "Embery vs Lonelyvoices", "Spare Name", "l0nelyv0ices", OTHER)
        row = self.row(self.run_it())
        self.assertEqual((row["promoted"], row["evidence"]), (True, 1))

    def test_look_alike_l_and_capital_i_match_the_paired_spelling(self):
        self.thread("1", "Embery vs Gentle Wisp", "Spare Name", "GENTLE WlSP", OTHER)
        self.assertTrue(self.row(self.run_it())["promoted"])

    def test_look_alike_matching_keeps_the_conflict_checks(self):
        # the look-alike opponent is also paired with another entrant: still several, still not promoted
        self.thread("1", "Embery vs Bob\nCarl vs B0b", "Spare Name", "Bob", TEAM)
        self.not_promoted("its opponent is paired with several entrants in the thread")

    def test_a_different_name_is_not_matched_by_look_alike_normalising(self):
        self.thread("1", "Embery vs Bobby", "Spare Name", "Bob", OTHER)
        self.assertIsNone(self.row(self.run_it()))

    def poster_thread(self, tid, author, games, pairing="Embery vs Nerwick", title=None, text="gg"):
        """One post by `author` linking a replay per (winner, loser) game, in a thread that pairs the target."""
        links = []
        for winner, loser in games:
            self.n += 1
            rid = f"gen9ou-{1000 + self.n}"
            data = dict(log(winner, loser, OTHER, FOE), id=rid)
            self.db.save_replay(rid, "gen9ou", 1776000000 + self.n, [winner, loser], winner, data)
            links.append(URL + rid)
        self.db.save_thread(tid, title or f"OST Round {tid}", f"/forums/threads/t.{tid}/", 1776000000)
        body = text.replace("LINKS", " ".join(links))
        for pid, who, text, rlinks in ((f"{tid}a", "Host", pairing, []), (f"{tid}b", author, body, links)):
            self.db.save_post(post_id=pid, thread_id=tid, author=who, date="2026-04-01", content=text,
                              replay_links=rlinks, round_label="Round 1", text_raw=text)

    def test_the_target_posting_a_replay_names_the_winner_when_the_opponent_cannot_be_matched(self):
        self.poster_thread("1", "Embery", [("Spare Name", "ltx nerwick")])
        row = self.row(self.run_it())
        self.assertEqual((row["promoted"], row["label"], row["counted"]), (True, "inferred (poster and result)",
                                                                           "inferred (poster and result)"))
        self.assertEqual((row["threads"], row["evidence"]), (1, 1))
        self.assertNotIn("Spare Name", self.db.get_player_alts("Embery"))
        self.assertIn("Spare Name", self.played(self.run_it()))

    def test_in_a_losers_only_thread_the_poster_is_the_loser(self):
        self.poster_thread("1", "Embery", [("ltx nerwick", "Spare Name")], title="OST Round 7 (Losers Only)")
        self.assertTrue(self.row(self.run_it())["promoted"])
        self.poster_thread("2", "Embery", [("ltx nerwick", "Late Name")], title="OST Round 8 (Loser's Only)")
        self.assertTrue(self.row(self.run_it(), "Late Name")["promoted"])

    def test_the_paired_opponent_posting_the_replay_names_the_loser(self):
        # "Embery vs Nerwick": Nerwick posts "won gg", so the losing side of the replay is the target's
        self.poster_thread("1", "Nerwick", [("ltx nerwick", "Spare Name")])
        row = self.row(self.run_it())
        self.assertEqual((row["promoted"], row["label"]), (True, "inferred (poster and result)"))

    def test_an_opponent_paired_with_someone_else_too_names_nothing(self):
        self.poster_thread("1", "Nerwick", [("ltx nerwick", "Spare Name")], pairing="Embery vs Nerwick\nCarl vs Nerwick")
        self.assertFalse((self.row(self.run_it()) or {}).get("promoted"))

    def test_an_opponent_first_paired_with_someone_the_target_subbed_for_still_counts(self):
        # "Nerwick vs Gesuw", then the target posts "subbing myself > Gesuw"; Nerwick posts the replay it won
        self.poster_thread("1", "Nerwick", [("ltx nerwick", "Spare Name")], pairing="Nerwick vs Gesuw\nEmbery vs Nerwick")
        self.db.save_post(post_id="1c", thread_id="1", author="Embery", date="2026-04-01", content="subbing myself > Gesuw",
                          replay_links=[], round_label="Round 1", text_raw="subbing myself > Gesuw")
        self.assertTrue(self.row(self.run_it())["promoted"])

    def test_a_replay_the_target_only_quotes_is_not_the_targets(self):
        # Embery quotes the opponent's "won gg <link>" post: the winner is not Embery's alt
        self.poster_thread("1", "Embery", [("ltx nerwick", "Spare Name")],
                           text="Nerwick said: won gg LINKS Click to expand... they changed the sauce")
        self.assertIsNone(self.row(self.run_it(), "ltx nerwick"))

    def test_a_post_whose_replays_disagree_on_the_expected_side_promotes_nothing(self):
        self.poster_thread("1", "Embery", [("Spare Name", "ltx nerwick"), ("Other Guy", "Bob")])
        res = self.run_it()
        self.assertIsNone(self.row(res))
        self.assertIsNone(self.row(res, "Other Guy"))

    def test_a_post_by_someone_else_promotes_nothing(self):
        self.poster_thread("1", "Nerwick", [("Spare Name", "ltx nerwick")])
        self.assertIsNone(self.row(self.run_it()))

    def test_a_poster_name_that_is_an_entrant_of_its_own_stays_blocked(self):
        self.poster_thread("1", "Embery", [("Spare Name", "ltx nerwick")])
        self.thread("2", "Spare Name vs Zoe", "Zoe", "Carl", TEAM)
        res = self.run_it()
        self.assertEqual((self.row(res)["promoted"], self.row(res)["why"]), (False, "paired as its own entrant"))
        self.assertNotIn("Spare Name", self.played(res))

    def test_a_poster_name_that_plays_the_target_stays_blocked(self):
        self.poster_thread("1", "Embery", [("Spare Name", "Embery")])
        self.assertFalse(self.row(self.run_it())["promoted"])

    def test_a_scheduling_line_is_not_another_entrant(self):
        self.thread("1", "Embery vs Bob\nSaturday 5pm -4 vs Bob", "Spare Name", "Bob", TEAM)
        self.assertTrue(self.row(self.run_it())["promoted"])

    def test_another_players_alt_is_never_counted(self):
        self.thread("1", "Embery vs Bob", "Spare Name", "Bob", TEAM)
        self.db.save_player_alt("Third", "Spare Name")
        res = self.run_it(include_probable=True)
        self.assertEqual((self.row(res)["promoted"], self.row(res)["never"], self.row(res)["counted"]), (False, True, ""))
        self.assertIn("another player", self.row(res)["why"])
        self.assertNotIn("Spare Name", self.played(res))
        self.assertIn("Probable alts (not counted)", self.sheet(res))

    def test_a_real_entrant_of_another_thread_is_not_promoted(self):
        self.thread("1", "Embery vs Bob", "Spare Name", "Bob", TEAM)
        self.db.save_post(post_id="x", thread_id="9", author="Host", date="2026-04-01", content="Spare Name vs Carl",
                          replay_links=[], round_label="Round 1", text_raw="Spare Name vs Carl")
        res = self.run_it()
        self.assertEqual((self.row(res)["promoted"], self.row(res)["why"]), (False, "paired as its own entrant"))
        self.assertNotIn("Spare Name", self.played(res))
        self.assertIn("Probable alts (not counted)", self.sheet(res))
        # the pairing numbers are the real ones, not zeros: one thread, one replay, both target teams
        self.assertEqual((self.row(res)["threads"], self.row(res)["evidence"], self.row(res)["best"],
                          self.row(res)["teams4"]), (1, 1, 6, 2))
        asked = self.run_it(include_probable=True)
        why = [m["why_it_counts"] for m in asked["confirmed"] if m["player"] == "Spare Name"]
        self.assertTrue(why and why[0].startswith("probable alt (unconfirmed): "))
        self.assertNotIn("Spare Name", self.db.get_player_alts("Embery"))

    def test_a_name_that_plays_the_target_is_never_counted(self):
        self.thread("1", "Embery vs Bob", "Spare Name", "Bob", TEAM)
        self.replay("Spare Name", "Embery", TEAM)
        res = self.run_it(include_probable=True)
        self.assertEqual((self.row(res)["never"], self.row(res)["why"], self.row(res)["counted"]),
                         (True, "plays against the target", ""))
        self.assertEqual((self.row(res)["threads"], self.row(res)["evidence"], self.row(res)["best"]), (1, 1, 6))
        cells = self.sheet(res)
        self.assertNotIn("0/6", cells)
        self.assertNotIn("Spare Name", cells[cells.index("1 more name not listed: it plays against this player."):])
        self.assertNotIn("Probable alts (not counted)", cells)

    def test_numbers_that_cannot_be_computed_show_n_a_not_zero(self):
        self.assertEqual(T.overlap([], [frozenset(TEAM)]), {"best": None, "teams4": None})
        self.assertEqual(T.overlap([frozenset(TEAM)], []), {"best": None, "teams4": None})
        self.assertEqual(T.overlap([frozenset(OTHER)], [frozenset(TEAM)]), {"best": 0, "teams4": 0})
        import excel_writer
        import openpyxl as xl
        ws = xl.Workbook().active
        excel_writer._candidate_blocks(ws, [{"name": "X", "games": 3, "threads": 1, "best": None, "teams4": None,
                                             "evidence": 1, "why": "paired as its own entrant", "promoted": False}], 1)
        self.assertEqual([c.value for c in ws[3]][:7], ["X", 3, "1", "n/a", "n/a", "1", "paired as its own entrant"])

    def test_same_teams_without_pairing_evidence_are_not_a_candidate(self):
        self.thread("1", "Carl vs Bob", "Spare Name", "Bob", TEAM)
        res = self.run_it(include_probable=True)
        self.assertIsNone(self.row(res))
        self.assertNotIn("Spare Name", self.played(res))

    def test_the_request_option_reaches_scout_py_and_the_cache_key(self):
        make = lambda **kw: validate_request("Alice", "gen9ou", "2026-01-01", today=date(2026, 2, 1), **kw)
        self.assertIn("--include-probable", build_argv(make(include_probable=True), "j.json", "cached"))
        self.assertNotIn("--include-probable", build_argv(make(), "j.json", "cached"))
        self.assertNotEqual(ResultCache.key(make()), ResultCache.key(make(include_probable=True)))


if __name__ == "__main__":
    unittest.main()
