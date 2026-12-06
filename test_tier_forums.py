"""Tier forums (PU, UU, ...) hold their tournaments next to discussion threads: they are crawled for their own
format, and only their "Tournament"-prefixed threads are read. Fake pages, no network."""
import test_support  # noqa: F401  (stdin guard)
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import crawler as crawler_module
from crawler import SmogonCrawler, extract_threads_from_subforum, is_tournament_prefix
from db import ScoutingDB
from pipeline import get_candidate_subforums
from subforum_filter import TIER_FORUM_IDS, filter_candidates

LISTING = "/forums/forums/pu.814/"
POOLS, SAMPLE, USAGE = "3791703", "3719989", "3791999"


def item(tid, title, prefix, ts=1_795_000_000):
    label = f'<a href="/forums/forums/pu.814/?prefix_id=1" class="labelLink"><span class="label">{prefix}</span></a>' if prefix else ""
    return (f'<div class="structItem structItem--thread js-threadListItem-{tid}"><div class="structItem-cell structItem-cell--main">'
            f'<div class="structItem-title">{label}<a href="/forums/threads/t.{tid}/" data-xf-init="preview-tooltip">{title}</a></div></div>'
            f'<div class="structItem-cell structItem-cell--latest"><time class="structItem-latestDate" data-timestamp="{ts}">x</time></div></div>')


LISTING_HTML = ("<html><body>" + item(POOLS, "PUWC VII - Pools", "Tournament") + item(SAMPLE, "SV PU Sample Teams", "Resource")
                + item(USAGE, "Weekly chatter", "") + "</body></html>")
THREAD_HTML = ('<html><body><article class="message message--post" data-content="post-1"><time datetime="2026-11-29T00:00:00">x</time>'
               '<div class="message-body">gg</div></article></body></html>')


class Parsing(unittest.TestCase):
    def test_the_listing_gives_each_threads_prefix(self):
        threads = extract_threads_from_subforum(LISTING_HTML)
        self.assertEqual([(t["thread_id"], t["prefix"]) for t in threads],
                         [(POOLS, "Tournament"), (SAMPLE, "Resource"), (USAGE, "")])
        self.assertTrue(is_tournament_prefix(" tournament "))
        self.assertFalse(is_tournament_prefix(""))


class Scope(unittest.TestCase):
    def test_the_tier_forums_are_candidates_without_subforums_json_and_filtered_by_format(self):
        candidates = get_candidate_subforums()                              # the default list
        ids = {c["id"] for c in candidates}
        self.assertTrue(TIER_FORUM_IDS <= ids)
        kept, skipped = filter_candidates(candidates, "gen7pu", 2026)
        kept_ids = {c["id"] for c in kept}
        self.assertIn("814", kept_ids)                                     # the PU forum, for a PU format
        self.assertEqual(TIER_FORUM_IDS & kept_ids, {"814"})               # not UU, RU, Ubers, ...
        self.assertTrue(any(s["id"] == "752" and "tier forum" in s["reason"] for s in skipped))
        kept_ou = {c["id"] for c in filter_candidates(candidates, "gen9ou", 2026)[0]}
        self.assertFalse(TIER_FORUM_IDS & kept_ou)                         # an OU scout does not read them
        kept_uu = {c["id"] for c in filter_candidates(candidates, "gen9uu", 2026)[0]}
        self.assertEqual(TIER_FORUM_IDS & kept_uu, {"752"})


class Crawl(unittest.TestCase):
    def test_only_the_tournament_threads_of_a_tier_forum_are_read(self):
        requested = []

        def fake_get(url, *a, **k):
            requested.append(url)
            r = MagicMock()
            r.raise_for_status = MagicMock()
            r.status_code = 200
            r.text = LISTING_HTML if "pu.814" in url else THREAD_HTML
            return r
        with tempfile.TemporaryDirectory() as tmp:
            db = ScoutingDB(os.path.join(tmp, "t.db"))
            with patch("crawler.time.sleep"), patch("crawler.requests.Session.get", side_effect=fake_get):
                crawler = SmogonCrawler(db=db, delay=0.0)
                crawler.robots_checker.loaded = True
                stats = crawler.crawl([LISTING], no_format_filter=True)["subforum_details"][0]
            self.assertEqual([u for u in requested if "/threads/" in u], [f"https://www.smogon.com/forums/threads/t.{POOLS}/"])
            self.assertEqual((stats["threads_crawled"], stats["threads_skipped_prefix"]), (1, 2))
            self.assertEqual(len(db.get_posts_for_thread(POOLS)), 1)

    def test_other_subforums_are_not_limited_to_the_tournament_prefix(self):
        requested = []

        def fake_get(url, *a, **k):
            requested.append(url)
            r = MagicMock()
            r.raise_for_status = MagicMock()
            r.status_code = 200
            r.text = LISTING_HTML.replace("pu.814", "tournament.475") if "tournament.475" in url else THREAD_HTML
            return r
        with tempfile.TemporaryDirectory() as tmp:
            db = ScoutingDB(os.path.join(tmp, "t.db"))
            with patch("crawler.time.sleep"), patch("crawler.requests.Session.get", side_effect=fake_get):
                crawler = SmogonCrawler(db=db, delay=0.0)
                crawler.robots_checker.loaded = True
                stats = crawler.crawl(["/forums/forums/tournament.475/"], no_format_filter=True)["subforum_details"][0]
            self.assertEqual(stats["threads_crawled"], 3)


if __name__ == "__main__":
    unittest.main()
