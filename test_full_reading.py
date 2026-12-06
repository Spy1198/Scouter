"""Full thread reading with a fake crawler (fake pages and a fake session: no network).

Every thread in scope is read to its last page even when the page navigation only shows a window of numbers, a page
already cached is never fetched again except the last page of a thread that grew, an interrupted crawl continues where
it stopped, and a page that cannot be fetched gives exactly one warning naming the thread and the page."""
import test_support  # noqa: F401  (installs the stdin guard)
import logging
import os
import re
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import crawler as crawler_module
from crawler import SmogonCrawler
from db import ScoutingDB
from summary import failed_page_lines
from test_crawler import make_subforum_page_html

TID = "3790777"
BASE = f"https://www.smogon.com/forums/threads/{TID}"
LISTING = "/forums/forums/tournament.475/"


def thread_page(total, current):
    """A page whose navigation shows only a window: 1 2 3 ... last (XenForo does this on long threads)."""
    shown = sorted({1, 2, 3, total, current})
    nums = "".join(f'<li class="pageNav-page"><a href="/forums/threads/{TID}/page-{i}">{i}</a></li>'
                   for i in shown if i <= total)
    return (f'<html><body><div class="pageNav"><ul class="pageNav-main">{nums}</ul></div>'
            f'<article class="message message--post" data-content="post-{current}00">'
            f'<time datetime="2026-05-17T00:00:00">x</time><div class="message-body">post on page {current}</div>'
            "</article></body></html>")


class FakeForum(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = ScoutingDB(os.path.join(self.tmp.name, "t.db"))
        self.total = 7
        self.last_post = 1_795_000_000
        self.failing = set()
        self.requested = []

    def page_url(self, i):
        return BASE + "/" if i == 1 else f"{BASE}/page-{i}"

    def fake_get(self, url, *a, **k):
        self.requested.append(url)
        r = MagicMock()
        r.raise_for_status = MagicMock()
        m = re.search(r"/page-(\d+)", url)
        number = int(m.group(1)) if m else 1
        if "tournament.475" in url:
            r.status_code, r.text = 200, make_subforum_page_html([(TID, "OUPL X - Week 1", self.last_post)])
        elif number in self.failing:
            r.status_code, r.text = 503, ""
            r.raise_for_status.side_effect = crawler_module.requests.exceptions.HTTPError("503")
        else:
            r.status_code, r.text = 200, thread_page(self.total, number)
        return r

    def crawl(self, **kw):
        with patch("crawler.time.sleep"), patch("crawler.LISTING_FRESH_SECONDS", 0), \
                patch("crawler.requests.Session.get", side_effect=self.fake_get):
            crawler = SmogonCrawler(db=self.db, delay=0.0, refresh_listings=True, **kw)   # as the pipeline builds it
            crawler.robots_checker.loaded = True
            stats = crawler.crawl([LISTING], no_format_filter=True)["subforum_details"][0]
        return crawler, stats

    def thread_pages_asked(self):
        out = []
        for u in self.requested:
            if "tournament.475" in u:
                continue
            m = re.search(r"/page-(\d+)", u)
            out.append(int(m.group(1)) if m else 1)
        return out

    def cached_pages(self):
        return {i for i in range(1, 200) if self.db.cached_page_state(self.page_url(i))[0]}


class TestEveryPage(FakeForum):
    def test_a_seven_page_thread_gets_all_seven_pages(self):
        _, stats = self.crawl()
        self.assertEqual(sorted(self.thread_pages_asked()), [1, 2, 3, 4, 5, 6, 7])   # the old sampling skipped 4 and 6
        self.assertEqual(self.cached_pages(), set(range(1, 8)))
        self.assertEqual((stats["threads_crawled"], stats["threads_incomplete"], stats["failed_pages"]), (1, 0, []))
        self.assertEqual(len(self.db.get_posts_for_thread(TID)), 7)                  # a post from every page
        self.assertFalse(self.db.thread_needs_recheck(TID, self.last_post))

    def test_a_very_long_thread_is_not_cut_at_a_page_cap(self):
        self.total = 60
        self.crawl()
        self.assertEqual(self.cached_pages(), set(range(1, 61)))

    def test_nothing_cached_is_fetched_again_on_the_next_scout(self):
        self.crawl()
        self.requested.clear()
        _, stats = self.crawl()
        self.assertEqual(self.thread_pages_asked(), [])                              # the listing only
        self.assertEqual((stats["threads_crawled"], stats["threads_skipped_unchanged"]), (0, 1))

    def test_pages_a_sampling_crawl_left_out_are_fetched_without_touching_the_others(self):
        for i in (1, 2, 3, 5, 7):                                                    # the old cache of a 7-page thread
            self.db.save_cached_page(self.page_url(i), thread_page(7, i), 200)
        self.db.save_thread(TID, "OUPL X - Week 1", self.page_url(1), self.last_post)
        self.crawl()
        self.assertEqual(sorted(self.thread_pages_asked()), [4, 6])

    def test_the_safety_limit_is_logged_loudly_when_a_thread_is_longer_than_it(self):
        self.total = 12
        with patch.object(crawler_module, "SAFETY_THREAD_PAGES", 6):
            with self.assertLogs("scout.crawler", level="ERROR") as cm:
                _, stats = self.crawl()
        self.assertTrue(any("safety limit" in m for m in cm.output))
        self.assertEqual(len(stats["truncated_threads"]), 1)

    def test_a_discussion_thread_is_not_read(self):
        self.crawl_listing_title = "SV OU Metagame Discussion v4"
        listing = make_subforum_page_html([(TID, "SV OU Metagame Discussion v4", self.last_post)])
        with patch("crawler.time.sleep"), patch("crawler.requests.Session.get", side_effect=self.fake_get):
            self.db.save_cached_page("https://www.smogon.com" + LISTING, listing)
            crawler = SmogonCrawler(db=self.db, delay=0.0)
            crawler.robots_checker.loaded = True
            stats = crawler.crawl([LISTING], no_format_filter=True)["subforum_details"][0]
        self.assertEqual(self.thread_pages_asked(), [])
        self.assertEqual(stats["threads_skipped_discussion"], 1)


class TestWarmThenScout(FakeForum):
    """`scout-cli warm` and a scout build their crawler the same way, so a scout after a warm-up fetches nothing new."""

    def run_crawler(self, **kw):
        self.requested.clear()
        with patch("crawler.time.sleep"), patch("crawler.requests.Session.get", side_effect=self.fake_get):
            crawler = crawler_module.build_scope_crawler(self.db, target_format="gen9ou", delay=0.0, **kw)
            crawler.robots_checker.loaded = True
            stats = crawler.crawl([LISTING], no_format_filter=kw.get("no_format_filter", False))["subforum_details"][0]
        return list(self.requested), stats

    def test_a_scout_right_after_a_warm_up_requests_nothing(self):
        first, _ = self.run_crawler(no_format_filter=True)                 # the warm-up
        self.assertEqual(len(first), 1 + 7)                                  # the listing and the seven pages
        second, stats = self.run_crawler(no_format_filter=True)            # the scout
        self.assertEqual(second, [])
        self.assertEqual((stats["threads_crawled"], stats["threads_skipped_unchanged"]), (0, 1))

    def test_a_later_scout_only_asks_for_the_listing_again(self):
        self.run_crawler(no_format_filter=True)
        with patch("crawler.LISTING_FRESH_SECONDS", 0):
            second, stats = self.run_crawler(no_format_filter=True)
        self.assertEqual(len(second), 1)
        self.assertIn("tournament.475", second[0])
        self.assertEqual(stats["threads_crawled"], 0)

    def test_the_warm_up_and_the_scout_use_the_same_scope_settings(self):
        warm = crawler_module.build_scope_crawler(self.db, target_format="gen9ou", no_format_filter=True)
        scout = crawler_module.build_scope_crawler(self.db, target_format="gen9ou", no_format_filter=True)
        for attr in ("refresh_listings", "no_format_filter", "target_format", "max_thread_pages", "delay"):
            self.assertEqual(getattr(warm, attr), getattr(scout, attr), attr)
        self.assertTrue(warm.refresh_listings)


class TestGrowingThread(FakeForum):
    def test_only_the_last_page_we_hold_is_fetched_again_and_the_new_pages(self):
        self.crawl()                                       # 7 pages read, thread marked checked at last_post
        self.requested.clear()
        self.total, self.last_post = 9, self.last_post + 86400   # it grew by two pages and has a newer post
        _, stats = self.crawl()
        self.assertEqual(sorted(self.thread_pages_asked()), [7, 8, 9])   # page 7 (its nav shows the new count), 8, 9
        self.assertEqual(stats["threads_crawled"], 1)
        self.assertEqual(self.cached_pages(), set(range(1, 10)))

    def test_a_grown_thread_that_fills_the_same_last_page_fetches_only_that_page(self):
        self.crawl()
        self.requested.clear()
        self.last_post += 86400                            # a new post on page 7, no new page
        self.crawl()
        self.assertEqual(self.thread_pages_asked(), [7])


class TestResume(FakeForum):
    def test_an_interrupted_crawl_continues_where_it_stopped(self):
        _, first = self.crawl(max_requests=4)              # the listing + 3 pages
        self.assertEqual(first["stopped_reason"], "max-requests reached")
        self.assertTrue(self.db.thread_needs_recheck(TID, self.last_post))   # not marked read
        done = self.cached_pages()
        self.assertEqual(done, {1, 2, 3})
        self.requested.clear()
        _, second = self.crawl()
        self.assertEqual(sorted(self.thread_pages_asked()), [4, 5, 6, 7])    # nothing fetched twice
        self.assertEqual((second["stopped_reason"], second["threads_incomplete"]), ("done", 0))
        self.assertFalse(self.db.thread_needs_recheck(TID, self.last_post))

    def test_the_time_slice_stops_between_pages_and_the_next_run_goes_on(self):
        clock = [0.0]

        def monotonic():
            clock[0] += 1.0                                # every look at the clock costs one second
            return clock[0]

        with patch("crawler.time.monotonic", monotonic):
            _, first = self.crawl(crawl_seconds=14)
        self.assertEqual(first["stopped_reason"], "time budget reached")
        partial = self.cached_pages()
        self.assertTrue(partial and partial != set(range(1, 8)))
        self.requested.clear()
        self.crawl()
        self.assertEqual(sorted(self.thread_pages_asked()), sorted(set(range(1, 8)) - partial))

    def test_the_request_safety_limit_is_loud_and_resumable(self):
        with patch.object(crawler_module, "SAFETY_REQUESTS", 3):
            with self.assertLogs("scout.crawler", level="ERROR") as cm:
                _, stats = self.crawl()
        self.assertTrue(any("SAFETY STOP" in m for m in cm.output))
        self.assertEqual(stats["stopped_reason"], "safety limit reached")
        self.assertTrue(self.db.thread_needs_recheck(TID, self.last_post))


class TestFailedPage(FakeForum):
    def test_a_page_that_cannot_be_fetched_gives_exactly_one_warning(self):
        self.failing = {4}
        with self.assertLogs("scout.crawler", level="WARNING") as cm:
            _, stats = self.crawl()
        self.assertEqual(stats["threads_incomplete"], 1)
        self.assertEqual(stats["failed_pages"], [{"thread_id": TID, "title": "OUPL X - Week 1",
                                                   "url": self.page_url(1), "pages": [4]}])
        self.assertEqual([m for m in cm.output if "incomplete" in m].__len__(), 1)
        lines = failed_page_lines(stats["failed_pages"])
        self.assertEqual(len(lines), 1)
        self.assertIn("page(s) 4 ", lines[0])
        self.assertIn(TID, lines[0])
        self.assertTrue(self.db.thread_needs_recheck(TID, self.last_post))   # tried again next time
        self.assertEqual(self.cached_pages(), {1, 2, 3, 5, 6, 7})

    def test_the_next_scout_fetches_only_the_page_that_failed(self):
        self.failing = {4}
        self.crawl()
        self.failing, _ = set(), self.requested.clear()
        _, stats = self.crawl()
        self.assertEqual(sorted(self.thread_pages_asked()), [4])
        self.assertEqual(stats["failed_pages"], [])


if __name__ == "__main__":
    unittest.main()
