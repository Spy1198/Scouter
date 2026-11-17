"""Policy for automatic (bot) alt discovery. Returns decisions; persistence is the caller's job.

Sources:
  strong  - auto_alts STRONG (A_PERSPECTIVE + B_PAIRING on one cached replay) AND recurrence >= 2
  title   - forum "formerly X" user title, applied only if a Showdown replay search for X returns
            games corroborated by this player's forum pairings
            Titles first try the local rule below; otherwise this Showdown path.
  pairing - B_PAIRING-only candidate, applied only on the local forum-linked rule
            (alt_forum_evidence.forum_linked_support): >= 3 cached replays linked in the target's forum
            threads, on >= 2 days, in >= 3 threads, against >= 3 opponents, no round-exclusivity or
            contradiction problem. Showdown search is secondary: it can add games or contradict, a
            skipped search never blocks, and it never promotes a candidate that fails the local rule.

Statuses: applied | pending (could not verify in budget) | candidate (seen, not applied).
"""

import os
import time
from typing import Any, Callable, Dict, Iterable, List, Optional

from alt_titles import title_candidates_for_target
from alt_forum_evidence import HARD_REJECTS, forum_linked_support, search_contradiction
from alt_verify import (
    ALT_HARD_CAP_S,
    ALT_PER_CANDIDATE_S,
    ALT_VERIFY_BUDGET_S,
    TITLE_MIN_CORROBORATED,
    bounded_replay_search,
    corroborated_replays,
    target_opponent_ids,
)
from auto_alts import discover_auto_alts, is_valid_alt_name
from matcher import strip_clan_tag, to_id

MIN_STRONG_RECURRENCE = 2
MAX_TITLE_CANDIDATES = 3
MAX_B_CANDIDATES = 3
MAX_SEARCHES = 5  # hard cap on Showdown searches per run (B-only + title)


def _decision(name: str, source: str, status: str, evidence: Dict[str, Any],
              search_items: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    return {
        "name": name,
        "id": to_id(strip_clan_tag(name)),
        "source": source,
        "status": status,
        "evidence": evidence,
        "search_items": search_items or [],
    }


def _require_replay_source(db_or_rows: Any) -> None:
    """auto_alts._get_replay silently returns None for a path, which would make the strong source
    find nothing. Refuse anything that is not a ScoutingDB-like object, a connection, or rows."""
    if db_or_rows is None or isinstance(db_or_rows, (str, bytes, os.PathLike)):
        raise TypeError(
            "discover_alts needs db_or_rows to be a ScoutingDB, sqlite connection, dict or list of "
            f"replay rows, not {type(db_or_rows).__name__}; a path would silently disable the "
            "strong-alt source"
        )
    if not (isinstance(db_or_rows, (dict, list, tuple, set))
            or hasattr(db_or_rows, "get_replay") or hasattr(db_or_rows, "execute")):
        raise TypeError(f"discover_alts: unsupported replay source {type(db_or_rows).__name__}")


def discover_alts(
    target: str,
    db_path: str,
    forum_posts: Iterable[Dict[str, Any]],
    known_alt_ids: Iterable[str],
    format_tier: str,
    since_timestamp: int = 0,
    *,
    db_or_rows: Any = None,
    deadline: Optional[float] = None,
    removed_ids: Iterable[str] = (),
    search: Callable[..., Dict[str, Any]] = bounded_replay_search,
    title_loader: Callable[[str, str], Dict[str, int]] = title_candidates_for_target,
    now: Callable[[], float] = time.time,
) -> List[Dict[str, Any]]:
    _require_replay_source(db_or_rows)
    posts = list(forum_posts or [])
    known ={to_id(strip_clan_tag(k)) for k in known_alt_ids if k} | {to_id(strip_clan_tag(target))}
    removed = {to_id(strip_clan_tag(r)) for r in removed_ids if r}
    decisions: List[Dict[str, Any]] = []
    seen: set = set()

    # S1 + B-only, from the existing diagnostic discovery
    auto = discover_auto_alts(target=target, db_or_rows=db_or_rows,
                              forum_posts=posts, known_alt_ids=sorted(known))
    for cid, info in (auto.get("strong") or {}).items():
        if cid in removed or cid in known or cid in seen:
            continue
        ev = info.get("evidence") or {}
        seen.add(cid)
        applied = int(ev.get("recurrence_count") or 0) >= MIN_STRONG_RECURRENCE
        decisions.append(_decision(info.get("name") or cid, "strong", "applied" if applied else "candidate",
                                   {"signals": info.get("signals"), **ev}))
    # The budget clock starts only now: discover_auto_alts scans every post and replay and must not
    # eat into the verification budget (it used to, which skipped searches with "deadline").
    started = now()
    budget_end = started + min(ALT_VERIFY_BUDGET_S, ALT_HARD_CAP_S)
    effective_deadline = budget_end if deadline is None else min(deadline, budget_end)
    searches = 0

    def timing() -> Dict[str, Any]:
        return {"elapsed_s": round(now() - started, 1),
                "remaining_s": round(effective_deadline - now(), 1)}

    def do_search(name: str) -> Dict[str, Any]:
        nonlocal searches
        searches += 1
        return search(name, format_tier, since_timestamp,
                      deadline=min(effective_deadline, now() + ALT_PER_CANDIDATE_S))

    opponent_ids = target_opponent_ids(posts, known)

    def local_decision(name: str, source: str, base: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Local forum-linked rule. Returns a final decision, or None to fall through (only when the
        evidence merely falls below the thresholds)."""
        ok, ev = forum_linked_support(name, target, known, posts, db_or_rows, removed)
        if not ok:
            if ev.get("reject") in HARD_REJECTS:
                return _decision(name, "strong" if source == "pairing" else source, "candidate", {**base, **ev})
            return None
        items: List[Dict[str, Any]] = []
        extra: Dict[str, Any] = {}
        if searches < MAX_SEARCHES:
            res = do_search(name)  # secondary: may add games or contradict; never blocks
            if res.get("skipped"):
                extra = {"search_skipped": res.get("reason"), **timing()}
            else:
                items = res.get("items") or []
                if search_contradiction(name, items, known):
                    return _decision(name, "strong" if source == "pairing" else source, "candidate",
                                     {**base, **ev, "reject": "contradiction"})
        return _decision(name, source, "applied", {**base, **ev, **extra}, items)

    # B-only candidates: checked first (they already have forum pairing evidence), name order
    b_only = []
    for cid, info in (auto.get("weak") or {}).items():
        if cid in removed or cid in known or cid in seen:
            continue
        if info.get("reason") == "B_PAIRING only":
            seen.add(cid)
            b_only.append(info.get("name") or cid)
    for i, name in enumerate(sorted(b_only)):
        base = {"reason": "B_PAIRING only"}
        d = local_decision(name, "pairing", {"reason": "B_PAIRING+forum_linked"}) if i < MAX_B_CANDIDATES else None
        decisions.append(d or _decision(name, "strong", "candidate", base))

    # S2: "formerly X" titles
    try:
        titles = title_loader(db_path, target)
    except Exception:
        titles = {}
    tried = 0
    for name, count in sorted(titles.items(), key=lambda kv: (-kv[1], kv[0])):
        cid = to_id(strip_clan_tag(name))
        if not cid or cid in removed or cid in seen:
            continue
        if not is_valid_alt_name(name, target, known, opponent_ids):
            continue
        if tried >= MAX_TITLE_CANDIDATES:
            break
        tried += 1
        seen.add(cid)
        base = {"title_posts": count}
        d = local_decision(name, "title", {**base, "reason": "title+forum_linked"})
        if d is not None:
            decisions.append(d)
            continue
        if searches >= MAX_SEARCHES:
            break
        res = do_search(name)
        if res.get("skipped"):
            decisions.append(_decision(name, "title", "pending",
                                       {**base, "skipped": res.get("reason"), **timing()}))
            continue
        items = res.get("items") or []
        hits = corroborated_replays(name, items, opponent_ids)
        if len(hits) >= TITLE_MIN_CORROBORATED:
            decisions.append(_decision(name, "title", "applied",
                                       {**base, "corroborated": len(hits), "replay_ids": hits[:5]}, items))
        else:
            decisions.append(_decision(name, "title", "candidate", {**base, "corroborated": 0}))
    return decisions
