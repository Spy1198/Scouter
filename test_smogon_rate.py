"""Tests for the adaptive Smogon rate limiter. Fake clock/sleep/session and temp dirs only: no network, never the
real scout.db. Run with: python -m unittest test_smogon_rate -v < /dev/null"""

import test_support  # noqa: F401  (installs the stdin guard: a test must never block on input())
import json
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

import smogon_rate
from smogon_rate import (
    AdaptiveRateLimiter, STATE_FILENAME, STATE_TTL, adaptive_enabled, load_saved_cap, save_cap, state_path_for,
)

HERE = os.path.dirname(os.path.abspath(__file__))
START = 1.0 / (1.0 + 0.75)  # ~0.571 req/s: today's serial rate at --delay 1.0


class FakeTime:
    """One fake timeline for monotonic clock, wall clock and sleep."""

    def __init__(self, now=1000.0):
        self.now = now

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += max(0.0, seconds)

    def advance(self, seconds):
        self.now += seconds


def make(ft, max_rps=None, state_path=None, **kw):
    return AdaptiveRateLimiter(START, max_rps, state_path=state_path, clock=ft.clock, sleep=ft.sleep,
                               wall=ft.clock, **kw)


def drive(lim, ft, outcomes, latency=0.3):
    """Serial request loop. Each outcome is 'ok', 'slow', '429', '403', 'pow' or 'timeout'.
    Returns [(start_time, outcome)]."""
    trace = []
    for out in outcomes:
        lim.acquire()
        trace.append((ft.now, out))
        if out == "ok":
            ft.advance(latency)
            lim.record_success(latency)
        elif out == "slow":
            ft.advance(6.0)
            lim.record_success(6.0)
        elif out in ("429", "403"):
            ft.advance(latency)
            lim.record_throttle(out)
        elif out == "pow":
            ft.advance(latency)
            lim.record_success(latency, challenge=True)
        elif out == "timeout":
            ft.advance(15.0)
            lim.record_throttle("timeout/network")
    return trace


def mean_rps(trace):
    return (len(trace) - 1) / (trace[-1][0] - trace[0][0])


class TestAIMD(unittest.TestCase):
    def test_default_cap_equals_start_rate_so_nothing_speeds_up(self):
        ft = FakeTime()
        lim = make(ft)
        trace = drive(lim, ft, ["ok"] * 200)
        self.assertAlmostEqual(lim.rate, START)
        self.assertEqual(lim.increases, 0)
        self.assertAlmostEqual(mean_rps(trace), START, places=3)

    def test_clean_stream_ramps_additively_and_never_exceeds_cap(self):
        ft = FakeTime()
        lim = make(ft, max_rps=2.0)
        rates = []
        for _ in range(600):
            drive(lim, ft, ["ok"])
            rates.append(lim.rate)
        self.assertLessEqual(max(rates), 2.0 + 1e-9)
        self.assertAlmostEqual(lim.rate, 2.0)
        steps = [b - a for a, b in zip(rates, rates[1:]) if b != a]
        self.assertTrue(all(abs(s - 0.1) < 1e-9 or s < 0.1 for s in steps))  # +0.1 req/s, last one clamped
        # gradual: first increase only after 20 clean responses
        self.assertEqual(rates[18], START)
        self.assertGreater(rates[19], START)

    def test_429_halves_rate_pauses_everyone_and_lowers_cap(self):
        ft = FakeTime()
        lim = make(ft, max_rps=2.0)
        drive(lim, ft, ["ok"] * 100)  # climb a while
        before = lim.rate
        self.assertGreater(before, START)
        t_throttle = ft.now
        drive(lim, ft, ["429"])
        self.assertAlmostEqual(lim.rate, max(lim.floor_rps, before / 2) if before / 2 <= lim.cap_rps else lim.cap_rps)
        self.assertAlmostEqual(lim.cap_rps, 0.75 * before)
        lim.acquire()
        self.assertGreaterEqual(ft.now - t_throttle, smogon_rate.COOLDOWN_BLOCK)  # paused >= 30 s
        self.assertEqual(lim._clean, 0)

    def test_403_and_timeout_and_recurring_pow_are_throttles(self):
        for outcome in ("403", "timeout", "pow"):
            ft = FakeTime()
            lim = make(ft, max_rps=2.0)
            drive(lim, ft, [outcome])
            self.assertEqual(lim.throttles, 1, outcome)
            self.assertLess(lim.cap_rps, 2.0, outcome)

    def test_retry_after_extends_pause(self):
        ft = FakeTime()
        lim = make(ft)
        lim.record_throttle("429", retry_after=120)
        t0 = ft.now
        lim.acquire()
        self.assertGreaterEqual(ft.now - t0, 120)

    def test_single_slow_spike_ignored_three_in_a_row_throttle(self):
        ft = FakeTime()
        lim = make(ft, max_rps=2.0)
        drive(lim, ft, ["ok"] * 10 + ["slow"] + ["ok"] * 3)
        self.assertEqual(lim.throttles, 0)
        drive(lim, ft, ["slow", "slow"])
        self.assertEqual(lim.throttles, 0)
        drive(lim, ft, ["slow"])
        self.assertEqual(lim.throttles, 1)

    def test_recovery_climbs_again_but_stays_under_lowered_cap(self):
        ft = FakeTime()
        lim = make(ft, max_rps=2.0)
        drive(lim, ft, ["ok"] * 100 + ["429"])
        cap = lim.cap_rps
        low = lim.rate
        drive(lim, ft, ["ok"] * 1000)
        self.assertGreaterEqual(lim.rate, low)
        self.assertLessEqual(lim.rate, cap + 1e-9)

    def test_a_burst_of_429s_counts_as_one_throttle(self):
        ft = FakeTime()
        lim = make(ft, max_rps=2.0)
        drive(lim, ft, ["ok"] * 100)
        before = lim.rate
        drive(lim, ft, ["429", "429", "429"])             # three in a row, each ~30 s after the last
        self.assertEqual(lim.throttles, 1)
        self.assertEqual(lim.throttle_events, 3)
        self.assertAlmostEqual(lim.cap_rps, 0.75 * before)    # lowered once, not three times
        self.assertGreater(lim.cap_rps, smogon_rate.MIN_RPS_ABS)

    def test_the_saved_cap_after_a_burst_is_the_single_throttle_cap(self):
        ft = FakeTime()
        path = os.path.join(tempfile.mkdtemp(), STATE_FILENAME)
        lim = make(ft, max_rps=2.0, state_path=path)
        drive(lim, ft, ["ok"] * 100)
        before = lim.rate
        drive(lim, ft, ["429", "429", "429"])
        self.assertAlmostEqual(load_saved_cap(path, ft.clock), 0.75 * before)
        self.assertGreater(load_saved_cap(path, ft.clock), smogon_rate.MIN_RPS_ABS)

    def test_a_burst_still_pauses_everyone_each_time(self):
        ft = FakeTime()
        lim = make(ft, max_rps=2.0)
        drive(lim, ft, ["429"])
        t = ft.now
        lim.record_throttle("429")                         # inside the burst
        lim.acquire()
        self.assertGreaterEqual(ft.now - t, smogon_rate.COOLDOWN_BLOCK)

    def test_separate_bursts_still_compound_down_to_the_floor(self):
        ft = FakeTime()
        lim = make(ft, max_rps=2.0)
        drive(lim, ft, ["ok"] * 100)
        caps = []
        for _ in range(6):
            drive(lim, ft, ["429"])
            caps.append(lim.cap_rps)
            ft.advance(smogon_rate.BURST_WINDOW + 1)       # quiet for longer than a burst window
        self.assertEqual(lim.throttles, 6)
        self.assertEqual(caps, sorted(caps, reverse=True))
        self.assertLess(caps[-1], caps[0])
        self.assertGreaterEqual(lim.cap_rps, smogon_rate.MIN_RPS_ABS)

    def test_a_storm_that_keeps_going_stays_one_burst(self):
        ft = FakeTime()
        lim = make(ft, max_rps=2.0)
        for _ in range(8):
            drive(lim, ft, ["429"])                        # each ~30 s after the previous: always inside the window
        self.assertEqual(lim.throttles, 1)

    def test_rate_never_drops_below_floor_after_repeated_throttles(self):
        ft = FakeTime()
        lim = make(ft)
        for _ in range(10):
            drive(lim, ft, ["429"])
            ft.advance(smogon_rate.BURST_WINDOW + 1)
        self.assertGreaterEqual(lim.rate, lim.floor_rps)
        self.assertGreaterEqual(lim.rate, smogon_rate.MIN_RPS_ABS)
        self.assertGreaterEqual(lim.cap_rps, smogon_rate.MIN_RPS_ABS)

    def test_env_flag_and_cap_parsing(self):
        self.assertFalse(adaptive_enabled({}))
        self.assertFalse(adaptive_enabled({"SCOUT_ADAPTIVE_RATE": "0"}))
        self.assertTrue(adaptive_enabled({"SCOUT_ADAPTIVE_RATE": "1"}))
        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, "scout.db")
            self.assertEqual(AdaptiveRateLimiter.from_env(START, db, {}).cap_rps, START)
            self.assertEqual(AdaptiveRateLimiter.from_env(START, db, {"SCOUT_SMOGON_MAX_RPS": "1.5"}).cap_rps, 1.5)
            self.assertEqual(AdaptiveRateLimiter.from_env(START, db, {"SCOUT_SMOGON_MAX_RPS": "junk"}).cap_rps, START)
            self.assertEqual(AdaptiveRateLimiter.from_env(START, db, {"SCOUT_SMOGON_MAX_RPS": "-1"}).cap_rps, START)


class TestThreads(unittest.TestCase):
    def test_shared_limiter_spaces_starts_and_pause_blocks_all(self):
        lim = AdaptiveRateLimiter(40.0, 40.0)  # 25 ms interval, real clock
        starts, lock = [], threading.Lock()

        def worker():
            for _ in range(8):
                lim.acquire()
                with lock:
                    starts.append(time.monotonic())

        threads = [threading.Thread(target=worker) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        starts.sort()
        gaps = [b - a for a, b in zip(starts, starts[1:])]
        self.assertEqual(len(starts), 24)
        self.assertGreaterEqual(min(gaps), 0.025 * 0.8)  # never closer than the interval (timer slack allowed)

        lim.pause(0.3)
        t0 = time.monotonic()
        after, lock2 = [], threading.Lock()

        def w2():
            lim.acquire()
            with lock2:
                after.append(time.monotonic() - t0)

        ts = [threading.Thread(target=w2) for _ in range(3)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertGreaterEqual(min(after), 0.28)  # every worker waited out the pause


class TestPersistence(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.dir = self._td.name
        self.path = state_path_for(os.path.join(self.dir, "scout.db"))

    def test_state_file_sits_next_to_db(self):
        self.assertEqual(self.path, os.path.join(self.dir, STATE_FILENAME))

    def test_throttle_writes_cap_and_timestamp(self):
        ft = FakeTime()
        lim = make(ft, max_rps=2.0, state_path=self.path)
        drive(lim, ft, ["ok"] * 100)
        rate = lim.rate
        drive(lim, ft, ["429"])
        with open(self.path) as fh:
            data = json.load(fh)
        self.assertAlmostEqual(data["cap_rps"], 0.75 * rate)
        self.assertAlmostEqual(data["ts"], ft.now)  # written at the throttle
        self.assertEqual([f for f in os.listdir(self.dir) if f != STATE_FILENAME], [])  # no tmp file left

    def test_next_run_loads_and_respects_saved_cap(self):
        ft = FakeTime()
        save_cap(self.path, 0.4, ft.clock)
        lim = make(ft, max_rps=2.0, state_path=self.path)
        self.assertAlmostEqual(lim.cap_rps, 0.4)
        self.assertAlmostEqual(lim.rate, 0.4)  # start rate is clamped to the cap
        drive(lim, ft, ["ok"] * 300)
        self.assertLessEqual(lim.rate, 0.4 + 1e-9)

    def test_saved_cap_expires_after_one_hour(self):
        self.assertEqual(STATE_TTL, 3600.0)
        ft = FakeTime()
        save_cap(self.path, 0.4, ft.clock)
        ft.advance(STATE_TTL - 1)
        self.assertEqual(load_saved_cap(self.path, ft.clock), 0.4)
        ft.advance(2)
        self.assertIsNone(load_saved_cap(self.path, ft.clock))
        lim = make(ft, max_rps=2.0, state_path=self.path)
        self.assertEqual(lim.cap_rps, 2.0)  # expired: ignored

    def test_missing_corrupt_or_bad_files_are_ignored(self):
        ft = FakeTime()
        self.assertIsNone(load_saved_cap(self.path, ft.clock))
        for body in ("not json", "{}", '{"cap_rps": "x", "ts": 1}', '{"cap_rps": -1, "ts": %s}' % ft.now,
                     '{"cap_rps": 0.4, "ts": %s}' % (ft.now + 999)):  # last: timestamp in the future
            with open(self.path, "w") as fh:
                fh.write(body)
            self.assertIsNone(load_saved_cap(self.path, ft.clock), body)
        self.assertEqual(make(ft, max_rps=2.0, state_path=self.path).cap_rps, 2.0)

    def test_a_later_run_never_raises_the_saved_cap(self):
        ft = FakeTime()
        save_cap(self.path, 0.3, ft.clock)
        lim = make(ft, max_rps=2.0, state_path=self.path)  # loads cap 0.3
        drive(lim, ft, ["429"])  # this throttle's own cap (<= 0.225) is lower -> saved
        self.assertLessEqual(load_saved_cap(self.path, ft.clock), 0.3)
        # a limiter that has a *higher* local cap than the saved one cannot raise the file
        save_cap(self.path, 0.2, ft.clock)
        lim2 = AdaptiveRateLimiter(START, 2.0, state_path=None, clock=ft.clock, sleep=ft.sleep, wall=ft.clock)
        lim2.state_path = self.path
        lim2.record_throttle("429")  # local cap = 0.75 * 0.57 = 0.43 > saved 0.2
        self.assertAlmostEqual(load_saved_cap(self.path, ft.clock), 0.2)

    def test_unwritable_state_path_does_not_raise(self):
        ft = FakeTime()
        lim = make(ft, state_path=os.path.join(self.dir, "no", "such", "dir", STATE_FILENAME))
        drive(lim, ft, ["429"])  # must not raise
        self.assertEqual(lim.throttles, 1)


class FakeResponse:
    def __init__(self, status=200, text="<html>ok</html>", headers=None):
        self.status_code, self.text, self.headers = status, text, headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.exceptions.HTTPError(f"{self.status_code}")


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.headers = {}
        self.cookies = mock.Mock()
        self.calls = 0

    def get(self, url, timeout=15):
        self.calls += 1
        return self.responses.pop(0)


class TestCrawlerIntegration(unittest.TestCase):
    """SmogonCrawler with a fake session and a scratch temp DB (never scout.db)."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.db_path = os.path.join(self._td.name, "scratch.db")
        sleeper = mock.patch("crawler.time.sleep")
        sleeper.start()
        self.addCleanup(sleeper.stop)

    def crawler(self, responses, adaptive):
        import crawler as cr
        env = {"SCOUT_ADAPTIVE_RATE": "1"} if adaptive else {}
        with mock.patch.dict(os.environ, env, clear=False):
            if not adaptive:
                os.environ.pop("SCOUT_ADAPTIVE_RATE", None)
            c = cr.SmogonCrawler(db_path=self.db_path, session=FakeSession(responses), delay=1.0)
        if c.limiter is not None:  # fake timeline so nothing really waits
            self.ft = FakeTime()
            c.limiter = AdaptiveRateLimiter(START, 2.0, state_path=state_path_for(self.db_path),
                                            clock=self.ft.clock, sleep=self.ft.sleep, wall=self.ft.clock)
        return c

    def test_flag_off_has_no_limiter_and_uses_old_delay_path(self):
        c = self.crawler([FakeResponse()], adaptive=False)
        self.assertIsNone(c.limiter)
        content, from_net = c.fetch_url("https://www.smogon.com/forums/threads/1/")
        self.assertTrue(from_net)
        self.assertFalse(os.path.exists(state_path_for(self.db_path)))

    def test_flag_on_builds_limiter_at_current_rate(self):
        import crawler as cr
        with mock.patch.dict(os.environ, {"SCOUT_ADAPTIVE_RATE": "1"}):
            os.environ.pop("SCOUT_SMOGON_MAX_RPS", None)
            c = cr.SmogonCrawler(db_path=self.db_path, session=FakeSession([]), delay=1.0)
        self.assertAlmostEqual(c.limiter.rate, 1.0 / (1.0 + cr.ADAPTIVE_LATENCY_ALLOWANCE))
        self.assertEqual(c.limiter.cap_rps, c.limiter.rate)  # default cap = current behavior

    def test_429_then_200_throttles_once_and_persists_cap(self):
        c = self.crawler([FakeResponse(429), FakeResponse(200)], adaptive=True)
        content, from_net = c.fetch_url("https://www.smogon.com/forums/threads/2/")
        self.assertTrue(from_net)
        self.assertEqual(c.limiter.throttles, 1)
        self.assertTrue(os.path.exists(state_path_for(self.db_path)))
        self.assertEqual(c.consecutive_rate_limits, 0)

    def test_three_429s_still_abort_with_rate_limit_error(self):
        import crawler as cr
        c = self.crawler([FakeResponse(429)] * 3, adaptive=True)
        with self.assertRaises(cr.RateLimitError):
            c.fetch_url("https://www.smogon.com/forums/threads/3/")

    def test_first_pow_challenge_is_not_a_throttle_but_surviving_one_is(self):
        with open(os.path.join(HERE, "fixtures", "pow_challenge.html"), encoding="utf-8") as fh:
            pow_html = fh.read()
        c = self.crawler([FakeResponse(200, pow_html), FakeResponse(200)], adaptive=True)
        content, from_net = c.fetch_url("https://www.smogon.com/forums/threads/4/")
        self.assertTrue(from_net)
        self.assertEqual(c.limiter.throttles, 0)

        c2 = self.crawler([FakeResponse(200, pow_html), FakeResponse(200, pow_html)], adaptive=True)
        content, from_net = c2.fetch_url("https://www.smogon.com/forums/threads/5/")
        self.assertIsNone(content)
        self.assertEqual(c2.limiter.throttles, 1)


class TestSimulationReport(unittest.TestCase):
    """Measured behavior on a fake clock. Prints a table (run with -v / look at stdout)."""

    def run_scenario(self, name, outcomes, max_rps):
        ft = FakeTime()
        lim = make(ft, max_rps=max_rps)
        t0 = ft.now
        trace = drive(lim, ft, outcomes)
        elapsed = ft.now - t0
        snap = lim.snapshot()
        print(f"\n[sim] {name}: {len(outcomes)} req in {elapsed:7.1f}s -> {len(outcomes) / elapsed * 60:5.1f} pages/min "
              f"(start {START * 60:.1f}/min), final rate {snap['rate']:.2f}/s, cap {snap['cap']:.2f}/s, "
              f"increases {snap['increases']}, throttles {snap['throttles']}, paused {snap['paused_seconds']:.0f}s")
        return elapsed, snap

    def test_scenarios(self):
        base, _ = self.run_scenario("baseline (cap = start)", ["ok"] * 500, None)
        fast1, s1 = self.run_scenario("clean, cap 1.0 rps", ["ok"] * 500, 1.0)
        fast2, s2 = self.run_scenario("clean, cap 2.0 rps", ["ok"] * 500, 2.0)
        hit, s3 = self.run_scenario("cap 2.0, one 429 at req 50", ["ok"] * 50 + ["429"] + ["ok"] * 449, 2.0)
        rep, s4 = self.run_scenario("cap 2.0, 429 every 40 req", (["ok"] * 39 + ["429"]) * 12 + ["ok"] * 20, 2.0)
        self.assertLess(fast1, base)
        self.assertLess(fast2, fast1)
        self.assertEqual(s3["throttles"], 1)
        self.assertLess(s3["cap"], 2.0)
        self.assertGreater(hit, fast2)  # a throttle costs time
        self.assertLess(s4["cap"], s3["cap"] + 1e-9)  # repeated throttles only push the cap down ...
        self.assertGreaterEqual(s4["cap"], smogon_rate.MIN_RPS_ABS)  # ... but not below the absolute floor


if __name__ == "__main__":
    unittest.main()
