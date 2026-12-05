"""Who owns an alt name that is stored in player_alts: decides, per scouted player, which other names must never be
merged into them, and finds names stored under 2+ primaries. Read-only (takes an open sqlite3 connection)."""

import json
import re
import sqlite3
from typing import Any, Dict, List, Optional, Set

from matcher import to_id
from usage_threads import USAGE_THREAD_IDS_SQL, register as register_skip_rule

# A line of the primary's own post that names the alt next to one of these words declares it as their account.
_DECLARES = re.compile(r"username|\bps\b|showdown|\balt\b|account|\bign\b|\bname\s*:|playing as", re.IGNORECASE)


def _own_post_declares(conn: sqlite3.Connection, primary: str, alt_name: str) -> Optional[str]:
    """post_id of a post by `primary` with a declaring line that names `alt_name`, else None."""
    needle = (alt_name or "").lower()
    if not needle:
        return None
    try:
        register_skip_rule(conn)
        rows = conn.execute(
            "SELECT post_id, text_raw FROM posts WHERE author = ? COLLATE NOCASE AND instr(lower(text_raw), ?) > 0 "
            "AND thread_id NOT IN (" + USAGE_THREAD_IDS_SQL + ")",
            (primary, needle)).fetchall()
    except sqlite3.Error:
        return None
    for r in rows:
        for line in re.split(r"[\r\n]+", r[1] or ""):
            if needle in line.lower() and _DECLARES.search(line):
                return r[0]
    return None


def _bot_candidate(conn: sqlite3.Connection, primary: str, alt_name: str) -> Optional[str]:
    """Reason string of a title/forum-linked (or self-declared with games) bot_alts candidate of `primary`."""
    try:
        rows = conn.execute("SELECT source, evidence FROM bot_alts WHERE player = ? COLLATE NOCASE AND alt_id = ?",
                            (primary, to_id(alt_name))).fetchall()
    except sqlite3.Error:
        return None
    for r in rows:
        try:
            ev = json.loads(r[1] or "{}")
        except ValueError:
            ev = {}
        reason = str(ev.get("reason") or "")
        if (r[0] == "title" and "forum_linked" in reason) or (r[0] == "declared" and (ev.get("games") or 0) > 0):
            return reason or r[0]
    return None


def evidence_for(conn: sqlite3.Connection, primary: str, alt_name: str) -> Dict[str, Any]:
    """Own evidence that `primary` owns `alt_name`: {"post": id} and/or {"bot": reason}; empty when none."""
    out: Dict[str, Any] = {}
    post = _own_post_declares(conn, primary, alt_name)
    if post:
        out["post"] = post
    bot = _bot_candidate(conn, primary, alt_name)
    if bot:
        out["bot"] = bot
    return out


def _stored(conn: sqlite3.Connection):
    """(primaries {id: name}, by_alt {alt_id: {primary_name: alt_display}}). Self rows only mark a primary."""
    primaries: Dict[str, str] = {}
    by_alt: Dict[str, Dict[str, str]] = {}
    for p, a in conn.execute("SELECT primary_name, alt_name FROM player_alts").fetchall():
        pid, aid = to_id(p), to_id(a)
        if not pid:
            continue
        primaries[pid] = p
        if aid and aid != pid:
            by_alt.setdefault(aid, {})[p] = a
    return primaries, by_alt


def shared_alt_audit(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    """Every alt name stored under 2+ primaries, with each primary's own evidence and the verdict."""
    _, by_alt = _stored(conn)
    out = []
    for aid, owners in sorted(by_alt.items()):
        if len(owners) < 2:
            continue
        ev = {p: evidence_for(conn, p, name) for p, name in owners.items()}
        with_ev = [p for p, e in ev.items() if e]
        out.append({"alt_id": aid, "name": next(iter(owners.values())), "primaries": sorted(owners), "evidence": ev,
                    "verdict": f"owned by {with_ev[0]}" if len(with_ev) == 1 else "CONFLICT"})
    return out


def ownership_for(conn: sqlite3.Connection, target: str) -> Dict[str, Any]:
    """{"protected": {alt_id: reason}, "conflicts": [..]}: names that must not be merged into `target`.

    - another scouted player's own name: always protected;
    - a name stored only under other players' rows: protected (stored under their row);
    - a name stored under the target AND others: kept only if the target alone has own evidence; owned by
      another primary -> protected; no/both evidence -> CONFLICT, skipped for all and listed.
    """
    tid = to_id(target)
    primaries, by_alt = _stored(conn)
    protected: Dict[str, str] = {pid: "another scouted player" for pid in primaries if pid != tid}
    conflicts: List[Dict[str, Any]] = []
    for aid, owners in by_alt.items():
        if aid == tid or aid in protected:
            continue
        ids = {to_id(p): p for p in owners}
        others = sorted(p for i, p in ids.items() if i != tid)
        if tid not in ids:
            protected[aid] = f"stored under another player's row ({', '.join(others)})"
            continue
        if not others:
            continue
        with_ev = [i for i, p in ids.items() if evidence_for(conn, p, owners[p])]
        if with_ev == [tid]:
            continue  # the target alone has its own evidence: keep, even though others store it too
        if len(with_ev) == 1:
            protected[aid] = f"owned by {ids[with_ev[0]]} (also stored under another player's row)"
        else:
            reason = f"conflict: stored under {', '.join(sorted(ids.values()))} with " + (
                "evidence for several" if with_ev else "no own evidence for any") + "; skipped for all"
            protected[aid] = reason
            conflicts.append({"id": aid, "name": next(iter(owners.values())), "primaries": sorted(ids.values()),
                              "reason": reason})
    return {"protected": protected, "conflicts": sorted(conflicts, key=lambda c: c["id"])}
