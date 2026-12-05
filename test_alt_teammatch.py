"""Second alt signal: forum pairing evidence plus team overlap (alt_teammatch). Made-up players and teams."""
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

    def test_pairing_and_same_teams_promote_without_storing(self):
        self.thread("1", "Embery vs Bob", "Spare Name", "Bob", TEAM[:5] + OTHER[:1])
        self.replay("Spare Name", "Zed", OTHER)                  # its other games count too, once promoted
        res = self.run_it()
        row = self.row(res)
        self.assertEqual((row["promoted"], row["games"], row["threads"], row["best"], row["counted"]),
                         (True, 2, 1, 5, "inferred (pairing + team match)"))
        why = [m["why_it_counts"] for m in res["confirmed"] if m["player"] == "Spare Name"]
        self.assertEqual(len(why), 2)
        self.assertTrue(all(w.startswith("inferred (pairing + team match): ") for w in why))
        self.assertNotIn("Spare Name", self.db.get_player_alts("Embery"))
        cells = self.sheet(res)
        self.assertIn("Promoted alts: inferred (pairing + team match)", cells)
        self.assertTrue(any("Spare Name [inferred (pairing + team match)]" in c for c in cells))
        manual = self.run_it(user_alts=["Spare Name"])
        self.assertIsNone(self.row(manual))
        self.assertTrue(all(m["why_it_counts"].startswith("manual alt") for m in manual["confirmed"]
                            if m["player"] == "Spare Name"))
        self.assertNotIn("Spare Name", self.played(self.run_it(exclude_alts=["Spare Name"], include_probable=True)))

    def test_two_target_teams_at_four_are_enough_one_is_not(self):
        self.assertTrue(T.matches_enough(T.overlap([frozenset("abcdxy")], [frozenset("abcdef"), frozenset("abcdgh")])))
        self.assertFalse(T.matches_enough(T.overlap([frozenset("abcdxy")], [frozenset("abcdef")] * 3)))
        self.assertTrue(T.matches_enough(T.overlap([frozenset("abcdex")], [frozenset("abcdef")])))

    def test_a_conflict_blocks_even_with_the_same_team(self):
        self.thread("1", "Embery vs Bob", "Spare Name", "Bob", TEAM)
        self.thread("2", "Embery vs Carl\nDora vs Eve", "Spare Name", "Eve", TEAM)
        res = self.run_it()
        row = self.row(res)
        self.assertEqual((row["promoted"], row["why"]), (False, "its opponent is paired only with other people"))
        self.assertNotIn("Spare Name", self.played(res))

    def test_a_real_entrant_of_another_thread_is_not_promoted(self):
        self.thread("1", "Embery vs Bob", "Spare Name", "Bob", TEAM)
        self.db.save_post(post_id="x", thread_id="9", author="Host", date="2026-04-01", content="Spare Name vs Carl",
                          replay_links=[], round_label="Round 1", text_raw="Spare Name vs Carl")
        res = self.run_it()
        self.assertEqual((self.row(res)["promoted"], self.row(res)["why"]), (False, "paired as its own entrant"))
        self.assertNotIn("Spare Name", self.played(res))

    def test_a_name_that_plays_the_target_is_never_counted(self):
        self.thread("1", "Embery vs Bob", "Spare Name", "Bob", TEAM)
        self.replay("Spare Name", "Embery", TEAM)
        res = self.run_it(include_probable=True)
        self.assertEqual((self.row(res)["never"], self.row(res)["why"], self.row(res)["counted"]),
                         (True, "plays against the target", ""))

    def test_low_overlap_is_listed_and_counted_only_on_request(self):
        self.thread("1", "Embery vs Bob", "Spare Name", "Bob", OTHER)
        res = self.run_it()
        self.assertEqual((self.row(res)["promoted"], self.row(res)["why"], self.row(res)["best"]),
                         (False, "team overlap too low", 2))
        self.assertNotIn("Spare Name", self.played(res))
        self.assertIn("Probable alts (not counted)", self.sheet(res))
        asked = self.run_it(include_probable=True)
        why = [m["why_it_counts"] for m in asked["confirmed"] if m["player"] == "Spare Name"]
        self.assertTrue(why and why[0].startswith("probable alt (unconfirmed): "))
        self.assertNotIn("Spare Name", self.db.get_player_alts("Embery"))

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
