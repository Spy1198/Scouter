"""Backup of scout.db before a long job, with a free-disk guard (no Discord imports).

The source is opened read-only and copied with sqlite3's online backup API, so a running reader is fine.
Only the newest KEEP backups are kept. Refuses to run when less than MIN_FREE_BYTES are free.
"""

import glob
import logging
import os
import shutil
import sqlite3
import time
from typing import Optional

logger = logging.getLogger("scout.backup")

MIN_FREE_BYTES = 5 * 1024 ** 3  # 5 GB
KEEP = 3
PREFIX = "scout.db."


class BackupError(Exception):
    """Backup refused or failed; the message is safe to show to the user."""


def free_bytes(path: str) -> int:
    return shutil.disk_usage(path).free


def prune(backup_dir: str, keep: int = KEEP) -> None:
    files = sorted(glob.glob(os.path.join(backup_dir, PREFIX + "*")))  # timestamped names sort oldest-first
    for old in files[:-keep] if keep > 0 else files:
        try:
            os.remove(old)
        except OSError:
            logger.warning("could not remove old backup")


def backup_db(db_path: str, backup_dir: str, *, keep: int = KEEP, min_free: int = MIN_FREE_BYTES,
              now: Optional[float] = None) -> str:
    """Copy db_path into backup_dir/scout.db.<timestamp> and prune. Returns the new path."""
    if not os.path.isfile(db_path):
        raise BackupError("the database file was not found, so no backup was made")
    os.makedirs(backup_dir, exist_ok=True)
    free = free_bytes(backup_dir)
    if free < min_free:
        raise BackupError(f"only {free / 1024 ** 3:.1f} GB of disk space is free (need {min_free / 1024 ** 3:.0f} GB)")
    stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime(now if now is not None else time.time()))
    dest = os.path.join(backup_dir, PREFIX + stamp)
    tmp = dest + ".part"
    src = dst = None
    try:
        src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        dst = sqlite3.connect(tmp)
        src.backup(dst)
    except sqlite3.Error as e:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise BackupError(f"the database backup failed ({type(e).__name__})") from None
    finally:
        for c in (dst, src):
            if c is not None:
                c.close()
    os.replace(tmp, dest)
    prune(backup_dir, keep)
    return dest
