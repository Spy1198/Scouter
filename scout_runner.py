"""Runs scout.py as a subprocess for the Discord bot (no Discord imports).

One call = one scout run: pick the cache tier from the per-player .done marker, build an argv list
(never a shell string), run it with stdin=/dev/null, and classify the outcome. The .done marker is
written only when the run is clean.
"""

import asyncio
import collections
import logging
import os
import re
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

import json

from validation import ScoutRequest

logger = logging.getLogger("scout.runner")

SCOUT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DB = "scout.db"
DEFAULT_TIMEOUT = 840  # seconds; stays inside Discord's 15-minute followup window
ALT_DEADLINE_MARGIN = 90  # the alt step must be over this many seconds before the kill

# (--max-requests, --max-replay-fetches)
# Cold caps are sized for DEFAULT_TIMEOUT: 200 x 2.7 s + 100 x 1.6 s + ~30 s overhead = ~730 s worst case (< 840 s).
TIERS: Dict[str, Tuple[int, int]] = {
    "cold": (200, 100),
    "cached": (50, 25),
}

# "report" is the run that builds the final report of a long job: no forum requests (everything the forum
# crawl found is cached), but it may still fetch up to REPORT_CAPS[1] missing replay logs, so a job that ended on a
# limit does not publish a report with avoidable gaps. Kept out of TIERS, which only names the crawl tiers.
REPORT_TIER = "report"
REPORT_CAPS: Tuple[int, int] = (0, 150)

# "long" is the tier of continuation runs in a long job: same request rate, fewer runs, so the fixed
# per-run cost (~2 min: process start, Showdown search, DB load, classification, workbook) is paid less often.
# 500 requests x ~2.06 s (observed p90) + 100 replay fetches + ~150 s overhead fits LONG_RUN_TIMEOUT.
LONG_TIER = "long"
LONG_CAPS: Tuple[int, int] = (500, 100)
LONG_RUN_TIMEOUT = 1500  # seconds

# Substrings in stdout+stderr that make a run not clean.
SKIPPED_FETCH_TEXT = "skipping replay log fetch"
RATE_LIMIT_TEXTS = ("Aborting crawl", "RateLimitError")
POW_GATE_TEXTS = ("PowGateError", "unsolved proof-of-work")  # checked before RATE_LIMIT_TEXTS
# crawler.py logs this when the forum crawl stops at --max-requests (a test pins it against crawler.py).
CRAWL_CAP_TEXT = "Reached --max-requests limit"
# ... and when it stops at the time slice it was given (--crawl-seconds): the next run continues from the cache.
CRAWL_TIME_TEXT = "Reached --crawl-seconds budget"
CRAWL_STOP_TEXTS = (CRAWL_CAP_TEXT, CRAWL_TIME_TEXT)

# Seconds of a run that are not forum crawling: process start, Showdown search, DB load, classification, workbook.
CRAWL_RUN_OVERHEAD = 150
CRAWL_RUN_MARGIN = 60
CRAWL_SECONDS_PER_FETCH = 1.6   # one replay-log fetch


def crawl_budget(timeout: float, max_fetches: int) -> float:
    """The run's time slice for the forum crawl: what is left of its timeout after the fixed cost and the replay
    fetches it may make. The crawl has no request cap; it ends when every thread is read or this time is spent
    (the next run continues from the cache)."""
    return max(60.0, timeout - CRAWL_RUN_OVERHEAD - CRAWL_RUN_MARGIN - max_fetches * CRAWL_SECONDS_PER_FETCH)

# Progress lines scout.py / crawler.py / fetcher.py write (log lines go to stderr, the summary to stdout).
_REQ_RE = re.compile(r"Fetching URL \[req #(\d+)\]:?\s*(\S*)")
_PLAN_RE = re.compile(r"\[CRAWL-PLAN\].*?pending_requests=(\d+)")
_PROGRESS_RE = re.compile(r"\[CRAWL-PROGRESS\] threads_read=(\d+) threads_seen=(\d+)")
_SEARCH_PAGE_TEXT = "Fetching replay search:"
_REPLAY_TEXT = "Fetching replay log:"
_SEARCH_DONE_RE = re.compile(r"Showdown search complete\. (\d+) replays found, (\d+) logs missing")
_WILL_FETCH_RE = re.compile(r"will fetch (\d+)\)")
MAX_KEPT_STDERR_LINES = 2000

_XLSX_LINE_RE = re.compile(r"^Excel workbook written to: (.+)$", re.MULTILINE)


@dataclass(frozen=True)
class RunResult:
    clean: bool
    problems: Tuple[str, ...]
    tier: str
    job_id: str
    exit_code: Optional[int]
    xlsx_path: Optional[str]  # absolute path when the file exists
    results: Optional[Dict[str, Any]] = field(repr=False, default=None)  # parsed --output JSON
    output: str = field(repr=False, default="")  # combined stdout + stderr
    elapsed_seconds: float = 0.0
    requests: int = 0  # forum requests the run made (from its log)
    replay_fetches: int = 0  # replay logs it fetched
    search_replays: Optional[int] = None  # replays the Showdown search found
    missing_logs: Optional[int] = None


class RunProgress:
    """Live counters of one running scout.py, updated line by line while it runs (read by the job's ticker)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self.phase = "forum"  # forum -> search -> replays
        self.requests = 0
        self.replay_fetches = 0
        self.search_pages = 0
        self.search_replays: Optional[int] = None
        self.missing_logs: Optional[int] = None
        self.will_fetch: Optional[int] = None
        self.crawl_capped = False
        self.replay_times: "collections.deque[float]" = collections.deque(maxlen=60)
        # Forum crawl plan: requests the threads on the listing pages seen so far still needed (a lower bound,
        # more listing pages may follow), and how many thread-page requests have been made against it.
        self.plan_pending = 0
        self.thread_requests = 0
        self.threads_read = 0   # forum threads read this run / found so far (from the crawler's own log lines)
        self.threads_seen = 0
        self.request_times: "collections.deque[float]" = collections.deque(maxlen=60)

    def feed(self, line: str) -> None:
        m = _REQ_RE.search(line)
        if m:
            self.requests = max(self.requests, int(m.group(1)))
            self.request_times.append(self._clock())
            if "/threads/" in m.group(2):
                self.thread_requests += 1
            return
        m = _PLAN_RE.search(line)
        if m:
            self.plan_pending += int(m.group(1))
            return
        m = _PROGRESS_RE.search(line)
        if m:
            self.threads_read, self.threads_seen = int(m.group(1)), int(m.group(2))
            return
        if _REPLAY_TEXT in line:
            self.phase = "replays"
            self.replay_fetches += 1
            self.replay_times.append(self._clock())
        elif _SEARCH_PAGE_TEXT in line:
            if self.phase == "forum":
                self.phase = "search"
            self.search_pages += 1
        elif any(t in line for t in CRAWL_STOP_TEXTS):
            self.crawl_capped = True
        else:
            m = _SEARCH_DONE_RE.search(line)
            if m:
                self.phase = "replays"
                self.search_replays, self.missing_logs = int(m.group(1)), int(m.group(2))
            else:
                m = _WILL_FETCH_RE.search(line)
                if m:
                    self.will_fetch = int(m.group(1))


class _Scan:
    """Per-line scan of a run's output: flags, progress counters, and a bounded copy of the text."""

    def __init__(self, progress: RunProgress):
        self.progress = progress
        self.stdout: List[str] = []
        self.stderr: "collections.deque[str]" = collections.deque(maxlen=MAX_KEPT_STDERR_LINES)
        self.rate_limited = self.pow_gate = self.skipped_fetch = self.crawl_capped = False

    def feed(self, line: str, stream: str) -> None:
        line = line.rstrip("\r\n")
        (self.stdout if stream == "out" else self.stderr).append(line)
        if any(t in line for t in POW_GATE_TEXTS):
            self.pow_gate = True
        elif any(t in line for t in RATE_LIMIT_TEXTS):
            self.rate_limited = True
        if SKIPPED_FETCH_TEXT in line:
            self.skipped_fetch = True
        if any(t in line for t in CRAWL_STOP_TEXTS):
            self.crawl_capped = True
        self.progress.feed(line)

    def feed_text(self, text: str, stream: str) -> None:
        for line in text.splitlines():
            self.feed(line, stream)

    @property
    def stdout_text(self) -> str:
        return "\n".join(self.stdout)

    @property
    def stderr_text(self) -> str:
        return "\n".join(self.stderr)


async def _pump(stream: Any, scan: _Scan, tag: str) -> None:
    """Read a pipe in chunks and feed whole lines (no readline: it fails on very long lines)."""
    buf = ""
    while True:
        chunk = await stream.read(8192)
        if not chunk:
            break
        buf += chunk.decode("utf-8", errors="replace")
        *lines, buf = buf.split("\n")
        for line in lines:
            scan.feed(line, tag)
        if len(buf) > 1_000_000:  # a runaway line without newline: scan it and move on
            scan.feed(buf, tag)
            buf = ""
    if buf:
        scan.feed(buf, tag)


async def _drain(proc: Any, scan: _Scan) -> None:
    out, err = getattr(proc, "stdout", None), getattr(proc, "stderr", None)
    if hasattr(out, "read") and hasattr(err, "read"):
        await asyncio.gather(_pump(out, scan, "out"), _pump(err, scan, "err"))
        await proc.wait()
    else:  # test doubles (and anything without stream readers): one shot
        out_b, err_b = await proc.communicate()
        scan.feed_text(out_b.decode("utf-8", errors="replace"), "out")
        scan.feed_text(err_b.decode("utf-8", errors="replace"), "err")


def marker_path(player: str, base_dir: str = SCOUT_DIR) -> str:
    """./scout_<player lower>.done; spaces become '+' (not in the player whitelist, so no collisions)."""
    name = player.strip().lower().replace(" ", "+")
    return os.path.join(base_dir, f"scout_{name}.done")


def choose_tier(player: str, base_dir: str = SCOUT_DIR) -> str:
    return "cached" if os.path.isfile(marker_path(player, base_dir)) else "cold"


def write_marker(player: str, base_dir: str = SCOUT_DIR) -> None:
    with open(marker_path(player, base_dir), "w", encoding="utf-8") as f:
        f.write(datetime.now(timezone.utc).isoformat() + "\n")


def build_argv(
    request: ScoutRequest,
    json_path: str,
    tier: str,
    *,
    python: Optional[str] = None,
    db: str = DEFAULT_DB,
    truncate_to_cap: bool = True,
    bot_alts: bool = False,
    alt_deadline: Optional[float] = None,
    skip_offformat: bool = False,
    replay_workers: int = 1,
    pairing_first: bool = False,
    max_requests_override: Optional[int] = None,
    max_fetches_override: Optional[int] = None,
    exclude_alts: Optional[List[str]] = None,
    ignore_stored_alts: bool = False,
    thread_include: Optional[List[str]] = None,
    include_usage_threads: bool = False,
    timeout: float = DEFAULT_TIMEOUT,
) -> List[str]:
    if tier == REPORT_TIER:
        max_requests, max_fetches = REPORT_CAPS
    elif tier == LONG_TIER:
        max_requests, max_fetches = LONG_CAPS
    else:
        max_requests, max_fetches = TIERS[tier]
    if max_requests_override is not None:
        max_requests = max_requests_override
    if max_fetches_override is not None:
        max_fetches = max_fetches_override
    subforums = "all" if request.tour is None else ",".join(request.tour)
    argv = [
        python or sys.executable,
        "scout.py",
        f"--player={request.player}",
        f"--format={request.format}",
        f"--subforums={subforums}",
        "--crawl-approved",
        f"--since={request.since}",
        f"--max-replay-fetches={max_fetches}",
        "--yes",
        "--excel",
        "--pokepaste",
        f"--output={json_path}",
        f"--db={db}",
    ]
    # No request cap on the forum crawl: it reads every thread in scope, bounded only by the run's time slice. The
    # report run makes no forum request at all, and a replay-heavy continuation may be given a small request budget.
    if tier == REPORT_TIER or max_requests_override is not None:
        argv.append(f"--max-requests={max_requests}")
    if tier != REPORT_TIER:
        argv.append(f"--crawl-seconds={crawl_budget(timeout, max_fetches):.0f}")
    if not request.format_filter:
        argv.append("--no-format-filter")
    # The report tier needs --truncate-to-cap: when more logs are missing than REPORT_CAPS allows, scout.py would
    # otherwise ask "Fetch missing replay logs? [y/N]" even with --yes, and a prompt can hang the child.
    if truncate_to_cap or tier == REPORT_TIER:
        argv.append("--truncate-to-cap")
    if skip_offformat and request.tour is None:  # only applies to --subforums all
        argv.append("--skip-offformat-subforums")
    if replay_workers > 1:
        argv.append(f"--replay-workers={replay_workers}")
    if pairing_first:
        argv.append("--pairing-first")
    if ignore_stored_alts:
        argv.append("--ignore-stored-alts")
    for name in request.alts:
        argv.append(f"--alt={name}")
    if request.include_probable:
        argv.append("--include-probable")
    for name in exclude_alts or []:
        argv.append(f"--exclude-alt={name}")
    if include_usage_threads:
        argv.append("--include-usage-threads")
    for rx in thread_include or []:
        argv.append(f"--thread-include={rx}")
    if bot_alts:
        argv.append("--bot-alts")
        if alt_deadline is not None:
            argv.append(f"--alt-deadline={alt_deadline:.0f}")
    return argv


CHILD_ENV_ALLOWLIST = ("SCOUT_ADAPTIVE_RATE", "SCOUT_SMOGON_MAX_RPS")  # the only SCOUT_* vars scout.py may receive


def _child_env(extra: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
    """Inherit the environment but never hand the bot's own settings (token etc.) to scout.py.

    Every SCOUT_* variable is stripped from the inherited environment. `extra` (built by the bot from bot.env /
    its environment) can add back ONLY the allow-listed names above; anything else in it is ignored.
    """
    env = {k: v for k, v in os.environ.items() if not k.startswith("SCOUT_")}
    for name in CHILD_ENV_ALLOWLIST:
        if extra and extra.get(name) not in (None, ""):
            env[name] = str(extra[name])
    return env


def _kill(proc: Any) -> None:
    try:
        proc.kill()
    except ProcessLookupError:
        pass


async def run_scout(
    request: ScoutRequest,
    *,
    base_dir: str = SCOUT_DIR,
    python: Optional[str] = None,
    timeout: float = DEFAULT_TIMEOUT,
    job_id: Optional[str] = None,
    db: str = DEFAULT_DB,
    truncate_to_cap: bool = True,
    write_marker_on_clean: bool = True,
    spawn: Optional[Callable[..., Any]] = None,
    bot_alts: bool = False,  # stays off until the live Embery check passes
    tier: Optional[str] = None,  # None: from the .done marker; "cold" / "report" forced by the job controller
    progress: Optional[RunProgress] = None,  # filled live while the run goes
    skip_offformat: bool = False,  # off by default; the bot turns it on from SCOUT_SKIP_OFFFORMAT
    replay_workers: int = 1,  # off by default; the bot turns it on from SCOUT_REPLAY_WORKERS
    pairing_first: bool = False,  # off by default; the bot turns it on from SCOUT_PAIRING_FIRST
    max_requests: Optional[int] = None,  # override of the tier's request cap (continuation runs)
    max_replay_fetches: Optional[int] = None,  # override of the tier's replay-fetch cap
    child_env: Optional[Mapping[str, str]] = None,  # allow-listed extras only (see CHILD_ENV_ALLOWLIST)
    exclude_alts: Optional[List[str]] = None,  # names never treated as alts of the target (scout-cli --exclude-alt)
    ignore_stored_alts: bool = False,  # scout-cli --ignore-stored-alts: alts from current evidence only
    include_usage_threads: bool = False,  # scout-cli --include-usage-threads (debugging only)
    thread_include: Optional[List[str]] = None,  # scout-cli --thread-include: regexes on the source thread title
) -> RunResult:
    spawn = spawn or asyncio.create_subprocess_exec
    job_id = job_id or uuid.uuid4().hex[:8]
    tier = tier or choose_tier(request.player, base_dir)
    started = time.monotonic()
    scan = _Scan(progress if progress is not None else RunProgress())

    problems: List[str] = []
    exit_code: Optional[int] = None
    xlsx_path: Optional[str] = None
    results: Optional[Dict[str, Any]] = None
    finished = False

    with tempfile.TemporaryDirectory(prefix="scout_job_") as tmp:
        json_path = os.path.join(tmp, f"scout_{job_id}.json")
        # wall-clock moment after which scout.py skips the alt step: the kill time minus a safety margin
        alt_deadline = time.time() + timeout - ALT_DEADLINE_MARGIN if bot_alts else None
        argv = build_argv(request, json_path, tier, python=python, db=db, truncate_to_cap=truncate_to_cap,
                          bot_alts=bot_alts, alt_deadline=alt_deadline,
                          skip_offformat=skip_offformat, replay_workers=replay_workers,
                          pairing_first=pairing_first, max_requests_override=max_requests,
                          max_fetches_override=max_replay_fetches, exclude_alts=exclude_alts,
                          ignore_stored_alts=ignore_stored_alts, thread_include=thread_include,
                          include_usage_threads=include_usage_threads, timeout=timeout)
        proc = None
        try:
            proc = await spawn(
                *argv,
                cwd=base_dir,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=_child_env(child_env),
            )
            try:
                await asyncio.wait_for(_drain(proc, scan), timeout)
            except asyncio.TimeoutError:
                problems.append("timeout")
                _kill(proc)
                await proc.wait()
            else:
                finished = True
                exit_code = proc.returncode
        except OSError:
            problems.append("spawn_failed")
        finally:
            if proc is not None and proc.returncode is None:
                _kill(proc)  # also covers cancellation of this task

        if finished:
            stdout = scan.stdout_text
            if exit_code != 0:
                problems.append("nonzero_exit")
            if scan.rate_limited:
                problems.append("rate_limited")
            if scan.pow_gate:
                problems.append("pow_gate")
            if scan.skipped_fetch:
                problems.append("skipped_fetch")

            match = _XLSX_LINE_RE.search(stdout)
            if not match:
                problems.append("no_xlsx")
            else:
                candidate = match.group(1).strip()
                if not os.path.isabs(candidate):
                    candidate = os.path.normpath(os.path.join(base_dir, candidate))
                if os.path.isfile(candidate):
                    xlsx_path = candidate
                else:
                    problems.append("xlsx_missing")

            try:
                with open(json_path, "r", encoding="utf-8") as f:
                    results = json.load(f)
            except (OSError, ValueError):
                problems.append("no_output_json")
            if isinstance(results, dict) and results.get("replay_fetch_truncated"):
                problems.append("truncated")
            if scan.crawl_capped:
                problems.append("crawl_capped")  # forum crawl stopped at --max-requests: not clean, no marker

    clean = not problems
    if clean and write_marker_on_clean:
        try:
            write_marker(request.player, base_dir)
        except OSError:
            logger.warning("could not write .done marker for job %s", job_id)

    logger.info("scout job %s tier=%s clean=%s problems=%s", job_id, tier, clean, problems)
    return RunResult(
        clean=clean,
        problems=tuple(problems),
        tier=tier,
        job_id=job_id,
        exit_code=exit_code,
        xlsx_path=xlsx_path,
        results=results if isinstance(results, dict) else None,
        output=(scan.stdout_text + ("\n" if scan.stdout and scan.stderr else "") + scan.stderr_text)
        if finished else "",
        elapsed_seconds=round(time.monotonic() - started, 3),
        requests=scan.progress.requests,
        replay_fetches=scan.progress.replay_fetches,
        search_replays=scan.progress.search_replays,
        missing_logs=scan.progress.missing_logs,
    )
