"""Alts from forum match pairings.

A candidate is a Showdown name that, in at least one thread, has a replay against X where that thread's pairing says
"target vs X". It is PROMOTED when at least one thread reads cleanly (X is paired with the target and nobody else,
alt_override.reading) and the pairing data holds nothing against it: the name is not an entrant of its own in any
thread, it does not play the target, no other entrant's pairing claims it, and no other player owns it (and the user
did not exclude or remove it). The others are only listed. Team overlap with the target's other games is reported for information and decides nothing.

Cached data only, nothing is stored (checked again on every run), usage-stats and roundup threads are never read.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, Iterable, List, Optional, Set

from alt_aliases import forum_alias_ids
from alt_override import CLAIMED, SEVERAL, entrants, judge_thread, match_ids, pairing_sides, name_ids, poster_posts, reading, thread_replays, widen
from auto_alts import is_valid_alt_name
from matcher import extract_pairings_from_text, normalize_format, strip_clan_tag, to_id
from team_reveals import extract_reveals, family

LABEL = "inferred (forum pairing)"
POSTER_LABEL = "inferred (poster and result)"
PROBABLE_LABEL = "probable alt (unconfirmed)"
_LOSERS_ONLY = re.compile(r"\bloser'?s?\W*only\b", re.I)
_SUB = re.compile(r"\bsub(?:bing|bed|s)?\b", re.I)


def _team(entries: Iterable[Any]) -> frozenset:
    """Species of a previewed team. "seen_only" entries (no team preview) are not a team to compare."""
    return frozenset(family(e.get("species", "")) for e in entries or []
                     if isinstance(e, dict) and e.get("species") and not e.get("seen_only"))


def overlap(candidate_teams: Iterable[frozenset], target_teams: Iterable[frozenset]) -> Dict[str, Optional[int]]:
    """For information only. best: the most species any pair shares; teams4: target teams sharing >= 4. None when
    there is nothing to compare (no teams read from the name's logs, or none of the target's)."""
    candidate_teams = [c for c in candidate_teams if c]
    targets = {t for t in target_teams if t}
    if not candidate_teams or not targets:
        return {"best": None, "teams4": None}
    shared = [max(len(t & c) for c in candidate_teams) for t in targets]
    return {"best": max(shared), "teams4": sum(n >= 4 for n in shared)}


def _log_teams(db: Any, rid: str, cid: str) -> Optional[frozenset]:
    data = (db.get_replay(rid) or {}).get("log_data")
    text = data.get("log") if isinstance(data, dict) else data
    reveals = extract_reveals(text) if isinstance(text, str) else None
    for side, name in (reveals or {}).get("players", {}).items():
        if cid in name_ids(name):
            return _team(reveals[side])
    return None


def find_candidates(db: Any, target: str, confirmed: List[Dict[str, Any]], known_ids: Iterable[str],
                    protected: Dict[str, str], skip: Dict[str, str], format_tier: str,
                    since_timestamp: int = 0) -> List[Dict[str, Any]]:
    """One row per candidate, promoted first. known_ids: names already counted (never candidates).

    protected: names the ownership guard refuses; skip: {id: reason} the user ruled out (excluded / removed).
    "never" is set on a row that must not be counted even on request, with the reason in "why"."""
    target_id = to_id(target)
    known = {to_id(k) for k in known_ids} | {target_id}
    aliases = forum_alias_ids(db, target, {target_id})
    anchors = {target_id} | set(aliases)
    mine = known | anchors
    target_teams = [_team(m.get("target_team")) for m in confirmed]
    fmt = normalize_format(format_tier)
    with db.get_connection() as conn:
        linked = thread_replays(conn)
        replays = {}
        winners: Dict[str, str] = {}
        for rid, replay_format, uploaded, players, winner in conn.execute(
                "SELECT id, format, uploadtime, players, winner FROM replays WHERE players IS NOT NULL").fetchall():
            if normalize_format(replay_format or "") != fmt or (uploaded or 0) < since_timestamp:
                continue
            try:
                pair = json.loads(players)
            except (TypeError, ValueError):
                continue
            if len(pair) == 2:
                replays[rid] = pair
                winners[rid] = winner or ""
        posts_with_replays = poster_posts(conn)
        others_applied = {alt for player, alt, status in
                          conn.execute("SELECT player, alt_id, status FROM bot_alts").fetchall()
                          if status == "applied" and to_id(player) != target_id}

    cache: Dict[str, List[tuple]] = {}

    def pairings(tid: str) -> List[tuple]:
        if tid not in cache:
            cache[tid] = [p for post in db.get_posts_for_thread(tid)
                          for p in extract_pairings_from_text(post.get("text_raw") or post.get("content") or "")]
        return cache[tid]

    side_cache: Dict[str, list] = {}

    def sides_of(tid: str) -> list:
        if tid not in side_cache:
            side_cache[tid] = pairing_sides(pairings(tid))
        return side_cache[tid]

    subs: Dict[str, Set[str]] = {}

    def subbed_for(tid: str) -> Set[str]:
        """Ids the target's own posts in this thread say the target subbed in for ("subbing myself > Gesuw")."""
        if tid not in subs:
            out: Set[str] = set()
            for post in db.get_posts_for_thread(tid):
                text = str(post.get("text_raw") or post.get("content") or "")
                if widen({to_id(post.get("author") or "")}) & widen(anchors) and _SUB.search(text):
                    flat = to_id(text)
                    for a, b in sides_of(tid):
                        out |= {x for x in a | b if len(x) >= 3 and x in flat and not {x} & widen(anchors)}
            subs[tid] = out
        return subs[tid]

    # threads whose text names the target, to avoid parsing every thread
    names = sorted({target.lower()} | anchors | {str(v).lower() for v in aliases.values()})
    with db.get_connection() as conn:
        mentioned = {row[0] for row in conn.execute(
            "SELECT DISTINCT thread_id FROM posts WHERE " + " OR ".join(["instr(lower(text_raw), ?) > 0"] * len(names)),
            names).fetchall()}

    wide = widen(anchors)
    found: Dict[str, str] = {}
    for tid in sorted(mentioned & set(linked)):
        opponents: Set[str] = set()
        for a, b, _ in pairings(tid):
            a, b = widen({to_id(x) for x in a}), widen({to_id(x) for x in b})
            opponents |= b if a & wide else set()
            opponents |= a if b & wide else set()
        opponents -= wide | {""}
        for rid in sorted(linked[tid]):
            players = replays.get(rid)
            if not players or sum(bool(match_ids(p) & opponents) for p in players) != 1:
                continue
            name = next(str(p).strip() for p in players if not match_ids(p) & opponents)
            cid = to_id(strip_clan_tag(name))
            if cid and not name_ids(name) & mine and is_valid_alt_name(name, target, known, ()):
                found.setdefault(cid, name)

    # Fallback link: a replay posted by the target, or by the opponent the thread pairs with the target (and with
    # nobody else). The poster is the winner (the loser in a "Losers Only" thread): the target's Showdown name is the
    # poster's side when the target posted, the other side when the opponent posted. A replay the post only quotes
    # is not the poster's (poster_posts). Skipped when the post's replays disagree on that side.
    posted: Dict[str, Dict[str, Set[str]]] = {}
    for tid, title, author, rids in posts_with_replays:
        author_ids = widen({to_id(author)}) - {""}
        by_target = bool(author_ids & wide)
        if not by_target and (tid not in mentioned or not author_ids):
            continue
        thread_sides = sides_of(tid)
        if by_target:
            if not any((a | b) & wide for a, b in thread_sides):
                continue
        else:
            partners = [across for a, b in thread_sides for own, across in ((a, b), (b, a)) if own & author_ids]
            replaced = subbed_for(tid)
            if not partners or not any(p & wide for p in partners) \
                    or not all(p & wide or p & replaced for p in partners):
                continue
        sides = []
        for rid in rids:
            pair, win = replays.get(rid), winners.get(rid) or ""
            if not pair or not win or sum(to_id(win) == to_id(p) for p in pair) != 1:
                continue
            poster_won = not _LOSERS_ONLY.search(title)
            target_won = poster_won if by_target else not poster_won
            sides.append((rid, next(p for p in pair if (to_id(p) == to_id(win)) == target_won)))
        if len({frozenset(widen(name_ids(n))) for _, n in sides}) != 1:
            continue
        name = str(sides[0][1]).strip()
        cid = to_id(strip_clan_tag(name))
        if cid and not widen(name_ids(name)) & widen(mine) and is_valid_alt_name(name, target, known, ()):
            found.setdefault(cid, name)
            posted.setdefault(cid, {}).setdefault(tid, set()).update(rid for rid, _ in sides)

    where: Dict[str, Dict[str, List[tuple]]] = {cid: {} for cid in found}   # id -> thread -> [(replay, opponent ids)]
    for tid, rids in linked.items():
        for rid in sorted(rids):                   # every format and date: another entrant's claim counts too
            players = (db.get_replay_meta(rid) or {}).get("players") or []
            if len(players) != 2:
                continue
            for me, other in (players, players[::-1]):
                for cid in name_ids(me) & set(where):
                    where[cid].setdefault(tid, []).append((rid, match_ids(other)))

    paired = entrants(db, found)
    rows = []
    for cid, name in found.items():
        games, versus_target = [], False
        for rid, players in replays.items():
            for me, other in (players, players[::-1]):
                if cid in name_ids(me):
                    games.append(rid)
                    versus_target |= bool(name_ids(other) & mine)
        threads, clean_threads, evidence, pairing, poster_clean = 0, 0, [], [], 0
        conflicts = ["paired as its own entrant"] if cid in paired else []
        unreadable = 0
        for tid, played in where[cid].items():
            _, conflict, unclear = judge_thread(cid, anchors, [opp for _, opp in played], pairings(tid))
            conflicts += [conflict] if conflict else []
            unreadable += unclear
            sides = pairing_sides(pairings(tid))
            clean = [rid for rid, opp in played if rid in replays and reading(opp, anchors, sides) == "target"]
            clean_threads += bool(clean)
            evidence += clean
            # the numbers shown for every row, whatever the verdict: replays whose opponent the thread pairs
            # with the target (other entrants in the thread do not matter here)
            opponents = {x for a, b in sides for own, across in ((a, b), (b, a)) if own & wide for x in across}
            found_here = [rid for rid, opp in played if rid in replays and opp & opponents]
            if tid in posted.get(cid, {}) and not any(reading(opp, anchors, sides) == "several" for _, opp in played):
                poster_clean += 1
                found_here = sorted(set(found_here) | (posted[cid][tid] & set(replays)))
            threads += bool(found_here)
            pairing += found_here
        if not clean_threads and not poster_clean and not unreadable:
            continue
        teams = [t for t in (_log_teams(db, rid, cid) for rid in sorted(set(pairing))) if t]
        score = overlap(teams, target_teams)
        never = skip.get(cid, "")
        if not never and cid in protected:
            never = protected[cid]
        if not never and cid in others_applied:
            never = "another player's alt"
        if not never and (versus_target or "plays against the target" in conflicts):
            never = "plays against the target"
        why = never or next((c for c in conflicts if c != CLAIMED), "") or (CLAIMED if conflicts else "") \
            or ("" if clean_threads or poster_clean else SEVERAL)
        rows.append({"id": cid, "name": name, "games": len(games), "threads": threads,
                     "clean_threads": clean_threads, "evidence": len(set(pairing)), "promoted": not why, "label": LABEL if clean_threads else POSTER_LABEL, "why": why, "never": bool(never), **score})
    return sorted(rows, key=lambda r: (not r["promoted"], -(r["best"] or 0), -r["games"], r["name"].lower()))
