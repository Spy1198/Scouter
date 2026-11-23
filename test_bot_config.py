"""Unit tests for bot_config.py and the bot.py request handler. No network, no Discord connection."""

import test_support  # noqa: F401  (installs the stdin guard: a test must never block on input())
import json
import os
import tempfile
import unittest
from datetime import date

from bot_config import (
    ConfigError,
    BotConfig,
    check_subforums_file,
    is_authorised,
    load_config,
    load_env_file,
)
from bot import NOT_AUTHORISED, handle_scout_request

SECRET = "SECRET-TOKEN-VALUE-123"


class TestEnvAndConfig(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env_path = os.path.join(self.tmp.name, "bot.env")

    def _write_env(self, text):
        with open(self.env_path, "w", encoding="utf-8") as f:
            f.write(text)

    def test_load_env_file_parsing(self):
        self._write_env('# comment\n\nA=1\nexport B="two words"\nC=\'x\'\nNOEQUALS\n D = spaced \n')
        self.assertEqual(load_env_file(self.env_path), {"A": "1", "B": "two words", "C": "x", "D": "spaced"})

    def test_missing_env_file_gives_empty(self):
        self.assertEqual(load_env_file(os.path.join(self.tmp.name, "nope.env")), {})

    def test_load_config_from_file(self):
        self._write_env(f"SCOUT_BOT_TOKEN={SECRET}\nSCOUT_GUILD_ID=123\nSCOUT_ALLOWED_USER_IDS=1, 2 3\n")
        cfg = load_config(self.env_path, environ={})
        self.assertEqual(cfg.token, SECRET)
        self.assertEqual(cfg.guild_id, 123)
        self.assertEqual(cfg.allowed_user_ids, frozenset({1, 2, 3}))

    def test_environment_overrides_file(self):
        self._write_env("SCOUT_BOT_TOKEN=filetoken\nSCOUT_GUILD_ID=1\nSCOUT_ALLOWED_USER_IDS=1\n")
        cfg = load_config(self.env_path, environ={"SCOUT_BOT_TOKEN": "envtoken", "SCOUT_GUILD_ID": "9"})
        self.assertEqual((cfg.token, cfg.guild_id), ("envtoken", 9))

    def test_environment_only_no_file(self):
        env = {"SCOUT_BOT_TOKEN": SECRET, "SCOUT_GUILD_ID": "5", "SCOUT_ALLOWED_USER_IDS": "7"}
        cfg = load_config(os.path.join(self.tmp.name, "nope.env"), environ=env)
        self.assertEqual(cfg.allowed_user_ids, frozenset({7}))

    def test_missing_values_raise_without_leaking(self):
        base = {"SCOUT_BOT_TOKEN": SECRET, "SCOUT_GUILD_ID": "5", "SCOUT_ALLOWED_USER_IDS": "7"}
        for drop in base:
            env = {k: v for k, v in base.items() if k != drop}
            with self.assertRaises(ConfigError) as ctx:
                load_config(os.path.join(self.tmp.name, "nope.env"), environ=env)
            self.assertIn(drop, str(ctx.exception))
            self.assertNotIn(SECRET, str(ctx.exception))

    def test_non_numeric_ids_raise_without_echoing_value(self):
        for key, value in [("SCOUT_GUILD_ID", "abc"), ("SCOUT_ALLOWED_USER_IDS", "1,xyz")]:
            env = {"SCOUT_BOT_TOKEN": SECRET, "SCOUT_GUILD_ID": "5", "SCOUT_ALLOWED_USER_IDS": "7", key: value}
            with self.assertRaises(ConfigError) as ctx:
                load_config(os.path.join(self.tmp.name, "nope.env"), environ=env)
            self.assertNotIn(value, str(ctx.exception))
            self.assertNotIn(SECRET, str(ctx.exception))

    def test_empty_allow_list_fails_closed(self):
        env = {"SCOUT_BOT_TOKEN": SECRET, "SCOUT_GUILD_ID": "5", "SCOUT_ALLOWED_USER_IDS": " , "}
        with self.assertRaises(ConfigError):
            load_config(os.path.join(self.tmp.name, "nope.env"), environ=env)

    def test_token_not_in_repr_or_str(self):
        cfg = BotConfig(token=SECRET, guild_id=1, allowed_user_ids=frozenset({2}))
        self.assertNotIn(SECRET, repr(cfg))
        self.assertNotIn(SECRET, str(cfg))

    def test_is_authorised(self):
        cfg = BotConfig(token=SECRET, guild_id=1, allowed_user_ids=frozenset({2}))
        self.assertTrue(is_authorised(2, cfg))
        self.assertFalse(is_authorised(3, cfg))


class TestSubforumsStartupCheck(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "subforums.json")

    def _write(self, data):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(data if isinstance(data, str) else json.dumps(data))

    @staticmethod
    def _entries(n):
        return [{"id": str(100 + i), "name": f"Forum {i}", "url": f"/forums/forums/f.{100 + i}/"} for i in range(n)]

    def test_exactly_60_entries_ok(self):
        self._write({"count": 60, "subforums": self._entries(60)})
        self.assertEqual(len(check_subforums_file(self.path)), 60)

    def test_plain_list_form_ok(self):
        self._write(self._entries(60))
        self.assertEqual(len(check_subforums_file(self.path)), 60)

    def test_59_and_61_rejected(self):
        for n in (59, 61):
            self._write({"subforums": self._entries(n)})
            with self.assertRaises(ConfigError) as ctx:
                check_subforums_file(self.path)
            self.assertIn(str(n), str(ctx.exception))

    def test_missing_file_rejected(self):
        with self.assertRaises(ConfigError):
            check_subforums_file(os.path.join(self.tmp.name, "absent.json"))

    def test_invalid_json_rejected(self):
        self._write("{not json")
        with self.assertRaises(ConfigError):
            check_subforums_file(self.path)

    def test_entries_without_id_do_not_count(self):
        entries = self._entries(59) + [{"name": "no id"}]
        self._write({"subforums": entries})
        with self.assertRaises(ConfigError):
            check_subforums_file(self.path)

    def test_custom_expected_count(self):
        self._write({"subforums": self._entries(3)})
        self.assertEqual(len(check_subforums_file(self.path, expected=3)), 3)


class TestHandleScoutRequest(unittest.TestCase):
    CFG = BotConfig(token=SECRET, guild_id=1, allowed_user_ids=frozenset({42}))
    ENTRIES = [{"id": "49", "name": "Smogon Tour"}]
    TODAY = date(2026, 11, 16)

    def _call(self, user_id, **kw):
        return handle_scout_request(user_id, self.CFG, entries=self.ENTRIES, today=self.TODAY, **kw)

    def test_unauthorised_user_gets_not_authorised_before_validation(self):
        ok, msg, req = self._call(7, player="-definitely bad")
        self.assertEqual((ok, msg, req), (False, NOT_AUTHORISED, None))

    def test_authorised_valid_request(self):
        ok, msg, req = self._call(42, player="SorRel", tour="49")
        self.assertTrue(ok)
        self.assertEqual((req.player, req.format, req.since, req.tour), ("SorRel", "gen9ou", "2025-11-16", ["49"]))
        self.assertIn("nothing was run", msg)
        self.assertNotIn(SECRET, msg)

    def test_authorised_invalid_request(self):
        ok, msg, req = self._call(42, player="a/b")
        self.assertFalse(ok)
        self.assertTrue(msg.startswith("Invalid input:"))
        self.assertIsNone(req)


class TestBotAltsSwitch(unittest.TestCase):
    BASE = f"SCOUT_BOT_TOKEN={SECRET}\nSCOUT_GUILD_ID=1\nSCOUT_ALLOWED_USER_IDS=1\n"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env_path = os.path.join(self.tmp.name, "bot.env")

    def _cfg(self, file_extra="", environ=None):
        with open(self.env_path, "w", encoding="utf-8") as f:
            f.write(self.BASE + file_extra)
        return load_config(self.env_path, environ=environ or {})

    def test_unset_is_off(self):
        self.assertFalse(self._cfg().bot_alts)

    def test_on_values(self):
        for v in ("1", "true", "TRUE", "Yes", " True "):
            self.assertTrue(self._cfg(f"SCOUT_BOT_ALTS={v}\n").bot_alts, v)

    def test_off_values(self):
        for v in ("0", "false", "no", "garbage", "2", ""):
            self.assertFalse(self._cfg(f"SCOUT_BOT_ALTS={v}\n").bot_alts, v)

    def test_environment_overrides_file(self):
        self.assertTrue(self._cfg("SCOUT_BOT_ALTS=0\n", {"SCOUT_BOT_ALTS": "yes"}).bot_alts)
        self.assertFalse(self._cfg("SCOUT_BOT_ALTS=1\n", {"SCOUT_BOT_ALTS": "no"}).bot_alts)

    def test_default_dataclass_is_off_and_token_hidden(self):
        cfg = BotConfig(token=SECRET, guild_id=1, allowed_user_ids=frozenset({1}))
        self.assertFalse(cfg.bot_alts)
        self.assertNotIn(SECRET, repr(cfg))


if __name__ == "__main__":
    unittest.main()
