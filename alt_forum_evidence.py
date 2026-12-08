"""Local (cached-replay) corroboration of bot-alt candidates.

A candidate is supported when enough *cached* replays that the target's forum threads link have the
candidate as one of exactly two players. This does not need Showdown's search, which cannot list private
(`...pw`) replays, and it does not need "target vs X" text, which forum posts often write under another
name. Pure: no network, no writes. The replay source is anything auto_alts._get_replay accepts.

Apply only if all hold: >= MIN_GAMES games, >= MIN_DAYS distinct UTC days, >= MIN_THREADS distinct
threads, >= MIN_OPPONENTS distinct opponents. Reject outright on round exclusivity, contradiction or an
invalid name. Forum evidence below the thresholds never applies.
"""

import datetime
import math
import re
from functools import lru_cache
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from auto_alts import _extract_all_post_replay_ids, _get_replay, _replay_getter, is_valid_alt_name
from matcher import extract_pairings_from_text, strip_clan_tag, to_id

MIN_GAMES = 3
MIN_DAYS = 2
MIN_THREADS = 3
MIN_OPPONENTS = 3
MAX_NAME_ID_LEN = 18  # Showdown's name limit; longer "names" are parsing junk
MIN_TARGET_LINKED = 2  # R1: games posted by the target's own forum identity (and >= half of all games)
MIN_TOURNAMENTS = 2  # R4: distinct tournaments (title stems) among the games, when titles are known
MIN_CONCURRENT_POSTS = 2  # R3: posts pairing candidate and target on different lines (teammates)

# Reasons that mean "this candidate contradicts the target": never rescued by another source.
HARD_REJECTS = ("round_exclusivity", "contradiction", "invalid_name", "target_game", "concurrent_pairing")


def _ident(name: Any) -> str:
    return _ident_of(str(name or ""))


@lru_cache(maxsize=100_000)           # the same few thousand names, millions of times a scout
def _ident_of(name: str) -> str:
    return to_id(strip_clan_tag(name))


def _raw_uploadtime(db_or_rows: Any, rid: str) -> Optional[int]:
    """uploadtime of a cached replay (auto_alts._get_replay drops it); None when unknown."""
    alts = [rid, rid[len("smogtours-"):] if rid.lower().startswith("smogtours-") else f"smogtours-{rid}"]
    try:
        for cand in alts:
            row = None
            if isinstance(db_or_rows, dict):
                row = next((v for k, v in db_or_rows.items() if str(k).lower() == cand.lower()), None)
            elif isinstance(db_or_rows, (list, tuple, set)):
                row = next((i for i in db_or_rows if isinstance(i, dict)
                            and str(i.get("id") or "").lower() == cand.lower()), None)
            elif hasattr(db_or_rows, "get_replay"):
                row = _replay_getter(db_or_rows)(cand)
            elif hasattr(db_or_rows, "execute"):
                row = db_or_rows.execute("SELECT * FROM replays WHERE id = ?", (cand,)).fetchone()
            if row:
                ut = dict(row).get("uploadtime") if hasattr(row, "keys") else None
                return int(ut) if ut else None
    except Exception:
        return None
    return None


def _day(ts: Optional[int], post: Dict[str, Any]) -> Optional[str]:
    if ts:
        return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%d")
    raw = post.get("date")
    try:
        return datetime.datetime.fromtimestamp(int(raw), datetime.timezone.utc).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OverflowError, OSError):
        s = str(raw or "")[:10]
        return s if len(s) == 10 and s[4] == "-" and s[7] == "-" else None


def tournament_stem(title: Any) -> str:
    """'SSCL I - Week 2' -> 'sscl i'; the part before ' - ', ':' or '[' (one tournament, many threads)."""
    t = re.split(r"\s+[-–—]\s+|:|\[", str(title or ""), maxsplit=1)[0]
    return re.sub(r"\s+", " ", t).strip().lower()


def _same_tournament(a: str, b: str) -> bool:
    """Equal stems, or one is a whole-word prefix of the other ('sscl' vs 'sscl i')."""
    if not a or not b:
        return a == b
    return a == b or a.startswith(b + " ") or b.startswith(a + " ")


def _distinct_tournaments(stems: Iterable[str]) -> int:
    groups: List[str] = []
    for s in sorted({x for x in stems if x}, key=len):
        if not any(_same_tournament(s, g) for g in groups):
            groups.append(s)
    return len(groups)


def forum_linked_support(
    candidate: str,
    target: str,
    known_ids: Iterable[str],
    posts: Iterable[Dict[str, Any]],
    db_or_rows: Any,
    removed_ids: Iterable[str] = (),
    *,
    trusted_ids: Optional[Iterable[str]] = None,
    thread_titles: Optional[Dict[Any, str]] = None,
) -> Tuple[bool, Dict[str, Any]]:
    """Returns (ok, evidence). evidence["reject"] holds a reason when ok is False (counts are always set).

    trusted_ids (R2): the target's own forum/Showdown identities (target, user alts, player_alts, forum
    aliases). Only these decide which threads are "involved" and which posts are "target-linked"; applied
    bot alts must not widen either, or each false positive unlocks the next. Default: known_ids (legacy).
    thread_titles (R4): {thread_id: title}; when given, the games must span >= 2 distinct tournaments.
    """
    cid = _ident(candidate)
    known = {_ident(k) for k in known_ids if k} | {_ident(target)}
    known.discard("")
    trusted = known if trusted_ids is None else ({_ident(k) for k in trusted_ids if k} | {_ident(target)})
    trusted.discard("")
    ev: Dict[str, Any] = {"games": 0, "days": 0, "threads": 0, "opponents": 0, "target_linked": 0}

    def fail(reason: str) -> Tuple[bool, Dict[str, Any]]:
        return False, {**ev, "reject": reason}

    if not cid or cid in known or cid in {_ident(r) for r in removed_ids if r}:
        return fail("invalid_name")
    if not is_valid_alt_name(candidate, target, known, ()):
        return fail("invalid_name")

    by_thread: Dict[Any, List[Dict[str, Any]]] = {}
    for p in posts:
        by_thread.setdefault(p.get("thread_id"), []).append(p)

    involved: Set[Any] = set()
    concurrent_posts: Set[Any] = set()  # R3: posts pairing the candidate and the target on different lines
    for tid, tposts in by_thread.items():
        for p in tposts:
            if _ident(p.get("author")) in trusted:
                involved.add(tid)
            cand_lines = target_lines = 0
            for a, b, _ in extract_pairings_from_text(str(p.get("text_raw") or p.get("content") or "")):
                ia, ib = {_ident(x) for x in a}, {_ident(x) for x in b}
                if (ia & trusted) or (ib & trusted):
                    involved.add(tid)
                if ((ia & known) and cid in ib) or ((ib & known) and cid in ia):
                    return fail("contradiction")  # the target is paired *against* the candidate
                here_c = cid in (ia | ib)
                here_t = bool((ia | ib) & trusted)
                cand_lines += here_c and not here_t
                target_lines += here_t and not here_c
            if cand_lines and target_lines:
                concurrent_posts.add(p.get("post_id") or id(p))

    games: Dict[str, Dict[str, Any]] = {}  # replay id -> game
    target_games: Set[Tuple[Any, str]] = set()  # (thread, opponent id) of the target's own-name games
    for tid in sorted(involved, key=str):  # stable: a replay linked in two threads is counted once, in the same one
        for p in by_thread[tid]:
            by_target = _ident(p.get("author")) in trusted
            for rid in _extract_all_post_replay_ids(p):
                rec = _get_replay(db_or_rows, rid)  # no post fallback: only genuinely cached replays
                if not rec or not rec.get("cached"):
                    continue
                players = rec.get("players") or []
                if len(players) != 2:
                    continue
                ids = [_ident(x) for x in players]
                if set(ids) & known:
                    other = ids[1] if ids[0] in known else ids[0]
                    if other == cid:
                        return fail("target_game")  # the candidate played the target's own name
                    target_games.add((tid, other))
                    continue
                if cid not in ids:
                    continue
                other = ids[1] if ids[0] == cid else ids[0]
                if not other or other == cid or other in known or len(other) > MAX_NAME_ID_LEN:
                    continue
                key = str(rec.get("id") or rid).lower().replace("smogtours-", "", 1)
                g = games.setdefault(key, {"thread": tid, "other": other, "day": None, "by_target": False,
                                           "rid": str(rec.get("id") or rid)})
                if g["day"] is None:
                    g["day"] = _day(_raw_uploadtime(db_or_rows, str(rec.get("id") or rid)), p)
                g["by_target"] = g["by_target"] or by_target

    ev.update(games=len(games), days=len({g["day"] for g in games.values() if g["day"]}),
              threads=len({g["thread"] for g in games.values()}),
              opponents=len({g["other"] for g in games.values()}),
              target_linked=sum(1 for g in games.values() if g["by_target"]),
              replay_ids=[g["rid"] for g in games.values()][:5])

    if any((g["thread"], g["other"]) in target_games for g in games.values()):
        return fail("round_exclusivity")
    if len(concurrent_posts) >= MIN_CONCURRENT_POSTS:
        ev["concurrent_posts"] = len(concurrent_posts)
        return fail("concurrent_pairing")  # R3: two people playing in the same round (teammates), not one
    if (ev["games"] < MIN_GAMES or ev["days"] < MIN_DAYS or ev["threads"] < MIN_THREADS
            or ev["opponents"] < MIN_OPPONENTS):
        return fail("below_threshold")
    # R1: most games must be posted by the target's own forum identity, not by opponents or replay-dump admins.
    if ev["target_linked"] < max(MIN_TARGET_LINKED, math.ceil(ev["games"] / 2)):
        ev["detail"] = "target_link"
        return fail("below_threshold")
    # R4: one tournament's Week 1 / Week 2 / replays threads are one source, not three.
    if thread_titles is not None:
        stems = [tournament_stem(thread_titles.get(g["thread"])) for g in games.values()]
        ev["tournaments"] = _distinct_tournaments(stems)
        if ev["tournaments"] < MIN_TOURNAMENTS:
            ev["detail"] = "tournaments"
            return fail("below_threshold")
    return True, ev


def search_contradiction(candidate: str, search_items: Iterable[Dict[str, Any]], known_ids: Iterable[str]) -> bool:
    """True if a Showdown game has the candidate playing the target or a known alt (one person, not two)."""
    cid = _ident(candidate)
    known = {_ident(k) for k in known_ids if k}
    for item in search_items:
        ids = [_ident(x) for x in (item.get("players") or [])]
        if len(ids) == 2 and cid in ids and (set(ids) - {cid}) & known:
            return True
    return False
