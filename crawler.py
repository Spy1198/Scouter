"""Smogon Forum Crawler for ScoutCore (Stage 3).

Follows Crawler Approval rules:
- User-Agent: ScoutCore/1.0 (Smogon user: SorRel)
- Solve the proof-of-work gate once per session and reuse the gate cookie (name read from the page; forum_gate, formerly xf_smogon_gate)
- 1-2 s polite delay between requests
- Synchronous, one request at a time
- Retry with exponential backoff
- Stop on repeated 403/429
- Cache every page in SQLite
- Re-check threads only if latest-post date changed
- Fetch and respect robots.txt first
"""

from usage_threads import is_skipped_title
import os
import sys
import time
import json
import logging
import hashlib
import functools
import re
import urllib.parse
import urllib.robotparser
from datetime import datetime, timezone
import requests

from subforum_filter import TIER_FORUM_IDS
from bs4 import BeautifulSoup

from config import (
    USER_AGENT,
    SMOGON_BASE_URL,
    ROBOTS_TXT_URL,
    DEFAULT_DELAY,
    MAX_RETRIES,
    MAX_CONSECUTIVE_RATE_LIMITS,
    MAX_CONSECUTIVE_POW_FAILURES,
    DEFAULT_DB_PATH,
    DEFAULT_TOURNAMENT_SUBFORUMS,
    SUBFORUMS_CONFIG_FILE,
)
from db import ScoutingDB
from smogon_rate import AdaptiveRateLimiter, adaptive_enabled
from discovery import (
    discover_subforums,
    DISCOVERY_CRITERIA,
    NEEDS_TITLE_FILTER_RULES,
)

logger = logging.getLogger("scout.crawler")

ADAPTIVE_LATENCY_ALLOWANCE = 0.75  # typical response latency (s) added to the delay to get today's start-to-start gap

# Regex for detecting round/week labels
ROUND_REGEX = re.compile(
    r'(?i)\b(Round\s+of\s+\d+|Round\s+\d+(?:-[A-Za-z0-9]+)?(?:\s*\([^)]*losers[^)]*\))?|(?:Week|Woche)\s+\d+|'
    r'Semi(?:-|\s+)?finals?|Quarter(?:-|\s+)?finals?|Finals?|Tiebreak(?:er)?|'
    r'Top\s+(?:Cut|\d+)|Playoffs?|Sign-?ups?|Bracket)(?:\b|(?<=\)))'
)

# Regex for validating canonical Showdown / Smogtours replay IDs
REPLAY_ID_REGEX = re.compile(
    r'^(?:smogtours-)?([a-zA-Z0-9]+(?:-[a-zA-Z0-9]+)*)-(\d+)(?:-([a-zA-Z0-9]+))?$',
    re.IGNORECASE,
)

# Regex for extracting Showdown / Smogtours replay URLs
REPLAY_URL_REGEX = re.compile(
    r'https?://(?:replay\.pokemonshowdown\.com/[a-zA-Z0-9_-]+|smogtours\.psim\.us/[a-zA-Z0-9_-]+)'
)


class RateLimitError(Exception):
    """Raised when repeated 403 or 429 rate limit errors are encountered."""
    pass


class PowGateError(Exception):
    """Raised when the proof-of-work gate cannot be cleared repeatedly."""
    pass


def solve_smogon_pow(challenge: str, prefix_zeros: int = 4) -> int:
    """
    Solves Smogon SHA-256 proof-of-work challenge.
    Finds the integer n >= 0 such that sha256(challenge + str(n)) has prefix_zeros leading hex zeros.
    """
    prefix = "0" * prefix_zeros
    n = 0
    while True:
        data = f"{challenge}{n}".encode("utf-8")
        if hashlib.sha256(data).hexdigest().startswith(prefix):
            return n
        n += 1


def is_pow_challenge(html: str) -> bool:
    """Detects whether an HTML response is the Smogon JS proof-of-work challenge page."""
    if not html:
        return False
    has_marker = (
        "Checking your browser..." in html or "forum_gate" in html or "xf_smogon_gate" in html
    )
    return has_marker and "crypto.subtle" in html


def extract_pow_challenge(html: str) -> str | None:
    """Extracts challenge string c from Smogon PoW challenge page."""
    match = re.search(r'const\s+c\s*=\s*["\']([a-f0-9]+)["\']', html)
    return match.group(1) if match else None


def extract_pow_prefix_zeros(html: str, default: int = 4) -> int:
    """Reads the required number of leading hex zeros from '"0".repeat(N)'; falls back to default."""
    match = re.search(r'["\']0["\']\s*\.repeat\(\s*(\d+)\s*\)', html or "")
    return int(match.group(1)) if match else default


POW_COOKIE_DEFAULT = "forum_gate"


def extract_pow_cookie_name(html: str, default: str = POW_COOKIE_DEFAULT) -> str:
    """Reads the gate cookie name from the page JS: document.cookie = "NAME=" + ...

    Handles the current name (forum_gate) and the old one (xf_smogon_gate) because it takes whatever the
    page sets; falls back to default when the pattern is absent.
    """
    match = re.search(r'document\.cookie\s*=\s*["\']([A-Za-z0-9_.\-]+)=', html or "")
    return match.group(1) if match else default


def extract_round_label(text: str) -> str | None:
    """Extracts and normalizes round or week label from text or thread title."""
    if not text:
        return None
    match = ROUND_REGEX.search(text)
    if not match:
        return None

    raw_label = match.group(1).strip()

    # Normalization rules for standard tournament formats
    m = re.match(r'(?i)round\s+(\d+)\s*\([^)]*losers[^)]*\)', raw_label)
    if m:
        return f"Round {m.group(1)} (Losers Only)"
    m = re.match(r'(?i)round\s+(\d+)-([a-z0-9]+)', raw_label)
    if m:
        return f"Round {m.group(1)}-{m.group(2).upper()}"
    m = re.match(r'(?i)round\s+(\d+)', raw_label)
    if m:
        return f"Round {m.group(1)}"
    m = re.match(r'(?i)round\s+of\s+(\d+)', raw_label)
    if m:
        return f"Round of {m.group(1)}"
    m = re.match(r'(?i)week\s+(\d+)', raw_label)
    if m:
        return f"Week {m.group(1)}"
    m = re.match(r'(?i)woche\s+(\d+)', raw_label)
    if m:
        return f"Woche {m.group(1)}"
    if re.match(r'(?i)quarter[- ]?finals?', raw_label):
        return "Quarterfinals"
    if re.match(r'(?i)semi[- ]?finals?', raw_label):
        return "Semifinals"
    if re.match(r'(?i)finals?', raw_label):
        return "Finals"
    if re.match(r'(?i)tiebreak(?:er)?', raw_label):
        return "Tiebreaker"
    if re.match(r'(?i)playoffs?', raw_label):
        return "Playoffs"
    if re.match(r'(?i)sign-?ups?', raw_label):
        return "Signups"
    m = re.match(r'(?i)top\s+(\d+)', raw_label)
    if m:
        return f"Top {m.group(1)}"
    if re.match(r'(?i)top\s+cut', raw_label):
        return "Top Cut"

    return " ".join(word.capitalize() for word in raw_label.split())


def extract_replay_links(text_or_soup) -> list[str]:
    """
    Extracts all Showdown and Smogtours replay URLs from an HTML element or string.
    Deduplicates links while preserving order. Only real replay IDs are counted.
    """
    links = []
    seen = set()

    def _is_valid_replay_path(clean_url: str) -> bool:
        path_part = clean_url.split("?")[0].split("#")[0].rstrip("/").split("/")[-1]
        if path_part.endswith(".json"):
            path_part = path_part[:-5]
        elif path_part.endswith(".log"):
            path_part = path_part[:-4]
        return bool(REPLAY_ID_REGEX.match(path_part))

    # If it's a BeautifulSoup Tag or NavigableString
    if hasattr(text_or_soup, "find_all"):
        for a in text_or_soup.find_all("a", href=True):
            href = a["href"].strip()
            if "replay.pokemonshowdown.com" in href or "smogtours.psim.us" in href:
                # Remove anchor fragments or trailing punctuation
                clean_href = href.split("#")[0].split("?")[0].rstrip(".,;!?)")
                if clean_href and _is_valid_replay_path(clean_href) and clean_href not in seen:
                    seen.add(clean_href)
                    links.append(clean_href)
        text = text_or_soup.get_text()
    else:
        text = str(text_or_soup or "")

    # Also search for raw text URLs
    for match in REPLAY_URL_REGEX.finditer(text):
        url = match.group(0).rstrip(".,;!?)")
        if _is_valid_replay_path(url) and url not in seen:
            seen.add(url)
            links.append(url)

    return links


def parse_since_timestamp(since_val: str | int | None) -> int:
    """Parses a timestamp, YYYY-MM-DD string, or ISO string into a UTC unix timestamp."""
    if not since_val:
        return 0
    if isinstance(since_val, int):
        return since_val
    if isinstance(since_val, str):
        if since_val.isdigit():
            return int(since_val)
        try:
            dt = datetime.fromisoformat(since_val)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return int(dt.timestamp())
        except Exception:
            pass
        for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y-%m-%d %H:%M:%S"):
            try:
                dt = datetime.strptime(since_val, fmt).replace(tzinfo=timezone.utc)
                return int(dt.timestamp())
            except ValueError:
                continue
    logger.warning(f"Could not parse since date: {since_val}, defaulting to 0")
    return 0


@functools.lru_cache(maxsize=2)
def _listing_soup(html: str) -> BeautifulSoup:
    """One parse per listing page: threads, reply counts and the next-page link all read it. Callers must not modify it."""
    return BeautifulSoup(html, "html.parser")


def extract_threads_from_subforum(html: str, base_url: str = SMOGON_BASE_URL) -> list[dict]:
    """
    Parses a XenForo subforum listing HTML page.
    Returns list of dicts with keys: thread_id, title, url, last_post_date, round_label.
    """
    soup = _listing_soup(html)
    thread_items = soup.select(".structItem--thread")
    threads = []

    for item in thread_items:
        # Extract title and link
        title_tag = (
            item.select_one(".structItem-title a[data-xf-init='preview-tooltip']")
            or item.select_one(".structItem-title a:last-child")
        )
        if not title_tag:
            continue

        raw_title = title_tag.get_text(strip=True)
        href = title_tag.get("href", "")
        if not href or "threads/" not in href:
            continue

        full_url = urllib.parse.urljoin(base_url, href)

        # Extract thread ID
        thread_id = None
        # Check classes like 'js-threadListItem-3780035'
        for cls in item.get("class", []):
            if cls.startswith("js-threadListItem-"):
                thread_id = cls.replace("js-threadListItem-", "")
                break
        if not thread_id:
            # Fallback to URL matching /threads/<slug>.<id>/ or /threads/<id>/
            id_match = re.search(r'\.(\d+)/?$', href) or re.search(r'/threads/(?:[^/]+\.)?(\d+)/?$', href)
            if id_match:
                thread_id = id_match.group(1)

        if not thread_id:
            continue

        # Extract last post date
        last_post_date = 0
        latest_cell = item.select_one(".structItem-cell--latest")
        latest_time_tag = (
            item.select_one("time.structItem-latestDate")
            or (latest_cell.select_one("time") if latest_cell else None)
        )
        if latest_time_tag:
            # Prefer data-timestamp if present
            data_ts = latest_time_tag.get("data-timestamp")
            if data_ts and str(data_ts).isdigit():
                last_post_date = int(data_ts)
            else:
                dt_str = latest_time_tag.get("datetime")
                if dt_str:
                    last_post_date = parse_since_timestamp(dt_str)

        round_label = extract_round_label(raw_title)
        prefix_tag = item.select_one(".structItem-title .label")      # the thread's prefix, e.g. "Tournament"

        threads.append({
            "thread_id": str(thread_id),
            "title": raw_title,
            "url": full_url,
            "last_post_date": last_post_date,
            "round_label": round_label,
            "prefix": prefix_tag.get_text(strip=True) if prefix_tag else "",
        })

    return threads


POSTS_PER_PAGE = 25  # XenForo thread page size assumed for the crawl-plan estimate


def _parse_count(text: str) -> int | None:
    """'13' -> 13, '1.2K' -> 1200, '3M' -> 3000000; anything else None."""
    m = re.fullmatch(r"\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*([KkMm]?)\s*", text or "")
    if not m:
        return None
    value = float(m.group(1).replace(",", ""))
    value *= {"": 1, "k": 1_000, "m": 1_000_000}[m.group(2).lower()]
    return int(value)


def extract_reply_counts(html: str) -> dict[str, int]:
    """thread_id -> reply count from a listing page (threads without a readable count are left out).

    Kept apart from extract_threads_from_subforum so that function's return value stays unchanged.
    """
    counts: dict[str, int] = {}
    for item in _listing_soup(html).select(".structItem--thread"):
        thread_id = next((c.replace("js-threadListItem-", "") for c in item.get("class", [])
                          if c.startswith("js-threadListItem-")), None)
        if not thread_id:
            continue
        for dl in item.select(".structItem-cell--meta dl.pairs"):
            dt, dd = dl.find("dt"), dl.find("dd")
            if dt and dd and dt.get_text(strip=True).lower() == "replies":
                n = _parse_count(dd.get_text(strip=True))
                if n is not None:
                    counts[thread_id] = n
                break
    return counts


def extract_text_raw(body_el) -> str:
    """Extracts raw post text while preserving line breaks (br and block tags)."""
    if not body_el:
        return ""
    if isinstance(body_el, str):
        soup = BeautifulSoup(body_el, "html.parser")
        body_el = soup
    clone = BeautifulSoup(str(body_el), "html.parser")
    for br in clone.find_all("br"):
        br.replace_with("\n")
    for block in clone.find_all(["p", "div", "li", "tr"]):
        block.insert_after("\n")
    text = clone.get_text()
    return text.replace(" ", " ").replace(" ", " ")


def extract_posts_from_thread(html: str, thread_id: str, thread_title: str = "") -> list[dict]:
    """
    Parses a XenForo thread HTML page for posts.
    Returns list of dicts with keys: post_id, thread_id, author, date, content, replay_links, round_label, post_url, text_raw.
    """
    soup = BeautifulSoup(html, "html.parser")
    post_elements = soup.select("article.message--post, article.message")
    posts = []
    thread_round_label = extract_round_label(thread_title)

    for el in post_elements:
        post_id = el.get("data-content") or el.get("id") or ""
        # Normalize e.g. "post-10933356"
        if not post_id and el.get("id"):
            post_id = el.get("id")

        author = el.get("data-author") or ""
        if not author:
            author_el = el.select_one(".message-name, .username")
            if author_el:
                author = author_el.get_text(strip=True)

        # Attribution time
        attr_time = (
            el.select_one(".message-attribution time")
            or el.select_one(".message-attribution-main time")
            or el.select_one("time")
        )
        date_str = ""
        if attr_time:
            date_str = attr_time.get("datetime") or attr_time.get("data-timestamp") or attr_time.get_text(strip=True)

        body_el = el.select_one(".message-body")
        content_text = body_el.get_text(separator=" ", strip=True) if body_el else ""
        text_raw = extract_text_raw(body_el) if body_el else ""
        replay_links = extract_replay_links(body_el or content_text)

        # Round label: post-specific if mentioned, otherwise inherits thread round label
        post_round = extract_round_label(content_text) or thread_round_label

        # Post direct URL
        post_url = ""
        post_link_el = el.select_one(".message-attribution a[href*='post-'], .message-attribution a")
        if post_link_el and post_link_el.get("href"):
            href = post_link_el.get("href")
            post_url = urllib.parse.urljoin(SMOGON_BASE_URL, href)
        elif post_id:
            post_num = re.sub(r"[^\d]", "", post_id)
            if post_num:
                post_url = f"{SMOGON_BASE_URL}/forums/posts/{post_num}/"

        posts.append({
            "post_id": post_id,
            "thread_id": thread_id,
            "author": author,
            "date": str(date_str),
            "content": content_text,
            "replay_links": replay_links,
            "round_label": post_round,
            "post_url": post_url,
            "text_raw": text_raw,
        })

    return posts


def extract_thread_pagination(html: str, base_url: str = SMOGON_BASE_URL) -> list[str]:
    """Finds additional page URLs for a thread from XenForo pagination."""
    soup = BeautifulSoup(html, "html.parser")
    page_urls = []
    seen = set()

    for a in soup.select(".pageNav-page a"):
        href = a.get("href")
        if href:
            full_url = urllib.parse.urljoin(base_url, href)
            if full_url not in seen:
                seen.add(full_url)
                page_urls.append(full_url)

    return page_urls


DEEP_THREAD_PAGES = 15  # page cap for threads matching --thread-include (and for an explicit --max-thread-pages N: N)
DEEP_TAIL_PAGES = 5     # of those, the last pages are always fetched when a thread is longer than the cap
# page cap for a thread whose host pairs the scouted player: their games can be on any page (16 in a World Cup round)
PAIRED_THREAD_PAGES = 30
# Every thread is read to its last page. A thread longer than this is read head + tail only and the crawl logs an
# ERROR (the longest real thread seen has under 900 pages). A run stops at SAFETY_REQUESTS forum requests, also loudly.
SAFETY_THREAD_PAGES = 2000
SAFETY_REQUESTS = 100_000
# The first listing page of a subforum is asked for again at the start of a crawl (new threads); not when it was fetched
# less than this long ago, so consecutive runs of one scout, or a scout right after a warm-up, do not repeat it.
LISTING_FRESH_SECONDS = 900
# Threads that cannot hold game data (metagame discussion, Q&A, ...): see discussion_threads.py
from discussion_threads import is_discussion_title  # noqa: E402,F401


def is_tournament_prefix(prefix) -> bool:
    return str(prefix or "").strip().casefold() == "tournament"


def thread_total_pages(html: str) -> int:
    """Highest page number shown in the thread's XenForo page navigation (1 when there is none)."""
    if not html or "pageNav" not in html:
        return 1
    soup = BeautifulSoup(html, "html.parser")
    best = 1
    for a in soup.select(".pageNav-page a, .pageNav-main a"):
        txt = a.get_text(strip=True)
        nums = [int(txt)] if txt.isdigit() else []
        m = re.search(r"/page-(\d+)", a.get("href") or "")
        if m:
            nums.append(int(m.group(1)))
        best = max([best] + nums)
    return best


def plan_deep_pages(total: int, cap: int) -> list[int]:
    """Pages to read: all of them up to `cap`, else the first cap-DEEP_TAIL_PAGES plus the last DEEP_TAIL_PAGES."""
    total = max(1, total)
    if total <= cap:
        return list(range(1, total + 1))
    tail = min(DEEP_TAIL_PAGES, max(cap - 1, 0))
    head = max(cap - tail, 1)
    return list(range(1, head + 1)) + list(range(total - tail + 1, total + 1))


def extract_subforum_pagination_next(
    html: str,
    current_url: str = "",
    base_url: str = SMOGON_BASE_URL,
) -> str | None:
    """Finds the next listing page URL from XenForo subforum pagination HTML."""
    if not html:
        return None
    soup = _listing_soup(html)

    # 1. Look for explicit next jump button
    next_link = soup.select_one("a.pageNav-jump--next, a[rel='next']")
    if next_link and next_link.get("href"):
        return urllib.parse.urljoin(base_url, next_link.get("href"))

    # 2. Look for page immediately after current page in pageNav
    current_item = soup.select_one(".pageNav-page--current")
    if current_item:
        if current_item.name == "li":
            next_li = current_item.find_next_sibling(
                lambda el: el.name == "li" and "pageNav-page" in el.get("class", [])
            )
            if next_li:
                a = next_li.find("a", href=True)
                if a and a.get("href"):
                    return urllib.parse.urljoin(base_url, a.get("href"))
        elif current_item.name == "a":
            next_a = current_item.find_next_sibling("a", href=True)
            if next_a and next_a.get("href"):
                return urllib.parse.urljoin(base_url, next_a.get("href"))

    # 3. Fallback: find numeric link matching current + 1
    current_page_num = 1
    m = re.search(r"page-(\d+)", current_url)
    if m:
        current_page_num = int(m.group(1))
    elif current_item:
        txt = current_item.get_text(strip=True)
        if txt.isdigit():
            current_page_num = int(txt)

    target_page_num = current_page_num + 1
    for a in soup.select(".pageNav a, .pageNav-pages a, .pageNav-main a"):
        txt = a.get_text(strip=True)
        href = a.get("href")
        if txt == str(target_page_num) and href:
            return urllib.parse.urljoin(base_url, href)
        if href:
            path = urllib.parse.urlparse(href).path.rstrip("/")
            if path.endswith(f"/page-{target_page_num}"):
                return urllib.parse.urljoin(base_url, href)

    return None


FORMAT_TITLE_PATTERNS: dict[str, list[str]] = {
    "gen1ou": [
        "RBY",
    ],
    "gen2ou": [
        "GSC",
    ],
    "gen3ou": [
        "ADV",
    ],
    "gen4ou": [
        "DPP",
    ],
    "gen5ou": [
        "BW",
    ],
    "gen6ou": [
        "ORAS",
        "XY",
    ],
    "gen7ou": [
        "SM OU",
    ],
    "gen8ou": [
        "SS OU",
        "SS OU Summer Seasonal",
        "Sword/Shield OU",
    ],
    "gen9ou": [
        "SV OU",
    ],
}


def matches_format_filter(title: str, target_format: str | None) -> bool:
    """
    Checks if a thread title matches the target format patterns.
    If target_format is None or not in FORMAT_TITLE_PATTERNS, returns True (no filter).
    Matching is case-insensitive.
    """
    if not target_format:
        return True
    patterns = FORMAT_TITLE_PATTERNS.get(target_format.lower().strip())
    if not patterns:
        logger.warning(f"no title patterns for {target_format}, crawling all threads")
        return True
    title_lower = (title or "").lower()
    return any(p.lower() in title_lower for p in patterns)


def passes_format_filter(title: str | None, target_format: str | None, include_patterns) -> bool:
    """The crawl's title filter. A thread the user named with --thread-include always passes: tour titles such as
    "OUPL X - Week 7" or "SS World Cup I - Pools" carry no format words (replays are still filtered by format)."""
    if title and any(p.search(title) for p in include_patterns or ()):
        return True
    return matches_format_filter(title, target_format)


def matches_title_contains(title: str | None, terms: list[str] | None) -> bool:
    """
    Checks if a thread title contains any of the given terms.
    If terms is empty or None, returns True (no filter).
    Matching is case-insensitive.
    """
    if not terms:
        return True
    title_lower = (title or "").lower()
    return any(term.lower() in title_lower for term in terms)


def matches_title_exclude(title: str | None, terms: list[str] | None) -> bool:
    """
    Checks if a thread title contains any of the given excluded terms.
    If terms is empty or None, returns False (no exclusion).
    Matching is case-insensitive.
    """
    if not terms:
        return False
    title_lower = (title or "").lower()
    return any(term.lower() in title_lower for term in terms)


class SmogonRobotsChecker:
    """Manages fetching and checking robots.txt rules for smogon.com."""

    def __init__(self, user_agent: str = USER_AGENT, robots_url: str = ROBOTS_TXT_URL):
        self.user_agent = user_agent
        self.robots_url = robots_url
        self.rp = urllib.robotparser.RobotFileParser()
        self.rp.parse([])  # Default allow-all until robots.txt is parsed
        self.loaded = False

    def parse(self, text: str):
        self.rp.parse(text.splitlines())
        self.loaded = True

    def can_fetch(self, url: str) -> bool:
        if not self.loaded:
            return True
        return self.rp.can_fetch(self.user_agent, url)


def _retry_after_seconds(response) -> float | None:
    """Numeric Retry-After header value in seconds, or None."""
    try:
        return float(response.headers.get("Retry-After"))
    except (TypeError, ValueError, AttributeError):
        return None


def usage_skipped(db, title, thread_id: str = "") -> bool:
    """True for a usage-stats or replay-roundup thread (by title, or by the title the database has for its id)."""
    if getattr(db, "include_usage_threads", False):
        return False
    if is_skipped_title(title):
        return True
    return bool(thread_id) and str(thread_id) in db.usage_thread_ids()


class SmogonCrawler:
    """
    Polite, low-volume crawler for Smogon tournament subforums.
    Adheres strictly to Crawler Approval guidelines.
    """

    def __init__(
        self,
        db: ScoutingDB | None = None,
        db_path: str = DEFAULT_DB_PATH,
        user_agent: str = USER_AGENT,
        base_url: str = SMOGON_BASE_URL,
        delay: float = DEFAULT_DELAY,
        max_requests: int | None = None,
        dry_run: bool = False,
        consecutive_limit_stop: int = MAX_CONSECUTIVE_RATE_LIMITS,
        pow_failure_stop: int = MAX_CONSECUTIVE_POW_FAILURES,
        session: requests.Session | None = None,
        target_format: str | None = None,
        no_format_filter: bool = False,
        title_contains: list[str] | None = None,
        title_exclude: list[str] | None = None,
        refresh_listings: bool = False,
        cap_dry_run: bool = False,
        max_thread_pages: int = 5,
        crawl_seconds: float | None = None,
    ):
        self.db = db or ScoutingDB(db_path)
        self.user_agent = user_agent
        self.base_url = base_url
        self.delay = max(1.0, float(delay))
        self.max_requests = max_requests
        self.dry_run = dry_run
        self.consecutive_limit_stop = consecutive_limit_stop
        self.pow_failure_stop = pow_failure_stop
        self.consecutive_pow_failures = 0
        self.target_format = target_format
        self.no_format_filter = no_format_filter
        self.title_contains = title_contains
        self.title_exclude = title_exclude
        self.refresh_listings = refresh_listings
        self.cap_dry_run = cap_dry_run
        self.max_thread_pages = max_thread_pages
        self._in_crawl = False
        self.deep_patterns: list = []  # --thread-include regexes: matching threads get the deep page cap
        self.deep_page_cap = DEEP_THREAD_PAGES
        self.player_ids: set = set()         # ids of the scouted player; empty: no thread is read deeper for them
        self.paired_thread_ids: set = set()  # threads whose stored posts already show the player paired
        self._last_thread_incomplete = False
        self._last_thread_truncated = False
        self._last_thread_truncated_info = None
        self._last_thread_interrupted = False
        self._last_thread_failed_pages: list[int] = []
        self.crawl_seconds = crawl_seconds           # wall-clock slice of this run (None: no slice)
        self._deadline: float | None = None
        self._stopped_by_budget = ""
        self._budget_logged = False
        self._threads_seen = 0                       # in-scope threads met so far / of those already read
        self._threads_read = 0

        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": self.user_agent})

        self.request_count = 0
        self.dry_run_request_count = 0
        self.last_request_time = 0.0
        self.consecutive_rate_limits = 0
        self.pow_solved = False
        self.robots_checker = SmogonRobotsChecker(user_agent=self.user_agent)

        # Opt-in adaptive rate limiter (SCOUT_ADAPTIVE_RATE=1). Off by default: the old delay logic is used.
        self.limiter = None
        if adaptive_enabled():
            self.limiter = AdaptiveRateLimiter.from_env(
                start_rps=1.0 / (self.delay + ADAPTIVE_LATENCY_ALLOWANCE),
                db_path=getattr(self.db, "db_path", db_path),
            )
            logger.info(
                f"Adaptive rate limiter ON: start {self.limiter.rate:.2f} req/s, cap {self.limiter.cap_rps:.2f} req/s"
            )

    def load_robots_txt(self, force_network: bool = False) -> bool:
        """Fetches and parses robots.txt respecting cache."""
        if self.robots_checker.loaded and not force_network:
            return True
        logger.info(f"Checking robots.txt: {ROBOTS_TXT_URL}")
        content, _ = self.fetch_url(ROBOTS_TXT_URL, check_robots=False, force_network=force_network)
        if content:
            self.robots_checker.parse(content)
            logger.info("Successfully loaded and parsed robots.txt")
            return True
        return False

    def _budget_reason(self) -> str:
        """Why the crawl must stop now ("" while it may go on): --max-requests, the run's time slice or the safety
        limit. The first time it fires it is logged (the bot reads these lines to continue the crawl in a next run)."""
        count = self.dry_run_request_count if (self.dry_run and self.cap_dry_run) else self.request_count
        first = not self._budget_logged
        if self.max_requests is not None and count >= self.max_requests:
            if first:
                logger.info(f"Reached --max-requests limit ({self.max_requests}). The crawl resumes from the cache in the next run.")
            reason = "max-requests reached"
        elif count >= SAFETY_REQUESTS:
            if first:
                logger.error(f"Reached --max-requests limit: SAFETY STOP after {SAFETY_REQUESTS} forum requests in one run. "
                             "The crawl resumes from the cache in the next run.")
            reason = "safety limit reached"
        elif self._deadline is not None and time.monotonic() >= self._deadline:
            if first:
                logger.info(f"Reached --crawl-seconds budget ({self.crawl_seconds:.0f}s). The crawl resumes from the cache in the next run.")
            reason = "time budget reached"
        else:
            return ""
        self._budget_logged = True
        return reason

    def fetch_url(
        self,
        url: str,
        check_robots: bool = True,
        force_network: bool = False,
    ) -> tuple[str | None, bool]:
        """
        Fetches a URL respecting SQLite caching, dry-run mode, robots.txt, rate limits, and PoW gate.
        Returns: (html_content, from_network)
        """
        # 1. SQLite Cache Check
        if not force_network:
            cached = self.db.get_cached_page(url)
            if cached and cached.get("content") and not is_pow_challenge(cached["content"]):
                logger.debug(f"Cache HIT for {url}")
                return cached["content"], False

        # 2. Dry-run mode
        if self.dry_run:
            self.dry_run_request_count += 1
            logger.info(f"[DRY RUN] Would request ({self.dry_run_request_count}): {url}")
            if force_network:
                cached = self.db.get_cached_page(url)
                if cached and cached.get("content"):
                    return cached["content"], False
            return None, False

        # 3. Robots.txt check
        if check_robots and self.robots_checker.loaded:
            if not self.robots_checker.can_fetch(url):
                logger.warning(f"URL disallowed by robots.txt: {url}")
                return None, False

        # 4. Request / time budget check
        reason = self._budget_reason()
        if reason:
            self._stopped_by_budget = reason
            logger.warning(f"Crawl budget spent ({reason}). Skipping network request: {url}")
            return None, False

        # 5. Polite delay between consecutive network requests
        if self.limiter is not None:
            self.limiter.acquire()
        elif self.last_request_time > 0:
            elapsed = time.time() - self.last_request_time
            if elapsed < self.delay:
                sleep_sec = self.delay - elapsed
                logger.debug(f"Polite delay: sleeping {sleep_sec:.2f}s")
                time.sleep(sleep_sec)

        # 6. Execute network request with retry and backoff
        for attempt in range(MAX_RETRIES):
            try:
                logger.info(f"Fetching URL [req #{self.request_count + 1}]: {url}")
                t_req = time.monotonic()
                response = self.session.get(url, timeout=15)
                latency = time.monotonic() - t_req
                self.request_count += 1
                self.last_request_time = time.time()

                # Handle rate limits
                if response.status_code in (403, 429):
                    if self.limiter is not None:
                        self.limiter.record_throttle(
                            str(response.status_code), _retry_after_seconds(response)
                        )
                    self.consecutive_rate_limits += 1
                    logger.warning(
                        f"Received status {response.status_code} for {url} "
                        f"(consecutive rate limits: {self.consecutive_rate_limits})"
                    )
                    if self.consecutive_rate_limits >= self.consecutive_limit_stop:
                        raise RateLimitError(
                            f"Aborting crawl: hit {self.consecutive_rate_limits} consecutive rate limit errors ({response.status_code})."
                        )
                    backoff = (attempt + 1) * 5
                    logger.info(f"Backing off for {backoff}s before retry...")
                    time.sleep(backoff)
                    continue

                # Successful HTTP response
                self.consecutive_rate_limits = 0

                # Check for Proof-of-Work Anti-Bot Gate
                if is_pow_challenge(response.text):
                    logger.info("Detected Smogon proof-of-work challenge. Solving...")
                    challenge = extract_pow_challenge(response.text)
                    if challenge:
                        ans = solve_smogon_pow(challenge, extract_pow_prefix_zeros(response.text))
                        cookie_name = extract_pow_cookie_name(response.text)
                        logger.info(f"Solved PoW (n={ans}). Setting {cookie_name} cookie.")
                        self.session.cookies.set(cookie_name, str(ans), domain=".smogon.com", path="/")
                        self.pow_solved = True

                        if self.limiter is not None:
                            self.limiter.acquire()
                        else:
                            time.sleep(self.delay)
                        logger.info(f"Re-fetching URL after solving PoW: {url}")
                        t_req = time.monotonic()
                        response = self.session.get(url, timeout=15)
                        latency = time.monotonic() - t_req
                        self.request_count += 1
                        self.last_request_time = time.time()

                # Never cache or return a response that is still a challenge page
                if is_pow_challenge(response.text):
                    if self.limiter is not None:
                        # a challenge that survives the solved cookie is a throttle signal
                        self.limiter.record_success(latency, challenge=True)
                    self.consecutive_pow_failures += 1
                    logger.warning(
                        f"proof-of-work challenge not cleared for {url} "
                        f"(consecutive: {self.consecutive_pow_failures}); treating as failed fetch"
                    )
                    if self.consecutive_pow_failures >= self.pow_failure_stop:
                        raise PowGateError(
                            f"Aborting crawl: {self.consecutive_pow_failures} consecutive unsolved "
                            f"proof-of-work challenges (last URL: {url}). Check network/IP (e.g. Warp) and retry."
                        )
                    return None, False
                self.consecutive_pow_failures = 0

                if self.limiter is not None:
                    if response.status_code >= 500:
                        self.limiter.record_throttle(str(response.status_code))
                    else:
                        self.limiter.record_success(latency)
                response.raise_for_status()
                content = response.text

                # Cache page in SQLite
                self.db.save_cached_page(url, content, response.status_code)
                return content, True

            except (RateLimitError, PowGateError):
                raise
            except Exception as e:
                logger.error(f"Attempt {attempt + 1} failed for {url}: {e}")
                if self.limiter is not None and isinstance(e, requests.exceptions.RequestException) \
                        and not isinstance(e, requests.exceptions.HTTPError):
                    self.limiter.record_throttle("timeout/network")  # timeouts and connection errors
                if attempt == MAX_RETRIES - 1:
                    break
                time.sleep(2 * (attempt + 1))

        return None, False

    def _deep_cap(self, title: str | None, effective_cap: int, thread_id: str = "") -> int:
        """Page limit of a thread: an explicit --max-thread-pages N, else SAFETY_THREAD_PAGES (every page is read)."""
        return effective_cap if effective_cap != 5 else SAFETY_THREAD_PAGES

    def _last_post_unix(self, last_post_date) -> int:
        try:
            return int(last_post_date or 0)
        except (TypeError, ValueError):
            return 0

    def _is_stale(self, thread_id: str, last_post_date: int) -> bool:
        """The listing shows a post newer than the moment this thread was last checked."""
        row = self.db.get_thread(thread_id) if thread_id else None
        if not row or not last_post_date or not row.get("last_checked_at"):
            return False
        try:
            checked = datetime.fromisoformat(str(row["last_checked_at"]))
            if checked.tzinfo is None:
                checked = checked.replace(tzinfo=timezone.utc)
        except ValueError:
            return False
        return int(last_post_date) > int(checked.timestamp())

    def _page_total(self, url: str, html: str | None) -> int:
        """Page count shown by a page's navigation, remembered per cached copy (the parse is the slow part)."""
        try:
            known = self.db.get_page_total(url)
        except AttributeError:
            known = None
        if known:
            return known
        total = thread_total_pages(html or "")
        try:
            self.db.save_page_total(url, total)
        except AttributeError:
            pass
        return total

    def _known_total_pages(self, url: str, first_html: str) -> int:
        """Highest page count shown by page 1 OR by the highest cached later page: a cached page 1 keeps the count
        from the day it was saved, while a later page saved afterwards may already show that the thread grew."""
        total = self._page_total(url, first_html)
        base = url.rstrip("/")
        checked = 1
        while True:
            top = next((i for i in range(total, checked, -1) if self.db.cached_page_state(f"{base}/page-{i}")[0]), 0)
            if not top:
                return total
            top_url = f"{base}/page-{top}"
            page = self.db.get_cached_page(top_url)
            grown = self._page_total(top_url, page.get("content") if page else "") if page else total
            if grown <= total:
                return total
            checked, total = top, grown

    def _page_urls(self, url: str, total: int, cap: int) -> list[str]:
        base = url.rstrip("/")
        return [f"{base}/page-{i}" for i in plan_deep_pages(total, cap) if i > 1]

    def _stale_last_page(self, thread_id: str, url: str, urls: list[str], last_post_date: int) -> str:
        """The last page we hold of a thread that has a newer post than that copy (it may have grown): the one page
        worth fetching again. Pages the thread has moved past stay as they are. "" when there is none.
        Newer means: the listing's last post is later than the one stored when the thread was last read, or later
        than the moment the page was fetched."""
        newest = self._last_post_unix(last_post_date)
        held = [u for u in [url] + urls if self.db.cached_page_state(u)[0]]
        if not newest or not held:
            return ""
        row = self.db.get_thread(thread_id) if thread_id else None
        grown = bool(row and newest > self._last_post_unix(row.get("last_post_date")))
        _, fetched = self.db.cached_page_state(held[-1])
        return held[-1] if grown or (fetched is not None and fetched < newest) else ""

    def _listing_is_fresh(self, url: str) -> bool:
        """The cached listing page was fetched less than LISTING_FRESH_SECONDS ago (by the previous run of a scout, or a
        warm-up), so asking again would find nothing new."""
        fetched = self.db.cached_page_state(url)[1]
        return fetched is not None and 0 <= time.time() - fetched < LISTING_FRESH_SECONDS

    def _deep_gap(self, thread_id: str, url: str, last_post_date: int, cap: int) -> bool:
        """True when a stored thread must be read again: a newer post than its last check, or a page of its plan
        that was never cached (the pages an interrupted or older, sampled crawl left out)."""
        if self._is_stale(thread_id, last_post_date):
            return True
        first = self.db.get_cached_page(url)
        if not (first and first.get("content")):
            return False
        return any(not self.db.cached_page_state(u)[0]
                   for u in self._page_urls(url, self._known_total_pages(url, first["content"]), cap))

    def _is_skipped_usage(self, title: str | None, thread_id: str = "") -> bool:
        return usage_skipped(self.db, title, thread_id)

    def crawl_thread(
        self,
        thread_url: str,
        thread_title: str = "",
        thread_id: str = "",
        last_post_date: int = 0,
        max_pages: int = 5,
        max_thread_pages: int = 5,
    ) -> list[dict]:
        """
        Crawls a single thread: every page from 1 to the last one the page navigation shows (the page count comes
        from page 1, so no middle page is left out). Pages already cached are not fetched again, except the last page
        we hold when the listing shows a newer post than that copy. Caches pages and saves posts to db.

        A thread the crawl had to leave (request budget, time slice) is not marked as checked: the next run continues
        with the pages that are still missing. A page that cannot be fetched after the retries is reported in
        _last_thread_failed_pages.
        """
        self._last_thread_incomplete = False
        self._last_thread_truncated = False
        self._last_thread_truncated_info = None
        self._last_thread_gated = False
        self._last_thread_interrupted = False
        self._last_thread_failed_pages = []
        if self._is_skipped_usage(thread_title, thread_id):
            logger.info(f"Skipping thread {thread_id or thread_url}: usage-stats or replay-roundup thread")
            return []
        effective_max_pages = (
            max_thread_pages
            if max_thread_pages != 5
            else max_pages
            if max_pages != 5
            else getattr(self, "max_thread_pages", 5)
        )
        # Extract thread_id if missing
        if not thread_id:
            id_match = re.search(r'\.(\d+)/?$', thread_url) or re.search(r'/threads/(?:[^/]+\.)?(\d+)/?$', thread_url)
            if id_match:
                thread_id = id_match.group(1)
            else:
                thread_id = thread_url

        all_posts = []
        failed_pages: list[int] = []
        interrupted = False
        more_pages_exist = False
        cap = self._deep_cap(thread_title, effective_max_pages, thread_id)

        def page_no(page_url: str) -> int:
            m = re.search(r"/page-(\d+)", page_url)
            return int(m.group(1)) if m else 1

        # Page 1 is read again only when the thread has a newer post than the copy we hold and it is the last page we hold.
        total_known = 1
        first_cached = self.db.get_cached_page(thread_url)
        if first_cached and first_cached.get("content"):
            total_known = self._known_total_pages(thread_url, first_cached["content"])
        known_urls = self._page_urls(thread_url, total_known, cap)
        refresh = self._stale_last_page(thread_id, thread_url, known_urls, last_post_date)
        force_p1 = refresh == thread_url
        content, _ = self.fetch_url(thread_url, force_network=force_p1)
        if not content:
            if self._stopped_by_budget:
                interrupted = True
            else:
                failed_pages.append(1)
        else:
            # Extract title if missing
            if not thread_title:
                soup = BeautifulSoup(content, "html.parser")
                h1 = soup.select_one("h1.p-title-value")
                if h1:
                    thread_title = h1.get_text(strip=True)

            # Parse posts on page 1
            page1_posts = extract_posts_from_thread(content, thread_id, thread_title)
            all_posts.extend(page1_posts)

            # A thread first seen now: page 1 shows whether the host pairs the player
            from pairing_first import host_pairs_target  # here: pairing_first imports matcher, which imports this module

            if self.player_ids and host_pairs_target(page1_posts, self.player_ids):
                self.paired_thread_ids.add(str(thread_id))

            # Pairing-first (opt-in): pages 2+ only for threads where the scouted player is paired or posted.
            gate = getattr(self, "thread_page_gate", None)
            if gate is not None and not gate(thread_id, page1_posts):
                self._last_thread_gated = True

            target_pages: list[str] = []
            if not self._last_thread_gated:
                done_urls = set()
                if refresh and refresh != thread_url:
                    # the last page we hold has a newer post: fetch it first, its navigation shows how far the thread grew
                    done_urls.add(refresh)
                    refreshed, _ = self.fetch_url(refresh, force_network=True)
                    if refreshed:
                        all_posts.extend(extract_posts_from_thread(refreshed, thread_id, thread_title))
                    elif self._stopped_by_budget:
                        interrupted = True
                    else:
                        failed_pages.append(page_no(refresh))
                total = self._known_total_pages(thread_url, content)
                target_pages = [] if interrupted else \
                    [u for u in self._page_urls(thread_url, total, cap) if u not in done_urls]
                if total > cap:
                    more_pages_exist = True
                    logger.error(f"thread {thread_id} ('{thread_title}') has {total} pages, over the safety limit of "
                                 f"{cap}: only its first and last pages are read")
            for page_url in target_pages:
                page_content, _ = self.fetch_url(page_url)
                if page_content:
                    all_posts.extend(extract_posts_from_thread(page_content, thread_id, thread_title))
                elif self._stopped_by_budget:
                    interrupted = True
                    break
                else:
                    failed_pages.append(page_no(page_url))

        # Store posts and thread in DB
        for post in all_posts:
            self.db.save_post(
                post_id=post["post_id"],
                thread_id=post["thread_id"],
                author=post["author"],
                date=post["date"],
                content=post["content"],
                replay_links=post["replay_links"],
                round_label=post.get("round_label"),
                post_url=post.get("post_url"),
                text_raw=post.get("text_raw"),
            )

        self._last_thread_failed_pages = sorted(set(failed_pages))
        if interrupted:
            self._last_thread_interrupted = True
            logger.info(f"thread {thread_id} interrupted by the crawl budget ({self._stopped_by_budget}); "
                        "the next run continues with its missing pages")
        elif failed_pages:
            self._last_thread_incomplete = True
            logger.warning(
                f"thread {thread_id} ('{thread_title}') incomplete: page(s) "
                f"{', '.join(str(n) for n in self._last_thread_failed_pages)} not fetched; will be retried"
            )
        else:
            if more_pages_exist:
                self._last_thread_truncated = True
                self._last_thread_truncated_info = {
                    "thread_id": str(thread_id),
                    "title": thread_title,
                    "url": thread_url,
                }
            # A gated thread has only page 1: it is not marked checked, so a later run that needs it re-crawls it.
            if last_post_date and not self._last_thread_gated:
                self.db.save_thread(thread_id, thread_title, thread_url, last_post_date)
            logger.info(f"Crawled thread {thread_id} ('{thread_title}'): {len(all_posts)} posts stored")

        return all_posts

    def _log_crawl_plan(
        self,
        content: str,
        threads: list[dict],
        *,
        target_format: str | None,
        no_format_filter: bool,
        title_contains: list[str] | None,
        title_exclude: list[str] | None,
        since_timestamp: int,
        thread_pages: int,
        tournament_prefix_only: bool = False,
    ) -> None:
        """Log how many requests the threads on this listing page still need (a lower bound).

        Log only: nothing is fetched or stored. `[CRAWL-PLAN]` lines feed the bot's progress estimate.
        """
        try:
            replies = extract_reply_counts(content)
            eligible = pending = 0
            for th in threads:
                if tournament_prefix_only and not is_tournament_prefix(th.get("prefix")):
                    continue
                if not no_format_filter and not passes_format_filter(th["title"], target_format, getattr(self, "deep_patterns", ())):
                    continue
                if not matches_title_contains(th["title"], title_contains):
                    continue
                if matches_title_exclude(th["title"], title_exclude):
                    continue
                if usage_skipped(self.db, th["title"]) or is_discussion_title(th["title"]):
                    continue
                if since_timestamp and th["last_post_date"] and th["last_post_date"] < since_timestamp:
                    continue
                eligible += 1
                pages = min(thread_pages if thread_pages != 5 else SAFETY_THREAD_PAGES, max(1, -(-(replies.get(th["thread_id"], 0) + 1) // POSTS_PER_PAGE)))
                base = th["url"].rstrip("/")
                for i in range(1, pages + 1):
                    if not self.db.cached_page_state(th["url"] if i == 1 else f"{base}/page-{i}")[0]:
                        pending += 1
            logger.info("[CRAWL-PLAN] listing_threads=%d eligible=%d pending_requests=%d",
                        len(threads), eligible, pending)
        except Exception:  # an estimate must never break a crawl
            logger.debug("crawl plan estimate failed", exc_info=True)

    def crawl_subforum(
        self,
        subforum_url: str,
        since_timestamp: int = 0,
        target_format: str | None = None,
        format_tier: str | None = None,
        no_format_filter: bool = False,
        title_contains: list[str] | None = None,
        title_exclude: list[str] | None = None,
        max_thread_pages: int = 5,
    ) -> dict:
        """
        Crawls a tournament subforum:
        - Fetches forum listing page (or reads from cache).
        - Follows XenForo listing pagination (page-2, page-3, ...).
        - Filters threads by target format (optional).
        - Filters threads by since_timestamp.
        - Re-checks only threads whose latest-post date changed.
        - Stops when --max-requests is reached, when there is no next page,
          or when every thread on a listing page has a last-post date older than --since.
        """
        effective_format = target_format or format_tier or self.target_format
        effective_no_format = no_format_filter or getattr(self, "no_format_filter", False)
        effective_title_contains = (
            title_contains
            if title_contains is not None
            else getattr(self, "title_contains", None)
        )
        effective_title_exclude = (
            title_exclude
            if title_exclude is not None
            else getattr(self, "title_exclude", None)
        )
        effective_thread_pages = (
            max_thread_pages
            if max_thread_pages != 5
            else getattr(self, "max_thread_pages", 5)
        )
        if effective_no_format and not getattr(self, "_in_crawl", False):
            logger.info("format filter disabled for forum crawl")
        full_subforum_url = urllib.parse.urljoin(self.base_url, subforum_url)
        id_match = re.search(r"\.(\d+)/?$", subforum_url)
        subforum_id = id_match.group(1) if id_match else subforum_url
        tier_forum_only_tournaments = str(subforum_id) in TIER_FORUM_IDS
        stats = {
            "subforum": full_subforum_url,
            "subforum_id": subforum_id,
            "requests_used": 0,
            "threads_found": 0,
            "threads_eligible": 0,
            "threads_crawled": 0,
            "threads_skipped_unchanged": 0,
            "threads_skipped_since": 0,
            "threads_skipped_format": 0,
            "threads_skipped_title": 0,
            "threads_skipped_usage": 0,
            "threads_skipped_discussion": 0,
            "usage_thread_ids": [],
            "threads_incomplete": 0,
            "failed_pages": [],
            "posts_saved": 0,
            "stopped_reason": "done",
        }

        req_start = self.dry_run_request_count if self.dry_run else self.request_count
        current_page_url = full_subforum_url
        visited_pages = set()
        is_first_page = True
        stopped_reason = "done"

        while current_page_url:
            if current_page_url in visited_pages:
                logger.debug(f"Already visited listing page {current_page_url}; stopping pagination.")
                break
            visited_pages.add(current_page_url)

            # Check the request / time budget before fetching a listing page
            reason = self._budget_reason()
            if reason:
                stopped_reason = reason
                break

            force_listing = self.refresh_listings and is_first_page and not self._listing_is_fresh(current_page_url)
            content, _ = self.fetch_url(current_page_url, force_network=force_listing)
            is_first_page = False
            if not content:
                stopped_reason = self._budget_reason() or "fetch failed"
                break

            threads = extract_threads_from_subforum(content, base_url=self.base_url)
            stats["threads_found"] += len(threads)
            self._log_crawl_plan(
                content, threads, target_format=effective_format, no_format_filter=effective_no_format,
                title_contains=effective_title_contains, title_exclude=effective_title_exclude,
                since_timestamp=since_timestamp, thread_pages=effective_thread_pages,
                tournament_prefix_only=tier_forum_only_tournaments,
            )

            for th in threads:
                thread_id = th["thread_id"]
                title = th["title"]
                url = th["url"]
                last_post_date = th["last_post_date"]

                # Permanent rule: usage-stats or replay-roundup threads are never read (no fetch, no cache read, no classification)
                if self._is_skipped_usage(title):
                    stats["threads_skipped_usage"] += 1
                    stats["usage_thread_ids"].append(str(thread_id))
                    logger.info(f"Skipping thread {thread_id} ('{title}'): usage-stats or replay-roundup thread")
                    continue

                # A tier forum (PU, UU, ...) also holds discussion threads: only its "Tournament" threads are read
                if tier_forum_only_tournaments and not is_tournament_prefix(th.get("prefix")):
                    stats["threads_skipped_prefix"] = stats.get("threads_skipped_prefix", 0) + 1
                    continue

                # A discussion / Q&A thread cannot hold game data
                if is_discussion_title(title):
                    stats["threads_skipped_discussion"] += 1
                    logger.info(f"Skipping thread {thread_id} ('{title}'): general discussion / Q&A thread")
                    continue

                # Optional format filter by thread title
                if not effective_no_format:
                    if not passes_format_filter(title, effective_format, self.deep_patterns):
                        stats["threads_skipped_format"] += 1
                        logger.debug(f"Skipping thread {thread_id} ('{title}'): title does not match format '{effective_format}'")
                        continue

                # Optional title contains filter
                if not matches_title_contains(title, effective_title_contains):
                    stats["threads_skipped_title"] += 1
                    logger.debug(f"Skipping thread {thread_id} ('{title}'): title does not match title_contains {effective_title_contains}")
                    continue

                # Optional title exclude filter
                if matches_title_exclude(title, effective_title_exclude):
                    stats["threads_skipped_title"] += 1
                    logger.debug(f"Skipping thread {thread_id} ('{title}'): title matches title_exclude {effective_title_exclude}")
                    continue

                # Filter by "since" date
                if since_timestamp and last_post_date and last_post_date < since_timestamp:
                    stats["threads_skipped_since"] += 1
                    logger.debug(f"Skipping thread {thread_id} ('{title}'): post date {last_post_date} < since {since_timestamp}")
                    continue

                stats["threads_eligible"] += 1
                self._threads_seen += 1

                # Check if thread needs recheck (a deep thread also when it is stale or has uncached planned pages)
                needs_recheck = self.db.thread_needs_recheck(thread_id, last_post_date)
                deep_cap = self._deep_cap(title, effective_thread_pages, thread_id)
                if not needs_recheck and deep_cap and self._deep_gap(thread_id, url, last_post_date, deep_cap):
                    needs_recheck = True
                    stats["threads_deep_refetch"] = stats.get("threads_deep_refetch", 0) + 1
                if not needs_recheck:
                    stats["threads_skipped_unchanged"] += 1
                    self._threads_read += 1
                    logger.debug(f"Skipping thread {thread_id} ('{title}'): unchanged latest-post date {last_post_date}")
                    continue

                # Crawl thread
                posts = self.crawl_thread(
                    thread_url=url,
                    thread_title=title,
                    thread_id=thread_id,
                    last_post_date=last_post_date,
                    max_pages=effective_thread_pages,
                    max_thread_pages=effective_thread_pages,
                )
                stats["threads_crawled"] += 1
                stats["posts_saved"] += len(posts)
                if not self._last_thread_interrupted and not self._last_thread_incomplete:
                    self._threads_read += 1
                logger.info("[CRAWL-PROGRESS] threads_read=%d threads_seen=%d", self._threads_read, self._threads_seen)
                if getattr(self, "_last_thread_incomplete", False):
                    stats["threads_incomplete"] += 1
                    stats["failed_pages"].append({"thread_id": str(thread_id), "title": title, "url": url,
                                                  "pages": list(self._last_thread_failed_pages)})
                if getattr(self, "_last_thread_truncated", False):
                    trunc_info = getattr(self, "_last_thread_truncated_info", None) or {
                        "thread_id": str(thread_id),
                        "title": title,
                        "url": url,
                    }
                    stats.setdefault("truncated_threads", []).append(trunc_info)

                # Out of budget (or the thread was left half read): stop here, the next run continues
                reason = self._budget_reason()
                if reason or self._last_thread_interrupted:
                    stopped_reason = reason or self._stopped_by_budget
                    break

            reason = self._budget_reason()
            if stopped_reason != "done" or reason:
                stopped_reason = stopped_reason if stopped_reason != "done" else reason
                break
            logger.info("[CRAWL-PROGRESS] threads_read=%d threads_seen=%d", self._threads_read, self._threads_seen)

            # Stop when every thread on a listing page has a last-post date older than --since
            dated_threads = [th for th in threads if th.get("last_post_date")]
            if (
                since_timestamp
                and dated_threads
                and all(th["last_post_date"] < since_timestamp for th in dated_threads)
            ):
                logger.info(
                    "All threads on listing page are older than since cutoff; stopping subforum pagination."
                )
                stopped_reason = "older than since cutoff"
                break

            # Follow pagination links found in the page HTML, not guessed URLs
            next_page_url = extract_subforum_pagination_next(
                content, current_url=current_page_url, base_url=self.base_url
            )
            if not next_page_url or next_page_url in visited_pages:
                break
            current_page_url = next_page_url

        req_end = self.dry_run_request_count if self.dry_run else self.request_count
        stats["requests_used"] = req_end - req_start
        stats["stopped_reason"] = stopped_reason
        return stats

    def crawl(
        self,
        subforums: list[str],
        since_timestamp: int = 0,
        target_format: str | None = None,
        format_tier: str | None = None,
        no_format_filter: bool = False,
        title_contains: list[str] | None = None,
        title_exclude: list[str] | None = None,
        max_thread_pages: int = 5,
    ) -> dict:
        """
        Main entry point for crawling a list of tournament subforums.
        Loads robots.txt first, then crawls each subforum.
        """
        # 1. Fetch and respect robots.txt first
        self.load_robots_txt()

        effective_format = target_format or format_tier or self.target_format
        effective_no_format = no_format_filter or getattr(self, "no_format_filter", False)
        effective_title_contains = (
            title_contains
            if title_contains is not None
            else getattr(self, "title_contains", None)
        )
        effective_title_exclude = (
            title_exclude
            if title_exclude is not None
            else getattr(self, "title_exclude", None)
        )
        effective_thread_pages = (
            max_thread_pages
            if max_thread_pages != 5
            else getattr(self, "max_thread_pages", 5)
        )
        if effective_no_format:
            logger.info("format filter disabled for forum crawl")
            self._in_crawl = True

        overall_stats = {
            "requests_made": 0,
            "requests_used": 0,
            "total_requests_used": 0,
            "subforums_crawled": len(subforums),
            "threads_found": 0,
            "threads_crawled": 0,
            "threads_skipped_unchanged": 0,
            "threads_skipped_format": 0,
            "threads_skipped_title": 0,
            "threads_skipped_usage": 0,
            "threads_skipped_discussion": 0,
            "usage_thread_ids": [],
            "threads_incomplete": 0,
            "failed_pages": [],
            "posts_saved": 0,
            "subforum_details": [],
        }
        if self.crawl_seconds is not None:
            self._deadline = time.monotonic() + float(self.crawl_seconds)
        self._budget_logged = False
        self._stopped_by_budget = ""
        self._threads_seen = self._threads_read = 0

        try:
            for subforum in subforums:
                reason = self._budget_reason()
                if reason:
                    id_match = re.search(r"\.(\d+)/?$", subforum)
                    sub_id = id_match.group(1) if id_match else subforum
                    overall_stats["subforum_details"].append({
                        "subforum": urllib.parse.urljoin(self.base_url, subforum),
                        "subforum_id": sub_id,
                        "requests_used": 0,
                        "threads_found": 0,
                        "threads_eligible": 0,
                        "threads_crawled": 0,
                        "threads_skipped_unchanged": 0,
                        "threads_skipped_since": 0,
                        "threads_skipped_format": 0,
                        "threads_skipped_title": 0,
                        "threads_incomplete": 0,
                        "posts_saved": 0,
                        "stopped_reason": reason,
                    })
                    continue

                subforum_stats = self.crawl_subforum(
                    subforum,
                    since_timestamp=since_timestamp,
                    target_format=effective_format,
                    no_format_filter=effective_no_format,
                    title_contains=effective_title_contains,
                    title_exclude=effective_title_exclude,
                    max_thread_pages=effective_thread_pages,
                )
                overall_stats["threads_found"] += subforum_stats["threads_found"]
                overall_stats["threads_crawled"] += subforum_stats["threads_crawled"]
                overall_stats["threads_skipped_unchanged"] += subforum_stats["threads_skipped_unchanged"]
                overall_stats["threads_skipped_format"] += subforum_stats.get("threads_skipped_format", 0)
                overall_stats["threads_skipped_title"] += subforum_stats.get("threads_skipped_title", 0)
                overall_stats["threads_skipped_usage"] += subforum_stats.get("threads_skipped_usage", 0)
                overall_stats["usage_thread_ids"].extend(subforum_stats.get("usage_thread_ids", []))
                overall_stats["threads_incomplete"] += subforum_stats.get("threads_incomplete", 0)
                overall_stats["threads_skipped_discussion"] += subforum_stats.get("threads_skipped_discussion", 0)
                overall_stats["failed_pages"].extend(subforum_stats.get("failed_pages", []))
                overall_stats["posts_saved"] += subforum_stats["posts_saved"]
                if subforum_stats.get("truncated_threads"):
                    overall_stats.setdefault("truncated_threads", []).extend(subforum_stats["truncated_threads"])
                overall_stats["subforum_details"].append(subforum_stats)
        finally:
            req_used = self.dry_run_request_count if self.dry_run else self.request_count
            overall_stats["requests_made"] = self.request_count
            overall_stats["requests_used"] = req_used
            overall_stats["total_requests_used"] = req_used
            self._in_crawl = False
            logger.info(f"Skipped {overall_stats.get('threads_skipped_discussion', 0)} general discussion / Q&A threads "
                        "(no page fetch)")

        return overall_stats


def load_subforums_from_config(config_path: str = SUBFORUMS_CONFIG_FILE) -> list[str]:
    """Loads list of subforum URLs from a JSON config file, falling back to defaults."""
    if os.path.exists(config_path):
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    return [item if isinstance(item, str) else item.get("url", "") for item in data]
                elif isinstance(data, dict):
                    entries = data.get("subforums", [])
                    urls = [item.get("url", "") if isinstance(item, dict) else item for item in entries]
                    return [u for u in urls if u]
        except Exception as e:
            logger.warning(f"Error loading {config_path}: {e}")
    return DEFAULT_TOURNAMENT_SUBFORUMS


def main():
    import argparse

    parser = argparse.ArgumentParser(description="Smogon Tournament Forum Crawler (Stage 3)")
    parser.add_argument("--subforum", action="append", help="Subforum URL or path to crawl (can specify multiple)")
    parser.add_argument("--config", default=SUBFORUMS_CONFIG_FILE, help="Path to JSON config with subforum list")
    parser.add_argument("--thread", help="Direct thread URL to crawl (single thread)")
    parser.add_argument("--since", default=None, help="Crawl threads active since date (YYYY-MM-DD or timestamp)")
    parser.add_argument("--format", default=None, help="Optional format filter for thread titles (e.g. gen8ou)")
    parser.add_argument("--dry-run", action="store_true", help="Fetches nothing, prints how many requests a run would make")
    parser.add_argument("--max-requests", type=int, default=None, help="Maximum number of HTTP requests to make")
    parser.add_argument("--delay", type=float, default=DEFAULT_DELAY, help="Delay between requests in seconds (min 1.0)")
    parser.add_argument("--db", default=DEFAULT_DB_PATH, help="Path to SQLite database file")
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable verbose debug logging")

    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    )

    since_ts = parse_since_timestamp(args.since)
    db = ScoutingDB(args.db)

    crawler = SmogonCrawler(
        db=db,
        delay=args.delay,
        max_requests=args.max_requests,
        dry_run=args.dry_run,
        target_format=args.format,
    )

    if args.dry_run:
        print("[DRY RUN] Mode enabled. Zero network requests will be made.")

    if args.thread:
        print(f"Crawling single thread: {args.thread}")
        posts = crawler.crawl_thread(args.thread)
        print(f"Done. Extracted {len(posts)} posts. Actual requests made: {crawler.request_count}")
        if args.dry_run:
            print(f"[DRY RUN] Would make {crawler.dry_run_request_count} request(s).")
        return

    # Subforum list
    subforums = args.subforum
    if not subforums:
        subforums = load_subforums_from_config(args.config)

    print(f"Starting crawl for {len(subforums)} subforum(s) (since: {args.since or 'all time'})...")
    results = crawler.crawl(subforums, since_timestamp=since_ts, target_format=args.format)

    print("\n--- Crawl Results ---")
    print(f"Requests made: {results['requests_made']}")
    print(f"Threads found: {results['threads_found']}")
    print(f"Threads crawled: {results['threads_crawled']}")
    print(f"Threads skipped (unchanged): {results['threads_skipped_unchanged']}")
    print(f"Threads skipped (format): {results['threads_skipped_format']}")
    print(f"Posts saved: {results['posts_saved']}")
    if args.dry_run:
        print(f"[DRY RUN] Total network requests that would be made: {crawler.dry_run_request_count}")


if __name__ == "__main__":
    main()


def build_scope_crawler(db: Any, *, target_format: str, delay: float = DEFAULT_DELAY, dry_run: bool = False,
                        max_requests: int | None = None, crawl_seconds: float | None = None,
                        no_format_filter: bool = False, title_contains: list[str] | None = None,
                        title_exclude: list[str] | None = None, max_thread_pages: int = 5) -> "SmogonCrawler":
    """The crawler a scout and `scout-cli warm` both use, so both read the same threads into the same cache."""
    kwargs: Dict[str, Any] = {"db": db, "delay": delay, "dry_run": dry_run, "max_requests": max_requests}
    if no_format_filter:
        kwargs["no_format_filter"] = no_format_filter
    if title_contains:
        kwargs["title_contains"] = title_contains
    if title_exclude:
        kwargs["title_exclude"] = title_exclude
    if max_thread_pages != 5:
        kwargs["max_thread_pages"] = max_thread_pages
    if crawl_seconds is not None:
        kwargs["crawl_seconds"] = crawl_seconds
    crawler = SmogonCrawler(**kwargs)
    crawler.refresh_listings = True
    crawler.max_thread_pages = max_thread_pages
    crawler.target_format = target_format
    return crawler
