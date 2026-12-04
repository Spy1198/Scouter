"""Permanent rule: usage-stats threads are never read. A title is one when it contains "usage stat" or "replays and /
& / + usage" (e.g. "OUPL X - Replays and Usage Stats", "SSPL IV - Replays and Useage"), also in the "useage" spelling.

They are skipped at thread selection (before any page fetch or cache read) and their posts are left out of every
database read, so nothing from them is classified, linked or counted. `--include-usage-threads` (scout-cli, scout.py)
is a debugging opt-in only; nothing is ever deleted from the database.
"""

import re

# one list for both tests: LIKE is case-insensitive for ASCII, like the regex
USAGE_PHRASES = tuple(phrase for word in ("usage", "useage")
                      for phrase in (f"{word} stat", f"replays and {word}", f"replays & {word}", f"replays + {word}"))
USAGE_RE = re.compile("|".join(map(re.escape, USAGE_PHRASES)), re.I)
USAGE_THREAD_IDS_SQL = ("SELECT thread_id FROM threads WHERE "
                        + " OR ".join(f"title LIKE '%{p}%'" for p in USAGE_PHRASES))


def is_usage_title(title) -> bool:
    return bool(USAGE_RE.search(str(title or "")))
