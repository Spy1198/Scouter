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

  declared - a post by the target's forum user (or an applied alt / forum alias) with a labelled
            self-declaration ("Player Name: X", alt_declared). It only NOMINATES X: the same local
            forum-linked rule decides, so a declaration alone never applies anything. Below the
            thresholds the decision stays a candidate carrying reject="below_threshold" and its counts,
            which lets reevaluate_candidates take a second look after replay logs were fetched.

Statuses: applied | pending (could not verify in budget) | candidate (seen, not applied).
"""

import os
import time
from typing import Any, Callable, Dict, Iterable, List, Optional

from alt_declared import extract_declared_names
from alt_aliases import MIN_ALIAS_TITLE_POSTS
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
MAX_DECLARED_CANDIDATES = 3  # self-declared names evaluated per run (newest declaration first)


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


def load_thread_titles(db_path: Any) -> Dict[str, str]:
    """{thread_id: title} from a read-only connection; {} when unavailable (R4 is then skipped)."""
    try:
        import sqlite3

        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            return {str(r[0]): r[1] or "" for r in conn.execute("SELECT thread_id, title FROM threads")}
        finally:
            conn.close()
    except Exception:
        return {}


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


def _apply_local_rule(
    name: str,
    source: str,
    base: Dict[str, Any],
    *,
    target: str,
    known: set,
    posts: List[Dict[str, Any]],
    db_or_rows: Any,
    removed: set,
    can_search: Callable[[], bool],
    do_search: Callable[[str], Dict[str, Any]],
    timing: Callable[[], Dict[str, Any]],
    trusted: Optional[set] = None,
    titles: Optional[Dict[Any, str]] = None,
) -> tuple:
    """The local forum-linked rule plus the secondary Showdown contradiction check.

    Returns (decision, evidence). decision is None when the evidence merely falls below the thresholds
    (the caller decides what that means); hard rejects and contradictions give a 'candidate' decision.
    """
    ok, ev = forum_linked_support(name, target, known, posts, db_or_rows, removed,
                                  trusted_ids=trusted, thread_titles=titles)
    if not ok:
        if ev.get("reject") in HARD_REJECTS:
            return _decision(name, "strong" if source == "pairing" else source, "candidate", {**base, **ev}), ev
        return None, ev
    items: List[Dict[str, Any]] = []
    extra: Dict[str, Any] = {}
    if can_search():
        res = do_search(name)  # secondary: may add games or contradict; never blocks
        if res.get("skipped"):
            extra = {"search_skipped": res.get("reason"), **timing()}
        else:
            items = res.get("items") or []
            if search_contradiction(name, items, known):
                return _decision(name, "strong" if source == "pairing" else source, "candidate",
                                 {**base, **ev, "reject": "contradiction"}), ev
    return _decision(name, source, "applied", {**base, **ev, **extra}, items), ev


def reevaluate_candidates(
    target: str,
    candidates: Iterable[Dict[str, Any]],
    forum_posts: Iterable[Dict[str, Any]],
    known_alt_ids: Iterable[str],
    format_tier: str,
    since_timestamp: int = 0,
    *,
    db_or_rows: Any = None,
    deadline: Optional[float] = None,
    removed_ids: Iterable[str] = (),
    search: Callable[..., Dict[str, Any]] = bounded_replay_search,
    now: Callable[[], float] = time.time,
    stats: Optional[Dict[str, Any]] = None,
    untrusted_ids: Iterable[str] = (),
    thread_titles: Optional[Dict[Any, str]] = None,
) -> List[Dict[str, Any]]:
    """Second look at candidates that were below the thresholds on the first pass.

    Meant to run after the replay logs were fetched, when more of them are cached. Local rule only
    (no discover_auto_alts rescan). `stats` is the dict the first discover_alts call filled: its
    budget end and search count are shared, so both passes together stay inside ALT_VERIFY_BUDGET_S and
    ALT_HARD_CAP_S. Returns decisions only for candidates that changed: applied, or hard-rejected.
    A candidate still below the thresholds returns nothing (its stored row is left as it is).
    A newly applied alt carries search_pending=True: its Showdown ladder games are searched from the
    next run on, so they are not in this run's counts.
    """
    _require_replay_source(db_or_rows)
    posts = list(forum_posts or [])
    known = {to_id(strip_clan_tag(k)) for k in known_alt_ids if k} | {to_id(strip_clan_tag(target))}
    removed = {to_id(strip_clan_tag(r)) for r in removed_ids if r}
    trusted = known - {to_id(strip_clan_tag(u)) for u in untrusted_ids if u} | {to_id(strip_clan_tag(target))}
    stats = stats if stats is not None else {}
    budget_end = stats.get("budget_end")
    if budget_end is None:
        budget_end = now() + min(ALT_VERIFY_BUDGET_S, ALT_HARD_CAP_S)
    effective_deadline = budget_end if deadline is None else min(deadline, budget_end)
    started = stats.get("budget_start", now())
    searches = int(stats.get("searches", 0))

    def do_search(name: str) -> Dict[str, Any]:
        nonlocal searches
        searches += 1
        stats["searches"] = searches
        return search(name, format_tier, since_timestamp,
                      deadline=min(effective_deadline, now() + ALT_PER_CANDIDATE_S))

    def timing() -> Dict[str, Any]:
        return {"elapsed_s": round(now() - started, 1), "remaining_s": round(effective_deadline - now(), 1)}

    out: List[Dict[str, Any]] = []
    for cand in candidates:
        name = cand.get("name")
        cid = to_id(strip_clan_tag(name or ""))
        if not cid or cid in removed or cid in known:
            continue
        old = cand.get("evidence") or {}
        base = {k: old[k] for k in ("label", "post_id", "thread_id") if k in old}
        base["reason"] = "self_declared+forum_linked"
        d, _ev = _apply_local_rule(
            name, cand.get("source") or "declared", base,
            target=target, known=known, posts=posts, db_or_rows=db_or_rows, removed=removed,
            can_search=lambda: searches < MAX_SEARCHES and now() < effective_deadline,
            do_search=do_search, timing=timing, trusted=trusted, titles=thread_titles or None,
        )
        if d is None:
            continue
        if d["status"] == "applied":
            d["evidence"]["pass"] = 2
            d["evidence"]["search_pending"] = True
            d["search_items"] = []  # pass two does not feed the Step 2 search cache
        out.append(d)
    return out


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
    stats: Optional[Dict[str, Any]] = None,
    forum_alias_ids: Iterable[str] = (),
    untrusted_ids: Iterable[str] = (),
    thread_titles: Optional[Dict[Any, str]] = None,
) -> List[Dict[str, Any]]:
    _require_replay_source(db_or_rows)
    posts = list(forum_posts or [])
    known ={to_id(strip_clan_tag(k)) for k in known_alt_ids if k} | {to_id(strip_clan_tag(target))}
    removed = {to_id(strip_clan_tag(r)) for r in removed_ids if r}
    # R2: applied bot alts stay "known" (never re-nominated, never an opponent) but do not widen which threads
    # count as involved or which posts count as target-linked: that is how one false alt unlocked the next.
    trusted = (known - {to_id(strip_clan_tag(u)) for u in untrusted_ids if u}) | {to_id(strip_clan_tag(target))}
    thread_title_map = thread_titles if thread_titles is not None else load_thread_titles(db_path)
    decisions: List[Dict[str, Any]] = []
    seen: set = set()

    # S1 + B-only, from the existing diagnostic discovery
    auto = discover_auto_alts(target=target, db_or_rows=db_or_rows,
                              forum_posts=posts, known_alt_ids=sorted(trusted))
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

    if stats is not None:  # lets reevaluate_candidates share this budget (one 60 s allowance for both passes)
        stats.update(budget_start=started, budget_end=effective_deadline, searches=0)

    def do_search(name: str) -> Dict[str, Any]:
        nonlocal searches
        searches += 1
        if stats is not None:
            stats["searches"] = searches
        return search(name, format_tier, since_timestamp,
                      deadline=min(effective_deadline, now() + ALT_PER_CANDIDATE_S))

    opponent_ids = target_opponent_ids(posts, trusted)

    def local_rule(name: str, source: str, base: Dict[str, Any]) -> tuple:
        return _apply_local_rule(
            name, source, base, target=target, known=known, posts=posts, db_or_rows=db_or_rows,
            removed=removed, can_search=lambda: searches < MAX_SEARCHES, do_search=do_search, timing=timing,
            trusted=trusted, titles=thread_title_map or None,
        )

    def local_decision(name: str, source: str, base: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Local forum-linked rule. Returns a final decision, or None to fall through (only when the
        evidence merely falls below the thresholds)."""
        return local_rule(name, source, base)[0]

    # S2: "formerly X" titles, before the self-declared and B-only candidates: a former name is often one of those
    # too, and its own evidence (Smogon's "formerly X" on the player's own posts) must decide it
    paired_ids = {cid for cid, info in (auto.get("weak") or {}).items() if info.get("reason") == "B_PAIRING only"}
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
        d, ev = local_rule(name, "title", {**base, "reason": "title+forum_linked"})
        if d is not None:
            decisions.append(d)
            continue
        if count >= MIN_ALIAS_TITLE_POSTS and cid in paired_ids:
            # a renamed account: Smogon shows "formerly X" on the player's own posts, and X played an opponent the
            # forum paired with this player. (The local rule above already found no contradiction.)
            counts = {k: v for k, v in ev.items() if k not in ("reject", "detail")}
            decisions.append(_decision(name, "title", "applied", {**base, **counts, "reason": "title+pairing"}))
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
    # Self-declared names ("Player Name: X" in the target's own posts): nominated first, and decided by the
    # same local rule as everything else. Below the thresholds they stay candidates (with their counts).
    declared_authors = known | {to_id(strip_clan_tag(a)) for a in forum_alias_ids if a}
    tried_declared = 0
    for entry in extract_declared_names(posts, declared_authors):
        name = entry["name"]
        cid = to_id(strip_clan_tag(name))
        if not cid or cid in removed or cid in known or cid in seen:
            continue
        if not is_valid_alt_name(name, target, known, opponent_ids):
            continue
        if tried_declared >= MAX_DECLARED_CANDIDATES:
            break
        tried_declared += 1
        seen.add(cid)
        base = {"label": entry["label"], "post_id": entry["post_id"], "thread_id": entry["thread_id"]}
        d, ev = local_rule(name, "declared", {**base, "reason": "self_declared+forum_linked"})
        decisions.append(d or _decision(name, "declared", "candidate", {**base, "reason": "self_declared", **ev}))

    # B-only candidates (they already have forum pairing evidence), name order ignoring case
    b_only = []
    for cid, info in (auto.get("weak") or {}).items():
        if cid in removed or cid in known or cid in seen:
            continue
        if info.get("reason") == "B_PAIRING only":
            seen.add(cid)
            b_only.append(info.get("name") or cid)
    for i, name in enumerate(sorted(b_only, key=lambda n: (n.lower(), n))):
        base = {"reason": "B_PAIRING only"}
        d = local_decision(name, "pairing", {"reason": "B_PAIRING+forum_linked"}) if i < MAX_B_CANDIDATES else None
        decisions.append(d or _decision(name, "strong", "candidate", base))

    return decisions
