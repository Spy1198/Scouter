import sqlite3
import json
from datetime import datetime, timezone

class ScoutingDB:
    def __init__(self, db_path="scout.db"):
        self.db_path = db_path
        self.init_db()

    def get_connection(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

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
                    replay_links TEXT
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS player_alts (
                    primary_name TEXT,
                    alt_name TEXT,
                    UNIQUE(primary_name, alt_name)
                )
            """)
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

    def save_post(self, post_id: str, thread_id: str, author: str, date: str, content: str, replay_links: list):
        with self.get_connection() as conn:
            conn.execute("""
                INSERT OR REPLACE INTO posts (post_id, thread_id, author, date, content, replay_links)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (
                post_id,
                thread_id,
                author,
                date,
                content,
                json.dumps(replay_links)
            ))
            conn.commit()

    def save_player_alt(self, primary_name: str, alt_name: str):
        with self.get_connection() as conn:
            conn.execute("""
                INSERT OR IGNORE INTO player_alts (primary_name, alt_name)
                VALUES (?, ?)
            """, (primary_name.lower(), alt_name.lower()))
            conn.commit()

    def get_player_alts(self, primary_name: str) -> list:
        with self.get_connection() as conn:
            rows = conn.execute("SELECT alt_name FROM player_alts WHERE primary_name = ?", (primary_name.lower(),)).fetchall()
            return [r["alt_name"] for r in rows]

    def get_cached_replay_ids(self) -> list:
        with self.get_connection() as conn:
            rows = conn.execute("SELECT id FROM replays").fetchall()
            return [r["id"] for r in rows]
