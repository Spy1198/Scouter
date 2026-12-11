#!/usr/bin/env python3
"""One-command terminal scout: the bot's "Until done" long job, run from the shell.

    ./scout-cli MazedireguKafaf4 gen6ou --since 2023-10-01

It builds the same ScoutRequest the bot does, reads the same crawl settings from bot.env / the environment, and
hands the loop to scout_job.run_job with scout_runner.run_scout as the runner. A thin wrapper around the runner
adds what the terminal needs: real caps on every run, block handling (wait 5 min, retry, give up after 3 blocks in
a row), convergence detection, one clean progress line per phase and per run, and a full log file.

No Discord, no Google Drive. Only the five crawl settings are read from bot.env; the token and every other value
in it are dropped immediately and never printed or logged.
"""

import argparse
import asyncio
import dataclasses
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from bot_config import (DEFAULT_ENV_PATH, ENV_ADAPTIVE_RATE, ENV_BOT_ALTS, ENV_REPLAY_WORKERS, ENV_SKIP_OFFFORMAT,
                        ENV_SMOGON_MAX_RPS, MAX_REPLAY_WORKERS, ConfigError, check_subforums_file, load_env_file)
from alt_report import alt_games_lines
from thread_filter import compile_patterns, filter_lines
from scout_job import (BLOCK_RETRY_PAUSE, PAUSE_BETWEEN_RUNS, PUBLISHABLE_PROBLEMS, STOP_FILE, STOP_TEXT, JobOutcome,
                       is_publishable, run_job)
from scout_runner import REPORT_CAPS, REPORT_TIER, SCOUT_DIR, RunResult, run_scout
from validation import ValidationError, validate_request

MAX_REQUESTS = 800
MAX_REPLAY_FETCHES = 600
DEFAULT_MAX_RUNS = 12
RUN_TIMEOUT = 3600  # seconds per run: 800 requests x ~2 s + 600 fetches / 3 workers + ~150 s overhead fits easily
MAX_BLOCKS_IN_ROW = 3  # Smogon blocks (403/429/proof-of-work) in a row before the CLI gives up
BLOCK_STATUSES = frozenset({"rate_limited", "pow_gate"})
CRAWL_SETTING_NAMES = (ENV_BOT_ALTS, ENV_SKIP_OFFFORMAT, ENV_REPLAY_WORKERS, ENV_ADAPTIVE_RATE, ENV_SMOGON_MAX_RPS)
# Defaults when a setting is absent from bot.env and the environment: the values of the reference gen6ou command.
DEFAULT_WORKERS = 3
DEFAULT_MAX_RPS = 1.0

EXIT_OK, EXIT_INCOMPLETE, EXIT_USAGE, EXIT_INTERRUPTED = 0, 1, 2, 130

RESUME_TEXT = "To resume, run the same command again; the cache keeps all progress."
PHASE_TEXT = {"forum": "forum crawl", "search": "Showdown replay search", "replays": "replay-log fetches"}
STOP_REASONS = dict(STOP_TEXT)
STOP_REASONS["max_runs"] = "the --max-runs limit was reached"
STOP_REASONS["safety_ceiling"] = "the 8 hour safety ceiling was reached"


@dataclass(frozen=True)
class CliSettings:
    bot_alts: bool = False
    skip_offformat: bool = True
    replay_workers: int = DEFAULT_WORKERS
    adaptive_rate: bool = True
    max_rps: Optional[float] = DEFAULT_MAX_RPS

    def child_env(self) -> Optional[Dict[str, str]]:
        if not self.adaptive_rate:
            return None
        env = {"SCOUT_ADAPTIVE_RATE": "1"}
        if self.max_rps is not None:
            env["SCOUT_SMOGON_MAX_RPS"] = repr(self.max_rps)
        return env

    def describe(self) -> str:
        return (f"skip off-format subforums: {'on' if self.skip_offformat else 'off'}, "
                f"replay workers: {self.replay_workers}, "
                f"adaptive rate: {'on' if self.adaptive_rate else 'off'}"
                + (f" (max {self.max_rps} req/s)" if self.adaptive_rate and self.max_rps is not None else "")
                + f", bot alts: {'on' if self.bot_alts else 'off'}")


def _flag(text: str) -> bool:
    return text.strip().lower() in ("1", "true", "yes")


def load_settings(env_path: str = DEFAULT_ENV_PATH, environ: Optional[Mapping[str, str]] = None) -> CliSettings:
    """The bot's crawl settings (environment overrides bot.env). Reads ONLY the five names in CRAWL_SETTING_NAMES.

    Everything else in bot.env (token, guild, user ids) is parsed by load_env_file but never copied out of this
    function. Error messages name the setting, never its value.
    """
    file_values = load_env_file(env_path)
    environ = os.environ if environ is None else environ
    merged: Dict[str, str] = {}
    for name in CRAWL_SETTING_NAMES:
        value = file_values.get(name)
        if environ.get(name, "").strip():
            value = environ[name]
        if value is not None:
            merged[name] = value
    del file_values

    workers = DEFAULT_WORKERS
    if merged.get(ENV_REPLAY_WORKERS, "").strip():
        text = merged[ENV_REPLAY_WORKERS].strip()
        if not re.fullmatch(r"[0-9]+", text) or not 1 <= int(text) <= MAX_REPLAY_WORKERS:
            raise ConfigError(f"{ENV_REPLAY_WORKERS} must be a whole number from 1 to {MAX_REPLAY_WORKERS}.")
        workers = int(text)
    max_rps: Optional[float] = DEFAULT_MAX_RPS
    if merged.get(ENV_SMOGON_MAX_RPS, "").strip():
        try:
            max_rps = float(merged[ENV_SMOGON_MAX_RPS].strip())
        except ValueError:
            raise ConfigError(f"{ENV_SMOGON_MAX_RPS} must be a positive number.") from None
        if not 0 < max_rps < float("inf"):
            raise ConfigError(f"{ENV_SMOGON_MAX_RPS} must be a positive number.")
    return CliSettings(
        bot_alts=_flag(merged.get(ENV_BOT_ALTS, "")),
        skip_offformat=_flag(merged[ENV_SKIP_OFFFORMAT]) if ENV_SKIP_OFFFORMAT in merged else True,
        replay_workers=workers,
        adaptive_rate=_flag(merged[ENV_ADAPTIVE_RATE]) if ENV_ADAPTIVE_RATE in merged else True,
        max_rps=max_rps,
    )


# --------------------------------------------------------------------------- output

def fmt_elapsed(seconds: float) -> str:
    seconds = int(round(seconds))
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return f"{h}h{m:02d}m{s:02d}s" if h else f"{m}m{s:02d}s"


class Console:
    """Prints clean lines and mirrors them (plus the raw run logs) to the log file."""

    def __init__(self, out: Any, log_path: Optional[str]):
        self.out = out
        self.log_path = log_path
        if log_path:
            os.makedirs(os.path.dirname(log_path), exist_ok=True)

    def _log(self, text: str) -> None:
        if not self.log_path:
            return
        try:
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(text if text.endswith("\n") else text + "\n")
        except OSError:
            pass

    def say(self, text: str) -> None:
        self.out.write(text + "\n")
        try:
            self.out.flush()
        except (OSError, ValueError):
            pass
        self._log(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}")

    def raw(self, header: str, text: str) -> None:
        self._log(f"----- {header} -----")
        self._log(text)


def log_path_for(base_dir: str, player: str, fmt: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", player).strip("_") or "player"
    return os.path.join(base_dir, "output", f"{safe}_{fmt}_cli.log")


def warp_connected(run: Callable[..., Any] = subprocess.run) -> Tuple[Optional[bool], str]:
    """(True/False, text) from `warp-cli status`; None when warp-cli is missing or fails. Read-only."""
    try:
        proc = run(["warp-cli", "status"], capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None, "warp-cli not available"
    text = " ".join(((proc.stdout or "") + " " + (proc.stderr or "")).split())[:120]
    return bool(re.search(r"\bConnected\b", text)), text


def stats_of(result: Optional[RunResult]) -> Optional[Dict[str, Any]]:
    if result is None or not isinstance(result.results, dict):
        return None
    stats = result.results.get("stats")
    return stats if isinstance(stats, dict) else None


def totals_of(result: RunResult) -> Optional[Tuple[int, ...]]:
    stats = stats_of(result)
    if stats is None:
        return None
    keys = ("total_games", "wins", "losses", "ties", "unknown", "unconfirmed_count")
    return tuple(int(stats.get(k) or 0) for k in keys)


# --------------------------------------------------------------------------- the runner wrapper

class CliRunner:
    """run_fn for run_job: forces the real caps, retries blocks, detects convergence, prints progress."""

    def __init__(self, base_fn: Callable[..., Any], console: Console, *, max_runs: int, cache_only: bool,
                 sleep: Callable[[float], Any] = asyncio.sleep, block_pause: float = BLOCK_RETRY_PAUSE,
                 max_requests: Optional[int] = None, max_replay_fetches: int = MAX_REPLAY_FETCHES):
        self.base_fn, self.console, self.max_runs = base_fn, console, max_runs
        self.cache_only, self.sleep, self.block_pause = cache_only, sleep, block_pause
        self.max_requests = 0 if cache_only else max_requests  # None: no request cap, the crawl reads every thread
        self.max_replay_fetches = 0 if cache_only else max_replay_fetches
        self.run_no = 0
        self._shown_caps = (self.max_requests, self.max_replay_fetches)
        self.blocks_in_row = 0
        self.total_blocks = 0
        self.converged = False
        self.cache_only_incomplete = False
        self._prev: Optional[Tuple[Tuple[int, ...], bool]] = None  # (totals, crawl_capped) of the previous run

    async def _watch_phases(self, progress: Any) -> None:
        seen = None
        while True:
            phase = getattr(progress, "phase", None)
            if phase != seen:
                seen = phase
                self.console.say(f"  phase: {PHASE_TEXT.get(phase, phase)}")
            await asyncio.sleep(1.0)

    async def __call__(self, request: Any, **kwargs: Any) -> RunResult:
        self.run_no += 1
        reporting = kwargs.get("tier") == REPORT_TIER  # the job's final report run keeps its own caps (REPORT_CAPS)
        if not reporting:
            if self.max_requests is not None:
                kwargs["max_requests"] = self.max_requests
            kwargs["max_replay_fetches"] = self.max_replay_fetches
        self._shown_caps = ((REPORT_CAPS if reporting else (self.max_requests, kwargs["max_replay_fetches"])))
        if self.cache_only:
            kwargs["write_marker_on_clean"] = False  # a cache-only run proves nothing about completeness
        c = self.console
        if reporting:
            c.say("final report run: building the report from the cache (fetches missing replay logs, no forum requests)")
        else:
            c.say(f"run {self.run_no}/{self.max_runs}: starting "
                  f"(requests: {'no cap' if self.max_requests is None else self.max_requests}, "
                  f"{self.max_replay_fetches} replay logs)")
        while True:
            watcher = None
            progress = kwargs.get("progress")
            if progress is not None:
                watcher = asyncio.ensure_future(self._watch_phases(progress))
            try:
                result = await self.base_fn(request, **kwargs)
            finally:
                if watcher is not None:
                    watcher.cancel()
                    await asyncio.gather(watcher, return_exceptions=True)
            c.raw(f"run {self.run_no} output (problems: {', '.join(result.problems) or 'none'})", result.output)
            if set(result.problems) & BLOCK_STATUSES:
                self.blocks_in_row += 1
                self.total_blocks += 1
                if self.blocks_in_row >= MAX_BLOCKS_IN_ROW:
                    c.say(f"run {self.run_no}/{self.max_runs}: Smogon blocked the crawler {MAX_BLOCKS_IN_ROW} times "
                          "in a row (HTTP 403/429); giving up. Wait a while (check Warp), then run the same "
                          "command again.")
                    return result
                c.say(f"run {self.run_no}/{self.max_runs}: Smogon blocked the crawler "
                      f"(block {self.blocks_in_row}/{MAX_BLOCKS_IN_ROW}); waiting {fmt_elapsed(self.block_pause)} "
                      "then retrying")
                await self.sleep(self.block_pause)
                continue
            self.blocks_in_row = 0
            break
        return self._after_run(result)

    def _after_run(self, result: RunResult) -> RunResult:
        c = self.console
        problems = set(result.problems)
        notes: List[str] = []
        if "truncated" in problems:
            notes.append("replay cap hit")
        if "crawl_capped" in problems:
            notes.append("forum reading not finished")
        stats = stats_of(result)
        games = f", games {stats.get('total_games', 0)}" if stats else ""
        bad = problems - PUBLISHABLE_PROBLEMS
        c.say(f"run {self.run_no}/{self.max_runs}: requests {result.requests}"
              f"{'' if self._shown_caps[0] is None else '/' + str(self._shown_caps[0])}, "
              f"logs fetched {result.replay_fetches}/{self._shown_caps[1]}{games}, "
              f"elapsed {fmt_elapsed(result.elapsed_seconds)}"
              + (f" [{', '.join(notes)}]" if notes else "") + (f" [problems: {', '.join(sorted(bad))}]" if bad else ""))

        if not is_publishable(result):
            return result  # a real failure: run_job decides
        totals = totals_of(result)
        capped = "crawl_capped" in problems
        previous, self._prev = self._prev, ((totals, capped) if totals is not None else None)
        if self.cache_only:
            self.cache_only_incomplete = bool(problems)
            return dataclasses.replace(result, clean=True, problems=()) if problems else result
        # Converged: two runs in a row with identical totals. A run that stopped at the forum cap still has crawl
        # left to do, so it never counts as converged (a long stretch without a new game is normal there).
        if problems and totals is not None and previous is not None and previous[0] == totals and not capped:
            self.converged = True
            c.say("totals are identical to the previous run: converged, stopping.")
            return dataclasses.replace(result, clean=True, problems=())
        return result


# --------------------------------------------------------------------------- final report

def print_final(console: Console, outcome: JobOutcome, runner: CliRunner, settings: CliSettings, elapsed: float) -> bool:
    """Prints the result block. Returns True when the result is complete."""
    say = console.say
    result = outcome.result
    stats = stats_of(result)
    complete = outcome.stop_reason == "done" and not runner.converged and not runner.cache_only_incomplete
    say("")
    say("=" * 60)
    if result.xlsx_path:
        say(f"Excel: {result.xlsx_path}")
    else:
        say("Excel: none was produced")
    if stats is not None:
        say(f"Total Games: {stats.get('total_games', 0)}")
        say(f"Wins: {stats.get('wins', 0)}")
        say(f"Losses: {stats.get('losses', 0)}")
        say(f"Ties: {stats.get('ties', 0)}")
        say(f"Unconfirmed: {stats.get('unconfirmed_count', 0)}")
        alts = (result.results or {}).get("scouted_alts") or []
        names = [a.get("name", str(a)) if isinstance(a, dict) else str(a) for a in alts]
        say(f"Alts: {len(names)}" + (f" ({', '.join(names)})" if names else ""))
        for line in alt_games_lines(result.results or {}):
            say(line)
        if getattr(runner, "include_usage_threads", False):
            say("usage-stats threads were READ (--include-usage-threads, debugging only)")
        else:
            say(f"skipped {(result.results or {}).get('skipped_usage_threads', 0)} usage-stats threads")
        say(f"skipped {(result.results or {}).get('skipped_discussion_threads', 0)} general discussion / Q&A threads")
        for line in filter_lines(result.results or {}):
            say(line)
    else:
        say("No results were produced.")
    say("=" * 60)
    rft = (result.results or {}).get("replay_fetch_truncated") if isinstance(result.results, dict) else None
    if runner.cache_only:
        say("Cache-only run: nothing was fetched, so this reflects what the cache holds."
            + (f" {rft.get('unfetched')} replay logs are still unfetched." if rft else ""))
    elif complete:
        say(f"Complete after {outcome.runs} run(s), {fmt_elapsed(elapsed)}.")
    elif runner.converged:
        say(f"Stopped: totals stopped changing (converged) after {outcome.runs} run(s), {fmt_elapsed(elapsed)}. "
            "Remaining gaps are replays that could not be fetched.")
    else:
        why = STOP_REASONS.get(outcome.stop_reason, f"a run failed ({outcome.stop_reason})")
        if outcome.stop_reason == "failed" and outcome.last_problems:
            why += f" ({', '.join(outcome.last_problems)})"
        say(f"INCOMPLETE after {outcome.runs} run(s), {fmt_elapsed(elapsed)}: {why}. The numbers above are a "
            f"lower bound. {RESUME_TEXT}")
    if outcome.report_run:
        say("The final report was built by an extra report run from the cache.")
    return complete or runner.converged or runner.cache_only


# --------------------------------------------------------------------------- entry point

def parse_args(argv: Optional[List[str]]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="scout-cli", description="Scout a player until the result is complete.")
    p.add_argument("player")
    p.add_argument("format", nargs="?", default="gen9ou")
    p.add_argument("--since", default=None, help="YYYY-MM-DD (default: the last 12 months)")
    p.add_argument("--subforums", default="all", help="'all' (default) or comma-separated subforum IDs/names")
    p.add_argument("--no-format-filter", action="store_true", help="do not filter thread titles by format")
    p.add_argument("--cache-only", action="store_true", help="no forum requests and no replay fetches")
    p.add_argument("--ev-infer", action="store_true",
                   help="also write a copy of the report with the EV Inference + Paste sheets and a paste .txt (reads cached logs only)")
    p.add_argument("--alt", action="append", default=[], metavar="NAME",
                   help="a Showdown name you know is the player's; its games count as confirmed, labelled "
                        "'manual alt' (repeatable, comma-separated; this run only)")
    p.add_argument("--include-probable", action="store_true",
                   help="also count the probable alts that are normally only listed, labelled "
                        "'probable alt (unconfirmed)'")
    p.add_argument("--exclude-alt", action="append", default=[], metavar="NAME",
                   help="never treat NAME as an alt of the player in this run (repeatable, comma-separated); "
                        "stored alt rows are kept, only skipped")
    p.add_argument("--thread-include", action="append", default=[], metavar="REGEX",
                   help="keep only confirmed games whose source thread title matches REGEX (case-insensitive, "
                        "repeatable); stats, alt report and Excel use the kept games only, unconfirmed games are "
                        "not filtered")
    p.add_argument("--include-usage-threads", action="store_true",
                   help="DEBUGGING ONLY: also read usage-stats threads (see usage_threads.py); by default "
                        "they are never read")
    p.add_argument("--use-team-library", action="store_true",
                   help="also write a PRIVATE copy of the report whose Team Finder sheet shows matches from your "
                        "team library (teams_library/); the normal report never contains them")
    p.add_argument("--ignore-stored-alts", action="store_true",
                   help="do not read the stored alt rows of the player in this run (alts from current evidence only; "
                        "the rows are kept)")
    p.add_argument("--max-runs", type=int, default=DEFAULT_MAX_RUNS)
    args = p.parse_args(argv)
    if args.max_runs < 1:
        p.error("--max-runs must be at least 1")
    try:
        compile_patterns(args.thread_include)
    except ValueError as exc:
        p.error(str(exc))
    return args


async def _run(args: argparse.Namespace, settings: CliSettings, console: Console, request: Any,
               base_fn: Callable[..., Any], sleep: Callable[[float], Any], pause: float, stop_file: str,
               block_pause: float) -> Tuple[JobOutcome, CliRunner]:
    max_runs = 1 if args.cache_only else args.max_runs
    runner = CliRunner(base_fn, console, max_runs=max_runs, cache_only=args.cache_only, sleep=sleep,
                       block_pause=block_pause)
    runner.cache_only = args.cache_only
    runner.include_usage_threads = args.include_usage_threads
    run_kwargs: Dict[str, Any] = {}
    if settings.skip_offformat:
        run_kwargs["skip_offformat"] = True
    if settings.replay_workers > 1:
        run_kwargs["replay_workers"] = settings.replay_workers
    excluded = [n.strip() for item in args.exclude_alt for n in item.split(",") if n.strip()]
    if excluded:
        run_kwargs["exclude_alts"] = excluded
    if args.ignore_stored_alts:
        run_kwargs["ignore_stored_alts"] = True
    if args.include_usage_threads:
        run_kwargs["include_usage_threads"] = True
    if args.thread_include:
        run_kwargs["thread_include"] = list(args.thread_include)
    child_env = settings.child_env()
    if child_env:
        run_kwargs["child_env"] = child_env
    outcome = await run_job(
        request, runner, limit_seconds=None, run_timeout=RUN_TIMEOUT, long_run_timeout=RUN_TIMEOUT,
        bot_alts=settings.bot_alts, sleep=sleep, stop_file=stop_file, pause=pause, max_runs=max_runs,
        run_kwargs=run_kwargs, block_retries=0,  # blocks are handled (3 in a row) by CliRunner
    )
    return outcome, runner


def _ev_infer_step(console: "Console", outcome: JobOutcome, base_dir: str) -> None:
    """--ev-infer: INFERENCE sheets from cached logs (read-only). Never fails the scout: problems are only reported."""
    results = outcome.result.results
    if not isinstance(results, dict) or not results.get("confirmed"):
        console.say("EV Inference: no games to read, skipped.")
        return
    try:
        import ev_cli
        paths = ev_cli.run_ev_infer(results, os.path.join(base_dir, "scout.db"), os.path.join(base_dir, "output"))
    except Exception as e:                      # inference is an extra: a failure must not hide the scout result
        console.say(f"EV Inference failed ({type(e).__name__}); the normal report above is unaffected.")
        return
    console.say(f"EV Inference (INFERRED, not exact): {paths['workbook']}")
    console.say(f"Showdown pastes: {paths['paste']}")


def _team_library_step(console: "Console", outcome: JobOutcome, base_dir: str) -> None:
    """--use-team-library: a second, private workbook with library matches. The normal report is left alone."""
    results = outcome.result.results
    if not isinstance(results, dict) or not results.get("confirmed"):
        console.say("Team library: no games to match, skipped.")
        return
    try:
        import library_match
        import library_prior
        import team_library
        teams = team_library.load(os.path.join(base_dir, "teams_library"))
        if not teams:
            console.say("Team library: empty. Run ./scout-cli library-import first.")
            return
        import ev_report
        import posted_teams
        import team_finder
        from excel_writer import build_workbook
        db_path = os.path.join(base_dir, "scout.db")
        data = team_finder.build(results, ev_report.db_log_fetcher(db_path), team_finder.cache_dir_for(db_path),
                                 posted_teams.folder_for(db_path))
        posted = posted_teams.load(posted_teams.folder_for(db_path))
        data = library_prior.refine(data, results, ev_report.db_log_fetcher(db_path), teams, posted,
                                    time.monotonic() + team_finder.SOLVE_SECONDS)
        done = data.get("library_resolve") or {}
        console.say("Team library re-solve: " + (", ".join(f"{n} {what}" for what, n in sorted(done.items())) or "no teams"))
        data = library_prior.apply(library_match.annotate(data, teams), teams)
        path = build_workbook(dict(results, team_finder=data),
                              out_dir=os.path.join(base_dir, "output", "private_library"))
    except Exception as e:                      # an extra: a failure must not hide the scout result
        console.say(f"Team library step failed ({type(e).__name__}); the normal report above is unaffected.")
        return
    matched = sum(1 for row in data["rows"] if row["library_matches"])
    console.say(f"Team library: {matched} of {len(data['rows'])} teams have a match ({len(teams)} library teams).")
    console.say(f"PRIVATE report (do not share): {path}")


def main(argv: Optional[List[str]] = None, *, run_fn: Optional[Callable[..., Any]] = None,
         sleep: Optional[Callable[[float], Any]] = None, warp_fn: Callable[[], Tuple[Optional[bool], str]] = warp_connected,
         env_path: str = DEFAULT_ENV_PATH, environ: Optional[Mapping[str, str]] = None, out: Any = None,
         base_dir: str = SCOUT_DIR, block_pause: float = BLOCK_RETRY_PAUSE, pause: float = PAUSE_BETWEEN_RUNS,
         stop_file: str = STOP_FILE) -> int:
    out = out or sys.stdout
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] and argv[0] == "warm":
        import warm_cli                         # forum crawl of a format without scouting a player
        return warm_cli.main(argv[1:], out=out)
    if argv[:1] and argv[0] in ("library-import", "library-scan", "library-stats"):
        import library_cli                      # private team library: reachable from this terminal command only
        return library_cli.main(argv, say=lambda text: (out.write(text + "\n"), out.flush()))
    args = parse_args(argv)
    try:
        settings = load_settings(env_path, environ)
    except ConfigError as e:
        out.write(f"scout-cli: configuration error: {e}\n")
        return EXIT_USAGE
    entries: List[Dict[str, Any]] = []
    if args.subforums.strip().lower() not in ("", "all"):
        try:
            entries = check_subforums_file()
        except ConfigError as e:
            out.write(f"scout-cli: {e}\n")
            return EXIT_USAGE
    try:
        request = validate_request(
            args.player, args.format, args.since, None if args.subforums.strip().lower() in ("", "all") else args.subforums,
            format_filter=not args.no_format_filter, entries=entries, time_limit="Until done",
            alts=",".join(args.alt), include_probable=args.include_probable)
    except ValidationError as e:
        out.write(f"scout-cli: {e}\n")
        return EXIT_USAGE

    console = Console(out, log_path_for(base_dir, request.player, request.format))
    console.say(f"scout-cli: {request.player} {request.format} since {request.since}, "
                f"subforums {'all' if request.tour is None else ','.join(request.tour)}"
                + (f", manual alts: {', '.join(request.alts)}" if request.alts else "")
                + (", probable alts counted" if request.include_probable else "")
                + (", cache-only" if args.cache_only else ""))
    console.say(f"settings: {settings.describe()}")
    console.say(f"log: {console.log_path}")
    connected, status_text = warp_fn()
    if connected:
        console.say("Warp: connected.")
    else:
        console.say(f"WARNING: Cloudflare Warp does not look connected ({status_text or 'no status'}). "
                    "Smogon may block the crawler. (scout-cli does not change network settings.)")

    started = time.monotonic()
    try:
        outcome, runner = asyncio.run(_run(
            args, settings, console, request, run_fn or run_scout, sleep or asyncio.sleep, pause, stop_file,
            block_pause))
    except (KeyboardInterrupt, asyncio.CancelledError):
        console.say("")
        console.say(f"Interrupted. Any running scout.py was stopped. {RESUME_TEXT}")
        return EXIT_INTERRUPTED
    complete = print_final(console, outcome, runner, settings, time.monotonic() - started)
    if args.ev_infer:
        _ev_infer_step(console, outcome, base_dir)
    if args.use_team_library:
        _team_library_step(console, outcome, base_dir)
    return EXIT_OK if complete else EXIT_INCOMPLETE


if __name__ == "__main__":
    sys.exit(main())
