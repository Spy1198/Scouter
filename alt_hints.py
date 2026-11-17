"""Display-only "Probable alt" hint for Unconfirmed rows. Never applies an alt, never writes anywhere.

A row gets the hint only when the target (or a forum alias) linked the replay in a thread whose pairing
text pairs the target against one of the two players, and the other player X is not registered in that
thread's pairing text in a match against anyone else. X must qualify in exactly one thread (two or more
threads are the business of the normal discovery rules). Only the row's why_not_counted text changes.
"""

from typing import Any, Dict, Iterable, List, Set, Tuple

from auto_alts import is_valid_alt_name
from matcher import NAME_MISMATCH_REASON, extract_pairings_from_text, strip_clan_tag, to_id


def _ident(name: Any) -> str:
    return to_id(strip_clan_tag(str(name or "")))


def probable_alt_hints(
    unconfirmed: List[Dict[str, Any]],
    posts_by_id: Dict[Any, Dict[str, Any]],
    posts: Iterable[Dict[str, Any]],
    target: str,
    known_ids: Iterable[str],
    alias_ids: Iterable[str] = (),
    removed_ids: Iterable[str] = (),
) -> int:
    """Appends the hint to qualifying rows in place; returns how many rows were changed."""
    known = {_ident(k) for k in known_ids if k} | {_ident(target)}
    known.discard("")
    aliases = {_ident(a) for a in alias_ids if a}
    me = known | aliases
    removed = {_ident(r) for r in removed_ids if r}

    pairs_by_thread: Dict[str, List[Tuple[Set[str], Set[str]]]] = {}
    for p in posts:
        text = str(p.get("text_raw") or p.get("content") or "")
        if not text:
            continue
        for a, b, _ in extract_pairings_from_text(text):
            pairs_by_thread.setdefault(str(p.get("thread_id") or ""), []).append(
                ({_ident(x) for x in a} - {""}, {_ident(x) for x in b} - {""}))

    found: Dict[str, Dict[str, Any]] = {}  # X id -> {"name", "threads", "rows"}
    for row in unconfirmed:
        if row.get("why_not_counted") != NAME_MISMATCH_REASON:
            continue
        players = row.get("players") or []
        if len(players) != 2:
            continue
        post = posts_by_id.get(str(row.get("post_id"))) or posts_by_id.get(row.get("post_id"))
        if not post or _ident(post.get("author")) not in me:
            continue
        tid = str(row.get("thread_id") or post.get("thread_id") or "")
        pairs = pairs_by_thread.get(tid, [])
        opponents: Set[str] = set()
        for a, b in pairs:
            if a & me and not b & me:
                opponents |= b
            elif b & me and not a & me:
                opponents |= a
        ids = [_ident(x) for x in players]
        hits = [i for i in ids if i in opponents]
        if len(hits) != 1 or ids[0] == ids[1]:
            continue
        xi = 1 - ids.index(hits[0])
        x_id, x_name = ids[xi], str(players[xi]).strip()
        if not x_id or x_id in me or x_id in removed or not is_valid_alt_name(x_name, target, known, ()):
            continue
        # X is registered in this thread's pairing text against someone else: a real third-party match
        if any((x_id in a and (b - me)) or (x_id in b and (a - me)) for a, b in pairs):
            continue
        entry = found.setdefault(x_id, {"name": x_name, "threads": set(), "rows": []})
        entry["threads"].add(tid)
        entry["rows"].append(row)

    changed = 0
    for entry in found.values():
        if len(entry["threads"]) != 1:
            continue
        for row in entry["rows"]:
            row["why_not_counted"] = (
                f"{row['why_not_counted']}. Probable alt: {entry['name']} (forum pairing evidence, 1 thread)")
            changed += 1
    return changed
