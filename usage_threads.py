"""Permanent rule: threads whose title matches /usage stat/i (e.g. "OUPL X - Replays and Usage Stats") are never read.

They are skipped at thread selection (before any page fetch or cache read) and their posts are left out of every
database read, so nothing from them is classified, linked or counted. `--include-usage-threads` (scout-cli, scout.py)
is a debugging opt-in only; nothing is ever deleted from the database.
"""

import re

USAGE_RE = re.compile(r"usage stat", re.I)
# the same test in SQL: LIKE is case-insensitive for ASCII, like the regex above
USAGE_THREAD_IDS_SQL = "SELECT thread_id FROM threads WHERE title LIKE '%usage stat%'"


def is_usage_title(title) -> bool:
    return bool(USAGE_RE.search(str(title or "")))
