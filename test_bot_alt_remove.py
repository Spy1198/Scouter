"""/scout-alt-remove (5.6): allow-list, validation, bot_alts tombstone only. Temp DBs only."""

import test_support  # noqa: F401  (installs the stdin guard: a test must never block on input())
import os
import tempfile
import unittest

from bot import NOT_AUTHORISED, handle_alt_remove
from bot_config import BotConfig
from db import ScoutingDB

CONFIG = BotConfig(token="T", guild_id=1, allowed_user_ids=frozenset({42}))


class TestAltRemove(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "t.db")
        self.db = ScoutingDB(self.path)
        self.db.upsert_bot_alt("Embery", "Me Ember", "meember", "title", "applied")
        self.db.save_player_alt("embery", "manual alt")

    def call(self, user=42, player="Embery", alt="Me Ember"):
        return handle_alt_remove(user, CONFIG, player=player, alt=alt, db_path=self.path)

    def status(self):
        return self.db.get_bot_alts("embery")[0]["status"]

    def test_denied(self):
        self.assertEqual(self.call(user=7), NOT_AUTHORISED)
        self.assertEqual(self.status(), "applied")

    def test_success_case_insensitive(self):
        self.assertIn("Removed", self.call(player="EMBERY", alt="me EMBER"))
        self.assertEqual(self.status(), "removed")

    def test_removed_not_readded(self):
        self.call()
        self.db.upsert_bot_alt("Embery", "Me Ember", "meember", "title", "applied")
        self.assertEqual(self.status(), "removed")

    def test_already_removed(self):
        self.call()
        self.assertIn("already removed", self.call())

    def test_not_found(self):
        self.assertIn("Not found", self.call(alt="Nobody"))
        self.assertEqual(self.status(), "applied")

    def test_invalid_input(self):
        for kw in ({"alt": ""}, {"alt": "bad<name>"}, {"player": ""}, {"player": "-x"}, {"alt": "a" * 31}):
            self.assertTrue(self.call(**kw).startswith("Invalid input:"), kw)
        self.assertEqual(self.status(), "applied")

    def test_player_alts_untouched(self):
        self.call()
        self.assertEqual(self.db.get_player_alts("embery"), ["manual alt"])

    def test_db_helper_outcomes(self):
        self.assertEqual(self.db.remove_bot_alt_by_name("embery", "Me  Ember"), "removed")
        self.assertEqual(self.db.remove_bot_alt_by_name("embery", "me ember"), "already_removed")
        self.assertEqual(self.db.remove_bot_alt_by_name("embery", "zzz"), "not_found")
        self.assertEqual(self.db.remove_bot_alt_by_name("embery", "!!!"), "not_found")


if __name__ == "__main__":
    unittest.main()
