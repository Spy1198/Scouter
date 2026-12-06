"""`./scout-cli warm FORMAT`: the incremental forum crawl for a format, without scouting a player.

It runs scout.py --crawl-only over every tournament subforum that can hold FORMAT, in time slices, until every thread in
scope is read (the same cache rules as a scout: cached pages are not refetched, the last page of a thread that can still
grow is refreshed, general discussion and usage-stats threads are skipped). Warm a format once in the background and
later scouts of that format only fetch what is new. Politeness is the scout's: one request at a time, the same delay.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable, List, Optional

SCOUT_DIR = os.path.dirname(os.path.abspath(__file__))
SLICE_SECONDS = 600
MAX_PASSES = 500
DONE_REASONS = ("done", "older than since cutoff")
EXIT_OK, EXIT_INCOMPLETE, EXIT_USAGE = 0, 1, 2


def subforum_ids(fmt: str, since: str) -> List[str]:
    from db import ScoutingDB
    from pipeline import get_candidate_subforums
    from scout import _since_year, parse_since_timestamp
    from subforum_filter import filter_candidates
    kept, _ = filter_candidates(get_candidate_subforums(db=ScoutingDB()), fmt, _since_year(parse_since_timestamp(since)))
    return [str(c["id"]) for c in kept]


def main(argv: Optional[List[str]] = None, *, run: Callable[..., Any] = subprocess.run,
         ids_fn: Callable[[str, str], List[str]] = subforum_ids, out: Any = None,
         stop_file: Optional[str] = None, slice_seconds: float = SLICE_SECONDS) -> int:
    out = out or sys.stdout
    from validation import default_since
    p = argparse.ArgumentParser(prog="scout-cli warm", description="Warm a format's forum cache without scouting a player.")
    p.add_argument("format")
    p.add_argument("--since", default=None, help="YYYY-MM-DD (default: the last 12 months)")
    p.add_argument("--no-format-filter", action="store_true",
                   help="read the threads of every format, as `scout-cli PLAYER FORMAT --no-format-filter` does")
    p.add_argument("--max-passes", type=int, default=MAX_PASSES)
    args = p.parse_args(argv)
    from scout_job import STOP_FILE
    stop_file = stop_file or STOP_FILE
    since = args.since or default_since()
    ids = ids_fn(args.format, since)
    if not ids:
        out.write(f"warm: no subforum can hold {args.format}\n")
        return EXIT_USAGE
    out.write(f"warm: {args.format} since {since}, {len(ids)} subforums, time slices of {slice_seconds:.0f}s\n")
    summary = os.path.join(tempfile.mkdtemp(prefix="warm_"), "crawl_summary.json")
    for n in range(1, args.max_passes + 1):
        if os.path.exists(stop_file):
            out.write("warm: stop file found, stopping. Run it again to continue from the cache.\n")
            return EXIT_INCOMPLETE
        proc = run([sys.executable, os.path.join(SCOUT_DIR, "scout.py"), "--crawl-only", "--subforums", ",".join(ids),
                    "--format", args.format, "--since", since, "--crawl-seconds", f"{slice_seconds:.0f}",
                    "--output", summary] + (["--no-format-filter"] if args.no_format_filter else []), cwd=SCOUT_DIR, stdin=subprocess.DEVNULL)
        if getattr(proc, "returncode", 0) != 0:
            out.write(f"warm: pass {n} failed (exit {proc.returncode}). Run it again to continue from the cache.\n")
            return EXIT_INCOMPLETE
        try:
            with open(summary, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            out.write(f"warm: pass {n} wrote no summary. Run it again to continue from the cache.\n")
            return EXIT_INCOMPLETE
        rest = [s for s in data.get("subforums", []) if (s.get("stopped_reason") or "done") not in DONE_REASONS]
        out.write(f"warm: pass {n}: {data.get('total_requests_used', 0)} requests, {len(rest)} subforums still to finish\n")
        if not rest:
            out.write("warm: every thread in scope is read. The cache is warm.\n")
            return EXIT_OK
        failed = [s for s in rest if s.get("stopped_reason") == "fetch failed"]
        if failed and len(failed) == len(rest):
            out.write("warm: pages could not be fetched (blocked or offline). Run it again later.\n")
            return EXIT_INCOMPLETE
    out.write("warm: pass limit reached. Run it again to continue from the cache.\n")
    return EXIT_INCOMPLETE


if __name__ == "__main__":
    sys.exit(main())
