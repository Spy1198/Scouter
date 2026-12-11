"""Pipeline stage for Scout Core.

Coordinates Showdown replay searches, Smogon forum crawling (with user approval),
alt discovery loops, replay log fetching with SQLite caching, and match classification.
Returns plain Python/JSON structured data for the later Excel stage.
"""

import os
import re

from alt_names import is_plausible_alt_name
from alt_override import LABEL as OVERRIDE_LABEL, guard_overrides
from alt_teammatch import LABEL as TEAM_LABEL, PROBABLE_LABEL, find_candidates
import sys
import json
import logging
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

from config import (
    DEFAULT_DB_PATH,
    DEFAULT_TOURNAMENT_SUBFORUMS,
    SUBFORUMS_CONFIG_FILE,
    SMOGON_BASE_URL,
    YIELD_FIRST_SUBFORUM_IDS,
)
from db import ScoutingDB
from fetcher import fetch_replay_search, fetch_replay_log
from replay_fetch_pool import fetch_logs_in_order
from crawler import SmogonCrawler, build_scope_crawler, parse_since_timestamp
from subforum_filter import TIER_FORUMS
from parser import parse_replay_log
from matcher import (
    to_id,
    extract_replay_id,
    extract_pairings_from_text,
    MatchClassifier,
    resolve_player_matches,
    strip_clan_tag,
    to_unix_timestamp,
)
from suggestions import suggest_alts
from thread_filter import build_replay_weeks, build_week_pairings, compile_patterns, filter_confirmed, label_weeks
from auto_alts import discover_auto_alts
from alt_verify import BOT_ALT_SEARCH_PAGES, bounded_replay_search
from alt_aliases import forum_alias_ids
from alt_ownership import ownership_for
from alt_forum_evidence import forum_linked_support
from pairing_first import PairingGate, load_aliases, paired_thread_ids
from alt_hints import probable_alt_hints
from discover_alts import discover_alts as discover_bot_alts, load_thread_titles, reevaluate_candidates

logger = logging.getLogger("scout.pipeline")


def log_timing(phase: str, started: float) -> None:
    """One `[TIMING] phase=... seconds=...` line on stderr (log only; stdout and the JSON are unchanged)."""
    logger.info("[TIMING] phase=%s seconds=%.1f", phase, time.monotonic() - started)


def extract_format_from_replay_id(replay_id: str) -> Optional[str]:
    """Extracts format tier from a Showdown or Smogtours replay ID.

    Examples:
        smogtours-gen8ou-123 -> gen8ou
        gen8ou-123 -> gen8ou
        battle-gen8ou-123 -> gen8ou
    """
    if not replay_id:
        return None
    parts = replay_id.split("-")
    if parts[0] in ("smogtours", "battle") and len(parts) >= 3:
        return parts[1]
    elif len(parts) >= 2:
        return parts[0]
    return None


def get_candidate_subforums(
    config_path: Optional[str] = None,
    db: Optional[ScoutingDB] = None,
) -> List[Dict[str, Any]]:
    """Lists candidate tournament subforums from config or cached forum index.

    Returns a list of dictionaries with subforum id, title/name, url, and cache status.
    """
    raw_entries = []
    cfg = config_path or SUBFORUMS_CONFIG_FILE

    if cfg and os.path.isfile(cfg):
        try:
            with open(cfg, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    raw_entries = data.get("subforums", [])
                elif isinstance(data, list):
                    raw_entries = data
        except Exception as e:
            logger.warning(f"Could not load subforums from {cfg}: {e}")

    if not raw_entries:
        raw_entries = list(DEFAULT_TOURNAMENT_SUBFORUMS)

    candidates = []
    for item in raw_entries:
        if isinstance(item, dict):
            url_clean = item.get("url", "").strip()
            subforum_id = str(item.get("id", ""))
            name = item.get("name") or f"Subforum {subforum_id}"
            needs_title_filter = item.get("needs_title_filter", False)
            category = item.get("category", "")
        else:
            url_clean = str(item).strip()
            id_match = re.search(r"\.(\d+)/?$", url_clean)
            subforum_id = id_match.group(1) if id_match else url_clean
            slug_match = re.search(r"/forums/(?:forums/)?([^/.]+)", url_clean)
            if slug_match:
                slug = slug_match.group(1)
                name = slug.replace("-", " ").title()
            else:
                name = f"Subforum {subforum_id}"
            needs_title_filter = False
            category = ""

        # Check if DB has any cached pages or threads
        is_cached = False
        if db:
            cached_page = db.get_cached_page(f"{SMOGON_BASE_URL}{url_clean}") or db.get_cached_page(url_clean)
            if cached_page:
                is_cached = True

        candidate_dict = {
            "id": subforum_id,
            "name": name,
            "url": url_clean,
            "cached": is_cached,
        }
        if needs_title_filter:
            candidate_dict["needs_title_filter"] = True
        if category:
            candidate_dict["category"] = category
        candidates.append(candidate_dict)

    have = {c["id"] for c in candidates}
    for tier_forum in (TIER_FORUMS if config_path is None else ()):   # the tier forums are not in subforums.json (see subforum_filter.TIER_FORUMS)
        if tier_forum["id"] not in have:
            url_clean = tier_forum["url"]
            cached = bool(db and (db.get_cached_page(f"{SMOGON_BASE_URL}{url_clean}") or db.get_cached_page(url_clean)))
            candidates.append({"id": tier_forum["id"], "name": tier_forum["name"], "url": url_clean, "cached": cached,
                               "category": "Tier forums"})

    return candidates


def order_yield_first(
    candidates: List[Dict[str, Any]],
    priority_ids: Sequence[str] = YIELD_FIRST_SUBFORUM_IDS,
) -> List[Dict[str, Any]]:
    """Return candidates with priority_ids first (in that order), then the rest in their current order.

    Ids not present in candidates are skipped; nothing is dropped or duplicated. Returns a new list.
    """
    rank = {str(i): n for n, i in enumerate(priority_ids)}
    head = sorted((c for c in candidates if str(c["id"]) in rank), key=lambda c: rank[str(c["id"])])
    tail = [c for c in candidates if str(c["id"]) not in rank]
    return head + tail


def opponents_in_pairings(pairings: List[Any], known_ids: set) -> set:
    """Ids on the other side of every pairing that has one of known_ids on one side (once per thread, not per post)."""
    out: set = set()
    for p1_cands, p2_cands, _ in pairings:
        s1 = {to_id(c) for c in p1_cands} - {""}
        s2 = {to_id(c) for c in p2_cands} - {""}
        if s1 & known_ids:
            out |= s2
        if s2 & known_ids:
            out |= s1
    return out


def estimate_pipeline_requests(
    player: str,
    format_tier: str,
    since_timestamp: int = 0,
    subforums: Optional[List[str]] = None,
    crawl_approved: bool = False,
    db: Optional[ScoutingDB] = None,
    max_requests: Optional[int] = None,
    no_format_filter: bool = False,
    title_contains: Optional[List[str]] = None,
    title_exclude: Optional[List[str]] = None,
    user_alts: Optional[List[str]] = None,
    auto_alts: bool = False,
    max_thread_pages: int = 5,
) -> Dict[str, Any]:
    """Estimates the number of HTTP requests the pipeline would make.

    Always run before executing live network requests.
    """
    known_alts = {to_id(player): player}
    if db:
        for alt in db.get_player_alts(player):
            known_alts[to_id(alt)] = alt
    if user_alts:
        for ua in user_alts:
            ua_clean = str(ua).strip()
            if ua_clean:
                known_alts[to_id(ua_clean)] = ua_clean

    if auto_alts and db:
        cached_posts = db.get_all_posts()
        if cached_posts:
            auto_res = discover_auto_alts(
                target=player,
                db_or_rows=db,
                forum_posts=cached_posts,
                known_alt_ids=list(known_alts.keys()),
            )
            for cand_id, cand_info in auto_res.get("strong", {}).items():
                cand_name = cand_info.get("name")
                if cand_name and not re.search(r"\s+vs\.?$", cand_name.strip(), re.IGNORECASE) and to_id(cand_name):
                    cand_cid = to_id(cand_name)
                    known_alts[cand_cid] = cand_name

    # Showdown search requests: estimate ~1-2 requests per known alt
    est_search_requests = max(1, len(known_alts))

    # Forum requests: only if approved and subforums specified
    est_forum_requests = 0
    if crawl_approved and subforums:
        crawler_kwargs: Dict[str, Any] = {
            "db": db,
            "dry_run": True,
            "max_requests": max_requests,
            "max_thread_pages": max_thread_pages,
        }
        if no_format_filter:
            crawler_kwargs["no_format_filter"] = no_format_filter
        if title_contains:
            crawler_kwargs["title_contains"] = title_contains
        if title_exclude:
            crawler_kwargs["title_exclude"] = title_exclude
        crawler = SmogonCrawler(**crawler_kwargs)
        crawler.target_format = format_tier
        crawler.robots_checker.loaded = True

        crawl_kwargs: Dict[str, Any] = {
            "since_timestamp": since_timestamp,
            "max_thread_pages": max_thread_pages,
        }
        if no_format_filter:
            crawl_kwargs["no_format_filter"] = no_format_filter
        if title_contains:
            crawl_kwargs["title_contains"] = title_contains
        if title_exclude:
            crawl_kwargs["title_exclude"] = title_exclude
        crawler.crawl(subforums, **crawl_kwargs)
        est_forum_requests = crawler.dry_run_request_count

    # Replay log requests: estimate replay logs missing from cache
    # In initial estimation, we estimate based on typical search batch
    est_replay_requests = est_search_requests * 5

    total = est_search_requests + est_forum_requests + est_replay_requests

    return {
        "search_requests": est_search_requests,
        "forum_requests": est_forum_requests,
        "replay_log_requests": est_replay_requests,
        "replay_log_is_lower_bound": True,
        "total_estimated_requests": total,
        "crawl_approved": crawl_approved,
        "known_alts_count": len(known_alts),
    }


def drop_older_than(matches: List[Dict[str, Any]], since_timestamp: int) -> List[Dict[str, Any]]:
    """--since for results: forum posts (old cached ones included) link replays of any age, so games played before the
    cutoff are left out here. The replay upload time decides, else the record's date; a game with neither is kept."""
    if not since_timestamp:
        return matches
    out = []
    for m in matches:
        played = to_unix_timestamp(m.get("uploadtime")) or to_unix_timestamp(m.get("date"))
        if played is None or played >= since_timestamp:
            out.append(m)
    return out


def build_alt_report(alts_map: Dict[str, str], confirmed: List[Dict[str, Any]],
                     origins: Dict[str, Dict[str, Any]], target_cid: str) -> List[Dict[str, Any]]:
    """One row per scouted name: how it was attached and how many confirmed games were played as that name.

    Case and clan-tag variants of a name ("Aiko Plum", "lokeropapobom ☬") count toward the same row; names
    that do not match any row are grouped under "(other names)". Sorted by games, the target first.
    """
    stats: Dict[str, Dict[str, int]] = {cid: {"games": 0, "wins": 0, "losses": 0, "ties": 0} for cid in alts_map}
    other = {"games": 0, "wins": 0, "losses": 0, "ties": 0}
    for m in confirmed:
        pid = to_id(m.get("player"))
        row = stats.get(pid) or stats.get(to_id(strip_clan_tag(m.get("player") or "")))
        row = row if row is not None else other
        row["games"] += 1
        key = {"WIN": "wins", "LOSS": "losses", "TIE": "ties"}.get(m.get("result"))
        if key:
            row[key] += 1
    report = [{"name": alts_map[cid], "id": cid, **st, "origin": origins.get(cid) or {"rule": "unknown"}}
              for cid, st in stats.items()]
    if other["games"]:
        report.append({"name": "(other names)", "id": "", **other, "origin": {"rule": "name matched by context"}})
    report.sort(key=lambda r: (r["id"] != target_cid, -r["games"], r["name"].lower()))
    return report


def run_pipeline(
    player: str,
    format_tier: str,
    since: Union[str, int] = 0,
    subforums: Optional[List[str]] = None,
    crawl_approved: bool = False,
    dry_run: bool = False,
    db: Optional[ScoutingDB] = None,
    delay: float = 1.0,
    max_alt_rounds: int = 5,
    search_fetcher: Optional[Callable] = None,
    log_fetcher: Optional[Callable] = None,
    crawler: Optional[SmogonCrawler] = None,
    max_requests: Optional[int] = None,
    auto_confirm: bool = False,
    no_format_filter: bool = False,
    max_replay_fetches: Optional[int] = 25,
    title_contains: Optional[List[str]] = None,
    title_exclude: Optional[List[str]] = None,
    user_alts: Optional[List[str]] = None,
    auto_alts: bool = False,
    max_thread_pages: int = 5,
    truncate_to_cap: bool = False,
    bot_alts: bool = False,
    alt_deadline: Optional[float] = None,
    alt_discoverer: Optional[Callable] = None,
    replay_workers: int = 1,
    pairing_first: bool = False,
    exclude_alts: Optional[List[str]] = None,
    ignore_stored_alts: bool = False,
    thread_include: Optional[List[str]] = None,
    include_usage_threads: bool = False,
    include_probable: bool = False,
    crawl_seconds: Optional[float] = None,
) -> Dict[str, Any]:
    """Executes the full Scout Core pipeline data flow:

    1. Checks candidate subforums and crawl approval (does not crawl without approval).
    2. Crawls approved subforums via crawler.py, extracting posts, replay links, round labels, post URLs.
    3. Runs the Alt Discovery Loop: queries search.json for player and all discovered alts,
       fetching missing replay logs through the cache (never re-fetching cached replays).
    4. Parses replay logs and classifies matches into Confirmed vs Unconfirmed.
    5. Returns structured dictionary conforming to Excel output stage specifications.
    """
    if db is None:
        db = ScoutingDB(DEFAULT_DB_PATH)

    if search_fetcher is None:
        if max_requests == 0 and db is not None:
            # --max-requests 0 means "no network at all" (scout-cli --cache-only): the Showdown search is answered from
            # the replays already stored, never from replay.pokemonshowdown.com/search.json
            def search_fetcher(player, format_tier, since_timestamp=0, delay=0.0, _db=db):
                return _db.find_cached_replays_for_players({to_id(player)}, format_tier, since_timestamp)
            logger.info("offline run (max_requests=0): Showdown search is read from the replay cache")
        else:
            search_fetcher = fetch_replay_search

    if log_fetcher is None:
        log_fetcher = fetch_replay_log

    since_timestamp = parse_since_timestamp(since)
    if db is not None:
        db.include_usage_threads = bool(include_usage_threads)  # default: usage-stats threads are never read

    # Track discovered alts: canonical_id -> display_name
    discovered_alts: Dict[str, str] = {to_id(player): player}
    if not ignore_stored_alts:  # opt-in: the stored rows are neither read nor deleted, alts come from evidence only
        for alt in db.get_player_alts(player):
            discovered_alts[to_id(alt)] = alt

    # Bot alts already applied on earlier runs join like player_alts do (forum search, pairings),
    # but are kept out of the MatchClassifier constructor so they are never persisted to player_alts.
    bot_alt_ids: set[str] = set()
    bot_alt_rows: List[Dict[str, Any]] = []
    if bot_alts:
        for row in db.get_bot_alts(player, "applied"):
            discovered_alts[row["alt_id"]] = row["alt_name"]
            bot_alt_ids.add(row["alt_id"])
            bot_alt_rows.append(row)

    user_alt_ids = set()
    if user_alts:
        for ua in user_alts:
            ua_clean = str(ua).strip()
            ua_id = to_id(ua_clean)
            if ua_id:
                user_alt_ids.add(ua_id)
                discovered_alts[ua_id] = ua_clean

    # Alt precision: --exclude-alt names and the names of every other scouted player never become alts of this
    # target (a user-asserted --alt overrides the second rule, never the first). Stored rows stay in player_alts;
    # they are only skipped for this run, so nothing is searched, counted or merged for them.
    target_cid = to_id(player)
    exclude_ids = {to_id(x) for x in (exclude_alts or []) if to_id(x)} - {target_cid}
    own = {"protected": {}, "conflicts": []}
    if db:
        with db.get_connection() as _conn:
            own = ownership_for(_conn, player)
    protected_map = {k: v for k, v in own["protected"].items() if k not in user_alt_ids and k != target_cid}
    protected_ids = set(protected_map)
    alt_conflicts = [c for c in own["conflicts"] if c["id"] not in user_alt_ids]
    blocked_alts: Dict[str, Dict[str, str]] = {}
    for cid in list(discovered_alts):
        if cid == target_cid:
            continue
        why = "excluded (--exclude-alt)" if cid in exclude_ids else (protected_map.get(cid, "") if cid in protected_ids else "")
        if why:
            blocked_alts[cid] = {"name": discovered_alts.pop(cid), "reason": why}
            bot_alt_ids.discard(cid)
    bot_alt_rows = [r for r in bot_alt_rows if r["alt_id"] not in blocked_alts]

    # -------------------------------------------------------------
    # Step 1: Smogon Forum Crawling (Only if crawl_approved is True)
    # -------------------------------------------------------------
    forum_posts: List[Dict[str, Any]] = []
    threads_map: Dict[str, Any] = {}
    pf_gate: Optional[PairingGate] = None
    pairing_first_info: Optional[Dict[str, Any]] = None
    forum_search_names = [name for cid, name in discovered_alts.items() if cid not in user_alt_ids]
    crawl_results: Dict[str, Any] = {}

    if subforums and crawl_approved:
        logger.info(f"Crawling {len(subforums)} approved subforums (since={since_timestamp})...")
        if crawler is None:
            crawler = build_scope_crawler(
                db, target_format=format_tier, delay=delay, dry_run=dry_run, max_requests=max_requests,
                crawl_seconds=crawl_seconds, no_format_filter=no_format_filter, title_contains=title_contains,
                title_exclude=title_exclude, max_thread_pages=max_thread_pages)
        else:
            if hasattr(crawler, "max_thread_pages"):
                crawler.max_thread_pages = max_thread_pages
            if crawl_seconds is not None:
                crawler.crawl_seconds = crawl_seconds
        if getattr(crawler, "target_format", None) is None:
            crawler.target_format = format_tier
        if thread_include:  # threads matching --thread-include pass the title filter (every thread is read to its last page)
            crawler.deep_patterns = compile_patterns(thread_include)

        # (every thread is read to its last page; paired threads are only remembered here)
        crawler.player_ids = {cid for cid in discovered_alts if cid}
        if bot_alts:
            crawler.player_ids |= set(forum_alias_ids(db, player, crawler.player_ids))
        crawler.paired_thread_ids = paired_thread_ids(db.get_all_posts(), crawler.player_ids)

        if pairing_first:
            # Needs the forum aliases (pairings use the forum name); without them crawl exactly as without the flag.
            alias_map, aliases_ok = load_aliases(db, player, list(discovered_alts))
            if aliases_ok:
                pf_gate = PairingGate(discovered_alts.keys(), alias_map.keys())
                crawler.thread_page_gate = pf_gate
            else:
                pairing_first_info = {"active": False, "reason": "forum aliases unavailable"}
                logger.warning("Pairing-first requested but forum aliases are unavailable; crawling as usual")

        crawl_kwargs = {"since_timestamp": since_timestamp}
        if no_format_filter:
            crawl_kwargs["no_format_filter"] = no_format_filter
        if title_contains:
            crawl_kwargs["title_contains"] = title_contains
        if title_exclude:
            crawl_kwargs["title_exclude"] = title_exclude
        if max_thread_pages != 5:
            crawl_kwargs["max_thread_pages"] = max_thread_pages
        _t_crawl = time.monotonic()
        crawl_results = crawler.crawl(subforums, **crawl_kwargs)
        log_timing("forum_crawl", _t_crawl)
        threads_map = crawl_results.get("threads", {})

        # Load posts matching player or known alts from DB or crawl
        forum_posts = db.find_posts_for_player(forum_search_names)
    else:
        # Check if DB has existing cached posts for this player
        cached_player_posts = db.find_posts_for_player(forum_search_names)
        if cached_player_posts:
            forum_posts = cached_player_posts

    # Forum pairings may override "another scouted player" for a name that was only ever scouted by itself
    # (alt_override). Checked after the crawl, so this run's posts count; nothing is stored.
    overrides = {} if dry_run or not db else guard_overrides(db, player, protected_map, exclude_ids | user_alt_ids)
    for cid, info in overrides.items():
        protected_map.pop(cid, None)
        protected_ids.discard(cid)
        blocked_alts.pop(cid, None)
        bot_alt_ids.discard(cid)
        discovered_alts[cid] = info["name"]
        logger.info(f"'{info['name']}' merged: {info.get('label', OVERRIDE_LABEL)}, {info['threads']} pairing threads")
    bot_alt_rows = [r for r in bot_alt_rows if r["alt_id"] not in overrides]

    # Also add opponent-authored posts with replay links from matching thread pairings
    existing_post_ids = {p.get("post_id") for p in forum_posts if p.get("post_id")}
    known_target_ids = {cid for cid in discovered_alts.keys() if cid}
    forum_alias_map: Dict[str, str] = {}
    if bot_alts and db:
        # Forum-side aliases ("formerly X" title) only recognise the player's pairings when admitting
        # opponent-authored posts below; they are never Showdown names and never searched.
        forum_alias_map = forum_alias_ids(db, player, known_target_ids)
        known_target_ids = known_target_ids | set(forum_alias_map)
    thread_admitted_cache: Dict[str, set] = {}  # thread -> authors paired against the target there

    candidate_posts = db.get_posts_with_replay_links() if db else []
    for cand in candidate_posts:
        pid = cand.get("post_id")
        if pid and pid in existing_post_ids:
            continue
        if not cand.get("replay_links"):
            continue
        author_id = to_id(cand.get("author"))
        if not author_id:
            continue
        tid = cand.get("thread_id")
        if not tid:
            continue

        if tid not in thread_admitted_cache:
            t_pairings = []
            t_posts = db.get_posts_for_thread(tid) if db else []
            for tp in t_posts:
                text_raw = tp.get("text_raw")
                if text_raw:
                    t_pairings.extend(extract_pairings_from_text(text_raw))
            thread_admitted_cache[tid] = opponents_in_pairings(t_pairings, known_target_ids)

        if author_id in thread_admitted_cache[tid]:
            forum_posts.append(cand)
            if pid:
                existing_post_ids.add(pid)

    # Extract thread titles for thread_id lookups
    for p in forum_posts:
        tid = p.get("thread_id")
        if tid and tid not in threads_map:
            t = db.get_thread(tid)
            if t:
                threads_map[tid] = t

    all_pairing_posts = []
    if db:
        all_pairing_posts = db.get_all_posts()
    if not all_pairing_posts and forum_posts:
        all_pairing_posts = forum_posts

    # Revalidation (SCOUT_BOT_ALTS only): a stored applied "pairing" alt is re-checked with the current rules
    # (R1-R4), so alts admitted under the old, weaker rule stop being applied. A failing row is used as a
    # candidate from now on (written back through the normal upsert path); rows that still pass are untouched.
    revalidated_out: List[str] = []
    if bot_alts and not dry_run and all_pairing_posts:
        titles_by_thread = load_thread_titles(db.db_path)
        removed_now = [r["alt_id"] for r in db.get_bot_alts(player, "removed")]
        for row in list(bot_alt_rows):
            if row.get("source") != "pairing":
                continue
            rid_ = row["alt_id"]
            trusted_ids = [c for c in discovered_alts if c != rid_ and c not in bot_alt_ids | user_alt_ids | set(overrides)]
            ok_, ev_ = forum_linked_support(
                row["alt_name"], player, [c for c in discovered_alts if c != rid_], all_pairing_posts, db,
                removed_now, trusted_ids=trusted_ids, thread_titles=titles_by_thread or None,
            )
            if ok_:
                continue
            bot_alt_rows.remove(row)
            bot_alt_ids.discard(rid_)
            discovered_alts.pop(rid_, None)
            revalidated_out.append(rid_)
            db.demote_bot_alt(player, rid_, {**ev_, "reject": f"revalidated:{ev_.get('detail') or ev_.get('reject')}"})
            logger.info(f"Bot alt '{row['alt_name']}' no longer passes the alt rules; now a candidate")

    auto_res = None
    auto_alt_ids: set[str] = set()
    if auto_alts:
        auto_res = discover_auto_alts(
            target=player,
            db_or_rows=db,
            forum_posts=all_pairing_posts,
            known_alt_ids=list(discovered_alts.keys()),
        )
        for cand_id, cand_info in auto_res.get("strong", {}).items():
            cand_name = cand_info.get("name")
            if not cand_name or re.search(r"\s+vs\.?$", cand_name.strip(), re.IGNORECASE):
                continue
            cand_cid = to_id(cand_name)
            if cand_cid and cand_cid not in exclude_ids and cand_cid not in protected_ids:
                discovered_alts[cand_cid] = cand_name
                auto_alt_ids.add(cand_cid)

    # Bot alts (opt-in): stored in bot_alts, applied in memory only, never written to player_alts.
    alt_origins: Dict[str, Dict[str, Any]] = {}  # how each alt was first attached in this run's alt rounds
    alt_origins.update({cid: {"rule": info.get("label", OVERRIDE_LABEL)} for cid, info in overrides.items()})
    bot_search_cache: Dict[str, List[Dict[str, Any]]] = {}
    bot_search_truncated: Dict[str, bool] = {}
    alt_stats: Dict[str, Any] = {}  # shared budget of discovery pass one and the post-fetch pass two
    recheck_candidates: List[Dict[str, Any]] = []  # self-declared candidates that had too few cached logs
    if bot_alts:
        if not dry_run:
            # Only the real discoverer takes the extra arguments; injected test doubles are called as before.
            extra_discover = ({"stats": alt_stats, "forum_alias_ids": list(forum_alias_map),
                               "untrusted_ids": sorted(bot_alt_ids | user_alt_ids | set(overrides))}
                              if alt_discoverer is None else {})
            decisions = (alt_discoverer or discover_bot_alts)(
                target=player,
                db_path=db.db_path,
                forum_posts=all_pairing_posts,
                known_alt_ids=list(discovered_alts.keys()),
                format_tier=format_tier,
                since_timestamp=since_timestamp,
                db_or_rows=db,
                deadline=alt_deadline,
                removed_ids=([r["alt_id"] for r in db.get_bot_alts(player, "removed")]
                             + sorted(exclude_ids | protected_ids)),
                **extra_discover,
            )
            recheck_candidates = [
                d for d in decisions
                if d.get("source") == "declared" and d.get("status") == "candidate"
                and (d.get("evidence") or {}).get("reject") == "below_threshold"
            ]
            decisions = [d for d in decisions if d["id"] not in exclude_ids | protected_ids]
            for d in decisions:
                db.upsert_bot_alt(player, d["name"], d["id"], d["source"], d["status"], d["evidence"])
                if d["status"] == "applied":
                    discovered_alts[d["id"]] = d["name"]
                    bot_alt_ids.add(d["id"])
                    bot_alt_rows.append(
                        {"alt_id": d["id"], "alt_name": d["name"], "source": d["source"], "evidence": d["evidence"]}
                    )
                    if d["search_items"]:
                        bot_search_cache[d["id"]] = d["search_items"]

    # -------------------------------------------------------------
    # Step 2: Alt Discovery Loop & Showdown Search
    # -------------------------------------------------------------
    searched_alts: set[str] = set()
    all_search_replays: List[Dict[str, Any]] = []
    seen_replay_ids: set[str] = set()
    search_replay_ids: set[str] = set()
    forum_replay_ids: set[str] = set()

    _t_search = time.monotonic()
    for round_num in range(max_alt_rounds):
        unsearched = [name for cid, name in discovered_alts.items() if cid not in searched_alts]
        if not unsearched:
            break

        logger.info(f"Alt Discovery Round {round_num + 1}: searching for {unsearched}")

        for alt_name in unsearched:
            cid = to_id(alt_name)
            searched_alts.add(cid)

            if dry_run:
                replays_batch = []
            elif cid in bot_search_cache:
                replays_batch = bot_search_cache[cid]  # reuse the verification search: no extra request
            elif cid in bot_alt_ids:
                bres = bounded_replay_search(
                    alt_name, format_tier, since_timestamp,
                    deadline=alt_deadline, max_pages=BOT_ALT_SEARCH_PAGES,
                )
                replays_batch = bres["items"]  # past the deadline this is [] and the alt is searched next run
                bot_search_truncated[cid] = bool(bres.get("truncated") or bres.get("skipped"))
            else:
                replays_batch = search_fetcher(
                    player=alt_name,
                    format_tier=format_tier,
                    since_timestamp=since_timestamp,
                    delay=delay,
                )

            for item in replays_batch:
                rid = extract_replay_id(item.get("id", ""))
                if rid:
                    search_replay_ids.add(rid)
                    if rid not in seen_replay_ids:
                        seen_replay_ids.add(rid)
                        all_search_replays.append(item)

        # Collect replay IDs from forum posts as well
        for post in forum_posts:
            links = post.get("replay_links", [])
            if isinstance(links, str):
                try:
                    links = json.loads(links)
                except Exception:
                    links = [links]
            for link in links:
                rid = extract_replay_id(link)
                if rid:
                    forum_replay_ids.add(rid)
                    seen_replay_ids.add(rid)

        # Run intermediate classification pass to discover new alts
        classifier_known = [name for cid, name in discovered_alts.items()
                            if cid not in auto_alt_ids and cid not in bot_alt_ids and cid not in overrides]
        classifier = MatchClassifier(
            target_player=player,
            db=db,
            known_alts=classifier_known,
            target_format=format_tier,
            user_alts=user_alts,
            exclude_ids=exclude_ids,
            protected_ids=protected_map,
            origin_hints=alt_origins,
            ignore_stored=ignore_stored_alts,
        )
        for aid in sorted(auto_alt_ids | bot_alt_ids | set(overrides)):
            if aid in discovered_alts:
                classifier.add_alt(discovered_alts[aid], persist=False)

        if forum_posts:
            classifier.process_forum_posts(forum_posts, threads_map=threads_map)
        if all_search_replays:
            classifier.process_search_replays(all_search_replays)

        current_alts = classifier.get_scouted_alts()
        new_alts_found = False
        for oid, org in classifier.alt_origin.items():
            if not str(org.get("rule", "")).startswith(("stored", "known")):
                alt_origins.setdefault(oid, org)  # found by a rule this run
        for bid, why in classifier.blocked.items():
            blocked_alts.setdefault(bid, {"name": bid, "reason": why})
        for alt_cid, alt_display in current_alts.items():
            if alt_cid not in discovered_alts:
                discovered_alts[alt_cid] = alt_display
                new_alts_found = True

        if not new_alts_found:
            # No new alts discovered in this round; stop loop
            break
    log_timing("showdown_search_and_alt_rounds", _t_search)

    # -------------------------------------------------------------
    # Step 2b: Confirm and fetch missing replay logs
    # -------------------------------------------------------------
    missing_replay_ids = []
    skipped_format_count = 0
    if not dry_run:
        missing_search = []
        missing_forum = []
        for rid in seen_replay_ids:
            if not db.get_replay(rid):
                if rid in search_replay_ids:
                    missing_search.append(rid)
                else:
                    if rid in forum_replay_ids:
                        fmt = extract_format_from_replay_id(rid)
                        if fmt and to_id(fmt) != to_id(format_tier):
                            skipped_format_count += 1
                            continue
                    missing_forum.append(rid)

        missing_replay_ids = sorted(missing_search) + sorted(missing_forum)

        if skipped_format_count > 0:
            logger.info(
                f"Skipped {skipped_format_count} forum-linked replays whose format does not match '{format_tier}'"
            )

    replay_fetch_truncated = None
    if missing_replay_ids and not dry_run:
        search_requests_made = len(searched_alts)
        n_missing = len(missing_replay_ids)
        will_fetch = min(n_missing, max_replay_fetches) if max_replay_fetches is not None else n_missing
        print(f"\nShowdown search complete. {len(seen_replay_ids)} replays found, "
              f"{n_missing} logs missing from cache.")
        print(f"Requests so far: {search_requests_made}. "
              f"Replay log fetches needed: {n_missing} (cap: {max_replay_fetches}, will fetch {will_fetch}). "
              f"Total: ~{search_requests_made + will_fetch}.")

        exceeds_cap = max_replay_fetches is not None and len(missing_replay_ids) > max_replay_fetches
        # truncate_to_cap (opt-in): with --yes an over-cap run is truncated instead of prompting/skipping
        should_prompt = (not auto_confirm) or (exceeds_cap and not truncate_to_cap)

        if should_prompt:
            if sys.stdin.isatty():
                confirm = input("Fetch missing replay logs? [y/N]: ").strip().lower()
                if confirm not in ("y", "yes"):
                    print("Skipping replay log fetching. Results will use cached data only.")
                    missing_replay_ids = []
            else:
                logger.warning("Non-interactive mode without --yes (or fetch count exceeds cap); skipping replay log fetch.")
                missing_replay_ids = []

        if missing_replay_ids and max_replay_fetches is not None and len(missing_replay_ids) > max_replay_fetches:
            unfetched_count = len(missing_replay_ids) - max_replay_fetches
            missing_replay_ids = missing_replay_ids[:max_replay_fetches]
            if truncate_to_cap:
                replay_fetch_truncated = {
                    "missing": n_missing,
                    "cap": max_replay_fetches,
                    "unfetched": unfetched_count,
                }
            logger.info(
                f"Capped replay fetches at {max_replay_fetches}; {unfetched_count} replay logs left unfetched"
            )

    if not dry_run:
        _t_replays = time.monotonic()
        if replay_workers > 1 and len(missing_replay_ids) > 1:
            # Showdown host only; results come back in input order, so saves happen in the serial order.
            fetched_logs = fetch_logs_in_order(missing_replay_ids, log_fetcher, workers=replay_workers, delay=delay)
        else:
            fetched_logs = ((rid, log_fetcher(rid, delay=delay)) for rid in missing_replay_ids)
        for rid, log_data in fetched_logs:
            if log_data:
                parsed = parse_replay_log(log_data)
                p1 = parsed["players"][0] if (parsed and parsed.get("players")) else ""
                p2 = parsed["players"][1] if (parsed and len(parsed.get("players", [])) > 1) else ""
                winner = parsed.get("winner") if parsed else ""
                uploadtime = parsed.get("uploadtime", 0) if parsed else 0
                fmt = parsed.get("formatid", format_tier) if parsed else format_tier
                db.save_replay(
                    replay_id=rid,
                    format_tier=fmt,
                    uploadtime=uploadtime,
                    players=[p1, p2],
                    winner=winner,
                    log_data=log_data,
                )
        log_timing("replay_fetch", _t_replays)

        # Pass two (SCOUT_BOT_ALTS only): a self-declared alt that had too few cached logs when discovery ran
        # (discovery precedes the fetch) is re-checked now that this run cached more. Nothing has been
        # shown yet, so the report built in Step 3 counts it consistently. Its Showdown ladder games are
        # searched from the next run on (search_pending).
        if bot_alts and recheck_candidates and missing_replay_ids:
            for d in reevaluate_candidates(
                target=player,
                candidates=recheck_candidates,
                forum_posts=all_pairing_posts,
                known_alt_ids=list(discovered_alts.keys()),
                format_tier=format_tier,
                since_timestamp=since_timestamp,
                db_or_rows=db,
                deadline=alt_deadline,
                removed_ids=[r["alt_id"] for r in db.get_bot_alts(player, "removed")],
                stats=alt_stats,
                untrusted_ids=sorted(bot_alt_ids),
                thread_titles=load_thread_titles(db.db_path),
            ):
                db.upsert_bot_alt(player, d["name"], d["id"], d["source"], d["status"], d["evidence"])
                if d["status"] == "applied":
                    discovered_alts[d["id"]] = d["name"]
                    bot_alt_ids.add(d["id"])
                    bot_alt_rows.append(
                        {"alt_id": d["id"], "alt_name": d["name"], "source": d["source"], "evidence": d["evidence"]}
                    )

    # Cache sweep (SCOUT_BOT_ALTS only, zero requests): a cached log of this format naming the target or an applied
    # alt that neither a forum post nor the Showdown search returned (e.g. fetched by another player's run) used to be
    # ignored. Flag off: nothing changes.
    swept_replays = 0
    if bot_alts and not dry_run and db:
        have = {extract_replay_id(i.get("id", "")) for i in all_search_replays}
        have |= forum_replay_ids
        for item in db.find_cached_replays_for_players(set(discovered_alts), format_tier, since_timestamp):
            rid = extract_replay_id(item.get("id", ""))
            if rid and rid not in have:
                have.add(rid)
                all_search_replays.append(item)
                swept_replays += 1

    # -------------------------------------------------------------
    # Step 3: Final Classification & Output Assembly
    # -------------------------------------------------------------
    _t_classify = time.monotonic()

    def classify(added: Dict[str, Tuple[str, str]]) -> MatchClassifier:
        classifier_known = [name for cid, name in discovered_alts.items()
                            if cid not in auto_alt_ids and cid not in bot_alt_ids and cid not in overrides]
        final_classifier = MatchClassifier(
            target_player=player,
            db=db,
            known_alts=classifier_known,
            target_format=format_tier,
            user_alts=user_alts,
            exclude_ids=exclude_ids,
            protected_ids=protected_map,
            origin_hints=alt_origins,
            ignore_stored=ignore_stored_alts,
        )

        if auto_alts and auto_res:
            for cand_id, cand_info in auto_res.get("strong", {}).items():
                cand_name = cand_info.get("name")
                if cand_name and to_id(cand_name) not in exclude_ids | protected_ids:
                    cand_cid = to_id(cand_name)
                    already_in_db = (cand_cid in {to_id(a) for a in db.get_player_alts(player)}) if db else False
                    final_classifier.add_alt(cand_name, persist=not dry_run)
                    if not dry_run:
                        if db:
                            now_in_db = cand_cid in {to_id(a) for a in db.get_player_alts(player)}
                            if now_in_db and not already_in_db:
                                print(f"[AUTO-ALTS] Saved new alt '{cand_name}' to player_alts for '{player}' (persisted for future runs)")
                    else:
                        if cand_cid in final_classifier.scouted_alts and cand_cid not in final_classifier.user_alts:
                            print(f"[AUTO-ALTS] Dry-run: '{cand_name}' applied in-memory only (not persisted to player_alts)")

        for cid, info in sorted(overrides.items()):
            final_classifier.add_alt(info["name"], persist=False, origin={"rule": info.get("label", OVERRIDE_LABEL)})

        for row in bot_alt_rows:
            final_classifier.add_alt(row["alt_name"], persist=False,  # never written to player_alts
                                     origin={"rule": f"bot alt ({row.get('source')})"})

        for cid, (name, label) in sorted(added.items()):
            final_classifier.add_alt(name, persist=False, origin={"rule": label})

        if forum_posts:
            final_classifier.process_forum_posts(forum_posts, threads_map=threads_map)
        if all_search_replays:
            final_classifier.process_search_replays(all_search_replays)
        return final_classifier

    final_classifier = classify({})

    # Second signal (alt_teammatch): pairing evidence plus the same teams. Cached data only, nothing stored.
    candidates: List[Dict[str, Any]] = []
    added: Dict[str, Tuple[str, str]] = {}
    if db and not dry_run:
        skip = {cid: "excluded (--exclude-alt)" for cid in exclude_ids}
        skip.update({r["alt_id"]: "removed alt" for r in db.get_bot_alts(player, "removed")})
        candidates = find_candidates(
            db, player, drop_older_than(final_classifier.get_confirmed_matches(), since_timestamp),
            final_classifier.get_scouted_alts(), protected_map, skip, format_tier, since_timestamp)
        added = {r["id"]: (r["name"], r.get("label") or TEAM_LABEL) for r in candidates if r["promoted"]}
        if include_probable:
            added.update({r["id"]: (r["name"], PROBABLE_LABEL)
                          for r in candidates if not r["promoted"] and not r["never"]})
    if added:
        have = {extract_replay_id(i.get("id", "")) for i in all_search_replays}
        for item in db.find_cached_replays_for_players(set(added), format_tier, since_timestamp):
            if extract_replay_id(item.get("id", "")) not in have:
                all_search_replays.append(item)
        final_classifier = classify(added)

    final_classifier.label_pairing_matches(posts=all_pairing_posts, threads_map=threads_map)

    posts_by_id = {}
    pairings_by_thread = {}
    post_pairings = []
    for p in all_pairing_posts:
        pid = p.get("post_id")
        if pid:
            posts_by_id[str(pid)] = p
            posts_by_id[pid] = p
        tid = str(p.get("thread_id") or "")
        pairs = []
        if tid:
            text = p.get("text_raw") or p.get("content") or ""
            if text:
                pairs = extract_pairings_from_text(text)
                if pairs:
                    pairings_by_thread.setdefault(tid, []).extend(pairs)
        if pid:
            post_pairings.append({
                "post_id": pid,
                "round_label": p.get("round_label"),
                "thread_id": tid,
                "pairs": pairs or [],
            })

    for tid, tinfo in (threads_map or {}).items():
        if isinstance(tinfo, dict):
            title = tinfo.get("title") or ""
            if title and str(tid):
                pairs = extract_pairings_from_text(title)
                if pairs:
                    pairings_by_thread.setdefault(str(tid), []).extend(pairs)

    confirmed = drop_older_than(final_classifier.get_confirmed_matches(), since_timestamp)
    unconfirmed = drop_older_than(final_classifier.get_unconfirmed_matches(), since_timestamp)
    for m in confirmed:
        t_title = m.get("thread_title")
        if not t_title and m.get("thread_id"):
            t_info = threads_map.get(m["thread_id"]) or (db.get_thread(m["thread_id"]) if db else None)
            if t_info:
                t_title = t_info.get("title")
                m["thread_title"] = t_title
        if t_title:
            t_title = str(t_title).strip()
            if t_title and t_title not in m.get("why_it_counts", ""):
                base_why = m.get("why_it_counts") or f"Player '{m.get('player')}' matches target player '{player}'"
                m["why_it_counts"] = f"{base_why}; found in thread '{t_title}'"

    labels = {cid: label for cid, (_, label) in added.items()}
    labels.update({cid: info.get("label", OVERRIDE_LABEL) for cid, info in overrides.items()})
    for m in confirmed:
        player_ids = {to_id(m.get("player")), to_id(strip_clan_tag(m.get("player") or ""))}
        for cid in sorted(player_ids & set(labels))[:1]:
            m["why_it_counts"] = f"{labels[cid]}: {m.get('why_it_counts', '')}"

    thread_filter_info = None
    if thread_include:
        patterns = compile_patterns(thread_include)
        confirmed, thread_filter_info = filter_confirmed(confirmed, patterns, len(unconfirmed))
        _titles: Dict[str, str] = {}

        def _title_of(tid: str) -> str:
            if tid not in _titles:
                info_ = threads_map.get(tid) or (db.get_thread(tid) if db else None) or {}
                _titles[tid] = str(info_.get("title") or "")
            return _titles[tid]

        week_pairings = build_week_pairings(all_pairing_posts, _title_of, extract_pairings_from_text)
        label_weeks(confirmed, week_pairings, final_classifier.get_scouted_alts().keys(),
                    build_replay_weeks(all_pairing_posts, _title_of))

    alts_map = final_classifier.get_scouted_alts()
    alts_map = {k: v for k, v in alts_map.items() if k == to_id(player) or is_plausible_alt_name(v)}
    alts_list = sorted(list(alts_map.values()))
    for bid, why in final_classifier.blocked.items():
        blocked_alts.setdefault(bid, {"name": bid, "reason": why})
    alt_report = build_alt_report(alts_map, confirmed, final_classifier.alt_origin, target_cid)
    showdown_names_used = sorted(list({m["player"] for m in confirmed if m.get("player")}))

    suggested_alts = suggest_alts(
        target=player,
        known_alts=alts_list,
        unconfirmed=unconfirmed,
        posts_by_id=posts_by_id,
        pairings_by_thread=pairings_by_thread,
        post_pairings=post_pairings,
    )

    if bot_alts and db:
        probable_alt_hints(unconfirmed, posts_by_id, all_pairing_posts, player, discovered_alts.keys(),
                           forum_alias_map, [r["alt_id"] for r in db.get_bot_alts(player, "removed")])

    user_alt_ids = {to_id(ua) for ua in user_alts} if user_alts else set()
    target_id = to_id(player)
    if user_alts:
        scouted_alts_out = [
            {
                "name": a,
                "alt": a,
                "source": "user" if to_id(a) in user_alt_ids else ("primary" if to_id(a) == target_id else "inferred"),
            }
            for a in alts_list
        ]
    else:
        scouted_alts_out = alts_list

    wins = sum(1 for m in confirmed if m.get("result") == "WIN")
    losses = sum(1 for m in confirmed if m.get("result") == "LOSS")
    ties = sum(1 for m in confirmed if m.get("result") == "TIE")
    unknown = sum(1 for m in unconfirmed if m.get("result") == "UNKNOWN")
    missing_log = sum(1 for m in unconfirmed if m.get("why_not_counted") in ("Replay log missing or empty", "replay log missing"))

    res = {
        "target_player": player,
        "format": format_tier,
        "since": str(since),
        "since_timestamp": since_timestamp,
        "scouted_alts": scouted_alts_out,
        "scouted_alts_map": alts_map,
        "alt_report": alt_report,
        "alt_conflicts": alt_conflicts,
        "blocked_alts": [{"id": k, **v} for k, v in sorted(blocked_alts.items())],
        "showdown_names_used": showdown_names_used,
        "confirmed": confirmed,
        "unconfirmed": unconfirmed,
        "suggested_alts": suggested_alts,
        "stats": {
            "total_games": len(confirmed),
            "total_replays": len(confirmed) + len(unconfirmed),
            "confirmed_count": len(confirmed),
            "unconfirmed_count": len(unconfirmed),
            "wins": wins,
            "losses": losses,
            "ties": ties,
            "unknown": unknown,
            "missing_log": missing_log,
            "other_format": final_classifier.other_format_count,
            "alts": len(alts_list),
        },
    }
    if overrides:
        res["guard_overrides"] = [overrides[cid] for cid in sorted(overrides)]
    if candidates:
        res["alt_candidates"] = [dict(r, counted=labels.get(r["id"], "")) for r in candidates]
    if not include_usage_threads:
        usage_ids = set(crawl_results.get("usage_thread_ids") or [])
        if db:
            usage_ids |= db.usage_thread_ids()
        if usage_ids:
            res["skipped_usage_threads"] = len(usage_ids)
    if crawl_results.get("threads_skipped_discussion"):
        res["skipped_discussion_threads"] = crawl_results["threads_skipped_discussion"]
    if thread_filter_info:
        res["thread_filter"] = thread_filter_info
    if auto_alts:
        res["auto_alts"] = auto_res
    if pairing_first:
        res["pairing_first"] = pf_gate.summary() if pf_gate else (pairing_first_info or {"active": False})
    if bot_alts:
        res["swept_replays"] = swept_replays
        res["revalidated_out"] = revalidated_out
        res["bot_alts"] = [
            {
                "name": r["alt_name"],
                "alt_id": r["alt_id"],
                "source": r["source"],
                "evidence": r.get("evidence") or {},
                "search_truncated": bot_search_truncated.get(r["alt_id"], False),
            }
            for r in bot_alt_rows
        ]
    log_timing("classification", _t_classify)
    truncated_threads = crawl_results.get("truncated_threads", [])
    if truncated_threads:
        res["truncated_threads"] = truncated_threads
    if crawl_results.get("failed_pages"):
        res["failed_pages"] = crawl_results["failed_pages"]      # threads with pages that could not be fetched
    if replay_fetch_truncated:
        res["replay_fetch_truncated"] = replay_fetch_truncated
    return res
