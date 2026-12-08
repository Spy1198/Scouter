"""load_target_pages: only the target's threads, every page of them, without scanning the page store per thread."""
import os
import sqlite3
import tempfile
import unittest

import test_support  # noqa: F401  (stdin guard)
from alt_titles import load_target_pages

BASE = "https://www.smogon.com/forums/threads/"


class AllPostsTests(unittest.TestCase):
    def test_read_again_only_after_a_change_and_callers_cannot_spoil_it(self):
        from db import ScoutingDB
        db = ScoutingDB(os.path.join(tempfile.mkdtemp(), "t.db"))
        db.save_post("1", "t", "A", "2026-01-01", "x vs y", ["r1"])
        first = db.get_all_posts()
        first[0]["author"] = "changed"
        first[0]["replay_links"].append("r2")
        again = db.get_all_posts()
        self.assertEqual((again[0]["author"], again[0]["replay_links"]), ("A", ["r1"]))
        db.save_post("2", "t", "B", "2026-01-02", "z", [])
        self.assertEqual(len(db.get_all_posts()), 2)


class LoadTargetPagesTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.mkdtemp()
        self.path = os.path.join(folder, "t.db")
        conn = sqlite3.connect(self.path)
        conn.execute("CREATE TABLE posts (thread_id INTEGER, author TEXT)")
        conn.execute("CREATE TABLE cached_pages (url TEXT PRIMARY KEY, content TEXT)")
        conn.executemany("INSERT INTO posts VALUES (?, ?)",
                         [(11, "Some Player"), (22, "[CLAN] some player"), (33, "Other"), (44, "Some Player")])
        conn.executemany("INSERT INTO cached_pages VALUES (?, ?)", [
            (BASE + "a.11/", "a1"), (BASE + "a.11/page-2", "a2"), (BASE + "b.22/", "b1"), (BASE + "c.33/", "c1"),
            (BASE + "d.111/", "x"), (BASE + "e.44/", None), (BASE + "f-22.5/", "y")])
        conn.commit()
        conn.close()

    def test_every_page_of_the_targets_threads_and_nothing_else(self):
        self.assertEqual(load_target_pages(self.path, "Some Player"), ["a1", "a2", "b1"])

    def test_unknown_name(self):
        self.assertEqual(load_target_pages(self.path, "nobody"), [])
        self.assertEqual(load_target_pages(self.path, ""), [])


if __name__ == "__main__":
    unittest.main()
