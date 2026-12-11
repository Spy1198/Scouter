"""Auto-continuing scout job for the Discord bot (no Discord imports).

One job = one /scout request. With the default 15 minute limit that is exactly one run, as before.
With a longer limit the job keeps starting runs for the same request (each resumes from the cache)
until the result is clean or a stop condition fires, then publishes ONE report. When the last run
left no usable report, a final report run (--max-requests=0, up to REPORT_CAPS[1] replay-log fetches) builds one.
"""

import asyncio
import logging
import math
import os
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, FrozenSet, List, Optional, Tuple

from scout_runner import (DEFAULT_TIMEOUT, LONG_CAPS, LONG_RUN_TIMEOUT, LONG_TIER, REPORT_TIER, SCOUT_DIR, TIERS,
                          RunProgress, RunResult, choose_tier, crawl_budget)
from validation import DEFAULT_TIME_LIMIT, ScoutRequest, time_limit_seconds

logger = logging.getLogger("scout.job")

DEFAULT_LIMIT_SECONDS = time_limit_seconds(DEFAULT_TIME_LIMIT)  # 15 min: a single run, like before
COLD_CHUNK_SECONDS = 30 * 60  # a default-limit job for a player without cached data runs as chunked work for this long
PAUSE_BETWEEN_RUNS = 30  # seconds between runs
SAFETY_CEILING = 8 * 3600  # "Until done" never runs longer than this
MAX_RUNS = 20  # lower bound of the run limit; longer time limits scale it up (see scaled_max_runs)
MAX_RUNS_CEILING = 60
RUN_SECONDS_ESTIMATE = 480  # a default-size run (200 requests + ~2 min overhead) takes about this long
NO_YIELD_WARN_REQUESTS = 600  # warn after this many requests without a new game or replay fetch (~3 runs)
RUN_OVERHEAD_SECONDS = 150  # measured fixed cost per run: start, search, DB load, classification, workbook, pause
DEFAULT_SECONDS_PER_REQUEST = 1.8  # measured mean for Smogon requests (1 s delay + latency)
REPORT_RESERVE = 240  # seconds kept free at the end of a long job for the final report run (the report may overrun this: see REPORT_TIMEOUT_MIN)
MIN_RUN = 120  # a continuation run shorter than this is not worth starting
REPORT_TIMEOUT_MIN, REPORT_TIMEOUT_MAX = 600, 900  # ~150 s fixed cost on the big DB + up to 150 fetches
PROGRESS_INTERVAL = 30  # seconds between edits of the progress message (Discord rate limits)
SEARCH_OVERHEAD = 60  # rough seconds a continuation run spends on the Showdown search and the workbook
BLOCK_RETRY_PAUSE = 300  # seconds to wait after Smogon blocked a run (403/429 or proof-of-work) before one more try
BLOCK_RETRIES = 2  # blocked runs retried per job (long jobs only)
SECONDS_PER_FETCH = 1.6  # measured replay-log fetch time (one worker)
SECONDS_PER_REQUEST_P90 = 2.06  # observed p90 for a Smogon request
FETCH_SAFETY_MARGIN = 60  # seconds kept free inside a run timeout
CONT_REQUEST_BUDGET = 100  # requests a replay-heavy continuation run may make (the crawl is already cached)
CONT_FETCH_MAX = 600  # ceiling for the raised continuation replay-fetch cap
STOP_FILE = os.path.join(SCOUT_DIR, "scout_stop")  # `touch` it to stop the running job after the current run

PUBLISHABLE_PROBLEMS: FrozenSet[str] = frozenset({"truncated", "crawl_capped"})  # still get a report (with a warning)
FATAL_PROBLEMS = frozenset({"rate_limited", "pow_gate", "nonzero_exit", "no_xlsx", "xlsx_missing", "spawn_failed",
                            "no_output_json", "skipped_fetch", "crashed"})
CONTINUABLE_PROBLEMS = PUBLISHABLE_PROBLEMS


def first_fetch_cap(timeout: float) -> int:
    """Replay-log fetches a cold player's first long run can safely make: the continuation formula, but keeping
    time for the whole LONG_CAPS request budget (the crawl is not cached yet).

    timeout 1500: 1500 - 150 - 60 - 500 requests x 2.06 s = 260 s -> /1.6 = 162. Never below the long cap (100).
    A player with a few more than 100 logs then needs no second run, which repeats the crawl and the analysis.
    """
    avail = timeout - RUN_OVERHEAD_SECONDS - FETCH_SAFETY_MARGIN - LONG_CAPS[0] * SECONDS_PER_REQUEST_P90
    return int(max(LONG_CAPS[1], min(CONT_FETCH_MAX, math.floor(avail / SECONDS_PER_FETCH))))


def scaled_max_runs(effective_seconds: float) -> int:
    """Run limit that grows with the time limit: clamp(ceil(limit / 480 s) + 2, 20, 60)."""
    return max(MAX_RUNS, min(MAX_RUNS_CEILING, math.ceil(effective_seconds / RUN_SECONDS_ESTIMATE) + 2))


def continuation_fetch_cap(timeout: float) -> int:
    """Replay-log fetches a continuation run can safely make inside `timeout` seconds.

    timeout 1500: 1500 - 150 (overhead) - 60 (margin) - 100 requests x 2.06 s = 1084 s -> /1.6 = 677 fetches;
    capped at 600 (960 s of fetching). Never below the normal long cap (100).
    """
    avail = timeout - RUN_OVERHEAD_SECONDS - FETCH_SAFETY_MARGIN - CONT_REQUEST_BUDGET * SECONDS_PER_REQUEST_P90
    return int(max(LONG_CAPS[1], min(CONT_FETCH_MAX, math.floor(avail / SECONDS_PER_FETCH))))


def auto_chunk_limit(limit_seconds: Optional[int], player: str,
                     first_tier_fn: Callable[[str], str] = choose_tier) -> Optional[int]:
    """The limit a job really gets: a default (15 min) request for a cold player becomes 30 minutes of chunked work.

    A cold player's first run (crawl + ~150 s fixed cost on the big DB) does not fit the single 840 s run of the
    default limit. Longer limits already run in chunks with progress, so the default is upgraded to the shortest of
    those (30 min, well inside the 1 hour role cap). Marked (cached) players and every explicit longer limit are unchanged.
    """
    if limit_seconds == DEFAULT_LIMIT_SECONDS and first_tier_fn(player) == "cold":
        return COLD_CHUNK_SECONDS
    return limit_seconds


def limit_label_for(seconds: Optional[int], requested: str) -> str:
    """Label for the limit a job runs with: the requested one, or '30 min' after the cold-player upgrade."""
    if seconds == time_limit_seconds(requested):
        return requested
    return f"{int(seconds // 60)} min" if seconds is not None else requested


def is_publishable(result: RunResult) -> bool:
    """Report goes out only if the xlsx exists and the only problems (if any) are cap truncations."""
    return bool(result.xlsx_path) and set(result.problems) <= PUBLISHABLE_PROBLEMS


def _synthetic(problem: str) -> RunResult:
    return RunResult(clean=False, problems=(problem,), tier="cold", job_id=problem, exit_code=None, xlsx_path=None)


class Reporter:
    """What the job needs from the progress message (the bot adapts a Discord responder to this)."""

    async def start(self, text: str) -> None: ...
    async def update(self, text: str) -> None: ...
    async def finish(self) -> None: ...


@dataclass
class JobState:
    player: str
    limit_label: str
    limit_seconds: Optional[int]  # None: until done
    started: float
    deadline: float
    clock: Callable[[], float] = time.monotonic
    run_no: int = 0
    reporting: bool = False  # the cached-only report run is in progress
    progress: Optional[RunProgress] = None  # the running run's live counters
    done_requests: int = 0  # totals of finished runs
    done_fetches: int = 0
    games: int = 0  # total_games of the last finished run that has results
    requests_since_gain: int = 0  # requests in finished runs since the last new game or replay fetch
    blocked_text: str = ""  # set while waiting to retry after Smogon blocked a run

    @property
    def no_yield(self) -> bool:
        """Many requests without a new game or replay fetch (warning only; the job keeps going)."""
        live = self.progress.requests if self.progress else 0
        return self.requests_since_gain + live >= NO_YIELD_WARN_REQUESTS


NO_YIELD_TEXT = "⚠ {n} requests since the last new game; the forum may hold no more games for this player."


@dataclass
class JobOutcome:
    result: RunResult
    runs: int
    elapsed: float
    stop_reason: str
    multi: bool
    limit_label: str
    report_run: bool = False
    backstop_timeout: bool = False  # a run hung past its own timeout and was cancelled
    requests_since_gain: int = 0  # requests since the last new game or replay fetch (warning only)
    block_retries: int = 0  # blocked runs that were retried after a pause
    total_requests: int = 0
    last_problems: Tuple[str, ...] = ()

    def notes(self) -> List[str]:
        """Extra lines for the final report; empty for a default single-run job (output stays as before)."""
        if not self.multi and self.runs <= 1 and not self.report_run:
            return []
        minutes = max(1, round(self.elapsed / 60))
        runs = f"{self.runs} run{'s' if self.runs != 1 else ''}"
        warn = ([NO_YIELD_TEXT.format(n=self.requests_since_gain)]
                if self.requests_since_gain >= NO_YIELD_WARN_REQUESTS else [])
        if self.stop_reason == "done":
            return [f"✅ Completed in {runs}, {minutes} min."] + warn
        why = STOP_TEXT.get(self.stop_reason, f"a run failed ({self.stop_reason})")
        if self.stop_reason in ("rate_limited", "pow_gate"):
            why += f" ({self.total_requests} requests made"
            why += f"; retried {self.block_retries}x after a pause)" if self.block_retries else ")"
        elif self.stop_reason == "failed" and self.last_problems:
            why += f" ({', '.join(self.last_problems)})"
        if self.stop_reason == "time_limit":
            why = f"the {self.limit_label.replace(' (default)', '')} time limit was reached"
        lines = [f"⚠ Stopped after {runs}, {minutes} min: {why}. The game count is a lower bound; "
                 "run /scout again to continue from the cache."]
        if self.report_run:
            lines.append("ℹ The final report was built from cached data only (no new crawling).")
        return lines + warn


STOP_TEXT = {
    "failed": "a run failed",
    "safety_ceiling": "the 8 hour safety ceiling was reached",
    "max_runs": "the maximum number of runs was reached",
    "no_progress": "a run made no progress",
    "two_timeouts": "two runs in a row timed out",
    "stopped": "the job was stopped by the stop file",
    "rate_limited": "Smogon blocked the crawler (HTTP 403/429 several times in a row)",
    "pow_gate": "Smogon's proof-of-work challenge could not be cleared",
}


def estimate_eta(state: JobState, now: float) -> Optional[float]:
    """Seconds left, or None when it cannot be told.

    Only the replay-log phase has a known amount of work ("N missing, will fetch M"), so only it gets a
    number (throughput measured over the last <=30 fetches). The forum crawl and the Showdown search
    have no known total, so they stay "estimating". A forum crawl that hit its cap means more crawl
    work in later runs that nobody can size, so that also stays "estimating".
    """
    p = state.progress
    if state.reporting or p is None or p.phase != "replays" or p.crawl_capped:
        return None
    if p.will_fetch is None or p.missing_logs is None:
        return None
    times = list(p.replay_times)[-30:]
    if len(times) < 5 or times[-1] - times[0] < 5:
        return None
    rate = (len(times) - 1) / (times[-1] - times[0])  # fetches per second
    cold_fetch_cap = TIERS["cold"][1]
    remaining_here = max(p.will_fetch - p.replay_fetches, 0)
    more_runs = math.ceil(max(p.missing_logs - p.will_fetch, 0) / cold_fetch_cap)
    eta = 30 + remaining_here / rate + more_runs * (cold_fetch_cap / rate + SEARCH_OVERHEAD + PAUSE_BETWEEN_RUNS)
    return max(0.0, min(eta, state.deadline - now))


def estimate_forum(state: JobState, now: float) -> Optional[Tuple[int, float]]:
    """(requests still needed at least, seconds they take) in the forum phase, or None.

    The crawler logs `[CRAWL-PLAN] pending_requests=N` per listing page (reply counts give each thread's page
    count, cached pages are not counted). The sum over the listing pages seen so far, minus the thread-page
    requests already made, is a LOWER BOUND: later listing pages are not known yet. Seconds use the measured
    request rate and the measured fixed cost of the runs the work will need.
    """
    p = state.progress
    if state.reporting or p is None or p.phase != "forum":
        return None
    remaining = p.plan_pending - p.thread_requests
    if p.plan_pending <= 0 or remaining <= 0:
        return None
    times = list(p.request_times)[-30:]
    per_request = DEFAULT_SECONDS_PER_REQUEST
    if len(times) >= 5 and times[-1] - times[0] >= 5:
        per_request = (times[-1] - times[0]) / (len(times) - 1)
    per_run = max(1.0, crawl_budget(LONG_RUN_TIMEOUT if state.run_no > 1 else DEFAULT_TIMEOUT, LONG_CAPS[1]) / per_request)
    seconds = remaining * per_request + math.ceil(remaining / per_run) * RUN_OVERHEAD_SECONDS
    return remaining, max(0.0, min(seconds, state.deadline - now))


def _fmt_duration(seconds: float) -> str:
    minutes = int(seconds // 60)
    return f"{minutes // 60} h {minutes % 60:02d} min" if minutes >= 60 else f"{minutes} min"


def format_progress(state: JobState, now: Optional[float] = None) -> str:
    now = state.clock() if now is None else now
    p = state.progress
    requests = state.done_requests + (p.requests if p else 0)
    fetches = state.done_fetches + (p.replay_fetches if p else 0)
    games = state.games
    limit = "until done (max 8 h)" if state.limit_seconds is None else state.limit_label.replace(" (default)", "")
    run_text = "building the final report from cached data" if state.reporting else f"run {state.run_no}"
    eta = estimate_eta(state, now)
    forum = estimate_forum(state, now)
    if eta is not None:
        eta_text = f"about {max(1, round(eta / 60))} min left (estimate)"
    elif forum is not None:
        eta_text = (f"at least {forum[0]:,} more requests (~{max(1, round(forum[1] / 60))} min), "
                    "more listing pages may follow")
    else:
        eta_text = "estimating..."
    if state.blocked_text:
        eta_text = state.blocked_text
    if state.no_yield:
        eta_text += "\n" + NO_YIELD_TEXT.format(n=state.requests_since_gain + (p.requests if p else 0))
    games_text = f"{games}" if games else "none yet"
    threads_text = (f"\nForum threads read: {p.threads_read:,} of {p.threads_seen:,} found so far"
                    if p and p.phase == "forum" and p.threads_seen else "")
    live = f" (Showdown replays found this run: {p.search_replays})" if p and p.search_replays is not None else ""
    return (f"⏳ Scouting `{state.player}`: {run_text}\n"
            f"Time: {_fmt_duration(now - state.started)} / {limit}\n"
            f"Requests: {requests} · replay fetches: {fetches} · games so far: {games_text}{live}"
            f"{threads_text}\n"
            f"{eta_text}")


def format_wait(seconds_left: float) -> str:
    """'up to 2 h' / 'up to 40 min' for the queue message of users waiting behind a long job."""
    if seconds_left >= 3600:
        return f"up to {math.ceil(seconds_left / 3600)} h"
    return f"up to {max(1, math.ceil(seconds_left / 60))} min"


async def run_job(
    request: ScoutRequest,
    run_fn: Callable[..., Awaitable[RunResult]],
    *,
    limit_seconds: Optional[int] = DEFAULT_LIMIT_SECONDS,
    run_timeout: float = DEFAULT_TIMEOUT,
    backstop_grace: float = 30,
    bot_alts: bool = False,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    stop_file: str = STOP_FILE,
    pause: float = PAUSE_BETWEEN_RUNS,
    ceiling: float = SAFETY_CEILING,
    max_runs: Optional[int] = None,  # None: scaled with the time limit (scaled_max_runs)
    reporter: Optional[Reporter] = None,
    interval: float = PROGRESS_INTERVAL,
    state_hook: Optional[Callable[[JobState], None]] = None,
    run_kwargs: Optional[Dict[str, Any]] = None,  # extra keyword arguments for every run_fn call (all off by default)
    long_run_timeout: float = LONG_RUN_TIMEOUT,  # per-run timeout of continuation runs
    block_pause: float = BLOCK_RETRY_PAUSE,
    block_retries: int = BLOCK_RETRIES,
    first_tier_fn: Callable[[str], str] = choose_tier,  # "cold"/"cached" for run 1 (cold becomes the long tier)
) -> JobOutcome:
    limit_seconds = auto_chunk_limit(limit_seconds, request.player, first_tier_fn)  # no-op for an already upgraded limit
    limit_label = limit_label_for(limit_seconds, request.time_limit)
    multi = limit_seconds is None or limit_seconds > DEFAULT_LIMIT_SECONDS
    effective = ceiling if limit_seconds is None else min(limit_seconds, ceiling)
    if max_runs is None:
        max_runs = scaled_max_runs(effective)
    limit_stop = "safety_ceiling" if limit_seconds is None or limit_seconds > ceiling else "time_limit"
    started = clock()
    state = JobState(request.player, limit_label, limit_seconds, started, started + effective, clock)
    if state_hook:
        state_hook(state)
    reserve = REPORT_RESERVE if multi else 0
    backstop_hit = False

    def stop_requested() -> bool:
        if not os.path.exists(stop_file):
            return False
        try:
            os.remove(stop_file)  # used: delete it so it cannot stop the next job
        except OSError:
            pass
        return True

    # A stop file left over from before this job must not kill it.
    try:
        os.remove(stop_file)
    except OSError:
        pass

    async def call(timeout: float, **extra: Any) -> RunResult:
        nonlocal backstop_hit
        kwargs = {"timeout": timeout, **(run_kwargs or {}), **extra}
        if bot_alts:
            kwargs["bot_alts"] = True
        try:
            return await asyncio.wait_for(run_fn(request, **kwargs), timeout + backstop_grace)
        except asyncio.TimeoutError:
            backstop_hit = True
            return _synthetic("timeout")
        except Exception:
            if not multi:
                raise  # the bot reports "failed unexpectedly", as before
            logger.exception("scout run crashed")
            return _synthetic("crashed")

    async def ticker() -> None:
        while True:
            await asyncio.sleep(interval)
            try:
                await reporter.update(format_progress(state))
            except Exception:
                logger.warning("progress update failed")

    ticker_task: Optional["asyncio.Task[None]"] = None
    try:
        if multi and reporter is not None:
            await reporter.start(format_progress(state))
            ticker_task = asyncio.create_task(ticker())

        best: Optional[RunResult] = None
        last: Optional[RunResult] = None
        timeouts_in_a_row = 0
        blocks_used = 0
        prev_missing: Optional[int] = None
        prev_capped = False
        stop = ""
        while True:
            if state.run_no and stop_requested():
                stop = "stopped"
                break
            left = state.deadline - clock()
            first_long = multi and not state.run_no and first_tier_fn(request.player) == "cold"
            run_cap = long_run_timeout if (multi and (state.run_no or first_long)) else run_timeout
            timeout = min(run_cap, left - reserve)
            if state.run_no and timeout < MIN_RUN:
                stop = limit_stop
                break
            if not state.run_no:
                timeout = max(min(run_cap, left - reserve), min(run_timeout, MIN_RUN))
            state.run_no += 1
            extra: dict = {}
            if multi:
                state.progress = RunProgress(clock)
                extra["progress"] = state.progress
                if state.run_no > 1 or first_long:
                    extra["tier"] = LONG_TIER  # bigger caps (500 requests); continuations ignore the marker
                if state.run_no == 1 and first_long:
                    extra["max_replay_fetches"] = first_fetch_cap(timeout)
                if state.run_no > 1 and prev_missing and prev_missing > LONG_CAPS[1] and not prev_capped:
                    # Replay logs are the bottleneck and the crawl is cached: trade requests for fetches.
                    extra["max_requests"] = CONT_REQUEST_BUDGET
                    extra["max_replay_fetches"] = continuation_fetch_cap(timeout)
            last = await call(timeout, **extra)
            state.done_requests += last.requests
            state.done_fetches += last.replay_fetches
            previous_games = state.games
            if isinstance(last.results, dict):
                games = (last.results.get("stats") or {}).get("total_games")
                if isinstance(games, int):
                    state.games = games
            if state.games > previous_games or last.replay_fetches > 0:
                state.requests_since_gain = 0
            else:
                state.requests_since_gain += last.requests
            state.progress = None
            prev_missing, prev_capped = last.missing_logs, "crawl_capped" in last.problems

            problems = set(last.problems)
            if last.clean:
                stop = "done"
                break
            if is_publishable(last):
                best = last
            blocked = bool(problems & {"rate_limited", "pow_gate"})
            if (multi and blocked and blocks_used < block_retries and not (problems & {"timeout"})
                    and state.deadline - clock() - block_pause - reserve >= MIN_RUN):
                blocks_used += 1
                state.blocked_text = (f"⏸ Smogon blocked the crawler; retrying in {max(1, round(block_pause / 60))} min "
                                      f"(retry {blocks_used}/{block_retries})")
                waited = 0.0
                while waited < block_pause:
                    step = min(1.0, block_pause - waited)
                    await sleep(step)
                    waited += step
                    if stop_requested():
                        stop = "stopped"
                        break
                state.blocked_text = ""
                if stop:
                    break
                continue
            if problems & FATAL_PROBLEMS:
                stop = next(p for p in ("rate_limited", "pow_gate") if p in problems) \
                    if problems & {"rate_limited", "pow_gate"} else "failed"
                break
            timeouts_in_a_row = timeouts_in_a_row + 1 if "timeout" in problems else 0
            if timeouts_in_a_row >= 2:
                stop = "two_timeouts"
                break
            # A run that ran out of time before its first request (slow local work) gets another try: the
            # two-timeouts rule above still ends a job that keeps doing that.
            if last.requests + last.replay_fetches == 0 and multi and "timeout" not in problems:
                stop = "no_progress"
                break
            if state.run_no >= max_runs:
                stop = "max_runs"
                break
            if not multi:
                stop = limit_stop  # one run is all a default job gets
                break
            if state.deadline - clock() - pause - reserve < MIN_RUN:
                stop = limit_stop
                break
            waited = 0.0
            while waited < pause:
                step = min(1.0, pause - waited)
                await sleep(step)
                waited += step
                if stop_requested():
                    stop = "stopped"
                    break
            if stop:
                break

        # ---- finalize: pick (or build) the one result to publish ----
        report_run = False
        assert last is not None
        fatal_stop = stop in ("rate_limited", "pow_gate", "failed")
        # A default (single-run) job whose one run timed out used to publish nothing, although the pages and replay
        # logs it fetched are cached. A cold player's crawl plus the ~150 s fixed cost on the big DB can pass the
        # fixed 840 s, so build the report from the cache instead of throwing the run away.
        timed_out_single = (not multi and "timeout" in last.problems and not last.clean and not is_publishable(last)
                            and stop not in ("stopped",) and not fatal_stop and not backstop_hit)   # a hung runner is not retried
        if stop == "done" or (not multi and not timed_out_single):
            final = last
        elif fatal_stop and best is not None:
            final = best  # a failed run after a usable one: publish the usable one
        else:
            # Limit-type stop (or a failure with nothing usable yet): build the report from cached data only.
            report_run = True
            state.reporting = True
            left = state.deadline - clock()
            report_timeout = max(REPORT_TIMEOUT_MIN, min(left, REPORT_TIMEOUT_MAX))
            try:
                report = await call(report_timeout, tier=REPORT_TIER, write_marker_on_clean=False)
            except Exception:
                if multi:
                    raise
                logger.exception("report run after a default-job timeout crashed")
                report = last                       # keep the original timeout result: still a plain failure
            if is_publishable(report) or report.clean:
                final = report
            else:
                final = last if is_publishable(last) else (best or report)
        return JobOutcome(
            result=final, runs=state.run_no, elapsed=clock() - started, stop_reason=stop or "done",
            multi=multi, limit_label=limit_label, report_run=report_run, backstop_timeout=backstop_hit,
            requests_since_gain=state.requests_since_gain,
            block_retries=blocks_used, total_requests=state.done_requests, last_problems=tuple(last.problems),
        )
    finally:
        if ticker_task is not None:
            ticker_task.cancel()
            await asyncio.gather(ticker_task, return_exceptions=True)
        if reporter is not None and multi:
            try:
                await reporter.finish()
            except Exception:
                logger.warning("progress finish failed")
