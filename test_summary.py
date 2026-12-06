"""Unit tests for summary.py. Fixture dicts and temp SQLite files only: no network, no scout run."""

import test_support  # noqa: F401  (installs the stdin guard: a test must never block on input())
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

import summary
from scout_runner import RunResult
from summary import (
    DISCORD_LIMIT,
    build_summary,
    escape_text,
    parse_crawl_date,
    read_threads_last_checked,
    summarize,
)

PLUS2 = timezone(timedelta(hours=2))
XLSX = "/srv/Scouter/output/SorRel_gen9ou_20261116_020000.xlsx"  # 02:00 at UTC+2 = 00:00 UTC


def make_results(**overrides):
    res = {
        "target_player": "SorRel",
        "format": "gen9ou",
        "since": "2025-11-16",
        "scouted_alts": ["Me Ember", "SorRel"],
        "stats": {"total_games": 77, "wins": 48, "losses": 29, "ties": 0, "unknown": 0,
                  "unconfirmed_count": 331, "missing_log": 0},
    }
    res.update(overrides)
    return res


def make_run(results=None, problems=(), tier="cold", xlsx_path=XLSX):
    return RunResult(clean=not problems, problems=tuple(problems), tier=tier, job_id="j", exit_code=0,
                     xlsx_path=xlsx_path, results=make_results() if results is None else results)


class TestEscapeText(unittest.TestCase):
    def test_neutralises_mentions_and_markdown(self):
        out = escape_text("@everyone **bold** _it_ `code` ||spoiler|| <@123>")
        self.assertNotIn("@everyone", out)
        self.assertIn("@​everyone", out)
        for ch in "*_`|":
            self.assertNotIn(ch, out.replace("\\" + ch, ""))

    def test_collapses_newlines_and_truncates(self):
        self.assertEqual(escape_text("a\nb\tc"), "a b c")
        out = escape_text("x" * 500, max_len=10)
        self.assertEqual(len(out), 10)
        self.assertTrue(out.endswith("…"))


class TestParseCrawlDate(unittest.TestCase):
    def test_converts_host_local_time_to_utc(self):
        dt = parse_crawl_date(XLSX, local_tz=PLUS2)
        self.assertEqual(dt, datetime(2026, 11, 16, 0, 0, tzinfo=timezone.utc))
        self.assertEqual(dt.utcoffset(), timedelta(0))

    def test_player_names_with_underscores_and_spaces(self):
        dt = parse_crawl_date("output/Wi Fihec_Tuceg_gen9ou_20260102_030405.xlsx", local_tz=timezone.utc)
        self.assertEqual(dt, datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc))

    def test_bad_inputs_give_none(self):
        for bad in [None, "", "output/report.xlsx", "SorRel_gen9ou_20269999_999999.xlsx", "x_20261116_020000.csv"]:
            self.assertIsNone(parse_crawl_date(bad, local_tz=PLUS2), msg=str(bad))

    def test_default_uses_host_timezone_without_error(self):
        self.assertIsNotNone(parse_crawl_date(XLSX))


class TestReadThreadsLastChecked(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "t.db")

    def _make_db(self, rows, create=True):
        conn = sqlite3.connect(self.db)
        if create:
            conn.execute("CREATE TABLE threads (thread_id TEXT PRIMARY KEY, title TEXT, url TEXT, "
                         "last_post_date INTEGER, last_checked_at TIMESTAMP)")
        for i, ts in enumerate(rows):
            conn.execute("INSERT INTO threads VALUES (?, 't', 'u', 0, ?)", (str(i), ts))
        conn.commit()
        conn.close()

    def test_returns_max(self):
        self._make_db(["2026-11-10T01:00:00+00:00", "2026-11-12T19:22:05.615877+00:00", "2026-11-11T00:00:00+00:00"])
        self.assertEqual(read_threads_last_checked(self.db), "2026-11-12T19:22:05.615877+00:00")

    def test_empty_table_gives_none(self):
        self._make_db([])
        self.assertIsNone(read_threads_last_checked(self.db))

    def test_missing_file_gives_none_and_is_not_created(self):
        self.assertIsNone(read_threads_last_checked(self.db))
        self.assertFalse(os.path.exists(self.db))

    def test_missing_table_gives_none(self):
        self._make_db([], create=False)
        self.assertIsNone(read_threads_last_checked(self.db))

    def test_is_read_only(self):
        self._make_db(["2026-11-10T01:00:00+00:00"])
        before = os.path.getmtime(self.db)
        read_threads_last_checked(self.db)
        self.assertEqual(os.path.getmtime(self.db), before)


class TestBuildSummary(unittest.TestCase):
    def test_full_summary_lines(self):
        text = build_summary(make_run(), "2026-11-12T19:22:05.615877+00:00", local_tz=PLUS2)
        lines = text.split("\n")
        self.assertEqual(lines[0], "Scout results for **SorRel** [gen9ou] since 2025-11-16")
        self.assertEqual(lines[1], "Games: 77 (48W / 29L)  |  Unconfirmed: 331")
        self.assertEqual(lines[2], "Alts: Me Ember")
        self.assertEqual(lines[3], "Crawled: 2026-11-16 00:00 UTC  |  Threads last checked (this DB): 2026-11-12 19:22 UTC")
        self.assertEqual(len(lines), 4)  # no warnings on a plain clean run: nothing is missing

    def test_a_clean_run_has_no_completeness_warning(self):
        text = build_summary(make_run(), local_tz=PLUS2)
        for word in ("lower bound", "pages 4 and 6", "page cap", "request cap"):
            self.assertNotIn(word, text)

    def test_a_page_that_could_not_be_fetched_gives_one_warning_naming_thread_and_pages(self):
        res = make_results(failed_pages=[{"thread_id": "3790624", "title": "OUPL X - Week 6", "pages": [4, 6]}])
        warnings = [l for l in build_summary(make_run(res), local_tz=PLUS2).split("\n") if l.startswith("⚠")]
        self.assertEqual(len(warnings), 1)
        self.assertIn("4, 6", warnings[0])
        self.assertIn("3790624", warnings[0])
        self.assertIn("OUPL X - Week 6", warnings[0])

    def test_the_forum_reading_stopping_early_is_still_said(self):
        text = build_summary(make_run(problems=("crawl_capped",)), local_tz=PLUS2)
        self.assertIn("stopped before every thread was read", text)

    def test_ties_unknown_missing_log_shown_only_when_nonzero(self):
        stats = {"total_games": 10, "wins": 5, "losses": 3, "ties": 1, "unknown": 1,
                 "unconfirmed_count": 2, "missing_log": 4}
        text = build_summary(make_run(make_results(stats=stats)), local_tz=PLUS2)
        self.assertIn("Games: 10 (5W / 3L / 1T / 1 unknown)  |  Unconfirmed: 2", text)
        self.assertIn("Replays with no log available: 4", text)
        plain = build_summary(make_run(), local_tz=PLUS2)
        self.assertNotIn("/ 0T", plain)
        self.assertNotIn("no log available", plain)

    def test_alts_exclude_primary_in_string_and_dict_forms(self):
        alts = [{"name": "SorRel", "source": "primary"}, {"name": "Me Ember", "source": "user"},
                {"name": "sor rel", "source": "inferred"}, "SorRel"]
        text = build_summary(make_run(make_results(scouted_alts=alts)), local_tz=PLUS2)
        self.assertIn("Alts: Me Ember", text)
        self.assertNotIn("Alts: SorRel", text)

    def test_no_alts(self):
        text = build_summary(make_run(make_results(scouted_alts=["SorRel"])), local_tz=PLUS2)
        self.assertIn("Alts: none found", text)

    def test_many_alts_capped(self):
        alts = [f"alt{i}" for i in range(8)]
        text = build_summary(make_run(make_results(scouted_alts=alts)), local_tz=PLUS2)
        self.assertIn("alt4", text)
        self.assertNotIn("alt5", text)
        self.assertIn("(+3 more)", text)

    def test_unknown_crawl_date_and_thread_freshness(self):
        text = build_summary(make_run(xlsx_path=None), None, local_tz=PLUS2)
        self.assertIn("Crawled: unknown  |  Threads last checked (this DB): unknown", text)

    def test_naive_last_checked_is_treated_as_utc_and_garbage_is_escaped(self):
        self.assertIn("2026-11-12 19:22 UTC", build_summary(make_run(), "2026-11-12 19:22:05", local_tz=PLUS2))
        text = build_summary(make_run(), "@everyone not a date", local_tz=PLUS2)
        self.assertNotIn("@everyone", text)

    def test_truncated_threads_line(self):
        res = make_results(truncated_threads=[{"thread_id": "1"}, {"thread_id": "2"}, {"thread_id": "3"}])
        text = build_summary(make_run(res), local_tz=PLUS2)
        self.assertIn("3 thread(s) are longer than the safety limit of pages", text)
        self.assertNotIn("safety limit of pages", build_summary(make_run(), local_tz=PLUS2))

    def test_skipped_fetch_warning(self):
        text = build_summary(make_run(problems=("skipped_fetch",)), local_tz=PLUS2)
        self.assertIn("Replay logs were not fetched", text)
        self.assertIn("lower bound", text)
        self.assertNotIn("Replay logs were not fetched", build_summary(make_run(), local_tz=PLUS2))

    def test_truncated_replay_fetch_warning(self):
        rft = {"missing": 300, "cap": 200, "unfetched": 100}
        text = build_summary(make_run(make_results(replay_fetch_truncated=rft), problems=("truncated",)),
                             local_tz=PLUS2)
        self.assertIn("truncated to the cap: fetched 200 of 300 missing logs, 100 left unfetched", text)
        self.assertIn("run /scout for this player again", text)
        self.assertNotIn("truncated to the cap", build_summary(make_run(), local_tz=PLUS2))

    def test_cached_run_note(self):
        self.assertIn("Refreshed from cached data", build_summary(make_run(tier="cached"), local_tz=PLUS2))
        self.assertNotIn("cached data", build_summary(make_run(tier="cold"), local_tz=PLUS2))

    def test_all_warnings_together_stay_within_discord_limit(self):
        res = make_results(
            scouted_alts=[("@everyone **" + "x" * 200) for _ in range(20)],
            truncated_threads=[{"thread_id": str(i)} for i in range(50)],
            replay_fetch_truncated={"missing": 300, "cap": 200, "unfetched": 100},
        )
        text = build_summary(make_run(res, problems=("skipped_fetch", "truncated"), tier="cached"),
                             "2026-11-12T19:22:05+00:00", local_tz=PLUS2)
        self.assertLessEqual(len(text), DISCORD_LIMIT)
        self.assertNotIn("@everyone", text)
        self.assertIn("Replay logs were not fetched", text)
        self.assertIn("truncated to the cap", text)
        self.assertIn("cached data", text)

    def test_untrusted_alt_names_are_escaped(self):
        text = build_summary(make_run(make_results(scouted_alts=["@everyone", "**x**"])), local_tz=PLUS2)
        self.assertNotIn("@everyone", text)
        self.assertNotIn("**x**", text)

    def test_missing_results_raises(self):
        run = RunResult(clean=False, problems=("no_output_json",), tier="cold", job_id="j", exit_code=0,
                        xlsx_path=None, results=None)
        with self.assertRaises(ValueError):
            build_summary(run)


class TestSummarize(unittest.TestCase):
    def test_reads_db_after_exit_and_builds(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "t.db")
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE threads (thread_id TEXT, title TEXT, url TEXT, last_post_date INTEGER, "
                         "last_checked_at TIMESTAMP)")
            conn.execute("INSERT INTO threads VALUES ('1','t','u',0,'2026-11-14T08:30:00+00:00')")
            conn.commit()
            conn.close()
            text = summarize(make_run(), db, local_tz=PLUS2)
        self.assertIn("Threads last checked (this DB): 2026-11-14 08:30 UTC", text)

    def test_missing_db_still_summarises(self):
        text = summarize(make_run(), "/nonexistent/path/scout.db", local_tz=PLUS2)
        self.assertIn("Threads last checked (this DB): unknown", text)


if __name__ == "__main__":
    unittest.main()
