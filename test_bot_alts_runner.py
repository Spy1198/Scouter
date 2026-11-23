"""Runner wiring for bot alts: argv flags, deadline arithmetic, default OFF. Fake subprocess, no network."""

import test_support  # noqa: F401  (installs the stdin guard: a test must never block on input())
import unittest
from unittest.mock import patch

import scout_runner
from alt_verify import ALT_TOTAL_BUDGET_S
from scout_runner import ALT_DEADLINE_MARGIN, DEFAULT_TIMEOUT, TIERS, build_argv
from test_scout_runner import FakeSpawn, RunnerTestCase, make_request


class TestBuildArgvBotAlts(unittest.TestCase):
    def test_default_argv_has_no_bot_flags(self):
        argv = build_argv(make_request(), "/tmp/j.json", "cold", python="PY")
        self.assertFalse([a for a in argv if "bot-alts" in a or "alt-deadline" in a])

    def test_flags_added_when_on(self):
        argv = build_argv(make_request(), "/tmp/j.json", "cold", python="PY",
                          bot_alts=True, alt_deadline=1763400750.4)
        self.assertIn("--bot-alts", argv)
        self.assertIn("--alt-deadline=1763400750", argv)

    def test_deadline_ignored_without_flag(self):
        argv = build_argv(make_request(), "/tmp/j.json", "cold", python="PY", alt_deadline=5.0)
        self.assertFalse([a for a in argv if "alt-deadline" in a])

    def test_flag_without_deadline(self):
        argv = build_argv(make_request(), "/tmp/j.json", "cold", python="PY", bot_alts=True)
        self.assertIn("--bot-alts", argv)
        self.assertFalse([a for a in argv if "alt-deadline" in a])

    def test_existing_flags_unchanged_with_bot_alts(self):
        base = build_argv(make_request(), "/tmp/j.json", "cold", python="PY")
        on = build_argv(make_request(), "/tmp/j.json", "cold", python="PY", bot_alts=True, alt_deadline=1.0)
        self.assertEqual(on[:len(base)], base)


class TestRunScoutBotAlts(RunnerTestCase):
    async def test_default_is_off(self):
        spawn = FakeSpawn(self.base)
        await self.run_it(spawn)
        self.assertFalse([a for a in spawn.argv if "bot-alts" in a or "alt-deadline" in a])

    async def test_on_passes_deadline_90s_before_kill(self):
        spawn = FakeSpawn(self.base)
        with patch.object(scout_runner.time, "time", return_value=1_000_000.0):
            await self.run_it(spawn, bot_alts=True)
        self.assertIn("--bot-alts", spawn.argv)
        self.assertIn(f"--alt-deadline={1_000_000 + DEFAULT_TIMEOUT - ALT_DEADLINE_MARGIN}", spawn.argv)

    async def test_deadline_follows_custom_timeout(self):
        spawn = FakeSpawn(self.base)
        with patch.object(scout_runner.time, "time", return_value=2_000_000.0):
            await self.run_it(spawn, bot_alts=True, timeout=300)
        self.assertIn(f"--alt-deadline={2_000_000 + 300 - ALT_DEADLINE_MARGIN}", spawn.argv)


class TestAltTimeBudget(unittest.TestCase):
    def test_runner_default_off(self):
        import inspect
        self.assertFalse(inspect.signature(scout_runner.run_scout).parameters["bot_alts"].default)

    def test_cold_worst_case_plus_alt_budget_leaves_30s(self):
        req, fetches = TIERS["cold"]
        worst_case = req * 2.7 + fetches * 1.6 + 30
        self.assertLessEqual(worst_case + ALT_TOTAL_BUDGET_S, DEFAULT_TIMEOUT - 30)

    def test_alt_step_cannot_start_inside_final_margin(self):
        # deadline = start + 840 - 90 = 750 s; a step started just before it still ends before the kill
        self.assertLessEqual(DEFAULT_TIMEOUT - ALT_DEADLINE_MARGIN + ALT_TOTAL_BUDGET_S, DEFAULT_TIMEOUT - 30)


if __name__ == "__main__":
    unittest.main()
