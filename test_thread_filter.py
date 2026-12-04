"""--thread-include: only confirmed games whose source thread title matches are kept; stats, W-L-T, alt report and
Excel input come from the kept games; unconfirmed games are not filtered; kept games get a week label.
No network, temp DBs only."""

import test_support  # noqa: F401  (installs the stdin guard)
import io
import os
import sys
import tempfile
import unittest
import unittest.mock
from contextlib import redirect_stdout

import scout
import thread_filter as tf
from db import ScoutingDB
from pipeline import run_pipeline
from scout_runner import build_argv
from test_pipeline import _make_mock_replay_log
from test_scout_runner import make_request

URL = "https://replay.pokemonshowdown.com/"
TARGET = "SorRel"
T_W1, T_W3, T_STATS, T_POOLS, T_OTHER = "t1", "t3", "t9", "t5", "t7"
TITLES = {T_W1: "OUPL X - Week 1", T_W3: "OUPL X - Week 3", T_STATS: "OUPL X - Replays Roundup",
          T_POOLS: "SS World Cup I - Pools", T_OTHER: "Some Other Tournament - Round 1"}
# (replay id, thread, opponent, winner is target)
GAMES = [("gen8ou-1", T_W1, "Alice", True), ("gen8ou-2", T_STATS, "Bob", False), ("gen8ou-3", T_POOLS, "Cara", True),
         ("gen8ou-4", T_OTHER, "Dan", True)]


def build_db(tmp):
    db = ScoutingDB(os.path.join(tmp, "t.db"))
    for tid, title in TITLES.items():
        db.save_thread(tid, title, f"https://x/{tid}", 1776000000)
    for i, (rid, tid, opp, won) in enumerate(GAMES):
        winner = TARGET if won else opp
        db.save_replay(rid, "gen8ou", 1776000000 + i, [TARGET, opp], winner, _make_mock_replay_log(TARGET, opp, winner=winner))
        db.save_post(f"p{i}", tid, TARGET, "2026-11-0%d" % (i + 1), f"gg vs {opp} {URL}{rid}", [URL + rid],
                     None, None, f"{TARGET} vs {opp}\n{URL}{rid}")
    # pairing threads: Bob is a Week 3 opponent (his game is posted in the usage-stats thread), Alice Week 1
    db.save_post("w1", T_W1, "Host", "2026-11-01", "Pairings", [], None, None, f"{TARGET} vs Alice")
    db.save_post("w3", T_W3, "Host", "2026-11-15", "Pairings", [], None, None, f"{TARGET} vs Bob\nFoo vs Bar")
    return db


def run(db, **kw):
    return run_pipeline(player=TARGET, format_tier="gen8ou", db=db, auto_confirm=True,
                        search_fetcher=lambda **k: [], log_fetcher=lambda *a, **k: {}, **kw)


class TestPureFunctions(unittest.TestCase):
    def test_patterns_are_case_insensitive_and_search(self):
        pats = tf.compile_patterns(["oupl x - (week \\d|replays)", "pools"])
        self.assertTrue(tf.title_matches("OUPL X - Week 3", pats))
        self.assertTrue(tf.title_matches("SS World Cup I - Pools", pats))
        self.assertFalse(tf.title_matches("OUPL IX - Week 3", pats))
        self.assertFalse(tf.title_matches(None, pats))
        self.assertFalse(tf.title_matches("", pats))

    def test_regex_commas_are_kept_and_bad_regex_is_an_error(self):
        self.assertEqual([p.pattern for p in tf.compile_patterns(["a{1,2}b", "  "])], ["a{1,2}b"])
        with self.assertRaises(ValueError):
            tf.compile_patterns(["(unclosed"])

    def test_filter_counts_per_thread_and_drops_untitled(self):
        games = [{"thread_title": "A - Week 1"}, {"thread_title": "A - Week 1"}, {"thread_title": "B"}, {}]
        kept, info = tf.filter_confirmed(games, tf.compile_patterns(["week"]), unconfirmed_count=7)
        self.assertEqual(len(kept), 2)
        self.assertEqual((info["kept"], info["dropped"], info["unconfirmed_unfiltered"]), (2, 2, 7))
        rows = {t["title"]: (t["kept"], t["dropped"]) for t in info["threads"]}
        self.assertEqual(rows, {"A - Week 1": (2, 0), "B": (0, 1), tf.NO_TITLE: (0, 1)})

    def test_week_from_title_and_labels(self):
        self.assertEqual(tf.week_from_title("OUPL X - Week 12"), 12)
        self.assertIsNone(tf.week_from_title("OUPL X - Replays Roundup"))
        kept = [{"thread_title": "OUPL X - Week 2", "opponent": "Zed"},
                {"thread_title": "OUPL X - Replays", "opponent": "Bob"},
                {"thread_title": "OUPL X - Replays", "opponent": "Rematch"},
                {"thread_title": "OUPL X - Replays", "opponent": "Nobody"}]
        pairs = {3: [({"sorrel"}, {"bob"}), ({"rematch"}, {"sorrel"})], 5: [({"sorrel"}, {"rematch"})],
                 4: [({"foo"}, {"bob"})]}  # week 4 names Bob but not next to the target
        tf.label_weeks(kept, pairs, {"sorrel"})
        self.assertEqual([m["week"] for m in kept], ["Week 2", "Week 3", "Week 3/5", "?"])

    def test_a_replay_linked_from_a_week_thread_wins_over_opponent_names(self):
        titles = {"w5": "OUPL X - Week 5", "u": "OUPL X - Replays Roundup"}
        posts = [{"thread_id": "w5", "replay_links": [URL + "smogtours-gen8ou-9?x=1"]},
                 {"thread_id": "u", "replay_links": [URL + "smogtours-gen8ou-8"]}]
        rw = tf.build_replay_weeks(posts, lambda t: titles[t])
        self.assertEqual(rw, {"smogtours-gen8ou-9": {5}})
        kept = [{"thread_title": "OUPL X - Replays Roundup", "opponent": "Hark", "replay_id": "smogtours-gen8ou-9"},
                {"thread_title": "OUPL X - Replays Roundup", "opponent": "Hark", "replay_id": "smogtours-gen8ou-8"}]
        tf.label_weeks(kept, {2: [({"sorrel"}, {"hark"})]}, {"sorrel"}, rw)
        self.assertEqual([m["week"] for m in kept], ["Week 5", "Week 2"])  # unlinked one falls back to the pairing

    def test_filter_lines_say_unconfirmed_is_untouched(self):
        res = {"thread_filter": {"patterns": ["x"], "kept": 1, "dropped": 2, "unconfirmed_unfiltered": 4,
                                 "threads": [{"title": "T", "kept": 1, "dropped": 2}]},
               "confirmed": [{"week": "Week 1", "result": "WIN", "opponent": "A", "thread_title": "T"}]}
        text = "\n".join(tf.filter_lines(res))
        self.assertIn("kept 1 of 3", text)
        self.assertIn("Unconfirmed games are NOT filtered (4 unconfirmed", text)
        self.assertIn("Week 1: WIN vs A", text)
        self.assertEqual(tf.filter_lines({}), [])


class TestContainedOpponentName(unittest.TestCase):
    def test_variants_and_unique_key(self):
        from matcher import contained_pairing_key, opponent_name_variants
        self.assertEqual(opponent_name_variants("[PT] Bob"), [])  # one word: exact matching only
        self.assertEqual(contained_pairing_key("Seni SIB", ["sib", "xx"]), "sib")
        self.assertIsNone(contained_pairing_key("Seni SIB", ["sib", "seni"]))  # ambiguous: stay unlabeled
        self.assertIsNone(contained_pairing_key("Seni SIB", ["wa"]))
        self.assertEqual(opponent_name_variants("Elastic web"), ["elastic", "web", "eweb"])
        self.assertEqual(contained_pairing_key("Elastic web", ["eweb"]), "eweb")
        self.assertEqual(opponent_name_variants("Seni SIB"), ["seni", "sib", "ssib"])

    def test_pairing_sib_labels_the_seni_sib_game(self):
        from matcher import MatchClassifier
        from test_matcher import _make_parsed_replay
        c = MatchClassifier(TARGET)
        c.process_search_replays([{"id": "smogtours-gen8ou-992229", "players": [TARGET, "Seni SIB"], "uploadtime": 1775000500}],
                                 log_provider={"smogtours-gen8ou-992229": _make_parsed_replay(
                                     "smogtours-gen8ou-992229", TARGET, "Seni SIB", TARGET, uploadtime=1775000500)})
        post = {"post_id": "p1", "thread_id": "pools", "thread_title": "SS World Cup I - Pools", "author": "Host",
                "content": "- SorRel vs SIB", "text_raw": "- SorRel vs SIB", "date": 1775000000, "round_label": "Pools",
                "post_url": "https://www.smogon.com/forums/posts/1/"}
        c.label_pairing_matches([post])
        m = c.get_confirmed_matches()[0]
        self.assertEqual((m["thread_title"], m["link_type"]), ("SS World Cup I - Pools", "pairing"))

    def test_week_label_falls_back_to_contained_name(self):
        kept = [{"thread_title": "OUPL X - Replays", "opponent": "Seni SIB", "replay_id": "r"}]
        tf.label_weeks(kept, {4: [({"sorrel"}, {"sib"})]}, {"sorrel"})
        self.assertEqual(kept[0]["week"], "Week 4")


class TestPipeline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = build_db(self.tmp.name)

    def test_without_the_flag_every_game_is_kept(self):
        res = run(self.db)
        self.assertEqual(res["stats"]["total_games"], 4)
        self.assertNotIn("thread_filter", res)

    def test_kept_games_drive_stats_alt_report_names_and_weeks(self):
        res = run(self.db, thread_include=["OUPL X - (Week \\d|Replays Roundup)", "world cup i - (pools|quarter)"])
        self.assertEqual({m["replay_id"] for m in res["confirmed"]}, {"gen8ou-1", "gen8ou-2", "gen8ou-3"})
        s = res["stats"]
        self.assertEqual((s["total_games"], s["confirmed_count"], s["wins"], s["losses"], s["ties"]), (3, 3, 2, 1, 0))
        self.assertEqual(s["total_replays"], 3 + s["unconfirmed_count"])
        self.assertEqual(sum(r["games"] for r in res["alt_report"]), 3)
        self.assertEqual(res["showdown_names_used"], [TARGET])
        per = {t["title"]: (t["kept"], t["dropped"]) for t in res["thread_filter"]["threads"]}
        self.assertEqual(per["Some Other Tournament - Round 1"], (0, 1))
        self.assertEqual(per["OUPL X - Replays Roundup"], (1, 0))
        weeks = {m["replay_id"]: m["week"] for m in res["confirmed"]}
        self.assertEqual(weeks["gen8ou-1"], "Week 1")  # own thread title
        self.assertEqual(weeks["gen8ou-2"], "Week 3")  # via the Week 3 pairing "SorRel vs Bob"
        self.assertEqual(weeks["gen8ou-3"], "?")

    def test_unconfirmed_games_are_not_filtered(self):
        unfiltered = run(self.db)
        filtered = run(self.db, thread_include=["no such thread"])
        self.assertEqual(filtered["stats"]["total_games"], 0)
        self.assertEqual(filtered["stats"]["unconfirmed_count"], unfiltered["stats"]["unconfirmed_count"])
        self.assertEqual(filtered["unconfirmed"], unfiltered["unconfirmed"])

    def test_excel_input_is_the_kept_games(self):
        from excel_writer import build_workbook
        import openpyxl
        res = run(self.db, thread_include=["pools"])
        path = build_workbook(res, out_dir=self.tmp.name)
        wb = openpyxl.load_workbook(path)
        text = " ".join(str(c.value) for ws in wb for row in ws.iter_rows() for c in row if c.value is not None)
        self.assertIn("gen8ou-3", text)
        for gone in ("gen8ou-1", "gen8ou-2", "gen8ou-4"):
            self.assertNotIn(gone + " ", text + " ")
            self.assertNotIn("/" + gone, text)


class TestPlumbing(unittest.TestCase):
    def test_build_argv_passes_each_regex_unsplit(self):
        argv = build_argv(make_request(), "/tmp/j.json", "cold", python="PY", thread_include=["a{1,2}", "Week \\d"])
        self.assertIn("--thread-include=a{1,2}", argv)
        self.assertIn("--thread-include=Week \\d", argv)
        self.assertFalse([a for a in build_argv(make_request(), "/tmp/j.json", "cold") if "thread-include" in a])

    def test_scout_py_flag_is_repeatable(self):
        old = sys.argv
        sys.argv = ["scout.py", "--player=X", "--thread-include", "a,b", "--thread-include=c"]
        try:
            args = scout.parse_args()
        finally:
            sys.argv = old
        self.assertEqual(args.thread_include, ["a,b", "c"])

    def test_scout_cli_forwards_and_validates(self):
        from test_scout_cli import CliCase, FakeRunner, res

        class T(CliCase):
            def runTest(self):
                pass
        t = T()
        t.setUp()
        try:
            runner = FakeRunner([res([], games=3)])
            t.run_cli(runner, "--thread-include", "OUPL X - Week \\d", "--thread-include", "pools")
            self.assertEqual(runner.calls[0]["thread_include"], ["OUPL X - Week \\d", "pools"])
            runner2 = FakeRunner([res([], games=3)])
            t.run_cli(runner2)
            self.assertNotIn("thread_include", runner2.calls[0])
            with self.assertRaises(SystemExit), redirect_stdout(io.StringIO()), \
                    unittest.mock.patch("sys.stderr", io.StringIO()):
                t.run_cli(FakeRunner([res([], games=3)]), "--thread-include", "(bad")
        finally:
            t.tmp.cleanup()


class TestOfflineRun(unittest.TestCase):
    def test_max_requests_zero_never_calls_the_showdown_search(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = build_db(tmp)
            with unittest.mock.patch("pipeline.fetch_replay_search", side_effect=AssertionError("network!")), \
                    unittest.mock.patch("requests.get", side_effect=AssertionError("network!")):
                res = run_pipeline(player=TARGET, format_tier="gen8ou", db=db, auto_confirm=True, max_requests=0,
                                   max_replay_fetches=0)
            # replays that are only in the cache (no forum link needed) are still found through the cached search
            self.assertEqual(res["stats"]["total_games"], 4)

    def test_other_runs_still_use_the_live_search(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = build_db(tmp)
            with unittest.mock.patch("pipeline.fetch_replay_search", return_value=[]) as live:
                run_pipeline(player=TARGET, format_tier="gen8ou", db=db, auto_confirm=True, max_requests=0 + 5,
                             log_fetcher=lambda *a, **k: {})
            live.assert_called()


class TestReadOnlyDb(unittest.TestCase):
    def test_env_makes_the_db_read_only_and_skips_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = ScoutingDB(os.path.join(tmp, "t.db"))
            db.save_player_alt("A", "B")
            before = os.path.getmtime(db.db_path)
            os.environ["SCOUTER_DB_READONLY"] = "1"
            try:
                db.save_player_alt("A", "C")  # skipped, no exception
                self.assertEqual(db.get_player_alts("A"), ["b"])
            finally:
                del os.environ["SCOUTER_DB_READONLY"]
            self.assertEqual(os.path.getmtime(db.db_path), before)
            self.assertEqual(db.skipped_writes, 1)


if __name__ == "__main__":
    unittest.main()
