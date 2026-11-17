"""Policy for automatic (bot) alt discovery. Returns decisions; persistence is the caller's job.

Sources:
  strong  - auto_alts STRONG (A_PERSPECTIVE + B_PAIRING on one cached replay) AND recurrence >= 2
  title   - forum "formerly X" user title, applied only if a Showdown replay search for X returns
            games corroborated by this player's forum pairings
  B-only  - never applied (recorded as status "candidate" for dedupe)

Statuses: applied | pending (could not verify in budget) | candidate (seen, not applied).
"""

import os
import time
from typing import Any, Callable, Dict, Iterable, List, Optional

from alt_titles import title_candidates_for_target
from alt_verify import (
    ALT_VERIFY_BUDGET_S,
    TITLE_MIN_CORROBORATED,
    bounded_replay_search,
    corroborated_replays,
    target_opponent_ids,
)
from auto_alts import discover_auto_alts, is_valid_alt_name
from matcher import strip_clan_tag, to_id

MIN_STRONG_RECURRENCE = 2
MAX_TITLE_CANDIDATES = 2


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
    budget_end = now() + ALT_VERIFY_BUDGET_S
    effective_deadline = budget_end if deadline is None else min(deadline, budget_end)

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
    for cid, info in (auto.get("weak") or {}).items():
        if cid in removed or cid in known or cid in seen:
            continue
        if info.get("reason") == "B_PAIRING only":
            seen.add(cid)
            decisions.append(_decision(info.get("name") or cid, "strong", "candidate",
                                       {"reason": "B_PAIRING only"}))

    # S2: "formerly X" titles
    opponent_ids = target_opponent_ids(posts, known)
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
        res = search(name, format_tier, since_timestamp, deadline=effective_deadline)
        if res.get("skipped"):
            decisions.append(_decision(name, "title", "pending", {**base, "skipped": res.get("reason")}))
            continue
        items = res.get("items") or []
        hits = corroborated_replays(name, items, opponent_ids)
        if len(hits) >= TITLE_MIN_CORROBORATED:
            decisions.append(_decision(name, "title", "applied",
                                       {**base, "corroborated": len(hits), "replay_ids": hits[:5]}, items))
        else:
            decisions.append(_decision(name, "title", "candidate", {**base, "corroborated": 0}))
    return decisions
