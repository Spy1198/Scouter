"""Guard override: forum pairings may merge a name that was only ever scouted by itself (alt_override)."""
import test_support  # noqa: F401  (stdin guard)
import os
import tempfile
import unittest

import openpyxl

import alt_override
from db import ScoutingDB
from excel_writer import build_workbook
from pipeline import run_pipeline
from test_pipeline import _make_mock_replay_log

ALT = "you ember"
URL = "https://replay.pokemonshowdown.com/"


class Case(unittest.TestCase):
    """The Embery case: pairings say "Me Ember vs X", the replays show "you ember vs X"."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = ScoutingDB(os.path.join(self.tmp.name, "t.db"))
        self.db.upsert_bot_alt("Embery", "Me Ember", "meember", "title", "candidate", {})   # forum name
        self.db.save_player_alt(ALT, ALT)                                                  # an earlier scout of the name
        self.thread("1", "OST Round 1", "Me Ember vs Bob", ALT, "Bob")
        self.thread("2", "OST Round 2", "Carol vs Me Ember", "Carol", ALT)

    def thread(self, tid, title, pairing, p1, p2):
        rid = f"smogtours-gen9ou-90{tid}"
        self.db.save_replay(rid, "gen9ou", 1776000000 + int(tid), [p1, p2], p1, _make_mock_replay_log(p1, p2, winner=p1))
        self.db.save_thread(tid, title, f"/forums/threads/t.{tid}/", 1776000000)
        for pid, author, text, links in ((f"{tid}a", "Host", pairing, []), (f"{tid}b", "Bob", "gg", [URL + rid])):
            self.db.save_post(post_id=pid, thread_id=tid, author=author, date="2026-04-01", content=text,
                              replay_links=links, round_label="Round 1", text_raw=text)

    def run_it(self, **kw):
        return run_pipeline(player="Embery", format_tier="gen9ou", db=self.db, auto_confirm=True,
                            search_fetcher=lambda **k: self.db.find_cached_replays_for_players(
                                {"".join(c for c in k["player"].lower() if c.isalnum())}, "gen9ou", 0),
                            log_fetcher=lambda *a, **k: {}, **kw)

    def blocked(self):
        res = self.run_it()
        self.assertNotIn("guard_overrides", res)
        self.assertNotIn(ALT, {m["player"] for m in res["confirmed"]})

    def test_merged_labelled_listed_and_not_stored(self):
        for kw in ({}, {"bot_alts": True, "alt_discoverer": lambda **k: []}):
            res = self.run_it(**kw)
            self.assertEqual(res["guard_overrides"], [{"name": ALT, "threads": 2}])
            self.assertEqual(len(res["confirmed"]), 2)
            self.assertTrue(all(m["why_it_counts"].startswith("inferred (guard override): ") for m in res["confirmed"]))
            self.assertNotIn(ALT, self.db.get_player_alts("Embery"))
            self.assertEqual({r["id"]: r["origin"]["rule"] for r in res["alt_report"]}["youember"],
                             "inferred (guard override)")
        wb = openpyxl.load_workbook(build_workbook(res, out_dir=self.tmp.name))
        cells = [str(c.value) for row in wb["Player Resume"].iter_rows() for c in row]
        self.assertTrue(any("you ember [inferred (guard override)]" in c for c in cells))

    def test_a_record_with_its_own_alts_stays_blocked(self):
        self.db.save_player_alt(ALT, "Someone Else")
        self.blocked()

    def test_a_record_with_a_forum_name_stays_blocked(self):
        self.db.upsert_bot_alt(ALT, "Old Forum Name", "oldforumname", "title", "candidate", {})
        self.blocked()

    def test_one_thread_and_one_replay_are_enough(self):
        self.db.save_post(post_id="2a", thread_id="2", author="Host", date="2026-04-01", content="Dan vs Eve",
                          replay_links=[], round_label="Round 1", text_raw="Dan vs Eve")
        res = self.run_it()
        self.assertEqual(res["guard_overrides"], [{"name": ALT, "threads": 1}])

    def test_playing_the_target_blocks(self):
        self.thread("3", "OST Round 3", "Me Ember vs Dan", ALT, "Embery")
        self.blocked()

    def test_the_name_paired_as_its_own_entrant_blocks(self):
        self.thread("3", "OST Round 3", "you ember vs Frank", ALT, "Frank")
        self.blocked()

    def test_an_entrant_of_a_thread_without_its_replays_stays_blocked(self):
        self.db.save_post(post_id="x", thread_id="9", author="Host", date="2026-04-01", content="you ember vs Carl",
                          replay_links=[], round_label="Round 1", text_raw="you ember vs Carl")
        self.blocked()

    def test_another_players_alt_stays_blocked(self):
        self.db.save_player_alt("Third", ALT)
        self.blocked()

    def test_roundup_threads_are_not_evidence(self):
        for tid in ("1", "2"):
            self.db.save_thread(tid, "OST VI - Replays", f"/forums/threads/t.{tid}/", 1776000000)
        self.blocked()

    def test_manual_alt_wins_and_excluded_stays_out(self):
        res = self.run_it(user_alts=[ALT])
        self.assertNotIn("guard_overrides", res)
        self.assertTrue(all(m["why_it_counts"].startswith("manual alt") for m in res["confirmed"]))
        self.assertEqual(self.run_it(exclude_alts=[ALT])["confirmed"], [])
        self.db.upsert_bot_alt("Embery", ALT, "youember", "pairing", "removed", {})
        self.assertEqual(alt_override.guard_overrides(self.db, "Embery", {"youember": alt_override.GUARD_REASON}), {})


if __name__ == "__main__":
    unittest.main()


class FormerName(unittest.TestCase):
    """huzi's case: renamed from "Eelu Wis 8" (title "formerly Eelu Wis 8"), still plays as "eeluwis8", which an
    earlier scout stored as a player of its own."""

    OLD = "eeluwis8"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = ScoutingDB(os.path.join(self.tmp.name, "t.db"))
        self.db.upsert_bot_alt("huzi", "Eelu Wis 8", "eeluwis8", "title", "candidate", {})   # "formerly" title
        self.db.save_player_alt(self.OLD, self.OLD)
        self.db.upsert_bot_alt(self.OLD, "someone", "someone", "strong", "candidate", {})  # unconfirmed only
        self.thread("1", "Ladder Tour Round 3", "Bob vs huzi", self.OLD, "Bob")
        # before the rename: paired and posting under the old name
        self.thread("2", "Open Round 2", "Eelu Wis 8 vs Carol", self.OLD, "Carol", author="Eelu Wis 8")

    def thread(self, tid, title, pairing, p1, p2, author="Bob"):
        rid = f"smogtours-gen9pu-90{tid}"
        self.db.save_replay(rid, "gen9pu", 1776000000 + int(tid), [p1, p2], p1, _make_mock_replay_log(p1, p2, winner=p1))
        self.db.save_thread(tid, title, f"/forums/threads/t.{tid}/", 1776000000)
        for pid, who, text, links in ((f"{tid}a", "Host", pairing, []), (f"{tid}b", author, "gg", [URL + rid])):
            self.db.save_post(post_id=pid, thread_id=tid, author=who, date="2026-04-01", content=text,
                              replay_links=links, round_label="Round 1", text_raw=text)

    def run_it(self):
        return run_pipeline(player="huzi", format_tier="gen9pu", db=self.db, auto_confirm=True,
                            search_fetcher=lambda **k: self.db.find_cached_replays_for_players(
                                {"".join(c for c in k["player"].lower() if c.isalnum())}, "gen9pu", 0),
                            log_fetcher=lambda *a, **k: {})

    def test_the_former_name_is_merged_and_labelled(self):
        res = self.run_it()
        self.assertEqual(res["guard_overrides"], [{"name": self.OLD, "threads": 2,
                                                   "label": "former forum name (formerly Eelu Wis 8)"}])
        self.assertEqual(len(res["confirmed"]), 2)
        self.assertTrue(all(m["why_it_counts"].startswith("former forum name") for m in res["confirmed"]))
        self.assertNotIn(self.OLD, self.db.get_player_alts("huzi"))
        wb = openpyxl.load_workbook(build_workbook(res, out_dir=self.tmp.name))
        cells = [str(c.value) for row in wb["Player Resume"].iter_rows() for c in row]
        self.assertTrue(any("eeluwis8 [former forum name (formerly Eelu Wis 8)]" in c for c in cells))

    def test_without_the_title_it_stays_blocked(self):
        self.db.upsert_bot_alt("huzi", "Eelu Wis 8", "eeluwis8", "title", "removed", {})
        self.assertNotIn("guard_overrides", self.run_it())

    def test_an_applied_alt_of_its_own_blocks(self):
        self.db.upsert_bot_alt(self.OLD, "someone", "someone", "strong", "applied", {})
        self.assertNotIn("guard_overrides", self.run_it())

    def test_playing_the_target_blocks(self):
        self.thread("3", "Open Round 3", "Dan vs huzi", self.OLD, "huzi")
        self.assertNotIn("guard_overrides", self.run_it())
