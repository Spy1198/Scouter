"""Speed changes must not change results: each test pins both the answer and the saving."""
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

from db import ScoutingDB
from usage_threads import USAGE_THREAD_IDS_SQL


def _temp_db(case):
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    return ScoutingDB(os.path.join(tmp.name, "speed.db"))


class PerThreadUsageCheck(unittest.TestCase):
    def setUp(self):
        self.db = _temp_db(self)
        with sqlite3.connect(self.db.db_path) as conn:
            conn.executemany("INSERT INTO threads VALUES (?, ?, '', 0, NULL)",
                             [(str(i), f"SS OU Cup {i} - Week 1") for i in range(5000)])
            conn.execute("INSERT INTO threads VALUES ('u', 'SPL - Usage Stats', '', 0, NULL)")
        for tid in ("1", "u", "no-thread-row"):
            self.db.save_post(f"p{tid}", tid, "a", "1", "c", [], None, "url", "t")

    def _ids(self, tid):
        return [p["post_id"] for p in self.db.get_posts_for_thread(tid)]

    def test_usage_thread_posts_stay_hidden(self):
        self.assertEqual(self._ids("1"), ["p1"])
        self.assertEqual(self._ids("u"), [])
        self.assertEqual(self._ids("no-thread-row"), ["pno-thread-row"])
        with sqlite3.connect(self.db.db_path) as conn:
            self.assertEqual([r[0] for r in conn.execute(USAGE_THREAD_IDS_SQL)], ["u"])
        self.db.include_usage_threads = True
        self.assertEqual(self._ids("u"), ["pu"])

    def test_one_thread_does_not_scan_every_title(self):
        steps = []
        real_connect = sqlite3.connect

        def counting_connect(*a, **k):
            conn = real_connect(*a, **k)
            conn.set_progress_handler(lambda: steps.append(1), 1000)
            return conn

        with mock.patch("db.sqlite3.connect", counting_connect):
            self._ids("1")
        self.assertLess(len(steps), 5)  # a scan of 5000 titles takes hundreds of thousands of VM steps


if __name__ == "__main__":
    unittest.main()
