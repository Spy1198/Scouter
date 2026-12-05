"""Pairing-first crawling (opt-in, default off).

Stage 1 reads page 1 of a thread and looks for a tournament pairing that names the scouted player (their
Showdown names, user/bot alts, and the forum aliases from the "formerly X" user title). Stage 2 (pages 2+
of that thread) is fetched only for threads where the player is paired or posted on page 1; every other
thread keeps just its page 1, which is cached and flagged so it is re-crawled when another run needs more.

The forum aliases are mandatory: a pairing often uses the forum name ("Dj Breloominati♬") while the
Showdown names are different. Without them most of the player's threads would look unrelated, so when the
aliases cannot be loaded the caller must NOT install the gate and crawl as it does without the flag.
Pure apart from reading the local DB; no network.
"""

import re
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from alt_aliases import forum_alias_ids
from alt_titles import load_target_pages
from matcher import extract_pairings_from_text, strip_clan_tag, to_id


def _ident(name: Any) -> str:
    return to_id(strip_clan_tag(str(name or "")))


_TIER_PREFIX = re.compile(
    r"^\s*(?:gen\s*\d\s*)?(?:ss|sm|usum|xy|bw|dpp|adv|gsc|rby|sv|oras|swsh)?\s*"
    r"(?:ou|uu|ru|nu|pu|zu|ubers|lc|doubles|nat\s*dex|natdex|monotype|cap|1v1)\b\s+(?=\S)",
    re.IGNORECASE,
)


def _side_ids(cands: Iterable[str]) -> Set[str]:
    """Ids of a pairing side, also without a colon-less tier prefix ('SS OU moboher804' -> moboher804)."""
    out: Set[str] = set()
    for x in cands:
        out.add(_ident(x))
        out.add(_ident(_TIER_PREFIX.sub("", str(x), count=1)))
    out.discard("")
    return out


def pairing_names_target(text: str, ids: Set[str]) -> bool:
    """True if any 'A vs B' line of `text` names one of `ids` on either side."""
    for a, b, _ in extract_pairings_from_text(text or ""):
        if _side_ids(a) & ids or _side_ids(b) & ids:
            return True
    return False


def host_pairs_target(posts: Iterable[Dict[str, Any]], ids: Set[str]) -> bool:
    """True if the thread's host (author of the first of these posts) has a pairing line naming one of `ids`.
    Posts are one thread's, in thread order. Other members' "A vs B" lines (predictions, chat) do not count."""
    posts = list(posts)
    if not ids or not posts:
        return False
    host = _ident(posts[0].get("author"))
    return any(pairing_names_target(str(p.get("text_raw") or p.get("content") or ""), ids)
               for p in posts if _ident(p.get("author")) == host)


def paired_thread_ids(posts: Iterable[Dict[str, Any]], ids: Set[str]) -> Set[str]:
    """Ids of the threads whose host pairs one of `ids`; `posts` are stored posts ordered by date."""
    by_thread: Dict[str, List[Dict[str, Any]]] = {}
    for p in posts:
        by_thread.setdefault(str(p.get("thread_id")), []).append(p)
    return {tid for tid, tposts in by_thread.items() if host_pairs_target(tposts, ids)}


def load_aliases(db: Any, player: str, known_ids: Iterable[str]) -> Tuple[Dict[str, str], bool]:
    """(alias map, available). Not available when the lookup fails or the DB has no cached thread page of the
    player's to read a user title from (a cold start): the alias set is then unknown, not empty."""
    try:
        if not load_target_pages(db.db_path, player):
            return {}, False
        return forum_alias_ids(db, player, known_ids), True
    except Exception:
        return {}, False


class PairingGate:
    """Callable installed as SmogonCrawler.thread_page_gate: gate(thread_id, page1_posts) -> fetch more pages?"""

    def __init__(self, name_ids: Iterable[str], alias_ids: Iterable[str]):
        self.ids: Set[str] = {i for i in list(name_ids) + list(alias_ids) if i}
        self.threads = 0
        self.matched = 0
        self.skipped = 0

    def __call__(self, thread_id: Any, posts: List[Dict[str, Any]]) -> bool:
        self.threads += 1
        for p in posts or []:
            if _ident(p.get("author")) in self.ids:
                self.matched += 1
                return True
            if pairing_names_target(str(p.get("text_raw") or p.get("content") or ""), self.ids):
                self.matched += 1
                return True
        self.skipped += 1
        return False

    def summary(self) -> Dict[str, Any]:
        return {"active": True, "threads": self.threads, "matched": self.matched, "pages_skipped_threads": self.skipped}
