"""Permanent rule: usage-stats threads and replay-roundup threads are never read. A title is one when it has a word starting with one of
USAGE_PHRASES: "usage"/"useage" or "stats"/"statistics", also in other languages (e.g. "OUPL X - Replays and Usage
Stats", "SSPL IV - Replays and Useage", "Smogon Tour 37 Standings & Usage", "FCPL VI - Replays & Statistiques
d'Usages"). Only the start of a word counts, so "Sausage" or "49 States" are ordinary titles.

A replay roundup is a thread that only collects replays played elsewhere ("The World Cup of Pokemon 2026 - Replays",
"SCL VI - Replays", "... - Replay Thread", "Log & Replay Archive"); see is_roundup_title. Match threads that carry a
tag such as "[Replays Mandatory]" or "REPLAYS REQUIRED" are not roundups.

Both are skipped at thread selection (before any page fetch or cache read) and their posts are left out of every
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
# Replay roundups. Bracketed tags ("[Replays Mandatory]", "(POST YOUR REPLAYS)", also unclosed) never count.
_TAG_RE = re.compile(r"\[[^\]]*(?:\]|$)|\([^)]*(?:\)|$)")
_REPLAY_WORD_RE = re.compile(r"\breplay(s?)\b", re.I)
_DEMAND_WORDS = {"mandatory", "required", "require", "requires", "needed", "need", "your", "post", "save"}
_DEMAND_AFTER_RE = re.compile(r"mandatory|required|needed", re.I)
ROUNDUP_SQL_FUNCTION = "scouter_roundup"


def is_roundup_title(title) -> bool:
    core = _TAG_RE.sub(" ", str(title or ""))
    for m in _REPLAY_WORD_RE.finditer(core):
        plural, after = bool(m.group(1)), core[m.end():]
        before = re.findall(r"[a-z]+", core[:m.start()].lower())
        if (before and before[-1] in _DEMAND_WORDS) or _DEMAND_AFTER_RE.search(after):
            continue
        if re.match(r"\s*(?:thread|archive)\b", after, re.I):
            return True
        # "... Replays", "Replays and/&/+ ...", "Replays - Won by ..."
        if plural and (not re.search(r"[^\W_]", after)
                       or re.match(r"\s*(?:&|\+|/|,|and\b|[-\u2013\u2014|:]\s*won\b)", after, re.I)):
            return True
    return False


def register(conn) -> None:
    """Make the roundup rule callable from SQL; every connection that runs the SQL below needs it."""
    conn.create_function(ROUNDUP_SQL_FUNCTION, 1, lambda t: int(is_roundup_title(t)), deterministic=True)


_USAGE_CONDITION_SQL = (
    "((" + " OR ".join(f"title LIKE '%{p}%'" for p in USAGE_STEMS) + ") AND ("
    + " OR ".join([f"lower(' ' || title) GLOB '*[^a-z]{p}*'" for p in USAGE_PHRASES]
                  + [f"title GLOB '*{p}*'" for p in USAGE_ANYWHERE])
    + ") OR (title LIKE '%replay%' AND " + ROUNDUP_SQL_FUNCTION + "(title)))")
USAGE_THREAD_IDS_SQL = "SELECT thread_id FROM threads WHERE " + _USAGE_CONDITION_SQL
# The same rule asked about one thread (parameter: its id). It reads one threads row by primary key, where
# "NOT IN (USAGE_THREAD_IDS_SQL)" tests every title in the table (about 5 ms each time, thousands of times a run).
USAGE_THREAD_ROW_SQL = "SELECT 1 FROM threads WHERE thread_id = ? AND " + _USAGE_CONDITION_SQL


def is_usage_title(title) -> bool:
    return bool(USAGE_RE.search(str(title or "")))


def is_skipped_title(title) -> bool:
    """The one rule: a thread with this title is never read."""
    return is_usage_title(title) or is_roundup_title(title)
