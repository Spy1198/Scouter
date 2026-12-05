"""Permanent rule: usage-stats threads (usage_threads.USAGE_PHRASES) are never read (no fetch, no cache read, no classification);
--include-usage-threads is a debugging opt-in; nothing is deleted from the database. No network, temp DBs only."""

import test_support  # noqa: F401  (installs the stdin guard)
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import scout
import scout_cli
from crawler import SmogonCrawler
from db import ScoutingDB
from pipeline import run_pipeline
from scout_runner import build_argv
from test_crawler import make_subforum_page_html
from test_pipeline import _make_mock_replay_log
from test_scout_runner import make_request
from usage_threads import (USAGE_ANYWHERE, USAGE_PHRASES, USAGE_STEMS, USAGE_THREAD_IDS_SQL, register, is_skipped_title,
                           is_usage_title)

URL = "https://replay.pokemonshowdown.com/"
USAGE_TITLE = "OUPL X - Replays and Usage Stats"


USAGE_TITLES = (
    USAGE_TITLE, "usage stats", "SS OU USAGE STATISTICS", "Season 3 Usage Stat Thread", "Usage",
    "SSPL IV - Replays and Useage", "OUFL II - Replays and Usage", "LGBTPL II - Replays & Usage",
    "MWP VII - Replays + Usage", "PUCL I - Replays and Usages", "Season 1 Useage Stats",
    "Smogon Tour 37 Standings & Usage", "FCPL VI - Replays & Statistiques d'Usages", "MPL XII - Replays / Stats",
    "Vintage Doubles League I - Replays and Stats", "Tournament Statistics Archive",
    "PL III - Estad\u00edsticas", "PL III - Estatisticas", "Liga - Replays y Uso", "PL - Nutzung", "PL - Statistiche",
    "\u4e2d\u56fd\u8054\u8d5b - \u4f7f\u7528\u7387",
)
NORMAL_TITLES = (
    "OUPL X - Week 1", "SS World Cup I - Pools", "SS World Cup I - Quarter Finals (Tiebreaker at #34)",
    "SSPL IV - Week 7", "SCL VI - Replays", "SPL XVII - Player Signups [USE THE FORM]",
    "Limit Break Series II: Round 8 - SV Do Not Use", "Cycle 2 [follow the rule stated in the OP]",
    "RBY UU Cup - Finals [Won by Wujalu vo 32 Lebeda]", "Sausage Cup - Round 1", "", None,
)


class TestTitle(unittest.TestCase):
    def test_usage_titles_are_skipped(self):
        for t in USAGE_TITLES:
            self.assertTrue(is_usage_title(t), t)

    def test_normal_titles_are_read(self):
        for t in NORMAL_TITLES:
            self.assertFalse(is_usage_title(t), t)

    def test_every_phrase_passes_the_sql_prefilter(self):
        for p in USAGE_PHRASES + USAGE_ANYWHERE:
            self.assertTrue(any(stem in p for stem in USAGE_STEMS), p)

    def test_sql_and_regex_agree(self):
        titles = [t for t in USAGE_TITLES + NORMAL_TITLES if t is not None]
        con = sqlite3.connect(":memory:")
        register(con)
        self.addCleanup(con.close)
        con.execute("CREATE TABLE threads (thread_id TEXT, title TEXT)")
        con.executemany("INSERT INTO threads VALUES (?, ?)", [(x, x) for x in titles])
        self.assertEqual({r[0] for r in con.execute(USAGE_THREAD_IDS_SQL)}, {x for x in titles if is_skipped_title(x)})


def seeded_db(tmp):
    db = ScoutingDB(os.path.join(tmp, "t.db"))
    db.save_thread("u1", USAGE_TITLE, "https://www.smogon.com/forums/threads/u1/", 1776000000)
    db.save_thread("w1", "OUPL X - Week 1", "https://www.smogon.com/forums/threads/w1/", 1776000000)
    db.save_post("pu", "u1", "SorRel", "2026-11-01", f"gg {URL}gen8ou-1", [URL + "gen8ou-1"], None, None, "SorRel vs Bob")
    db.save_post("pw", "w1", "SorRel", "2026-11-02", f"gg {URL}gen8ou-2", [URL + "gen8ou-2"], None, None, "SorRel vs Bob")
    return db


class TestDbReads(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = seeded_db(self.tmp.name)

    def test_every_post_read_leaves_usage_threads_out(self):
        db = self.db
        self.assertEqual([p["post_id"] for p in db.get_all_posts()], ["pw"])
        self.assertEqual(db.get_posts_for_thread("u1"), [])
        self.assertEqual([p["post_id"] for p in db.get_posts_for_thread("w1")], ["pw"])
        self.assertEqual([p["post_id"] for p in db.find_posts_for_player(["sorrel"])], ["pw"])
        self.assertEqual([p["post_id"] for p in db.get_posts_with_replay_links()], ["pw"])
        self.assertIsNone(db.get_post("pu"))
        self.assertEqual(db.usage_thread_ids(), {"u1"})

    def test_opt_in_reads_them_again_and_nothing_was_deleted(self):
        self.db.include_usage_threads = True
        self.assertEqual({p["post_id"] for p in self.db.get_all_posts()}, {"pu", "pw"})
        self.assertEqual(self.db.get_post("pu")["thread_id"], "u1")
        self.db.include_usage_threads = False
        with sqlite3.connect(self.db.db_path) as c:
            self.assertEqual(c.execute("select count(*) from posts").fetchone()[0], 2)
            self.assertEqual(c.execute("select count(*) from threads").fetchone()[0], 2)


LISTING = make_subforum_page_html([("501", USAGE_TITLE, 2000), ("502", "OUPL X - Week 1", 2000)])
THREAD = ("<html><body><div class='message-inner'><div class='message-cell message-cell--user'>"
          "<a class='username'>P</a></div><time data-timestamp='2000'>D</time>"
          "<div class='bbWrapper'>text</div></div></body></html>")


class TestCrawlerSkipsBeforeAnyRead(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = ScoutingDB(os.path.join(self.tmp.name, "t.db"))
        # the usage thread's page is already cached: a skip must not even look at it
        self.usage_url = "https://www.smogon.com/forums/threads/501/"
        self.db.save_cached_page(self.usage_url, THREAD, 200)

    def crawl(self, include=False):
        fetched, cache_reads = [], []
        real_get_cached = self.db.get_cached_page
        self.db.get_cached_page = lambda url: (cache_reads.append(url), real_get_cached(url))[1]
        self.db.include_usage_threads = include

        def fake_get(url, *a, **k):
            fetched.append(url)
            r = MagicMock()
            r.status_code = 200
            r.raise_for_status = MagicMock()
            r.text = LISTING if "tournament.475" in url else THREAD
            return r

        with patch("crawler.time.sleep"), patch("crawler.requests.Session.get", side_effect=fake_get):
            crawler = SmogonCrawler(db=self.db, delay=0.0)
            crawler.robots_checker.loaded = True
            stats = crawler.crawl_subforum("/forums/forums/tournament.475/", no_format_filter=True)
        return stats, fetched, cache_reads

    def test_no_fetch_and_no_cache_read_for_a_usage_thread(self):
        stats, fetched, cache_reads = self.crawl()
        self.assertNotIn(self.usage_url, fetched)
        self.assertFalse([u for u in cache_reads if "/501" in u], cache_reads)  # not even a cache lookup
        self.assertIn("https://www.smogon.com/forums/threads/502/", fetched)
        self.assertEqual((stats["threads_found"], stats["threads_skipped_usage"], stats["threads_crawled"]), (2, 1, 1))
        self.assertEqual(stats["usage_thread_ids"], ["501"])
        self.assertEqual(self.db.get_posts_for_thread("501"), [])

    def test_opt_in_crawls_it(self):
        stats, _, cache_reads = self.crawl(include=True)
        self.assertEqual((stats["threads_skipped_usage"], stats["threads_crawled"]), (0, 2))
        self.assertTrue([u for u in cache_reads if "/501" in u])

    def test_crawl_thread_directly_skips_by_title_or_stored_title(self):
        self.db.save_thread("777", "Whatever Usage Stats", "https://x/777/", 1)
        with patch("crawler.requests.Session.get") as get:
            crawler = SmogonCrawler(db=self.db, delay=0.0)
            self.assertEqual(crawler.crawl_thread("https://x/777/", thread_title="", thread_id="777"), [])
            self.assertEqual(crawler.crawl_thread("https://x/1/", thread_title="Usage Stats", thread_id="1"), [])
            get.assert_not_called()


class TestPipeline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = seeded_db(self.tmp.name)
        for i, rid in ((1, "gen8ou-1"), (2, "gen8ou-2")):
            self.db.save_replay(rid, "gen8ou", 1776000000 + i, ["SorRel", "Bob"], "SorRel",
                                _make_mock_replay_log("SorRel", "Bob", winner="SorRel"))

    def run_p(self, **kw):
        return run_pipeline(player="SorRel", format_tier="gen8ou", db=self.db, auto_confirm=True,
                            search_fetcher=lambda **k: [], log_fetcher=lambda *a, **k: {}, **kw)

    def test_replay_linked_only_from_a_usage_thread_is_not_counted(self):
        res = self.run_p()
        self.assertEqual({m["replay_id"] for m in res["confirmed"]}, {"gen8ou-2"})
        self.assertEqual(res["skipped_usage_threads"], 1)
        self.assertNotIn("Usage Stats", " ".join(str(m.get("thread_title")) for m in res["confirmed"]))

    def test_opt_in(self):
        res = self.run_p(include_usage_threads=True)
        self.assertEqual({m["replay_id"] for m in res["confirmed"]}, {"gen8ou-1", "gen8ou-2"})
        self.assertNotIn("skipped_usage_threads", res)
        self.db.include_usage_threads = False


class TestPlumbing(unittest.TestCase):
    def test_argv_and_flags(self):
        self.assertIn("--include-usage-threads",
                      build_argv(make_request(), "/tmp/j.json", "cold", include_usage_threads=True))
        self.assertNotIn("--include-usage-threads", build_argv(make_request(), "/tmp/j.json", "cold"))
        old = sys.argv
        sys.argv = ["scout.py", "--player=X", "--include-usage-threads"]
        try:
            self.assertTrue(scout.parse_args().include_usage_threads)
        finally:
            sys.argv = old
        self.assertTrue(scout_cli.parse_args(["P", "gen8ou", "--include-usage-threads"]).include_usage_threads)
        self.assertFalse(scout_cli.parse_args(["P", "gen8ou"]).include_usage_threads)

    def test_scout_cli_forwards_the_opt_in_and_prints_the_count(self):
        from test_scout_cli import CliCase, FakeRunner, res

        class T(CliCase):
            def runTest(self):
                pass
        t = T()
        t.setUp()
        try:
            r = res([], games=3)
            r.results["skipped_usage_threads"] = 2
            runner = FakeRunner([r])
            _, text = t.run_cli(runner, "--include-usage-threads")
            self.assertTrue(runner.calls[0]["include_usage_threads"])
            self.assertIn("usage-stats threads were READ", text)
            r3 = res([], games=3)
            r3.results["skipped_usage_threads"] = 2
            _, text3 = t.run_cli(FakeRunner([r3]))
            self.assertIn("skipped 2 usage-stats threads", text3)
            runner2 = FakeRunner([res([], games=3)])
            _, text2 = t.run_cli(runner2)
            self.assertNotIn("include_usage_threads", runner2.calls[0])
            self.assertIn("skipped 0 usage-stats threads", text2)
        finally:
            t.tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
