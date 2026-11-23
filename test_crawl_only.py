"""Unit tests for Stage 3 Smogon Forum Crawl-Only mode (--crawl-only).

Tests use mocked network calls with ZERO real HTTP requests.
Verifies:
1. Max-requests cap enforcement across 2 subforums with positive controls.
2. Per-subforum stopped reasons and summary JSON serialization.
3. Zero calls to player/Showdown/replay/excel modules.
4. Missing or empty --subforums exits immediately with an error and zero requests.
5. Dry-run in crawl-only mode makes zero network requests and prints request estimate.
"""

import os
import sys
import json
import tempfile
import unittest
from unittest.mock import patch, MagicMock

import scout
from config import ROBOTS_TXT_URL
from db import ScoutingDB
from crawler import SmogonCrawler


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
        pagination_html = f'<a href="{next_url}" class="pageNav-jump pageNav-jump--next">Next</a>'
    return f"<html><body>{items_html}<div class=\"pageNav\">{pagination_html}</div></body></html>"


def make_thread_page_html(posts_data: list[tuple[str, str, str]]) -> str:
    posts_html = ""
    for pid, author, content in posts_data:
        posts_html += f"""
        <article class="message" data-content="post-{pid}">
          <div class="message-inner">
            <div class="message-cell message-cell--user">
              <h4 class="message-name"><a class="username">{author}</a></h4>
            </div>
            <div class="message-cell message-cell--main">
              <div class="message-content">
                <div class="message-userContent lbContainer js-lbContainer">
                  <article class="message-body js-selectToQuote">
                    <div class="bbWrapper">{content}</div>
                  </article>
                </div>
              </div>
            </div>
          </div>
        </article>
        """
    return f"<html><body>{posts_html}</body></html>"


class TestCrawlOnly(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "test_scout.db")
        self.db = ScoutingDB(self.db_path)
        # Pre-seed robots.txt in cache so it costs 0 requests during tests
        self.db.save_cached_page(ROBOTS_TXT_URL, "User-agent: *\nAllow: /\n")

    def tearDown(self):
        self.tmp_dir.cleanup()

    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    @patch("pipeline.run_pipeline")
    @patch("pipeline.estimate_pipeline_requests")
    @patch("fetcher.fetch_replay_search")
    @patch("fetcher.fetch_replay_log")
    @patch("matcher.extract_declared_alts")
    @patch("excel_writer.build_workbook")
    def test_crawl_only_max_requests_cap_across_two_subforums(
        self,
        mock_build_wb,
        mock_alts,
        mock_fetch_log,
        mock_search,
        mock_estimate,
        mock_run_pipeline,
        mock_get,
        mock_sleep,
    ):
        """Assert request count equals cap across 2 subforums, stopped_reason 'max-requests reached',

        zero calls to player/Showdown/replay/excel modules, and positive control.
        """
        # 1. Positive control fixture: 2 subforums with multiple pages and threads
        # Available requests = 2 subforum listing pages + 1 next subforum page + 6 thread pages = 9 requests
        pages = {
            "https://www.smogon.com/forums/forums/official-smogon-tournament.463/": make_subforum_page_html(
                [
                    ("thread-101", "[Gen 9] OU Tournament Round 1", 2000000000),
                    ("thread-102", "[Gen 9] OU Tournament Round 2", 2000000000),
                    ("thread-103", "[Gen 9] OU Tournament Round 3", 2000000000),
                ],
                next_url="/forums/forums/official-smogon-tournament.463/page-2",
            ),
            "https://www.smogon.com/forums/forums/official-smogon-tournament.463/page-2": make_subforum_page_html(
                [
                    ("thread-104", "[Gen 9] OU Tournament Round 4", 2000000000),
                ],
            ),
            "https://www.smogon.com/forums/forums/smogon-premier-league.130/": make_subforum_page_html(
                [
                    ("thread-201", "[Gen 9] OU SPL Week 1", 2000000000),
                    ("thread-202", "[Gen 9] OU SPL Week 2", 2000000000),
                ],
            ),
            "https://www.smogon.com/forums/threads/thread-101/": make_thread_page_html(
                [("p1", "Alice", "Replay: https://replay.pokemonshowdown.com/gen9ou-101")]
            ),
            "https://www.smogon.com/forums/threads/thread-102/": make_thread_page_html(
                [("p2", "Bob", "Replay: https://replay.pokemonshowdown.com/gen9ou-102")]
            ),
            "https://www.smogon.com/forums/threads/thread-103/": make_thread_page_html(
                [("p3", "Charlie", "Replay: https://replay.pokemonshowdown.com/gen9ou-103")]
            ),
            "https://www.smogon.com/forums/threads/thread-104/": make_thread_page_html(
                [("p4", "David", "Replay: https://replay.pokemonshowdown.com/gen9ou-104")]
            ),
            "https://www.smogon.com/forums/threads/thread-201/": make_thread_page_html(
                [("p5", "Eve", "Replay: https://replay.pokemonshowdown.com/gen9ou-201")]
            ),
            "https://www.smogon.com/forums/threads/thread-202/": make_thread_page_html(
                [("p6", "Frank", "Replay: https://replay.pokemonshowdown.com/gen9ou-202")]
            ),
        }

        cap = 2
        # Positive control assertion: the fixture has more pages/threads than the cap (9 > 2)
        self.assertGreater(len(pages), cap)

        def mock_fetch(url, *args, **kwargs):
            resp = MagicMock()
            resp.status_code = 200
            resp.raise_for_status = MagicMock()
            if url in pages:
                resp.text = pages[url]
            else:
                resp.text = "<html><body>Empty</body></html>"
            return resp

        mock_get.side_effect = mock_fetch

        output_json = os.path.join(self.tmp_dir.name, "custom_summary.json")
        cli_args = [
            "scout.py",
            "--crawl-only",
            "--subforums", "463,130",
            "--max-requests", str(cap),
            "--db", self.db_path,
            "--output", output_json,
            "--delay", "0.0",
        ]

        with patch("sys.argv", cli_args), patch("sys.stdout"), patch("sys.stderr"):
            exit_code = scout.main()

        # 2. Assert successful exit code
        self.assertEqual(exit_code, 0)

        # 3. Assert request count equals the cap
        self.assertEqual(mock_get.call_count, cap)

        # 4. Assert summary JSON exists and validates
        self.assertTrue(os.path.exists(output_json))
        with open(output_json, "r", encoding="utf-8") as f:
            summary = json.load(f)

        self.assertEqual(summary.get("total_requests_used"), cap)
        self.assertEqual(summary.get("arguments", {}).get("crawl_only"), True)
        self.assertEqual(summary.get("arguments", {}).get("max_requests"), cap)

        # Assert per-subforum entries
        subforum_entries = summary.get("subforums", [])
        self.assertEqual(len(subforum_entries), 2)

        entry_463 = next((s for s in subforum_entries if s.get("subforum_id") == "463"), None)
        self.assertIsNotNone(entry_463)
        self.assertEqual(entry_463["stopped_reason"], "max-requests reached")
        self.assertEqual(entry_463["requests_used"], cap)

        entry_130 = next((s for s in subforum_entries if s.get("subforum_id") == "130"), None)
        self.assertIsNotNone(entry_130)
        self.assertEqual(entry_130["stopped_reason"], "max-requests reached")
        self.assertEqual(entry_130["requests_used"], 0)

        # 5. Assert zero calls to player / Showdown / replay / excel modules
        mock_run_pipeline.assert_not_called()
        mock_estimate.assert_not_called()
        mock_search.assert_not_called()
        mock_fetch_log.assert_not_called()
        mock_alts.assert_not_called()
        mock_build_wb.assert_not_called()

    @patch("crawler.requests.Session.get")
    def test_crawl_only_missing_subforums_exits_with_error_and_zero_requests(self, mock_get):
        """Assert crawl-only without --subforums (or empty) exits with error and zero requests."""
        # Case A: --subforums omitted entirely
        cli_args_missing = [
            "scout.py",
            "--crawl-only",
            "--db", self.db_path,
        ]
        with patch("sys.argv", cli_args_missing), patch("sys.stdout"), patch("sys.stderr"):
            exit_code = scout.main()

        self.assertEqual(exit_code, 1)
        mock_get.assert_not_called()

        # Case B: --subforums empty string
        cli_args_empty = [
            "scout.py",
            "--crawl-only",
            "--subforums", "",
            "--db", self.db_path,
        ]
        with patch("sys.argv", cli_args_empty), patch("sys.stdout"), patch("sys.stderr"):
            exit_code = scout.main()

        self.assertEqual(exit_code, 1)
        mock_get.assert_not_called()

        # Case C: --subforums nonexistent/invalid candidate
        cli_args_invalid = [
            "scout.py",
            "--crawl-only",
            "--subforums", "9999999",
            "--db", self.db_path,
        ]
        with patch("sys.argv", cli_args_invalid), patch("sys.stdout"), patch("sys.stderr"):
            exit_code = scout.main()

        self.assertEqual(exit_code, 1)
        mock_get.assert_not_called()

    @patch("crawler.requests.Session.get")
    def test_crawl_only_dry_run_makes_zero_network_requests(self, mock_get):
        """Assert --dry-run in crawl-only mode makes zero network requests and outputs summary."""
        output_json = os.path.join(self.tmp_dir.name, "dry_run_summary.json")
        cli_args = [
            "scout.py",
            "--crawl-only",
            "--subforums", "463",
            "--dry-run",
            "--db", self.db_path,
            "--output", output_json,
        ]
        with patch("sys.argv", cli_args), patch("sys.stdout") as mock_stdout, patch("sys.stderr"):
            exit_code = scout.main()

        self.assertEqual(exit_code, 0)
        mock_get.assert_not_called()
        self.assertTrue(os.path.exists(output_json))
        with open(output_json, "r", encoding="utf-8") as f:
            summary = json.load(f)
        self.assertEqual(summary.get("arguments", {}).get("dry_run"), True)

    @patch("crawler.requests.Session.get")
    def test_dry_run_cap_dry_run_flag_behavior(self, mock_get):
        """cap_dry_run=False estimates > 2 on 5-page forum; cap_dry_run=True stops at 2."""
        base_sf = "https://www.smogon.com/forums/forums/official-smogon-tournament.463/"
        for p in range(1, 6):
            p_url = base_sf if p == 1 else f"{base_sf}page-{p}"
            next_url = f"{base_sf}page-{p + 1}" if p < 5 else None
            html = make_subforum_page_html(
                [(f"thread-p{p}", f"[Gen 9] OU Tournament Page {p}", 2000000000)],
                next_url=next_url,
            )
            self.db.save_cached_page(p_url, html)

        # Uncapped (cap_dry_run=False)
        crawler_uncapped = SmogonCrawler(
            db=self.db,
            dry_run=True,
            max_requests=2,
            cap_dry_run=False,
            delay=0.0,
        )
        crawler_uncapped.robots_checker.loaded = True
        stats_uncapped = crawler_uncapped.crawl_subforum("/forums/forums/official-smogon-tournament.463/")
        self.assertGreater(stats_uncapped["requests_used"], 2)
        self.assertEqual(stats_uncapped["threads_crawled"], 5)
        self.assertEqual(stats_uncapped["stopped_reason"], "done")
        self.assertEqual(crawler_uncapped.request_count, 0)

        # Positive control (cap_dry_run=True)
        crawler_capped = SmogonCrawler(
            db=self.db,
            dry_run=True,
            max_requests=2,
            cap_dry_run=True,
            delay=0.0,
        )
        crawler_capped.robots_checker.loaded = True
        stats_capped = crawler_capped.crawl_subforum("/forums/forums/official-smogon-tournament.463/")
        self.assertEqual(stats_capped["requests_used"], 2)
        self.assertEqual(stats_capped["threads_crawled"], 2)
        self.assertEqual(stats_capped["stopped_reason"], "max-requests reached")
        self.assertEqual(crawler_capped.request_count, 0)
        mock_get.assert_not_called()

    @patch("crawler.time.sleep")
    @patch("crawler.requests.Session.get")
    def test_fetch_returning_nothing_before_cap_sets_stopped_reason_fetch_failed(
        self, mock_get, mock_sleep
    ):
        """A fetch returning nothing before the cap gives stopped_reason 'fetch failed'."""
        resp = MagicMock()
        resp.status_code = 500
        resp.raise_for_status.side_effect = Exception("HTTP 500 Server Error")
        mock_get.return_value = resp

        crawler = SmogonCrawler(
            db=self.db,
            max_requests=10,
            delay=0.0,
        )
        crawler.robots_checker.loaded = True

        stats = crawler.crawl_subforum("/forums/forums/official-smogon-tournament.463/")
        self.assertEqual(stats["stopped_reason"], "fetch failed")

        crawler_crawl = SmogonCrawler(
            db=self.db,
            max_requests=10,
            delay=0.0,
        )
        crawler_crawl.robots_checker.loaded = True
        overall = crawler_crawl.crawl(["/forums/forums/official-smogon-tournament.463/"])
        self.assertEqual(overall["subforum_details"][0]["stopped_reason"], "fetch failed")

    def test_early_return_thread_after_incomplete_thread_not_counted_incomplete(self):
        """An early-return thread after an incomplete one does not count as incomplete."""
        subforum_url = "https://www.smogon.com/forums/forums/official-smogon-tournament.463/"
        sf_html = make_subforum_page_html(
            [
                ("101", "[Gen 9] OU Tournament Incomplete", 2000000000),
                ("102", "[Gen 9] OU Tournament Early Return", 2000000000),
            ],
            next_url=None,
        )
        self.db.save_cached_page(subforum_url, sf_html)

        t101_p1_url = "https://www.smogon.com/forums/threads/101/"
        t101_p1_html = (
            "<html><body>"
            "<ul class='pageNav-pages'>"
            "<li class='pageNav-page pageNav-page--current'><a href='/forums/threads/101/'>1</a></li>"
            "<li class='pageNav-page'><a href='/forums/threads/101/page-2'>2</a></li>"
            "</ul>"
            "<article class='message' data-content='post-1'><div class='bbWrapper'>Post 1</div></article>"
            "</body></html>"
        )
        self.db.save_cached_page(t101_p1_url, t101_p1_html)

        crawler = SmogonCrawler(
            db=self.db,
            dry_run=True,
            delay=0.0,
        )
        crawler.robots_checker.loaded = True

        real_crawl_thread = crawler.crawl_thread
        class EarlyExitException(Exception):
            pass

        def wrapped_crawl_thread(thread_url, *args, **kwargs):
            if "102" in thread_url:
                orig_get_cached = crawler.db.get_cached_page
                def fail_cached(url):
                    raise EarlyExitException("Simulated early return")
                crawler.db.get_cached_page = fail_cached
                try:
                    return real_crawl_thread(thread_url, *args, **kwargs)
                except EarlyExitException:
                    return []
                finally:
                    crawler.db.get_cached_page = orig_get_cached
            return real_crawl_thread(thread_url, *args, **kwargs)

        crawler.crawl_thread = wrapped_crawl_thread
        stats = crawler.crawl_subforum("/forums/forums/official-smogon-tournament.463/")

        self.assertEqual(stats["threads_crawled"], 2)
        self.assertEqual(stats["threads_incomplete"], 1)
        self.assertFalse(crawler._last_thread_incomplete)


# Tests must never open the real scout.db (see test_support.py).
from test_support import isolate_default_db  # noqa: E402

setUpModule, tearDownModule = isolate_default_db()


if __name__ == "__main__":
    unittest.main()
