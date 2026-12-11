"""When forum pairings may override the "another scouted player" guard (alt_ownership).

A name that was once scouted by itself is protected from being merged into anyone. If that record holds nothing but
the name, and the forum's own pairings put the name where the target should be, it was only an earlier scout of the
target's alt. All of these must hold:

1. the other record is a bare self-row: no alts, no bot_alts rows, no forum alias, no forum posts under that name
   (nothing else is stored per player, so there is nothing else to check);
2. the forum pairing rule: in at least one thread a replay linked there has the name against a player whom that
   thread pairs with the target (or the target's forum alias) and with nobody else; the name is not paired as an
   entrant itself in any thread (look-alike spellings included), it never plays the target, and no other entrant's
   pairing puts it in their place by the same reading. A player paired with several entrants in one thread (a thread
   holding many weeks or a team tour) says nothing about whom a replay was against;
3. no other player already has the name as an alt.

The target's former forum name (a "formerly X" title on enough of its posts) is the one exception to 1 and to "not
paired as an entrant": before the rename the target posted and was paired under it. It still needs a thread whose
pairing puts it in the target's place, no game against the target, and no other player holding it as an alt.

Nothing is stored: the evidence is checked again on every run. Usage-stats and roundup threads are never read. A
manual alt (--alt), --exclude-alt and a removed bot alt all take precedence. Reads the local DB only.
"""
from __future__ import annotations

import re
import json
import unicodedata
from typing import Any, Dict, Iterable, List, Optional, Set

import usage_threads
from alt_aliases import forum_alias_ids
from matcher import extract_pairings_from_text, extract_replay_id, strip_clan_tag, to_id

MIN_THREADS = 1
LABEL = "inferred (guard override)"
FORMER_LABEL = "former forum name"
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


def _former_name(conn: Any, cid: str, target_id: str) -> Optional[str]:
    """The target's former forum name (its "formerly X" title): the record's name when it holds nothing but itself
    and nobody else has it as an alt. Forum posts and pairings under that name are the target's own, before the
    rename, so they are not checked."""
    name = None
    for primary, alt in conn.execute("SELECT primary_name, alt_name FROM player_alts").fetchall():
        pid, aid = to_id(primary), to_id(alt)
        if pid == cid:
            if aid != cid:
                return None
            name = alt
        elif aid == cid and pid != target_id:
            return None
    for player, alt_id, status in conn.execute("SELECT player, alt_id, status FROM bot_alts").fetchall():
        if status != "applied":
            continue                                             # an unconfirmed candidate holds nothing
        if to_id(player) == cid or (alt_id == cid and to_id(player) != target_id):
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


_BB_QUOTE = re.compile(r"\[quote[^\]]*\].*?\[/quote\]", re.IGNORECASE | re.DOTALL)


def own_text(text: str) -> str:
    """A post without the parts it quotes: the rules of auto_alts.strip_quotes (BBCode quotes, "X said: ... Click to
    expand...", a plain "X said:" line and the lines under it up to a blank line), in one pass: its regular
    expressions take seconds on long posts, and every post with a replay is checked."""
    prev = None
    while prev != text:
        prev, text = text, _BB_QUOTE.sub(" ", text)
    low, out, pos = text.lower(), [], 0
    while True:
        at = low.find(" said:", pos)
        if at < 0:
            break
        start = max(text.rfind("\n", pos, at), text.rfind("\r", pos, at)) + 1
        start = max(start, pos)
        if not text[start:at].strip():               # no name before "said:"
            out.append(text[pos:at + 6])
            pos = at + 6
            continue
        out.append(text[pos:start] + " ")
        end = low.find("click to expand", at + 6)
        if end >= 0:                                 # "X said: ... Click to expand..."
            pos = end + len("click to expand")
            pos += 3 if text.startswith("...", pos) else 0
            continue
        eol = low.find("\n", at)
        eol = len(text) if eol < 0 else eol
        if text[at + 6:eol].strip():                 # "X said: text" on one line
            pos = eol
            continue
        nxt = eol + 1                                # "X said:" then its lines, up to a blank line
        while nxt < len(text):
            stop = low.find("\n", nxt)
            stop = len(text) if stop < 0 else stop
            if not text[nxt:stop].strip():
                break
            nxt = stop + 1
        pos = min(nxt, len(text))
    out.append(text[pos:])
    return "".join(out)


def poster_posts(conn: Any) -> List[tuple]:
    """(thread id, thread title, author, [replay ids]) for every post that links a replay. A replay the post only
    quotes from someone else's post ("X said: won gg <link>") is not the author's: it is left out."""
    usage_threads.register(conn)
    out = []
    for tid, title, author, links, content in conn.execute(
            "SELECT p.thread_id, t.title, p.author, p.replay_links, p.content FROM posts p"
            " LEFT JOIN threads t ON t.thread_id = p.thread_id"
            " WHERE p.replay_links LIKE '%replay%' AND p.thread_id NOT IN (" + usage_threads.USAGE_THREAD_IDS_SQL + ")").fetchall():
        try:
            rids = [r for r in (extract_replay_id(link) for link in json.loads(links)) if r]
        except (TypeError, ValueError):
            continue
        text = content or ""
        if "said:" in text.lower() or "[quote" in text.lower():
            own = own_text(text)
            rids = [r for r in rids if r in own or r not in text]  # a link the text does not show cannot be judged
        if rids:
            out.append((tid, title or "", author or "", rids))
    return out


_LOOKALIKE = str.maketrans({"0": "o", "3": "e", "4": "a", "5": "s", "@": "a", "$": "s", "1": "i", "l": "i", "|": "i"})


def lookalike_forms(name: Any) -> Set[str]:
    """The spelling a name stands for: NFKC, casefold, look-alike characters as letters (0 is o, 1, l, I and | are one
    letter), then letters and digits only. One form per name. Matches names to each other the same way for the entrant
    conflict and for pairing a replay's opponent with a paired entrant."""
    text = unicodedata.normalize("NFKC", str(name or "")).casefold().translate(_LOOKALIKE)
    return {"".join(c for c in text if c.isalnum())} - {""}


def widen(ids: Iterable[str]) -> Set[str]:
    """Name ids together with their look-alike spellings (0/o, 1/l/i, ...), so two spellings of one name meet when a
    replay's opponent is matched to a paired entrant. The same normalisation the entrant conflict uses."""
    out: Set[str] = set()
    for one in ids:
        out.add(one)
        out |= lookalike_forms(one)
    return out - {""}


def match_ids(name: Any) -> Set[str]:
    return widen(name_ids(name))


def entrants(db: Any, names: Dict[str, str]) -> Set[str]:
    """Which of {id: name} some thread pairs as an entrant of its own, under that spelling or a look-alike one.
    Every thread is read, whether or not a replay of theirs is there."""
    if not names:
        return set()
    wanted: Dict[str, Set[str]] = {}
    for cid, name in names.items():
        for form in lookalike_forms(name):
            wanted.setdefault(form, set()).add(cid)
    with db.get_connection() as conn:
        usage_threads.register(conn)
        texts = [row[0] for row in conn.execute(
            "SELECT text_raw FROM posts WHERE thread_id NOT IN (" + usage_threads.USAGE_THREAD_IDS_SQL + ")").fetchall()]
    spellings: Set[str] = set()
    for text in texts:
        for a, b, _ in extract_pairings_from_text(text or ""):
            spellings.update(a)
            spellings.update(b)
    found: Set[str] = set()
    for spelling in spellings:
        for form in lookalike_forms(spelling):
            found |= wanted.get(form, set())
    return found


def pairing_sides(pairings: List[tuple]) -> List[tuple]:
    """The two entrants of each pairing as id sets, scheduling text left out."""
    return [tuple(widen({to_id(c) for c in side if not schedule_text(c)}) for side in (a, b)) for a, b, _ in pairings]


def reading(opponent: Set[str], target_ids: Set[str], sides: List[tuple]) -> str:
    """Whom a thread pairs this opponent with: "target", "other" (one other entrant), "several" or "" (nobody)."""
    partners: List[Set[str]] = []
    opponent, target_ids = widen(opponent), widen(target_ids)
    for a, b in sides:
        for own, across in ((a, b), (b, a)):
            if own & opponent and across - opponent:
                group = set(across - opponent)
                if group & target_ids:
                    group |= target_ids                    # the target's spellings are one entrant
                for known in [g for g in partners if g & group]:
                    group |= known
                    partners.remove(known)
                partners.append(group)
    if not partners:
        return ""
    if len(partners) > 1:
        return "several"
    return "target" if partners[0] & target_ids else "other"


_CLOCK = re.compile(r"\b\d{1,2}(?::\d{2})?\s*[ap]\.?m\b|\b\d{1,2}:\d{2}\b", re.I)
_DAY_OR_ZONE = re.compile(r"\b(?:mon|tues|wednes|thurs|fri|satur|sun)day\b|\b(?:today|tonight|tomorrow)\b"
                          r"|\b(?:gmt|utc|est|edt|cst|cdt|pst|pdt|cet|cest|bst|ist)\b|(?<!\S)[+-]\d{1,2}(?!\S)", re.I)


def schedule_text(side: str) -> bool:
    """A time offered in a scheduling line ("Saturday 5pm -4 vs X") is not an entrant: a clock time together with a
    day or a time zone."""
    return bool(_CLOCK.search(side) and _DAY_OR_ZONE.search(side))


CLAIMED = "another entrant's pairing claims it too"
SEVERAL = "its opponent is paired with several entrants in the thread"


def judge_thread(cid: str, target_ids: Set[str], games: List[Set[str]], pairings: List[tuple]) -> tuple:
    """One thread: (supporting games, contradiction or "", unreadable games). games: the opponent's ids in each replay
    the name played."""
    sides = pairing_sides(pairings)
    cid_forms, target_ids = widen({cid}), widen(target_ids)
    conflict = "paired as its own entrant" if any(cid_forms & (a | b) for a, b in sides) else ""
    supports = unreadable = 0
    for opponent in games:
        opponent = widen(opponent)
        if opponent & target_ids:
            conflict = "plays against the target"
            continue
        read = reading(opponent, target_ids, sides)
        supports += read == "target"
        unreadable += read == "several"
        if read == "other":
            conflict = conflict or CLAIMED
    return supports, conflict, unreadable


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
                        played.setdefault(cid, {}).setdefault(tid, []).append(match_ids(other))
        played = {cid: threads for cid, threads in played.items() if len(threads) >= MIN_THREADS}
        if not played:
            return {}
        former = forum_alias_ids(db, target, {target_id})   # "formerly X" titles
        target_ids = {target_id} | set(former)
        pairings: Dict[str, List[tuple]] = {}
        for cid, threads in sorted(played.items()):
            verdicts = []
            for tid, games in threads.items():
                if tid not in pairings:
                    pairings[tid] = [p for post in db.get_posts_for_thread(tid)
                                     for p in extract_pairings_from_text(post.get("text_raw") or post.get("content") or "")]
                verdicts.append(judge_thread(cid, target_ids, games, pairings[tid]))
            if cid in former:
                # the target's own name before a rename: its old pairings as an entrant are the target's
                if (any(v[1] and v[1] != "paired as its own entrant" for v in verdicts)
                        or sum(bool(v[0]) for v in verdicts) < MIN_THREADS):
                    continue
                name = _former_name(conn, cid, target_id)
                if name:
                    out[cid] = {"name": name, "threads": sum(bool(v[0]) for v in verdicts),
                                "label": f"{FORMER_LABEL} (formerly {former[cid]})"}
                continue
            if any(v[1] for v in verdicts) or sum(bool(v[0]) for v in verdicts) < MIN_THREADS:
                continue
            name = _bare_name(db, conn, cid, target_id)
            if name and not entrants(db, {cid: name}):
                out[cid] = {"name": name, "threads": sum(bool(v[0]) for v in verdicts)}
    return out
