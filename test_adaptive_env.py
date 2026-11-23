"""SCOUT_ADAPTIVE_RATE / SCOUT_SMOGON_MAX_RPS reach the scout child process; every other SCOUT_* variable and the
bot token stay stripped. Fake envs and a fake spawn only: no network, no real DB, no real subprocess."""

import test_support  # noqa: F401  (installs the stdin guard: a test must never block on input())
import os
import tempfile
import unittest
from unittest.mock import patch

from bot_config import BotConfig, ConfigError, load_config
from scout_runner import CHILD_ENV_ALLOWLIST, _child_env
from test_scout_runner import FakeSpawn, RunnerTestCase

TOKEN = "SUPER-SECRET-TOKEN-123"


class TestChildEnvAllowlist(unittest.TestCase):
    def test_allowlist_is_exactly_the_two_adaptive_vars(self):
        self.assertEqual(set(CHILD_ENV_ALLOWLIST), {"SCOUT_ADAPTIVE_RATE", "SCOUT_SMOGON_MAX_RPS"})

    def test_inherited_scout_vars_are_all_stripped_even_the_allowlisted_ones(self):
        fake = {"SCOUT_BOT_TOKEN": TOKEN, "SCOUT_PAIRING_FIRST": "1", "SCOUT_REPLAY_WORKERS": "3",
                "SCOUT_ADAPTIVE_RATE": "1", "SCOUT_SMOGON_MAX_RPS": "2", "PATH": "/bin", "KEEP_ME": "1"}
        with patch.dict(os.environ, fake, clear=True):
            env = _child_env()
        self.assertEqual(env, {"PATH": "/bin", "KEEP_ME": "1"})

    def test_extra_adds_only_allowlisted_names(self):
        extra = {"SCOUT_ADAPTIVE_RATE": "1", "SCOUT_SMOGON_MAX_RPS": "1.5",
                 "SCOUT_BOT_TOKEN": TOKEN, "SCOUT_GUILD_ID": "1", "SCOUT_PAIRING_FIRST": "1", "SCOUT_FOO": "x"}
        with patch.dict(os.environ, {"KEEP_ME": "1", "SCOUT_BOT_TOKEN": TOKEN}, clear=True):
            env = _child_env(extra)
        self.assertEqual(env["SCOUT_ADAPTIVE_RATE"], "1")
        self.assertEqual(env["SCOUT_SMOGON_MAX_RPS"], "1.5")
        self.assertEqual(env["KEEP_ME"], "1")
        self.assertEqual({k for k in env if k.startswith("SCOUT_")}, set(CHILD_ENV_ALLOWLIST))
        self.assertNotIn(TOKEN, env.values())

    def test_empty_or_missing_extra_values_add_nothing(self):
        with patch.dict(os.environ, {"KEEP_ME": "1"}, clear=True):
            self.assertEqual(_child_env(None), {"KEEP_ME": "1"})
            self.assertEqual(_child_env({}), {"KEEP_ME": "1"})
            self.assertEqual(_child_env({"SCOUT_ADAPTIVE_RATE": "", "SCOUT_SMOGON_MAX_RPS": None}), {"KEEP_ME": "1"})
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(_child_env({"SCOUT_SMOGON_MAX_RPS": "2"}), {"SCOUT_SMOGON_MAX_RPS": "2"})


class TestRunScoutChildEnv(RunnerTestCase):
    async def test_spawned_env_has_only_allowlisted_scout_vars_and_no_token(self):
        spawn = FakeSpawn(self.base)
        fake = {"SCOUT_BOT_TOKEN": TOKEN, "SCOUT_PAIRING_FIRST": "1", "KEEP_ME": "1"}
        with patch.dict(os.environ, fake):
            await self.run_it(spawn, child_env={"SCOUT_ADAPTIVE_RATE": "1", "SCOUT_SMOGON_MAX_RPS": "1.0",
                                                "SCOUT_BOT_TOKEN": TOKEN, "SCOUT_GUILD_ID": "1"})
        env = spawn.kwargs["env"]
        self.assertEqual(env["SCOUT_ADAPTIVE_RATE"], "1")
        self.assertEqual(env["SCOUT_SMOGON_MAX_RPS"], "1.0")
        self.assertEqual(env["KEEP_ME"], "1")
        self.assertEqual({k for k in env if k.startswith("SCOUT_")}, set(CHILD_ENV_ALLOWLIST))
        self.assertNotIn(TOKEN, env.values())
        self.assertFalse([a for a in spawn.argv if TOKEN in a])  # nor on the command line

    async def test_default_run_passes_no_scout_vars(self):
        spawn = FakeSpawn(self.base)
        with patch.dict(os.environ, {"SCOUT_BOT_TOKEN": TOKEN, "SCOUT_ADAPTIVE_RATE": "1", "KEEP_ME": "1"}):
            await self.run_it(spawn)
        self.assertFalse([k for k in spawn.kwargs["env"] if k.startswith("SCOUT_")])
        self.assertEqual(spawn.kwargs["env"]["KEEP_ME"], "1")


class TestBotConfigAdaptive(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "bot.env")

    def cfg(self, file_lines="", environ=None):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(f"SCOUT_BOT_TOKEN={TOKEN}\nSCOUT_GUILD_ID=1\nSCOUT_ALLOWED_USER_IDS=2\n{file_lines}")
        return load_config(self.path, environ=environ or {})

    def test_defaults_off(self):
        c = self.cfg()
        self.assertFalse(c.adaptive_rate)
        self.assertIsNone(c.smogon_max_rps)
        c = BotConfig(token="t", guild_id=1, allowed_user_ids=frozenset({2}))
        self.assertFalse(c.adaptive_rate)
        self.assertIsNone(c.smogon_max_rps)

    def test_from_bot_env_file(self):
        c = self.cfg("SCOUT_ADAPTIVE_RATE=1\nSCOUT_SMOGON_MAX_RPS=1.5\n")
        self.assertTrue(c.adaptive_rate)
        self.assertEqual(c.smogon_max_rps, 1.5)

    def test_from_environment_and_environment_overrides_file(self):
        c = self.cfg("SCOUT_ADAPTIVE_RATE=0\nSCOUT_SMOGON_MAX_RPS=1.0\n",
                     environ={"SCOUT_ADAPTIVE_RATE": "true", "SCOUT_SMOGON_MAX_RPS": "2"})
        self.assertTrue(c.adaptive_rate)
        self.assertEqual(c.smogon_max_rps, 2.0)

    def test_bad_cap_fails_at_startup_without_leaking_the_token(self):
        for bad in ("x", "0", "-1", "inf", "nan"):
            with self.assertRaises(ConfigError) as cm:
                self.cfg(f"SCOUT_SMOGON_MAX_RPS={bad}\n")
            self.assertNotIn(TOKEN, str(cm.exception))


class TestBotPassesAdaptiveEnv(unittest.IsolatedAsyncioTestCase):
    async def run_service(self, **cfg):
        from bot import ScoutService
        from test_bot_handler import ENTRIES, KwargsRunner, FakeRenderer, FakeUploader, make_result
        from test_scout_job import FakeResponder
        config = BotConfig(token=TOKEN, guild_id=1, allowed_user_ids=frozenset({42}), **cfg)
        runner = KwargsRunner(make_result())
        service = ScoutService(config, ENTRIES, first_tier_fn=lambda p: "cached", run_fn=runner, upload_fn=FakeUploader(), render_fn=FakeRenderer(),
                               db_path="/nonexistent/scout.db")
        await service.handle(42, FakeResponder(), player="Alice")
        return runner.kwargs[0]

    async def test_off_passes_nothing_extra(self):
        self.assertEqual(await self.run_service(smogon_max_rps=2.0), {"timeout": 840})  # cap alone does nothing

    async def test_on_passes_flag_only(self):
        kw = await self.run_service(adaptive_rate=True)
        self.assertEqual(kw["child_env"], {"SCOUT_ADAPTIVE_RATE": "1"})

    async def test_on_passes_flag_and_cap_and_never_the_token(self):
        kw = await self.run_service(adaptive_rate=True, smogon_max_rps=1.5)
        self.assertEqual(kw["child_env"], {"SCOUT_ADAPTIVE_RATE": "1", "SCOUT_SMOGON_MAX_RPS": "1.5"})
        self.assertNotIn(TOKEN, repr(kw))


if __name__ == "__main__":
    unittest.main()
