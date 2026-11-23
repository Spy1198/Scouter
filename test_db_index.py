"""ScoutingDB creates idx_posts_thread (thread_id, date) so per-thread post lookups do not scan the posts table."""
import os
import sqlite3
import tempfile
import unittest

from db import ScoutingDB


def _index_columns(path, name="idx_posts_thread"):
    with sqlite3.connect(path) as c:
        return [r[2] for r in c.execute(f"PRAGMA index_info({name})").fetchall()]


class TestPostsThreadIndex(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "t.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_index_created_on_fresh_db(self):
        ScoutingDB(self.path)
        self.assertEqual(_index_columns(self.path), ["thread_id", "date"])

    def test_reopen_is_idempotent(self):
        ScoutingDB(self.path)
        ScoutingDB(self.path)
        with sqlite3.connect(self.path) as c:
            n = c.execute("SELECT COUNT(*) FROM sqlite_master WHERE name = 'idx_posts_thread'").fetchone()[0]
        self.assertEqual(n, 1)

    def test_existing_db_without_index_gets_it(self):
        db = ScoutingDB(self.path)
        with sqlite3.connect(self.path) as c:
            c.execute("DROP INDEX idx_posts_thread")
        self.assertEqual(_index_columns(self.path), [])
        ScoutingDB(self.path)
        self.assertEqual(_index_columns(self.path), ["thread_id", "date"])
        self.assertIsNotNone(db)

    def test_thread_lookup_uses_index_and_keeps_order(self):
        db = ScoutingDB(self.path)
        for pid, tid, date in (("p3", "7", "2026-03-01"), ("p1", "7", "2026-01-01"),
                               ("p2", "7", "2026-02-01"), ("x", "8", "2026-01-15")):
            db.save_post(post_id=pid, thread_id=tid, author="a", date=date, content="c", replay_links=[],
                         round_label=None, text_raw="c")
        self.assertEqual([p["post_id"] for p in db.get_posts_for_thread("7")], ["p1", "p2", "p3"])
        with sqlite3.connect(self.path) as c:
            plan = " ".join(str(r[3]) for r in c.execute(
                "EXPLAIN QUERY PLAN SELECT * FROM posts WHERE thread_id = ? ORDER BY date ASC", ("7",)))
        self.assertIn("idx_posts_thread", plan)
        self.assertNotIn("TEMP B-TREE", plan)  # date order comes from the index, no sort step


if __name__ == "__main__":
    unittest.main()
