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
    extract_text_raw,
    extract_replay_links,
    extract_threads_from_subforum,
    extract_posts_from_thread,
    extract_thread_pagination,
    extract_subforum_pagination_next,
    parse_since_timestamp,
    matches_format_filter,
    matches_title_contains,
    FORMAT_TITLE_PATTERNS,
    SmogonRobotsChecker,
    SmogonCrawler,
    RateLimitError,
    PowGateError,
    extract_pow_prefix_zeros,
    extract_pow_cookie_name,
)
from db import ScoutingDB
from config import USER_AGENT
from pipeline import run_pipeline

FIXTURES_DIR = os.path.join(os.path.dirname(__file__), "fixtures")
TEST_DB_PATH = "test_crawler_scout.db"


def load_fixture(filename: str) -> str:
    path = os.path.join(FIXTURES_DIR, filename)
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def make_subforum_page_html(threads_data: list[tuple[str, str, int]], next_url: str = None) -> str:
    items_html = ""
    for tid, title, ts in threads_data:
        items_html += f"""
        <div class="structItem structItem--thread js-inlineModContainer js-threadListItem-{tid}">
          <div class="structItem-cell structItem-cell--main">
            <div class="structItem-title">
              <a href="/forums/threads/{tid}/">{title}</a>
            </div>
          </div>
          <div class="structItem-cell structItem-cell--latest">
            <a href="/forums/threads/{tid}/latest">
              <time class="structItem-latestDate u-dt" data-timestamp="{ts}">{ts}</time>
            </a>
          </div>
        </div>
        """
    pagination_html = ""
    if next_url:
        pagination_html = f"""
        <div class="pageNav">
          <a class="pageNav-jump pageNav-jump--next" href="{next_url}">Next</a>
        </div>
        """
    return f'<!DOCTYPE html><html><body><div class="structItemContainer">{items_html}</div>{pagination_html}</body></html>'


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

    def test_extract_subforum_pagination_next(self):
        # 1. XenForo jump button
        html_jump = '<div class="pageNav"><a class="pageNav-jump pageNav-jump--next" href="/forums/475/page-2">Next</a></div>'
        self.assertEqual(
            extract_subforum_pagination_next(html_jump),
            "https://www.smogon.com/forums/475/page-2",
        )

        # 2. PageNav-page current sibling
        html_sibling = (
            '<ul class="pageNav-pages">'
            '<li class="pageNav-page pageNav-page--current"><a href="/forums/475/">1</a></li>'
            '<li class="pageNav-page"><a href="/forums/475/page-2">2</a></li>'
            '</ul>'
        )
        self.assertEqual(
            extract_subforum_pagination_next(html_sibling),
            "https://www.smogon.com/forums/475/page-2",
        )

        # 3. Last page without next link
        html_last = '<div class="pageNav"><a class="pageNav-jump pageNav-jump--prev" href="/forums/475/page-5">Prev</a></div>'
        self.assertIsNone(extract_subforum_pagination_next(html_last))

        # 4. No pagination markup
        self.assertIsNone(extract_subforum_pagination_next("<html><body>No nav</body></html>"))

    def test_extract_subforum_pagination_next_page2_does_not_match_page20(self):
        # Fallback step 3: page-2 should not match page-20
        html_page20_only = '<div class="pageNav"><a href="/forums/475/page-20">20</a></div>'
        self.assertIsNone(
            extract_subforum_pagination_next(
                html_page20_only, current_url="https://www.smogon.com/forums/475/"
            )
        )

        # page-2 matches correctly with optional trailing slash even if page-20 appears first
        html_page20_and_page2 = (
            '<div class="pageNav">'
            '<a href="/forums/475/page-20">Last</a>'
            '<a href="/forums/475/page-2/">Next</a>'
            '</div>'
        )
        self.assertEqual(
            extract_subforum_pagination_next(
                html_page20_and_page2, current_url="https://www.smogon.com/forums/475/"
            ),
            "https://www.smogon.com/forums/475/page-2/",
        )

    def test_extract_round_labels(self):
        self.assertEqual(extract_round_label("Round 1-B"), "Round 1-B")
        self.assertEqual(extract_round_label("Official Smogon Tournament - Quarterfinals"), "Quarterfinals")
        self.assertEqual(extract_round_label("SPL XIII - Week 4 (replays)"), "Week 4")
        self.assertEqual(extract_round_label("NPL 2026 - Woche 3"), "Woche 3")
        self.assertEqual(extract_round_label("Week Two"), None)
        self.assertEqual(extract_round_label("Random chatter"), None)

    def test_extract_round_labels_losers_only(self):
        self.assertEqual(
            extract_round_label("SS OU Summer Seasonal #4: Round 2 (Losers Only) (REPLAYS REQUIRED)"),
            "Round 2 (Losers Only)",
        )
        self.assertEqual(
            extract_round_label("ORAS OU Summer Seasonal #7: Round 11 (Losers Only)"),
            "Round 11 (Losers Only)",
        )
        self.assertEqual(
            extract_round_label("RBY Summer Seasonal #8: Round 9 (losers)"),
            "Round 9 (Losers Only)",
        )
        self.assertEqual(
            extract_round_label("Round 1 (Losers Only)"),
            "Round 1 (Losers Only)",
        )
        self.assertEqual(
            extract_round_label("Round 5"),
            "Round 5",
        )

    def test_extract_text_raw_normalizes_whitespace(self):
        html = "<div><p>PlayerA&nbsp;vs&nbsp;PlayerB</p><br><span>PlayerC vs PlayerD</span></div>"
        raw = extract_text_raw(html)
        self.assertIn("PlayerA vs PlayerB", raw)
        self.assertIn("PlayerC vs PlayerD", raw)
        self.assertNotIn(" ", raw)
        self.assertNotIn(" ", raw)

    def test_parse_since_timestamp(self):
        ts = parse_since_timestamp("2026-01-01")
        self.assertGreater(ts, 1700000000)
        self.assertEqual(parse_since_timestamp(12345), 12345)
        self.assertEqual(parse_since_timestamp("12345"), 12345)
        self.assertEqual(parse_since_timestamp(None), 0)


class TestFormatTitlePatterns(unittest.TestCase):
    def test_matches_format_filter_gen8ou(self):
        self.assertTrue(matches_format_filter("[SS OU] Tournament Round 1", "gen8ou"))
        self.assertTrue(matches_format_filter("SS OU Summer Seasonal - Round 2", "gen8ou"))
        self.assertTrue(matches_format_filter("Sword/Shield OU Championship", "gen8ou"))
        self.assertTrue(matches_format_filter("random ss ou tour", "gen8ou"))
        self.assertTrue(matches_format_filter("SWORD/SHIELD OU PLAYOFFS", "gen8ou"))

        self.assertFalse(matches_format_filter("[SV OU] Tournament Round 1", "gen8ou"))
        self.assertFalse(matches_format_filter("[SM OU] Seasonal", "gen8ou"))
        self.assertFalse(matches_format_filter("ADV OU Tournament", "gen8ou"))
        self.assertFalse(matches_format_filter("VGC 2022 Invitational", "gen8ou"))

    def test_matches_format_filter_case_insensitive_and_whitespace(self):
        self.assertTrue(matches_format_filter("ss ou round 1", "GEN8OU"))
        self.assertTrue(matches_format_filter("Ss Ou Round 1", " gen8ou "))
        self.assertTrue(matches_format_filter("sword/shield ou circuit", "Gen8OU"))

    def test_matches_format_filter_other_mapped_formats(self):
        self.assertTrue(matches_format_filter("[SM OU] Seasonal - Round 1", "gen7ou"))
        self.assertFalse(matches_format_filter("[SS OU] Seasonal - Round 1", "gen7ou"))

        self.assertTrue(matches_format_filter("[SV OU] Seasonal - Round 1", "gen9ou"))
        self.assertFalse(matches_format_filter("[SS OU] Seasonal - Round 1", "gen9ou"))

    def test_matches_format_filter_gen4ou(self):
        self.assertTrue(matches_format_filter("DPP OU Summer Seasonal #8 - Round 6", "gen4ou"))
        self.assertFalse(matches_format_filter("BW OU Summer Seasonal - Round 6", "gen4ou"))

    def test_matches_format_filter_unknown_format_warning(self):
        with self.assertLogs("scout.crawler", level="WARNING") as cm:
            res = matches_format_filter("Any Title", "unknown_tier")
        self.assertTrue(res)
        self.assertTrue(any("no title patterns for unknown_tier, crawling all threads" in msg for msg in cm.output))

    @patch.dict(
        "crawler.FORMAT_TITLE_PATTERNS",
        {k: v for k, v in FORMAT_TITLE_PATTERNS.items() if k != "gen6ou"},
        clear=True,
    )
    def test_matches_format_filter_unmapped_format_does_not_filter(self):
        # Unmapped formats should always return True (no filter)
        self.assertTrue(matches_format_filter("Random Tournament Title", "gen6ou"))
        self.assertTrue(matches_format_filter("[SV OU] Tournament", "gen6ou"))
        self.assertTrue(matches_format_filter("Any Title", "unknown_tier"))

    def test_matches_format_filter_none_or_empty_format_does_not_filter(self):
        self.assertTrue(matches_format_filter("Random Tournament Title", None))
        self.assertTrue(matches_format_filter("Random Tournament Title", ""))

    def test_matches_format_filter_empty_title(self):
        self.assertFalse(matches_format_filter("", "gen8ou"))
        self.assertFalse(matches_format_filter(None, "gen8ou"))
        self.assertTrue(matches_format_filter("", None))


class TestMatchesTitleContains(unittest.TestCase):
    def test_matches_title_contains_none_or_empty(self):
        self.assertTrue(matches_title_contains("OU Stour Tour - Round 2", None))
        self.assertTrue(matches_title_contains(None, None))
        self.assertTrue(matches_title_contains("OU Stour Tour - Round 2", []))
        self.assertTrue(matches_title_contains(None, []))

    def test_matches_title_contains_one_term(self):
        self.assertTrue(matches_title_contains("OU Stour Tour - Round 2", ["stour tour"]))
        self.assertFalse(matches_title_contains("Ubers Last Chance - Round 1", ["stour tour"]))

    def test_matches_title_contains_several_terms(self):
        terms = ["stour tour", "ubers"]
        self.assertTrue(matches_title_contains("OU Stour Tour - Round 2", terms))
        self.assertTrue(matches_title_contains("Ubers Last Chance - Round 1", terms))
        self.assertFalse(matches_title_contains("LC Fall Seasonal X - Round 6", terms))

    def test_matches_title_contains_case_insensitive(self):
        self.assertTrue(matches_title_contains("OU STOUR TOUR - ROUND 2", ["stour tour"]))
        self.assertTrue(matches_title_contains("ou stour tour - round 2", ["STOUR TOUR"]))
        self.assertTrue(matches_title_contains("Ou StOuR tOuR - Round 2", ["sToUr ToUr"]))

    def test_matches_title_contains_no_match(self):
        self.assertFalse(matches_title_contains("Random Tour - Round 1", ["stour tour", "ubers"]))
        self.assertFalse(matches_title_contains("", ["stour tour"]))
        self.assertFalse(matches_title_contains(None, ["stour tour"]))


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
        self.assertIn("forum_gate", crawler.session.cookies)
        self.assertEqual(crawler.session.cookies.get("forum_gate"), "7100")

    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_subforum_pagination_6_pages_stops_at_since_cutoff(self, mock_get, mock_sleep):
        # 6-page listing:
        # Pages 1 and 2 have threads >= since (1500)
        # Page 3 has all threads < since (1500)
        # Pages 4, 5, 6 also have older threads
        pages = {
            "https://www.smogon.com/forums/forums/tournament.475/": make_subforum_page_html(
                [("101", "Tournament R1", 2000)], next_url="/forums/forums/tournament.475/page-2"
            ),
            "https://www.smogon.com/forums/forums/tournament.475/page-2": make_subforum_page_html(
                [("102", "Tournament R2", 1600)], next_url="/forums/forums/tournament.475/page-3"
            ),
            "https://www.smogon.com/forums/forums/tournament.475/page-3": make_subforum_page_html(
                [("103", "Tournament R3", 1400)], next_url="/forums/forums/tournament.475/page-4"
            ),
            "https://www.smogon.com/forums/forums/tournament.475/page-4": make_subforum_page_html(
                [("104", "Tournament R4", 1200)], next_url="/forums/forums/tournament.475/page-5"
            ),
            "https://www.smogon.com/forums/forums/tournament.475/page-5": make_subforum_page_html(
                [("105", "Tournament R5", 1000)], next_url="/forums/forums/tournament.475/page-6"
            ),
            "https://www.smogon.com/forums/forums/tournament.475/page-6": make_subforum_page_html(
                [("106", "Tournament R6", 800)], next_url=None
            ),
        }
        thread_html = load_fixture("thread_page.html")
        requested_urls = []

        def mock_fetch(url, *args, **kwargs):
            requested_urls.append(url)
            resp = MagicMock()
            resp.status_code = 200
            resp.raise_for_status = MagicMock()
            if url in pages:
                resp.text = pages[url]
            else:
                resp.text = thread_html
            return resp

        mock_get.side_effect = mock_fetch

        crawler = SmogonCrawler(db=self.db, delay=0.0)
        crawler.robots_checker.loaded = True

        stats = crawler.crawl_subforum("/forums/forums/tournament.475/", since_timestamp=1500)

        # Pages 1, 2, 3 were requested
        self.assertIn("https://www.smogon.com/forums/forums/tournament.475/", requested_urls)
        self.assertIn("https://www.smogon.com/forums/forums/tournament.475/page-2", requested_urls)
        self.assertIn("https://www.smogon.com/forums/forums/tournament.475/page-3", requested_urls)

        # Pages 4, 5, 6 were NEVER requested because page 3 all threads < since
        self.assertNotIn("https://www.smogon.com/forums/forums/tournament.475/page-4", requested_urls)
        self.assertNotIn("https://www.smogon.com/forums/forums/tournament.475/page-5", requested_urls)
        self.assertNotIn("https://www.smogon.com/forums/forums/tournament.475/page-6", requested_urls)

        self.assertEqual(stats["threads_crawled"], 2)  # Threads 101 and 102
        self.assertEqual(stats["threads_skipped_since"], 1)  # Thread 103 on page 3

    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_subforum_pagination_pinned_threads_with_zero_date_do_not_stop_pagination(
        self, mock_get, mock_sleep
    ):
        pages = {
            "https://www.smogon.com/forums/forums/tournament.475/": make_subforum_page_html(
                [
                    ("pin1", "Ruins of Alph 2026 Tournament Schedule", 0),
                    ("pin2", "Old Gens Tournaments Records and Hall of Fame", 0),
                    ("101", "ORAS OU Last Chance #2: Round 3", 2000),
                ],
                next_url="/forums/forums/tournament.475/page-2",
            ),
            "https://www.smogon.com/forums/forums/tournament.475/page-2": make_subforum_page_html(
                [
                    ("pin3", "Pinned Resource Thread", 0),
                    ("102", "Tournament R2 (Old)", 1000),
                ],
                next_url="/forums/forums/tournament.475/page-3",
            ),
            "https://www.smogon.com/forums/forums/tournament.475/page-3": make_subforum_page_html(
                [("103", "Tournament R3 (Old)", 800)],
                next_url=None,
            ),
        }
        thread_html = load_fixture("thread_page.html")
        requested_urls = []

        def mock_fetch(url, *args, **kwargs):
            requested_urls.append(url)
            resp = MagicMock()
            resp.status_code = 200
            resp.raise_for_status = MagicMock()
            if url in pages:
                resp.text = pages[url]
            else:
                resp.text = thread_html
            return resp

        mock_get.side_effect = mock_fetch

        crawler = SmogonCrawler(db=self.db, delay=0.0)
        crawler.robots_checker.loaded = True

        stats = crawler.crawl_subforum("/forums/forums/tournament.475/", since_timestamp=1500)

        # Page 1 has 2 pinned threads with date 0 and a newer dated thread (2000 >= 1500)
        # It must NOT stop pagination; page 2 must be requested
        self.assertIn("https://www.smogon.com/forums/forums/tournament.475/", requested_urls)
        self.assertIn("https://www.smogon.com/forums/forums/tournament.475/page-2", requested_urls)
        # Page 2 has all dated threads older than since (1000 < 1500); it stops pagination
        self.assertNotIn("https://www.smogon.com/forums/forums/tournament.475/page-3", requested_urls)

        # Pinned threads with date 0 are not skipped by since filter
        self.assertEqual(stats["threads_skipped_since"], 1)  # Thread 102
        self.assertEqual(stats["threads_crawled"], 4)  # pin1, pin2, 101, pin3

    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_subforum_pagination_cached_listing_pages_cost_zero_requests(self, mock_get, mock_sleep):
        p1_url = "https://www.smogon.com/forums/forums/tournament.475/"
        p2_url = "https://www.smogon.com/forums/forums/tournament.475/page-2"

        page1_html = make_subforum_page_html([("201", "Cached R1", 2000)], next_url="/forums/forums/tournament.475/page-2")
        page2_html = make_subforum_page_html([("202", "Cached R2", 1900)], next_url=None)

        # Cache both listing pages in SQLite
        self.db.save_cached_page(p1_url, page1_html)
        self.db.save_cached_page(p2_url, page2_html)

        # Pre-save threads in DB so threads are considered unchanged
        self.db.save_thread("201", "Cached R1", "https://www.smogon.com/forums/threads/201/", 2000)
        self.db.save_thread("202", "Cached R2", "https://www.smogon.com/forums/threads/202/", 1900)

        crawler = SmogonCrawler(db=self.db, delay=0.0)
        crawler.robots_checker.loaded = True

        stats = crawler.crawl_subforum("/forums/forums/tournament.475/")

        # Zero network requests made!
        self.assertEqual(crawler.request_count, 0)
        mock_get.assert_not_called()
        self.assertEqual(stats["threads_found"], 2)
        self.assertEqual(stats["threads_skipped_unchanged"], 2)
        self.assertEqual(stats["threads_crawled"], 0)

    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_subforum_pagination_max_requests_stops_mid_pagination(self, mock_get, mock_sleep):
        pages = {
            "https://www.smogon.com/forums/forums/tournament.475/": make_subforum_page_html(
                [("301", "T1", 2000)], next_url="/forums/forums/tournament.475/page-2"
            ),
            "https://www.smogon.com/forums/forums/tournament.475/page-2": make_subforum_page_html(
                [("302", "T2", 1900)], next_url="/forums/forums/tournament.475/page-3"
            ),
            "https://www.smogon.com/forums/forums/tournament.475/page-3": make_subforum_page_html(
                [("303", "T3", 1800)], next_url="/forums/forums/tournament.475/page-4"
            ),
            "https://www.smogon.com/forums/forums/tournament.475/page-4": make_subforum_page_html(
                [("304", "T4", 1700)], next_url=None
            ),
        }
        # Mark threads as unchanged so each request is a listing page request
        for tid, title, ts in [("301", "T1", 2000), ("302", "T2", 1900), ("303", "T3", 1800), ("304", "T4", 1700)]:
            self.db.save_thread(tid, title, f"https://www.smogon.com/forums/threads/{tid}/", ts)

        requested_urls = []

        def mock_fetch(url, *args, **kwargs):
            requested_urls.append(url)
            resp = MagicMock()
            resp.status_code = 200
            resp.raise_for_status = MagicMock()
            resp.text = pages.get(url, "<html></html>")
            return resp

        mock_get.side_effect = mock_fetch

        # Cap at 2 requests: page 1 (req 1) + page 2 (req 2)
        crawler = SmogonCrawler(db=self.db, max_requests=2, delay=0.0)
        crawler.robots_checker.loaded = True

        stats = crawler.crawl_subforum("/forums/forums/tournament.475/")

        self.assertEqual(crawler.request_count, 2)
        self.assertIn("https://www.smogon.com/forums/forums/tournament.475/", requested_urls)
        self.assertIn("https://www.smogon.com/forums/forums/tournament.475/page-2", requested_urls)
        # Page 3 and 4 were never requested
        self.assertNotIn("https://www.smogon.com/forums/forums/tournament.475/page-3", requested_urls)
        self.assertNotIn("https://www.smogon.com/forums/forums/tournament.475/page-4", requested_urls)

    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_crawl_subforum_skips_non_matching_format_threads_with_zero_requests(self, mock_get, mock_sleep):
        subforum_url = "https://www.smogon.com/forums/forums/tournament.475/"
        page_html = make_subforum_page_html(
            [
                ("401", "[SS OU] Summer Seasonal Round 1", 2000),
                ("402", "[SV OU] Tournament Round 1", 2000),
                ("403", "Sword/Shield OU Playoffs", 2000),
            ],
            next_url=None,
        )
        thread_html = (
            "<html><body><div class='message-inner'>"
            "<div class='message-cell message-cell--user'><a class='username'>Player1</a></div>"
            "<time data-timestamp='2000'>Date</time>"
            "<div class='bbWrapper'>Post text</div>"
            "</div></body></html>"
        )
        requested_urls = []

        def mock_fetch(url, *args, **kwargs):
            requested_urls.append(url)
            resp = MagicMock()
            resp.status_code = 200
            resp.raise_for_status = MagicMock()
            if url == subforum_url:
                resp.text = page_html
            else:
                resp.text = thread_html
            return resp

        mock_get.side_effect = mock_fetch

        crawler = SmogonCrawler(db=self.db, delay=0.0)
        crawler.robots_checker.loaded = True

        stats = crawler.crawl_subforum("/forums/forums/tournament.475/", target_format="gen8ou")

        # Thread 402 ([SV OU]) should have been skipped with ZERO network requests
        self.assertNotIn("https://www.smogon.com/forums/threads/402/", requested_urls)
        # Threads 401 and 403 ([SS OU] and Sword/Shield OU) should be requested
        self.assertIn("https://www.smogon.com/forums/threads/401/", requested_urls)
        self.assertIn("https://www.smogon.com/forums/threads/403/", requested_urls)

        self.assertEqual(stats["threads_found"], 3)
        self.assertEqual(stats["threads_skipped_format"], 1)
        self.assertEqual(stats["threads_crawled"], 2)
        # 1 subforum page + 2 matching thread pages = 3 requests
        self.assertEqual(crawler.request_count, 3)

    @patch.dict(
        "crawler.FORMAT_TITLE_PATTERNS",
        {k: v for k, v in FORMAT_TITLE_PATTERNS.items() if k != "gen6ou"},
        clear=True,
    )
    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_crawl_subforum_unmapped_format_crawls_all_threads(self, mock_get, mock_sleep):
        subforum_url = "https://www.smogon.com/forums/forums/tournament.475/"
        page_html = make_subforum_page_html(
            [
                ("401", "[SS OU] Summer Seasonal Round 1", 2000),
                ("402", "[SV OU] Tournament Round 1", 2000),
            ],
            next_url=None,
        )
        thread_html = load_fixture("thread_page.html")
        requested_urls = []

        def mock_fetch(url, *args, **kwargs):
            requested_urls.append(url)
            resp = MagicMock()
            resp.status_code = 200
            resp.raise_for_status = MagicMock()
            if url == subforum_url:
                resp.text = page_html
            else:
                resp.text = thread_html
            return resp

        mock_get.side_effect = mock_fetch

        crawler = SmogonCrawler(db=self.db, delay=0.0)
        crawler.robots_checker.loaded = True

        # Unmapped format string like "gen6ou"
        stats = crawler.crawl_subforum("/forums/forums/tournament.475/", target_format="gen6ou")

        self.assertEqual(stats["threads_found"], 2)
        self.assertEqual(stats["threads_skipped_format"], 0)
        self.assertEqual(stats["threads_crawled"], 2)
        self.assertIn("https://www.smogon.com/forums/threads/401/", requested_urls)
        self.assertIn("https://www.smogon.com/forums/threads/402/", requested_urls)

    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_crawler_overall_crawl_uses_target_format(self, mock_get, mock_sleep):
        subforum_url = "https://www.smogon.com/forums/forums/tournament.475/"
        page_html = make_subforum_page_html(
            [
                ("401", "[SS OU] Summer Seasonal Round 1", 2000),
                ("402", "[SV OU] Tournament Round 1", 2000),
            ],
            next_url=None,
        )
        thread_html = load_fixture("thread_page.html")
        robots_txt = load_fixture("robots.txt")

        def mock_fetch(url, *args, **kwargs):
            resp = MagicMock()
            resp.status_code = 200
            resp.raise_for_status = MagicMock()
            if "robots.txt" in url:
                resp.text = robots_txt
            elif url == subforum_url:
                resp.text = page_html
            else:
                resp.text = thread_html
            return resp

        mock_get.side_effect = mock_fetch

        crawler = SmogonCrawler(db=self.db, delay=0.0, target_format="gen8ou")
        results = crawler.crawl(["/forums/forums/tournament.475/"])

        self.assertEqual(results["threads_found"], 2)
        self.assertEqual(results["threads_skipped_format"], 1)
        self.assertEqual(results["threads_crawled"], 1)

    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_crawl_subforum_filters_gen4ou_threads(self, mock_get, mock_sleep):
        subforum_url = "https://www.smogon.com/forums/forums/tournament.475/"
        page_html = make_subforum_page_html(
            [
                ("501", "DPP OU Summer Seasonal #8 - Round 6", 2000),
                ("502", "BW OU Summer Seasonal - Round 6", 2000),
            ],
            next_url=None,
        )
        thread_html = load_fixture("thread_page.html")
        requested_urls = []

        def mock_fetch(url, *args, **kwargs):
            requested_urls.append(url)
            resp = MagicMock()
            resp.status_code = 200
            resp.raise_for_status = MagicMock()
            if url == subforum_url:
                resp.text = page_html
            else:
                resp.text = thread_html
            return resp

        mock_get.side_effect = mock_fetch

        crawler = SmogonCrawler(db=self.db, delay=0.0)
        crawler.robots_checker.loaded = True

        stats = crawler.crawl_subforum("/forums/forums/tournament.475/", target_format="gen4ou")

        # "DPP OU Summer Seasonal #8 - Round 6" passing
        self.assertIn("https://www.smogon.com/forums/threads/501/", requested_urls)
        # "BW OU Summer Seasonal - Round 6" rejected for gen4ou
        self.assertNotIn("https://www.smogon.com/forums/threads/502/", requested_urls)
        self.assertEqual(stats["threads_found"], 2)
        self.assertEqual(stats["threads_skipped_format"], 1)
        self.assertEqual(stats["threads_crawled"], 1)

    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_crawl_subforum_unknown_format_logs_warning_and_crawls_all(self, mock_get, mock_sleep):
        subforum_url = "https://www.smogon.com/forums/forums/tournament.475/"
        page_html = make_subforum_page_html(
            [
                ("601", "DPP OU Summer Seasonal #8 - Round 6", 2000),
            ],
            next_url=None,
        )
        thread_html = load_fixture("thread_page.html")

        def mock_fetch(url, *args, **kwargs):
            resp = MagicMock()
            resp.status_code = 200
            resp.raise_for_status = MagicMock()
            if url == subforum_url:
                resp.text = page_html
            else:
                resp.text = thread_html
            return resp

        mock_get.side_effect = mock_fetch

        crawler = SmogonCrawler(db=self.db, delay=0.0)
        crawler.robots_checker.loaded = True

        with self.assertLogs("scout.crawler", level="WARNING") as cm:
            stats = crawler.crawl_subforum("/forums/forums/tournament.475/", target_format="unknown_format")

        self.assertEqual(stats["threads_crawled"], 1)
        self.assertEqual(stats["threads_skipped_format"], 0)
        self.assertTrue(any("no title patterns for unknown_format, crawling all threads" in msg for msg in cm.output))

    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_no_format_filter_crawls_skipped_thread(self, mock_get, mock_sleep):
        subforum_url = "https://www.smogon.com/forums/forums/tournament.475/"
        page_html = make_subforum_page_html(
            [
                ("701", "OU Stour Tour - Round 2", 2000),
            ],
            next_url=None,
        )
        thread_html = load_fixture("thread_page.html")
        requested_urls = []

        def mock_fetch(url, *args, **kwargs):
            requested_urls.append(url)
            resp = MagicMock()
            resp.status_code = 200
            resp.raise_for_status = MagicMock()
            if url == subforum_url:
                resp.text = page_html
            else:
                resp.text = thread_html
            return resp

        mock_get.side_effect = mock_fetch

        # 1. By default: thread titled "OU Stour Tour - Round 2" is skipped
        crawler_default = SmogonCrawler(db=self.db, delay=0.0)
        crawler_default.robots_checker.loaded = True
        stats_default = crawler_default.crawl_subforum(
            "/forums/forums/tournament.475/", target_format="gen9ou"
        )
        self.assertEqual(stats_default["threads_skipped_format"], 1)
        self.assertEqual(stats_default["threads_crawled"], 0)
        self.assertNotIn("https://www.smogon.com/forums/threads/701/", requested_urls)

        # 2. When flag is on (no_format_filter=True): thread is crawled and INFO line is logged
        requested_urls.clear()
        crawler_flag = SmogonCrawler(db=self.db, delay=0.0)
        crawler_flag.robots_checker.loaded = True
        with self.assertLogs("scout.crawler", level="INFO") as cm:
            stats_flag = crawler_flag.crawl_subforum(
                "/forums/forums/tournament.475/", target_format="gen9ou", no_format_filter=True
            )
        self.assertEqual(stats_flag["threads_skipped_format"], 0)
        self.assertEqual(stats_flag["threads_crawled"], 1)
        self.assertIn("https://www.smogon.com/forums/threads/701/", requested_urls)
        self.assertTrue(any("format filter disabled for forum crawl" in msg for msg in cm.output))

    @patch("pipeline.fetch_replay_search", return_value=[])
    def test_pipeline_no_format_filter_reaches_crawl_subforum(self, mock_search):
        crawler = SmogonCrawler(db=self.db, delay=0.0)
        crawler.load_robots_txt = MagicMock(return_value=True)
        with patch.object(
            crawler,
            "crawl_subforum",
            return_value={
                "threads_found": 0,
                "threads_crawled": 0,
                "threads_skipped_unchanged": 0,
                "threads_skipped_format": 0,
                "posts_saved": 0,
            },
        ) as mock_crawl_subforum:
            run_pipeline(
                player="Alice",
                format_tier="gen9ou",
                subforums=["/forums/forums/tournament.475/"],
                crawl_approved=True,
                crawler=crawler,
                no_format_filter=True,
                db=self.db,
            )
            mock_crawl_subforum.assert_called_once()
            _, kwargs = mock_crawl_subforum.call_args
            self.assertTrue(kwargs.get("no_format_filter"))

    def test_crawl_thread_incomplete_page_does_not_save_thread(self):
        thread_html = load_fixture("thread_page.html")
        page2_html = (
            "<html><body>"
            "<article class='message--post' id='post-10936000'>"
            "<div class='message-name'>SibZihafuJameza</div>"
            "<div class='message-body'>Page 2 extra post</div>"
            "</article>"
            "</body></html>"
        )

        # Case 1: page 2 returns None -> posts saved, but thread row is not
        crawler1 = SmogonCrawler(db=self.db, delay=0.0)

        def mock_fetch_p2_none(url, *args, **kwargs):
            if "page-2" in url:
                return None, False
            return thread_html, True

        with patch.object(crawler1, "fetch_url", side_effect=mock_fetch_p2_none):
            with self.assertLogs("scout.crawler", level="WARNING") as cm:
                posts = crawler1.crawl_thread(
                    thread_url="https://www.smogon.com/forums/threads/official-smogon-tournament-xxii-finals-won-by-sibzihafujameza.3780035/",
                    thread_title="Official Smogon Tournament XXII - Finals [Won by SibZihafuJameza]",
                    thread_id="3780035",
                    last_post_date=1776309829,
                )

        self.assertGreater(len(posts), 0)
        saved_posts = self.db.get_posts_for_thread("3780035")
        self.assertEqual(len(saved_posts), 3)
        self.assertIsNone(self.db.get_thread("3780035"))
        self.assertTrue(
            any("incomplete: page(s) 2 not fetched; will be retried" in msg for msg in cm.output)
        )

        # Case 2: every page returns content -> thread row IS saved
        crawler2 = SmogonCrawler(db=self.db, delay=0.0)

        def mock_fetch_all_content(url, *args, **kwargs):
            if "page-2" in url:
                return page2_html, True
            return thread_html, True

        with patch.object(crawler2, "fetch_url", side_effect=mock_fetch_all_content):
            posts2 = crawler2.crawl_thread(
                thread_url="https://www.smogon.com/forums/threads/official-smogon-tournament-xxii-finals-won-by-sibzihafujameza.3780035/",
                thread_title="Official Smogon Tournament XXII - Finals [Won by SibZihafuJameza]",
                thread_id="3780035",
                last_post_date=1776309829,
            )

        self.assertGreater(len(posts2), 0)
        saved_posts2 = self.db.get_posts_for_thread("3780035")
        self.assertEqual(len(saved_posts2), 4)
        self.assertGreater(len(saved_posts2), len(saved_posts))
        saved_thread = self.db.get_thread("3780035")
        self.assertIsNotNone(saved_thread)
        self.assertEqual(saved_thread["last_post_date"], 1776309829)

    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_crawl_subforum_with_title_contains(self, mock_get, mock_sleep):
        subforum_url = "https://www.smogon.com/forums/forums/tournament.475/"
        page_html = make_subforum_page_html(
            [
                ("801", "OU Stour Tour - Round 2", 2000),
                ("802", "Ubers Last Chance - Round 1", 2000),
                ("803", "LC Fall Seasonal X - Round 6", 2000),
            ],
            next_url=None,
        )
        thread_html = load_fixture("thread_page.html")
        requested_urls = []

        def mock_fetch(url, *args, **kwargs):
            requested_urls.append(url)
            resp = MagicMock()
            resp.status_code = 200
            resp.raise_for_status = MagicMock()
            if url == subforum_url:
                resp.text = page_html
            else:
                resp.text = thread_html
            return resp

        mock_get.side_effect = mock_fetch

        crawler = SmogonCrawler(db=self.db, delay=0.0)
        crawler.robots_checker.loaded = True

        stats = crawler.crawl_subforum(
            "/forums/forums/tournament.475/",
            no_format_filter=True,
            title_contains=["stour tour"],
        )

        self.assertIn("https://www.smogon.com/forums/threads/801/", requested_urls)
        self.assertNotIn("https://www.smogon.com/forums/threads/802/", requested_urls)
        self.assertNotIn("https://www.smogon.com/forums/threads/803/", requested_urls)
        self.assertEqual(stats["threads_found"], 3)
        self.assertEqual(stats["threads_crawled"], 1)

    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_crawl_subforum_without_title_contains_requests_all(self, mock_get, mock_sleep):
        subforum_url = "https://www.smogon.com/forums/forums/tournament.475/"
        page_html = make_subforum_page_html(
            [
                ("801", "OU Stour Tour - Round 2", 2000),
                ("802", "Ubers Last Chance - Round 1", 2000),
                ("803", "LC Fall Seasonal X - Round 6", 2000),
            ],
            next_url=None,
        )
        thread_html = load_fixture("thread_page.html")
        requested_urls = []

        def mock_fetch(url, *args, **kwargs):
            requested_urls.append(url)
            resp = MagicMock()
            resp.status_code = 200
            resp.raise_for_status = MagicMock()
            if url == subforum_url:
                resp.text = page_html
            else:
                resp.text = thread_html
            return resp

        mock_get.side_effect = mock_fetch

        crawler = SmogonCrawler(db=self.db, delay=0.0)
        crawler.robots_checker.loaded = True

        stats = crawler.crawl_subforum(
            "/forums/forums/tournament.475/",
            no_format_filter=True,
        )

        self.assertIn("https://www.smogon.com/forums/threads/801/", requested_urls)
        self.assertIn("https://www.smogon.com/forums/threads/802/", requested_urls)
        self.assertIn("https://www.smogon.com/forums/threads/803/", requested_urls)
        self.assertEqual(stats["threads_found"], 3)
        self.assertEqual(stats["threads_crawled"], 3)


class TestListingPageCacheAndThreadRecheck(unittest.TestCase):
    def setUp(self):
        self.test_db_path = "test_recheck_listing.db"
        if os.path.exists(self.test_db_path):
            os.remove(self.test_db_path)
        self.db = ScoutingDB(self.test_db_path)

    def tearDown(self):
        if os.path.exists(self.test_db_path):
            os.remove(self.test_db_path)

    @patch("crawler.LISTING_FRESH_SECONDS", 0)
    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_subforum_page_1_refetched_even_when_cached(self, mock_get, mock_sleep):
        """(1) Page 1 of subforum listing is re-fetched with force_network=True even when cached."""
        p1_url = "https://www.smogon.com/forums/forums/tournament.475/"
        page1_html = make_subforum_page_html([("101", "Tournament R1", 2000)], next_url=None)
        self.db.save_cached_page(p1_url, page1_html)
        self.db.save_thread("101", "Tournament R1", "https://www.smogon.com/forums/threads/101/", 2000)

        resp = MagicMock()
        resp.status_code = 200
        resp.raise_for_status = MagicMock()
        resp.text = page1_html
        mock_get.return_value = resp

        crawler = SmogonCrawler(db=self.db, refresh_listings=True, delay=0.0)
        crawler.robots_checker.loaded = True

        stats = crawler.crawl_subforum("/forums/forums/tournament.475/")

        self.assertEqual(crawler.request_count, 1)
        mock_get.assert_called_once()
        self.assertEqual(mock_get.call_args[0][0], p1_url)

    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_a_listing_fetched_minutes_ago_is_not_asked_for_again(self, mock_get, mock_sleep):
        """A scout right after a warm-up (or the previous run of the same scout) does not repeat the listing."""
        mock_get.side_effect = AssertionError("no request expected")
        self.db.save_cached_page("https://www.smogon.com/forums/forums/x.1/", "<html></html>", 200)
        crawler = SmogonCrawler(db=self.db, delay=0.0, refresh_listings=True)
        crawler.robots_checker.loaded = True
        crawler.crawl_subforum("/forums/forums/x.1/")
        self.assertEqual(crawler.request_count, 0)

    @patch("crawler.LISTING_FRESH_SECONDS", 0)
    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_subforum_page_2_is_not_refetched_when_cached(self, mock_get, mock_sleep):
        """(2) Page 2 of subforum listing uses cache and is NOT re-fetched."""
        p1_url = "https://www.smogon.com/forums/forums/tournament.475/"
        p2_url = "https://www.smogon.com/forums/forums/tournament.475/page-2"
        page1_html = make_subforum_page_html([("101", "Tournament R1", 2000)], next_url="/forums/forums/tournament.475/page-2")
        page2_html = make_subforum_page_html([("102", "Tournament R2", 1900)], next_url=None)

        self.db.save_cached_page(p1_url, page1_html)
        self.db.save_cached_page(p2_url, page2_html)
        self.db.save_thread("101", "Tournament R1", "https://www.smogon.com/forums/threads/101/", 2000)
        self.db.save_thread("102", "Tournament R2", "https://www.smogon.com/forums/threads/102/", 1900)

        resp = MagicMock()
        resp.status_code = 200
        resp.raise_for_status = MagicMock()
        resp.text = page1_html
        mock_get.return_value = resp

        crawler = SmogonCrawler(db=self.db, refresh_listings=True, delay=0.0)
        crawler.robots_checker.loaded = True

        stats = crawler.crawl_subforum("/forums/forums/tournament.475/")

        # Only page 1 hit network; page 2 was served from cache
        self.assertEqual(crawler.request_count, 1)
        mock_get.assert_called_once()
        self.assertEqual(mock_get.call_args[0][0], p1_url)

    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_unchanged_thread_causes_no_thread_request(self, mock_get, mock_sleep):
        """(3) An unchanged thread whose last_post_date is unchanged causes no thread request."""
        p1_url = "https://www.smogon.com/forums/forums/tournament.475/"
        page1_html = make_subforum_page_html([("101", "Tournament R1", 2000)], next_url=None)
        self.db.save_thread("101", "Tournament R1", "https://www.smogon.com/forums/threads/101/", 2000)

        resp = MagicMock()
        resp.status_code = 200
        resp.raise_for_status = MagicMock()
        resp.text = page1_html
        mock_get.return_value = resp

        crawler = SmogonCrawler(db=self.db, refresh_listings=True, delay=0.0)
        crawler.robots_checker.loaded = True

        stats = crawler.crawl_subforum("/forums/forums/tournament.475/")

        self.assertEqual(crawler.request_count, 1)
        self.assertEqual(stats["threads_skipped_unchanged"], 1)
        self.assertEqual(stats["threads_crawled"], 0)
        called_urls = [call[0][0] for call in mock_get.call_args_list]
        self.assertNotIn("https://www.smogon.com/forums/threads/101/", called_urls)

    @patch("crawler.requests.Session.get")
    def test_dry_run_makes_no_network_requests(self, mock_get):
        """(4) Dry run makes zero network requests and counts in estimate."""
        p1_url = "https://www.smogon.com/forums/forums/tournament.475/"
        page1_html = make_subforum_page_html([("101", "Tournament R1", 2000)], next_url=None)
        self.db.save_cached_page(p1_url, page1_html)

        crawler = SmogonCrawler(db=self.db, dry_run=True, refresh_listings=True, delay=0.0)
        crawler.robots_checker.loaded = True

        stats = crawler.crawl_subforum("/forums/forums/tournament.475/")

        self.assertEqual(crawler.request_count, 0)
        self.assertGreater(crawler.dry_run_request_count, 0)
        mock_get.assert_not_called()

    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_thread_recheck_multipage_forces_last_page_only(self, mock_get, mock_sleep):
        """Thread needing recheck keeps page 1 cached and forces network for last page only."""
        thread_url = "https://www.smogon.com/forums/threads/101/"
        p2_url = "https://www.smogon.com/forums/threads/101/page-2"
        p1_html = (
            "<html><body>"
            "<ul class='pageNav-pages'>"
            "<li class='pageNav-page pageNav-page--current'><a href='/forums/threads/101/'>1</a></li>"
            "<li class='pageNav-page'><a href='/forums/threads/101/page-2'>2</a></li>"
            "</ul>"
            "<article class='message message--post' id='post-1'><div class='message-body'>Old post</div></article>"
            "</body></html>"
        )
        p2_html_cached = "<html><body><article class='message message--post' id='post-2'><div class='message-body'>Old p2</div></article></body></html>"
        p2_html_fresh = "<html><body><article class='message message--post' id='post-2'><div class='message-body'>New p2</div></article></body></html>"

        self.db.save_cached_page(thread_url, p1_html)
        self.db.save_cached_page(p2_url, p2_html_cached)
        self.db.save_thread("101", "Tournament R1", thread_url, 1000)

        requested_urls = []
        def mock_fetch(url, *args, **kwargs):
            requested_urls.append(url)
            resp = MagicMock()
            resp.status_code = 200
            resp.raise_for_status = MagicMock()
            resp.text = p2_html_fresh
            return resp

        mock_get.side_effect = mock_fetch

        crawler = SmogonCrawler(db=self.db, refresh_listings=True, delay=0.0)
        crawler.robots_checker.loaded = True

        posts = crawler.crawl_thread(thread_url, "Tournament R1", "101", last_post_date=2000)

        self.assertNotIn(thread_url, requested_urls)
        self.assertIn(p2_url, requested_urls)
        self.assertEqual(crawler.request_count, 1)

    @patch("crawler.requests.Session.get")
    def test_dry_run_with_refresh_listings_reports_thread_requests_on_cached_forum(self, mock_get):
        """Dry run with refresh_listings=True on a cached 2-page forum still reports thread requests."""
        p1_url = "https://www.smogon.com/forums/forums/tournament.475/"
        p2_url = "https://www.smogon.com/forums/forums/tournament.475/page-2"
        # Page 1 has unchanged thread 101; Page 2 has thread 102 that needs recheck
        page1_html = make_subforum_page_html([("101", "Tournament R1", 2000)], next_url="/forums/forums/tournament.475/page-2")
        page2_html = make_subforum_page_html([("102", "Tournament R2", 2000)], next_url=None)

        self.db.save_cached_page(p1_url, page1_html)
        self.db.save_cached_page(p2_url, page2_html)
        self.db.save_thread("101", "Tournament R1", "https://www.smogon.com/forums/threads/101/", 2000)
        self.db.save_thread("102", "Tournament R2", "https://www.smogon.com/forums/threads/102/", 1000)

        # Baseline crawler without refresh_listings
        crawler_base = SmogonCrawler(db=self.db, dry_run=True, refresh_listings=False, delay=0.0)
        crawler_base.robots_checker.loaded = True
        stats_base = crawler_base.crawl_subforum("/forums/forums/tournament.475/")

        # Crawler with refresh_listings=True
        crawler_refresh = SmogonCrawler(db=self.db, dry_run=True, refresh_listings=True, delay=0.0)
        crawler_refresh.robots_checker.loaded = True
        stats_refresh = crawler_refresh.crawl_subforum("/forums/forums/tournament.475/")

        # Both report the same thread crawl results
        self.assertEqual(stats_refresh["threads_crawled"], stats_base["threads_crawled"])
        self.assertEqual(stats_refresh["threads_crawled"], 1)
        self.assertEqual(stats_refresh["threads_skipped_unchanged"], 1)
        self.assertEqual(crawler_refresh.request_count, 0)
        mock_get.assert_not_called()

    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_thread_gained_a_page_fetches_new_page(self, mock_get, mock_sleep):
        """After fetching last known page fresh, discovers new page via pagination and fetches it."""
        thread_url = "https://www.smogon.com/forums/threads/101/"
        p2_url = "https://www.smogon.com/forums/threads/101/page-2"
        p3_url = "https://www.smogon.com/forums/threads/101/page-3"

        p1_html = (
            "<html><body>"
            "<ul class='pageNav-pages'>"
            "<li class='pageNav-page pageNav-page--current'><a href='/forums/threads/101/'>1</a></li>"
            "<li class='pageNav-page'><a href='/forums/threads/101/page-2'>2</a></li>"
            "</ul>"
            "<article class='message message--post' id='post-1'><div class='message-body'>Post 1</div></article>"
            "</body></html>"
        )
        p2_cached_html = (
            "<html><body>"
            "<ul class='pageNav-pages'>"
            "<li class='pageNav-page'><a href='/forums/threads/101/'>1</a></li>"
            "<li class='pageNav-page pageNav-page--current'><a href='/forums/threads/101/page-2'>2</a></li>"
            "</ul>"
            "<article class='message message--post' id='post-2-old'><div class='message-body'>Old Post 2</div></article>"
            "</body></html>"
        )
        p2_fresh_html = (
            "<html><body>"
            "<ul class='pageNav-pages'>"
            "<li class='pageNav-page'><a href='/forums/threads/101/'>1</a></li>"
            "<li class='pageNav-page pageNav-page--current'><a href='/forums/threads/101/page-2'>2</a></li>"
            "<li class='pageNav-page'><a href='/forums/threads/101/page-3'>3</a></li>"
            "</ul>"
            "<article class='message message--post' id='post-2-new'><div class='message-body'>New Post 2</div></article>"
            "</body></html>"
        )
        p3_fresh_html = (
            "<html><body>"
            "<ul class='pageNav-pages'>"
            "<li class='pageNav-page'><a href='/forums/threads/101/'>1</a></li>"
            "<li class='pageNav-page'><a href='/forums/threads/101/page-2'>2</a></li>"
            "<li class='pageNav-page pageNav-page--current'><a href='/forums/threads/101/page-3'>3</a></li>"
            "</ul>"
            "<article class='message message--post' id='post-3'><div class='message-body'>Post 3</div></article>"
            "</body></html>"
        )

        self.db.save_cached_page(thread_url, p1_html)
        self.db.save_cached_page(p2_url, p2_cached_html)
        self.db.save_thread("101", "Tournament R1", thread_url, 1000)

        requested_urls = []
        def mock_fetch(url, *args, **kwargs):
            requested_urls.append(url)
            resp = MagicMock()
            resp.status_code = 200
            resp.raise_for_status = MagicMock()
            if url == p2_url:
                resp.text = p2_fresh_html
            elif url == p3_url:
                resp.text = p3_fresh_html
            else:
                resp.text = "<html></html>"
            return resp

        mock_get.side_effect = mock_fetch

        crawler = SmogonCrawler(db=self.db, refresh_listings=True, delay=0.0)
        crawler.robots_checker.loaded = True

        posts = crawler.crawl_thread(thread_url, "Tournament R1", "101", last_post_date=2000)

        # Page 1 remained cached
        self.assertNotIn(thread_url, requested_urls)
        # Page 2 was refreshed
        self.assertIn(p2_url, requested_urls)
        # Page 3 was discovered and fetched
        self.assertIn(p3_url, requested_urls)
        self.assertEqual(len(requested_urls), 2)
        self.assertEqual(crawler.request_count, 2)

        post_ids = [p["post_id"] for p in posts]
        self.assertIn("post-1", post_ids)
        self.assertIn("post-2-new", post_ids)
        self.assertIn("post-3", post_ids)


POW_DB_PATH = "test_crawler_pow.db"
POW_URL = "https://www.smogon.com/forums/threads/test.123/"


def _resp(text: str) -> MagicMock:
    r = MagicMock()
    r.status_code = 200
    r.text = text
    r.raise_for_status = MagicMock()
    return r


class TestPoWChallengeNotCached(unittest.TestCase):
    def setUp(self):
        if os.path.exists(POW_DB_PATH):
            os.remove(POW_DB_PATH)
        self.db = ScoutingDB(POW_DB_PATH)
        self.pow_html = load_fixture("pow_challenge.html")
        self.real_html = load_fixture("thread_page.html")

    def tearDown(self):
        if os.path.exists(POW_DB_PATH):
            os.remove(POW_DB_PATH)

    def _crawler(self, **kwargs):
        crawler = SmogonCrawler(db=self.db, delay=1.0, **kwargs)
        crawler.robots_checker.loaded = True
        return crawler

    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_challenge_still_served_after_solve_is_not_cached(self, mock_get, mock_sleep):
        mock_get.side_effect = [_resp(self.pow_html), _resp(self.pow_html)]
        content, from_net = self._crawler().fetch_url(POW_URL)
        self.assertIsNone(content)
        self.assertFalse(from_net)
        self.assertIsNone(self.db.get_cached_page(POW_URL))

    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_unparseable_challenge_is_not_cached(self, mock_get, mock_sleep):
        odd = '<html><body><p>Checking your browser...</p><script>crypto.subtle.digest()</script></body></html>'
        mock_get.return_value = _resp(odd)
        content, _ = self._crawler().fetch_url(POW_URL)
        self.assertIsNone(content)
        self.assertIsNone(self.db.get_cached_page(POW_URL))

    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_cached_challenge_page_is_refetched(self, mock_get, mock_sleep):
        self.db.save_cached_page(POW_URL, self.pow_html, status_code=200)
        mock_get.return_value = _resp(self.real_html)
        content, from_net = self._crawler().fetch_url(POW_URL)
        self.assertTrue(from_net)
        self.assertIn("Official Smogon Tournament XXII", content)
        self.assertEqual(self.db.get_cached_page(POW_URL)["content"], self.real_html)

    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_consecutive_unsolved_challenges_abort(self, mock_get, mock_sleep):
        mock_get.return_value = _resp(self.pow_html)
        crawler = self._crawler(pow_failure_stop=3)
        self.assertEqual(crawler.fetch_url(POW_URL + "a/"), (None, False))
        self.assertEqual(crawler.fetch_url(POW_URL + "b/"), (None, False))
        with self.assertRaises(PowGateError) as ctx:
            crawler.fetch_url(POW_URL + "c/")
        self.assertIn("Aborting crawl", str(ctx.exception))

    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_pow_failure_counter_resets_on_success(self, mock_get, mock_sleep):
        crawler = self._crawler(pow_failure_stop=3)
        mock_get.side_effect = [_resp(self.pow_html)] * 4  # two failures (solve + refetch each)
        crawler.fetch_url(POW_URL + "a/")
        crawler.fetch_url(POW_URL + "b/")
        mock_get.side_effect = [_resp(self.real_html)]
        content, _ = crawler.fetch_url(POW_URL + "ok/")
        self.assertIsNotNone(content)
        mock_get.side_effect = [_resp(self.pow_html)] * 2
        self.assertEqual(crawler.fetch_url(POW_URL + "d/"), (None, False))  # no abort

    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_crawl_thread_with_challenge_marks_incomplete_and_retries(self, mock_get, mock_sleep):
        mock_get.return_value = _resp(self.pow_html)
        crawler = self._crawler(pow_failure_stop=50)
        posts = crawler.crawl_thread(POW_URL, thread_id="123", last_post_date=2000)
        self.assertEqual(posts, [])
        self.assertTrue(crawler._last_thread_incomplete)
        self.assertIsNone(self.db.get_thread("123"))
        self.assertTrue(self.db.thread_needs_recheck("123", 2000))

    def test_extract_pow_prefix_zeros(self):
        self.assertEqual(extract_pow_prefix_zeros(self.pow_html), 4)
        five = self.pow_html.replace('"0".repeat(4)', '"0".repeat(5)')
        self.assertEqual(extract_pow_prefix_zeros(five), 5)
        self.assertEqual(extract_pow_prefix_zeros("<html></html>"), 4)

    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_harder_difficulty_is_solved_with_declared_prefix(self, mock_get, mock_sleep):
        # 5 zeros: this fixture's first 3- and 4-zero solutions coincide (7100), 5-zero does not (763675)
        harder = self.pow_html.replace('"0".repeat(4)', '"0".repeat(5)')
        challenge = extract_pow_challenge(harder)
        mock_get.side_effect = [_resp(harder), _resp(self.real_html)]
        crawler = self._crawler()
        content, _ = crawler.fetch_url(POW_URL)
        self.assertIsNotNone(content)
        self.assertEqual(
            crawler.session.cookies.get("forum_gate"),
            str(solve_smogon_pow(challenge, prefix_zeros=5)),
        )


class TestPoWCookieName(unittest.TestCase):
    def setUp(self):
        if os.path.exists(POW_DB_PATH):
            os.remove(POW_DB_PATH)
        self.db = ScoutingDB(POW_DB_PATH)
        self.live = load_fixture("pow_challenge.html")
        self.legacy = load_fixture("pow_challenge_legacy.html")
        self.real_html = load_fixture("thread_page.html")

    def tearDown(self):
        if os.path.exists(POW_DB_PATH):
            os.remove(POW_DB_PATH)

    def _crawler(self):
        crawler = SmogonCrawler(db=self.db, delay=1.0)
        crawler.robots_checker.loaded = True
        return crawler

    def test_cookie_name_read_from_live_page(self):
        self.assertEqual(extract_pow_cookie_name(self.live), "forum_gate")

    def test_cookie_name_legacy_page(self):
        self.assertEqual(extract_pow_cookie_name(self.legacy), "xf_smogon_gate")

    def test_cookie_name_falls_back_to_forum_gate(self):
        self.assertEqual(extract_pow_cookie_name("<html>no cookie js</html>"), "forum_gate")
        self.assertEqual(extract_pow_cookie_name(""), "forum_gate")
        self.assertEqual(extract_pow_cookie_name(None), "forum_gate")

    def test_cookie_name_custom_name_is_used(self):
        html = self.live.replace('"forum_gate="', '"other_gate="')
        self.assertEqual(extract_pow_cookie_name(html), "other_gate")

    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_legacy_page_sets_old_cookie_name(self, mock_get, mock_sleep):
        mock_get.side_effect = [_resp(self.legacy), _resp(self.real_html)]
        crawler = self._crawler()
        content, _ = crawler.fetch_url(POW_URL)
        self.assertIsNotNone(content)
        self.assertEqual(crawler.session.cookies.get("xf_smogon_gate"), "7100")
        self.assertNotIn("forum_gate", crawler.session.cookies)

    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_live_page_sets_forum_gate_and_not_old_name(self, mock_get, mock_sleep):
        mock_get.side_effect = [_resp(self.live), _resp(self.real_html)]
        crawler = self._crawler()
        crawler.fetch_url(POW_URL)
        self.assertEqual(crawler.session.cookies.get("forum_gate"), "7100")
        self.assertNotIn("xf_smogon_gate", crawler.session.cookies)

    @patch("crawler.time.sleep")
    def test_refetch_served_only_with_correct_cookie(self, mock_sleep):
        crawler = self._crawler()

        def fake_get(url, timeout=15):
            if crawler.session.cookies.get("forum_gate") == "7100":
                return _resp(self.real_html)
            return _resp(self.live)

        with patch.object(crawler.session, "get", side_effect=fake_get):
            content, from_net = crawler.fetch_url(POW_URL)
        self.assertTrue(from_net)
        self.assertIn("Official Smogon Tournament XXII", content)
        self.assertEqual(self.db.get_cached_page(POW_URL)["content"], self.real_html)

    def test_is_pow_challenge_detects_forum_gate_marker(self):
        html = '<html><script>crypto.subtle.digest(); document.cookie = "forum_gate=1";</script></html>'
        self.assertTrue(is_pow_challenge(html))
        self.assertFalse(is_pow_challenge(self.real_html))

    def test_solver_matches_js_reference_values(self):
        c = extract_pow_challenge(self.live)
        # Reference values from a Node re-implementation of the live JS (first n with N leading hex zeros)
        self.assertEqual(solve_smogon_pow(c, 3), 7100)
        self.assertEqual(solve_smogon_pow(c, 4), 7100)
        self.assertEqual(solve_smogon_pow(c, 5), 763675)


# Tests must never open the real scout.db (see test_support.py).
from test_support import isolate_default_db  # noqa: E402

setUpModule, tearDownModule = isolate_default_db()


if __name__ == "__main__":
    unittest.main()
