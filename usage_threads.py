"""Permanent rule: usage-stats threads are never read. A title is one when it has a word starting with one of
USAGE_PHRASES: "usage"/"useage" or "stats"/"statistics", also in other languages (e.g. "OUPL X - Replays and Usage
Stats", "SSPL IV - Replays and Useage", "Smogon Tour 37 Standings & Usage", "FCPL VI - Replays & Statistiques
d'Usages"). Only the start of a word counts, so "Sausage" or "49 States" are ordinary titles.

They are skipped at thread selection (before any page fetch or cache read) and their posts are left out of every
database read, so nothing from them is classified, linked or counted. `--include-usage-threads` (scout-cli, scout.py)
is a debugging opt-in only; nothing is ever deleted from the database.
"""

import re

# word starts (ASCII case-insensitive); one list for both the regex and the SQL
USAGE_PHRASES = (
    "usage", "useage", "stats", "statistic",                          # English
    "statistiqu", "utilisation",                                      # French
    "estadist", "estad\u00edst", "estatist", "estat\u00edst",       # Spanish, Portuguese
    "replays y uso", "replays e uso",
    "statistik", "nutzung",                                           # German
    "statistich", "utilizzo",                                         # Italian
    "utilization", "utilizacion", "utiliza\u00e7\u00e3o",
)
# written without spaces between words, so they count anywhere in the title
USAGE_ANYWHERE = ("\u4f7f\u7528\u7387", "\u4f7f\u7528\u7edf\u8ba1", "\u4f7f\u7528\u7d71\u8a08")

# Cheap first test in SQL: the query runs very often, and one lower()+GLOB per phrase on every title made each read
# some 25x slower. Every entry of USAGE_PHRASES / USAGE_ANYWHERE contains one of these (a test checks it).
USAGE_STEMS = ("usa", "useage", "uso", "stat", "estad", "uti", "nutz", "\u4f7f\u7528")

# re.ASCII keeps case folding and "letter" the same as SQLite's lower() and [a-z]
USAGE_RE = re.compile("(?<![a-z])(?:" + "|".join(map(re.escape, USAGE_PHRASES)) + ")|"
                      + "|".join(map(re.escape, USAGE_ANYWHERE)), re.I | re.ASCII)
_USAGE_CONDITION_SQL = (
    "(" + " OR ".join(f"title LIKE '%{p}%'" for p in USAGE_STEMS) + ") AND ("
    + " OR ".join([f"lower(' ' || title) GLOB '*[^a-z]{p}*'" for p in USAGE_PHRASES]
                  + [f"title GLOB '*{p}*'" for p in USAGE_ANYWHERE]) + ")")
USAGE_THREAD_IDS_SQL = "SELECT thread_id FROM threads WHERE " + _USAGE_CONDITION_SQL
# The same rule asked about one thread (parameter: its id). It reads one threads row by primary key, where
# "NOT IN (USAGE_THREAD_IDS_SQL)" tests every title in the table (about 5 ms each time, thousands of times a run).
USAGE_THREAD_ROW_SQL = "SELECT 1 FROM threads WHERE thread_id = ? AND " + _USAGE_CONDITION_SQL


def is_usage_title(title) -> bool:
    return bool(USAGE_RE.search(str(title or "")))
