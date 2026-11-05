# Plan: Pokémon Showdown / Smogon Tournament Scouting Tool ("Scout Core")

## Context
Build a comprehensive Pokémon Showdown and Smogon tournament scouting tool in Python (`~/Desktop/Scouter`) with a Flask web UI, CLI (`python scout.py`), SQLite caching layer, robust log parser, sprite downloader, and Excel report generator (`openpyxl`).

---

## Research Findings

1. **Showdown Replays API** (verified 2026-11-05):
   - **Endpoint**: `https://replay.pokemonshowdown.com/search.json?user=NAME&format=FORMAT`
   - **Response Fields**: JSON array of objects containing `id`, `format` (display name like `[Gen 8] OU`), `players` (array of two strings), `uploadtime` (integer unix timestamp), `rating`, `private`, `password`. **Note**: search results do NOT include `winner` — that must be extracted from the individual replay log.
   - **Page Size**: 51 results per page (verified).
   - **Pagination**: Uses `&before=TIMESTAMP` parameter (where timestamp is the `uploadtime` of the oldest replay from the previous batch). An empty array `[]` signals no more results.
   - **Replay Logs**: Individual replay JSON logs are fetched from `https://replay.pokemonshowdown.com/{id}.json`. Response includes `id`, `format`, `players`, `log` (battle log text), `uploadtime`, `views`, `formatid`, `rating`, `private`, `password`.
   - **Smogtours**: Replays follow the ID naming convention `smogtours-<format>-<id>` and DO appear in search results. They are fetchable via `https://replay.pokemonshowdown.com/smogtours-<format>-<id>.json` (verified).

2. **Smogon Forums** (partially verified 2026-11-05):
   - **Anti-Bot Gate**: Smogon uses a JavaScript proof-of-work challenge (SHA-256 with 4-hex-zero prefix). Must solve and set `xf_smogon_gate` cookie before accessing content. Simple HTTP requests without solving this will get a stub page. [VERIFIED]
   - **Organization**: Tournament subforums ("Official Smogon Tournament", "SPL", "WCOP", "Circuit Tournaments", etc.). [VERIFIED]
   - **Thread URL Pattern**: `/forums/threads/<slug>.<id>/` or `/forums/threads/<id>/`. Posts addressed as `/post-<post_id>`. [VERIFIED]
   - **Post Pagination**: XenForo-based pagination using `/page-N` suffix. [VERIFIED]
   - **Post Structure**: Posts are in `<article>` tags with class `message--post`, `data-author` attribute, and `data-content="post-<id>"`. [VERIFIED]
   - **Cheap New Post Detection**: Forum listing provides `structItem-latestDate` with `<time datetime="...">` per thread. Compare against stored `last_checked_at`. [VERIFIED]
   - **Thread Listing**: 50+ threads per page, with reply counts and last-post dates in structured HTML. [VERIFIED]

3. **Sprites** (UNVERIFIED):
   - **URL Pattern**: `https://play.pokemonshowdown.com/sprites/dex/<normalized_name>.png` or item/type sprites.
   - **Forme Mapping**: Lowercase, strip special characters/spaces/hyphens or map standard Showdown formatted names (e.g., `Landorus-Therian` -> `landorustherian` or `landorus-therian.png`). Exact sprite fallback logic unverified.

4. **SQLite Schema**:
   - `replays`: `id` (TEXT PRIMARY KEY), `format` (TEXT), `uploadtime` (INTEGER), `players` (TEXT JSON), `winner` (TEXT), `log_data` (TEXT JSON), `fetched_at` (TIMESTAMP).
   - `threads`: `thread_id` (TEXT PRIMARY KEY), `title` (TEXT), `url` (TEXT), `last_post_date` (INTEGER), `last_checked_at` (TIMESTAMP).
   - `posts`: `post_id` (TEXT PRIMARY KEY), `thread_id` (TEXT), `author` (TEXT), `date` (TEXT), `content` (TEXT), `replay_links` (TEXT JSON).
   - `player_alts`: `primary_name` (TEXT), `alt_name` (TEXT), UNIQUE(`primary_name`, `alt_name`).

5. **Alias Resolution & Unconfirmed Rules**:
   - **Alias Building**: Forum posts mention player usernames; replay logs capture Showdown names. We build a mapping of `Scouted Alts`.
   - **Confirmation**: A game counts as confirmed if one side matches a known alias of the player AND corresponds to a valid tournament match mentioned in forum posts.
   - **Unconfirmed**: If neither side matches a known alias, or if forum context is ambiguous/missing, the game goes to the "Unconfirmed" sheet with a explicit "Why Not Counted" reason.

---

## Architecture & Modules

1. **`fetcher.py` (Showdown & Smogtours API Fetcher)**
   - Queries `https://replay.pokemonshowdown.com/search.json?user=NAME&format=FORMAT` with pagination (`before` parameter).
   - Fetches individual replay JSON logs (`https://replay.pokemonshowdown.com/{id}.json`).
   - Supports `smogtours-<format>-<id>` replays.
   - Implements polite delays, User-Agent header, and retry/backoff logic.

2. **`db.py` (SQLite Caching Layer)**
   - Caches replays, Smogon forum threads, posts, and crawl timestamps.
   - Re-checks threads only when they have new posts.
   - Supports resumption if interrupted.

3. **`crawler.py` (Smogon Forum Crawler)**
   - Crawls public tournament threads.
   - Finds posts mentioning the player name/alts.
   - Extracts replay links, match scores, and round/week labels.

4. **`parser.py` (Replay Log Parser & Name Resolution)**
   - Parses Showdown replay `.json` logs.
   - Extracts teams, moves, abilities, items, tera types, turns, winner, date, format, names.
   - Normalizes Pokémon forme names.
   - Resolves player aliases and determines confirmed vs unconfirmed games.

5. **`sprites.py` (Sprite Downloader & Embedder)**
   - Downloads and caches Pokémon sprites locally.
   - Embeds sprites into openpyxl worksheets.

6. **`excel_writer.py` (Excel Workbook Generator)**
   - Generates `<player>_<format>_<YYYYMMDD_HHMMSS>.xlsx` with 9 dark-themed sheets.

7. **`app.py` & CLI (`scout.py`)**
   - Flask web app with narrow side-panel dark theme UI, queue, and live progress log.
   - CLI wrapper (`python scout.py --player NAME --format gen8ou --since 2026-01-01`).

---

## Staging & Implementation Plan

### Current Scope (Stages 1 & 2):
- **Stage 1**: Showdown fetcher (`fetcher.py`) with search pagination (`before`), `.json` log fetching, `smogtours-<format>-<id>` support, delays, retry/backoff.
- **Stage 2**: SQLite layer (`db.py`) caching replays and Smogon threads/posts with incremental re-checking.
- **Testing**: Basic tests for Stages 1 and 2 run against player `sapling` (`gen8ou`).
- **Git Commits**: Commit after each stage.
- **Handoff**: Write `HANDOFF.md` documenting what is done, function signatures, remaining tasks, and API quirks.
