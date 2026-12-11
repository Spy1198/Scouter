"""Tests for scout_job.py (auto-continue controller) and its wiring in bot.py.

Fake runner, fake clock and fake sleep: nothing really waits, nothing is crawled.
"""

import test_support  # noqa: F401  (installs the stdin guard: a test must never block on input())
import asyncio
import dataclasses
import os
import tempfile
import unittest
import unittest.mock
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import bot
import scout_job
from bot import ProgressMessage, ScoutService
from bot_config import BotConfig
from scout_job import JobState, estimate_eta, format_progress, format_wait, is_publishable, run_job
from scout_runner import RunProgress, RunResult
from test_bot_handler import ENTRIES, FakeRenderer, FakeUploader, make_interaction, make_results
from validation import ScoutRequest

XLSX = "/srv/Scouter/output/Alice_gen9ou_20261116_020000.xlsx"
CONFIG = BotConfig(token="TOKEN-SECRET", guild_id=1, allowed_user_ids=frozenset({42}))


def req(limit="15 min (default)", first_tier_fn=lambda p: "cached"):
    return ScoutRequest(player="Alice", format="gen9ou", since="2025-11-16", tour=None,
                        format_filter=False, time_limit=limit)


def res(problems=(), xlsx=XLSX, requests=50, fetches=20, games=5, tier="cold", job_id="j"):
    return RunResult(clean=not problems, problems=tuple(problems), tier=tier, job_id=job_id, exit_code=0,
                     xlsx_path=xlsx if "no_xlsx" not in problems and "timeout" not in problems else None,
                     results={"stats": {"total_games": games}}, requests=requests, replay_fetches=fetches)


TRUNC = ("truncated",)
CAPPED = ("crawl_capped",)


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    async def sleep(self, seconds):
        self.t += seconds


class ScriptedRunner:
    """Returns the scripted results one by one (the last one repeats); each call costs `cost` seconds."""

    def __init__(self, clock, script, cost=840):
        self.clock, self.script, self.cost = clock, list(script), cost
        self.calls = []

    async def __call__(self, request, **kw):
        self.calls.append(kw)
        item = self.script[min(len(self.calls) - 1, len(self.script) - 1)]
        self.clock.t += min(self.cost, kw["timeout"])
        return item


class JobTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.stop_file = os.path.join(self.tmp.name, "scout_stop")
        self.clock = FakeClock()

    async def job(self, script, limit="2 hours", cost=840, **kw):
        self.runner = ScriptedRunner(self.clock, script, cost)
        seconds = scout_job.time_limit_seconds(limit)
        args = dict(limit_seconds=seconds, clock=self.clock, sleep=self.clock.sleep,
                    stop_file=self.stop_file, backstop_grace=5, first_tier_fn=lambda p: "cold",
                    block_retries=0)
        args.update(kw)
        return await run_job(req(limit), self.runner, **args)

    def tiers(self):
        return [c.get("tier") for c in self.runner.calls]


class TestDefaultBehavesLikeToday(JobTestCase):
    async def test_single_run_with_exactly_todays_arguments(self):
        out = await self.job([res()], limit="15 min (default)", first_tier_fn=lambda p: "cached")
        self.assertEqual(self.runner.calls, [{"timeout": 840}])  # no progress/tier kwargs, same timeout
        self.assertEqual((out.runs, out.stop_reason, out.report_run), (1, "done", False))
        self.assertEqual(out.notes(), [])

    async def test_truncated_default_run_is_published_as_is_without_a_second_run(self):
        first = res(TRUNC)
        out = await self.job([first, res()], limit="15 min (default)", first_tier_fn=lambda p: "cached")
        self.assertEqual(len(self.runner.calls), 1)
        self.assertIs(out.result, first)
        self.assertEqual(out.notes(), [])
        self.assertFalse(out.report_run)

    async def test_timeout_in_default_mode_builds_the_report_from_the_cache(self):
        # Changed from "stays a plain failure": the timed-out run's cached work is published through one cache-only report run.
        report = res(tier="report")
        out = await self.job([res(("timeout",)), report], limit="15 min (default)", first_tier_fn=lambda p: "cached")
        self.assertEqual(len(self.runner.calls), 2)
        self.assertEqual(self.runner.calls[0], {"timeout": 840})                    # the first run is unchanged
        self.assertEqual(self.runner.calls[1].get("tier"), "report")
        self.assertFalse(self.runner.calls[1].get("write_marker_on_clean", True))   # a partial report must not mark the player done
        self.assertIs(out.result, report)
        self.assertTrue(out.report_run)
        self.assertTrue(is_publishable(out.result))

    async def test_timeout_then_failed_report_is_still_a_plain_failure(self):
        out = await self.job([res(("timeout",)), res(("timeout",), tier="report")], limit="15 min (default)", first_tier_fn=lambda p: "cached")
        self.assertEqual(len(self.runner.calls), 2)
        self.assertFalse(is_publishable(out.result))

    async def test_a_crash_in_the_report_run_leaves_the_plain_timeout_failure(self):
        calls = []

        async def run(request, **kw):
            calls.append(kw)
            self.clock.t += 840
            if len(calls) == 1:
                return res(("timeout",))
            raise RuntimeError("boom")

        with unittest.mock.patch.object(scout_job.logger, "exception"):
            out = await run_job(req(), run, limit_seconds=900, clock=self.clock, sleep=self.clock.sleep, stop_file=self.stop_file,
                                backstop_grace=5, first_tier_fn=lambda p: "cached", block_retries=0)
        self.assertEqual(len(calls), 2)
        self.assertFalse(is_publishable(out.result))

    async def test_a_hung_runner_is_not_retried(self):
        calls = []

        async def run(request, **kw):
            calls.append(kw)
            await asyncio.sleep(3600)

        out = await run_job(req(), run, limit_seconds=900, run_timeout=0.05, backstop_grace=0.05,
                            stop_file=self.stop_file, first_tier_fn=lambda p: "cached", block_retries=0)
        self.assertEqual(len(calls), 1)
        self.assertTrue(out.backstop_timeout)

    async def test_other_failures_in_default_mode_do_not_trigger_a_report_run(self):
        for problems in (("rate_limited",), ("pow_gate",), ("no_xlsx",)):
            out = await self.job([res(problems)], limit="15 min (default)", first_tier_fn=lambda p: "cached")
            self.assertEqual(len(self.runner.calls), 1, problems)
            self.assertFalse(out.report_run)

    async def test_bot_alts_flag_only_when_on(self):
        await self.job([res()], limit="15 min (default)", bot_alts=True, first_tier_fn=lambda p: "cached")
        self.assertEqual(self.runner.calls, [{"timeout": 840, "bot_alts": True}])


class TestBotPublishesAfterADefaultTimeout(unittest.IsolatedAsyncioTestCase):
    async def test_a_cold_player_that_times_out_still_gets_a_report_and_no_failure_message(self):
        from test_bot_handler import FakeResponder, make_result
        calls = []

        async def run(request, *, timeout, **kw):
            calls.append(kw.get("tier"))
            if len(calls) == 1:
                return make_result(problems=("timeout",), xlsx_path="", results=None, tier="cold")
            return make_result(problems=("crawl_capped",), tier="report")

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        service = ScoutService(CONFIG, ENTRIES, first_tier_fn=lambda p: "cached", run_fn=run, upload_fn=FakeUploader(), render_fn=FakeRenderer(),
                               db_path=os.path.join(tmp.name, "absent.db"), stop_file=os.path.join(tmp.name, "stop"))
        r = FakeResponder()
        await service.handle(42, r, player="Alice")
        self.assertEqual(calls, [None, "report"])
        statuses = r.texts("status")
        self.assertFalse(any("timed out" in t for t in statuses), statuses)
        self.assertTrue(statuses[-1].startswith("Scout results"))
        self.assertEqual(len(r.texts("post")), 1)                                  # the Excel link


class TestColdPlayerDefaultLimitRunsInChunks(JobTestCase):
    """A default (15 min) request for a player without cached data becomes 30 minutes of chunked work."""

    DEFAULT = "15 min (default)"

    def test_auto_chunk_limit_only_upgrades_a_cold_default(self):
        cold, cached = (lambda p: "cold"), (lambda p: "cached")
        self.assertEqual(scout_job.auto_chunk_limit(900, "A", cold), 1800)
        self.assertEqual(scout_job.auto_chunk_limit(900, "A", cached), 900)
        for other in (1800, 3600, 7200, None):  # explicit longer limits are never touched
            self.assertEqual(scout_job.auto_chunk_limit(other, "A", cold), other)

    def test_upgraded_limit_is_within_the_role_cap_and_labelled(self):
        self.assertLessEqual(scout_job.COLD_CHUNK_SECONDS, bot.ROLE_MAX_LIMIT_SECONDS)
        self.assertEqual(scout_job.limit_label_for(1800, self.DEFAULT), "30 min")
        self.assertEqual(scout_job.limit_label_for(900, self.DEFAULT), self.DEFAULT)
        self.assertEqual(scout_job.limit_label_for(None, "Until done"), "Until done")

    async def test_cold_default_runs_as_a_chunked_job_with_a_progress_message(self):
        rep = RecordingReporter()
        out = await self.job([res(TRUNC), res()], limit=self.DEFAULT, reporter=rep)
        self.assertTrue(out.multi)
        self.assertEqual(out.limit_label, "30 min")
        self.assertEqual(self.tiers(), ["long", "long"])            # long caps, like a longer limit
        self.assertTrue(all("progress" in c for c in self.runner.calls))
        self.assertEqual(self.runner.calls[0]["timeout"], scout_job.LONG_RUN_TIMEOUT)
        self.assertEqual(out.stop_reason, "done")
        self.assertEqual(out.runs, 2)
        self.assertTrue(rep.events and "Time: 0 min / 30 min" in rep.events[0][1], rep.events[:1])
        self.assertIn("Completed in 2 runs", out.notes()[0])

    async def test_cold_default_that_finishes_in_one_run_is_still_one_report(self):
        clean = res()
        out = await self.job([clean], limit=self.DEFAULT)
        self.assertIs(out.result, clean)
        self.assertEqual(out.runs, 1)

    async def test_cached_player_keeps_the_single_840_second_run(self):
        out = await self.job([res()], limit=self.DEFAULT, first_tier_fn=lambda p: "cached")
        self.assertEqual(self.runner.calls, [{"timeout": 840}])
        self.assertFalse(out.multi)
        self.assertEqual(out.limit_label, self.DEFAULT)

    async def test_time_limit_stops_the_job_at_30_minutes_and_reports_from_the_cache(self):
        report = res(tier="report")
        out = await self.job([res(("timeout",)), report], limit=self.DEFAULT, cost=10_000)
        self.assertEqual(self.tiers(), ["long", "report"])           # the chunk timed out, then the cache-only report run
        self.assertIs(out.result, report)
        self.assertTrue(out.report_run)
        self.assertEqual(out.stop_reason, "time_limit")
        self.assertLessEqual(self.clock.t - 1000.0, scout_job.COLD_CHUNK_SECONDS + scout_job.REPORT_TIMEOUT_MAX)
        self.assertIn("30 min time limit was reached", " ".join(out.notes()))

    async def test_failed_cache_report_after_a_timeout_is_not_published(self):
        out = await self.job([res(("timeout",)), res(("timeout",), tier="report")], limit=self.DEFAULT, cost=10_000)
        self.assertFalse(is_publishable(out.result))


class TestAutoContinue(JobTestCase):
    async def test_truncated_twice_then_clean_is_three_runs_one_result(self):
        clean = res()
        out = await self.job([res(TRUNC), res(CAPPED), clean])
        self.assertEqual(len(self.runner.calls), 3)
        self.assertIs(out.result, clean)
        self.assertEqual((out.runs, out.stop_reason, out.report_run), (3, "done", False))
        self.assertEqual(self.tiers(), ["long", "long", "long"])  # continuations use the long caps (500 requests)
        self.assertTrue(all("progress" in c for c in self.runner.calls))
        self.assertIn("Completed in 3 runs", out.notes()[0])

    async def test_pause_between_runs_but_not_before_first_or_after_last(self):
        sleeps = []

        async def sleep(s):
            sleeps.append(s)
            self.clock.t += s

        await self.job([res(TRUNC), res(TRUNC), res()], sleep=sleep)
        self.assertEqual(sum(sleeps), 60)  # two pauses of 30 s
        self.assertTrue(all(s <= 1 for s in sleeps))

    async def test_run_timeout_is_min_of_840_and_time_left(self):
        await self.job([res(TRUNC)] * 6, limit="30 min", cost=840)
        timeouts = [c["timeout"] for c in self.runner.calls]
        self.assertEqual(timeouts[0], 1500)  # long first-run tier needs the long timeout
        self.assertTrue(all(t <= 1500 for t in timeouts))
        self.assertLess(timeouts[1], 840)  # what was left of the 30 minutes (minus the report reserve)

    async def test_every_run_gets_the_long_timeout_when_the_first_tier_is_long(self):
        await self.job([res(TRUNC)] * 3 + [res()], limit="4 hours", cost=2000)
        timeouts = [c["timeout"] for c in self.runner.calls]
        self.assertEqual(timeouts[0], 1500)
        self.assertEqual(timeouts[1:4], [1500, 1500, 1500])

    async def test_extra_run_kwargs_reach_every_run_including_the_report_run(self):
        await self.job([res(TRUNC)] * 30, limit="30 min", run_kwargs={"skip_offformat": True, "replay_workers": 3})
        self.assertTrue(all(c["skip_offformat"] and c["replay_workers"] == 3 for c in self.runner.calls))
        self.assertEqual(self.runner.calls[-1]["tier"], "report")

    async def test_no_extra_kwargs_by_default(self):
        await self.job([res()], limit="15 min (default)", first_tier_fn=lambda p: "cached")
        self.assertEqual(self.runner.calls, [{"timeout": 840}])

    async def test_max_runs_scales_with_the_limit_when_not_given(self):
        out = await self.job([res(TRUNC)] * 200, limit="4 hours", cost=60)
        self.assertEqual((out.runs, out.stop_reason), (scout_job.scaled_max_runs(4 * 3600), "max_runs"))
        self.assertGreater(out.runs, 20)

    async def test_no_new_game_warning_is_tracked_not_acted_on(self):
        runs = [res(TRUNC, requests=250, fetches=0, games=0)] * 5 + [res(requests=250, fetches=0, games=0)]
        out = await self.job(runs, limit="4 hours", cost=60)
        self.assertEqual(out.stop_reason, "done")  # warn only, no auto-stop
        self.assertEqual(out.runs, 6)
        self.assertGreaterEqual(out.requests_since_gain, 600)
        self.assertTrue(any("requests since the last new game" in n for n in out.notes()))

    async def test_a_new_game_or_replay_fetch_resets_the_warning_counter(self):
        runs = [res(TRUNC, requests=250, fetches=0, games=0), res(TRUNC, requests=250, fetches=0, games=0),
                res(TRUNC, requests=250, fetches=0, games=3), res()]
        out = await self.job(runs, limit="4 hours", cost=60)
        self.assertLess(out.requests_since_gain, 600)

    async def test_continuing_run_keeps_going_after_one_timeout(self):
        out = await self.job([res(("timeout",), requests=30), res()])
        self.assertEqual((out.runs, out.stop_reason), (2, "done"))


class TestStopConditions(JobTestCase):
    async def test_rate_limited_stops_and_publishes_the_earlier_report(self):
        earlier = res(TRUNC)
        out = await self.job([earlier, res(("rate_limited",), xlsx=None)])
        self.assertEqual((out.runs, out.stop_reason, out.report_run), (2, "rate_limited", False))
        self.assertIs(out.result, earlier)
        self.assertIn("blocked the crawler", out.notes()[0])

    async def test_pow_gate_stops(self):
        out = await self.job([res(TRUNC), res(("pow_gate",))])
        self.assertEqual((out.runs, out.stop_reason), (2, "pow_gate"))

    async def test_nonzero_exit_and_no_xlsx_stop(self):
        for problems in (("nonzero_exit",), ("no_xlsx",)):
            out = await self.job([res(TRUNC), res(problems)])
            self.assertEqual(out.runs, 2, problems)
            self.assertTrue(is_publishable(out.result))  # falls back to the earlier report

    async def test_fatal_first_run_gets_a_cached_only_report_attempt_and_then_fails_plainly(self):
        out = await self.job([res(("rate_limited",), xlsx=None)])
        self.assertTrue(out.report_run)
        self.assertEqual(self.tiers(), ["long", "report"])
        self.assertFalse(is_publishable(out.result))

    async def test_no_progress_stops(self):
        out = await self.job([res(TRUNC), res(TRUNC, requests=0, fetches=0)])
        self.assertEqual((out.runs, out.stop_reason), (2, "no_progress"))

    async def test_a_run_that_timed_out_before_any_request_gets_another_try(self):
        # iekevik, 11 Dec: the first run spent its whole slice on local work, then the job stopped as "no progress"
        out = await self.job([res(("timeout",), requests=0, fetches=0), res()])
        self.assertEqual((out.runs, out.stop_reason), (2, "done"))

    async def test_two_consecutive_timeouts_stop(self):
        out = await self.job([res(("timeout",), xlsx=None)] * 5)
        self.assertEqual(out.stop_reason, "two_timeouts")
        self.assertEqual(out.runs, 2)

    async def test_a_clean_gap_resets_the_timeout_streak(self):
        out = await self.job([res(("timeout",)), res(TRUNC), res(("timeout",)), res()], limit="4 hours")
        self.assertEqual((out.runs, out.stop_reason), (4, "done"))

    async def test_time_limit_stops_and_notes_it(self):
        out = await self.job([res(TRUNC)] * 30, limit="30 min")
        self.assertEqual(out.stop_reason, "time_limit")
        self.assertIn("30 min time limit", out.notes()[0])
        self.assertLessEqual(self.clock.t - 1000.0, 30 * 60 + 600)

    async def test_safety_ceiling_for_until_done(self):
        out = await self.job([res(TRUNC)] * 100, limit="Until done", ceiling=2 * 3600)
        self.assertEqual(out.stop_reason, "safety_ceiling")
        self.assertIn("8 hour safety ceiling", out.notes()[0])

    async def test_default_ceiling_is_eight_hours(self):
        self.assertEqual(scout_job.SAFETY_CEILING, 8 * 3600)
        self.assertEqual(scout_job.MAX_RUNS, 20)
        self.assertEqual(scout_job.PAUSE_BETWEEN_RUNS, 30)

    async def test_max_runs(self):
        out = await self.job([res(TRUNC)] * 50, limit="4 hours", max_runs=3, cost=60)
        self.assertEqual((out.runs, out.stop_reason), (3, "max_runs"))

    async def test_crash_in_a_long_job_does_not_lose_the_earlier_report(self):
        earlier = res(TRUNC)
        state = {"n": 0}

        async def run(request, **kw):
            state["n"] += 1
            if state["n"] == 1:
                return earlier
            raise RuntimeError("boom")

        out = await run_job(req("2 hours"), run, limit_seconds=7200, clock=self.clock, sleep=self.clock.sleep,
                            stop_file=self.stop_file)
        self.assertIs(out.result, earlier)


class TestFinalCachedOnlyReport(JobTestCase):
    async def test_report_run_happens_at_the_limit_with_cached_only_settings(self):
        out = await self.job([res(TRUNC)] * 30, limit="30 min")
        # the last call is the report run
        last = self.runner.calls[-1]
        self.assertEqual(last["tier"], "report")
        self.assertIs(last["write_marker_on_clean"], False)
        self.assertGreaterEqual(last["timeout"], scout_job.REPORT_TIMEOUT_MIN)
        self.assertTrue(out.report_run)
        self.assertEqual([c.get("tier") for c in self.runner.calls[:-1]].count("report"), 0)
        self.assertIn("cached data only", " ".join(out.notes()))
        self.assertIn("lower bound", out.notes()[0])

    async def test_report_after_a_killed_run_is_published(self):
        report = res(TRUNC, job_id="report")
        out = await self.job([res(("timeout",), xlsx=None), res(("timeout",), xlsx=None), report])
        self.assertEqual(out.stop_reason, "two_timeouts")
        self.assertIs(out.result, report)
        self.assertEqual(self.tiers()[-1], "report")

    async def test_clean_job_has_no_report_run(self):
        out = await self.job([res(TRUNC), res()])
        self.assertFalse(out.report_run)
        self.assertNotIn("report", self.tiers())

    async def test_never_ends_with_nothing_when_report_fails_but_earlier_exists(self):
        earlier = res(TRUNC)
        out = await self.job([earlier, res(("timeout",), xlsx=None), res(("timeout",), xlsx=None),
                              res(("nonzero_exit",), xlsx=None)], limit="4 hours")
        self.assertIs(out.result, earlier)


class TestStopFile(JobTestCase):
    async def test_stale_stop_file_is_cleared_at_job_start_and_does_not_stop_it(self):
        open(self.stop_file, "w").close()
        out = await self.job([res(TRUNC), res()])
        self.assertEqual((out.runs, out.stop_reason), (2, "done"))
        self.assertFalse(os.path.exists(self.stop_file))

    async def test_stop_file_during_the_pause_stops_and_is_deleted(self):
        state = {"n": 0}

        async def sleep(s):
            self.clock.t += s
            state["n"] += 1
            if state["n"] == 5:
                open(self.stop_file, "w").close()

        out = await self.job([res(TRUNC)] * 10, sleep=sleep)
        self.assertEqual((out.runs, out.stop_reason), (1, "stopped"))
        self.assertFalse(os.path.exists(self.stop_file))
        self.assertTrue(out.report_run)  # still ends with a report
        self.assertIn("stop file", out.notes()[0])

    async def test_stop_file_between_runs(self):
        self.runner = ScriptedRunner(self.clock, [res(TRUNC)] * 10)
        orig = self.runner.__call__

        async def run(request, **kw):
            out = await orig(request, **kw)
            open(self.stop_file, "w").close()  # appears while the run goes
            return out

        out = await run_job(req("2 hours"), run, limit_seconds=7200, clock=self.clock, sleep=self.clock.sleep,
                            stop_file=self.stop_file)
        self.assertEqual((out.runs, out.stop_reason), (1, "stopped"))

    async def test_next_job_is_not_killed_by_a_used_stop_file(self):
        async def sleep(s):
            self.clock.t += s
            open(self.stop_file, "w").close()

        await self.job([res(TRUNC)] * 3, sleep=sleep)
        self.assertFalse(os.path.exists(self.stop_file))
        out = await self.job([res(TRUNC), res()])
        self.assertEqual(out.stop_reason, "done")


class RecordingReporter:
    def __init__(self):
        self.events = []

    async def start(self, text):
        self.events.append(("start", text))

    async def update(self, text):
        self.events.append(("update", text))

    async def finish(self):
        self.events.append(("finish", None))


class TestProgressAndEta(JobTestCase):
    def state(self, **kw):
        s = JobState("Alice", "2 hours", 7200, 1000.0, 1000.0 + 7200, self.clock, run_no=2)
        for k, v in kw.items():
            setattr(s, k, v)
        return s

    def replay_phase(self, n=20, will=100, missing=100, gap=2.0, capped=False):
        p = RunProgress(self.clock)
        p.phase, p.replay_fetches, p.will_fetch, p.missing_logs, p.crawl_capped = "replays", n, will, missing, capped
        p.replay_times.extend(1000.0 + i * gap for i in range(n))
        return p

    def test_estimating_during_forum_crawl_and_search(self):
        for phase in ("forum", "search"):
            p = RunProgress(self.clock)
            p.phase, p.requests = phase, 40
            text = format_progress(self.state(progress=p), 1060.0)
            self.assertIn("estimating...", text)
            self.assertNotIn("min left", text)

    def test_estimating_when_too_few_replay_samples(self):
        p = self.replay_phase(n=3)
        self.assertIn("estimating...", format_progress(self.state(progress=p), 1100.0))

    def test_eta_in_replay_phase_from_measured_throughput(self):
        p = self.replay_phase(n=20, will=100, missing=100, gap=2.0)  # 0.5 fetch/s, 80 left -> 160 s + 30 s
        eta = estimate_eta(self.state(progress=p), 1100.0)
        self.assertAlmostEqual(eta, 190.0, delta=1)
        self.assertIn("about 3 min left (estimate)", format_progress(self.state(progress=p), 1100.0))

    def test_eta_counts_the_extra_runs_when_more_logs_are_missing(self):
        one = estimate_eta(self.state(progress=self.replay_phase(missing=100)), 1100.0)
        three = estimate_eta(self.state(progress=self.replay_phase(missing=300)), 1100.0)
        self.assertGreater(three, one + 2 * 100 * 2.0)

    def test_eta_is_capped_at_the_time_limit(self):
        s = self.state(progress=self.replay_phase(missing=5000, gap=2.0))
        s.deadline = 1100.0 + 600
        self.assertEqual(estimate_eta(s, 1100.0), 600.0)

    def test_estimating_when_the_forum_crawl_was_capped(self):
        p = self.replay_phase(capped=True)
        self.assertIsNone(estimate_eta(self.state(progress=p), 1100.0))

    def test_text_has_run_time_requests_fetches_games(self):
        p = self.replay_phase()
        p.requests = 123
        text = format_progress(self.state(progress=p, run_no=3, done_requests=200, done_fetches=100, games=42), 1000 + 47 * 60)
        for part in ("run 3", "47 min / 2 hours", "Requests: 323", "replay fetches: 120", "games so far: 42"):
            self.assertIn(part, text)

    def test_report_phase_text(self):
        self.assertIn("final report", format_progress(self.state(reporting=True), 1100.0))

    def test_format_wait(self):
        self.assertEqual(format_wait(7000), "up to 2 h")
        self.assertEqual(format_wait(3600), "up to 1 h")
        self.assertEqual(format_wait(25 * 60), "up to 25 min")

    async def test_reporter_started_updated_and_finished_for_long_jobs(self):
        rep = RecordingReporter()

        async def slow(request, **kw):
            await asyncio.sleep(0.12)
            self.clock.t += 840
            return res()

        out = await run_job(req("2 hours"), slow, limit_seconds=7200, clock=self.clock, sleep=self.clock.sleep,
                            stop_file=self.stop_file, reporter=rep, interval=0.02)
        kinds = [k for k, _ in rep.events]
        self.assertEqual(kinds[0], "start")
        self.assertIn("update", kinds)
        self.assertEqual(kinds[-1], "finish")
        self.assertEqual(out.stop_reason, "done")

    async def test_default_job_posts_no_progress_message(self):
        rep = RecordingReporter()
        await self.job([res()], limit="15 min (default)", reporter=rep, first_tier_fn=lambda p: "cached")
        self.assertEqual(rep.events, [])

    async def test_reporter_finished_even_when_the_job_is_cancelled(self):
        rep = RecordingReporter()

        async def hang(request, **kw):
            await asyncio.sleep(3600)

        task = asyncio.create_task(run_job(req("2 hours"), hang, limit_seconds=7200, clock=self.clock,
                                           sleep=self.clock.sleep, stop_file=self.stop_file, reporter=rep,
                                           interval=0.01))
        await asyncio.sleep(0.05)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(rep.events[-1][0], "finish")


class TestProgressMessage(unittest.IsolatedAsyncioTestCase):
    async def test_posts_edits_only_changed_text_and_deletes(self):
        responder = MagicMock()
        responder.progress_post = AsyncMock(return_value="MSG")
        responder.progress_edit = AsyncMock()
        responder.progress_delete = AsyncMock()
        pm = ProgressMessage(responder)
        await pm.start("a")
        await pm.update("a")  # unchanged: no edit
        await pm.update("b")
        await pm.finish()
        await pm.finish()  # idempotent
        responder.progress_post.assert_awaited_once_with("a")
        responder.progress_edit.assert_awaited_once_with("MSG", "b")
        responder.progress_delete.assert_awaited_once_with("MSG")

    async def test_failed_post_means_no_edits_and_no_delete(self):
        responder = MagicMock()
        responder.progress_post = AsyncMock(return_value=None)
        responder.progress_edit = AsyncMock()
        responder.progress_delete = AsyncMock()
        pm = ProgressMessage(responder)
        await pm.start("a")
        await pm.update("b")
        await pm.finish()
        responder.progress_edit.assert_not_called()
        responder.progress_delete.assert_not_called()

    def test_default_interval_is_30_seconds(self):
        self.assertEqual(scout_job.PROGRESS_INTERVAL, 30)


class FakeResponder:
    def __init__(self):
        self.events = []

    async def reject(self, text):
        self.events.append(("reject", text))

    async def defer(self):
        self.events.append(("defer", None))

    async def status(self, text):
        self.events.append(("status", text))

    async def post(self, text):
        self.events.append(("post", text))

    async def post_view(self, text, view):
        self.events.append(("post_view", text))

    async def whisper(self, text):
        self.events.append(("whisper", text))

    async def progress_post(self, text):
        self.events.append(("progress_post", text))
        return "MSG"

    async def progress_edit(self, message, text):
        self.events.append(("progress_edit", text))

    async def progress_delete(self, message):
        self.events.append(("progress_delete", message))

    def texts(self, kind):
        return [t for k, t in self.events if k == kind]


class TestServiceLongJob(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = FakeClock()
        self.uploader = FakeUploader()

    def service(self, script, **kw):
        self.runner = ScriptedRunner(self.clock, script)
        args = dict(run_fn=self.runner, upload_fn=self.uploader, render_fn=FakeRenderer(),
                    db_path=os.path.join(self.tmp.name, "absent.db"), clock=self.clock, sleep=self.clock.sleep,
                    stop_file=os.path.join(self.tmp.name, "scout_stop"), backstop_grace=5,
                    first_tier_fn=lambda p: "cached")
        args.update(kw)
        return ScoutService(CONFIG, ENTRIES, **args)

    async def test_three_runs_publish_once_with_note_and_no_intermediate_results(self):
        results = make_results()
        script = [res(TRUNC), res(TRUNC), RunResult(True, (), "cold", "j", 0, XLSX, results=results)]
        service = self.service(script)
        r = FakeResponder()
        await service.handle(42, r, player="Alice", time_limit="2 hours")
        self.assertEqual(len(self.runner.calls), 3)
        summaries = [t for t in r.texts("status") if t.startswith("Scout results")]
        self.assertEqual(len(summaries), 1)
        self.assertIn("Completed in 3 runs", summaries[0])
        self.assertEqual(self.uploader.calls, [XLSX])  # one upload
        self.assertEqual(len(r.texts("post")), 1)
        kinds = [k for k, _ in r.events]
        self.assertEqual(kinds.count("progress_post"), 1)
        self.assertEqual(kinds.count("progress_delete"), 1)
        self.assertLess(kinds.index("progress_delete"), kinds.index("post"))
        self.assertFalse(service.semaphore.locked())
        self.assertIsNone(service.job_deadline)

    async def test_default_limit_has_no_progress_message_and_no_note(self):
        results = make_results()
        service = self.service([RunResult(True, (), "cold", "j", 0, XLSX, results=results)])
        r = FakeResponder()
        await service.handle(42, r, player="Alice")
        self.assertEqual(r.texts("progress_post"), [])
        self.assertNotIn("Completed in", r.texts("status")[-1])
        self.assertEqual(self.runner.calls, [{"timeout": 840}])

    async def test_invalid_time_limit_is_rejected_before_anything_runs(self):
        service = self.service([res()])
        r = FakeResponder()
        await service.handle(42, r, player="Alice", time_limit="9 days")
        self.assertEqual([k for k, _ in r.events], ["reject"])
        self.assertEqual(self.runner.calls, [])

    async def test_queued_user_is_told_how_long_the_running_job_may_take(self):
        gate = asyncio.Event()

        async def run(request, **kw):
            await gate.wait()
            return RunResult(True, (), "cold", "j", 0, XLSX, results=make_results())

        service = self.service([res()], run_fn=run)
        a, b = FakeResponder(), FakeResponder()
        ta = asyncio.create_task(service.handle(42, a, player="Alice", time_limit="2 hours"))
        for _ in range(20):
            await asyncio.sleep(0)
        tb = asyncio.create_task(service.handle(42, b, player="Bob"))
        for _ in range(20):
            await asyncio.sleep(0)
        queued = b.texts("status")[0]
        self.assertTrue(queued.startswith("You are #1 in line."), queued)
        self.assertIn("Estimated wait: up to 2 h", queued)
        gate.set()
        await asyncio.gather(ta, tb)

    async def test_queue_message_has_an_estimate_behind_a_short_job(self):
        gate = asyncio.Event()

        async def run(request, **kw):
            await gate.wait()
            return RunResult(True, (), "cold", "j", 0, XLSX, results=make_results())

        service = self.service([res()], run_fn=run)
        b = FakeResponder()
        ta = asyncio.create_task(service.handle(42, FakeResponder(), player="Alice"))
        for _ in range(20):
            await asyncio.sleep(0)
        tb = asyncio.create_task(service.handle(42, b, player="Bob"))
        for _ in range(20):
            await asyncio.sleep(0)
        self.assertTrue(b.texts("status")[0].startswith("You are #1 in line. Estimated wait: up to "), b.texts("status")[0])
        gate.set()
        await asyncio.gather(ta, tb)


class TestServiceColdDefault(unittest.IsolatedAsyncioTestCase):
    """The bot side: message, backup and queue estimate for the upgraded job."""

    setUp = TestServiceLongJob.setUp
    service = TestServiceLongJob.service

    def cold_service(self, script, **kw):
        self.backups = []
        return self.service(script, first_tier_fn=lambda p: "cold", backup_fn=self.backups.append, **kw)

    async def test_cold_default_announces_chunks_posts_progress_and_backs_up(self):
        service = self.cold_service([res(TRUNC), RunResult(True, (), "cold", "j", 0, XLSX, results=make_results())])
        r = FakeResponder()
        await service.handle(42, r, player="Alice")
        first = r.texts("status")[0]
        self.assertIn("for up to 30 min", first)
        self.assertIn("no cached data", first)
        self.assertEqual(len(self.backups), 1)                      # a long job: database backup first
        self.assertEqual(len(r.texts("progress_post")), 1)
        self.assertEqual(len(self.runner.calls), 2)
        self.assertEqual(len(r.texts("post")), 1)                   # still one report

    async def test_cached_default_is_unchanged(self):
        service = self.service([RunResult(True, (), "cold", "j", 0, XLSX, results=make_results())])
        r = FakeResponder()
        await service.handle(42, r, player="Alice")
        self.assertEqual(r.texts("status")[0], "Running scout for `Alice`. This can take several minutes.")
        self.assertEqual(r.texts("progress_post"), [])

    async def test_queue_estimate_counts_30_minutes_for_a_cold_default_job(self):
        gate = asyncio.Event()

        async def run(request, **kw):
            await gate.wait()
            return RunResult(True, (), "cold", "j", 0, XLSX, results=make_results())

        service = self.cold_service([res()], run_fn=run)
        b = FakeResponder()
        ta = asyncio.create_task(service.handle(42, FakeResponder(), player="Alice"))
        for _ in range(20):
            await asyncio.sleep(0)
        tb = asyncio.create_task(service.handle(42, b, player="Bob"))
        for _ in range(20):
            await asyncio.sleep(0)
        self.assertIn("Estimated wait: up to 30 min", b.texts("status")[0])
        gate.set()
        await asyncio.gather(ta, tb)

    async def test_role_member_default_is_chunked_but_a_2_hour_request_is_still_refused(self):
        cfg = BotConfig(token="T", guild_id=1, allowed_user_ids=frozenset(), role_id=777)
        service = self.cold_service([RunResult(True, (), "cold", "j", 0, XLSX, results=make_results())])
        service.config = cfg
        r = FakeResponder()
        await service.handle(55, r, player="Alice", role_ids=[777])
        self.assertIn("for up to 30 min", r.texts("status")[0])
        r2 = FakeResponder()
        await service.handle(56, r2, player="Alice", time_limit="2 hours", role_ids=[777])
        self.assertEqual([k for k, _ in r2.events], ["reject"])
        self.assertEqual(r2.events[0][1], bot.ROLE_LIMIT_MESSAGE)


class TestDiscordFallbackAndProgressChannel(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import unittest.mock
        from test_bot_handler import NOW
        patcher = unittest.mock.patch.object(bot, "_utcnow", lambda: NOW)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_progress_message_always_goes_to_the_channel_without_a_ping(self):
        i = make_interaction(age=timedelta(minutes=1))
        r = bot.InteractionResponder(i)
        await r.progress_post("x")
        i.channel.send.assert_awaited_once()
        self.assertEqual(i.channel.send.call_args[0][0], "x")  # no <@id> mention prefix
        i.followup.send.assert_not_called()

    async def test_progress_post_does_not_use_up_the_requesters_ping(self):
        i = make_interaction(age=timedelta(minutes=14, seconds=30))
        r = bot.InteractionResponder(i)
        await r.progress_post("progress")
        await r.status("summary")
        texts = [c[0][0] for c in i.channel.send.call_args_list]
        self.assertEqual(texts, ["progress", "<@42> summary"])

    async def test_delete_failure_falls_back_to_an_edit(self):
        import discord
        i = make_interaction(age=timedelta(minutes=1))
        r = bot.InteractionResponder(i)
        msg = MagicMock()
        msg.delete = AsyncMock(side_effect=discord.HTTPException(MagicMock(status=500, reason="x"), "x"))
        msg.edit = AsyncMock()
        await r.progress_delete(msg)
        msg.edit.assert_awaited_once()

    async def test_edit_failure_is_swallowed(self):
        import discord
        i = make_interaction(age=timedelta(minutes=1))
        r = bot.InteractionResponder(i)
        msg = MagicMock()
        msg.edit = AsyncMock(side_effect=discord.HTTPException(MagicMock(status=429, reason="x"), "x"))
        await r.progress_edit(msg, "t")  # must not raise

    async def test_final_report_after_14_minutes_still_goes_to_the_channel(self):
        i = make_interaction(age=timedelta(minutes=14, seconds=30))
        clock = FakeClock()
        runner = ScriptedRunner(clock, [RunResult(True, (), "cold", "j", 0, XLSX, results=make_results())])
        service = ScoutService(CONFIG, ENTRIES, first_tier_fn=lambda p: "cached", run_fn=runner, upload_fn=FakeUploader(),
                               render_fn=FakeRenderer(), db_path="/nonexistent/scout.db",
                               clock=clock, sleep=clock.sleep, progress_interval=1000)
        await service.handle(42, bot.InteractionResponder(i), player="Alice", time_limit="1 hour")
        texts = [c[0][0] for c in i.channel.send.call_args_list]
        self.assertTrue(any(t.startswith("Scout results") or "Scout results" in t for t in texts))
        i.edit_original_response.assert_not_called()


if __name__ == "__main__":
    unittest.main()


class TestMarkedPlayerFirstTier(JobTestCase):
    async def test_cached_marker_keeps_the_small_first_tier(self):
        await self.job([res()], first_tier_fn=lambda p: "cached")
        self.assertNotIn("tier", self.runner.calls[0])
        self.assertEqual(self.runner.calls[0]["timeout"], 840)


class TestBlockRetry(JobTestCase):
    def blocked(self, kind="rate_limited"):
        return res((kind,), xlsx=None, requests=21, fetches=0)

    async def test_transient_block_is_retried_after_a_pause_then_succeeds(self):
        sleeps = []

        async def sleep(s):
            sleeps.append(s)
            self.clock.t += s

        out = await self.job([self.blocked(), res()], sleep=sleep, block_retries=2, block_pause=300)
        self.assertEqual((out.runs, out.stop_reason, out.block_retries), (2, "done", 1))
        self.assertGreaterEqual(sum(sleeps), 300)

    async def test_gives_up_after_the_retries_and_says_why(self):
        out = await self.job([self.blocked("pow_gate")] * 5, block_retries=2, block_pause=300)
        self.assertEqual((out.runs, out.stop_reason, out.block_retries), (3, "pow_gate", 2))
        text = "\n".join(out.notes())
        self.assertIn("proof-of-work", text)
        self.assertIn("retried 2x", text)
        self.assertIn("cached data only", text)

    async def test_default_single_run_job_does_not_retry(self):
        out = await self.job([self.blocked()] * 3, limit="15 min (default)", block_retries=2,
                              first_tier_fn=lambda p: "cached")
        self.assertEqual(out.runs, 1)

    async def test_stop_file_during_the_block_pause_stops(self):
        async def sleep(s):
            open(self.stop_file, "w").close()
            self.clock.t += s

        out = await self.job([self.blocked()] * 3, sleep=sleep, block_retries=2)
        self.assertEqual(out.stop_reason, "stopped")
        self.assertEqual(out.runs, 1)


class TestContinuationFetchCap(JobTestCase):
    def test_arithmetic(self):
        # 1500 - 150 - 60 - 100 x 2.06 = 1084 s; 1084 / 1.6 = 677 -> capped at 600
        self.assertEqual(scout_job.continuation_fetch_cap(1500), 600)
        self.assertEqual(scout_job.continuation_fetch_cap(500), 100)  # small timeout: never below the long cap
        self.assertEqual(scout_job.continuation_fetch_cap(1000), 365)  # (1000-150-60-206)/1.6 = 365

    def test_first_run_arithmetic_keeps_time_for_the_whole_request_budget(self):
        # 1500 - 150 - 60 - 500 x 2.06 = 260 s; 260 / 1.6 = 162
        self.assertEqual(scout_job.first_fetch_cap(1500), 162)
        self.assertEqual(scout_job.first_fetch_cap(900), 100)  # never below the long cap
        self.assertEqual(scout_job.first_fetch_cap(100_000), 600)

    async def test_a_cached_players_first_run_keeps_its_own_cap(self):
        await self.job([res()], first_tier_fn=lambda p: "cached")
        self.assertNotIn("max_replay_fetches", self.runner.calls[0])

    async def test_many_missing_logs_raise_the_cap_and_lower_the_request_budget(self):
        first = res(TRUNC)
        first = dataclasses.replace(first, missing_logs=1997)
        await self.job([first, res()])
        second = self.runner.calls[1]
        self.assertEqual((second["max_replay_fetches"], second["max_requests"]), (600, 100))
        self.assertEqual(self.runner.calls[0]["max_replay_fetches"], 162)  # cold first run: see first_fetch_cap
        self.assertNotIn("max_requests", self.runner.calls[0])

    async def test_capped_crawl_keeps_the_normal_long_caps(self):
        first = dataclasses.replace(res(CAPPED), missing_logs=1997)
        await self.job([first, res()])
        self.assertNotIn("max_replay_fetches", self.runner.calls[1])
