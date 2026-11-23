"""Tests for scout_batch.py: fake scout_cli.main (scripted output) and the real scout_cli.main with a fake runner.
No network, no database, no real sleeping."""
import test_support  # noqa: F401  (installs the stdin guard: a test must never block on input())
import io
import os
import tempfile
import unittest

import scout_batch
import scout_cli
from scout_batch import (PlayerResult, batch_argv, block_streak, parse_output, read_players, render_summary, run_batch,
                         write_outputs)
from test_scout_cli import FakeRunner, SECRET, res

OK_TEXT = """run 1/12: requests 39/800, logs fetched 4/600, games 9, elapsed 10m42s

============================================================
Excel: /srv/Scouter/output/{p}_gen8ou_20261123_000001.xlsx
Total Games: 9
Wins: 4
Losses: 5
Ties: 0
Unconfirmed: 4
Alts: 1 (alt)
============================================================
Complete after 1 run(s), 10m42s.
"""
INCOMPLETE_TEXT = OK_TEXT.replace("Complete after 1 run(s), 10m42s.", "INCOMPLETE after 2 run(s), 20m: a run failed (timeout). The numbers above are a lower bound.")
BLOCKED_TEXT = ("run 1/12: Smogon blocked the crawler (block 1/3); waiting 5m then retrying\n"
                "run 1/12: Smogon blocked the crawler (block 2/3); waiting 5m then retrying\n"
                "run 1/12: Smogon blocked the crawler 3 times in a row (HTTP 403/429); giving up. Wait a while (check Warp), then run the same command again.\n"
                "\n====\nExcel: none was produced\nNo results were produced.\n====\nINCOMPLETE after 1 run(s), 1m: a run failed (rate_limited).\n")


def read(path):
    with open(path, encoding="utf-8", errors="ignore") as fh:
        return fh.read()


class Script:
    """A fake scout_cli.main: returns the scripted (exit code, text) per call and records the argv it got."""

    def __init__(self, *items):
        self.items, self.calls = list(items), []

    def __call__(self, argv, *, out, **kw):
        self.calls.append((argv, kw))
        code, text = self.items[min(len(self.calls) - 1, len(self.items) - 1)]
        if isinstance(code, BaseException):
            raise code
        out.write(text.replace("{p}", argv[0]))
        return code


def batch(players, script, **kw):
    out = io.StringIO()
    results, stop, code = run_batch(players, "gen8ou", main_fn=script, out=out, **kw)
    return results, stop, code, out.getvalue()


class TestParsing(unittest.TestCase):
    def test_complete_result_block(self):
        info = parse_output(OK_TEXT.format(p="Alice"))
        self.assertEqual((info["games"], info["wins"], info["losses"], info["ties"], info["unconfirmed"], info["alts"]),
                         (9, 4, 5, 0, 4, 1))
        self.assertTrue(info["complete"])
        self.assertFalse(info["incomplete"])
        self.assertTrue(info["excel"].endswith("Alice_gen8ou_20261123_000001.xlsx".replace("Alice", "{p}")) or "gen8ou" in info["excel"])

    def test_incomplete_and_blocked(self):
        self.assertTrue(parse_output(INCOMPLETE_TEXT.format(p="A"))["incomplete"])
        info = parse_output(BLOCKED_TEXT)
        self.assertTrue(info["gave_up_on_blocks"])
        self.assertIsNone(info["games"])
        self.assertIsNone(info["excel"])

    def test_block_streak_carries_over_and_resets_on_a_normal_run(self):
        self.assertEqual(block_streak("run 1/12: Smogon blocked the crawler (block 1/3); waiting", 0), 1)
        self.assertEqual(block_streak("run 1/12: Smogon blocked the crawler (block 1/3); waiting", 2), 3)
        self.assertEqual(block_streak("run 2/12: Smogon blocked the crawler (block 1/3); waiting\n"
                                      "run 2/12: requests 10/800, logs fetched 2/600, games 3, elapsed 1m\n", 2), 0)

    def test_players_file(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
            f.write("# my list\nAlice\n\n  Bob  \nalice\n-bad\nCarol/Dan\nEve_2\n")
        self.addCleanup(os.unlink, f.name)
        players, problems = read_players(f.name)
        self.assertEqual(players, ["Alice", "Bob", "Eve_2"])
        self.assertEqual(len(problems), 3)                     # duplicate, '-bad', 'Carol/Dan'
        self.assertTrue(any("twice" in p for p in problems))

    def test_argv_is_built_for_scout_cli(self):
        self.assertEqual(batch_argv("Alice", "gen8ou", "2023-10-01", "49,463", True, True, 4),
                         ["Alice", "gen8ou", "--since", "2023-10-01", "--subforums", "49,463", "--no-format-filter",
                          "--cache-only", "--max-runs", "4"])
        self.assertEqual(batch_argv("Alice", "gen8ou", None, None, False, False, None), ["Alice", "gen8ou"])


class TestRunBatch(unittest.TestCase):
    def test_every_player_runs_in_order_with_one_line_each(self):
        script = Script((0, OK_TEXT))
        results, stop, code, text = batch(["Alice", "Bob", "Carol"], script, since="2023-10-01")
        self.assertEqual([c[0][0] for c in script.calls], ["Alice", "Bob", "Carol"])
        self.assertTrue(all(c[0][:2] == [c[0][0], "gen8ou"] and "--since" in c[0] for c in script.calls))
        self.assertEqual((stop, code), ("done", 0))
        self.assertEqual([r.status for r in results], ["complete"] * 3)
        self.assertIn("[2/3] Bob: COMPLETE, 9 games (4W/5L/0T), unconfirmed 4, alts 1", text)

    def test_an_incomplete_player_does_not_stop_the_batch_but_sets_the_exit_code(self):
        script = Script((0, OK_TEXT), (1, INCOMPLETE_TEXT), (0, OK_TEXT))
        results, stop, code, text = batch(["A", "B", "C"], script)
        self.assertEqual([r.status for r in results], ["complete", "incomplete", "complete"])
        self.assertEqual((stop, code), ("done", scout_batch.EXIT_INCOMPLETE))

    def test_a_crash_in_one_player_is_recorded_and_the_batch_goes_on(self):
        script = Script((RuntimeError("boom"), ""), (0, OK_TEXT))
        results, stop, code, _ = batch(["A", "B"], script)
        self.assertEqual([r.status for r in results], ["error", "complete"])
        self.assertEqual(results[0].note, "RuntimeError")

    def test_stops_cleanly_when_smogon_blocks_three_times_in_a_row(self):
        script = Script((0, OK_TEXT), (1, BLOCKED_TEXT), (0, OK_TEXT))
        results, stop, code, text = batch(["A", "B", "C", "D"], script)
        self.assertEqual(len(script.calls), 2)                  # C and D were never started
        self.assertEqual([r.status for r in results], ["complete", "blocked", "not run", "not run"])
        self.assertEqual((stop, code), ("blocked", scout_batch.EXIT_BLOCKED))
        self.assertIn("BLOCKED", text)

    def test_blocks_spread_over_players_add_up(self):
        one = "run 1/12: Smogon blocked the crawler (block 1/3); waiting 5m then retrying\n"
        script = Script((1, one), (1, one), (1, one), (0, OK_TEXT))
        results, stop, code, _ = batch(["A", "B", "C", "D"], script)
        self.assertEqual(len(script.calls), 3)
        self.assertEqual((stop, results[-1].status), ("blocked", "not run"))

    def test_a_normal_run_between_blocks_resets_the_count(self):
        blocked_then_ok = ("run 1/12: Smogon blocked the crawler (block 1/3); waiting 5m then retrying\n"
                           "run 1/12: requests 10/800, logs fetched 2/600, games 3, elapsed 1m\n" + OK_TEXT)
        script = Script((0, blocked_then_ok))
        results, stop, code, _ = batch(["A", "B", "C", "D"], script)
        self.assertEqual((stop, len(script.calls)), ("done", 4))

    def test_ctrl_c_stops_the_batch_cleanly(self):
        script = Script((0, OK_TEXT), (KeyboardInterrupt(), ""), (0, OK_TEXT))
        results, stop, code, _ = batch(["A", "B", "C"], script)
        self.assertEqual([r.status for r in results], ["complete", "interrupted", "not run"])
        self.assertEqual((stop, code), ("interrupted", scout_batch.EXIT_INTERRUPTED))
        script = Script((scout_cli.EXIT_INTERRUPTED, "Interrupted.\n"))
        results, stop, code, _ = batch(["A", "B"], script)
        self.assertEqual((stop, len(script.calls)), ("interrupted", 1))

    def test_bad_input_for_one_player_is_reported_and_the_batch_goes_on(self):
        script = Script((scout_cli.EXIT_USAGE, "scout-cli: bad\n"), (0, OK_TEXT))
        results, stop, code, _ = batch(["A", "B"], script)
        self.assertEqual([r.status for r in results], ["usage", "complete"])
        self.assertEqual(code, scout_batch.EXIT_INCOMPLETE)


class TestSummaryFiles(unittest.TestCase):
    def test_summary_and_remaining_files(self):
        results = [PlayerResult("A", "complete", 0, 9, 4, 5, 0, 4, 1, "/x/A.xlsx", 642.0),
                   PlayerResult("B", "blocked", 1, elapsed=300, note="Smogon blocked the crawler 3 times in a row"),
                   PlayerResult("C", "not run")]
        with tempfile.TemporaryDirectory() as d:
            summary, remaining = write_outputs(results, "gen8ou", "blocked", "players.txt gen8ou", ["line 3: 'x' skipped"], d)
            text = read(summary)
            self.assertIn("[1/3] A: COMPLETE, 9 games (4W/5L/0T)", text)
            self.assertIn("[2/3] B: BLOCKED", text)
            self.assertIn("[3/3] C: NOT RUN", text)
            self.assertIn("STOPPED: Smogon blocked the crawler 3 times in a row", text)
            self.assertIn("warp-cli status", text)
            self.assertIn("input notes", text)
            lines = read(remaining).splitlines()
            self.assertEqual(lines[1:], ["B", "C"])                 # blocked and not-run players, in order, after a comment
            self.assertTrue(os.path.basename(summary).startswith("batch_gen8ou_"))

    def test_no_remaining_file_when_everything_ran(self):
        with tempfile.TemporaryDirectory() as d:
            _, remaining = write_outputs([PlayerResult("A", "complete", 0, 1, 1, 0, 0, 0, 0, None, 1.0)], "gen8ou", "done", "x", [], d)
            self.assertIsNone(remaining)

    def test_summary_text_mentions_incomplete_players(self):
        text = render_summary([PlayerResult("A", "incomplete", 1, 1, 1, 0, 0, 0, 0, None, 1.0)], "gen8ou", "done", "x", [])
        self.assertIn("INCOMPLETE", text)
        self.assertIn("lower bounds", text)


class TestWithTheRealScoutCli(unittest.TestCase):
    """The real scout_cli.main with a fake runner: the output format this module parses is the one scout_cli prints."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = os.path.join(self.tmp.name, "bot.env")
        with open(self.env, "w") as f:
            f.write(f"SCOUT_BOT_TOKEN={SECRET}\nSCOUT_GUILD_ID=1\nSCOUT_ALLOWED_USER_IDS=1\n")

        async def fake_sleep(s):
            return None
        self.kw = dict(run_fn=FakeRunner([res(games=10)]), sleep=fake_sleep, warp_fn=lambda: (True, "Connected"),
                       env_path=self.env, environ={}, base_dir=self.tmp.name, block_pause=300, pause=0,
                       stop_file=os.path.join(self.tmp.name, "stop"))

    def test_two_players_complete(self):
        out = io.StringIO()
        results, stop, code = run_batch(["Alice", "Bob"], "gen6ou", since="2023-10-01", main_kwargs=self.kw, out=out)
        self.assertEqual((stop, code), ("done", 0), out.getvalue())
        self.assertEqual([(r.player, r.status, r.games) for r in results], [("Alice", "complete", 10), ("Bob", "complete", 10)])
        self.assertNotIn(SECRET, out.getvalue())

    def test_real_block_handling_gives_up_and_the_batch_stops(self):
        kw = dict(self.kw, run_fn=FakeRunner([res(problems=("rate_limited",), results=False, xlsx=None)]))
        out = io.StringIO()
        results, stop, code = run_batch(["Alice", "Bob"], "gen6ou", main_kwargs=kw, out=out)
        self.assertEqual((stop, code), ("blocked", scout_batch.EXIT_BLOCKED), out.getvalue())
        self.assertEqual([r.status for r in results], ["blocked", "not run"])

    def test_main_end_to_end_with_files(self):
        pf = os.path.join(self.tmp.name, "players.txt")
        with open(pf, "w") as f:
            f.write("# list\nAlice\nBob\n")
        out = io.StringIO()
        code = scout_batch.main([pf, "gen6ou", "--since", "2023-10-01", "--quiet"], main_kwargs=self.kw, out=out, base_dir=self.tmp.name)
        self.assertEqual(code, 0, out.getvalue())
        files = os.listdir(os.path.join(self.tmp.name, "output"))
        self.assertTrue(any(f.startswith("batch_gen6ou_") and f.endswith("_summary.txt") for f in files))
        self.assertFalse(any("remaining" in f for f in files))
        self.assertNotIn(SECRET, "".join(read(os.path.join(self.tmp.name, "output", f)) for f in files))

    def test_main_usage_errors(self):
        out = io.StringIO()
        self.assertEqual(scout_batch.main([os.path.join(self.tmp.name, "nope.txt")], out=out, main_kwargs=self.kw, base_dir=self.tmp.name), scout_batch.EXIT_USAGE)
        empty = os.path.join(self.tmp.name, "e.txt")
        with open(empty, "w") as fh:
            fh.write("# nothing\n")
        self.assertEqual(scout_batch.main([empty], out=out, main_kwargs=self.kw, base_dir=self.tmp.name), scout_batch.EXIT_USAGE)


if __name__ == "__main__":
    unittest.main()
