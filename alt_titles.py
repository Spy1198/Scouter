"""Reads "formerly X" user titles from cached Smogon thread HTML (no network, no schema change).

A user title is free text, so names parsed here are only *candidates*; they are never applied
without corroboration (see alt_verify.py / discover_alts.py).
"""

import html as _html
import re
import sqlite3
from typing import Dict, Iterable, List, Optional

from matcher import to_id, strip_clan_tag
from usage_threads import USAGE_THREAD_IDS_SQL, register as register_skip_rule

MAX_TITLE_NAMES = 3

_BLOCK_RE = re.compile(
    r'<div class="message-userDetails">(.*?)(?=<div class="message-userDetails">|</section>|$)', re.S
)
_NAME_RE = re.compile(r'class="username[^"]*"[^>]*>(.*?)</a>', re.S)
_TITLE_RE = re.compile(r'class="userTitle message-userTitle"[^>]*>(.*?)</', re.S)
_TAG_RE = re.compile(r"<.*?>", re.S)
_FORMERLY_RE = re.compile(r"^\s*formerly\s+(.+)$", re.I | re.S)
_NOW_RE = re.compile(r"\s*,?\s+now\b.*$", re.I | re.S)
_SPLIT_RE = re.compile(r"\s*(?:,|/|&|\band\b)\s*", re.I)


def parse_former_names(title: str) -> List[str]:
    """'formerly Floppy, now Rock hard' -> ['Floppy']; non-'formerly' titles -> []."""
    if not title:
        return []
    m = _FORMERLY_RE.match(title.strip())
    if not m:
        return []
    body = _NOW_RE.sub("", m.group(1)).strip()
    names: List[str] = []
    for part in _SPLIT_RE.split(body):
        part = part.strip()
        if part and part.lower() not in {n.lower() for n in names}:
            names.append(part)
        if len(names) >= MAX_TITLE_NAMES:
            break
    return names


def extract_titles_from_html(html: str, target: str) -> List[str]:
    """User titles shown next to posts authored by `target` in one cached page (may repeat)."""
    target_id = to_id(strip_clan_tag(target or ""))
    if not html or not target_id:
        return []
    titles: List[str] = []
    for m in _BLOCK_RE.finditer(html):
        block = m.group(1)
        nm = _NAME_RE.search(block)
        if not nm:
            continue
        author = _html.unescape(_TAG_RE.sub("", nm.group(1))).strip()
        if to_id(strip_clan_tag(author)) != target_id:
            continue
        t = _TITLE_RE.search(block)
        if t:
            title = _html.unescape(_TAG_RE.sub("", t.group(1))).strip()
            if title:
                titles.append(title)
    return titles


def former_name_candidates(html_pages: Iterable[str], target: str) -> Dict[str, int]:
    """{candidate name: number of target-authored blocks carrying it} across pages."""
    counts: Dict[str, int] = {}
    for html in html_pages:
        for title in extract_titles_from_html(html, target):
            for name in parse_former_names(title):
                counts[name] = counts.get(name, 0) + 1
    return counts


_URL_THREAD_ID = re.compile(r"\.(\d+)(?=/)")   # ".../some-thread.3712345/page-2"


def load_target_pages(db_path: str, target: str) -> List[str]:
    """Cached HTML of the threads the target posted in (read-only connection)."""
    target_id = to_id(strip_clan_tag(target or ""))
    if not target_id:
        return []
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    register_skip_rule(conn)
    try:
        try:
            rows = conn.execute("SELECT DISTINCT thread_id, author FROM posts WHERE thread_id NOT IN ("
                                + USAGE_THREAD_IDS_SQL + ")").fetchall()
        except sqlite3.OperationalError:  # no threads table: no titles known, nothing to leave out
            rows = conn.execute("SELECT DISTINCT thread_id, author FROM posts").fetchall()
        thread_ids = {str(r[0]) for r in rows if r[0] is not None and to_id(strip_clan_tag(r[1] or "")) == target_id}
        # One pass over the addresses (they come from the index), then only the matching pages are read. A LIKE per
        # thread would read the whole multi-GB table once for every thread.
        urls: Dict[str, List[str]] = {tid: [] for tid in thread_ids}
        for (url,) in conn.execute("SELECT url FROM cached_pages ORDER BY url"):
            for tid in thread_ids.intersection(_URL_THREAD_ID.findall(url)):
                urls[tid].append(url)
        pages: List[str] = []
        for tid in sorted(thread_ids):
            for url in urls[tid]:
                row = conn.execute("SELECT content FROM cached_pages WHERE url = ?", (url,)).fetchone()
                if row[0] is not None:
                    pages.append(row[0])
        return pages
    finally:
        conn.close()


_candidates: Dict[tuple, Dict[str, int]] = {}


def _stamp(db_path: str) -> Optional[tuple]:
    """Changes whenever a page or post was added or fetched again (both give a new rowid)."""
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            return tuple(conn.execute("SELECT (SELECT max(rowid) FROM cached_pages), (SELECT count(*) FROM posts), "
                                      "(SELECT max(rowid) FROM posts)").fetchone())
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def title_candidates_for_target(db_path: str, target: str) -> Dict[str, int]:
    """A scout asks this several times for the same name; unchanged data is read once."""
    stamp = _stamp(db_path)
    key = (db_path, target, stamp)
    if stamp is None or key not in _candidates:
        _candidates[key] = former_name_candidates(load_target_pages(db_path, target), target)
    return dict(_candidates[key])
