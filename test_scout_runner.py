"""Unit tests for scout_runner.py. A fake subprocess is injected, so no scout.py run, no network."""

import test_support  # noqa: F401  (installs the stdin guard: a test must never block on input())
import asyncio
import json
import os
import tempfile
import unittest
from unittest.mock import patch

import scout_runner
from scout_runner import build_argv, choose_tier, marker_path, run_scout, write_marker
from validation import ScoutRequest

XLSX_NAME = "SorRel_gen9ou_20261116_000000.xlsx"
XLSX_LINE = f"Excel workbook written to: ./output/{XLSX_NAME}\n"


def make_request(**kw):
    base = dict(player="SorRel", format="gen9ou", since="2025-11-16", tour=None, format_filter=False)
    base.update(kw)
    return ScoutRequest(**base)


class FakeProc:
    def __init__(self, stdout=b"", stderr=b"", returncode=0, hang=False):
        self._stdout, self._stderr, self.returncode, self.hang = stdout, stderr, returncode, hang
        self.killed = False
        self._final_returncode = returncode
        if hang:
            self.returncode = None

    async def communicate(self):
        if self.hang:
            await asyncio.sleep(3600)
        return self._stdout, self._stderr

    def kill(self):
        self.killed = True
        self.returncode = -9

    async def wait(self):
        return self.returncode


class FakeSpawn:
    """Records the call and, like scout.py would, writes the --output JSON and the xlsx."""

    def __init__(self, base_dir, stdout=XLSX_LINE, stderr="", returncode=0, results=None,
                 write_xlsx=True, write_json=True, hang=False, raises=None):
        self.base_dir = base_dir
        self.stdout, self.stderr, self.returncode = stdout, stderr, returncode
        self.results = {"stats": {"total_games": 3}} if results is None else results
        self.write_xlsx, self.write_json, self.hang, self.raises = write_xlsx, write_json, hang, raises
        self.argv = None
        self.kwargs = None
        self.proc = None
        self.json_path = None

    async def __call__(self, *argv, **kwargs):
        if self.raises:
            raise self.raises
        self.argv, self.kwargs = list(argv), kwargs
        self.json_path = next(a.split("=", 1)[1] for a in argv if a.startswith("--output="))
        if not self.hang:
            if self.write_json:
                with open(self.json_path, "w", encoding="utf-8") as f:
                    json.dump(self.results, f)
            if self.write_xlsx:
                os.makedirs(os.path.join(self.base_dir, "output"), exist_ok=True)
                with open(os.path.join(self.base_dir, "output", XLSX_NAME), "wb") as f:
                    f.write(b"x")
        self.proc = FakeProc(self.stdout.encode(), self.stderr.encode(), self.returncode, self.hang)
        return self.proc


class TestBuildArgv(unittest.TestCase):
    def test_cold_defaults(self):
        argv = build_argv(make_request(), "/tmp/j.json", "cold", python="PY")
        self.assertEqual(argv[:2], ["PY", "scout.py"])
        for expected in ["--player=SorRel", "--format=gen9ou", "--subforums=all", "--crawl-approved",
                         "--since=2025-11-16", "--max-replay-fetches=100", "--crawl-seconds=470",
                         "--yes", "--excel", "--output=/tmp/j.json", "--db=scout.db",
                         "--no-format-filter", "--truncate-to-cap"]:
            self.assertIn(expected, argv)

    def test_cached_caps(self):
        argv = build_argv(make_request(), "/tmp/j.json", "cached")
        self.assertFalse([a for a in argv if a.startswith("--max-requests")])   # no request cap on the crawl
        self.assertIn("--max-replay-fetches=25", argv)
        self.assertIn("--crawl-seconds=590", argv)                              # 840 - 150 - 60 - 25 x 1.6

    def test_report_run_makes_no_forum_request_and_a_given_request_budget_is_kept(self):
        self.assertIn("--max-requests=0", build_argv(make_request(), "/tmp/j.json", "report"))
        self.assertFalse([a for a in build_argv(make_request(), "/tmp/j.json", "report") if "crawl-seconds" in a])
        self.assertIn("--max-requests=100", build_argv(make_request(), "/tmp/j.json", "long", max_requests_override=100))

    def test_the_crawl_time_slice_follows_the_run_timeout_and_the_replay_fetches(self):
        self.assertEqual(scout_runner.crawl_budget(1500, 100), 1130)
        self.assertEqual(scout_runner.crawl_budget(1500, 600), 330)
        self.assertEqual(scout_runner.crawl_budget(100, 600), 60)               # never below a minute
        self.assertIn("--crawl-seconds=1130", build_argv(make_request(), "/tmp/j.json", "long", timeout=1500))

    def test_format_filter_on_drops_no_format_filter(self):
        argv = build_argv(make_request(format_filter=True), "/tmp/j.json", "cold")
        self.assertNotIn("--no-format-filter", argv)

    def test_tour_ids_replace_all(self):
        argv = build_argv(make_request(tour=["49", "463"]), "/tmp/j.json", "cold")
        self.assertIn("--subforums=49,463", argv)

    def test_truncate_flag_can_be_disabled(self):
        argv = build_argv(make_request(), "/tmp/j.json", "cold", truncate_to_cap=False)
        self.assertNotIn("--truncate-to-cap", argv)

    def test_player_is_one_list_element_not_shell_text(self):
        argv = build_argv(make_request(player="Wi Fihec Tuceg"), "/tmp/j.json", "cold")
        self.assertIn("--player=Wi Fihec Tuceg", argv)
        self.assertTrue(all(isinstance(a, str) for a in argv))


class TestMarkerAndTier(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_marker_name_lowercase_and_plus_for_spaces(self):
        self.assertEqual(os.path.basename(marker_path("Wi Fihec Tuceg", self.tmp.name)),
                         "scout_wi+fihec+tuceg.done")
        self.assertEqual(os.path.basename(marker_path("SorRel", self.tmp.name)), "scout_sorrel.done")

    def test_tier_follows_marker(self):
        self.assertEqual(choose_tier("SorRel", self.tmp.name), "cold")
        write_marker("SorRel", self.tmp.name)
        self.assertEqual(choose_tier("sorrel", self.tmp.name), "cached")  # case-insensitive


class RunnerTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = self.tmp.name

    def marker_exists(self, player="SorRel"):
        return os.path.exists(marker_path(player, self.base))

    async def run_it(self, spawn, request=None, **kw):
        return await run_scout(request or make_request(), base_dir=self.base, spawn=spawn,
                               python="PY", **kw)


class TestCleanRun(RunnerTestCase):
    async def test_clean_run_writes_marker_and_reports_xlsx(self):
        spawn = FakeSpawn(self.base)
        res = await self.run_it(spawn)
        self.assertTrue(res.clean)
        self.assertEqual(res.problems, ())
        self.assertEqual(res.tier, "cold")
        self.assertEqual(res.exit_code, 0)
        self.assertEqual(res.xlsx_path, os.path.join(self.base, "output", XLSX_NAME))
        self.assertTrue(os.path.isabs(res.xlsx_path))
        self.assertEqual(res.results, {"stats": {"total_games": 3}})
        self.assertTrue(self.marker_exists())

    async def test_subprocess_invocation(self):
        spawn = FakeSpawn(self.base)
        with patch.dict(os.environ, {"SCOUT_BOT_TOKEN": "SECRET", "KEEP_ME": "1"}):
            await self.run_it(spawn)
        self.assertIsInstance(spawn.argv, list)
        self.assertEqual(spawn.argv[:2], ["PY", "scout.py"])
        self.assertEqual(spawn.kwargs["cwd"], self.base)
        self.assertEqual(spawn.kwargs["stdin"], asyncio.subprocess.DEVNULL)
        self.assertEqual(spawn.kwargs["stdout"], asyncio.subprocess.PIPE)
        self.assertEqual(spawn.kwargs["stderr"], asyncio.subprocess.PIPE)
        self.assertNotIn("SCOUT_BOT_TOKEN", spawn.kwargs["env"])
        self.assertEqual(spawn.kwargs["env"].get("KEEP_ME"), "1")
        self.assertNotIn("shell", spawn.kwargs)

    async def test_marker_switches_next_run_to_cached_tier(self):
        await self.run_it(FakeSpawn(self.base))
        spawn = FakeSpawn(self.base)
        res = await self.run_it(spawn)
        self.assertEqual(res.tier, "cached")
        self.assertFalse([a for a in spawn.argv if a.startswith("--max-requests")])
        self.assertIn("--max-replay-fetches=25", spawn.argv)

    async def test_temp_output_json_is_cleaned_up(self):
        spawn = FakeSpawn(self.base)
        await self.run_it(spawn)
        self.assertFalse(os.path.exists(spawn.json_path))

    async def test_truncated_threads_alone_do_not_spoil_a_clean_run(self):
        spawn = FakeSpawn(self.base, results={"stats": {}, "truncated_threads": [{"thread_id": "1"}]})
        res = await self.run_it(spawn)
        self.assertTrue(res.clean)


class TestNotCleanRuns(RunnerTestCase):
    async def assert_not_clean(self, res, *problems):
        self.assertFalse(res.clean)
        for p in problems:
            self.assertIn(p, res.problems)
        self.assertFalse(self.marker_exists())

    async def test_skipped_fetch_warning_on_stderr(self):
        spawn = FakeSpawn(self.base, stderr="x [WARNING] pipeline: Non-interactive mode without --yes "
                                            "(or fetch count exceeds cap); skipping replay log fetch.\n")
        res = await self.run_it(spawn)
        await self.assert_not_clean(res, "skipped_fetch")
        self.assertIsNotNone(res.xlsx_path)  # file exists, the caller decides what to do

    async def test_skipped_fetch_warning_on_stdout_also_counts(self):
        spawn = FakeSpawn(self.base, stdout=XLSX_LINE + "skipping replay log fetch\n")
        await self.assert_not_clean(await self.run_it(spawn), "skipped_fetch")

    async def test_rate_limit_traceback(self):
        spawn = FakeSpawn(self.base, stdout="", returncode=1, write_xlsx=False, write_json=False,
                          stderr="Traceback ...\ncrawler.RateLimitError: Aborting crawl: hit 3 consecutive "
                                 "rate limit errors (429).\n")
        res = await self.run_it(spawn)
        await self.assert_not_clean(res, "nonzero_exit", "rate_limited", "no_xlsx")
        self.assertEqual(res.exit_code, 1)
        self.assertIsNone(res.xlsx_path)

    async def test_aborting_crawl_text_with_exit_zero(self):
        spawn = FakeSpawn(self.base, stderr="Aborting crawl: hit 3 consecutive rate limit errors\n")
        await self.assert_not_clean(await self.run_it(spawn), "rate_limited")

    async def test_ratelimiterror_text_with_exit_zero(self):
        spawn = FakeSpawn(self.base, stderr="RateLimitError\n")
        await self.assert_not_clean(await self.run_it(spawn), "rate_limited")

    async def test_replay_fetch_truncated_in_json(self):
        spawn = FakeSpawn(self.base, results={"stats": {}, "replay_fetch_truncated":
                                              {"missing": 300, "cap": 200, "unfetched": 100}})
        res = await self.run_it(spawn)
        await self.assert_not_clean(res, "truncated")
        self.assertIsNotNone(res.xlsx_path)
        self.assertEqual(res.results["replay_fetch_truncated"]["unfetched"], 100)

    async def test_nonzero_exit_even_with_xlsx_line(self):
        spawn = FakeSpawn(self.base, returncode=2)
        await self.assert_not_clean(await self.run_it(spawn), "nonzero_exit")

    async def test_no_xlsx_line(self):
        spawn = FakeSpawn(self.base, stdout="done\n", stderr="Error writing Excel workbook: boom\n",
                          write_xlsx=False)
        await self.assert_not_clean(await self.run_it(spawn), "no_xlsx")

    async def test_xlsx_line_but_file_missing(self):
        spawn = FakeSpawn(self.base, write_xlsx=False)
        res = await self.run_it(spawn)
        await self.assert_not_clean(res, "xlsx_missing")
        self.assertIsNone(res.xlsx_path)

    async def test_missing_output_json(self):
        spawn = FakeSpawn(self.base, write_json=False)
        res = await self.run_it(spawn)
        await self.assert_not_clean(res, "no_output_json")
        self.assertIsNone(res.results)

    async def test_spawn_failure(self):
        spawn = FakeSpawn(self.base, raises=FileNotFoundError("no python"))
        res = await self.run_it(spawn)
        await self.assert_not_clean(res, "spawn_failed")
        self.assertIsNone(res.exit_code)

    async def test_failed_run_keeps_existing_marker(self):
        write_marker("SorRel", self.base)
        spawn = FakeSpawn(self.base, returncode=1)
        res = await self.run_it(spawn)
        self.assertFalse(res.clean)
        self.assertTrue(self.marker_exists())  # an earlier clean run still counts
        self.assertEqual(res.tier, "cached")


class TestTimeoutAndCancel(RunnerTestCase):
    async def test_timeout_kills_process_and_is_not_clean(self):
        spawn = FakeSpawn(self.base, hang=True)
        res = await self.run_it(spawn, timeout=0.05)
        self.assertTrue(spawn.proc.killed)
        self.assertEqual(res.problems, ("timeout",))
        self.assertFalse(res.clean)
        self.assertIsNone(res.exit_code)
        self.assertFalse(self.marker_exists())

    async def test_cancellation_kills_process(self):
        spawn = FakeSpawn(self.base, hang=True)
        task = asyncio.create_task(self.run_it(spawn, timeout=60))
        for _ in range(20):
            await asyncio.sleep(0)
            if spawn.proc is not None:
                break
        self.assertIsNotNone(spawn.proc)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(spawn.proc.killed)
        self.assertFalse(self.marker_exists())


class TestModuleConstants(unittest.TestCase):
    def test_tiers(self):
        self.assertEqual(scout_runner.TIERS, {"cold": (200, 100), "cached": (50, 25)})

    def test_default_timeout_inside_discord_window(self):
        self.assertEqual(scout_runner.DEFAULT_TIMEOUT, 840)

    def test_cached_tier_unchanged(self):
        self.assertEqual(scout_runner.TIERS["cached"], (50, 25))

    def test_cold_tier_fits_timeout_worst_case(self):
        req, fetches = scout_runner.TIERS["cold"]
        worst_case = req * 2.7 + fetches * 1.6 + 30  # thread-page time for every request, 30 s overhead
        self.assertLessEqual(worst_case, scout_runner.DEFAULT_TIMEOUT * 0.9)

    def test_cold_argv_follows_tiers(self):
        req, fetches = scout_runner.TIERS["cold"]
        argv = build_argv(make_request(), "/tmp/j.json", "cold")
        self.assertFalse([a for a in argv if a.startswith("--max-requests")])
        self.assertIn(f"--max-replay-fetches={fetches}", argv)


if __name__ == "__main__":
    unittest.main()
