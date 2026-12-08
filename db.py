import os
import re
import sqlite3
from usage_threads import USAGE_THREAD_IDS_SQL, USAGE_THREAD_ROW_SQL, register as register_skip_rule
import json
from datetime import datetime, timezone
from contextlib import contextmanager

class ScoutingDB:
    def __init__(self, db_path="scout.db"):
        self.db_path = db_path
        self.include_usage_threads = False  # debugging opt-in (--include-usage-threads); see usage_threads.py
        self._replay_meta = None  # id -> row without the log, filled on first get_replay_meta
        self.init_db()

    @contextmanager
    def get_connection(self):
        readonly = bool(os.environ.get("SCOUTER_DB_READONLY")) and not str(self.db_path).startswith("file:")
        if readonly:
            # Opt-in read-only use of a real database (cache-only checks): never writes, never creates files.
            # A write attempt is skipped (counted in self.skipped_writes) instead of failing the run.
            conn = sqlite3.connect(f"file:{os.path.abspath(self.db_path)}?mode=ro", uri=True)
        else:
            conn = sqlite3.connect(self.db_path, uri=str(self.db_path).startswith("file:"))
        conn.row_factory = sqlite3.Row
        register_skip_rule(conn)
        try:
            yield conn
        except sqlite3.OperationalError as exc:
            if not (readonly and "readonly" in str(exc).lower()):
                raise
            self.skipped_writes = getattr(self, "skipped_writes", 0) + 1
        finally:
            conn.close()

    def init_db(self):
        with self.get_connection() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS replays (
                    id TEXT PRIMARY KEY,
                    format TEXT,
                    uploadtime INTEGER,
                    players TEXT,
                    winner TEXT,
                    log_data TEXT,
                    fetched_at TIMESTAMP
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS threads (
                    thread_id TEXT PRIMARY KEY,
                    title TEXT,
                    url TEXT,
                    last_post_date INTEGER,
                    last_checked_at TIMESTAMP
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS posts (
                    post_id TEXT PRIMARY KEY,
                    thread_id TEXT,
                    author TEXT,
                    date TEXT,
                    content TEXT,
                    replay_links TEXT,
                    round_label TEXT,
                    post_url TEXT,
                    text_raw TEXT
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS cached_pages (
                    url TEXT PRIMARY KEY,
                    content TEXT,
                    status_code INTEGER,
                    fetched_at TIMESTAMP
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS page_counts (
                    url TEXT PRIMARY KEY,
                    fetched_at TIMESTAMP,
                    total INTEGER
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS player_alts (
                    primary_name TEXT,
                    alt_name TEXT,
                    UNIQUE(primary_name, alt_name)
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS bot_alts (
                    player TEXT NOT NULL,
                    alt_id TEXT NOT NULL,
                    alt_name TEXT NOT NULL,
                    source TEXT NOT NULL,
                    status TEXT NOT NULL,
                    evidence TEXT,
                    created_at TEXT,
                    updated_at TEXT,
                    PRIMARY KEY (player, alt_id)
                )
            """)
            # Migration checks: ensure round_label and post_url columns exist in posts
            cursor = conn.execute("PRAGMA table_info(posts)")
            columns = [row["name"] for row in cursor.fetchall()]
            if "round_label" not in columns:
                conn.execute("ALTER TABLE posts ADD COLUMN round_label TEXT")
            if "post_url" not in columns:
                conn.execute("ALTER TABLE posts ADD COLUMN post_url TEXT")
            if "text_raw" not in columns:
                conn.execute("ALTER TABLE posts ADD COLUMN text_raw TEXT")
            # Serves "WHERE thread_id = ? ORDER BY date" (get_posts_by_thread) without scanning the whole posts table.
            conn.execute("CREATE INDEX IF NOT EXISTS idx_posts_thread ON posts(thread_id, date)")
            conn.commit()

    def save_replay(self, replay_id: str, format_tier: str, uploadtime: int, players: list, winner: str, log_data: dict):
        with self.get_connection() as conn:
            conn.execute("""
                INSERT OR REPLACE INTO replays (id, format, uploadtime, players, winner, log_data, fetched_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                replay_id,
                format_tier,
                uploadtime,
                json.dumps(players),
                winner,
                json.dumps(log_data),
                datetime.now(timezone.utc).isoformat()
            ))
            conn.commit()
        self._replay_meta = None

    def get_replay_meta(self, replay_id: str) -> dict:
        """get_replay without the log (id, players, winner, uploadtime), served from one read of the whole table.

        The alt rules ask this hundreds of thousands of times a run, mostly for ids that are not cached.
        """
        if self._replay_meta is None:
            with self.get_connection() as conn:
                self._replay_meta = {r["id"]: tuple(r) for r in
                                     conn.execute("SELECT id, players, winner, uploadtime FROM replays")}
        row = self._replay_meta.get(replay_id)
        if row is None:
            return None
        return {"id": row[0], "players": json.loads(row[1]) if row[1] else [], "winner": row[2],
                "uploadtime": row[3]}

    def get_replay(self, replay_id: str) -> dict:
        with self.get_connection() as conn:
            row = conn.execute("SELECT * FROM replays WHERE id = ?", (replay_id,)).fetchone()
            if row:
                d = dict(row)
                d["players"] = json.loads(d["players"]) if d["players"] else []
                d["log_data"] = json.loads(d["log_data"]) if d["log_data"] else {}
                return d
            return None

    def save_thread(self, thread_id: str, title: str, url: str, last_post_date: int):
        with self.get_connection() as conn:
            conn.execute("""
                INSERT OR REPLACE INTO threads (thread_id, title, url, last_post_date, last_checked_at)
                VALUES (?, ?, ?, ?, ?)
            """, (
                thread_id,
                title,
                url,
                last_post_date,
                datetime.now(timezone.utc).isoformat()
            ))
            conn.commit()

    def get_thread(self, thread_id: str) -> dict:
        with self.get_connection() as conn:
            row = conn.execute("SELECT * FROM threads WHERE thread_id = ?", (thread_id,)).fetchone()
            return dict(row) if row else None

    def thread_needs_recheck(self, thread_id: str, current_last_post_date: int) -> bool:
        thread = self.get_thread(thread_id)
        if thread is None:
            return True
        return current_last_post_date > thread["last_post_date"]

    def save_post(
        self,
        post_id: str,
        thread_id: str,
        author: str,
        date: str,
        content: str,
        replay_links: list,
        round_label: str = None,
        post_url: str = None,
        text_raw: str = None,
    ):
        with self.get_connection() as conn:
            conn.execute("""
                INSERT OR REPLACE INTO posts (post_id, thread_id, author, date, content, replay_links, round_label, post_url, text_raw)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                post_id,
                thread_id,
                author,
                date,
                content,
                json.dumps(replay_links),
                round_label,
                post_url,
                text_raw,
            ))
            conn.commit()

    def _no_usage(self, column: str = "thread_id") -> str:
        """SQL condition leaving out the posts of usage-stats threads (empty when the opt-in is on)."""
        return "" if self.include_usage_threads else f" AND {column} NOT IN ({USAGE_THREAD_IDS_SQL})"

    def usage_thread_ids(self) -> set:
        """Ids of the usage-stats threads the database knows (reads the threads table only)."""
        with self.get_connection() as conn:
            return {str(r[0]) for r in conn.execute(USAGE_THREAD_IDS_SQL)}

    def get_post(self, post_id: str) -> dict:
        with self.get_connection() as conn:
            row = conn.execute("SELECT * FROM posts WHERE post_id = ?" + self._no_usage(), (post_id,)).fetchone()
            if row:
                d = dict(row)
                d["replay_links"] = json.loads(d["replay_links"]) if d.get("replay_links") else []
                return d
            return None

    def get_posts_for_thread(self, thread_id: str) -> list:
        with self.get_connection() as conn:
            sql, params = "SELECT * FROM posts WHERE thread_id = ?", [thread_id]
            if not self.include_usage_threads:  # one thread: test only its own title, not every title in the table
                sql += f" AND NOT EXISTS ({USAGE_THREAD_ROW_SQL})"
                params.append(thread_id)
            rows = conn.execute(sql + " ORDER BY date ASC", params).fetchall()
            results = []
            for r in rows:
                d = dict(r)
                d["replay_links"] = json.loads(d["replay_links"]) if d.get("replay_links") else []
                results.append(d)
            return results

    def get_all_posts(self) -> list:
        """Every post, oldest first. A scout asks several times; the posts are only read again after a change."""
        with self.get_connection() as conn:
            # saving a post or thread gives it a new rowid (INSERT OR REPLACE), so this stamp moves with any change
            stamp = (self.include_usage_threads, tuple(conn.execute(
                "SELECT (SELECT max(rowid) FROM posts), (SELECT count(*) FROM posts), "
                "(SELECT max(rowid) FROM threads), (SELECT count(*) FROM threads)").fetchone()))
            if getattr(self, "_posts_stamp", None) != stamp:
                rows = conn.execute("SELECT * FROM posts WHERE 1=1" + self._no_usage() + " ORDER BY date ASC").fetchall()
                results = []
                for r in rows:
                    d = dict(r)
                    d["replay_links"] = json.loads(d["replay_links"]) if d.get("replay_links") else []
                    results.append(d)
                self._posts, self._posts_stamp = results, stamp
        # callers get their own dicts: marking one up does not change what the next caller sees
        return [dict(d, replay_links=list(d["replay_links"])) for d in self._posts]

    def find_posts_for_player(self, player_names: list) -> list:
        """Finds all posts mentioning any of the player names/alts or authored by them."""
        if not player_names:
            return []
        with self.get_connection() as conn:
            rows = conn.execute("SELECT * FROM posts WHERE replay_links != '[]' AND replay_links IS NOT NULL" + self._no_usage()).fetchall()
            results = []
            lower_names = [name.lower() for name in player_names]
            for r in rows:
                d = dict(r)
                d["replay_links"] = json.loads(d["replay_links"]) if d.get("replay_links") else []
                author_lower = (d.get("author") or "").lower()
                content_lower = (d.get("content") or "").lower()
                if any(nl in author_lower or nl in content_lower for nl in lower_names):
                    results.append(d)
            return results

    def get_posts_with_replay_links(self) -> list:
        """Finds all posts that contain replay links."""
        with self.get_connection() as conn:
            rows = conn.execute("SELECT * FROM posts WHERE replay_links != '[]' AND replay_links IS NOT NULL" + self._no_usage()).fetchall()
            results = []
            for r in rows:
                d = dict(r)
                d["replay_links"] = json.loads(d["replay_links"]) if d.get("replay_links") else []
                if d["replay_links"]:
                    results.append(d)
            return results

    def save_cached_page(self, url: str, content: str, status_code: int = 200):
        with self.get_connection() as conn:
            conn.execute("""
                INSERT OR REPLACE INTO cached_pages (url, content, status_code, fetched_at)
                VALUES (?, ?, ?, ?)
            """, (
                url,
                content,
                status_code,
                datetime.now(timezone.utc).isoformat()
            ))
            conn.commit()

    def get_cached_page(self, url: str) -> dict:
        with self.get_connection() as conn:
            row = conn.execute("SELECT * FROM cached_pages WHERE url = ?", (url,)).fetchone()
            return dict(row) if row else None

    def get_page_total(self, url: str):
        """The page count read from a cached page's navigation, while that cached copy is still the one it was read
        from (parsing the page again is the slow part of deciding whether a thread has unread pages)."""
        with self.get_connection() as conn:
            row = conn.execute(
                "SELECT p.total FROM page_counts p JOIN cached_pages c ON c.url = p.url AND c.fetched_at = p.fetched_at "
                "WHERE p.url = ?", (url,)).fetchone()
        return row[0] if row else None

    def save_page_total(self, url: str, total: int):
        with self.get_connection() as conn:
            conn.execute("INSERT OR REPLACE INTO page_counts (url, fetched_at, total) "
                         "SELECT url, fetched_at, ? FROM cached_pages WHERE url = ?", (int(total), url))
            conn.commit()

    def cached_page_state(self, url: str):
        """(cached, fetched_at unix seconds or None) without loading the page: is a usable copy stored, and when."""
        with self.get_connection() as conn:
            row = conn.execute("SELECT content IS NOT NULL AND content != '', fetched_at FROM cached_pages WHERE url = ?",
                               (url,)).fetchone()
        if not row or not row[0]:
            return False, None
        try:
            stamp = datetime.fromisoformat(str(row[1]))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            return True, int(stamp.timestamp())
        except (TypeError, ValueError):
            return True, None

    def save_player_alt(self, primary_name: str, alt_name: str):
        with self.get_connection() as conn:
            conn.execute("""
                INSERT OR IGNORE INTO player_alts (primary_name, alt_name)
                VALUES (?, ?)
            """, (primary_name.lower(), alt_name.lower()))
            conn.commit()

    def get_other_scouted_ids(self, primary_name: str) -> set:
        """Ids (to_id form) of every other scouted player: the other primary names in player_alts plus the
        alt names stored under them. Used to keep the accounts of different players apart. Read-only."""
        me = primary_name.lower()
        out: set = set()
        with self.get_connection() as conn:
            rows = conn.execute("SELECT primary_name, alt_name FROM player_alts WHERE primary_name != ?", (me,)).fetchall()
        for r in rows:
            for name in (r["primary_name"], r["alt_name"]):
                nid = re.sub(r"[^a-z0-9]", "", (name or "").lower())
                if nid:
                    out.add(nid)
        out.discard(re.sub(r"[^a-z0-9]", "", me))
        return out

    def get_player_alts(self, primary_name: str) -> list:
        with self.get_connection() as conn:
            rows = conn.execute("SELECT alt_name FROM player_alts WHERE primary_name = ?", (primary_name.lower(),)).fetchall()
            return [r["alt_name"] for r in rows]

    def upsert_bot_alt(self, player: str, alt_name: str, alt_id: str, source: str, status: str, evidence: dict = None):
        """Insert or update a bot-discovered alt. 'removed' is sticky; 'applied' is never downgraded."""
        now = datetime.now(timezone.utc).isoformat()
        with self.get_connection() as conn:
            conn.execute("""
                INSERT INTO bot_alts (player, alt_id, alt_name, source, status, evidence, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(player, alt_id) DO UPDATE SET
                    alt_name = excluded.alt_name, source = excluded.source, status = excluded.status,
                    evidence = excluded.evidence, updated_at = excluded.updated_at
                WHERE bot_alts.status != 'removed'
                  AND NOT (bot_alts.status = 'applied' AND excluded.status IN ('candidate', 'pending'))
            """, (player.lower(), alt_id, alt_name, source, status, json.dumps(evidence or {}), now, now))
            conn.commit()

    def get_bot_alts(self, player: str, status: str = None) -> list:
        with self.get_connection() as conn:
            q = "SELECT * FROM bot_alts WHERE player = ?"
            args = [player.lower()]
            if status:
                q += " AND status = ?"
                args.append(status)
            rows = conn.execute(q + " ORDER BY created_at, alt_id", args).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["evidence"] = json.loads(d["evidence"]) if d.get("evidence") else {}
            out.append(d)
        return out

    def demote_bot_alt(self, player: str, alt_id: str, evidence: dict = None) -> bool:
        """applied -> candidate, only for a row that is currently applied (revalidation; upsert never downgrades)."""
        with self.get_connection() as conn:
            cur = conn.execute(
                "UPDATE bot_alts SET status = 'candidate', evidence = ?, updated_at = ? "
                "WHERE player = ? AND alt_id = ? AND status = 'applied'",
                (json.dumps(evidence or {}), datetime.now(timezone.utc).isoformat(), player.lower(), alt_id),
            )
            conn.commit()
            return cur.rowcount > 0

    def remove_bot_alt(self, player: str, alt_id: str) -> bool:
        """Mark removed (kept as a tombstone so it is never re-applied). True if a row changed."""
        with self.get_connection() as conn:
            cur = conn.execute(
                "UPDATE bot_alts SET status = 'removed', updated_at = ? WHERE player = ? AND alt_id = ? AND status != 'removed'",
                (datetime.now(timezone.utc).isoformat(), player.lower(), alt_id),
            )
            conn.commit()
            return cur.rowcount > 0

    def remove_bot_alt_by_name(self, player: str, alt_name: str) -> str:
        """Tombstone a bot alt by display name (normalized like discovery). Only touches bot_alts.

        Returns 'removed', 'already_removed' or 'not_found'.
        """
        from matcher import strip_clan_tag, to_id
        alt_id = to_id(strip_clan_tag(alt_name))
        if not alt_id:
            return "not_found"
        if self.remove_bot_alt(player, alt_id):
            return "removed"
        with self.get_connection() as conn:
            row = conn.execute("SELECT 1 FROM bot_alts WHERE player = ? AND alt_id = ? AND status = 'removed'",
                               (player.lower(), alt_id)).fetchone()
        return "already_removed" if row else "not_found"

    def find_cached_replays_for_players(self, player_ids, format_tier: str, since_timestamp: int = 0) -> list:
        """Cached replays of `format_tier` (uploaded since `since_timestamp`) whose two players include one
        of `player_ids` (to_id form). Search-item shaped dicts; reads only, no network."""
        wanted = {str(p) for p in player_ids if p}
        fmt = re.sub(r"[^a-z0-9]", "", (format_tier or "").lower())
        if not wanted or not fmt:
            return []
        out = []
        with self.get_connection() as conn:
            rows = conn.execute(
                "SELECT id, format, uploadtime, players FROM replays WHERE players IS NOT NULL"
            ).fetchall()
        for r in rows:
            if re.sub(r"[^a-z0-9]", "", (r["format"] or "").lower()) != fmt:
                continue
            if since_timestamp and (r["uploadtime"] or 0) < since_timestamp:
                continue
            try:
                players = json.loads(r["players"])
            except (TypeError, ValueError):
                continue
            if len(players) == 2 and any(re.sub(r"[^a-z0-9]", "", str(p).lower()) in wanted for p in players):
                out.append({"id": r["id"], "format": r["format"], "uploadtime": r["uploadtime"], "players": players})
        return out

    def get_cached_replay_ids(self) -> list:
        with self.get_connection() as conn:
            rows = conn.execute("SELECT id FROM replays").fetchall()
            return [r["id"] for r in rows]
