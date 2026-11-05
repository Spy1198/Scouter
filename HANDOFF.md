# HANDOFF.md — Scout Core (Stages 1, 2 & 4 Complete)

## What is Done
1. **Stage 1: Showdown Fetcher (`fetcher.py`)**:
   - Implemented `fetch_replay_search(player, format_tier, since_timestamp, delay)` which queries `https://replay.pokemonshowdown.com/search.json` with pagination via the `before` parameter.
   - Implemented `fetch_replay_log(replay_id, delay)` which fetches individual replay JSON logs (`https://replay.pokemonshowdown.com/{replay_id}.json`), supporting standard and `smogtours-<format>-<id>` replay IDs.
   - Included polite delays, User-Agent header, and retry/backoff logic for HTTP 429 rate limits and network errors.

2. **Stage 2: SQLite Caching Layer (`db.py`)**:
   - Implemented `ScoutingDB` managing SQLite database (`scout.db`).
   - Tables created: `replays`, `threads`, `posts`, `player_alts`.
   - Methods for caching and retrieving replays, forum threads, posts, and player alt mappings.
   - `thread_needs_recheck(thread_id, current_last_post_date)` compares the stored `last_post_date` against the current value from the forum listing; returns `True` only if posts are newer or thread is unseen.
   - `get_cached_replay_ids()` lists all cached replay IDs for rerun-without-network workflows.

3. **Stage 4: Replay Log Parser (`parser.py`)**:
   - `parse_replay_log(replay_data)` accepts a replay JSON dict (from the API or from DB cache via `log_data`).
   - Extracts: both players' Showdown names, winner (`|win|`), turn count, uploadtime, formatid, each side's team (from `|poke|` lines plus `|switch|`/`|drag|` for revealed formes).
   - Extracts moves used (`|move|`), abilities (`|-ability|`), items (`|-item|`/`|-enditem|`), and tera type (`|-terastallize|`).
   - Normalizes battle-only forme changes (`Aegislash-Blade` → `Aegislash`, `Darmanitan-Galar-Zen` → `Darmanitan-Galar`, etc.) via `FORME_ALIASES` dict. Strips `-*` suffix (e.g. `Zamazenta-*`).
   - Keeps real alternate formes (`Landorus-Therian`, `Ogerpon-Wellspring`, `Urshifu-Rapid-Strike`).

4. **Testing & Verification**:
   - 33 tests all passing: fetcher pagination (single page, multi-page, since_timestamp, empty, rate-limit), replay log fetch (success, 404), DB operations (save/get/upsert, alts, threads, case-insensitivity, dedup), thread recheck logic (new thread, unchanged, new posts, older posts), zero-network-request caching proof, parser (basic parse, teams, moves, abilities, items, tera, forme changes, empty log, cached log_data), forme normalization, and one live smoke test.

## Crawler Approval

Smogon staff have approved a polite, low-volume crawler. Rules:
- Solve the proof-of-work gate the way a normal browser would, once per session, and reuse the cookie. Do not evade rate limits or fake multiple clients.
- 1–2 s delay between requests, one request at a time, retry with backoff, stop on repeated 403/429.
- User-Agent: `ScoutCore/1.0 (Smogon user: SorRel)`.
- Cache every page in SQLite and re-check a thread only if its latest-post date changed.

---

## Function Signatures for Subsequent Modules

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
    def save_post(self, post_id: str, thread_id: str, author: str, date: str, content: str, replay_links: list): ...
    def save_player_alt(self, primary_name: str, alt_name: str): ...
    def get_player_alts(self, primary_name: str) -> list: ...
    def get_cached_replay_ids(self) -> list: ...
```

### `parser.py`
```python
def normalize_forme(name: str) -> str:
    """Collapses battle-only formes, strips -* suffix."""

def parse_replay_log(replay_data: dict) -> dict | None:
    """Parses a replay JSON dict. Returns dict with players, winner, turn_count, uploadtime, formatid, p1_team, p2_team. Each team entry has species, moves, ability, item, tera_type (where revealed). Returns None for empty/missing log."""
```

---

## What Is Left to Build
1. **Smogon Forum Crawler (`crawler.py`)**: Crawl public tournament subforums (approved — see Crawler Approval above), solve PoW gate once per session, index threads/posts, extract replay links and match rounds.
2. **Name Resolution**: Resolve player aliases (`Scouted Alts`) and separate confirmed vs. unconfirmed matches using forum post context.
3. **Sprites & Excel Writer (`sprites.py`, `excel_writer.py`)**: Download and cache Pokémon sprites locally, generate `<player>_<format>_<timestamp>.xlsx` with 9 styled sheets and embedded sprites.
4. **Flask Web App & CLI (`app.py`, `scout.py`)**: Narrow side-panel dark theme UI with queue and live progress log, plus CLI entrypoint `scout.py`.

---

## API Quirks & Notes
- **Showdown Search Page Size**: 51 results per page (not 10).
- **Showdown Search**: Pagination requires passing `&before=<uploadtime>` of the oldest item in the current batch. Empty array `[]` means no more results.
- **No `winner` in Search**: The search endpoint does NOT return a `winner` field. The winner must be extracted from the individual replay log (`.json` endpoint).
- **Format Field**: Search returns display format (e.g., `[Gen 8] OU`), not the query format (`gen8ou`). The replay log endpoint also returns a `formatid` field.
- **Rate Limits**: Showdown returns HTTP 429 if searched too rapidly; 1-2 second delays and retry backoff prevent blocks.
- **Replay IDs**: Smogtours replays use format `smogtours-<format>-<id>` and appear in search results alongside regular replays.
- **Smogon PoW Gate**: Smogon forums use a JavaScript proof-of-work anti-bot challenge (SHA-256, 4-hex-zero prefix). Must solve and set `xf_smogon_gate` cookie to access forum HTML. The crawler will need to handle this.
