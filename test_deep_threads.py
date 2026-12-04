"""Deep thread reading: threads matching --thread-include (or any run with an explicit --max-thread-pages N) read up to
15 pages with the LAST pages always included, and a stored thread is read again when a post is newer than its last
check or a planned page was never cached. Fake pages only: no network."""

import test_support  # noqa: F401  (installs the stdin guard)
import os
import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

from crawler import SmogonCrawler, plan_deep_pages, thread_total_pages
from db import ScoutingDB
from test_crawler import make_subforum_page_html

TID = "3790624"
BASE = f"https://www.smogon.com/forums/threads/{TID}"
LISTING_URL = "/forums/forums/tournament.475/"


def page_html(total, current=1):
    nums = "".join(f'<li class="pageNav-page"><a href="/forums/threads/{TID}/page-{i}">{i}</a></li>'
                   for i in range(1, total + 1))
    return (f'<html><body><div class="pageNav"><ul class="pageNav-main">{nums}</ul></div>'
            "<div class='message-inner'><div class='message-cell message-cell--user'><a class='username'>P</a></div>"
            f"<time data-timestamp='2000'>D</time><div class='bbWrapper'>page {current}</div></div></body></html>")


class TestPlan(unittest.TestCase):
    def test_total_pages_from_the_nav(self):
        self.assertEqual(thread_total_pages(page_html(9)), 9)
        self.assertEqual(thread_total_pages("<html></html>"), 1)
        self.assertEqual(thread_total_pages(""), 1)

    def test_plan_reads_everything_up_to_the_cap_and_always_the_last_pages(self):
        self.assertEqual(plan_deep_pages(9, 15), list(range(1, 10)))
        self.assertEqual(plan_deep_pages(1, 15), [1])
        plan = plan_deep_pages(40, 15)
        self.assertEqual(len(plan), 15)
        self.assertEqual(plan[-5:], [36, 37, 38, 39, 40])
        self.assertEqual(plan[:10], list(range(1, 11)))
        self.assertEqual(plan_deep_pages(40, 5), [1, 37, 38, 39, 40])  # tiny cap: page 1 + the tail, still only `cap` pages


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = ScoutingDB(os.path.join(self.tmp.name, "t.db"))
        self.requested = []

    def seed(self, cached_pages, total, checked_days_ago_from_post=0, post_ts=1_795_000_000, stored_last_post=None):
        """Pages 1..cached_pages cached (nav says `total` pages). The thread was last checked `post_ts - X`."""
        for i in range(1, cached_pages + 1):
            url = BASE + "/" if i == 1 else f"{BASE}/page-{i}"
            self.db.save_cached_page(url, page_html(total, i), 200)
        checked = datetime.fromtimestamp(post_ts - checked_days_ago_from_post * 86400, timezone.utc).isoformat()
        with self.db.get_connection() as c:
            c.execute("INSERT OR REPLACE INTO threads (thread_id,title,url,last_post_date,last_checked_at) VALUES (?,?,?,?,?)",
                      (TID, "SS World Cup I - Pools", BASE + "/", stored_last_post or post_ts, checked))
            c.commit()

    def crawl(self, live_total, post_ts=1_795_000_000, patterns=("world cup i - pools",), title="SS World Cup I - Pools",
              **kw):
        listing = make_subforum_page_html([(TID, title, post_ts)])

        def fake_get(url, *a, **k):
            self.requested.append(url)
            r = MagicMock()
            r.status_code = 200
            r.raise_for_status = MagicMock()
            m = re.search(r"/page-(\d+)", url)
            r.text = listing if "tournament.475" in url else page_html(live_total, int(m.group(1)) if m else 1)
            return r

        with patch("crawler.time.sleep"), patch("crawler.requests.Session.get", side_effect=fake_get):
            crawler = SmogonCrawler(db=self.db, delay=0.0, **({"max_thread_pages": kw["max_pages"]} if "max_pages" in kw else {}))
            crawler.robots_checker.loaded = True
            crawler.deep_patterns = [re.compile(p, re.I) for p in patterns]
            return crawler.crawl_subforum(LISTING_URL, no_format_filter="target_format" not in kw, target_format=kw.get("target_format"),
                                          **({"max_thread_pages": kw["max_pages"]} if "max_pages" in kw else {}))

    def pages_asked(self):
        out = set()
        for u in self.requested:
            if "tournament.475" in u:
                continue
            m = re.search(r"/page-(\d+)", u)
            out.add(int(m.group(1)) if m else 1)
        return out


class TestPoolsCase(Case):
    def test_pools_pages_6_to_9_are_fetched_and_the_stale_last_cached_page_again(self):
        # 9-page thread, pages 1-5 cached when it had 5-6 pages; a newer post (listing) than the last check
        self.seed(cached_pages=5, total=9, checked_days_ago_from_post=3, stored_last_post=1_795_000_000 - 4 * 86400)
        stats = self.crawl(live_total=9)
        self.assertEqual(self.pages_asked(), {1, 5, 6, 7, 8, 9})  # page 1 (current count), page 5 (had grown), the new ones
        self.assertEqual(stats["threads_crawled"], 1)
        self.assertFalse(stats.get("truncated_threads"))
        for i in (6, 7, 8, 9):
            self.assertIsNotNone(self.db.get_cached_page(f"{BASE}/page-{i}"))

    def test_fresh_thread_with_uncached_planned_pages_is_read_again_without_a_newer_post(self):
        self.seed(cached_pages=5, total=9, checked_days_ago_from_post=-1)  # checked AFTER the last post; truncated by the old cap
        stats = self.crawl(live_total=9)
        self.assertEqual(stats["threads_crawled"], 1)
        self.assertEqual(stats.get("threads_deep_refetch"), 1)
        self.assertEqual(self.pages_asked(), {6, 7, 8, 9})  # nothing cached is requested again

    def test_complete_fresh_deep_thread_is_not_read_again(self):
        self.seed(cached_pages=9, total=9, checked_days_ago_from_post=-1)
        stats = self.crawl(live_total=9)
        self.assertEqual((stats["threads_crawled"], stats["threads_skipped_unchanged"]), (0, 1))
        self.assertEqual(self.pages_asked(), set())

    def test_week_6_gains_a_page_2(self):
        self.seed(cached_pages=1, total=1, checked_days_ago_from_post=2, stored_last_post=1_795_000_000 - 3 * 86400)
        self.crawl(live_total=2, title="OUPL X - Week 6", patterns=("oupl x - week",))
        self.assertEqual(self.pages_asked(), {1, 2})


class TestStalePageOneCount(Case):
    def test_later_cached_page_showing_more_pages_gets_them_fetched(self):
        # page 1 saved when the thread had 5 pages; page 5 saved later already says 9; no newer post since the check
        self.seed(cached_pages=5, total=5)
        self.db.save_cached_page(f"{BASE}/page-5", page_html(9, 5), 200)
        self.crawl(live_total=9)
        self.assertEqual(self.pages_asked(), {6, 7, 8, 9})


class TestFormatFilter(Case):
    """The gen8ou title filter ("SS OU") must not hide the threads named by --thread-include."""

    def test_included_thread_without_format_words_is_crawled(self):
        self.crawl(2, patterns=(r"oupl x - week \d",), title="OUPL X - Week 7", target_format="gen8ou")
        self.assertEqual(self.pages_asked(), {1, 2})

    def test_other_threads_are_still_filtered_by_format(self):
        self.crawl(2, patterns=(r"oupl x - week \d",), title="OUPL X - Commencement", target_format="gen8ou")
        self.assertEqual(self.pages_asked(), set())


class TestOnlyWhereAsked(Case):
    def test_an_ordinary_thread_keeps_the_default_five_pages(self):
        self.crawl(live_total=9, patterns=("something else",))
        asked = self.pages_asked()
        self.assertLessEqual(len(asked), 5)  # old behaviour: at most the first 5 pages, the last pages are not sought
        self.assertNotIn(9, asked)

    def test_explicit_max_thread_pages_n_is_a_deep_read_with_the_last_pages(self):
        self.crawl(live_total=30, patterns=(), max_pages=8)
        self.assertEqual(self.pages_asked(), {1, 2, 3, 26, 27, 28, 29, 30})  # cap 8 -> head 3 + the last 5

    def test_matching_thread_gets_fifteen_pages(self):
        self.crawl(live_total=30)
        asked = self.pages_asked()
        self.assertEqual(len(asked), 15)
        self.assertTrue({26, 27, 28, 29, 30} <= asked)


if __name__ == "__main__":
    unittest.main()
