"""Runner-side tests for the long-job features: cached-only report command line, forum-cap detection,
marker rules, live progress counters. Fake subprocess; no network."""

import test_support  # noqa: F401  (installs the stdin guard: a test must never block on input())
import asyncio
import os
import re
import unittest

import scout_runner
from scout_runner import CRAWL_CAP_TEXT, RunProgress, build_argv, run_scout
from test_scout_runner import FakeSpawn, RunnerTestCase, XLSX_LINE, make_request


class TestReportCommandLine(RunnerTestCase):
    def test_report_argv_makes_no_forum_requests_and_truncates_to_cap(self):
        argv = build_argv(make_request(), "/tmp/j.json", "report", python="PY", truncate_to_cap=False)
        self.assertIn("--max-requests=0", argv)
        self.assertIn(f"--max-replay-fetches={scout_runner.REPORT_CAPS[1]}", argv)
        self.assertGreater(scout_runner.REPORT_CAPS[1], 0)
        self.assertIn("--truncate-to-cap", argv)  # else scout.py prompts "Fetch missing replay logs? [y/N]"
        self.assertIn("--yes", argv)

    def test_tiers_dict_is_untouched(self):
        self.assertEqual(scout_runner.TIERS, {"cold": (200, 100), "cached": (50, 25)})

    async def test_report_run_child_gets_stdin_devnull_and_the_flag(self):
        spawn = FakeSpawn(self.base, stdout=XLSX_LINE)
        await self.run_it(spawn, tier="report", write_marker_on_clean=False)
        self.assertEqual(spawn.kwargs["stdin"], asyncio.subprocess.DEVNULL)
        self.assertIn("--truncate-to-cap", spawn.argv)
        self.assertIn(f"--max-replay-fetches={scout_runner.REPORT_CAPS[1]}", spawn.argv)

    async def test_forced_cold_tier_ignores_the_marker(self):
        scout_runner.write_marker("SorRel", self.base)
        spawn = FakeSpawn(self.base)
        result = await self.run_it(spawn, tier="cold")
        self.assertEqual(result.tier, "cold")
        self.assertNotIn("--max-requests=200", spawn.argv)     # the crawl has no request cap ...
        self.assertTrue(any(a.startswith("--crawl-seconds=") for a in spawn.argv))   # ... only a time slice


class TestForumCapDetection(RunnerTestCase):
    def test_cap_text_matches_the_crawlers_real_message(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(scout_runner.__file__)), "crawler.py"),
                  encoding="utf-8") as f:
            source = f.read()
        messages = re.findall(r'logger\.(?:info|error)\(\s*f?"(Reached --max-requests limit[^"]*)"', source)
        self.assertTrue(messages, "crawler.py no longer logs a 'Reached --max-requests limit' message")
        for message in messages:
            self.assertIn(CRAWL_CAP_TEXT, message)
        self.assertEqual(CRAWL_CAP_TEXT, "Reached --max-requests limit")
        timed = re.findall(r'logger\.info\(\s*f?"(Reached --crawl-seconds budget[^"]*)"', source)
        self.assertTrue(timed, "crawler.py no longer logs a 'Reached --crawl-seconds budget' message")
        self.assertTrue(all(scout_runner.CRAWL_TIME_TEXT in m for m in timed))

    async def test_cap_message_makes_the_run_not_clean_and_writes_no_marker(self):
        spawn = FakeSpawn(self.base, stderr="INFO Reached --max-requests limit. Stopping subforum crawl.\n")
        result = await self.run_it(spawn)
        self.assertIn("crawl_capped", result.problems)
        self.assertFalse(result.clean)
        self.assertFalse(self.marker_exists())

    async def test_report_run_never_writes_a_marker(self):
        spawn = FakeSpawn(self.base)
        result = await self.run_it(spawn, tier="report", write_marker_on_clean=False)
        self.assertTrue(result.clean)
        self.assertFalse(self.marker_exists())


class TestMarkerOnlyOnClean(RunnerTestCase):
    async def test_truncated_run_no_marker_then_clean_run_marker(self):
        await self.run_it(FakeSpawn(self.base, results={"replay_fetch_truncated": {"cap": 100}}))
        self.assertFalse(self.marker_exists())
        result = await self.run_it(FakeSpawn(self.base))
        self.assertTrue(result.clean)
        self.assertTrue(self.marker_exists())

    async def test_timeout_run_no_marker(self):
        await self.run_it(FakeSpawn(self.base, hang=True), timeout=0.05)
        self.assertFalse(self.marker_exists())


class TestPowGate(RunnerTestCase):
    async def test_pow_gate_is_its_own_problem(self):
        spawn = FakeSpawn(self.base, stderr="PowGateError: Aborting crawl: 3 consecutive unsolved proof-of-work challenges\n",
                          returncode=1)
        result = await self.run_it(spawn)
        self.assertIn("pow_gate", result.problems)
        self.assertNotIn("rate_limited", result.problems)


class FakeStream:
    def __init__(self, chunks):
        self.chunks = list(chunks)

    async def read(self, n):
        await asyncio.sleep(0)
        return self.chunks.pop(0) if self.chunks else b""


class StreamProc:
    def __init__(self, out, err, hold=None):
        self.stdout, self.stderr = FakeStream(out), FakeStream(err)
        self.returncode, self.hold = 0, hold

    async def wait(self):
        return 0

    def kill(self):
        pass


class TestLiveProgress(RunnerTestCase):
    async def test_counters_update_while_the_run_streams(self):
        err = [b"INFO Fetching URL [req #1]: https://x\nINFO Fetching URL [req #2]: https://y\n",
               b"INFO Fetching replay search: u\n",
               b"Showdown search complete. 250 replays found, 120 logs missing from cache.\n"
               b"Requests so far: 1. Replay fetch",
               b"es needed: 120 (cap: 100, will fetch 100). Total: ~101.\n",
               b"INFO Fetching replay log: a\nINFO Fetching replay log: b\n"
               b"INFO Reached --max-requests limit. Stopping subforum crawl.\n"]
        out = [XLSX_LINE.encode()]

        async def spawn(*argv, **kw):
            json_path = next(a.split("=", 1)[1] for a in argv if a.startswith("--output="))
            import json
            with open(json_path, "w") as f:
                json.dump({"stats": {"total_games": 3}}, f)
            os.makedirs(os.path.join(self.base, "output"), exist_ok=True)
            from test_scout_runner import XLSX_NAME
            open(os.path.join(self.base, "output", XLSX_NAME), "wb").close()
            return StreamProc(out, err)

        progress = RunProgress()
        result = await self.run_it(spawn, progress=progress)
        self.assertEqual((progress.requests, progress.replay_fetches, progress.search_pages), (2, 2, 1))
        self.assertEqual((progress.search_replays, progress.missing_logs, progress.will_fetch), (250, 120, 100))
        self.assertEqual(progress.phase, "replays")
        self.assertTrue(progress.crawl_capped)
        self.assertEqual((result.requests, result.replay_fetches, result.missing_logs), (2, 2, 120))
        self.assertIn("crawl_capped", result.problems)


if __name__ == "__main__":
    unittest.main()
