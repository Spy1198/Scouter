"""Tests for forum_alias_ids (temp DB, no network)."""

import os
import tempfile
import unittest

from alt_aliases import MIN_ALIAS_TITLE_POSTS, forum_alias_ids
from db import ScoutingDB


class TestForumAliasIds(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = ScoutingDB(os.path.join(self.tmp.name, "t.db"))

    def tearDown(self):
        self.tmp.cleanup()

    def alias(self, titles=None, known=(), removed=()):
        return forum_alias_ids(self.db, "Embery", known, removed, title_loader=lambda p, t: titles or {})

    def test_fresh_title_with_enough_posts(self):
        self.assertEqual(self.alias({"Me Ember": 116}), {"meember": "Me Ember"})

    def test_weak_title_below_minimum_ignored(self):
        self.assertEqual(self.alias({"Me Ember": MIN_ALIAS_TITLE_POSTS - 1}), {})

    def test_stored_title_rows_any_live_status(self):
        for st, name in (("pending", "Aaa Bbb"), ("candidate", "Ccc Ddd"), ("applied", "Eee Fff")):
            self.db.upsert_bot_alt("Embery", name, name.replace(" ", "").lower(), "title", st)
        self.assertEqual(set(self.alias()), {"aaabbb", "cccddd", "eeefff"})

    def test_removed_stored_and_removed_ids_excluded(self):
        self.db.upsert_bot_alt("Embery", "Me Ember", "meember", "title", "pending")
        self.db.remove_bot_alt("Embery", "meember")
        self.assertEqual(self.alias({"Me Ember": 116}), {})
        self.assertEqual(self.alias({"Zed Alias": 50}, removed=["zedalias"]), {})

    def test_non_title_rows_and_known_ids_not_aliases(self):
        self.db.upsert_bot_alt("Embery", "Strong One", "strongone", "strong", "candidate")
        self.assertEqual(self.alias({"you ember": 50}, known=["youember"]), {})
        self.assertEqual(self.alias(), {})

    def test_invalid_names_dropped(self):
        self.assertEqual(self.alias({"Embery": 50, "x" * 30: 50, "gen9ou": 50}), {})

    def test_loader_failure_is_nonfatal(self):
        def boom(p, t):
            raise OSError("db")
        self.assertEqual(forum_alias_ids(self.db, "Embery", [], title_loader=boom), {})


if __name__ == "__main__":
    unittest.main()
