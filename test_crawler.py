"""Unit tests for Stage 3 Smogon Forum Crawler (crawler.py).

All tests use saved HTML fixtures or mocks — never hitting Smogon over the network.
"""

import os
import unittest
from unittest.mock import patch, MagicMock
import requests

from crawler import (
    solve_smogon_pow,
    is_pow_challenge,
    extract_pow_challenge,
    extract_round_label,
    extract_replay_links,
    extract_threads_from_subforum,
    extract_posts_from_thread,
    extract_thread_pagination,
    parse_since_timestamp,
    SmogonRobotsChecker,
    SmogonCrawler,
    RateLimitError,
)
from db import ScoutingDB
from config import USER_AGENT

FIXTURES_DIR = os.path.join(os.path.dirname(__file__), "fixtures")
TEST_DB_PATH = "test_crawler_scout.db"


def load_fixture(filename: str) -> str:
    path = os.path.join(FIXTURES_DIR, filename)
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


class TestPoWGate(unittest.TestCase):
    def test_solve_smogon_pow(self):
        challenge = "f14f8dd39f01565b7f85477713ab292c6abe00305f5558e4351d315f31d5a2ba"
        n = solve_smogon_pow(challenge, prefix_zeros=4)
        self.assertEqual(n, 7100)
        import hashlib
        digest = hashlib.sha256(f"{challenge}{n}".encode("utf-8")).hexdigest()
        self.assertTrue(digest.startswith("0000"))

    def test_detect_pow_challenge(self):
        pow_html = load_fixture("pow_challenge.html")
        self.assertTrue(is_pow_challenge(pow_html))

        subforum_html = load_fixture("subforum_listing.html")
        self.assertFalse(is_pow_challenge(subforum_html))

    def test_extract_pow_challenge(self):
        pow_html = load_fixture("pow_challenge.html")
        c = extract_pow_challenge(pow_html)
        self.assertEqual(c, "f14f8dd39f01565b7f85477713ab292c6abe00305f5558e4351d315f31d5a2ba")


class TestRobotsChecker(unittest.TestCase):
    def test_robots_respect(self):
        robots_txt = load_fixture("robots.txt")
        checker = SmogonRobotsChecker(user_agent=USER_AGENT)
        checker.parse(robots_txt)

        # Allowed forum path
        self.assertTrue(checker.can_fetch("https://www.smogon.com/forums/forums/tournaments.34/"))
        self.assertTrue(checker.can_fetch("https://www.smogon.com/forums/threads/ost-xxii.3780035/"))

        # Disallowed admin path
        self.assertFalse(checker.can_fetch("https://www.smogon.com/forums/admin/"))


class TestHTMLParsing(unittest.TestCase):
    def test_extract_threads_from_subforum(self):
        html = load_fixture("subforum_listing.html")
        threads = extract_threads_from_subforum(html)
        self.assertEqual(len(threads), 3)

        t1 = threads[0]
        self.assertEqual(t1["thread_id"], "3780035")
        self.assertIn("Finals", t1["title"])
        self.assertEqual(t1["last_post_date"], 1776309829)
        self.assertEqual(t1["round_label"], "Finals")
        self.assertIn("3780035", t1["url"])

        t2 = threads[1]
        self.assertEqual(t2["thread_id"], "3776571")
        self.assertEqual(t2["round_label"], "Round 1-A")
        self.assertEqual(t2["last_post_date"], 1776200000)

        t3 = threads[2]
        self.assertEqual(t3["thread_id"], "3758471")
        self.assertEqual(t3["last_post_date"], 1600000000)

    def test_extract_posts_from_thread(self):
        html = load_fixture("thread_page.html")
        posts = extract_posts_from_thread(
            html,
            thread_id="3780035",
            thread_title="Official Smogon Tournament XXII - Finals [Won by SibZihafuJameza]",
        )
        self.assertEqual(len(posts), 3)

        p1 = posts[0]
        self.assertEqual(p1["post_id"], "post-10933356")
        self.assertEqual(p1["author"], "Mallory")
        self.assertEqual(p1["date"], "2026-04-01T23:12:46-0400")
        self.assertIn("Welcome to the final round", p1["content"])
        self.assertEqual(p1["replay_links"], [])
        self.assertEqual(p1["round_label"], "Finals")
        self.assertIn("post-10933356", p1["post_url"])

        p2 = posts[1]
        self.assertEqual(p2["post_id"], "post-10934000")
        self.assertEqual(p2["author"], "SibZihafuJameza")
        self.assertEqual(len(p2["replay_links"]), 2)
        self.assertIn("https://replay.pokemonshowdown.com/smogtours-gen9ou-770723", p2["replay_links"])
        self.assertIn("https://replay.pokemonshowdown.com/gen9ou-99998888", p2["replay_links"])
        self.assertEqual(p2["round_label"], "Finals")
        self.assertIn("post-10934000", p2["post_url"])

        p3 = posts[2]
        self.assertEqual(p3["post_id"], "post-10935000")
        self.assertEqual(p3["author"], "TournamentDirector")
        self.assertEqual(len(p3["replay_links"]), 1)
        self.assertIn("http://smogtours.psim.us/smogtours-gen9ou-774360", p3["replay_links"])
        self.assertEqual(p3["round_label"], "Tiebreaker")

    def test_extract_thread_pagination(self):
        html = load_fixture("thread_page.html")
        pages = extract_thread_pagination(html)
        self.assertEqual(len(pages), 2)
        self.assertTrue(any("page-2" in p for p in pages))

    def test_extract_round_labels(self):
        self.assertEqual(extract_round_label("Round 1-B"), "Round 1-B")
        self.assertEqual(extract_round_label("Official Smogon Tournament - Quarterfinals"), "Quarterfinals")
        self.assertEqual(extract_round_label("SPL XIII - Week 4 (replays)"), "Week 4")
        self.assertEqual(extract_round_label("Random chatter"), None)

    def test_parse_since_timestamp(self):
        ts = parse_since_timestamp("2026-01-01")
        self.assertGreater(ts, 1700000000)
        self.assertEqual(parse_since_timestamp(12345), 12345)
        self.assertEqual(parse_since_timestamp("12345"), 12345)
        self.assertEqual(parse_since_timestamp(None), 0)


class TestCrawlerWorkflows(unittest.TestCase):
    def setUp(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)
        self.db = ScoutingDB(TEST_DB_PATH)

    def tearDown(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)

    @patch("crawler.requests.Session.get")
    def test_dry_run_makes_zero_requests(self, mock_get):
        crawler = SmogonCrawler(db=self.db, dry_run=True, delay=1.0)
        crawler.robots_checker.loaded = True

        stats = crawler.crawl_subforum("/forums/forums/official-smogon-tournament.463/")
        self.assertEqual(crawler.request_count, 0)
        self.assertGreater(crawler.dry_run_request_count, 0)
        mock_get.assert_not_called()

    @patch("crawler.requests.Session.get")
    def test_page_caching_makes_zero_requests_on_hit(self, mock_get):
        url = "https://www.smogon.com/forums/threads/cached.123/"
        self.db.save_cached_page(url, "<html>cached content</html>", status_code=200)

        crawler = SmogonCrawler(db=self.db, delay=1.0)
        crawler.robots_checker.loaded = True

        content, from_net = crawler.fetch_url(url)
        self.assertEqual(content, "<html>cached content</html>")
        self.assertFalse(from_net)
        self.assertEqual(crawler.request_count, 0)
        mock_get.assert_not_called()

    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_rerun_makes_zero_requests_for_unchanged_threads(self, mock_get, mock_sleep):
        subforum_html = load_fixture("subforum_listing.html")
        thread_html = load_fixture("thread_page.html")
        robots_txt = load_fixture("robots.txt")

        # Mock responses
        def mock_fetch(url, *args, **kwargs):
            resp = MagicMock()
            resp.status_code = 200
            resp.raise_for_status = MagicMock()
            if "robots.txt" in url:
                resp.text = robots_txt
            elif "official-smogon-tournament.463" in url:
                resp.text = subforum_html
            elif "page-2" in url:
                resp.text = "<html><body>No extra posts</body></html>"
            else:
                resp.text = thread_html
            return resp

        mock_get.side_effect = mock_fetch

        crawler = SmogonCrawler(db=self.db, delay=1.0)

        # Run 1: Crawl subforum (since 2026)
        since_2026 = 1767225600
        stats1 = crawler.crawl(["/forums/forums/official-smogon-tournament.463/"], since_timestamp=since_2026)
        self.assertEqual(stats1["threads_crawled"], 2)  # 3780035 and 3776571 (3758471 is from 2020)
        initial_requests = crawler.request_count
        self.assertGreater(initial_requests, 0)

        # Verify threads are saved in DB
        t1 = self.db.get_thread("3780035")
        self.assertIsNotNone(t1)
        self.assertEqual(t1["last_post_date"], 1776309829)
        self.assertFalse(self.db.thread_needs_recheck("3780035", 1776309829))

        # Run 2: Rerun on the exact same subforum with unchanged threads
        crawler2 = SmogonCrawler(db=self.db, delay=1.0)
        # Note: subforum listing URL was cached in DB from Run 1!
        # So even the subforum listing doesn't hit the network unless forced.
        # And threads are unchanged, so ZERO thread network requests!
        requests_before_rerun = crawler2.request_count
        stats2 = crawler2.crawl(["/forums/forums/official-smogon-tournament.463/"], since_timestamp=since_2026)

        self.assertEqual(stats2["threads_crawled"], 0)
        self.assertEqual(stats2["threads_skipped_unchanged"], 2)
        # Verify ZERO requests were made for threads during rerun!
        self.assertEqual(crawler2.request_count, requests_before_rerun)

    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_filter_by_since_date(self, mock_get, mock_sleep):
        subforum_html = load_fixture("subforum_listing.html")
        thread_html = load_fixture("thread_page.html")
        robots_txt = load_fixture("robots.txt")

        def mock_fetch(url, *args, **kwargs):
            resp = MagicMock()
            resp.status_code = 200
            resp.raise_for_status = MagicMock()
            if "robots.txt" in url:
                resp.text = robots_txt
            elif "subforum" in url or "official-smogon" in url:
                resp.text = subforum_html
            else:
                resp.text = thread_html
            return resp

        mock_get.side_effect = mock_fetch

        crawler = SmogonCrawler(db=self.db, delay=1.0)
        # Cutoff timestamp between 2020 and 2026
        stats = crawler.crawl_subforum("/forums/forums/official-smogon-tournament.463/", since_timestamp=1700000000)
        # Thread 3758471 has last_post_date = 1600000000, so it must be skipped by since
        self.assertEqual(stats["threads_skipped_since"], 1)
        self.assertEqual(stats["threads_eligible"], 2)

    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_max_requests_limit(self, mock_get, mock_sleep):
        subforum_html = load_fixture("subforum_listing.html")
        thread_html = load_fixture("thread_page.html")

        resp = MagicMock()
        resp.status_code = 200
        resp.text = subforum_html
        resp.raise_for_status = MagicMock()
        mock_get.return_value = resp

        crawler = SmogonCrawler(db=self.db, max_requests=1, delay=1.0)
        crawler.robots_checker.loaded = True

        crawler.crawl_subforum("/forums/forums/official-smogon-tournament.463/")
        self.assertEqual(crawler.request_count, 1)

    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_repeated_rate_limit_stops(self, mock_get, mock_sleep):
        rate_resp = MagicMock()
        rate_resp.status_code = 429
        mock_get.return_value = rate_resp

        crawler = SmogonCrawler(db=self.db, consecutive_limit_stop=3, delay=1.0)
        crawler.robots_checker.loaded = True

        with self.assertRaises(RateLimitError):
            crawler.fetch_url("https://www.smogon.com/forums/threads/test.123/")

    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_solves_pow_gate_and_sets_cookie(self, mock_get, mock_sleep):
        pow_html = load_fixture("pow_challenge.html")
        real_html = load_fixture("thread_page.html")

        pow_resp = MagicMock()
        pow_resp.status_code = 200
        pow_resp.text = pow_html

        real_resp = MagicMock()
        real_resp.status_code = 200
        real_resp.text = real_html
        real_resp.raise_for_status = MagicMock()

        mock_get.side_effect = [pow_resp, real_resp]

        crawler = SmogonCrawler(db=self.db, delay=1.0)
        crawler.robots_checker.loaded = True

        content, from_net = crawler.fetch_url("https://www.smogon.com/forums/threads/test.123/")
        self.assertIn("Official Smogon Tournament XXII", content)
        self.assertTrue(crawler.pow_solved)
        self.assertIn("xf_smogon_gate", crawler.session.cookies)
        self.assertEqual(crawler.session.cookies.get("xf_smogon_gate"), "7100")


if __name__ == "__main__":
    unittest.main()
