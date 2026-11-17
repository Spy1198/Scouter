"""Tests for the bot_alts table (additive; player_alts untouched)."""

import os
import tempfile
import unittest

from db import ScoutingDB


class TestBotAlts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = ScoutingDB(os.path.join(self.tmp.name, "t.db"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_insert_and_read(self):
        self.db.upsert_bot_alt("Embery", "Me Ember", "meember", "title", "applied", {"corroborated": 3})
        rows = self.db.get_bot_alts("embery")
        self.assertEqual([(r["alt_id"], r["alt_name"], r["source"], r["status"]) for r in rows],
                         [("meember", "Me Ember", "title", "applied")])
        self.assertEqual(rows[0]["evidence"], {"corroborated": 3})

    def test_pending_to_applied(self):
        self.db.upsert_bot_alt("a", "X", "x", "title", "pending")
        self.db.upsert_bot_alt("a", "X", "x", "title", "applied")
        self.assertEqual(self.db.get_bot_alts("a")[0]["status"], "applied")

    def test_applied_not_downgraded(self):
        self.db.upsert_bot_alt("a", "X", "x", "title", "applied")
        self.db.upsert_bot_alt("a", "X", "x", "title", "candidate")
        self.db.upsert_bot_alt("a", "X", "x", "title", "pending")
        self.assertEqual(self.db.get_bot_alts("a")[0]["status"], "applied")

    def test_removed_is_sticky(self):
        self.db.upsert_bot_alt("a", "X", "x", "title", "applied")
        self.assertTrue(self.db.remove_bot_alt("a", "x"))
        self.db.upsert_bot_alt("a", "X", "x", "title", "applied")
        self.assertEqual(self.db.get_bot_alts("a")[0]["status"], "removed")
        self.assertFalse(self.db.remove_bot_alt("a", "x"))

    def test_status_filter(self):
        self.db.upsert_bot_alt("a", "X", "x", "title", "applied")
        self.db.upsert_bot_alt("a", "Y", "y", "strong", "candidate")
        self.assertEqual([r["alt_id"] for r in self.db.get_bot_alts("a", "applied")], ["x"])

    def test_player_alts_untouched(self):
        self.db.upsert_bot_alt("a", "X", "x", "title", "applied")
        self.assertEqual(self.db.get_player_alts("a"), [])

    def test_players_isolated(self):
        self.db.upsert_bot_alt("a", "X", "x", "title", "applied")
        self.assertEqual(self.db.get_bot_alts("b"), [])

    def test_remove_missing_returns_false(self):
        self.assertFalse(self.db.remove_bot_alt("a", "nope"))


if __name__ == "__main__":
    unittest.main()
