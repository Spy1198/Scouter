"""Auto-Alt Discovery Module for Scout Core.

Pure diagnostic discovery of Pokémon Showdown alts for a target player
using replay perspective links (?p1/?p2), tournament pairings cross-referencing,
recurrence analysis, and game result claims.
"""

import functools
import json
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from alt_names import is_plausible_alt_name
from matcher import to_id, strip_clan_tag, extract_pairings_from_text

# Regex for capturing replay URLs and replay IDs
REPLAY_URL_REGEX = (
    r'(?:https?://)?(?:replay\.pokemonshowdown\.com/|smogtours\.psim\.us/)([a-zA-Z0-9_-]+)'
)

# Regex for capturing perspective-encoded replay URLs:
# Group 1: full replay id (e.g. 'smogtours-gen9ou-990627' or 'gen9ou-990627')
# Group 2: player perspective ('p1' or 'p2')
REPLAY_PERSPECTIVE_REGEX = (
    r'(?:https?://)?(?:replay\.pokemonshowdown\.com/|smogtours\.psim\.us/)([a-zA-Z0-9_-]+)\?(p[12])\b'
)

# Named signals
SIGNAL_A_PERSPECTIVE = "A_PERSPECTIVE"
SIGNAL_B_PAIRING = "B_PAIRING"
SIGNAL_C_RECURRENCE = "C_RECURRENCE"
SIGNAL_D_RESULT = "D_RESULT"

# Generic tier and tournament words rejected as alt names
GENERIC_TIER_WORDS = {
    "smogtours", "showdown", "pokemonshowdown", "replay", "replays",
    "ou", "uu", "ru", "nu", "pu", "lc", "ubers", "monotype", "vgc",
    "doubles", "doublesou", "nationaldex", "natdex", "cap", "1v1",
    "gen1ou", "gen2ou", "gen3ou", "gen4ou", "gen5ou", "gen6ou", "gen7ou", "gen8ou", "gen9ou",
    "round", "week", "tier", "game", "match", "finals", "semifinals", "playoffs",
}


def strip_urls(text: str) -> str:
    """Removes URLs to prevent keywords inside URL slugs from false matching."""
    if not text:
        return ""
    return re.sub(r"https?://\S+|www\.\S+", " ", text)


def strip_quotes(text: str) -> str:
    """Strips BBCode [QUOTE] blocks and XenForo 'X said:' quote blocks."""
    if not text:
        return ""
    # BBCode quotes
    bb_pattern = re.compile(r"\[quote[^\]]*\].*?\[/quote\]", re.IGNORECASE | re.DOTALL)
    prev = None
    while prev != text:
        prev = text
        text = bb_pattern.sub(" ", text)

    # XenForo 'User said: ... Click to expand...'
    text = re.sub(
        r"[^\n\r]+ said:\s*.*?Click to expand(?:\.\.\.|\b)",
        " ",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    # Plain 'User said:' blocks
    text = re.sub(
        r"^[ \t]*[^\n\r]+ said:[ \t]*\n(?:[ \t]*[^\n\r]+\n)*",
        " ",
        text,
        flags=re.IGNORECASE | re.MULTILINE,
    )
    text = re.sub(
        r"^[ \t]*[^\n\r]+ said:[^\n\r]*",
        " ",
        text,
        flags=re.IGNORECASE | re.MULTILINE,
    )
    return text


def is_valid_alt_name(
    name: str,
    target: str,
    known_alt_ids: Iterable[str] = (),
    opponent_ids: Iterable[str] = (),
) -> bool:
    """Validate candidate alt name against all safety guards.

    Guards:
    - name length 1-18 after strip, to_id non-empty, spaces and punctuation allowed.
    - reject names ending in ' vs' or ' vs.' (regex \\s+vs\\.?$).
    - reject to_id(name) == to_id(target).
    - reject known alts.
    - reject opponents of the target.
    - reject generic tier words (gen9ou, smogtours, ...).
    """
    if not name or not isinstance(name, str):
        return False

    stripped = name.strip()
    if not (1 <= len(stripped) <= 18):
        return False

    nid = to_id(stripped)
    if not nid:
        return False
    if not is_plausible_alt_name(stripped):
        return False

    # Reject names ending in ' vs' or ' vs.'
    if re.search(r"\s+vs\.?$", stripped, re.IGNORECASE):
        return False

    # Reject target
    target_id = to_id(target)
    target_id_clean = to_id(strip_clan_tag(target or ""))
    nid_clean = to_id(strip_clan_tag(stripped))
    if nid == target_id or nid == target_id_clean or nid_clean == target_id or nid_clean == target_id_clean:
        return False

    # Reject known alts
    norm_known = {to_id(k) for k in known_alt_ids if k} | {to_id(strip_clan_tag(k)) for k in known_alt_ids if k}
    if nid in norm_known or nid_clean in norm_known:
        return False

    # Reject opponents of the target
    norm_opps = {to_id(o) for o in opponent_ids if o} | {to_id(strip_clan_tag(o)) for o in opponent_ids if o}
    if nid in norm_opps or nid_clean in norm_opps:
        return False

    # Reject generic tier words and tier patterns like gen9ou
    if nid in GENERIC_TIER_WORDS or nid_clean in GENERIC_TIER_WORDS:
        return False
    if re.match(r"^gen\d+[a-z0-9]*$", nid) or re.match(r"^gen\d+[a-z0-9]*$", nid_clean):
        return False

    return True


def _normalize_replay_record(data: Any, replay_id: str) -> Optional[Dict[str, Any]]:
    """Normalize a replay dict, sqlite3.Row, or DB record into standard format."""
    if not data:
        return None
    d = dict(data) if hasattr(data, "keys") else (data if isinstance(data, dict) else None)
    if d is None:
        return None

    players = d.get("players")
    if isinstance(players, str):
        try:
            players = json.loads(players)
        except Exception:
            players = []
    if not isinstance(players, (list, tuple)):
        players = []

    clean_players = [str(p).strip() for p in players if p and str(p).strip()]

    # Cached flag: default True unless explicitly set to False or status is uncached
    cached = d.get("cached", d.get("is_cached", True))
    if d.get("status") == "uncached":
        cached = False

    return {
        "id": d.get("id") or replay_id,
        "players": clean_players,
        "winner": d.get("winner"),
        "cached": bool(cached),
    }


def _replay_getter(db: Any):
    """The database's log-free lookup when it has one (looked up on the class, so test doubles keep get_replay)."""
    if hasattr(type(db), "get_replay_meta"):
        return db.get_replay_meta
    return db.get_replay


def _get_replay(db_or_rows: Any, replay_id: str, post: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """Lookup replay record by extracted full id across dicts, lists, or DB objects."""
    if db_or_rows is not None:
        rid_lower = str(replay_id).lower()
        target_ids = {rid_lower}
        if rid_lower.startswith("smogtours-"):
            target_ids.add(rid_lower[len("smogtours-"):])
        else:
            target_ids.add(f"smogtours-{rid_lower}")

        # 1. Dict lookup
        if isinstance(db_or_rows, dict):
            row = db_or_rows.get(replay_id)
            if row is not None:
                return _normalize_replay_record(row, replay_id)
            for k, v in db_or_rows.items():
                if str(k).lower() in target_ids:
                    return _normalize_replay_record(v, str(k))
        # 2. Sequence lookup (list/tuple)
        elif isinstance(db_or_rows, (list, tuple, set)):
            for item in db_or_rows:
                if isinstance(item, dict):
                    iid = str(item.get("id") or item.get("replay_id") or "").lower()
                    if iid in target_ids:
                        matched_id = str(item.get("id") or item.get("replay_id") or replay_id)
                        return _normalize_replay_record(item, matched_id)
                elif hasattr(item, "__getitem__"):
                    try:
                        iid = str(item["id"]).lower()
                        if iid in target_ids:
                            return _normalize_replay_record(dict(item), str(item["id"]))
                    except Exception:
                        pass
        # 3. DB instance with get_replay (e.g. ScoutingDB)
        elif hasattr(db_or_rows, "get_replay"):
            try:
                get = _replay_getter(db_or_rows)
                row = get(replay_id)
                if not row:
                    alt_id = replay_id[len("smogtours-"):] if replay_id.lower().startswith("smogtours-") else f"smogtours-{replay_id}"
                    row = get(alt_id)
                if row:
                    return _normalize_replay_record(row, replay_id)
            except Exception:
                pass
        # 4. DB connection/cursor with execute
        elif hasattr(db_or_rows, "execute"):
            try:
                cursor = db_or_rows.execute("SELECT * FROM replays WHERE id = ?", (replay_id,))
                row = cursor.fetchone()
                if not row:
                    alt_id = replay_id[len("smogtours-"):] if replay_id.lower().startswith("smogtours-") else f"smogtours-{replay_id}"
                    cursor = db_or_rows.execute("SELECT * FROM replays WHERE id = ?", (alt_id,))
                    row = cursor.fetchone()
                if row:
                    d = dict(row) if hasattr(row, "keys") else {"id": row[0], "players": row[3], "winner": row[4]}
                    return _normalize_replay_record(d, replay_id)
            except Exception:
                pass

    # 5. Check if post carries replay data directly (treated as uncached if not in db_or_rows)
    if post:
        if "players" in post:
            return _normalize_replay_record({"id": replay_id, "players": post["players"], "cached": False}, replay_id)
        if "replay" in post and isinstance(post["replay"], dict):
            rep = dict(post["replay"])
            rep.setdefault("cached", False)
            return _normalize_replay_record(rep, replay_id)
        if "replays" in post and isinstance(post["replays"], dict):
            rid_lower = str(replay_id).lower()
            target_ids = {rid_lower}
            if rid_lower.startswith("smogtours-"):
                target_ids.add(rid_lower[len("smogtours-"):])
            else:
                target_ids.add(f"smogtours-{rid_lower}")
            for k, v in post["replays"].items():
                if str(k).lower() in target_ids:
                    if isinstance(v, dict):
                        rep = dict(v)
                        rep.setdefault("cached", False)
                        return _normalize_replay_record(rep, str(k))

    return None


def _may_link_replay(text: str) -> bool:
    """False only when REPLAY_URL_REGEX cannot match (its hosts end ".com/" or ".us/"); far cheaper than the regex.
    upper(), not lower(): it also covers the odd letters a case-insensitive regex accepts."""
    upper = text.upper()
    return ".COM/" in upper or ".US/" in upper


def _extract_all_post_replay_ids(post: Dict[str, Any]) -> List[str]:
    """Extract distinct full replay IDs linked by a post."""
    raw = post.get("replay_links")
    texts = tuple(val for val in (post.get(f) for f in ("text_raw", "content", "message"))
                  if val and isinstance(val, str) and _may_link_replay(val))
    if not raw and not texts:
        return []
    if isinstance(raw, (list, tuple, set)):
        raw = tuple(str(item) for item in raw)
    elif not isinstance(raw, str):
        raw = None
    # Several rules read the same posts in one run: parse once, hand every caller its own list.
    return list(_parse_replay_ids(raw, texts))


@functools.lru_cache(maxsize=200_000)
def _parse_replay_ids(raw: Any, texts: Tuple[str, ...]) -> Tuple[str, ...]:
    rids: List[str] = []
    # 1. replay_links field
    if raw:
        if isinstance(raw, str):
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    raw = parsed
                else:
                    raw = [raw]
            except Exception:
                raw = [raw]
        if isinstance(raw, (list, tuple, set)):
            for item in raw:
                item_str = str(item).strip()
                m = re.search(REPLAY_URL_REGEX, item_str, re.IGNORECASE)
                if m:
                    clean_id = m.group(1).split("?")[0].split("#")[0]
                    if clean_id and not any(r.lower() == clean_id.lower() for r in rids):
                        rids.append(clean_id)
                elif re.fullmatch(r'^[a-zA-Z0-9_-]+(\?.*)?$', item_str):
                    clean_id = item_str.split("?")[0].split("#")[0]
                    if clean_id and not any(r.lower() == clean_id.lower() for r in rids):
                        rids.append(clean_id)
    # 2. Text fields
    for val in texts:
        for m in re.finditer(REPLAY_URL_REGEX, val, re.IGNORECASE):
            clean_id = m.group(1).split("?")[0].split("#")[0]
            if clean_id and not any(r.lower() == clean_id.lower() for r in rids):
                rids.append(clean_id)
    return tuple(rids)


def discover_auto_alts(
    target: str,
    db_or_rows: Any,
    forum_posts: Iterable[Dict[str, Any]],
    known_alt_ids: Sequence[str] = (),
) -> Dict[str, Dict[str, Any]]:
    """Pure diagnostic discovery of Pokémon Showdown alts for a target player.

    Args:
        target: Target player username.
        db_or_rows: Database connection, ScoutingDB, dict of replays, or list of replay rows.
        forum_posts: Iterable of post dicts (containing content, text_raw, author, thread_id, etc.).
        known_alt_ids: Sequence of known alt usernames or IDs.

    Returns:
        dict of {"strong": {alt_id: {"name", "signals", "evidence"}},
                 "weak": {alt_id: {"name", "reason"}}}
    """
    strong_dict: Dict[str, Dict[str, Any]] = {}
    weak_dict: Dict[str, Dict[str, Any]] = {}

    target_clean = strip_clan_tag(target or "")
    target_id = to_id(target_clean)
    if not target_id:
        return {"strong": strong_dict, "weak": weak_dict}

    norm_known_alt_ids = {to_id(strip_clan_tag(a)) for a in known_alt_ids if a}
    target_and_known_ids = ({target_id} | norm_known_alt_ids) - {""}

    all_posts = list(forum_posts or [])
    if not all_posts:
        return {"strong": strong_dict, "weak": weak_dict}

    # 1. Group posts by thread_id
    posts_by_thread: Dict[Any, List[Dict[str, Any]]] = {}
    for p in all_posts:
        tid = p.get("thread_id")
        posts_by_thread.setdefault(tid, []).append(p)

    # 2. Collect target opponents per thread using extract_pairings_from_text
    thread_opponents: Dict[Any, Set[str]] = {}
    thread_opponent_ids: Dict[Any, Set[str]] = {}
    all_opponent_ids: Set[str] = set()

    for tid, tposts in posts_by_thread.items():
        opps: Set[str] = set()
        opp_ids: Set[str] = set()
        for p in tposts:
            text = str(p.get("text_raw") or p.get("content") or "")
            for p1_cands, p2_cands, raw_chunk in extract_pairings_from_text(text):
                p1_is_target = any(to_id(strip_clan_tag(x)) in target_and_known_ids for x in p1_cands)
                p2_is_target = any(to_id(strip_clan_tag(x)) in target_and_known_ids for x in p2_cands)
                if p1_is_target and not p2_is_target:
                    for opp in p2_cands:
                        oid = to_id(strip_clan_tag(opp))
                        if oid and oid not in target_and_known_ids:
                            opps.add(opp)
                            opp_ids.add(oid)
                elif p2_is_target and not p1_is_target:
                    for opp in p1_cands:
                        oid = to_id(strip_clan_tag(opp))
                        if oid and oid not in target_and_known_ids:
                            opps.add(opp)
                            opp_ids.add(oid)
        thread_opponents[tid] = opps
        thread_opponent_ids[tid] = opp_ids
        all_opponent_ids.update(opp_ids)

    # 3. Track candidate observations across posts and replays
    # Structure: alt_id -> {
    #   "name": str,
    #   "replays": {replay_id: {"signals": set(), "cached": bool, "side": str, "pairing": str, "opp": str, "post_id": str, "d_result": str}},
    #   "signals": set(),
    #   "d_result_status": str,
    # }
    candidates: Dict[str, Dict[str, Any]] = {}

    compiled_perspective_regex = re.compile(REPLAY_PERSPECTIVE_REGEX, re.IGNORECASE)

    for tid, tposts in posts_by_thread.items():
        opp_ids_for_thread = thread_opponent_ids.get(tid, set())

        for p in tposts:
            author = str(p.get("author") or "")
            author_id = to_id(strip_clan_tag(author))
            author_is_target = author_id in target_and_known_ids
            post_id = str(p.get("post_id") or "")

            raw_text = str(p.get("text_raw") or p.get("content") or "")
            post_rids = _extract_all_post_replay_ids(p)
            is_multi_replay = len(post_rids) > 1

            # Determine D_RESULT text claim if single replay
            claims_win = False
            claims_loss = False
            if author_is_target and not is_multi_replay:
                clean_text = strip_quotes(raw_text)
                clean_text = strip_urls(clean_text)
                claims_win = bool(re.search(r"\b(?:won|win)\b", clean_text, re.IGNORECASE))
                claims_loss = bool(re.search(r"\b(?:lost|loss)\b", clean_text, re.IGNORECASE))
                if claims_win and claims_loss:
                    claims_win = claims_loss = False

            # (A) Perspective link search (?p1/?p2)
            for m in compiled_perspective_regex.finditer(raw_text) if _may_link_replay(raw_text) else ():
                full_rid = m.group(1)
                side = m.group(2).lower()  # 'p1' or 'p2'

                replay = _get_replay(db_or_rows, full_rid, p)
                if not replay:
                    continue

                players = replay.get("players") or []
                if len(players) != 2:
                    continue

                # p1 = players[0], p2 = players[1]
                if side == "p1":
                    cand_name = players[0]
                    other_player = players[1]
                else:  # p2
                    cand_name = players[1]
                    other_player = players[0]

                if not is_valid_alt_name(cand_name, target, norm_known_alt_ids, all_opponent_ids):
                    continue

                alt_id = to_id(strip_clan_tag(cand_name))
                if not alt_id:
                    continue

                has_a = author_is_target

                # Check if B_PAIRING also holds on this same replay
                p0_id = to_id(strip_clan_tag(players[0]))
                p1_id = to_id(strip_clan_tag(players[1]))
                p0_is_opp = p0_id in opp_ids_for_thread
                p1_is_opp = p1_id in opp_ids_for_thread

                has_b = (
                    (p0_is_opp and not p1_is_opp and p1_id == alt_id)
                    or (p1_is_opp and not p0_is_opp and p0_id == alt_id)
                )

                if not has_a and not has_b:
                    continue

                if alt_id not in candidates:
                    candidates[alt_id] = {
                        "name": strip_clan_tag(cand_name),
                        "replays": {},
                        "signals": set(),
                        "d_result_status": "none",
                    }

                rep_key = replay.get("id") or full_rid
                rep_info = candidates[alt_id]["replays"].setdefault(
                    rep_key,
                    {
                        "signals": set(),
                        "cached": replay.get("cached", True),
                        "side": "",
                        "pairing": "",
                        "opp": "",
                        "post_id": post_id,
                        "link": "",
                        "combatants": list(players),
                        "d_result": "none",
                    },
                )

                if not rep_info.get("combatants"):
                    rep_info["combatants"] = list(players)

                # Only posts authored by target or known alts count for A_PERSPECTIVE
                if has_a:
                    rep_info["signals"].add(SIGNAL_A_PERSPECTIVE)
                    candidates[alt_id]["signals"].add(SIGNAL_A_PERSPECTIVE)
                    rep_info["side"] = side
                    rep_info["post_id"] = post_id
                    rep_info["link"] = m.group(0)

                if has_b:
                    rep_info["signals"].add(SIGNAL_B_PAIRING)
                    candidates[alt_id]["signals"].add(SIGNAL_B_PAIRING)
                    if not rep_info.get("pairing"):
                        rep_info["pairing"] = f"{players[0]} vs {players[1]}"
                    if not rep_info.get("opp"):
                        rep_info["opp"] = other_player

                # Evaluate D_RESULT
                if author_is_target:
                    if is_multi_replay:
                        rep_info["d_result"] = "not evaluated"
                        candidates[alt_id]["d_result_status"] = "not evaluated"
                    else:
                        winner = replay.get("winner")
                        w_id = to_id(strip_clan_tag(winner)) if winner else None
                        if claims_win and w_id == alt_id:
                            rep_info["signals"].add(SIGNAL_D_RESULT)
                            candidates[alt_id]["signals"].add(SIGNAL_D_RESULT)
                            rep_info["d_result"] = "won"
                            candidates[alt_id]["d_result_status"] = "won"
                        elif claims_loss and w_id and w_id != alt_id:
                            loser_id = p1_id if w_id == p0_id else (p0_id if w_id == p1_id else None)
                            if loser_id == alt_id:
                                rep_info["signals"].add(SIGNAL_D_RESULT)
                                candidates[alt_id]["signals"].add(SIGNAL_D_RESULT)
                                rep_info["d_result"] = "lost"
                                candidates[alt_id]["d_result_status"] = "lost"

            # (B) Replays linked without perspective: evaluate B_PAIRING
            for rid in post_rids:
                replay = _get_replay(db_or_rows, rid, p)
                if not replay:
                    continue
                players = replay.get("players") or []
                if len(players) != 2:
                    continue

                p0_id = to_id(strip_clan_tag(players[0]))
                p1_id = to_id(strip_clan_tag(players[1]))
                p0_is_opp = p0_id in opp_ids_for_thread
                p1_is_opp = p1_id in opp_ids_for_thread

                cand_b = None
                opp_b = None
                if p0_is_opp and not p1_is_opp:
                    cand_b = players[1]
                    opp_b = players[0]
                elif p1_is_opp and not p0_is_opp:
                    cand_b = players[0]
                    opp_b = players[1]

                if cand_b and is_valid_alt_name(cand_b, target, norm_known_alt_ids, all_opponent_ids):
                    b_id = to_id(strip_clan_tag(cand_b))
                    if b_id:
                        if b_id not in candidates:
                            candidates[b_id] = {
                                "name": strip_clan_tag(cand_b),
                                "replays": {},
                                "signals": set(),
                                "d_result_status": "none",
                            }
                        rep_key = replay.get("id") or rid
                        rep_info = candidates[b_id]["replays"].setdefault(
                            rep_key,
                            {
                                "signals": set(),
                                "cached": replay.get("cached", True),
                                "side": "",
                                "pairing": f"{players[0]} vs {players[1]}",
                                "opp": opp_b,
                                "post_id": post_id,
                                "link": "",
                                "combatants": list(players),
                                "d_result": "none",
                            },
                        )
                        if not rep_info.get("combatants"):
                            rep_info["combatants"] = list(players)
                        if not rep_info.get("pairing"):
                            rep_info["pairing"] = f"{players[0]} vs {players[1]}"
                        if not rep_info.get("opp"):
                            rep_info["opp"] = opp_b

                        rep_info["signals"].add(SIGNAL_B_PAIRING)
                        candidates[b_id]["signals"].add(SIGNAL_B_PAIRING)

                        if author_is_target:
                            if is_multi_replay:
                                rep_info["d_result"] = "not evaluated"
                                candidates[b_id]["d_result_status"] = "not evaluated"
                            else:
                                winner = replay.get("winner")
                                w_id = to_id(strip_clan_tag(winner)) if winner else None
                                if claims_win and w_id == b_id:
                                    rep_info["signals"].add(SIGNAL_D_RESULT)
                                    candidates[b_id]["signals"].add(SIGNAL_D_RESULT)
                                    rep_info["d_result"] = "won"
                                    candidates[b_id]["d_result_status"] = "won"
                                elif claims_loss and w_id and w_id != b_id:
                                    loser_id = p1_id if w_id == p0_id else (p0_id if w_id == p1_id else None)
                                    if loser_id == b_id:
                                        rep_info["signals"].add(SIGNAL_D_RESULT)
                                        candidates[b_id]["signals"].add(SIGNAL_D_RESULT)
                                        rep_info["d_result"] = "lost"
                                        candidates[b_id]["d_result_status"] = "lost"

    # 4. Evaluate C_RECURRENCE and Consensus (STRONG vs WEAK)
    signal_order = [SIGNAL_A_PERSPECTIVE, SIGNAL_B_PAIRING, SIGNAL_C_RECURRENCE, SIGNAL_D_RESULT]

    for alt_id, data in candidates.items():
        replays_dict = data["replays"]
        if not replays_dict:
            continue

        # C_RECURRENCE: candidate observed across >1 cached replay
        cached_count = sum(1 for rinfo in replays_dict.values() if rinfo.get("cached"))
        if cached_count > 1:
            data["signals"].add(SIGNAL_C_RECURRENCE)

        # Check STRONG condition: A_PERSPECTIVE and B_PAIRING both hold on the SAME cached replay
        is_strong = False
        strong_evidence: Optional[Dict[str, Any]] = None
        weak_reason: str = "insufficient consensus"

        # Check for cached replay with both signals
        for rid, rinfo in replays_dict.items():
            sig_set = rinfo["signals"]
            has_a = SIGNAL_A_PERSPECTIVE in sig_set
            has_b = SIGNAL_B_PAIRING in sig_set
            is_cached = rinfo["cached"]

            if has_a and has_b:
                if is_cached:
                    is_strong = True
                    strong_evidence = {
                        "replay_id": rid,
                        "side": rinfo["side"],
                        "link": rinfo.get("link", ""),
                        "pairing": rinfo["pairing"],
                        "opponent": rinfo["opp"],
                        "combatants": rinfo.get("combatants", []),
                        "recurrence_count": cached_count,
                        "post_id": rinfo["post_id"],
                        "d_result": rinfo["d_result"],
                    }
                    break
                else:
                    weak_reason = "uncached replay"
            elif has_a:
                if weak_reason == "insufficient consensus":
                    weak_reason = "A_PERSPECTIVE only"
            elif has_b:
                if weak_reason == "insufficient consensus":
                    weak_reason = "B_PAIRING only"

        ordered_signals = [s for s in signal_order if s in data["signals"]]

        if is_strong and strong_evidence is not None:
            strong_dict[alt_id] = {
                "name": data["name"],
                "signals": ordered_signals,
                "evidence": strong_evidence,
            }
        else:
            weak_dict[alt_id] = {
                "name": data["name"],
                "reason": weak_reason,
            }

    return {"strong": strong_dict, "weak": weak_dict}
