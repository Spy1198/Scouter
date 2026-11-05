# HANDOFF.md — Scout Core (Stages 1–4 & Name Resolution Complete)

## What is Done
1. **Stage 1: Showdown Fetcher (`fetcher.py`)**:
   - Implemented `fetch_replay_search(player, format_tier, since_timestamp, delay)` which queries `https://replay.pokemonshowdown.com/search.json` with pagination via the `before` parameter.
   - Implemented `fetch_replay_log(replay_id, delay)` which fetches individual replay JSON logs (`https://replay.pokemonshowdown.com/{replay_id}.json`), supporting standard and `smogtours-<format>-<id>` replay IDs.
   - Included polite delays, User-Agent header from `config.py`, and retry/backoff logic for HTTP 429 rate limits and network errors.

2. **Stage 2: SQLite Caching Layer (`db.py`)**:
   - Implemented `ScoutingDB` managing SQLite database (`scout.db`).
   - Tables created: `replays`, `threads`, `posts` (including `round_label`), `player_alts`, `cached_pages`.
   - Methods for caching and retrieving replays, forum threads, posts, player alt mappings, and raw cached pages.
   - `thread_needs_recheck(thread_id, current_last_post_date)` compares the stored `last_post_date` against the current value from the forum listing; returns `True` only if posts are newer or thread is unseen.
   - `get_cached_replay_ids()` lists all cached replay IDs for rerun-without-network workflows.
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
     - DOM parsing: extracts post ID, author, date, text body, Showdown/Smogtours replay links, and round/week labels (`extract_round_label`).

4. **Stage 4: Replay Log Parser (`parser.py`)**:
   - `parse_replay_log(replay_data)` accepts a replay JSON dict (from the API or from DB cache via `log_data`).
   - Extracts: both players' Showdown names, winner (`|win|`), turn count, uploadtime, formatid, each side's team (from `|poke|` lines plus `|switch|`/`|drag|` for revealed formes).
   - Extracts moves used (`|move|`), abilities (`|-ability|`), items (`|-item|`/`|-enditem|`), and tera type (`|-terastallize|`).
   - Normalizes battle-only forme changes (`Aegislash-Blade` → `Aegislash`, `Darmanitan-Galar-Zen` → `Darmanitan-Galar`, etc.) via `FORME_ALIASES` dict. Strips `-*` suffix (e.g. `Zamazenta-*`).
   - Keeps real alternate formes (`Landorus-Therian`, `Ogerpon-Wellspring`, `Urshifu-Rapid-Strike`).

5. **Name Resolution & Match Classifier (`matcher.py` / `parser.py`)**:
   - Canonical username normalization via `to_id(text)` adhering to Pokémon Showdown standards (`re.sub(r"[^a-zA-Z0-9]", "", text).lower()`).
   - Clan/team tag stripping (`strip_clan_tag`) for formats like `[AF] Alice` or `(Team) Alice`.
   - Comprehensive edge-case handling verified with unit tests:
     - **Player using an alt name**: Pre-configured in DB, discovered via post declaration (`playing as <Alt>`, `on alt <Alt>`), declared in pairings (`Alice (Alt) vs Bob`), and inferred from tournament opponent pairings.
     - **Forum name differs from Showdown name**: Matches handles differing in punctuation/casing automatically, infers battle handles from tournament matchups, and supports explicit mapping (`link_forum_identity`).
     - **Multiple games between same players in one thread**: Tracks matches independently by `replay_id` (e.g. Bo3 sets or tiebreakers) with distinct win/loss results and round labels.
     - **Replay linked in forum but missing from `search.json`**: Confirms forum-only replays (e.g. private Smogtours battles) with `source="forum"`; dual-source replays merge to `source="both"`.
     - **Replays matching neither side**: Accurately classified as `UnconfirmedMatchRecord` with explicit `why_not_counted="Neither player matches target player or known alts"`, without polluting target player stats.
     - **Corrupted / 404 replay logs**: Categorized as `UnconfirmedMatchRecord` with `why_not_counted="Replay log missing or empty"`.
     - **Target player as P2**: Re-orients teams (`target_team` / `opponent_team`) and win/loss results accurately.
   - High-level orchestrator `resolve_player_matches(target_player, search_replays, forum_posts, ...)` merging search results and forum crawl posts into structured stats and records.

6. **Testing & Verification**:
   - 70 unit tests across `test_stages.py` (33 tests), `test_crawler.py` (16 tests), and `test_matcher.py` (21 tests) all passing.
   - All crawler and matcher unit tests run completely offline using saved fixtures and mock providers.
   - Includes test proving reruns make zero requests for unchanged threads and cached pages.
   - Live smoke test verified against Smogon OST subforum and thread #3780035 (PoW solved in 5ms, 25 posts stored in SQLite, 4 total requests made, 0 requests on rerun).

## Crawler Approval

Smogon staff have approved a polite, low-volume crawler. Rules:
- Solve the proof-of-work gate the way a normal browser would, once per session, and reuse the cookie. Do not evade rate limits or fake multiple clients.
- 1–2 s delay between requests, one request at a time, retry with backoff, stop on repeated 403/429.
- User-Agent: `ScoutCore/1.0 (Smogon user: SorRel)`.
- Cache every page in SQLite and re-check a thread only if its latest-post date changed.

---

## Function Signatures for Subsequent Modules

### `config.py`
```python
USER_AGENT = "ScoutCore/1.0 (Smogon user: SorRel)"
SMOGON_BASE_URL = "https://www.smogon.com"
ROBOTS_TXT_URL = "https://www.smogon.com/robots.txt"
DEFAULT_DELAY = 1.5
MAX_RETRIES = 3
MAX_CONSECUTIVE_RATE_LIMITS = 3
DEFAULT_DB_PATH = "scout.db"
DEFAULT_TOURNAMENT_SUBFORUMS = [...]
```

### `fetcher.py`
```python
def fetch_replay_search(player: str, format_tier: str, since_timestamp: int = 0, delay: float = 1.0) -> list:
    """Fetches all public Showdown replays with pagination."""

def fetch_replay_log(replay_id: str, delay: float = 0.5) -> dict:
    """Fetches individual replay JSON log."""
```

### `db.py`
```python
class ScoutingDB:
    def __init__(self, db_path: str = "scout.db"): ...
    def save_replay(self, replay_id: str, format_tier: str, uploadtime: int, players: list, winner: str, log_data: dict): ...
    def get_replay(self, replay_id: str) -> dict: ...
    def save_thread(self, thread_id: str, title: str, url: str, last_post_date: int): ...
    def get_thread(self, thread_id: str) -> dict: ...
    def thread_needs_recheck(self, thread_id: str, current_last_post_date: int) -> bool: ...
    def save_post(self, post_id: str, thread_id: str, author: str, date: str, content: str, replay_links: list, round_label: str = None): ...
    def get_post(self, post_id: str) -> dict: ...
    def get_posts_for_thread(self, thread_id: str) -> list: ...
    def save_cached_page(self, url: str, content: str, status_code: int = 200): ...
    def get_cached_page(self, url: str) -> dict: ...
    def save_player_alt(self, primary_name: str, alt_name: str): ...
    def get_player_alts(self, primary_name: str) -> list: ...
    def get_cached_replay_ids(self) -> list: ...
```

### `crawler.py`
```python
def solve_smogon_pow(challenge: str, prefix_zeros: int = 4) -> int:
    """Solves Smogon SHA-256 proof-of-work challenge."""

def is_pow_challenge(html: str) -> bool:
    """Detects whether an HTML response is the Smogon JS proof-of-work challenge page."""

def extract_pow_challenge(html: str) -> str | None:
    """Extracts challenge string c from Smogon PoW challenge page."""

def extract_round_label(text: str) -> str | None:
    """Extracts and normalizes round/week label (e.g. 'Round 1-B', 'Finals', 'Week 4')."""

def extract_replay_links(text_or_soup) -> list[str]:
    """Extracts deduplicated Showdown/Smogtours replay URLs."""

def extract_threads_from_subforum(html: str, base_url: str = SMOGON_BASE_URL) -> list[dict]:
    """Parses XenForo subforum listing for threads with IDs, titles, dates, round labels."""

def extract_posts_from_thread(html: str, thread_id: str, thread_title: str = "") -> list[dict]:
    """Parses XenForo thread HTML for posts, author, date, text, replays, round label."""

class SmogonRobotsChecker:
    def parse(self, text: str): ...
    def can_fetch(self, url: str) -> bool: ...

class SmogonCrawler:
    def __init__(self, db: ScoutingDB = None, delay: float = 1.5, max_requests: int = None, dry_run: bool = False): ...
    def load_robots_txt(self, force_network: bool = False) -> bool: ...
    def fetch_url(self, url: str, check_robots: bool = True, force_network: bool = False) -> tuple[str | None, bool]: ...
    def crawl_thread(self, thread_url: str, thread_title: str = "", thread_id: str = "", last_post_date: int = 0, max_pages: int = 5) -> list[dict]: ...
    def crawl_subforum(self, subforum_url: str, since_timestamp: int = 0) -> dict: ...
    def crawl(self, subforums: list[str], since_timestamp: int = 0) -> dict: ...
```

### `parser.py`
```python
def normalize_forme(name: str) -> str:
    """Collapses battle-only formes, strips -* suffix."""

def parse_replay_log(replay_data: dict) -> dict | None:
    """Parses a replay JSON dict. Returns dict with players, winner, turn_count, uploadtime, formatid, p1_team, p2_team. Each team entry has species, moves, ability, item, tera_type (where revealed). Returns None for empty/missing log."""
```

### `matcher.py` / `parser.py` (Name Resolution & Match Classifier)
```python
def to_id(text: Any) -> str:
    """Normalize a Showdown or Smogon username to its canonical ID (re.sub(r'[^a-zA-Z0-9]', '', str(text)).lower())."""

def extract_replay_id(url_or_id: str) -> str:
    """Extract canonical replay ID from Showdown/Smogtours URLs or raw IDs."""

def strip_clan_tag(name: str) -> str:
    """Strips bracketed clan/team tags like '[AF] Name' or '(Clan) Name'."""

def extract_declared_alts(text: str) -> list[tuple[str, str]]:
    """Extract explicit alt declarations from forum post text (e.g. 'Player (Alt) vs Opponent', 'playing as Alt')."""

def extract_matchup_players(text: str) -> list[tuple[str, str]]:
    """Extract matchup pairings from text (e.g. 'Alice vs Bob')."""

class MatchClassifier:
    def __init__(self, target_player: str, db: ScoutingDB = None, known_alts: list = None, forum_usernames: list = None): ...
    def add_alt(self, alt_name: str, persist: bool = True): ...
    def is_target_player(self, name: str) -> bool: ...
    def link_forum_identity(self, forum_name: str, showdown_name: str, persist: bool = True): ...
    def classify_replay(self, replay_data: dict, forum_context: dict = None) -> tuple[bool, MatchRecord | UnconfirmedMatchRecord]: ...
    def process_forum_posts(self, posts: list[dict], log_provider: dict = None, threads_map: dict = None): ...
    def process_search_replays(self, search_replays: list[dict], log_provider: dict = None): ...
    def get_confirmed_matches(self) -> list[dict]: ...
    def get_unconfirmed_matches(self) -> list[dict]: ...
    def get_scouted_alts(self) -> dict[str, str]: ...

def resolve_player_matches(target_player: str, search_replays: list = None, forum_posts: list = None, db: ScoutingDB = None, log_provider: dict = None) -> dict:
    """High-level resolution pipeline producing stats, confirmed matches, unconfirmed matches, and scouted alts."""
```

---

## What Is Left to Build
1. **Sprites & Excel Writer (`sprites.py`, `excel_writer.py`)**: Download and cache Pokémon sprites locally, generate `<player>_<format>_<timestamp>.xlsx` with 9 styled sheets and embedded sprites.
2. **Flask Web App & CLI (`app.py`, `scout.py`)**: Narrow side-panel dark theme UI with queue and live progress log, plus CLI entrypoint `scout.py`.

---

## API Quirks & Notes
- **Showdown Search Page Size**: 51 results per page (not 10).
- **Showdown Search**: Pagination requires passing `&before=<uploadtime>` of the oldest item in the current batch. Empty array `[]` means no more results.
- **No `winner` in Search**: The search endpoint does NOT return a `winner` field. The winner must be extracted from the individual replay log (`.json` endpoint).
- **Format Field**: Search returns display format (e.g., `[Gen 8] OU`), not the query format (`gen8ou`). The replay log endpoint also returns a `formatid` field.
- **Rate Limits**: Showdown returns HTTP 429 if searched too rapidly; 1-2 second delays and retry backoff prevent blocks.
- **Replay IDs**: Smogtours replays use format `smogtours-<format>-<id>` and appear in search results alongside regular replays.
- **Smogon PoW Gate**: Smogon forums use a JavaScript proof-of-work anti-bot challenge (SHA-256, 4-hex-zero prefix). Solved automatically once per session in `crawler.py` by finding integer nonce `n` such that `SHA-256(challenge + n)` starts with `0000`, setting cookie `xf_smogon_gate=<n>`.

