"""Verification of alt candidates against Showdown replay search and forum pairings.

Pure except for bounded_replay_search, whose HTTP getter is injectable. Unlike
fetcher.fetch_replay_search (which retries a 429 forever), the search here is bounded in pages,
429 retries and wall-clock time.
"""

import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import quote

from matcher import extract_pairings_from_text, strip_clan_tag, to_id

SEARCH_PAGE_SIZE = 51
MAX_SEARCH_PAGES = 3
MAX_429_RETRIES = 1
ALT_VERIFY_BUDGET_S = 60  # all alt verification searches in one run (title + B-only candidates)
ALT_HARD_CAP_S = 60  # discovery never runs longer than this, whatever the pipeline deadline says
ALT_PER_CANDIDATE_S = 25  # one slow candidate cannot starve the others
ALT_TOTAL_BUDGET_S = 60  # documentation/guard constant: 730 s cold worst case + 60 s <= 840 s - 30 s
BOT_ALT_SEARCH_PAGES = 3  # ~150 games per applied alt; a prefix is flagged truncated
TITLE_MIN_CORROBORATED = 1
MAX_OPPONENT_ID_LEN = 18  # Showdown's name limit; longer ids are forum-text parsing junk

HttpGet = Callable[[str], Tuple[int, Any]]  # url -> (status_code, parsed_json_or_None)


def _default_get(url: str) -> Tuple[int, Any]:
    import requests
    from fetcher import HEADERS

    resp = requests.get(url, headers=HEADERS, timeout=10)
    try:
        data = resp.json() if resp.status_code == 200 else None
    except ValueError:
        data = None
    return resp.status_code, data


def bounded_replay_search(
    name: str,
    format_tier: str,
    since_timestamp: int = 0,
    *,
    deadline: Optional[float] = None,
    max_pages: int = MAX_SEARCH_PAGES,
    http_get: Optional[HttpGet] = None,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], float] = time.time,
    delay: float = 1.0,
) -> Dict[str, Any]:
    """Returns {"items": [...], "skipped": bool, "reason": str}.

    skipped=True means the search did not complete (deadline passed, rate limited, error); the
    caller must treat the candidate as pending, never as rejected-with-evidence.
    """
    get = http_get or _default_get
    items: List[Dict[str, Any]] = []
    before: Optional[int] = None
    retries = 0
    pages = 0
    while pages < max_pages:
        if deadline is not None and now() >= deadline:
            return {"items": items, "skipped": True, "reason": "deadline"}
        url = (
            "https://replay.pokemonshowdown.com/search.json"
            f"?user={quote(name)}&format={quote(format_tier)}"
        )
        if before:
            url += f"&before={before}"
        try:
            status, data = get(url)
        except Exception:
            return {"items": items, "skipped": True, "reason": "error"}
        if status == 429:
            if retries >= MAX_429_RETRIES:
                return {"items": items, "skipped": True, "reason": "rate_limited"}
            retries += 1
            sleep(5)
            continue
        if status != 200 or not isinstance(data, list):
            return {"items": items, "skipped": True, "reason": "error"}
        pages += 1
        oldest: Optional[int] = None
        for item in data:
            ut = item.get("uploadtime", 0) or 0
            oldest = ut if oldest is None or ut < oldest else oldest
            if since_timestamp and ut < since_timestamp:
                continue
            items.append(item)
        if len(data) < SEARCH_PAGE_SIZE or (since_timestamp and oldest and oldest < since_timestamp):
            break
        if oldest is None or oldest == before:
            break
        before = oldest
        if pages >= max_pages:
            # a full page came back and there may be more: results are a prefix, not the whole history
            return {"items": items, "skipped": False, "reason": "", "truncated": True}
        sleep(delay)
    return {"items": items, "skipped": False, "reason": "", "truncated": False}


def target_opponent_ids(
    posts: Iterable[Dict[str, Any]], target_ids: Iterable[str]
) -> Set[str]:
    """to_ids of everyone the target (or a known alt) is paired against in forum post text."""
    ids = {to_id(strip_clan_tag(t)) for t in target_ids if t} - {""}
    opponents: Set[str] = set()
    for p in posts:
        text = str(p.get("text_raw") or p.get("content") or "")
        for p1, p2, _ in extract_pairings_from_text(text):
            a = {to_id(strip_clan_tag(x)) for x in p1}
            b = {to_id(strip_clan_tag(x)) for x in p2}
            if a & ids and not (b & ids):
                opponents |= b
            elif b & ids and not (a & ids):
                opponents |= a
    return {o for o in opponents - ids - {""} if len(o) <= MAX_OPPONENT_ID_LEN}


def corroborated_replays(
    candidate: str, search_items: Iterable[Dict[str, Any]], opponent_ids: Set[str]
) -> List[str]:
    """Ids of search results where `candidate` faced someone from the target's forum pairings."""
    cid = to_id(strip_clan_tag(candidate))
    found: List[str] = []
    for item in search_items:
        players = [to_id(strip_clan_tag(str(x))) for x in (item.get("players") or [])]
        if len(players) != 2 or cid not in players:
            continue
        other = players[1] if players[0] == cid else players[0]
        if other and other != cid and other in opponent_ids:
            rid = str(item.get("id") or "")
            if rid and rid not in found:
                found.append(rid)
    return found

