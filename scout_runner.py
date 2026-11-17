"""Runs scout.py as a subprocess for the Discord bot (no Discord imports).

One call = one scout run: pick the cache tier from the per-player .done marker, build an argv list
(never a shell string), run it with stdin=/dev/null, and classify the outcome. The .done marker is
written only when the run is clean.
"""

import asyncio
import logging
import os
import re
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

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

# Substrings in stdout+stderr that make a run not clean.
SKIPPED_FETCH_TEXT = "skipping replay log fetch"
RATE_LIMIT_TEXTS = ("Aborting crawl", "RateLimitError")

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
) -> List[str]:
    max_requests, max_fetches = TIERS[tier]
    subforums = "all" if request.tour is None else ",".join(request.tour)
    argv = [
        python or sys.executable,
        "scout.py",
        f"--player={request.player}",
        f"--format={request.format}",
        f"--subforums={subforums}",
        "--crawl-approved",
        f"--since={request.since}",
        f"--max-requests={max_requests}",
        f"--max-replay-fetches={max_fetches}",
        "--yes",
        "--excel",
        f"--output={json_path}",
        f"--db={db}",
    ]
    if not request.format_filter:
        argv.append("--no-format-filter")
    if truncate_to_cap:
        argv.append("--truncate-to-cap")
    if bot_alts:
        argv.append("--bot-alts")
        if alt_deadline is not None:
            argv.append(f"--alt-deadline={alt_deadline:.0f}")
    return argv


def _child_env() -> Dict[str, str]:
    """Inherit the environment but never hand the bot's own settings (token etc.) to scout.py."""
    return {k: v for k, v in os.environ.items() if not k.startswith("SCOUT_")}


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
) -> RunResult:
    spawn = spawn or asyncio.create_subprocess_exec
    job_id = job_id or uuid.uuid4().hex[:8]
    tier = choose_tier(request.player, base_dir)
    started = time.monotonic()

    problems: List[str] = []
    exit_code: Optional[int] = None
    stdout = stderr = ""
    xlsx_path: Optional[str] = None
    results: Optional[Dict[str, Any]] = None
    finished = False

    with tempfile.TemporaryDirectory(prefix="scout_job_") as tmp:
        json_path = os.path.join(tmp, f"scout_{job_id}.json")
        # wall-clock moment after which scout.py skips the alt step: the kill time minus a safety margin
        alt_deadline = time.time() + timeout - ALT_DEADLINE_MARGIN if bot_alts else None
        argv = build_argv(request, json_path, tier, python=python, db=db, truncate_to_cap=truncate_to_cap,
                          bot_alts=bot_alts, alt_deadline=alt_deadline)
        proc = None
        try:
            proc = await spawn(
                *argv,
                cwd=base_dir,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=_child_env(),
            )
            try:
                out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout)
            except asyncio.TimeoutError:
                problems.append("timeout")
                _kill(proc)
                await proc.wait()
            else:
                finished = True
                exit_code = proc.returncode
                stdout = out_b.decode("utf-8", errors="replace")
                stderr = err_b.decode("utf-8", errors="replace")
        except OSError:
            problems.append("spawn_failed")
        finally:
            if proc is not None and proc.returncode is None:
                _kill(proc)  # also covers cancellation of this task

        if finished:
            combined = stdout + "\n" + stderr
            if exit_code != 0:
                problems.append("nonzero_exit")
            if any(text in combined for text in RATE_LIMIT_TEXTS):
                problems.append("rate_limited")
            if SKIPPED_FETCH_TEXT in combined:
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
        output=(stdout + ("\n" if stdout and stderr else "") + stderr) if finished else "",
        elapsed_seconds=round(time.monotonic() - started, 3),
    )
