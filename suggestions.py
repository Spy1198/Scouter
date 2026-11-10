"""Suggestions engine for discovering potential Showdown alts without applying them.

Diagnostic only: suggests candidate alts based on self-report post claims
and tournament pairing opponent cross-referencing.
"""

import re
import json
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from matcher import to_id, strip_clan_tag, extract_replay_id


def strip_urls(text: str) -> str:
    """Removes URLs to prevent keywords inside URL slugs from matching."""
    if not text:
        return ""
    return re.sub(r"https?://\S+|www\.\S+", " ", text)


def strip_quotes(text: str) -> str:
    """Strips BBCode [QUOTE] blocks and XenForo 'X said:' quotes."""
    if not text:
        return ""
    # 1. BBCode quotes [quote...]...[/quote]
    bb_pattern = re.compile(r"\[quote[^\]]*\].*?\[/quote\]", re.IGNORECASE | re.DOTALL)
    prev = None
    while prev != text:
        prev = text
        text = bb_pattern.sub(" ", text)

    # 2. XenForo 'User said: ... Click to expand...'
    text = re.sub(
        r"[^\n\r]+ said:\s*.*?Click to expand(?:\.\.\.|\b)",
        " ",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )

    # 3. Plain 'User said:' blocks ending with blank line or line breaks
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


def get_post_replay_ids(post: Dict[str, Any]) -> List[str]:
    """Extract distinct valid replay IDs linked by a post."""
    raw_links = post.get("replay_links")
    links: List[str] = []
    if raw_links:
        if isinstance(raw_links, str):
            try:
                parsed = json.loads(raw_links)
                if isinstance(parsed, list):
                    links = parsed
                else:
                    links = [raw_links]
            except Exception:
                links = [raw_links]
        elif isinstance(raw_links, (list, set, tuple)):
            links = list(raw_links)
    if not links:
        text = str(post.get("text_raw") or post.get("content") or "")
        from crawler import extract_replay_links

        links = extract_replay_links(text)

    rids: List[str] = []
    for l in links:
        rid = extract_replay_id(str(l))
        if rid and rid not in rids:
            rids.append(rid)
    return rids


def extract_pair_sides(pairing: Any) -> Tuple[List[str], List[str]]:
    """Extract player names from a pairing structure (tuple, list, or dict)."""
    if isinstance(pairing, (list, tuple)):
        if len(pairing) >= 2:
            p1, p2 = pairing[0], pairing[1]
            p1_list = p1 if isinstance(p1, (list, tuple, set)) else [p1]
            p2_list = p2 if isinstance(p2, (list, tuple, set)) else [p2]
            return [str(x) for x in p1_list if x], [str(x) for x in p2_list if x]
    elif isinstance(pairing, dict):
        p1 = pairing.get("p1") or pairing.get("player1") or []
        p2 = pairing.get("p2") or pairing.get("player2") or []
        p1_list = p1 if isinstance(p1, (list, tuple, set)) else [p1]
        p2_list = p2 if isinstance(p2, (list, tuple, set)) else [p2]
        return [str(x) for x in p1_list if x], [str(x) for x in p2_list if x]
    return [], []


def _normalize_post_pairings(
    post_pairings: Iterable[Any],
    posts_by_id: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Normalize post_pairings records (tuples, lists, or dicts) into standard dicts."""
    normalized: List[Dict[str, Any]] = []
    for item in post_pairings:
        if isinstance(item, dict):
            pid = item.get("post_id")
            rlabel = item.get("round_label")
            pairs = item.get("pairs") or []
            tid = item.get("thread_id")
        elif isinstance(item, (list, tuple)):
            pid = item[0] if len(item) > 0 else None
            rlabel = item[1] if len(item) > 1 else None
            pairs = item[2] if len(item) > 2 else []
            tid = item[3] if len(item) > 3 else None
        else:
            continue

        p_obj = None
        if posts_by_id and pid is not None:
            p_obj = posts_by_id.get(pid) or posts_by_id.get(str(pid))
            if not isinstance(p_obj, dict):
                p_obj = None

        if tid is None and p_obj:
            tid = p_obj.get("thread_id")
        if rlabel is None and p_obj:
            rlabel = p_obj.get("round_label")

        pid_str = str(pid).strip() if pid is not None else None
        rl_clean = None
        if rlabel is not None:
            s = str(rlabel).strip()
            if s and s.lower() != "none":
                rl_clean = s

        tid_clean = None
        if tid is not None:
            s = str(tid).strip()
            if s:
                tid_clean = s

        normalized.append(
            {
                "post_id": pid_str,
                "round_label": rl_clean,
                "thread_id": tid_clean,
                "pairs": list(pairs) if pairs else [],
            }
        )
    return normalized


def suggest_alts(
    target: str,
    known_alts: Optional[Iterable[Any]] = None,
    unconfirmed: Optional[List[Dict[str, Any]]] = None,
    posts_by_id: Optional[Dict[str, Any]] = None,
    pairings_by_thread: Optional[Dict[str, Any]] = None,
    post_pairings: Optional[Iterable[Any]] = None,
) -> Dict[str, Dict[str, Any]]:
    """Suggest Showdown alts for a target player without applying them.

    Diagnostic only:
    - Signal (a): Target authored post with 1 replay claiming win/loss for unknown player.
    - Signal (b): Same-thread pairing target vs X where replay player is X, isolating the candidate.
    - Consensus: (a) and (b) agree = strong; only one present = weak; disagree = drop.

    Returns:
        {"strong": {...}, "weak": {...}}, keyed by to_id(strip_clan_tag(candidate)).
    """
    strong_dict: Dict[str, Dict[str, Any]] = {}
    weak_dict: Dict[str, Dict[str, Any]] = {}

    if not unconfirmed:
        return {"strong": strong_dict, "weak": weak_dict}

    normalized_post_pairings: Optional[List[Dict[str, Any]]] = None
    if post_pairings is not None:
        normalized_post_pairings = _normalize_post_pairings(post_pairings, posts_by_id)

    # Normalize target and known alts using exact to_id(strip_clan_tag(x))
    target_id = to_id(strip_clan_tag(target or ""))
    target_and_known_ids: Set[str] = set()
    if target_id:
        target_and_known_ids.add(target_id)

    if known_alts:
        items = known_alts.values() if isinstance(known_alts, dict) else known_alts
        for a in items:
            if isinstance(a, dict):
                val = a.get("name") or a.get("alt") or ""
            else:
                val = str(a)
            nid = to_id(strip_clan_tag(val))
            if nid:
                target_and_known_ids.add(nid)

    for row in unconfirmed:
        # Rule 4: Skip rows with empty players
        raw_players = row.get("players")
        if not raw_players or not isinstance(raw_players, list):
            continue
        cleaned_players = [p for p in raw_players if p and str(p).strip()]
        if not cleaned_players:
            continue

        rid = row.get("replay_id") or extract_replay_id(row.get("replay_url") or "")
        post_id = row.get("post_id")
        post_url = row.get("post_url") or ""
        thread_id = row.get("thread_id")
        winner = row.get("winner")

        # Resolve post if available
        post = None
        if posts_by_id and post_id is not None:
            post = posts_by_id.get(post_id)
            if post is None:
                post = posts_by_id.get(str(post_id))
            if post is None and isinstance(post_id, str) and post_id.isdigit():
                post = posts_by_id.get(int(post_id))

        if post and not thread_id:
            thread_id = post.get("thread_id")
        if post and not post_url:
            post_url = post.get("post_url") or ""

        # --- Signal (b): tournament pairings ---
        opps: Set[str] = set()
        opp_ids: Set[str] = set()

        pairs_to_evaluate: List[Any] = []
        if post_pairings is None:
            # Legacy fallback: pool all pairings across thread from pairings_by_thread
            tid_str = str(thread_id) if thread_id is not None else ""
            if tid_str and pairings_by_thread:
                thread_pairs = (
                    pairings_by_thread.get(tid_str)
                    or pairings_by_thread.get(thread_id)
                    or []
                )
                if not thread_pairs and tid_str.isdigit():
                    thread_pairs = pairings_by_thread.get(int(tid_str)) or []
                pairs_to_evaluate = thread_pairs
        else:
            # Scoped: only pairings from post P itself or matching round posts in same thread
            p_id_str = str(post_id).strip() if post_id is not None else ""
            p_round_label = None
            if post:
                p_round_label = post.get("round_label")
            if not p_round_label:
                p_round_label = row.get("round_label")

            p_tid_clean = (
                str(thread_id).strip()
                if thread_id is not None and str(thread_id).strip()
                else None
            )

            if p_id_str and normalized_post_pairings:
                for entry in normalized_post_pairings:
                    if entry["post_id"] == p_id_str:
                        if not p_round_label:
                            p_round_label = entry["round_label"]
                        if not p_tid_clean:
                            p_tid_clean = entry["thread_id"]
                        break

            p_rl_clean = None
            if p_round_label is not None:
                s = str(p_round_label).strip()
                if s and s.lower() != "none":
                    p_rl_clean = s

            if p_id_str and normalized_post_pairings:
                for entry in normalized_post_pairings:
                    q_pid_str = entry["post_id"]
                    q_pairs = entry["pairs"]
                    if not q_pairs:
                        continue

                    # Condition (i): post P itself
                    if q_pid_str == p_id_str:
                        pairs_to_evaluate.extend(q_pairs)
                    # Condition (ii): another post in same thread whose round_label equals P's round_label (not None)
                    elif p_rl_clean is not None:
                        q_rl = entry["round_label"]
                        if q_rl and q_rl.lower() == p_rl_clean.lower():
                            same_thread = bool(
                                p_tid_clean
                                and entry["thread_id"]
                                and p_tid_clean == entry["thread_id"]
                            )
                            if same_thread:
                                pairs_to_evaluate.extend(q_pairs)

        for pairing in pairs_to_evaluate:
            p1_cands, p2_cands = extract_pair_sides(pairing)
            p1_is_target = any(
                to_id(strip_clan_tag(p)) in target_and_known_ids for p in p1_cands
            )
            p2_is_target = any(
                to_id(strip_clan_tag(p)) in target_and_known_ids for p in p2_cands
            )

            # Must name target/known alt on exactly one side
            if p1_is_target and not p2_is_target:
                for p in p2_cands:
                    oid = to_id(strip_clan_tag(p))
                    if oid and oid not in target_and_known_ids:
                        opps.add(p)
                        opp_ids.add(oid)
            elif p2_is_target and not p1_is_target:
                for p in p1_cands:
                    oid = to_id(strip_clan_tag(p))
                    if oid and oid not in target_and_known_ids:
                        opps.add(p)
                        opp_ids.add(oid)

        cand_b = None
        matched_X = None
        matching_opp_players = []
        non_opp_players = []
        for p in cleaned_players:
            pid = to_id(strip_clan_tag(p))
            if pid in opp_ids:
                matching_opp_players.append(p)
            else:
                non_opp_players.append(p)

        if len(matching_opp_players) == 1 and len(non_opp_players) == 1:
            matched_X = matching_opp_players[0]
            potential_b = non_opp_players[0]
            # Rule 5: Candidate must not be known alt, target, or any opponent X
            pot_b_id = to_id(strip_clan_tag(potential_b))
            if pot_b_id not in target_and_known_ids and pot_b_id not in opp_ids:
                cand_b = potential_b

        # --- Signal (a): post author claim ---
        cand_a = None
        claims_win = False
        claims_loss = False

        if post:
            author = post.get("author") or ""
            author_id = to_id(strip_clan_tag(author))
            # Rule 1: Signal (a) only if author is target or known alt
            if author_id and author_id in target_and_known_ids:
                # Rule 4: Skip a post linking more than one replay for signal (a)
                post_rids = get_post_replay_ids(post)
                if len(post_rids) <= 1:
                    raw_text = str(
                        post.get("text_raw")
                        or post.get("content")
                        or row.get("forum_text")
                        or ""
                    )
                    clean_text = strip_quotes(raw_text)
                    clean_text = strip_urls(clean_text)

                    claims_win = bool(
                        re.search(r"\bwon\b(?!['’])", clean_text, re.IGNORECASE)
                    )
                    claims_loss = bool(
                        re.search(r"\blost\b(?!['’])", clean_text, re.IGNORECASE)
                    )

                    # Rule 5: both or neither = signal (a) invalid
                    if claims_win and not claims_loss:
                        if winner:
                            pot_a = winner
                            pot_a_id = to_id(strip_clan_tag(pot_a))
                            # Check if the loser is in target_and_known_ids
                            loser_in_target = False
                            if len(cleaned_players) == 2:
                                p0_id = to_id(strip_clan_tag(cleaned_players[0]))
                                p1_id = to_id(strip_clan_tag(cleaned_players[1]))
                                if pot_a_id == p0_id and p1_id in target_and_known_ids:
                                    loser_in_target = True
                                elif pot_a_id == p1_id and p0_id in target_and_known_ids:
                                    loser_in_target = True
                            if (
                                not loser_in_target
                                and pot_a_id not in target_and_known_ids
                                and pot_a_id not in opp_ids
                            ):
                                cand_a = pot_a
                    elif claims_loss and not claims_win:
                        if winner and len(cleaned_players) == 2:
                            p0_id = to_id(strip_clan_tag(cleaned_players[0]))
                            p1_id = to_id(strip_clan_tag(cleaned_players[1]))
                            w_id = to_id(strip_clan_tag(winner))
                            # Target claims "lost": replay winner cannot be target or target's known alt
                            if w_id not in target_and_known_ids:
                                loser = None
                                if w_id == p0_id:
                                    loser = cleaned_players[1]
                                elif w_id == p1_id:
                                    loser = cleaned_players[0]
                                if loser:
                                    pot_a = loser
                                    pot_a_id = to_id(strip_clan_tag(pot_a))
                                    if (
                                        pot_a_id not in target_and_known_ids
                                        and pot_a_id not in opp_ids
                                    ):
                                        cand_a = pot_a

        # --- Rule 5: Claim contradicting X as winner = drop row ---
        if matched_X and winner:
            x_id = to_id(strip_clan_tag(matched_X))
            w_id = to_id(strip_clan_tag(winner))
            if claims_win and not claims_loss:
                # Target claimed win, but replay winner is opponent X -> contradiction
                if w_id == x_id:
                    continue
            elif claims_loss and not claims_win:
                # Target claimed loss, but replay winner is not opponent X -> contradiction
                if w_id != x_id:
                    continue

        # --- Rule 6: Consensus logic ---
        if cand_a and cand_b:
            if to_id(strip_clan_tag(cand_a)) == to_id(strip_clan_tag(cand_b)):
                category = "strong"
                candidate = cand_a
            else:
                # Disagreement = drop
                continue
        elif cand_a:
            category = "weak"
            candidate = cand_a
        elif cand_b:
            category = "weak"
            candidate = cand_b
        else:
            continue

        # Record suggestion using normalized key to_id(strip_clan_tag(candidate))
        cand_key = to_id(strip_clan_tag(candidate))
        if not cand_key:
            continue

        if category == "strong":
            existing_weak = weak_dict.pop(cand_key, None)
            if cand_key in strong_dict:
                entry = strong_dict[cand_key]
            else:
                disp_name = (
                    existing_weak.get("candidate", candidate)
                    if existing_weak
                    else candidate
                )
                entry = {
                    "candidate": disp_name,
                    "confidence": "strong",
                    "category": "strong",
                    "replay_ids": [],
                    "thread_id": str(thread_id) if thread_id is not None else "",
                    "thread_ids": [],
                    "post_url": post_url or "",
                    "post_urls": [],
                    "post_id": post_id,
                }
                strong_dict[cand_key] = entry

            if existing_weak:
                for r in existing_weak.get("replay_ids", []):
                    if r not in entry["replay_ids"]:
                        entry["replay_ids"].append(r)
                for t in existing_weak.get("thread_ids", []):
                    if t not in entry["thread_ids"]:
                        entry["thread_ids"].append(t)
                for u in existing_weak.get("post_urls", []):
                    if u not in entry["post_urls"]:
                        entry["post_urls"].append(u)

            if rid and rid not in entry["replay_ids"]:
                entry["replay_ids"].append(rid)
            if thread_id is not None:
                tid_s = str(thread_id)
                if tid_s not in entry["thread_ids"]:
                    entry["thread_ids"].append(tid_s)
                entry["thread_id"] = ", ".join(entry["thread_ids"])
            if post_url:
                if post_url not in entry["post_urls"]:
                    entry["post_urls"].append(post_url)
                entry["post_url"] = entry["post_urls"][0]

        else:  # category == "weak"
            if cand_key in strong_dict:
                entry = strong_dict[cand_key]
            elif cand_key in weak_dict:
                entry = weak_dict[cand_key]
            else:
                entry = {
                    "candidate": candidate,
                    "confidence": "weak",
                    "category": "weak",
                    "replay_ids": [],
                    "thread_id": str(thread_id) if thread_id is not None else "",
                    "thread_ids": [],
                    "post_url": post_url or "",
                    "post_urls": [],
                    "post_id": post_id,
                }
                weak_dict[cand_key] = entry

            if rid and rid not in entry["replay_ids"]:
                entry["replay_ids"].append(rid)
            if thread_id is not None:
                tid_s = str(thread_id)
                if tid_s not in entry["thread_ids"]:
                    entry["thread_ids"].append(tid_s)
                entry["thread_id"] = ", ".join(entry["thread_ids"])
            if post_url:
                if post_url not in entry["post_urls"]:
                    entry["post_urls"].append(post_url)
                entry["post_url"] = entry["post_urls"][0]

    return {"strong": strong_dict, "weak": weak_dict}
