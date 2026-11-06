# HANDOFF.md — Scout Core (Stages 1–5 & CLI Complete)

## What is Done
1. **Stage 1: Showdown Fetcher (`fetcher.py`)**:
   - Implemented `fetch_replay_search(player, format_tier, since_timestamp, delay)` which queries `https://replay.pokemonshowdown.com/search.json` with pagination via the `before` parameter.
   - Implemented `fetch_replay_log(replay_id, delay)` which fetches individual replay JSON logs (`https://replay.pokemonshowdown.com/{replay_id}.json`), supporting standard and `smogtours-<format>-<id>` replay IDs.
   - Included polite delays, User-Agent header from `config.py`, and retry/backoff logic for HTTP 429 rate limits and network errors.

2. **Stage 2: SQLite Caching Layer (`db.py`)**:
   - Implemented `ScoutingDB` managing SQLite database (`scout.db`).
   - Tables created: `replays`, `threads`, `posts` (including `round_label` and `post_url`), `player_alts`, `cached_pages`.
   - Methods for caching and retrieving replays, forum threads, posts, player alt mappings, and raw cached pages.
   - `thread_needs_recheck(thread_id, current_last_post_date)` compares the stored `last_post_date` against the current value from the forum listing; returns `True` only if posts are newer or thread is unseen.
   - `get_cached_replay_ids()` lists all cached replay IDs for rerun-without-network workflows.
   - `find_posts_for_player(player_names)` finds forum posts referencing the player or their alts.
   - Automatic migration adds `post_url` column to `posts` table if missing.
   - Deterministic connection lifecycle using `@contextmanager` to prevent Python 3.14 resource warnings.

3. **Stage 3: Smogon Forum Crawler (`crawler.py`)**:
   - Strictly conforms to the Smogon Staff Crawler Approval agreement:
     - User-Agent: `ScoutCore/1.0 (Smogon user: SorRel)` defined centrally in `config.py`.
     - Automatically solves client-side JS proof-of-work (PoW) challenge (`SHA-256(challenge + n)` with 4 leading hex zeros) once per session and sets `xf_smogon_gate` session cookie.
     - 1–2 s polite delay between requests (default 1.5s), synchronous, one request at a time.
     - Retries with exponential backoff on transient errors; stops immediately on repeated 403/429 rate limits (`RateLimitError`).
     - Fetches and respects `robots.txt` before crawling any forum URLs via `SmogonRobotsChecker`.
     - Dual-layer caching: raw HTML cached in `cached_pages` table, and threads skipped via `thread_needs_recheck` if `last_post_date` is unchanged.
     - Low volume: crawls only tournament subforums listed in `subforums.json`, filters threads by `--since` date, and supports `--max-requests`.
     - Dry-run mode (`--dry-run`): executes zero network requests and estimates HTTP request volume.
     - DOM parsing: extracts post ID, author, date, text body, Showdown/Smogtours replay links, round/week labels (`extract_round_label`), and direct XenForo post URLs (`post_url`) for spreadsheet hyperlinks.

4. **Stage 4: Replay Log Parser (`parser.py`)**:
   - `parse_replay_log(replay_data)` accepts a replay JSON dict (from the API or from DB cache via `log_data`) or raw log string.
   - Extracts: both players' Showdown names, winner (`|win|`), explicit tie (`|tie|`), turn count, uploadtime, formatid, each side's team (from `|poke|` lines plus `|switch|`/`|drag|` for revealed formes).
   - Extracts moves used (`|move|`), abilities (`|-ability|`), items (`|-item|`/`|-enditem|`), and tera type (`|-terastallize|`).
   - Normalizes battle-only forme changes (`Aegislash-Blade` → `Aegislash`, `Darmanitan-Galar-Zen` → `Darmanitan-Galar`, etc.) via `FORME_ALIASES` dict. Strips `-*` suffix (e.g. `Zamazenta-*`).
   - Keeps real alternate formes (`Landorus-Therian`, `Ogerpon-Wellspring`, `Urshifu-Rapid-Strike`).

5. **Name Resolution & Match Classifier (`matcher.py` / `parser.py`)**:
   - Canonical username normalization via `to_id(text)` adhering to Pokémon Showdown standards (`re.sub(r"[^a-zA-Z0-9]", "", text).lower()`).
   - Clan/team tag stripping (`strip_clan_tag`) for formats like `[AF] Alice` or `(Team) Alice`.
   - Comprehensive edge-case handling verified with unit tests:
     - **Player using an alt name**: Pre-configured in DB, discovered via post declaration (`playing as <Alt>`, `on alt <Alt>`), declared in pairings (`Alice (Alt) vs Bob`), and inferred from tournament opponent pairings.
     - **Forum name differs from Showdown name**: Matches handles differing in punctuation/casing automatically, infers battle handles from tournament matchups, and supports explicit mapping (`link_forum_identity`).
     - **Multiple games between same players in one thread**: Tracks matches independently by `replay_id` (e.g. Bo3 sets or tiebreakers) with distinct win/loss results, dates, round labels, and forum post URLs.
     - **Replay linked in forum but missing from `search.json`**: Confirms forum-only replays (e.g. private Smogtours battles) with `source="forum"`; dual-source replays merge to `source="both"`.
     - **Strict Result Rule**: ONLY explicit `|tie|` events produce `result = "TIE"`. If winner matches neither player (or is missing), `result = "UNKNOWN"` and the match is routed to `unconfirmed` with an explanatory reason.
     - **Replays matching neither side**: Classified as `UnconfirmedMatchRecord` with explicit `why_not_counted="Neither player matches target player or known alts"`, without polluting target player stats.
     - **Corrupted / 404 replay logs**: Categorized as `UnconfirmedMatchRecord` with `why_not_counted="Replay log missing or empty"`.
     - **Target player as P2**: Re-orients teams (`target_team` / `opponent_team`) and win/loss results accurately.
   - High-level orchestrator `resolve_player_matches(target_player, search_replays, forum_posts, ...)` merging search results and forum crawl posts into structured stats and records.

6. **Stage 5: Pipeline Orchestrator & CLI (`pipeline.py` & `scout.py`)**:
   - `get_candidate_subforums(config_path, db)`: Discovers candidate tournament subforums from `subforums.json` or defaults and flags whether their listings/threads are cached in SQLite.
   - `estimate_pipeline_requests(...)`: Calculates exact estimated HTTP requests for Showdown searches, forum listings, thread rechecks, and missing replay logs before making live calls.
   - Smogon forum crawling approval gate: Forum crawling is NEVER initiated unless explicit user approval is granted (`crawl_approved=True` / `--crawl-approved`).
   - Alt discovery feedback loop: Searches Showdown for the target player and all known alts -> parses replays and forum posts -> identifies new declared/inferred alts -> feeds new alts back into the search queue -> terminates when no new alts appear or hard cap (`max_alt_rounds`) is reached.
   - Cache-first replay retrieval: Always checks `db.get_replay(rid)` first; only fetches missing replays over network and immediately stores them in SQLite. Cached replays never trigger network fetches.
   - Output schema compliance: Confirmed games include tournament/week label, `post_url`, date, formatid, turn count, both Showdown names, result, both teams (with moves, abilities, items, and tera types), and `why_it_counts`. Unconfirmed games include `why_not_counted`, `post_url`, and reason strings. Includes alias list (`scouted_alts`) and Showdown names used (`showdown_names_used`).
   - CLI Entrypoint (`scout.py`):
     - `--list-subforums`: Lists candidate subforums with cache status and exits.
     - `--dry-run`: Runs full flow without network calls, outputting estimated requests and simulated summary.
     - Supports `--player`, `--format`, `--since`, `--subforums`, `--crawl-approved`, `--delay`, and `--output` (JSON). Always prints dry-run estimation first and full summary at completion.

7. **Testing & Verification**:
   - 90 unit tests across `test_stages.py` (33 tests), `test_crawler.py` (16 tests), `test_matcher.py` (21 tests), and `test_pipeline.py` (20 tests) all passing with zero network calls.
   - All tests use mocks and fixtures. Reruns verify zero redundant network calls on cached data.

## Crawler Approval

Smogon staff have approved a polite, low-volume crawler. Rules:
- Solve the proof-of-work gate the way a normal browser would, once per session, and reuse the cookie. Do not evade rate limits or fake multiple clients.
- 1–2 s delay between requests, one request at a time, retry with backoff, stop on repeated 403/429.
- User-Agent: `ScoutCore/1.0 (Smogon user: SorRel)`.
- Cache every page in SQLite and re-check a thread only if its latest-post date changed.
- Candidate tournament subforums must be presented to the user; never crawl without explicit approval.

---

## Function Signatures for Subsequent Modules

### `pipeline.py`
```python
def get_candidate_subforums(config_path: str = None, db: ScoutingDB = None) -> list[dict]:
    """Lists candidate tournament subforums with id, name, url, and cached boolean."""

def estimate_pipeline_requests(player: str, format_tier: str, since_timestamp: int = 0, subforums: list[str] = None, crawl_approved: bool = False, db: ScoutingDB = None) -> dict:
    """Calculates estimated HTTP requests before executing live calls."""

def run_pipeline(
    player: str,
    format_tier: str,
    since: str | int = 0,
    subforums: list[str] = None,
    crawl_approved: bool = False,
    dry_run: bool = False,
    db: ScoutingDB = None,
    delay: float = 1.0,
    max_alt_rounds: int = 5,
    search_fetcher: Callable = None,
    log_fetcher: Callable = None,
    crawler: SmogonCrawler = None,
) -> dict:
    """Executes the full Scout Core pipeline data flow. Returns structured dictionary conforming to Excel output stage."""
```

### Output Schema Structure (from `run_pipeline`)
```json
{
  "target_player": "Alice",
  "format": "gen9ou",
  "since": "2026-01-01",
  "since_timestamp": 1767225600,
  "scouted_alts": ["Alice", "WonderWoman"],
  "showdown_names_used": ["Alice", "WonderWoman"],
  "confirmed": [
    {
      "replay_id": "gen9ou-12345",
      "replay_url": "https://replay.pokemonshowdown.com/gen9ou-12345",
      "post_url": "https://www.smogon.com/forums/posts/10934000/",
      "thread_title": "Official Smogon Tournament XXII - Finals",
      "round_label": "Finals",
      "date": "2026-04-01",
      "formatid": "gen9ou",
      "turn_count": 25,
      "player": "Alice",
      "opponent": "Bob",
      "result": "WIN",
      "why_it_counts": "Target player 'Alice' matched player 1 (result: WIN)",
      "target_team": [
        {
          "species": "Great Tusk",
          "moves": ["Close Combat", "Earthquake", "Ice Spinner", "Rapid Spin"],
          "ability": "Protosynthesis",
          "item": "Booster Energy",
          "tera_type": "Ice"
        }
      ],
      "opponent_team": [...]
    }
  ],
  "unconfirmed": [
    {
      "replay_id": "gen9ou-99999",
      "replay_url": "https://replay.pokemonshowdown.com/gen9ou-99999",
      "post_url": "https://www.smogon.com/forums/posts/10935000/",
      "players": ["Charlie", "Dave"],
      "winner": "Charlie",
      "result": "UNKNOWN",
      "why_not_counted": "Neither player matches target player or known alts"
    }
  ],
  "stats": {
    "total_games": 1,
    "total_replays": 2,
    "confirmed_count": 1,
    "unconfirmed_count": 1,
    "wins": 1,
    "losses": 0,
    "ties": 0,
    "unknown": 1,
    "alts": 2
  }
}
```

### `scout.py` (CLI Usage)
```bash
# List candidate tournament subforums
python scout.py --list-subforums

# Dry-run search for a player (zero network requests, shows request estimate)
python scout.py --player Alice --format gen9ou --dry-run

# Full pipeline run with approved tournament subforum crawl
python scout.py --player Alice --format gen9ou --since 2026-01-01 --subforums 463 --crawl-approved --output alice.json
```

---

## Next steps, in order
1. **Finish the SS OU Last Chance crawl**: Rerun the capped crawl until thread 3789926 is stored.
2. **Pairing-based linking**: Label a confirmed game only when the target is one of the two named players in a "target vs X" pairing, the replay is `smogtours-`, and the date is inside the thread's range. Never treat a post as evidence just because the target wrote it or hosted. Ambiguous matches stay unlabelled. Never use this to change which games count.
3. **Matcher audit (needs a stronger model)**: Inferred alts must stay "candidate" until independently confirmed.
4. **`sprites.py` and `excel_writer.py`**: From the pipeline JSON, matching the 9-sheet layout in `PLAN.md`.
5. **Flask UI last**.

*Note: Keep auto mode off for any live crawl, and never push the repo.*

---

## API Quirks & Notes
- **Showdown Search Page Size**: 51 results per page (not 10).
- **Showdown Search**: Pagination requires passing `&before=<uploadtime>` of the oldest item in the current batch. Empty array `[]` means no more results.
- **No `winner` in Search**: The search endpoint does NOT return a `winner` field. The winner must be extracted from the individual replay log (`.json` endpoint).
- **Format Field**: Search returns display format (e.g., `[Gen 8] OU`), not the query format (`gen8ou`). The replay log endpoint also returns a `formatid` field.
- **Rate Limits**: Showdown returns HTTP 429 if searched too rapidly; 1-2 second delays and retry backoff prevent blocks.
- **Replay IDs**: Smogtours replays use format `smogtours-<format>-<id>` and appear in search results alongside regular replays.
- **Smogon PoW Gate**: Smogon forums use a JavaScript proof-of-work anti-bot challenge (SHA-256, 4-hex-zero prefix). Solved automatically once per session in `crawler.py` by finding integer nonce `n` such that `SHA-256(challenge + n)` starts with `0000`, setting cookie `xf_smogon_gate=<n>`.

