"""Builds the Discord text summary for a finished scout run (no Discord or network imports).

Inputs are the parsed --output JSON (RunResult.results), the RunResult itself, and, read after the
subprocess has exited, MAX(last_checked_at) from the shared scout.db.
"""

import os
import re
import sqlite3
from datetime import datetime, timezone, tzinfo
from typing import Any, List, Optional

from alt_names import is_plausible_alt_name
from matcher import to_id
from scout_runner import DEFAULT_DB, SCOUT_DIR, RunResult

DISCORD_LIMIT = 2000
MAX_ALTS_SHOWN = 5

_XLSX_TIME_RE = re.compile(r"_(\d{8})_(\d{6})\.xlsx$")
_MARKDOWN_CHARS = re.compile(r"([\\*_~`|>#\[\]()])")

CACHED_NOTE = (
    "ℹ Refreshed from cached data: stored forum threads are re-crawled only after a new post appears."
)
SKIPPED_FETCH_WARNING = (
    "⚠ Replay logs were not fetched (too many missing for the cap). "
    "The report may be incomplete: the game count is a lower bound."
)
CRAWL_CAPPED_WARNING = (
    "⚠ The forum reading stopped before every thread was read (time slice or safety limit), so some threads may be "
    "missing: the game count is a lower bound. Scout again to continue; pages already read are not fetched again."
)
MAX_FAILED_THREADS_SHOWN = 5


def failed_page_lines(failed: Any) -> List[str]:
    """One warning per thread that has pages Smogon would not serve after the retries: the thread and the page numbers."""
    lines = []
    rows = [f for f in (failed or []) if isinstance(f, dict) and f.get("pages")]
    for f in rows[:MAX_FAILED_THREADS_SHOWN]:
        pages = ", ".join(str(n) for n in f["pages"][:12]) + (" …" if len(f["pages"]) > 12 else "")
        name = escape_text(f.get("title") or f.get("thread_id") or "?", 60)
        lines.append(f"⚠ Could not fetch page(s) {pages} of thread {escape_text(f.get('thread_id') or '?', 12)} ({name}) "
                     "after retries; they are tried again next scout.")
    if len(rows) > MAX_FAILED_THREADS_SHOWN:
        lines.append(f"⚠ …and {len(rows) - MAX_FAILED_THREADS_SHOWN} more thread(s) with pages that could not be fetched.")
    return lines


def escape_text(text: Any, max_len: int = 60) -> str:
    """Make untrusted text (alt names etc.) safe for a Discord message: no mentions, no markdown, one line."""
    s = " ".join(str(text).split())
    if len(s) > max_len:
        s = s[: max_len - 1] + "…"
    s = s.replace("@", "@​")
    return _MARKDOWN_CHARS.sub(r"\\\1", s)


def parse_crawl_date(xlsx_path: Optional[str], local_tz: Optional[tzinfo] = None) -> Optional[datetime]:
    """Crawl time from `{player}_{fmt}_{YYYYMMDD_HHMMSS}.xlsx`, returned in UTC.

    excel_writer stamps the filename with the host's local time (datetime.now()), so it is converted;
    local_tz overrides the host timezone (used by tests).
    """
    if not xlsx_path:
        return None
    m = _XLSX_TIME_RE.search(os.path.basename(xlsx_path))
    if not m:
        return None
    try:
        naive = datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S")
    except ValueError:
        return None
    aware = naive.replace(tzinfo=local_tz) if local_tz is not None else naive.astimezone()
    return aware.astimezone(timezone.utc)


def read_threads_last_checked(db_path: str = os.path.join(SCOUT_DIR, DEFAULT_DB)) -> Optional[str]:
    """SELECT MAX(last_checked_at) FROM threads, read-only. Call AFTER the subprocess exits.

    Returns None if the DB or table is missing or unreadable. On the shared DB this is the latest check
    for any player, so it is labelled "this DB" in the summary.
    """
    if not os.path.isfile(db_path):
        return None
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
        try:
            row = conn.execute("SELECT MAX(last_checked_at) FROM threads").fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    return str(row[0]) if row and row[0] else None


def _fmt_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _fmt_last_checked(value: Optional[str]) -> str:
    if not value:
        return "unknown"
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return escape_text(value, 40)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)  # db.py stores UTC isoformat strings
    return _fmt_utc(parsed)


def _alt_names(results: dict) -> List[str]:
    """Alt names without the target itself (scouted_alts includes the primary name)."""
    target_id = to_id(results.get("target_player") or "")
    names: List[str] = []
    for item in results.get("scouted_alts") or []:
        if isinstance(item, dict):
            if item.get("source") == "primary":
                continue
            name = item.get("name") or item.get("alt")
        else:
            name = item
        if not name or to_id(str(name)) == target_id or str(name) in names:
            continue
        if not is_plausible_alt_name(str(name)):
            continue
        names.append(str(name))
    return names


def _bot_alt_lines(results: dict) -> List[str]:
    """Summary lines for bot-found alts (each with its own evidence note); empty when there are none."""
    rows = [r for r in (results.get("bot_alts") or []) if isinstance(r, dict) and r.get("name")]
    if not rows:
        return []
    parts = []
    for r in rows[:MAX_ALTS_SHOWN]:
        if r.get("source") == "declared":
            games = (r.get("evidence") or {}).get("games")
            how = f"self-declared, {games} games" if isinstance(games, int) else "self-declared"
        elif r.get("source") == "title":
            how = 'title "formerly"'
        else:
            n = (r.get("evidence") or {}).get("recurrence_count")
            how = f"forum pairing ×{n}" if isinstance(n, int) else "forum pairing recurrence"
        parts.append(f"{escape_text(r['name'], 30)} ({how})")
    more = f" (+{len(rows) - MAX_ALTS_SHOWN} more)" if len(rows) > MAX_ALTS_SHOWN else ""
    lines = [f"Auto-found alts: {', '.join(parts)}{more}"]
    cut = [escape_text(r["name"], 30) for r in rows if r.get("search_truncated")]
    if cut:
        lines.append(f"⚠ Alt search was cut short for: {', '.join(cut)}; their games may be incomplete.")
    pending = [escape_text(r["name"], 30) for r in rows if (r.get("evidence") or {}).get("search_pending")]
    if pending:
        lines.append(f"ℹ Showdown-only games of {', '.join(pending)} will be added on the next run.")
    return lines


def _fit(text: str, limit: int = DISCORD_LIMIT) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def build_summary(
    run: RunResult,
    threads_last_checked: Optional[str] = None,
    local_tz: Optional[tzinfo] = None,
) -> str:
    results = run.results
    if not isinstance(results, dict):
        raise ValueError("run has no parsed results; nothing to summarise")
    stats = results.get("stats") or {}

    player = escape_text(results.get("target_player") or "?")
    fmt = escape_text(results.get("format") or "?")
    since = escape_text(results.get("since") or "?")
    lines = [f"Scout results for **{player}** [{fmt}] since {since}"]

    record = f"{stats.get('wins', 0)}W / {stats.get('losses', 0)}L"
    if stats.get("ties"):
        record += f" / {stats['ties']}T"
    if stats.get("unknown"):
        record += f" / {stats['unknown']} unknown"
    lines.append(
        f"Games: {stats.get('total_games', 0)} ({record})  |  Unconfirmed: {stats.get('unconfirmed_count', 0)}"
    )
    if stats.get("missing_log"):
        lines.append(f"Replays with no log available: {stats['missing_log']}")

    alts = _alt_names(results)
    if alts:
        shown = ", ".join(escape_text(a, 30) for a in alts[:MAX_ALTS_SHOWN])
        more = f" (+{len(alts) - MAX_ALTS_SHOWN} more)" if len(alts) > MAX_ALTS_SHOWN else ""
        lines.append(f"Alts: {shown}{more}")
    else:
        lines.append("Alts: none found")
    lines.extend(_bot_alt_lines(results))

    crawled = parse_crawl_date(run.xlsx_path, local_tz)
    lines.append(
        f"Crawled: {_fmt_utc(crawled) if crawled else 'unknown'}  |  "
        f"Threads last checked (this DB): {_fmt_last_checked(threads_last_checked)}"
    )

    lines.extend(failed_page_lines(results.get("failed_pages")))

    truncated_threads = results.get("truncated_threads") or []
    if truncated_threads:
        lines.append(f"⚠ {len(truncated_threads)} thread(s) are longer than the safety limit of pages and were read "
                     "at their start and end only.")

    if "skipped_fetch" in run.problems:
        lines.append(SKIPPED_FETCH_WARNING)

    if "crawl_capped" in run.problems:
        lines.append(CRAWL_CAPPED_WARNING)

    skipped = [s for s in (results.get("skipped_subforums") or []) if isinstance(s, dict)]
    if skipped:
        names = ", ".join(escape_text(s.get("name") or s.get("id") or "?", 30) for s in skipped[:MAX_ALTS_SHOWN])
        more = f" (+{len(skipped) - MAX_ALTS_SHOWN} more)" if len(skipped) > MAX_ALTS_SHOWN else ""
        lines.append(f"ℹ Skipped {len(skipped)} subforum(s) that cannot hold {fmt}: {names}{more}")

    rft = results.get("replay_fetch_truncated")
    if rft:
        lines.append(
            f"⚠ Replay fetches were truncated to the cap: fetched {rft.get('cap')} of "
            f"{rft.get('missing')} missing logs, {rft.get('unfetched')} left unfetched. "
            "The game count is a lower bound; run /scout for this player again to fetch more."
        )

    if run.tier == "cached":
        lines.append(CACHED_NOTE)

    return _fit("\n".join(lines))


def summarize(run: RunResult, db_path: str = os.path.join(SCOUT_DIR, DEFAULT_DB),
              local_tz: Optional[tzinfo] = None) -> str:
    """Convenience: reads MAX(last_checked_at) now (so call it after the subprocess exited) and builds the text."""
    return build_summary(run, read_threads_last_checked(db_path), local_tz)
