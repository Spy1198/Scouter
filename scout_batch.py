#!/usr/bin/env python3
"""Batch scout: run a list of players one after another through scout_cli.main, with one summary line per player
and one summary file at the end.

    ./scout-batch players.txt gen8ou --since 2023-10-01 [--cache-only] [--subforums all] [--no-format-filter]

players.txt: one player per line; blank lines and lines starting with '#' are ignored; duplicates (any case) run once.
Nothing here talks to Smogon itself: every player goes through scout_cli.main (same caps, block handling, logs),
and this module only reads what that prints. It stops cleanly, and writes the summary, when Smogon has blocked the
crawler 3 times in a row (inside one player or across players), when you press Ctrl+C, or when the list is done.
"""

import argparse
import io
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Sequence, TextIO, Tuple

import scout_cli
from scout_runner import SCOUT_DIR
from validation import ValidationError, validate_player

MAX_BLOCKS_IN_ROW = 3
EXIT_OK, EXIT_INCOMPLETE, EXIT_USAGE, EXIT_INTERRUPTED, EXIT_BLOCKED = 0, 1, 2, 130, 3

_BLOCK_RE = re.compile(r"Smogon blocked the crawler")
_RUN_DONE_RE = re.compile(r"^(?:\S+ )?(?:\d\d:\d\d:\d\d )?run \d+/\d+: requests \d+/\d+")
_NUM = lambda label: re.compile(rf"^{label}:\s*(\d+)\s*$", re.M)  # noqa: E731


@dataclass
class PlayerResult:
    player: str
    status: str                       # complete | incomplete | blocked | error | usage | interrupted | not run | skipped
    exit_code: Optional[int] = None
    games: Optional[int] = None
    wins: Optional[int] = None
    losses: Optional[int] = None
    ties: Optional[int] = None
    unconfirmed: Optional[int] = None
    alts: Optional[int] = None
    excel: Optional[str] = None
    elapsed: float = 0.0
    note: str = ""

    def line(self, index: int, total: int) -> str:
        head = f"[{index}/{total}] {self.player}: {self.status.upper()}"
        if self.games is not None:
            head += (f", {self.games} games ({self.wins}W/{self.losses}L/{self.ties}T), unconfirmed {self.unconfirmed}, "
                     f"alts {self.alts}")
        if self.excel:
            head += f", {self.excel}"
        head += f", {scout_cli.fmt_elapsed(self.elapsed)}"
        return head + (f" ({self.note})" if self.note else "")


def read_players(path: str) -> Tuple[List[str], List[str]]:
    """(players in order, problems). Invalid names are reported, not run; duplicates run once."""
    players: List[str] = []
    problems: List[str] = []
    seen = set()
    with open(path, "r", encoding="utf-8") as fh:
        for n, raw in enumerate(fh, 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            try:
                name = validate_player(line)
            except ValidationError as e:
                problems.append(f"line {n}: {line!r} skipped ({e})")
                continue
            key = name.casefold()
            if key in seen:
                problems.append(f"line {n}: {name!r} is listed twice, running it once")
                continue
            seen.add(key)
            players.append(name)
    return players, problems


def parse_output(text: str) -> Dict[str, Any]:
    """Pull the final result block that scout_cli prints. Missing pieces stay None."""
    out: Dict[str, Any] = {}
    for key, label in (("games", "Total Games"), ("wins", "Wins"), ("losses", "Losses"), ("ties", "Ties"),
                       ("unconfirmed", "Unconfirmed")):
        m = _NUM(label).search(text)
        out[key] = int(m.group(1)) if m else None
    m = re.search(r"^Alts:\s*(\d+)", text, re.M)
    out["alts"] = int(m.group(1)) if m else None
    m = re.search(r"^Excel:\s*(\S.*)$", text, re.M)
    out["excel"] = m.group(1).strip() if m and "none was produced" not in m.group(1) else None
    out["complete"] = bool(re.search(r"^Complete after", text, re.M))
    out["incomplete"] = "INCOMPLETE after" in text
    out["gave_up_on_blocks"] = f"blocked the crawler {MAX_BLOCKS_IN_ROW} times in a row" in text
    return out


def block_streak(text: str, streak: int) -> int:
    """Consecutive Smogon blocks, carried over from before this player: a run that finished normally resets it."""
    for line in text.splitlines():
        if _BLOCK_RE.search(line):
            streak += 1
        elif _RUN_DONE_RE.match(line.strip()):
            streak = 0
    return streak


def batch_argv(player: str, fmt: str, since: Optional[str], subforums: Optional[str], no_format_filter: bool,
               cache_only: bool, max_runs: Optional[int]) -> List[str]:
    argv = [player, fmt]
    if since:
        argv += ["--since", since]
    if subforums:
        argv += ["--subforums", subforums]
    if no_format_filter:
        argv.append("--no-format-filter")
    if cache_only:
        argv.append("--cache-only")
    if max_runs:
        argv += ["--max-runs", str(max_runs)]
    return argv


class _Tee(io.StringIO):
    """Captures what scout_cli prints and echoes it, so the terminal still shows live progress."""

    def __init__(self, echo: Optional[TextIO]):
        super().__init__()
        self._echo = echo

    def write(self, s: str) -> int:
        if self._echo is not None:
            self._echo.write(s)
            self._echo.flush()
        return super().write(s)


def run_batch(players: Sequence[str], fmt: str, *, since: Optional[str] = None, subforums: Optional[str] = None,
              no_format_filter: bool = False, cache_only: bool = False, max_runs: Optional[int] = None,
              main_fn: Callable[..., int] = scout_cli.main,
              main_kwargs: Optional[Dict[str, Any]] = None, out: Optional[TextIO] = None,
              clock: Callable[[], float] = time.monotonic, show_progress: bool = True) -> Tuple[List[PlayerResult], str, int]:
    """Runs every player in order. Returns (results, stop_reason, exit_code). stop_reason: done | blocked | interrupted."""
    out = out or sys.stdout
    results: List[PlayerResult] = []
    streak = 0
    stop = "done"
    total = len(players)
    for i, player in enumerate(players, 1):
        out.write(f"\n=== [{i}/{total}] {player} {fmt} ===\n")
        out.flush()
        buf = _Tee(out if show_progress else None)
        started = clock()
        argv = batch_argv(player, fmt, since, subforums, no_format_filter, cache_only, max_runs)
        try:
            code = main_fn(argv, out=buf, **(main_kwargs or {}))
        except KeyboardInterrupt:
            results.append(PlayerResult(player, "interrupted", None, elapsed=clock() - started, note="Ctrl+C"))
            stop = "interrupted"
            break
        except Exception as e:                   # one broken player must not end the batch
            results.append(PlayerResult(player, "error", None, elapsed=clock() - started, note=type(e).__name__))
            continue
        text = buf.getvalue()
        info = parse_output(text)
        streak = block_streak(text, streak)
        elapsed = clock() - started
        if code == scout_cli.EXIT_INTERRUPTED:
            res = PlayerResult(player, "interrupted", code, elapsed=elapsed, note="Ctrl+C")
            stop = "interrupted"
        elif code == scout_cli.EXIT_USAGE:
            res = PlayerResult(player, "usage", code, elapsed=elapsed, note="bad input or settings, see the log")
        elif info["gave_up_on_blocks"] or streak >= MAX_BLOCKS_IN_ROW:
            res = PlayerResult(player, "blocked", code, elapsed=elapsed, note="Smogon blocked the crawler 3 times in a row")
            stop = "blocked"
        elif code == scout_cli.EXIT_OK:
            res = PlayerResult(player, "complete", code, elapsed=elapsed)
        else:
            res = PlayerResult(player, "incomplete", code, elapsed=elapsed, note="numbers are a lower bound")
        for key in ("games", "wins", "losses", "ties", "unconfirmed", "alts", "excel"):
            setattr(res, key, info.get(key))
        results.append(res)
        out.write(res.line(i, total) + "\n")
        out.flush()
        if stop != "done":
            break
    for player in players[len(results):]:
        results.append(PlayerResult(player, "not run"))
    code = {"done": EXIT_OK, "blocked": EXIT_BLOCKED, "interrupted": EXIT_INTERRUPTED}[stop]
    if stop == "done" and any(r.status in ("incomplete", "error", "usage") for r in results):
        code = EXIT_INCOMPLETE
    return results, stop, code


def render_summary(results: List[PlayerResult], fmt: str, stop: str, args_text: str, problems: List[str],
                   when: Optional[datetime] = None) -> str:
    when = when or datetime.now()
    lines = [f"Batch scout summary, {when:%Y-%m-%d %H:%M}", f"format: {fmt}", f"command: {args_text}", ""]
    total = len(results)
    for i, r in enumerate(results, 1):
        lines.append(r.line(i, total))
    counts: Dict[str, int] = {}
    for r in results:
        counts[r.status] = counts.get(r.status, 0) + 1
    lines += ["", "totals: " + ", ".join(f"{n} {s}" for s, n in sorted(counts.items()))]
    games = sum(r.games or 0 for r in results)
    lines.append(f"games found (sum over players, an alt may be counted under two players): {games}")
    if stop == "blocked":
        lines.append("STOPPED: Smogon blocked the crawler 3 times in a row. Check Warp (warp-cli status), wait, then run the "
                     "remaining players (see the remaining-players file) with the same command.")
    elif stop == "interrupted":
        lines.append("STOPPED by Ctrl+C. Run the remaining players (see the remaining-players file) to continue; the cache keeps all progress.")
    elif any(r.status == "incomplete" for r in results):
        lines.append("Some players are INCOMPLETE (lower bounds): run the batch again for them; the cache keeps all progress.")
    if problems:
        lines += ["", "input notes:"] + [f"  {p}" for p in problems]
    return "\n".join(lines) + "\n"


def write_outputs(results: List[PlayerResult], fmt: str, stop: str, args_text: str, problems: List[str],
                  out_dir: str, when: Optional[datetime] = None) -> Tuple[str, Optional[str]]:
    """Writes the summary file (and a remaining-players file when the batch did not finish). Returns their paths."""
    when = when or datetime.now()
    os.makedirs(out_dir, exist_ok=True)
    stamp = when.strftime("%Y%m%d_%H%M%S")
    summary = os.path.join(out_dir, f"batch_{fmt}_{stamp}_summary.txt")
    with open(summary, "w", encoding="utf-8") as fh:
        fh.write(render_summary(results, fmt, stop, args_text, problems, when))
    remaining = [r.player for r in results if r.status in ("not run", "interrupted", "blocked")]
    rem_path = None
    if remaining:
        rem_path = os.path.join(out_dir, f"batch_{fmt}_{stamp}_remaining.txt")
        with open(rem_path, "w", encoding="utf-8") as fh:
            fh.write("# players not finished by the batch above (blocked / interrupted / not run)\n")
            fh.write("\n".join(remaining) + "\n")
    return summary, rem_path


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="scout-batch", description="Scout a list of players one after another.")
    p.add_argument("players_file", help="text file, one player per line ('#' lines and blanks ignored)")
    p.add_argument("format", nargs="?", default="gen9ou")
    p.add_argument("--since", default=None, help="YYYY-MM-DD (default: the last 12 months)")
    p.add_argument("--subforums", default=None, help="'all' (default) or comma-separated subforum IDs/names")
    p.add_argument("--no-format-filter", action="store_true")
    p.add_argument("--cache-only", action="store_true", help="no forum requests and no replay fetches")
    p.add_argument("--max-runs", type=int, default=None)
    p.add_argument("--quiet", action="store_true", help="only the per-player lines, not each player's live progress")
    return p.parse_args(argv)


def main(argv: Optional[List[str]] = None, *, main_fn: Callable[..., int] = scout_cli.main,
         main_kwargs: Optional[Dict[str, Any]] = None, out: Optional[TextIO] = None, base_dir: str = SCOUT_DIR) -> int:
    out = out or sys.stdout
    args = parse_args(argv)
    try:
        players, problems = read_players(args.players_file)
    except OSError as e:
        out.write(f"scout-batch: cannot read {args.players_file}: {type(e).__name__}\n")
        return EXIT_USAGE
    if not players:
        out.write("scout-batch: no players in the file.\n")
        return EXIT_USAGE
    for p in problems:
        out.write(f"scout-batch: {p}\n")
    out.write(f"scout-batch: {len(players)} player(s), {args.format}"
              + (f", since {args.since}" if args.since else "") + (", cache-only" if args.cache_only else "") + "\n")
    kwargs = dict(main_kwargs or {})
    kwargs.setdefault("base_dir", base_dir)
    results, stop, code = run_batch(
        players, args.format, since=args.since, subforums=args.subforums, no_format_filter=args.no_format_filter,
        cache_only=args.cache_only, max_runs=args.max_runs, main_fn=main_fn, main_kwargs=kwargs,
        out=out, show_progress=not args.quiet)
    args_text = " ".join(argv if argv is not None else sys.argv[1:])
    summary, remaining = write_outputs(results, args.format, stop, args_text, problems, os.path.join(base_dir, "output"))
    out.write(f"\nsummary: {summary}\n")
    if remaining:
        out.write(f"remaining players: {remaining}\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
