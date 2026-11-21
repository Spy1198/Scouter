"""Uploads a finished xlsx to Google Drive with rclone and returns a share link (no Discord imports).

`rclone copy <file> gdrive:Scouter/`, then `rclone link gdrive:Scouter/<name>`. Both are run as argv lists
(never through a shell) with their own timeout. ANY failure returns None, so the caller can fall back to
telling the user where the file is on the host. The share link is never logged.
"""

import asyncio
import logging
import os
import re
from typing import Any, Callable, List, Optional

logger = logging.getLogger("scout.drive")

DEFAULT_REMOTE = "gdrive:Scouter/"
DEFAULT_RCLONE = "rclone"
COPY_TIMEOUT = 180  # seconds; a ~16 MB workbook normally takes well under a minute
LINK_TIMEOUT = 30
LINK_RETRY_TIMEOUT = 120  # the one retry of `rclone link` after a timeout or failure
LINK_RETRY_PAUSE = 5

_LINK_RE = re.compile(r"https://\S+")


def _child_env() -> dict:
    """Inherit the environment (rclone needs HOME for its config) but never hand over the bot's SCOUT_* settings."""
    return {k: v for k, v in os.environ.items() if not k.startswith("SCOUT_")}


def _kill(proc: Any) -> None:
    try:
        proc.kill()
    except ProcessLookupError:
        pass


def valid_link(text: str) -> Optional[str]:
    """The stripped stdout of `rclone link` if it is a single https URL, else None."""
    link = text.strip()
    return link if link and _LINK_RE.fullmatch(link) else None


async def _run_rclone(argv: List[str], timeout: float, spawn: Callable[..., Any], stage: str) -> Optional[str]:
    """Run one rclone command. Returns decoded stdout, or None on spawn failure, timeout or non-zero exit.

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
        return None
    finally:
        if proc is not None and proc.returncode is None:
            _kill(proc)  # also covers cancellation of this task


async def upload_to_drive(
    xlsx_path: str,
    *,
    remote: str = DEFAULT_REMOTE,
    rclone: str = DEFAULT_RCLONE,
    copy_timeout: float = COPY_TIMEOUT,
    link_timeout: float = LINK_TIMEOUT,
    link_retry_timeout: float = LINK_RETRY_TIMEOUT,
    link_retry_pause: float = LINK_RETRY_PAUSE,
    spawn: Optional[Callable[..., Any]] = None,
) -> Optional[str]:
    """Copy the workbook to Drive and return its share link, or None on any failure."""
    spawn = spawn or asyncio.create_subprocess_exec
    try:
        if not xlsx_path or not os.path.isfile(xlsx_path):
            logger.warning("drive upload skipped: workbook not found")
            return None
        name = os.path.basename(xlsx_path)
        remote_dir = remote if remote.endswith("/") else remote + "/"

        if await _run_rclone([rclone, "copy", xlsx_path, remote_dir], copy_timeout, spawn, "copy") is None:
            return None
        out = await _run_rclone([rclone, "link", remote_dir + name], link_timeout, spawn, "link")
        if out is None:  # one retry with a longer timeout (the copy is not repeated)
            await asyncio.sleep(link_retry_pause)
            out = await _run_rclone([rclone, "link", remote_dir + name], link_retry_timeout, spawn, "link retry")
        if out is None:
            return None
        link = valid_link(out)
        if link is None:
            logger.warning("rclone link returned something that is not a single https URL")
            return None
        logger.info("drive upload completed")  # deliberately does not include the link
        return link
    except Exception as e:  # never let an upload problem break the run report
        logger.warning("drive upload failed unexpectedly: %s", type(e).__name__)
        return None
