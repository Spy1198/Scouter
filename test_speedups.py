"""Tests for the long-scout speed-ups: A1 subforum filter, B parallel replay-log fetches, C crawl-plan ETA and the
no-new-games warning, D scaled run limit, E long continuation runs. Fake DB / fetchers / clock: no network."""

import test_support  # noqa: F401  (installs the stdin guard: a test must never block on input())
import json
import os
import random
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace

import scout_job
import scout_runner
from bot_config import BotConfig, ConfigError, load_config
from crawler import SmogonCrawler, extract_reply_counts, extract_threads_from_subforum
from replay_fetch_pool import HostRateLimiter, fetch_logs_in_order
from scout_job import JobState, estimate_forum, format_progress, scaled_max_runs
from scout_runner import LONG_CAPS, LONG_RUN_TIMEOUT, LONG_TIER, RunProgress, build_argv
from subforum_filter import can_hold, filter_candidates
from test_scout_runner import make_request

HERE = os.path.dirname(os.path.abspath(__file__))


class TestSubforumFilter(unittest.TestCase):
    def test_explicit_conflicts_are_skipped_for_gen9ou(self):
        for name in ["Old Gen Metagames Circuits", "Gen 8 OU Archive", "Gen 8 UU Archive", "Gen 9 UU Archive",
                     "Gen 9 RU Archive", "Gen 9 Ubers Archive", "ORAS Tournament Archive", "ADV Tournament Archive",
                     "National Dex Archive", "NatDex AMs Archives", "SS NatDex Archive",
                     "2011 - 2013 Local Tournaments", "2014 - 2018 Local Tournaments"]:
            ok, reason = can_hold(name, "gen9ou", 2024)
            self.assertFalse(ok, name)
            self.assertTrue(reason, name)

    def test_neutral_unnamed_and_matching_names_are_kept(self):
        for name in ["Tournaments", "Smogon Tour", "Smogon Masters", "Smogon Premier League", "Gen 9 OU Archive",
                     "Tournament Archive", "Français", "中文", "", "   ", "Smogon Metagames Circuits",
                     "PS! Tournaments", "OverUsed", "Official Smogon Tournament", "World Cup of Pokemon"]:
            self.assertEqual(can_hold(name, "gen9ou", 2024), (True, ""), name)

    def test_gen8_request_keeps_old_gen_and_gen8_forums(self):
        self.assertTrue(can_hold("Old Gen Metagames Circuits", "gen8ou", 2024)[0])
        self.assertTrue(can_hold("Gen 8 OU Archive", "gen8ou", 2024)[0])
        self.assertFalse(can_hold("Gen 9 OU Archive", "gen8ou", 2024)[0])
        self.assertFalse(can_hold("Gen 8 UU Archive", "gen8ou", 2024)[0])

    def test_natdex_format_keeps_natdex_forums(self):
        self.assertTrue(can_hold("National Dex Archive", "gen9nationaldex", 2024)[0])

    def test_year_range_only_skips_when_it_ends_before_since(self):
        self.assertFalse(can_hold("2011 - 2013 Local Tournaments", "gen9ou", 2024)[0])
        self.assertTrue(can_hold("2011 - 2013 Local Tournaments", "gen9ou", 2010)[0])
        self.assertTrue(can_hold("2011 - 2013 Local Tournaments", "gen9ou", None)[0])

    def test_unparseable_format_skips_nothing(self):
        for fmt in ("", "vgc2026", "weird"):
            self.assertTrue(can_hold("Old Gen Metagames Circuits", fmt, 2024)[0])

    def test_filter_candidates_preserves_order_and_reports_every_skip(self):
        cands = [{"id": "1", "name": "Tournaments"}, {"id": "2", "name": "Old Gen Metagames Circuits"},
                 {"id": "3", "name": "Smogon Masters"}, {"id": "4", "name": "Gen 9 UU Archive"}]
        kept, skipped = filter_candidates(cands, "gen9ou", 2024)
        self.assertEqual([c["id"] for c in kept], ["1", "3"])
        self.assertEqual([s["id"] for s in skipped], ["2", "4"])
        self.assertTrue(all(set(s) == {"id", "name", "reason"} for s in skipped))

    def test_real_subforums_json_keeps_the_yield_forums_for_gen9ou(self):
        with open(os.path.join(HERE, "subforums.json"), encoding="utf-8") as f:  # read-only
            entries = json.load(f)["subforums"]
        kept, skipped = filter_candidates(entries, "gen9ou", 2024)
        kept_ids = {c["id"] for c in kept}
        for needed in ("34", "49", "726", "739", "841", "864", "474", "698", "959", "130"):
            self.assertIn(needed, kept_ids, needed)
        self.assertIn("475", {s["id"] for s in skipped})
        self.assertEqual(len(kept) + len(skipped), len(entries))


class TestScoutPyFlags(unittest.TestCase):
    def parse(self, *extra):
        import sys
        from unittest import mock
        import scout
        with mock.patch.object(sys, "argv", ["scout.py", "--player=A", *extra]):
            return scout.parse_args()

    def test_defaults_are_off(self):
        args = self.parse()
        self.assertFalse(args.skip_offformat_subforums)
        self.assertEqual(args.replay_workers, 1)

    def test_flags_parse(self):
        args = self.parse("--skip-offformat-subforums", "--replay-workers=3")
        self.assertTrue(args.skip_offformat_subforums)
        self.assertEqual(args.replay_workers, 3)

    def test_worker_count_is_bounded(self):
        for bad in ("0", "5", "-1"):
            with self.assertRaises(SystemExit):
                self.parse(f"--replay-workers={bad}")


class TestBuildArgvFlags(unittest.TestCase):
    def test_off_by_default(self):
        argv = build_argv(make_request(), "/tmp/j.json", "cold", python="PY")
        self.assertNotIn("--skip-offformat-subforums", argv)
        self.assertFalse([a for a in argv if a.startswith("--replay-workers")])

    def test_on(self):
        argv = build_argv(make_request(), "/tmp/j.json", "cold", python="PY", skip_offformat=True, replay_workers=3)
        self.assertIn("--skip-offformat-subforums", argv)
        self.assertIn("--replay-workers=3", argv)

    def test_explicit_tour_is_never_filtered(self):
        argv = build_argv(make_request(tour=["475"]), "/tmp/j.json", "cold", python="PY", skip_offformat=True)
        self.assertNotIn("--skip-offformat-subforums", argv)

    def test_one_worker_adds_no_flag(self):
        argv = build_argv(make_request(), "/tmp/j.json", "cold", python="PY", replay_workers=1)
        self.assertFalse([a for a in argv if a.startswith("--replay-workers")])


class TestBotConfigSwitches(unittest.TestCase):
    def cfg(self, **env):
        base = {"SCOUT_BOT_TOKEN": "t", "SCOUT_GUILD_ID": "1", "SCOUT_ALLOWED_USER_IDS": "2"}
        base.update(env)
        return load_config(os.path.join(tempfile.gettempdir(), "no-such-bot.env"), environ=base)

    def test_defaults_off(self):
        c = self.cfg()
        self.assertFalse(c.skip_offformat)
        self.assertEqual(c.replay_workers, 1)
        c = BotConfig(token="t", guild_id=1, allowed_user_ids=frozenset({2}))
        self.assertFalse(c.skip_offformat)
        self.assertEqual(c.replay_workers, 1)

    def test_on(self):
        c = self.cfg(SCOUT_SKIP_OFFFORMAT="1", SCOUT_REPLAY_WORKERS="3")
        self.assertTrue(c.skip_offformat)
        self.assertEqual(c.replay_workers, 3)

    def test_bad_worker_counts_fail_at_startup(self):
        for bad in ("0", "9", "x", "-2"):
            with self.assertRaises(ConfigError):
                self.cfg(SCOUT_REPLAY_WORKERS=bad)


class FakeClock:
    def __init__(self):
        self.t = 0.0
        self.sleeps = []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


class TestReplayPool(unittest.TestCase):
    def test_results_come_back_in_input_order_whatever_the_fetch_order(self):
        ids = [f"r{i}" for i in range(40)]
        rnd = random.Random(7)
        delays = {i: rnd.random() * 0.02 for i in ids}

        def fetch(rid, delay=0.5):
            time.sleep(delays[rid])
            return {"id": rid}

        limiter = HostRateLimiter(min_interval=0.0)
        out = list(fetch_logs_in_order(ids, fetch, workers=4, limiter=limiter))
        self.assertEqual([r for r, _ in out], ids)
        self.assertEqual([d["id"] for _, d in out], ids)

    def test_identical_to_serial(self):
        ids = [f"r{i}" for i in range(15)]
        fetch = lambda rid, delay=0.5: {"id": rid, "n": len(rid)}
        serial = [(rid, fetch(rid)) for rid in ids]
        parallel = list(fetch_logs_in_order(ids, fetch, workers=3, limiter=HostRateLimiter(0.0)))
        self.assertEqual(serial, parallel)

    def test_in_flight_never_exceeds_workers(self):
        lock, state = threading.Lock(), {"now": 0, "max": 0}

        def fetch(rid, delay=0.5):
            with lock:
                state["now"] += 1
                state["max"] = max(state["max"], state["now"])
            time.sleep(0.01)
            with lock:
                state["now"] -= 1
            return {"id": rid}

        list(fetch_logs_in_order([f"r{i}" for i in range(30)], fetch, workers=3, limiter=HostRateLimiter(0.0)))
        self.assertLessEqual(state["max"], 3)
        self.assertGreaterEqual(state["max"], 2)

    def test_look_ahead_window_is_bounded(self):
        started = []
        gate = threading.Event()

        def fetch(rid, delay=0.5):
            started.append(rid)
            gate.wait(2)
            return {"id": rid}

        it = fetch_logs_in_order([f"r{i}" for i in range(100)], fetch, workers=2, limiter=HostRateLimiter(0.0))
        timer = threading.Timer(0.2, gate.set)
        timer.start()
        first = next(it)
        timer.cancel()
        self.assertEqual(first[0], "r0")
        self.assertLessEqual(len(started), 2 * 4 + 2 + 1)  # window + the ones consumed so far
        gate.set()
        list(it)

    def test_limiter_spaces_request_starts_across_threads(self):
        clock = FakeClock()
        limiter = HostRateLimiter(min_interval=0.5, clock=clock, sleep=clock.sleep)
        starts = []
        for _ in range(5):
            limiter.acquire()
            starts.append(clock.t)
        self.assertEqual(starts, [0.0, 0.5, 1.0, 1.5, 2.0])

    def test_pause_delays_the_next_start_for_everyone(self):
        clock = FakeClock()
        limiter = HostRateLimiter(min_interval=0.5, clock=clock, sleep=clock.sleep)
        limiter.acquire()
        limiter.pause(2.0)
        limiter.acquire()
        self.assertEqual(clock.t, 2.0)

    def test_empty_result_pauses_the_host(self):
        clock = FakeClock()
        limiter = HostRateLimiter(min_interval=0.0, clock=clock, sleep=clock.sleep)
        out = list(fetch_logs_in_order(["a", "b"], lambda rid, delay=0.5: {}, workers=1, limiter=limiter))
        self.assertEqual(out, [("a", {}), ("b", {})])
        self.assertGreater(clock.sleeps and sum(clock.sleeps) or 0, 0)

    def test_fetch_error_is_raised_in_turn(self):
        def fetch(rid, delay=0.5):
            if rid == "b":
                raise RuntimeError("boom")
            return {"id": rid}

        it = fetch_logs_in_order(["a", "b", "c"], fetch, workers=2, limiter=HostRateLimiter(0.0))
        self.assertEqual(next(it)[0], "a")
        with self.assertRaises(RuntimeError):
            next(it)


class TestPoolMatchesSerialSaveOrder(unittest.TestCase):
    def test_save_order_is_input_order(self):
        ids = [f"gen9ou-{i}" for i in range(12)]
        fetch = lambda rid, delay=0.5: {"id": rid}
        saved_serial = [rid for rid, d in ((rid, fetch(rid)) for rid in ids) if d]
        saved_parallel = [rid for rid, d in fetch_logs_in_order(ids, fetch, workers=4, limiter=HostRateLimiter(0.0)) if d]
        self.assertEqual(saved_serial, saved_parallel)


LISTING = """
<div class="structItem structItem--thread js-threadListItem-11"><div class="structItem-cell structItem-cell--main">
 <div class="structItem-title"><a href="/forums/threads/big.11/" data-xf-init="preview-tooltip">SV OU Cup - Round 1</a></div></div>
 <div class="structItem-cell structItem-cell--meta"><dl class="pairs pairs--justified"><dt>Replies</dt><dd>60</dd></dl>
 <dl class="pairs pairs--justified structItem-minor"><dt>Views</dt><dd>23K</dd></dl></div></div>
<div class="structItem structItem--thread js-threadListItem-12"><div class="structItem-cell structItem-cell--main">
 <div class="structItem-title"><a href="/forums/threads/small.12/" data-xf-init="preview-tooltip">Signups</a></div></div>
 <div class="structItem-cell structItem-cell--meta"><dl class="pairs pairs--justified"><dt>Replies</dt><dd>1.2K</dd></dl></div></div>
<div class="structItem structItem--thread js-threadListItem-13"><div class="structItem-cell structItem-cell--main">
 <div class="structItem-title"><a href="/forums/threads/nometa.13/" data-xf-init="preview-tooltip">No count</a></div></div></div>
"""


class TestReplyCounts(unittest.TestCase):
    def test_counts_parsed(self):
        self.assertEqual(extract_reply_counts(LISTING), {"11": 60, "12": 1200})

    def test_thread_dicts_are_unchanged(self):
        threads = extract_threads_from_subforum(LISTING)
        self.assertTrue(all(set(t) == {"thread_id", "title", "url", "last_post_date", "round_label", "prefix"} for t in threads))

    def test_real_fixture_has_no_crash(self):
        with open(os.path.join(HERE, "fixtures", "subforum_listing.html"), encoding="utf-8") as f:
            self.assertIsInstance(extract_reply_counts(f.read()), dict)


class FakePlanDb:
    def __init__(self, changed=(), cached=()):
        self.changed, self.cached = set(changed), set(cached)

    def thread_needs_recheck(self, thread_id, last_post_date):
        return thread_id in self.changed

    def get_cached_page(self, url):
        return {"content": "x"} if url in self.cached else None

    def cached_page_state(self, url):
        return url in self.cached, None


class TestCrawlPlanLine(unittest.TestCase):
    def plan(self, db, **kw):
        threads = [{"thread_id": "11", "title": "SV OU Cup - Round 1", "url": "https://x/forums/threads/big.11/",
                    "last_post_date": 100},
                   {"thread_id": "12", "title": "Signups", "url": "https://x/forums/threads/small.12/",
                    "last_post_date": 100}]
        args = dict(target_format="gen9ou", no_format_filter=True, title_contains=None, title_exclude=None,
                    since_timestamp=0, thread_pages=5)
        args.update(kw)
        fake = SimpleNamespace(db=db)
        with self.assertLogs("scout.crawler", level="INFO") as cm:
            SmogonCrawler._log_crawl_plan(fake, LISTING, threads, **args)
        line = next(m for m in cm.output if "[CRAWL-PLAN]" in m)
        return line

    def test_pending_counts_pages_from_reply_counts_minus_cached(self):
        # thread 11: 60 replies -> ceil(61/25)=3 pages; page 1 cached -> 2 pending. thread 12: 1200 replies -> all 49 pages
        db = FakePlanDb(changed={"11", "12"}, cached={"https://x/forums/threads/big.11/"})
        line = self.plan(db)
        self.assertIn("eligible=2", line)
        self.assertIn("pending_requests=51", line)

    def test_threads_whose_pages_are_all_cached_cost_nothing(self):
        everything = {"https://x/forums/threads/big.11/", "https://x/forums/threads/small.12/"}
        everything |= {f"https://x/forums/threads/big.11/page-{i}" for i in range(2, 4)}
        everything |= {f"https://x/forums/threads/small.12/page-{i}" for i in range(2, 50)}
        self.assertIn("pending_requests=0", self.plan(FakePlanDb(changed=(), cached=everything)))

    def test_format_filter_and_since_are_respected(self):
        db = FakePlanDb(changed={"11", "12"})
        line = self.plan(db, no_format_filter=False)  # only "SV OU Cup" matches gen9ou
        self.assertIn("eligible=1", line)
        line = self.plan(db, since_timestamp=500)  # both older than since
        self.assertIn("eligible=0", line)

    def test_estimate_failure_never_breaks_a_crawl(self):
        bad = SimpleNamespace(db=SimpleNamespace(thread_needs_recheck=lambda *a: 1 / 0, get_cached_page=lambda u: None))
        SmogonCrawler._log_crawl_plan(bad, LISTING, [{"thread_id": "11", "title": "t", "url": "u", "last_post_date": 1}],
                                      target_format=None, no_format_filter=True, title_contains=None,
                                      title_exclude=None, since_timestamp=0, thread_pages=5)


class TestProgressPlanParsing(unittest.TestCase):
    def test_thread_progress_line(self):
        p = RunProgress(FakeClock())
        p.feed("INFO [CRAWL-PROGRESS] threads_read=120 threads_seen=3309")
        self.assertEqual((p.threads_read, p.threads_seen), (120, 3309))
        s = forum_state()
        s.progress.threads_read, s.progress.threads_seen = 120, 3309
        self.assertIn("Forum threads read: 120 of 3,309 found so far", format_progress(s, 0.0))

    def test_plan_and_request_kinds(self):
        clock = FakeClock()
        p = RunProgress(clock)
        p.feed("INFO Fetching URL [req #1]: https://www.smogon.com/forums/forums/x.1/")
        p.feed("INFO [CRAWL-PLAN] listing_threads=20 eligible=18 pending_requests=45")
        p.feed("INFO Fetching URL [req #2]: https://www.smogon.com/forums/threads/a.5/")
        p.feed("INFO Fetching URL [req #3]: https://www.smogon.com/forums/threads/a.5/page-2")
        p.feed("INFO [CRAWL-PLAN] listing_threads=20 eligible=10 pending_requests=5")
        self.assertEqual((p.requests, p.thread_requests, p.plan_pending), (3, 2, 50))
        self.assertEqual(len(p.request_times), 3)


def forum_state(plan=100, done=20, run_no=1, gaps=2.0, n=21, deadline_in=7200, since_gain=0, live_requests=None):
    clock = FakeClock()
    s = JobState("Alice", "2 hours", 7200, 0.0, float(deadline_in), clock, run_no=run_no)
    p = RunProgress(clock)
    p.phase, p.plan_pending, p.thread_requests = "forum", plan, done
    p.requests = done if live_requests is None else live_requests
    p.request_times.extend(i * gaps for i in range(n))
    s.progress = p
    s.requests_since_gain = since_gain
    return s


class TestForumEta(unittest.TestCase):
    def test_at_least_n_requests_and_minutes_from_measured_rate(self):
        s = forum_state(plan=100, done=20, run_no=1, gaps=2.0)  # 80 left x 2.0 s + 1 run overhead 150 s = 310 s
        remaining, seconds = estimate_forum(s, 40.0)
        self.assertEqual(remaining, 80)
        self.assertAlmostEqual(seconds, 80 * 2.0 + 150, delta=1)
        text = format_progress(s, 40.0)
        self.assertIn("at least 80 more requests (~5 min), more listing pages may follow", text)
        self.assertNotIn("estimating...", text)

    def test_default_rate_when_too_few_samples(self):
        s = forum_state(plan=100, done=20, n=2)
        _, seconds = estimate_forum(s, 0.0)
        self.assertAlmostEqual(seconds, 80 * scout_job.DEFAULT_SECONDS_PER_REQUEST + 150, delta=1)

    def test_run_overhead_counts_every_run_the_work_needs(self):
        # a continuation run crawls for its time slice (1130 s at 1 s a request), then the next run starts
        one = estimate_forum(forum_state(plan=400, done=0, run_no=2, gaps=1.0), 0.0)[1]   # 400 left -> 1 run
        two = estimate_forum(forum_state(plan=1500, done=0, run_no=2, gaps=1.0), 0.0)[1]  # 1500 left -> 2 runs
        self.assertAlmostEqual(one, 400 * 1.0 + 150, delta=1)
        self.assertAlmostEqual(two, 1500 * 1.0 + 300, delta=1)

    def test_estimating_when_nothing_is_planned_or_everything_planned_is_done(self):
        for plan, done in ((0, 0), (50, 50), (50, 60)):
            s = forum_state(plan=plan, done=done)
            self.assertIsNone(estimate_forum(s, 0.0))
            self.assertIn("estimating...", format_progress(s, 0.0))

    def test_capped_by_the_time_limit(self):
        s = forum_state(plan=5000, done=0, gaps=2.0, deadline_in=600)
        self.assertEqual(estimate_forum(s, 100.0)[1], 500.0)

    def test_not_shown_for_other_phases_or_the_report_run(self):
        s = forum_state()
        s.progress.phase = "search"
        self.assertIsNone(estimate_forum(s, 0.0))
        s = forum_state()
        s.reporting = True
        self.assertIsNone(estimate_forum(s, 0.0))


class TestNoYieldWarning(unittest.TestCase):
    def test_warning_at_threshold_in_progress_text(self):
        below = format_progress(forum_state(since_gain=300, live_requests=100), 0.0)
        self.assertNotIn("since the last new game", below)
        above = format_progress(forum_state(since_gain=500, live_requests=100), 0.0)
        self.assertIn("600 requests since the last new game", above)
        self.assertIn("may hold no more games", above)

    def test_state_property(self):
        self.assertFalse(forum_state(since_gain=599, live_requests=0).no_yield)
        self.assertTrue(forum_state(since_gain=600, live_requests=0).no_yield)

    def test_outcome_notes_carry_the_warning_but_never_stop_the_job(self):
        out = scout_job.JobOutcome(result=None, runs=4, elapsed=3600, stop_reason="done", multi=True,
                                   limit_label="2 hours", requests_since_gain=800)
        self.assertEqual(len(out.notes()), 2)
        self.assertIn("800 requests since the last new game", out.notes()[1])
        out.requests_since_gain = 100
        self.assertEqual(len(out.notes()), 1)


class TestScaledMaxRuns(unittest.TestCase):
    def test_scales_with_the_time_limit(self):
        self.assertEqual(scaled_max_runs(30 * 60), 20)
        self.assertEqual(scaled_max_runs(3600), 20)
        self.assertEqual(scaled_max_runs(2 * 3600), 20)
        self.assertEqual(scaled_max_runs(4 * 3600), 32)
        self.assertEqual(scaled_max_runs(8 * 3600), 60)
        self.assertEqual(scaled_max_runs(100 * 3600), 60)

    def test_minimum_is_the_old_limit(self):
        self.assertEqual(scout_job.MAX_RUNS, 20)
        self.assertEqual(scaled_max_runs(1), 20)


class TestLongContinuationRuns(unittest.TestCase):
    def test_long_tier_argv(self):
        argv = build_argv(make_request(), "/tmp/j.json", LONG_TIER, python="PY")
        self.assertFalse([a for a in argv if a.startswith("--max-requests")])
        self.assertIn("--max-replay-fetches=100", argv)
        self.assertIn("--truncate-to-cap", argv)

    def test_caps_and_timeout_constants(self):
        self.assertEqual(LONG_CAPS, (500, 100))
        self.assertEqual(LONG_RUN_TIMEOUT, 1500)
        self.assertEqual(scout_runner.TIERS, {"cold": (200, 100), "cached": (50, 25)})  # unchanged
        # 500 requests at the observed p90 of 2.06 s plus ~150 s fixed cost fit the timeout (replay fetches add
        # up to 100 x 2.0 s only on the first runs, and not at all once the logs are cached)
        self.assertLessEqual(500 * 2.06 + 150, LONG_RUN_TIMEOUT)


class TestBotPassesSwitches(unittest.IsolatedAsyncioTestCase):
    async def run_service(self, **cfg):
        from bot import ScoutService
        from test_bot_handler import ENTRIES, KwargsRunner, FakeRenderer, FakeUploader, make_result
        from test_scout_job import FakeResponder
        config = BotConfig(token="T", guild_id=1, allowed_user_ids=frozenset({42}), **cfg)
        runner = KwargsRunner(make_result())
        service = ScoutService(config, ENTRIES, first_tier_fn=lambda p: "cached", run_fn=runner, upload_fn=FakeUploader(), render_fn=FakeRenderer(),
                               db_path="/nonexistent/scout.db")
        await service.handle(42, FakeResponder(), player="Alice")
        return runner.kwargs[0]

    async def test_off_passes_nothing_extra(self):
        self.assertEqual(await self.run_service(), {"timeout": 840})

    async def test_on_passes_the_switches(self):
        kw = await self.run_service(skip_offformat=True, replay_workers=3)
        self.assertEqual(kw, {"timeout": 840, "skip_offformat": True, "replay_workers": 3})

    async def test_one_worker_passes_nothing(self):
        self.assertEqual(await self.run_service(replay_workers=1), {"timeout": 840})


class TestSkippedSubforumNote(unittest.TestCase):
    def summary(self, results_extra):
        from summary import build_summary
        from test_bot_handler import make_result, make_results
        return build_summary(make_result(results=make_results(**results_extra)))

    def test_note_names_the_skipped_subforums(self):
        text = self.summary({"skipped_subforums": [
            {"id": "475", "name": "Old Gen Metagames Circuits", "reason": "old-generation forum"},
            {"id": "812", "name": "Gen 9 UU Archive", "reason": "UU forum"}]})
        self.assertIn("Skipped 2 subforum(s) that cannot hold gen9ou", text)
        self.assertIn("Old Gen Metagames Circuits", text)

    def test_no_note_without_skips(self):
        self.assertNotIn("Skipped", self.summary({}))
        self.assertNotIn("Skipped", self.summary({"skipped_subforums": []}))


if __name__ == "__main__":
    unittest.main()
