# HANDOFF.md — Scout Core (Stages 1 & 2 Complete)

## What is Done
1. **Stage 1: Showdown Fetcher (`fetcher.py`)**:
   - Implemented `fetch_replay_search(player, format_tier, since_timestamp, delay)` which queries `https://replay.pokemonshowdown.com/search.json` with pagination via the `before` parameter.
   - Implemented `fetch_replay_log(replay_id, delay)` which fetches individual replay JSON logs (`https://replay.pokemonshowdown.com/{replay_id}.json`), supporting standard and `smogtours-<format>-<id>` replay IDs.
   - Included polite delays, User-Agent header, and retry/backoff logic for HTTP 429 rate limits and network errors.

2. **Stage 2: SQLite Caching Layer (`db.py`)**:
   - Implemented `ScoutingDB` managing SQLite database (`scout.db`).
   - Tables created: `replays`, `threads`, `posts`, `player_alts`.
   - Methods for caching and retrieving replays, forum threads, posts, and player alt mappings.

3. **Testing & Verification**:
   - Created `test_stages.py` and successfully tested against player `sapling` (`gen8ou`), fetching 53 replays and caching them locally.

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
    def save_post(self, post_id: str, thread_id: str, author: str, date: str, content: str, replay_links: list): ...
    def save_player_alt(self, primary_name: str, alt_name: str): ...
    def get_player_alts(self, primary_name: str) -> list: ...
```

---

## What Is Left to Build
1. **Smogon Forum Crawler (`crawler.py`)**: Crawl public tournament subforums, index threads/posts, extract replay links and match rounds.
2. **Replay Log Parser & Name Resolution (`parser.py`)**: Parse replay `.json` logs (`|poke|`, moves, abilities, items, tera, turns, winner), normalize forme names, resolve aliases (`Scouted Alts`), and separate confirmed vs. unconfirmed matches.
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
