"""Tests for pairing-first crawling, the bot-alt cache sweep and revalidation (no network, temp DBs)."""

import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import pairing_first as pf
from crawler import SmogonCrawler
from db import ScoutingDB

FIX = os.path.join(os.path.dirname(__file__), "fixtures")


def post(author="x", text=""):
    return {"author": author, "text_raw": text}


class TestGate(unittest.TestCase):
    def test_pairing_with_forum_alias_matches(self):
        # Sunfire's pairing name is the forum alias, not his Showdown name
        gate = pf.PairingGate(["sunfire"], ["djbreloominati"])
        self.assertTrue(gate("1", [post("Admin", "Dj Breloominati♬ vs Bob")]))
        self.assertEqual((gate.matched, gate.skipped), (1, 0))

    def test_without_the_alias_the_same_thread_is_missed(self):
        gate = pf.PairingGate(["sunfire", "sunfirearcanine"], [])
        self.assertFalse(gate("1", [post("Admin", "Dj Breloominati♬ vs Bob")]))

    def test_target_post_or_other_pairings(self):
        gate = pf.PairingGate(["moboher804"], [])
        self.assertTrue(gate("1", [post("moboher804", "gg")]))
        self.assertTrue(gate("2", [post("Admin", "SS OU moboher804 vs CatonHCocut")]))
        self.assertFalse(gate("3", [post("Admin", "Alice vs Bob")]))
        self.assertEqual(gate.summary()["pages_skipped_threads"], 1)

    def test_aliases_unavailable_without_cached_pages(self):
        with tempfile.TemporaryDirectory() as d:
            db = ScoutingDB(os.path.join(d, "t.db"))
            self.assertEqual(pf.load_aliases(db, "Sunfire", ["sunfire"]), ({}, False))
        self.assertEqual(pf.load_aliases(object(), "Sunfire", []), ({}, False))  # failure -> unavailable


class TestCrawlerGate(unittest.TestCase):
    def _crawl(self, gate):
        with open(os.path.join(FIX, "thread_page.html"), encoding="utf-8") as f:
            html = f.read()
        with tempfile.TemporaryDirectory() as d:
            db = ScoutingDB(os.path.join(d, "t.db"))
            crawler = SmogonCrawler(db=db, delay=0.0)
            if gate is not None:
                crawler.thread_page_gate = gate
            urls = []

            def fake(url, *a, **k):
                urls.append(url)
                return html, False

            with patch.object(crawler, "fetch_url", side_effect=fake):
                crawler.crawl_thread("https://www.smogon.com/forums/threads/t.101/", "T", "101", last_post_date=5)
            return urls, db.get_thread("101")

    def test_no_gate_fetches_more_pages(self):
        urls, _ = self._crawl(None)
        self.assertGreater(len(urls), 1)

    def test_gate_false_keeps_page_one_and_does_not_mark_thread_checked(self):
        urls, thread = self._crawl(lambda tid, posts: False)
        self.assertEqual(len(urls), 1)
        self.assertFalse(thread)  # re-crawled when another run needs the rest

    def test_gate_true_fetches_more_pages(self):
        urls, thread = self._crawl(lambda tid, posts: True)
        self.assertGreater(len(urls), 1)
        self.assertTrue(thread)


class TestCacheSweep(unittest.TestCase):
    def test_finds_cached_same_format_games_of_listed_ids(self):
        with tempfile.TemporaryDirectory() as d:
            db = ScoutingDB(os.path.join(d, "t.db"))
            db.save_replay("smogtours-gen8ou-851289", "gen8ou", 2000, ["moboher804", "Sunfire arcanine"], "x", {})
            db.save_replay("gen8ou-1", "gen8ou", 10, ["Sunfire arcanine", "Bob"], "x", {})  # before since
            db.save_replay("gen9ou-2", "gen9ou", 2000, ["Sunfire arcanine", "Bob"], "x", {})  # other format
            db.save_replay("gen8ou-3", "gen8ou", 2000, ["Eve", "Bob"], "x", {})  # not the player
            got = db.find_cached_replays_for_players({"sunfirearcanine"}, "gen8ou", 1000)
            self.assertEqual([g["id"] for g in got], ["smogtours-gen8ou-851289"])
            self.assertEqual(db.find_cached_replays_for_players(set(), "gen8ou"), [])


class TestBotAltRevalidationAndSweep(unittest.TestCase):
    def _run(self, db):
        from pipeline import run_pipeline

        return run_pipeline(player="Embery", format_tier="gen9ou", db=db, bot_alts=True,
                            search_fetcher=lambda **kw: [], log_fetcher=lambda *a, **k: {},
                            alt_discoverer=lambda **kw: [])

    def test_weak_applied_pairing_alt_is_demoted_and_cache_sweep_adds_game(self):
        from test_bot_alts_pipeline import seed_db
        from test_pipeline import _make_mock_replay_log

        with tempfile.TemporaryDirectory() as tmp:
            db = ScoutingDB(os.path.join(tmp, "t.db"))
            seed_db(db)
            # applied under the old rule: nothing of Carol's was posted by the target's identity
            db.upsert_bot_alt("Embery", "Carol", "carol", "pairing", "applied", {"reason": "B_PAIRING+forum_linked"})
            # cached, same format, names the target, linked by no post and returned by no search
            db.save_replay("smogtours-gen9ou-900003", "gen9ou", 1776000003, ["Embery", "Dave"], "Embery",
                           _make_mock_replay_log("Embery", "Dave", winner="Embery"))
            res = self._run(db)
            self.assertEqual(res["revalidated_out"], ["carol"])
            self.assertEqual([r["status"] for r in db.get_bot_alts("Embery") if r["alt_id"] == "carol"], ["candidate"])
            self.assertNotIn("carol", [b["alt_id"] for b in res["bot_alts"]])
            self.assertEqual(res["swept_replays"], 1)
            self.assertIn("smogtours-gen9ou-900003", [m.get("replay_id") for m in res["confirmed"]])

    def test_flag_off_has_no_new_keys(self):
        from pipeline import run_pipeline
        from test_bot_alts_pipeline import seed_db

        with tempfile.TemporaryDirectory() as tmp:
            db = ScoutingDB(os.path.join(tmp, "t.db"))
            seed_db(db)
            res = run_pipeline(player="Embery", format_tier="gen9ou", db=db,
                               search_fetcher=lambda **kw: [], log_fetcher=lambda *a, **k: {})
            for k in ("swept_replays", "revalidated_out", "pairing_first", "bot_alts"):
                self.assertNotIn(k, res)


class TestPipelineFlagsAreOptIn(unittest.TestCase):
    def test_flag_default_off(self):
        import inspect
        import pipeline

        self.assertFalse(inspect.signature(pipeline.run_pipeline).parameters["pairing_first"].default)
        import scout

        with patch("sys.argv", ["scout.py", "--player", "A"]):
            self.assertFalse(scout.parse_args().pairing_first)
        with patch("sys.argv", ["scout.py", "--player", "A", "--pairing-first"]):
            self.assertTrue(scout.parse_args().pairing_first)


# Tests must never open the real scout.db (see test_support.py).
from test_support import isolate_default_db  # noqa: E402

setUpModule, tearDownModule = isolate_default_db()


if __name__ == "__main__":
    unittest.main()
