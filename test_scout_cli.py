"""Tests for scout_cli (terminal long job). Fake runners only: no network, no real DB, no real sleeping."""

import test_support  # noqa: F401  (installs the stdin guard: a test must never block on input())
import io
import os
import tempfile
import unittest

import scout_cli
import scout_job
import scout_runner
from scout_runner import RunResult
from test_scout_runner import make_request

SECRET = "SECRET-TOKEN-abc123.xyz"


def stats(games, wins=0, losses=0, ties=0, unconfirmed=0):
    return {"stats": {"total_games": games, "wins": wins, "losses": losses, "ties": ties, "unknown": 0,
                      "unconfirmed_count": unconfirmed}, "scouted_alts": [{"name": "AltOne"}]}


def res(problems=(), games=10, requests=100, fetches=50, xlsx="/tmp/x.xlsx", results=True, output="log line"):
    problems = tuple(problems)
    return RunResult(clean=not problems, problems=problems, tier="long", job_id="j", exit_code=0, xlsx_path=xlsx,
                     results=stats(games, wins=games // 2, losses=games - games // 2) if results else None,
                     output=output, elapsed_seconds=61.0, requests=requests, replay_fetches=fetches)


class FakeRunner:
    """Returns the queued results in order (the last one repeats); records every call's kwargs."""

    def __init__(self, results):
        self.results, self.calls = list(results), []

    async def __call__(self, request, **kwargs):
        self.calls.append(kwargs)
        i = min(len(self.calls) - 1, len(self.results) - 1)
        item = self.results[i]
        if isinstance(item, BaseException):
            raise item
        return item


class CliCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = self.tmp.name
        self.env_path = os.path.join(self.base, "bot.env")
        with open(self.env_path, "w") as f:
            f.write(f"SCOUT_BOT_TOKEN={SECRET}\nSCOUT_GUILD_ID=123\nSCOUT_ALLOWED_USER_IDS=1\n"
                    "SCOUT_REPLAY_WORKERS=3\nSCOUT_ADAPTIVE_RATE=1\nSCOUT_SMOGON_MAX_RPS=1.0\nSCOUT_SKIP_OFFFORMAT=1\n")
        self.sleeps = []
        self.out = io.StringIO()

    async def fake_sleep(self, seconds):
        self.sleeps.append(seconds)

    def read_log(self):
        with open(os.path.join(self.base, "output", "MazedireguKafaf4_gen6ou_cli.log"), encoding="utf-8") as f:
            return f.read()

    def run_cli(self, runner, *extra, warp=(True, "Status update: Connected")):
        code = scout_cli.main(
            ["MazedireguKafaf4", "gen6ou", "--since", "2023-10-01", *extra], run_fn=runner, sleep=self.fake_sleep,
            warp_fn=lambda: warp, env_path=self.env_path, environ={}, out=self.out, base_dir=self.base,
            block_pause=300, pause=0, stop_file=os.path.join(self.base, "stop"))
        return code, self.out.getvalue()


class TestLoop(CliCase):
    def test_continues_on_truncation_until_clean_and_forces_real_caps(self):
        runner = FakeRunner([res(["truncated"], games=10), res(["crawl_capped"], games=20), res([], games=30)])
        code, text = self.run_cli(runner)
        self.assertEqual(code, 0)
        self.assertEqual(len(runner.calls), 3)
        for call in runner.calls:
            self.assertNotIn("max_requests", call)               # no request cap on the forum crawl
            self.assertEqual(call["max_replay_fetches"], 600)
            self.assertEqual(call["replay_workers"], 3)
            self.assertIs(call["skip_offformat"], True)
            self.assertEqual(call["child_env"], {"SCOUT_ADAPTIVE_RATE": "1", "SCOUT_SMOGON_MAX_RPS": "1.0"})
            self.assertEqual(call["timeout"], scout_cli.RUN_TIMEOUT)
        self.assertIn("run 1/12", text)
        self.assertIn("run 3/12", text)
        self.assertIn("Total Games: 30", text)
        self.assertIn("Complete after 3 run(s)", text)
        self.assertIn("Excel: /tmp/x.xlsx", text)
        for label in ("Wins:", "Losses:", "Ties:", "Unconfirmed:", "Alts: 1 (AltOne)"):
            self.assertIn(label, text)
        self.assertNotIn("[CRAWL-PLAN]", text)

    def test_stops_when_complete(self):
        runner = FakeRunner([res([], games=44)])
        code, text = self.run_cli(runner)
        self.assertEqual((code, len(runner.calls)), (0, 1))
        self.assertIn("Complete after 1 run(s)", text)

    def test_stops_on_identical_totals(self):
        runner = FakeRunner([res(["truncated"], games=10), res(["truncated"], games=10), res([], games=99)])
        code, text = self.run_cli(runner)
        self.assertEqual((code, len(runner.calls)), (0, 2))
        self.assertIn("converged", text)
        self.assertIn("Total Games: 10", text)

    def test_identical_totals_do_not_count_while_the_forum_crawl_is_still_capped(self):
        runner = FakeRunner([res(["crawl_capped"], games=10), res(["crawl_capped"], games=10), res([], games=12)])
        code, text = self.run_cli(runner)
        self.assertEqual(len(runner.calls), 3)
        self.assertNotIn("converged", text)

    def test_max_runs_stop_builds_the_report_with_the_report_caps_and_long_timeout(self):
        runner = FakeRunner([res(["truncated"], games=10), res(["truncated"], games=20), res([], games=21)])
        code, text = self.run_cli(runner, "--max-runs", "2")
        self.assertEqual(len(runner.calls), 3)
        report = runner.calls[2]
        self.assertEqual(report["tier"], scout_runner.REPORT_TIER)
        self.assertNotIn("max_requests", report)  # the report tier keeps REPORT_CAPS, not the 800/600 run caps
        self.assertGreaterEqual(report["timeout"], 600)
        self.assertIs(report["write_marker_on_clean"], False)
        self.assertIn("final report run", text)

    def test_cache_only_is_one_run_with_zero_caps_and_no_extra_report_run(self):
        runner = FakeRunner([res(["truncated"], games=44, requests=0, fetches=0)])
        code, text = self.run_cli(runner, "--cache-only")
        self.assertEqual((code, len(runner.calls)), (0, 1))
        call = runner.calls[0]
        self.assertEqual((call["max_requests"], call["max_replay_fetches"]), (0, 0))
        self.assertIs(call["write_marker_on_clean"], False)
        self.assertIn("Total Games: 44", text)
        self.assertIn("Cache-only run", text)

    def test_failure_is_reported_incomplete_with_resume_hint(self):
        runner = FakeRunner([res(["nonzero_exit"], xlsx=None, results=False)])
        code, text = self.run_cli(runner)
        self.assertEqual(code, 1)
        self.assertIn("INCOMPLETE", text)
        self.assertIn("run the same command again", text)

    def test_log_file_holds_raw_output_and_progress_lines(self):
        runner = FakeRunner([res([], output="RAW-CRAWL-LINE-1\nRAW-CRAWL-LINE-2")])
        self.run_cli(runner)
        log = self.read_log()
        self.assertIn("RAW-CRAWL-LINE-2", log)
        self.assertIn("run 1/12", log)


class TestBlocks(CliCase):
    def test_block_waits_five_minutes_then_retries(self):
        runner = FakeRunner([res(["rate_limited"], xlsx=None), res(["rate_limited"], xlsx=None), res([])])
        code, text = self.run_cli(runner)
        self.assertEqual(code, 0)
        self.assertEqual(self.sleeps, [300, 300])
        self.assertEqual(len(runner.calls), 3)
        self.assertIn("block 1/3", text)

    def test_gives_up_after_three_blocks_in_a_row(self):
        runner = FakeRunner([res(["rate_limited"], xlsx=None, results=False)])
        code, text = self.run_cli(runner)
        self.assertEqual(code, 1)
        self.assertEqual(self.sleeps, [300, 300])  # waits after block 1 and 2, gives up at 3
        self.assertIn("blocked the crawler 3 times in a row", text)
        self.assertIn("INCOMPLETE", text)

    def test_a_successful_run_resets_the_block_counter(self):
        blocked = res(["rate_limited"], xlsx=None, results=False)
        runner = FakeRunner([blocked, blocked, res(["truncated"], games=10), blocked, blocked, res([], games=20)])
        code, text = self.run_cli(runner)
        self.assertEqual(code, 0)
        self.assertEqual(len(runner.calls), 6)
        self.assertEqual(self.sleeps, [300, 300, 300, 300])

    def test_proof_of_work_gate_counts_as_a_block(self):
        runner = FakeRunner([res(["pow_gate"], xlsx=None), res([])])
        code, _ = self.run_cli(runner)
        self.assertEqual((code, self.sleeps), (0, [300]))


class TestInterrupt(CliCase):
    def test_ctrl_c_stops_cleanly_and_says_how_to_resume(self):
        runner = FakeRunner([res(["truncated"], games=10), KeyboardInterrupt()])
        code, text = self.run_cli(runner)
        self.assertEqual(code, 130)
        self.assertIn("Interrupted", text)
        self.assertIn("run the same command again", text)
        self.assertNotIn("Traceback", text)


class TestSettingsAndSecrets(CliCase):
    def test_token_and_other_env_values_are_never_printed_or_logged_or_passed_on(self):
        runner = FakeRunner([res(["truncated"], games=1), res([], games=2)])
        code, text = self.run_cli(runner)
        log = self.read_log()
        self.assertNotIn(SECRET, text)
        self.assertNotIn(SECRET, log)
        self.assertNotIn("SCOUT_BOT_TOKEN", text + log)
        for call in runner.calls:
            self.assertNotIn(SECRET, repr(call))

    def test_token_is_not_in_a_config_error_message(self):
        with open(self.env_path, "a") as f:
            f.write("SCOUT_REPLAY_WORKERS=9\n")
        code, text = self.run_cli(FakeRunner([res([])]))
        self.assertEqual(code, 2)
        self.assertNotIn(SECRET, text)
        self.assertIn("SCOUT_REPLAY_WORKERS", text)

    def test_load_settings_reads_only_the_crawl_names_and_applies_defaults(self):
        s = scout_cli.load_settings(self.env_path, {})
        self.assertEqual((s.replay_workers, s.adaptive_rate, s.max_rps, s.skip_offformat, s.bot_alts),
                         (3, True, 1.0, True, False))
        self.assertFalse(any(SECRET in repr(v) for v in vars(s).values()))
        empty = os.path.join(self.base, "none.env")
        d = scout_cli.load_settings(empty, {})
        self.assertEqual((d.replay_workers, d.adaptive_rate, d.skip_offformat), (3, True, True))
        off = scout_cli.load_settings(empty, {"SCOUT_SKIP_OFFFORMAT": "0", "SCOUT_ADAPTIVE_RATE": "no",
                                              "SCOUT_REPLAY_WORKERS": "1", "SCOUT_BOT_ALTS": "yes"})
        self.assertEqual((off.skip_offformat, off.adaptive_rate, off.replay_workers, off.bot_alts),
                         (False, False, 1, True))
        self.assertIsNone(off.child_env())

    def test_invalid_request_is_rejected_before_any_run(self):
        runner = FakeRunner([res([])])
        code = scout_cli.main(["bad name!!", "gen6ou"], run_fn=runner, env_path=self.env_path, environ={},
                              out=self.out, base_dir=self.base, warp_fn=lambda: (True, ""))
        self.assertEqual((code, runner.calls), (2, []))


class TestWarp(CliCase):
    def test_warns_when_warp_is_not_connected_but_still_runs(self):
        runner = FakeRunner([res([])])
        code, text = self.run_cli(runner, warp=(False, "Status update: Disconnected"))
        self.assertEqual(code, 0)
        self.assertIn("WARNING: Cloudflare Warp", text)

    def test_warp_connected_parses_status(self):
        class P:
            def __init__(self, out):
                self.stdout, self.stderr = out, ""
        self.assertTrue(scout_cli.warp_connected(lambda *a, **k: P("Status update: Connected"))[0])
        self.assertFalse(scout_cli.warp_connected(lambda *a, **k: P("Status update: Disconnected"))[0])

        def boom(*a, **k):
            raise FileNotFoundError
        self.assertIsNone(scout_cli.warp_connected(boom)[0])


class TestReportTier(unittest.TestCase):
    def test_report_tier_fetches_missing_logs_with_a_real_cap(self):
        argv = scout_runner.build_argv(make_request(), "/tmp/j.json", scout_runner.REPORT_TIER, python="PY")
        self.assertIn("--max-requests=0", argv)
        self.assertIn(f"--max-replay-fetches={scout_runner.REPORT_CAPS[1]}", argv)
        self.assertGreaterEqual(scout_runner.REPORT_CAPS[1], 100)
        self.assertIn("--truncate-to-cap", argv)
        self.assertEqual(scout_runner.REPORT_CAPS[0], 0)

    def test_report_timeout_covers_the_fixed_overhead_plus_the_fetches(self):
        need = scout_job.RUN_OVERHEAD_SECONDS + scout_runner.REPORT_CAPS[1] * scout_job.SECONDS_PER_FETCH
        self.assertGreater(scout_job.REPORT_TIMEOUT_MIN, need)
        self.assertGreaterEqual(scout_job.REPORT_TIMEOUT_MAX, scout_job.REPORT_TIMEOUT_MIN)


if __name__ == "__main__":
    unittest.main()
