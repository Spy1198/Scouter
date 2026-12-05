"""Speed changes must not change results: each test pins both the answer and the saving."""
import test_support  # noqa: F401  (stdin guard)
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

from db import ScoutingDB
from usage_threads import USAGE_THREAD_IDS_SQL, register


def _temp_db(case):
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    return ScoutingDB(os.path.join(tmp.name, "speed.db"))


class PerThreadUsageCheck(unittest.TestCase):
    def setUp(self):
        self.db = _temp_db(self)
        with sqlite3.connect(self.db.db_path) as conn:
            conn.executemany("INSERT INTO threads VALUES (?, ?, '', 0, NULL)",
                             [(str(i), f"SS OU Cup {i} - Week 1") for i in range(5000)])
            conn.execute("INSERT INTO threads VALUES ('u', 'SPL - Usage Stats', '', 0, NULL)")
        for tid in ("1", "u", "no-thread-row"):
            self.db.save_post(f"p{tid}", tid, "a", "1", "c", [], None, "url", "t")

    def _ids(self, tid):
        return [p["post_id"] for p in self.db.get_posts_for_thread(tid)]

    def test_usage_thread_posts_stay_hidden(self):
        self.assertEqual(self._ids("1"), ["p1"])
        self.assertEqual(self._ids("u"), [])
        self.assertEqual(self._ids("no-thread-row"), ["pno-thread-row"])
        with sqlite3.connect(self.db.db_path) as conn:
            register(conn)
            self.assertEqual([r[0] for r in conn.execute(USAGE_THREAD_IDS_SQL)], ["u"])
        self.db.include_usage_threads = True
        self.assertEqual(self._ids("u"), ["pu"])

    def test_one_thread_does_not_scan_every_title(self):
        steps = []
        real_connect = sqlite3.connect

        def counting_connect(*a, **k):
            conn = real_connect(*a, **k)
            conn.set_progress_handler(lambda: steps.append(1), 1000)
            return conn

        with mock.patch("db.sqlite3.connect", counting_connect):
            self._ids("1")
        self.assertLess(len(steps), 5)  # a scan of 5000 titles takes hundreds of thousands of VM steps


class LogFreeReplayLookup(unittest.TestCase):
    def setUp(self):
        self.db = _temp_db(self)
        self.db.save_replay("gen8ou-1", "gen8ou", 1700000000, ["A", "[X] B"], "A", {"log": "x" * 1000})

    def test_same_answer_as_get_replay_and_one_read_for_many_lookups(self):
        from alt_forum_evidence import _raw_uploadtime
        from auto_alts import _get_replay
        full = self.db.get_replay("gen8ou-1")
        full.pop("log_data")
        meta = self.db.get_replay_meta("gen8ou-1")
        self.assertEqual(meta, {k: full[k] for k in meta})
        self.assertIsNone(self.db.get_replay_meta("GEN8OU-1"))  # exact id, as get_replay
        with mock.patch.object(self.db, "get_replay", side_effect=AssertionError("log read")):
            with mock.patch.object(self.db, "get_connection", side_effect=AssertionError("second read")):
                for rid in ("gen8ou-1", "smogtours-gen8ou-1"):
                    self.assertEqual(_get_replay(self.db, rid)["players"], ["A", "[X] B"])
                    self.assertEqual(_raw_uploadtime(self.db, rid), 1700000000)
                self.assertIsNone(_get_replay(self.db, "gen8ou-2"))

    def test_a_replay_saved_later_is_seen(self):
        self.assertIsNone(self.db.get_replay_meta("gen8ou-2"))
        self.db.save_replay("gen8ou-2", "gen8ou", 5, ["C", "D"], "D", {})
        self.assertEqual(self.db.get_replay_meta("gen8ou-2")["winner"], "D")


class PairingParsing(unittest.TestCase):
    TEXT = "Round 1\n[AF] Alpha (alt one) vs. Beta\nGamma V. Delta - Sunday\nBye 1 vs Epsilon\nA vs B | C vs D; E vs F"

    def setUp(self):
        import matcher
        self.matcher = matcher
        matcher._parse_pairings.cache_clear()

    def test_same_pairings_every_time_and_callers_get_their_own_lists(self):
        first = self.matcher.extract_pairings_from_text(self.TEXT)
        self.assertEqual([(a[-1], b[0]) for a, b, _ in first],
                         [("alt one", "Beta"), ("Gamma", "Delta"), ("A", "B"), ("C", "D"), ("E", "F")])
        first[0][0].append("changed by a caller")
        again = self.matcher.extract_pairings_from_text(self.TEXT)
        self.assertNotIn("changed by a caller", again[0][0])
        self.assertEqual(self.matcher._parse_pairings.cache_info().misses, 1)

    def test_text_without_vs_is_not_parsed_at_all(self):
        for text in ("", None, "no pairing here", "versus every v1 vsomething", "vs at the start"):
            self.assertEqual(self.matcher.extract_pairings_from_text(text), [])
        self.assertEqual(self.matcher._parse_pairings.cache_info().misses, 0)

    def test_non_breaking_spaces_and_line_breaks_around_vs_still_count(self):
        self.assertEqual(len(self.matcher.extract_pairings_from_text("One\u00a0vs\u202fTwo")), 1)


class OpponentAdmission(unittest.TestCase):
    def test_same_authors_as_checking_every_pairing_per_post(self):
        from pipeline import opponents_in_pairings, to_id
        names = ["Tada", "tada alt", "Bo", "Cy", "Dee", "???", ""]
        pairings = [([a], [b, c], "line") for a in names for b in names[1:4] for c in names[4:]]
        known = {"tada"}

        def old_rule(author_id, some):
            for p1, p2, _ in some:
                s1 = {to_id(c) for c in p1 if to_id(c)}
                s2 = {to_id(c) for c in p2 if to_id(c)}
                if (bool(s1 & known) and author_id in s2) or (bool(s2 & known) and author_id in s1):
                    return True
            return False

        for some in (pairings, pairings[:5], pairings[40:], []):
            admitted = opponents_in_pairings(some, known)
            for author in {to_id(n) for n in names} - {""}:
                self.assertEqual(author in admitted, old_rule(author, some), author)


class ListingPageParsedOnce(unittest.TestCase):
    HTML = (
        '<div class="structItem structItem--thread js-threadListItem-7">'
        '<div class="structItem-title"><a href="/forums/threads/cup.7/">SS OU Cup</a></div>'
        '<div class="structItem-cell structItem-cell--meta"><dl class="pairs"><dt>Replies</dt><dd>12</dd></dl></div>'
        '<div class="structItem-cell structItem-cell--latest"><time class="structItem-latestDate" data-time="50">x</time>'
        '</div></div><a class="pageNav-jump pageNav-jump--next" href="/forums/forums/ss.1/page-2">Next</a>')

    def test_threads_replies_and_next_page_share_one_parse(self):
        import crawler
        crawler._listing_soup.cache_clear()
        real = crawler.BeautifulSoup
        with mock.patch("crawler.BeautifulSoup", side_effect=real) as parser:
            first = crawler.extract_threads_from_subforum(self.HTML)
            self.assertEqual([t["thread_id"] for t in first], ["7"])
            self.assertEqual(crawler.extract_reply_counts(self.HTML), {"7": 12})
            self.assertTrue(crawler.extract_subforum_pagination_next(self.HTML).endswith("/ss.1/page-2"))
            self.assertEqual(crawler.extract_threads_from_subforum(self.HTML), first)
        self.assertEqual(parser.call_count, 1)


class ReplayLinkPrefilter(unittest.TestCase):
    def test_every_form_the_regex_accepts_is_still_found(self):
        import re
        from auto_alts import REPLAY_URL_REGEX, _extract_all_post_replay_ids, _may_link_replay
        for text in ("see replay.pokemonshowdown.com/gen8ou-1", "HTTPS://Replay.PokemonShowdown.COM/gen8ou-2",
                     "http://smogtours.psim.us/smogtours-gen8ou-3", "SMOGTOURS.PSIM.U\u017f/gen8ou-4"):
            self.assertTrue(_may_link_replay(text), text)
            self.assertEqual(_extract_all_post_replay_ids({"text_raw": text}),
                             re.findall(REPLAY_URL_REGEX, text, re.IGNORECASE))

    def test_text_without_a_link_skips_the_regex(self):
        from auto_alts import _extract_all_post_replay_ids
        with mock.patch("auto_alts.re.finditer", side_effect=AssertionError("regex run")):
            self.assertEqual(_extract_all_post_replay_ids({"text_raw": "gg wp", "content": "won / lost"}), [])


if __name__ == "__main__":
    unittest.main()
