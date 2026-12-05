"""A thread whose host pairs the scouted player is read to its last page; other threads keep the 5-page cap."""
import test_support  # noqa: F401  (stdin guard)
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from crawler import PAIRED_THREAD_PAGES, SmogonCrawler
from db import ScoutingDB
from pairing_first import paired_thread_ids

BASE = "https://www.smogon.com/forums/threads/cup-round-one.42/"


def page(n, total, posts):
    arts = "".join(
        f'<article class="message message--post" data-author="{author}" data-content="post-{n}{i}">'
        f'<time datetime="2026-05-17T00:00:00">x</time><div class="message-body">{body}</div></article>'
        for i, (author, body) in enumerate(posts))
    nav = "".join(f'<li class="pageNav-page"><a href="{BASE}page-{i}">{i}</a></li>' for i in range(2, total + 1))
    return f"<html><ul>{nav}</ul>{arts}</html>"


class PairedThreads(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = ScoutingDB(os.path.join(tmp.name, "p.db"))

    def crawl(self, host_body, player_ids=("tada",), total=16, chat="gl"):
        pages = {BASE: page(1, total, [("host", host_body), ("fan", chat)])}
        pages.update({f"{BASE}page-{i}": page(i, total, [("someone", f"post on page {i}")])
                      for i in range(2, total + 1)})
        for url, html in pages.items():
            self.db.save_cached_page(url.rstrip("/") if "page-" in url else url, html)
        crawler = SmogonCrawler(db=self.db, max_requests=0)
        crawler.player_ids = set(player_ids)
        return crawler, crawler.crawl_thread(BASE, thread_title="Cup - Round One", thread_id="42", last_post_date=10)

    def pages_read(self, posts):
        return sorted({int(p["post_id"].split("-")[1][:-1]) for p in posts})

    def test_host_pairing_the_player_reads_every_page(self):
        _, posts = self.crawl("[EUR] tada vs. dijago fag zunego [OCE]")
        self.assertEqual(self.pages_read(posts), list(range(1, 17)))

    def test_other_threads_and_other_peoples_lines_keep_five_pages(self):
        for host_body, chat in (("alpha vs beta", "gl"), ("alpha vs beta", "i think tada vs beta")):
            _, posts = self.crawl(host_body, chat=chat)
            self.assertEqual(self.pages_read(posts), [1, 2, 3, 4, 5])
        _, posts = self.crawl("tada vs beta", player_ids=())
        self.assertEqual(self.pages_read(posts), [1, 2, 3, 4, 5])

    def test_an_unchanged_stored_thread_with_unread_pages_is_read_again(self):
        _, posts = self.crawl("tada vs beta", player_ids=())  # read the old way: 5 pages, marked checked
        self.assertFalse(self.db.thread_needs_recheck("42", 10))
        ids = paired_thread_ids(self.db.get_all_posts(), {"tada"})
        self.assertEqual(ids, {"42"})
        crawler = SmogonCrawler(db=self.db, max_requests=0)
        crawler.paired_thread_ids = ids
        cap = crawler._deep_cap("Cup - Round One", 5, "42")
        self.assertEqual(cap, PAIRED_THREAD_PAGES)
        self.assertFalse(crawler._deep_gap("42", BASE, 10, cap))  # every page cached: nothing to do
        with mock.patch.object(self.db, "get_cached_page", side_effect=lambda u: None if u.endswith("page-9")
                               else ScoutingDB.get_cached_page(self.db, u)):
            self.assertTrue(crawler._deep_gap("42", BASE, 10, cap))
        self.assertIsNone(crawler._deep_cap("Cup - Round One", 5, "43"))
        self.assertEqual(crawler._deep_cap("Cup - Round One", 3, "42"), 3)  # explicit --max-thread-pages wins


class NoImportCycle(unittest.TestCase):
    def test_matcher_keeps_the_real_round_labels_whatever_is_imported_first(self):
        here = os.path.dirname(os.path.abspath(__file__))
        for first in ("matcher", "crawler", "pipeline", "pairing_first", "db"):
            code = (f"import {first}, matcher, crawler; "
                    "assert matcher.extract_round_label is crawler.extract_round_label")
            done = subprocess.run([sys.executable, "-c", code], cwd=here, capture_output=True, text=True,
                                  stdin=subprocess.DEVNULL, timeout=60)
            self.assertEqual(done.returncode, 0, f"{first}: {done.stderr[-400:]}")


if __name__ == "__main__":
    unittest.main()
