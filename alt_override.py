"""When forum pairings may override the "another scouted player" guard (alt_ownership).

A name that was once scouted by itself is protected from being merged into anyone. If that record holds nothing but
the name, and the forum's own pairings put the name where the target should be, it was only an earlier scout of the
target's alt. All of these must hold:

1. the other record is a bare self-row: no alts, no bot_alts rows, no forum alias, no forum posts under that name
   (nothing else is stored per player, so there is nothing else to check);
2. in at least MIN_THREADS threads a replay linked there has the name against a player the thread pairs with the
   target (or the target's forum alias), and no thread contradicts it: the name is never paired as an entrant itself,
   never plays the target, and never plays someone the thread pairs only with other people;
3. no other player already has the name as an alt.

Nothing is stored: the evidence is checked again on every run. Usage-stats and roundup threads are never read. A
manual alt (--alt), --exclude-alt and a removed bot alt all take precedence. Reads the local DB only.
"""
from __future__ import annotations

import json
from typing import Any, Dict, Iterable, List, Optional, Set

import usage_threads
from alt_aliases import forum_alias_ids
from matcher import extract_pairings_from_text, extract_replay_id, strip_clan_tag, to_id

MIN_THREADS = 2
LABEL = "inferred (guard override)"
GUARD_REASON = "another scouted player"      # the only protection this may override


def name_ids(name: Any) -> Set[str]:
    return {to_id(name), to_id(strip_clan_tag(str(name or "")))} - {""}


def _bare_name(db: Any, conn: Any, cid: str, target_id: str) -> Optional[str]:
    """The record's name when it is only a self-row and nobody else has the name as an alt; else None."""
    name = None
    for primary, alt in conn.execute("SELECT primary_name, alt_name FROM player_alts").fetchall():
        pid, aid = to_id(primary), to_id(alt)
        if pid == cid:
            if aid != cid:
                return None                                      # it has alts of its own
            name = alt
        elif aid == cid and pid != target_id:
            return None                                          # already another player's alt
    if name is None:
        return None
    for player, alt_id, status in conn.execute("SELECT player, alt_id, status FROM bot_alts").fetchall():
        if status == "removed":
            continue
        if to_id(player) == cid:
            return None                                          # alts or forum names found for it
        if alt_id == cid and status == "applied" and to_id(player) != target_id:
            return None
    if any(to_id(row[0]) == cid for row in conn.execute("SELECT DISTINCT author FROM posts").fetchall()):
        return None                                              # it is a forum account of its own
    if forum_alias_ids(db, name, {cid}):
        return None
    return name


def thread_replays(conn: Any) -> Dict[str, Set[str]]:
    usage_threads.register(conn)
    out: Dict[str, Set[str]] = {}
    for tid, links in conn.execute(
            "SELECT thread_id, replay_links FROM posts WHERE replay_links LIKE '%replay%' AND thread_id NOT IN ("
            + usage_threads.USAGE_THREAD_IDS_SQL + ")").fetchall():
        try:
            found = json.loads(links)
        except (TypeError, ValueError):
            continue
        out.setdefault(tid, set()).update(filter(None, (extract_replay_id(link) for link in found)))
    return out


def entrants(db: Any, names: Dict[str, str]) -> Set[str]:
    """Which of {id: name} some thread pairs as an entrant of its own, whether or not a replay of theirs is there."""
    if not names:
        return set()
    needles = sorted({n.lower() for n in names.values()} | set(names))
    with db.get_connection() as conn:
        usage_threads.register(conn)
        tids = [row[0] for row in conn.execute(
            "SELECT DISTINCT thread_id FROM posts WHERE (" + " OR ".join(["instr(lower(text_raw), ?) > 0"] * len(needles))
            + ") AND thread_id NOT IN (" + usage_threads.USAGE_THREAD_IDS_SQL + ")", needles).fetchall()]
    found: Set[str] = set()
    for tid in tids:
        for post in db.get_posts_for_thread(tid):
            for a, b, _ in extract_pairings_from_text(post.get("text_raw") or post.get("content") or ""):
                found |= {to_id(c) for c in [*a, *b]} & set(names)
        if len(found) == len(names):
            break
    return found


def judge_thread(cid: str, target_ids: Set[str], games: List[Set[str]], pairings: List[tuple]) -> tuple:
    """One thread: (supporting games, contradiction or ""). games: the opponent's ids in each replay the name played."""
    sides = [({to_id(c) for c in a}, {to_id(c) for c in b}) for a, b, _ in pairings]
    conflict = "paired as its own entrant" if any(cid in a or cid in b for a, b in sides) else ""
    supports = 0
    for opponent in games:
        if opponent & target_ids:
            conflict = "plays against the target"
        elif any((a & target_ids and b & opponent) or (b & target_ids and a & opponent) for a, b in sides):
            supports += 1
        elif any(a & opponent or b & opponent for a, b in sides):
            conflict = conflict or "its opponent is paired only with other people"
    return supports, conflict


def guard_overrides(db: Any, target: str, protected: Dict[str, str],
                    skip_ids: Iterable[str] = ()) -> Dict[str, Dict[str, Any]]:
    """{alt id: {"name", "threads"}}: protected names the forum pairings show to be the target's."""
    target_id = to_id(target)
    skip = set(skip_ids) | {r["alt_id"] for r in db.get_bot_alts(target, "removed")}
    wanted = {cid for cid, why in protected.items() if why == GUARD_REASON and cid not in skip}
    if not wanted:
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    with db.get_connection() as conn:
        # which wanted names played a replay linked in a thread, and against whom
        played: Dict[str, Dict[str, List[Set[str]]]] = {}
        for tid, rids in thread_replays(conn).items():
            for rid in sorted(rids):
                players = (db.get_replay_meta(rid) or {}).get("players") or []
                if len(players) != 2:
                    continue
                for me, other in (players, players[::-1]):
                    for cid in name_ids(me) & wanted:
                        played.setdefault(cid, {}).setdefault(tid, []).append(name_ids(other))
        played = {cid: threads for cid, threads in played.items() if len(threads) >= MIN_THREADS}
        if not played:
            return {}
        target_ids = {target_id} | set(forum_alias_ids(db, target, {target_id}))
        pairings: Dict[str, List[tuple]] = {}
        for cid, threads in sorted(played.items()):
            verdicts = []
            for tid, games in threads.items():
                if tid not in pairings:
                    pairings[tid] = [p for post in db.get_posts_for_thread(tid)
                                     for p in extract_pairings_from_text(post.get("text_raw") or post.get("content") or "")]
                verdicts.append(judge_thread(cid, target_ids, games, pairings[tid]))
            if any(conflict for _, conflict in verdicts) or sum(bool(n) for n, _ in verdicts) < MIN_THREADS:
                continue
            name = _bare_name(db, conn, cid, target_id)
            if name and not entrants(db, {cid: name}):
                out[cid] = {"name": name, "threads": sum(bool(n) for n, _ in verdicts)}
    return out
