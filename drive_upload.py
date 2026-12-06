"""Uploads a finished xlsx to Google Drive with rclone and returns a share link (no Discord imports).

`rclone copy <file> gdrive:Scouter/` (up to 3 attempts), then `rclone link gdrive:Scouter/<name>`. Both are run as argv lists
(never through a shell) with their own timeout. ANY failure returns None, so the caller can fall back to
telling the user where the file is on the host. The share link is never logged.
"""

import asyncio
import logging
import os
import re
import time
from typing import Any, Callable, List, Optional, Sequence

logger = logging.getLogger("scout.drive")

DEFAULT_REMOTE = "gdrive:Scouter/"
DEFAULT_RCLONE = "rclone"
COPY_TIMEOUT = 180  # seconds, the minimum per attempt; a ~16 MB workbook normally takes well under a minute
COPY_SECONDS_PER_MB = 20  # the timeout grows with the file: max(COPY_TIMEOUT, size in MB * this)
COPY_ATTEMPTS = 3
COPY_PAUSES = (5, 20)  # waits before the 2nd and 3rd attempt
# rclone's own limits, so a stalled connection fails (and is retried) instead of hanging: --timeout is the idle
# timeout for a transfer, --contimeout the connect timeout
RCLONE_FLAGS = ["--timeout", "60s", "--contimeout", "30s", "--retries", "3", "--low-level-retries", "5"]
LINK_TIMEOUT = 30
LINK_RETRY_TIMEOUT = 120  # the one retry of `rclone link` after a timeout or failure
LINK_RETRY_PAUSE = 5

_LINK_RE = re.compile(r"https://\S+")


class StartFailed(Exception):
    """rclone could not be started at all (missing binary): retrying cannot help."""


def _child_env() -> dict:
    """Inherit the environment (rclone needs HOME for its config) but never hand over the bot's SCOUT_* settings."""
    return {k: v for k, v in os.environ.items() if not k.startswith("SCOUT_")}


def _kill(proc: Any) -> None:
    try:
        proc.kill()
    except ProcessLookupError:
        pass


def copy_timeout_for(size_bytes: int) -> float:
    return max(float(COPY_TIMEOUT), COPY_SECONDS_PER_MB * size_bytes / (1024 * 1024))


def retry_command(xlsx_path: str, remote: str = DEFAULT_REMOTE, rclone: str = DEFAULT_RCLONE) -> str:
    """The shell command that uploads a workbook by hand and prints its share link."""
    remote_dir = remote if remote.endswith("/") else remote + "/"
    return (f'{rclone} copy "{xlsx_path}" {remote_dir} && '
            f'{rclone} link "{remote_dir}{os.path.basename(xlsx_path)}"')


def valid_link(text: str) -> Optional[str]:
    """The stripped stdout of `rclone link` if it is a single https URL, else None."""
    link = text.strip()
    return link if link and _LINK_RE.fullmatch(link) else None


_FILE_ID_RE = re.compile(r"(?:/file/d/|[?&]id=)([A-Za-z0-9_-]{10,})")


def sheets_link(link: str) -> str:
    """The share link as a Google Sheets URL (https://docs.google.com/spreadsheets/d/<id>/edit) for the same Drive file:
    the same upload and the same sharing, only the address opens the workbook in Sheets. The old link when the file
    id cannot be read from it."""
    match = _FILE_ID_RE.search(link or "")
    return f"https://docs.google.com/spreadsheets/d/{match.group(1)}/edit" if match else link


async def _run_rclone(argv: List[str], timeout: float, spawn: Callable[..., Any], stage: str) -> Optional[str]:
    """Run one rclone command. Returns decoded stdout, or None on timeout or non-zero exit (StartFailed if it cannot start).

    stderr is captured but ignored: rclone prints a shared-client_id deprecation notice there on success.
    """
    proc = None
    try:
        proc = await spawn(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=_child_env(),
        )
        try:
            out, _err = await asyncio.wait_for(proc.communicate(), timeout)
        except asyncio.TimeoutError:
            logger.warning("rclone %s timed out after %ss", stage, timeout)
            _kill(proc)
            await proc.wait()
            return None
        if proc.returncode != 0:
            logger.warning("rclone %s failed (exit code %s)", stage, proc.returncode)
            return None
        return out.decode("utf-8", errors="replace")
    except OSError as e:
        logger.warning("rclone %s could not start: %s", stage, type(e).__name__)
        raise StartFailed() from e
    finally:
        if proc is not None and proc.returncode is None:
            _kill(proc)  # also covers cancellation of this task


async def upload_to_drive(
    xlsx_path: str,
    *,
    remote: str = DEFAULT_REMOTE,
    rclone: str = DEFAULT_RCLONE,
    copy_timeout: Optional[float] = None,
    link_timeout: float = LINK_TIMEOUT,
    link_retry_timeout: float = LINK_RETRY_TIMEOUT,
    link_retry_pause: float = LINK_RETRY_PAUSE,
    attempts: int = COPY_ATTEMPTS,
    pauses: Sequence[float] = COPY_PAUSES,
    spawn: Optional[Callable[..., Any]] = None,
) -> Optional[str]:
    """Copy the workbook to Drive and return its share link, or None when every attempt failed.

    The copy is tried up to `attempts` times with a growing wait between tries; each try has its own timeout, at least
    COPY_TIMEOUT and larger for a big file (copy_timeout overrides it). File size and elapsed time are logged per try."""
    spawn = spawn or asyncio.create_subprocess_exec
    try:
        if not xlsx_path or not os.path.isfile(xlsx_path):
            logger.warning("drive upload skipped: workbook not found")
            return None
        name = os.path.basename(xlsx_path)
        remote_dir = remote if remote.endswith("/") else remote + "/"
        size = os.path.getsize(xlsx_path)
        timeout = copy_timeout if copy_timeout is not None else copy_timeout_for(size)

        copied = False
        for attempt in range(1, max(1, attempts) + 1):
            if attempt > 1:
                wait = pauses[min(attempt - 2, len(pauses) - 1)] if pauses else 0
                logger.info("drive upload: waiting %ss before attempt %d", wait, attempt)
                await asyncio.sleep(wait)
            started = time.monotonic()
            out = await _run_rclone([rclone, "copy", xlsx_path, remote_dir] + RCLONE_FLAGS, timeout, spawn,
                                    f"copy attempt {attempt}/{attempts}")
            logger.info("drive upload attempt %d/%d: %s, %.1f MB, %.1fs (timeout %.0fs)", attempt, attempts,
                        "ok" if out is not None else "failed", size / (1024 * 1024), time.monotonic() - started,
                        timeout)
            if out is not None:
                copied = True
                break
        if not copied:
            return None
        link_argv = [rclone, "link", remote_dir + name] + ["--timeout", "60s", "--contimeout", "30s"]
        out = await _run_rclone(link_argv, link_timeout, spawn, "link")
        if out is None:  # one retry with a longer timeout (the copy is not repeated)
            await asyncio.sleep(link_retry_pause)
            out = await _run_rclone(link_argv, link_retry_timeout, spawn, "link retry")
        if out is None:
            return None
        link = valid_link(out)
        if link is None:
            logger.warning("rclone link returned something that is not a single https URL")
            return None
        logger.info("drive upload completed")  # deliberately does not include the link
        return sheets_link(link)
    except StartFailed:
        return None
    except Exception as e:  # never let an upload problem break the run report
        logger.warning("drive upload failed unexpectedly: %s", type(e).__name__)
        return None
