#!/usr/bin/env python3
"""CLI entrypoint for Scout Core pipeline stage.

Usage:
    # List candidate tournament subforums
    python scout.py --list-subforums

    # Dry-run search for a player (zero network requests)
    python scout.py --player Alice --format gen9ou --dry-run

    # Full pipeline run with approved tournament crawl
    python scout.py --player Alice --format gen9ou --since 2026-01-01 --subforums 463 --crawl-approved --output alice.json

    # Crawl tournament subforums without filtering thread titles by format
    python scout.py --player Alice --format gen9ou --subforums 463 --crawl-approved --no-format-filter
"""

import sys
import os
import json
import argparse
import logging
import time

from alt_report import alt_games_lines
from thread_filter import compile_patterns, filter_lines
from config import DEFAULT_DB_PATH, SUBFORUMS_CONFIG_FILE
from db import ScoutingDB
from pipeline import (
    get_candidate_subforums,
    estimate_pipeline_requests,
    order_yield_first,
    run_pipeline,
)
from crawler import SmogonCrawler, build_scope_crawler, parse_since_timestamp, discover_subforums
from excel_writer import build_workbook
import team_finder
from subforum_filter import filter_candidates


def _since_year(since_ts):
    """Calendar year of a --since timestamp, or None when there is no cutoff."""
    if not since_ts:
        return None
    try:
        return time.gmtime(since_ts).tm_year
    except (OverflowError, OSError, ValueError):
        return None


def parse_args():
    parser = argparse.ArgumentParser(
        description="Scout Core: Pokémon Showdown and Smogon Tournament Scouting Pipeline",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--player",
        type=str,
        help="Target player's Showdown or Smogon username",
    )
    parser.add_argument(
        "--format",
        type=str,
        default="gen9ou",
        help="Format tier (e.g. gen9ou, gen9ubers, gen8ou). Default: gen9ou",
    )
    parser.add_argument(
        "--alt",
        type=str,
        action="append",
        default=[],
        help="User-asserted Showdown alt name for target player (repeatable, comma-separated)",
    )
    parser.add_argument(
        "--include-probable",
        action="store_true",
        default=False,
        help="Also count probable alts (forum pairing evidence without enough team overlap), labelled unconfirmed",
    )
    parser.add_argument(
        "--exclude-alt",
        type=str,
        action="append",
        default=[],
        help="Showdown name that must NOT be treated as an alt of the target in this run (repeatable, "
             "comma-separated). Stored player_alts rows are kept, only skipped for this run.",
    )
    parser.add_argument(
        "--thread-include",
        type=str,
        action="append",
        default=[],
        metavar="REGEX",
        help="Keep only confirmed games whose source thread title matches REGEX (case-insensitive, repeatable; "
             "commas are part of the regex). Stats, W-L-T, alt report and Excel use the kept games only; "
             "unconfirmed games are not filtered.",
    )
    parser.add_argument(
        "--include-usage-threads",
        action="store_true",
        default=False,
        help="DEBUGGING ONLY: also read usage-stats threads (see usage_threads.py). By default those threads are "
             "never read (no fetch, no cache read, no classification).",
    )
    parser.add_argument(
        "--ignore-stored-alts",
        action="store_true",
        default=False,
        help="Do not read the stored player_alts rows of the target in this run: alts come only from current "
             "evidence. The rows are kept (nothing is deleted).",
    )
    parser.add_argument(
        "--auto-alts",
        action="store_true",
        default=False,
        help="Find Showdown alts automatically from Smogon forum evidence already in the database (STRONG alts only are searched and saved; use --dry-run to avoid saving)",
    )
    parser.add_argument(
        "--since",
        type=str,
        default="0",
        help="Filter replays uploaded on or after date (YYYY-MM-DD) or unix timestamp",
    )
    parser.add_argument(
        "--subforums",
        type=str,
        help="Comma-separated candidate subforum numbers/IDs/URLs to crawl, or 'all' "
             "(all = yield-first order, see config.YIELD_FIRST_SUBFORUM_IDS)",
    )
    parser.add_argument(
        "--list-subforums",
        action="store_true",
        help="List candidate tournament subforums from config/cache and exit",
    )
    parser.add_argument(
        "--discover-subforums",
        action="store_true",
        help="Discover candidate tournament and archive subforums from Smogon forum index",
    )
    parser.add_argument(
        "--crawl-only",
        action="store_true",
        help="Run Smogon forum crawl only without player, Showdown, or replay processing",
    )
    parser.add_argument(
        "--crawl-approved",
        action="store_true",
        help="Explicitly approve crawling the specified Smogon tournament subforums",
    )
    parser.add_argument(
        "--no-format-filter",
        action="store_true",
        help="Disable format title filter during forum crawl so all threads are eligible",
    )
    parser.add_argument(
        "--title-contains",
        type=str,
        default=None,
        help="Filter threads whose title contains any of these comma-separated terms (case-insensitive)",
    )
    parser.add_argument(
        "--title-exclude",
        type=str,
        default=None,
        help="Skip threads whose title contains any of these comma-separated terms (case-insensitive)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulate execution making zero network requests and show request estimate",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=1.0,
        help="Delay in seconds between HTTP requests (default: 1.0)",
    )
    parser.add_argument(
        "--output",
        type=str,
        help="Path to save output JSON data",
    )
    parser.add_argument(
        "--excel",
        action="store_true",
        help="Generate Excel scouting report workbook in ./output",
    )
    parser.add_argument(
        "--pokepaste",
        action="store_true",
        help="Upload each Team Finder paste to pokepast.es (public) and link it in the workbook",
    )
    parser.add_argument(
        "--db",
        type=str,
        default=DEFAULT_DB_PATH,
        help=f"SQLite database path (default: {DEFAULT_DB_PATH})",
    )
    parser.add_argument(
        "-v", "--verbose",
        action="store_true",
        help="Enable verbose debug logging",
    )
    parser.add_argument(
        "--max-requests",
        type=int,
        default=None,
        help="Maximum number of HTTP requests for Smogon forum crawling",
    )
    parser.add_argument(
        "--crawl-seconds",
        type=float,
        default=None,
        help="Wall-clock time slice of the forum crawl in this run (the bot's runs use it to fit their timeout). "
             "The crawl stops between pages when it is spent and the next run continues from the cache.",
    )
    parser.add_argument(
        "--max-thread-pages",
        type=int,
        default=5,
        help="Maximum pages to crawl per forum thread (default: 5)",
    )
    parser.add_argument(
        "--max-replay-fetches",
        type=int,
        default=25,
        help="Maximum number of live replay-log fetches per run (default: 25)",
    )
    parser.add_argument(
        "--truncate-to-cap",
        action="store_true",
        default=False,
        help="With --yes: if more replay logs are missing than --max-replay-fetches, fetch only the first "
             "--max-replay-fetches instead of prompting or skipping all (default: off)",
    )
    parser.add_argument(
        "--pairing-first",
        action="store_true",
        default=False,
        help="Fetch pages 2+ of a thread only when the player (or a forum alias) is paired or posted on page 1. "
             "Needs the forum aliases; falls back to the normal crawl when they are unavailable (default: off)",
    )
    parser.add_argument(
        "--bot-alts",
        action="store_true",
        default=False,
        help="Apply bot-discovered alts (forum 'formerly' titles corroborated by replays, strong perspective "
             "alts). Stored in bot_alts, applied in memory only, never written to player_alts (default: off)",
    )
    parser.add_argument(
        "--alt-deadline",
        type=float,
        default=None,
        help="Unix timestamp after which bot-alt verification and searches are skipped (default: none)",
    )
    parser.add_argument(
        "--skip-offformat-subforums",
        action="store_true",
        default=False,
        help="With --subforums all: skip subforums whose name explicitly names another generation, tier, "
             "National Dex or an archive that ended before --since. Neutral names are always kept (default: off)",
    )
    parser.add_argument(
        "--replay-workers",
        type=int,
        default=1,
        help="Parallel workers for Showdown replay-log fetches only (1-4, default 1 = serial). "
             "Smogon forum requests always stay serial",
    )
    parser.add_argument(
        "-y", "--yes",
        action="store_true",
        help="Skip confirmation prompts (auto-approve replay log fetching)",
    )
    args = parser.parse_args()
    if args.max_thread_pages < 1:
        parser.error("--max-thread-pages must be at least 1")
    if not 1 <= args.replay_workers <= 4:
        parser.error("--replay-workers must be between 1 and 4")
    return args


def print_candidate_subforums(candidates):
    print("=" * 70)
    print("CANDIDATE TOURNAMENT SUBFORUMS")
    print("=" * 70)
    for idx, c in enumerate(candidates, 1):
        cached_str = "Cached" if c["cached"] else "Not Cached"
        print(f"[{idx:2d}] {c['name']:<35} (ID: {c['id']:<5} | {cached_str})")
        print(f"     URL: {c['url']}")
    print("=" * 70)
    print("To crawl any of these, specify their number or ID with --subforums <id> --crawl-approved")


def print_dry_run_estimate(player, format_tier, since, estimate, selected_subforums):
    print("\n" + "=" * 70)
    print("[DRY-RUN ESTIMATION]")
    print(f"Target Player: {player}")
    print(f"Format Tier:   {format_tier}")
    print(f"Since:         {since}")
    if selected_subforums:
        print(f"Subforums:     {', '.join(selected_subforums)}")
    else:
        print("Subforums:     None selected")
    print("-" * 70)
    print("Estimated HTTP Requests:")
    print(f"  - Showdown Replay Search: ~{estimate['search_requests']} requests")
    print(f"  - Smogon Forum Crawl:     ~{estimate['forum_requests']} requests")
    print(f"  - Missing Replay Logs:    ≥{estimate['replay_log_requests']} requests (lower bound)")
    print(f"  - TOTAL ESTIMATED:        ≥{estimate['total_estimated_requests']} requests (lower bound)")
    print("=" * 70 + "\n")


def print_summary(results):
    stats = results.get("stats", {})
    alts = results.get("scouted_alts", [])
    names_used = results.get("showdown_names_used", [])
    alts_display = [a.get("name", str(a)) if isinstance(a, dict) else str(a) for a in alts]

    print("\n" + "=" * 70)
    print("[SCOUT PIPELINE SUMMARY]")
    print("=" * 70)
    print(f"Target Player:      {results.get('target_player')}")
    print(f"Format Tier:        {results.get('format')}")
    print(f"Total Games:        {stats.get('total_games', 0)}")
    print(f"Wins:               {stats.get('wins', 0)}")
    print(f"Losses:             {stats.get('losses', 0)}")
    print(f"Ties:               {stats.get('ties', 0)}")
    print(f"Unknown:            {stats.get('unknown', 0)}")
    print(f"Alts Discovered:    {len(alts)} ({', '.join(alts_display)})")
    for _line in alt_games_lines(results):
        print(_line)
    if names_used:
        print(f"Showdown Names:     {', '.join(names_used)}")
    print(f"Unconfirmed Count:  {stats.get('unconfirmed_count', 0)}")
    truncated = results.get("truncated_threads", [])
    if truncated:
        first_5 = truncated[:5]
        details = ", ".join(
            f"{t.get('thread_id')} ('{t.get('title')}')" if t.get("title") else str(t.get("thread_id"))
            for t in first_5
        )
        if len(truncated) > 5:
            details += f", +{len(truncated) - 5} more"
        print(f"Truncated Threads:  {details}")
        print("  Note: already-stored threads are re-crawled only after a new post; raising --max-thread-pages alone will not re-fetch them.")
    rft = results.get("replay_fetch_truncated")
    if rft:
        print(f"Replay Fetches:     truncated to cap ({rft.get('cap')} of {rft.get('missing')} missing; "
              f"{rft.get('unfetched')} left unfetched)")
    print("=" * 70 + "\n")


def print_suggested_alts(suggested_alts):
    if not suggested_alts:
        return
    strong = suggested_alts.get("strong", {})
    weak = suggested_alts.get("weak", {})
    if not strong and not weak:
        return
    print("=" * 70)
    print("Suggested alts (not applied):")
    print("=" * 70)
    for category, items in [("strong", strong), ("weak", weak)]:
        if not items:
            continue
        print(f"[{category.upper()}]")
        for cand, info in items.items():
            disp_cand = info.get("candidate", cand)
            replays = info.get("replay_ids", [])
            replays_str = ", ".join(replays) if replays else "N/A"
            thread = info.get("thread_id") or "N/A"
            post_url = info.get("post_url") or "N/A"
            print(f"  - Candidate: {disp_cand} ({category})")
            print(f"    Replays:   {replays_str}")
            print(f"    Thread:    {thread}")
            print(f"    Post URL:  {post_url}")
    print("=" * 70 + "\n")


def print_auto_discovered_alts(result, dry_run=False):
    if not isinstance(result, dict) or "auto_alts" not in result:
        return
    auto_data = result.get("auto_alts") or {}
    strong = auto_data.get("strong") or {}
    weak = auto_data.get("weak") or {}

    print("[AUTO-DISCOVERED ALTS (--auto-alts)]")
    if not strong and not weak:
        print("(none found)")
        return

    status = (
        "dry-run: applied in memory only, NOT saved"
        if dry_run
        else "applied to Showdown search and saved"
    )
    for cand_id, cand_info in strong.items():
        name = cand_info.get("name") or cand_id
        signals = cand_info.get("signals") or []
        evidence = cand_info.get("evidence") or {}
        print(f"[STRONG] {name} ({cand_id}) - {status}")
        print(
            f"  A_PERSPECTIVE: link={evidence.get('link', '')}, "
            f"post_id={evidence.get('post_id', '')}, "
            f"side={evidence.get('side', '')}, "
            f"resolved player={name}"
        )
        print(
            f"  B_PAIRING (replay players): pairing={evidence.get('pairing', '')}, "
            f"opponent={evidence.get('opponent', '')}, "
            f"combatants={evidence.get('combatants', [])}"
        )
        if "C_RECURRENCE" in signals:
            print(f"  C_RECURRENCE: recurrence_count={evidence.get('recurrence_count', 0)}")
        d_res = evidence.get("d_result", "none")
        if d_res == "not evaluated":
            d_res_str = "not evaluated"
        elif d_res == "none":
            d_res_str = "no result claim"
        else:
            d_res_str = str(d_res)
        print(f"  D_RESULT: {d_res_str}")

    for cand_id, cand_info in weak.items():
        name = cand_info.get("name") or cand_id
        reason = cand_info.get("reason", "")
        print(f"[WEAK] Suggested (not applied): {name} - {reason}")


def main():
    args = parse_args()

    # Configure logging
    log_level = logging.DEBUG if args.verbose else logging.INFO
    logging.basicConfig(level=log_level, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    db = ScoutingDB(args.db)
    candidates = get_candidate_subforums(db=db)

    # 1. Handle --list-subforums
    if args.list_subforums:
        print_candidate_subforums(candidates)
        return 0

    # Handle --discover-subforums
    if args.discover_subforums:
        crawler = SmogonCrawler(
            db=db,
            delay=args.delay,
            dry_run=args.dry_run,
            max_requests=args.max_requests,
        )
        cached_index = db.get_cached_page("https://www.smogon.com/forums/")
        if args.dry_run and not (cached_index and cached_index.get("content")):
            print("would fetch https://www.smogon.com/forums/ (1 request)")
            return 0

        discovered = discover_subforums(
            crawler,
            save_to_file=not args.dry_run,
            output_path=SUBFORUMS_CONFIG_FILE,
        )
        if args.dry_run:
            print(f"[DRY RUN] Discovered {len(discovered)} subforums from cache with zero requests.")
        else:
            print(f"Discovered {len(discovered)} subforums. Saved to {SUBFORUMS_CONFIG_FILE}.")
        return 0

    if args.crawl_only:
        if not args.subforums or not args.subforums.strip():
            print("Error: --subforums is required when using --crawl-only.", file=sys.stderr)
            return 1
    elif not args.player:
        print("Error: --player is required (unless using --list-subforums, --discover-subforums, or --crawl-only)", file=sys.stderr)
        return 1

    since_ts = parse_since_timestamp(args.since)
    title_contains = (
        [t.strip().lower() for t in args.title_contains.split(",") if t.strip()]
        if args.title_contains
        else None
    )
    title_exclude = (
        [t.strip().lower() for t in args.title_exclude.split(",") if t.strip()]
        if args.title_exclude
        else None
    )

    user_alts = []
    if args.alt:
        for item in args.alt:
            for part in item.split(","):
                cleaned = part.strip()
                if cleaned and cleaned not in user_alts:
                    user_alts.append(cleaned)
    user_alts_param = user_alts if user_alts else None
    exclude_alts = []
    for item in args.exclude_alt:
        for part in item.split(","):
            cleaned = part.strip()
            if cleaned and cleaned not in exclude_alts:
                exclude_alts.append(cleaned)

    thread_include = [x for x in args.thread_include if x.strip()]
    try:
        compile_patterns(thread_include)
    except ValueError as exc:
        parser.error(str(exc))

    # Resolve selected subforums
    selected_subforum_urls = []
    skipped_subforums = []
    if args.subforums:
        raw_selections = [s.strip() for s in args.subforums.split(",")]
        if "all" in [s.lower() for s in raw_selections]:
            if not os.path.isfile(SUBFORUMS_CONFIG_FILE):
                print(
                    f"Error: subforums configuration file '{SUBFORUMS_CONFIG_FILE}' is missing. "
                    "Cannot resolve '--subforums all'. Run with --discover-subforums first or specify explicit subforum IDs.",
                    file=sys.stderr,
                )
                return 1
            selectable = candidates
            if args.skip_offformat_subforums:
                selectable, skipped_subforums = filter_candidates(
                    candidates, args.format, _since_year(since_ts))
                for s in skipped_subforums:
                    logging.getLogger("scout").info(
                        "[SKIP-SUBFORUM] %s (%s): %s", s["name"] or "(unnamed)", s["id"], s["reason"])
            selected_subforum_urls = [c["url"] for c in order_yield_first(selectable)]
        else:
            for s in raw_selections:
                matched = False
                # Strip full Smogon URL to a path for matching
                effective = s
                for prefix in ("https://www.smogon.com", "http://www.smogon.com",
                               "https://smogon.com", "http://smogon.com"):
                    if effective.lower().startswith(prefix):
                        effective = effective[len(prefix):]
                        break

                # Digits: match an exact ID first, then fall back to 1-based index
                if effective.isdigit():
                    for c in candidates:
                        if effective == c["id"]:
                            if c["url"] not in selected_subforum_urls:
                                selected_subforum_urls.append(c["url"])
                            matched = True
                            break
                    if not matched:
                        idx = int(effective)
                        if 1 <= idx <= len(candidates):
                            selected_subforum_urls.append(candidates[idx - 1]["url"])
                            matched = True
                if not matched:
                    for c in candidates:
                        if effective == c["id"] or effective in c["url"] or effective.lower() in c["name"].lower():
                            if c["url"] not in selected_subforum_urls:
                                selected_subforum_urls.append(c["url"])
                            matched = True
                            break
                if not matched:
                    print(f"Error: --subforums value '{s}' did not match any known subforum.", file=sys.stderr)
                    print("Valid subforum IDs:", file=sys.stderr)
                    for c in candidates:
                        print(f"  {c['id']:>5}  {c['name']:<40} {c['url']}", file=sys.stderr)
                    return 1

    # Handle --crawl-only mode
    if args.crawl_only:
        if not selected_subforum_urls:
            print("Error: --subforums must specify at least one valid subforum.", file=sys.stderr)
            return 1

        crawler = build_scope_crawler(
            db, target_format=args.format, delay=args.delay, dry_run=args.dry_run, max_requests=args.max_requests,
            crawl_seconds=args.crawl_seconds, no_format_filter=args.no_format_filter, title_contains=title_contains,
            title_exclude=title_exclude, max_thread_pages=args.max_thread_pages)
        crawler.cap_dry_run = True

        crawl_kwargs = {
            "since_timestamp": since_ts,
            "max_thread_pages": args.max_thread_pages,
        }
        if args.no_format_filter:
            crawl_kwargs["no_format_filter"] = args.no_format_filter
        if title_contains:
            crawl_kwargs["title_contains"] = title_contains
        if title_exclude:
            crawl_kwargs["title_exclude"] = title_exclude

        crawl_results = crawler.crawl(selected_subforum_urls, **crawl_kwargs)

        if args.dry_run:
            print("\n" + "=" * 70)
            print("[DRY-RUN ESTIMATION (CRAWL-ONLY)]")
            print(f"Format Tier:   {args.format}")
            print(f"Since:         {args.since}")
            print(f"Subforums:     {', '.join(selected_subforum_urls)}")
            print("-" * 70)
            print("Estimated HTTP Requests:")
            est_reqs = crawl_results.get("total_requests_used", crawler.dry_run_request_count)
            print(f"  - Smogon Forum Crawl:     ~{est_reqs} requests")
            print(f"  - TOTAL ESTIMATED:        ~{est_reqs} requests")
            print("=" * 70 + "\n")

        output_path = args.output if args.output else "crawl_summary.json"
        subforum_entries = []
        for s in crawl_results.get("subforum_details", []):
            subforum_entries.append({
                "subforum_id": s.get("subforum_id"),
                "subforum": s.get("subforum"),
                "requests_used": s.get("requests_used", 0),
                "threads_crawled": s.get("threads_crawled", 0),
                "threads_incomplete": s.get("threads_incomplete", 0),
                "stopped_reason": s.get("stopped_reason", "done"),
            })

        summary = {
            "arguments": {
                "crawl_only": True,
                "format": args.format,
                "since": args.since,
                "subforums": args.subforums,
                "max_requests": args.max_requests,
                "dry_run": args.dry_run,
                "no_format_filter": args.no_format_filter,
                "title_contains": args.title_contains,
                "title_exclude": args.title_exclude,
                "delay": args.delay,
                "output": output_path,
            },
            "total_requests_used": crawl_results.get("total_requests_used", 0),
            "requests_used": crawl_results.get("requests_used", 0),
            "subforums": subforum_entries,
            "subforum_details": subforum_entries,
        }
        if "truncated_threads" in crawl_results:
            summary["truncated_threads"] = crawl_results["truncated_threads"]
        if crawl_results.get("failed_pages"):
            summary["failed_pages"] = crawl_results["failed_pages"]

        try:
            with open(output_path, "w", encoding="utf-8") as f:
                json.dump(summary, f, indent=2)
            print(f"Crawl summary saved to {output_path}")
        except Exception as e:
            print(f"Error writing crawl summary to {output_path}: {e}", file=sys.stderr)

        print("\n" + "=" * 70)
        print("[CRAWL-ONLY SUMMARY]")
        print("=" * 70)
        print(f"Subforums Crawled:   {len(selected_subforum_urls)}")
        print(f"Total Requests Used: {crawl_results.get('total_requests_used', 0)}")
        print(f"Threads Crawled:     {crawl_results.get('threads_crawled', 0)}")
        print(f"Posts Saved:         {crawl_results.get('posts_saved', 0)}")
        for sf in subforum_entries:
            print(f"  - Subforum {sf['subforum_id']}: {sf['requests_used']} requests, {sf['threads_crawled']} threads ({sf['stopped_reason']})")
        truncated = crawl_results.get("truncated_threads", [])
        if truncated:
            first_5 = truncated[:5]
            details = ", ".join(
                f"{t.get('thread_id')} ('{t.get('title')}')" if t.get("title") else str(t.get("thread_id"))
                for t in first_5
            )
            if len(truncated) > 5:
                details += f", +{len(truncated) - 5} more"
            print(f"Truncated Threads:   {details}")
            print("  Note: already-stored threads are re-crawled only after a new post; raising --max-thread-pages alone will not re-fetch them.")
        print("=" * 70 + "\n")

        return 0

    # Check crawl approval
    crawl_approved = args.crawl_approved
    if selected_subforum_urls and not crawl_approved:
        if not args.dry_run and sys.stdin.isatty():
            print("Candidate subforums selected for crawling:")
            for u in selected_subforum_urls:
                print(f"  - {u}")
            confirm = input("\nSmogon crawler approval required. Crawl these subforums? [y/N]: ").strip().lower()
            if confirm in ("y", "yes"):
                crawl_approved = True
            else:
                print("Crawl not approved. Skipping Smogon forum crawling and proceeding with Showdown search only.")
                selected_subforum_urls = []
        elif not args.dry_run:
            print("Notice: --subforums specified without --crawl-approved in non-interactive mode.")
            print("Forum crawl skipped. To crawl, pass --crawl-approved explicitly.")
            selected_subforum_urls = []

    # 7. Always run --dry-run first and show request count
    estimate = estimate_pipeline_requests(
        player=args.player,
        format_tier=args.format,
        since_timestamp=since_ts,
        subforums=selected_subforum_urls,
        crawl_approved=crawl_approved,
        db=db,
        max_requests=args.max_requests,
        no_format_filter=args.no_format_filter,
        title_contains=title_contains,
        title_exclude=title_exclude,
        user_alts=user_alts_param,
        auto_alts=args.auto_alts,
        max_thread_pages=args.max_thread_pages,
    )
    print_dry_run_estimate(args.player, args.format, args.since, estimate, selected_subforum_urls)

    # Execute pipeline (either in dry-run mode or live mode)
    results = run_pipeline(
        player=args.player,
        format_tier=args.format,
        since=args.since,
        subforums=selected_subforum_urls if crawl_approved else None,
        crawl_approved=crawl_approved,
        dry_run=args.dry_run,
        db=db,
        delay=args.delay,
        max_requests=args.max_requests,
        crawl_seconds=args.crawl_seconds,
        auto_confirm=args.yes,
        no_format_filter=args.no_format_filter,
        max_replay_fetches=args.max_replay_fetches,
        title_contains=title_contains,
        title_exclude=title_exclude,
        user_alts=user_alts_param,
        auto_alts=args.auto_alts,
        max_thread_pages=args.max_thread_pages,
        truncate_to_cap=args.truncate_to_cap,
        bot_alts=args.bot_alts,
        alt_deadline=args.alt_deadline,
        **({"exclude_alts": exclude_alts} if exclude_alts else {}),
        **({"ignore_stored_alts": True} if args.ignore_stored_alts else {}),
        **({"thread_include": thread_include} if thread_include else {}),
        **({"include_usage_threads": True} if args.include_usage_threads else {}),
        **({"include_probable": True} if args.include_probable else {}),
        **({"pairing_first": True} if args.pairing_first else {}),
        **({"replay_workers": args.replay_workers} if args.replay_workers > 1 else {}),
    )
    if skipped_subforums:
        results["skipped_subforums"] = skipped_subforums  # only with --skip-offformat-subforums

    # Print summary at the end
    print_summary(results)
    if args.include_usage_threads:
        print("usage-stats threads were READ (--include-usage-threads, debugging only)")
    else:
        print(f"skipped {results.get('skipped_usage_threads', 0)} usage-stats threads")
    print(f"skipped {results.get('skipped_discussion_threads', 0)} general discussion / Q&A threads")
    for line in filter_lines(results):
        print(line)
    print_suggested_alts(results.get("suggested_alts"))
    print_auto_discovered_alts(results, args.dry_run)

    # Save output if requested
    if args.output:
        try:
            with open(args.output, "w", encoding="utf-8") as f:
                json.dump(results, f, indent=2)
            print(f"Results exported successfully to {args.output}")
        except Exception as e:
            print(f"Error writing output to {args.output}: {e}", file=sys.stderr)

    if args.excel and not args.dry_run:
        try:
            _t_excel = time.monotonic()
            excel_path = build_workbook(team_finder.attach(results, args.db, links=args.pokepaste),
                                        out_dir="./output")
            logging.getLogger("scout").info("[TIMING] phase=excel seconds=%.1f", time.monotonic() - _t_excel)
            print(f"Excel workbook written to: {excel_path}")
        except Exception as e:
            print(f"Error writing Excel workbook: {e}", file=sys.stderr)

    return 0


if __name__ == "__main__":
    sys.exit(main())
