"""General discussion threads are never page-crawled; `scout-cli warm FORMAT` crawls a format without a player."""
import test_support  # noqa: F401  (stdin guard)
import io
import json
import os
import tempfile
import unittest
from types import SimpleNamespace

import scout_cli
import warm_cli
from discussion_threads import is_discussion_title


class Rule(unittest.TestCase):
    def test_discussion_qa_and_similar_titles_are_skipped(self):
        for title in ("SV OU Metagame Discussion v4", "SV OU Simple Questions, Simple Answers Thread", "Gen 8 OU Q&A",
                      "Gen 9 OU Suspect Discussion", "SV OU Viability Rankings", "Rate my team: OU", "OU RMT thread",
                      "Metagame Discussion", "SV OU Suggestions", "OU Feedback"):
            self.assertTrue(is_discussion_title(title), title)

    def test_tournament_threads_stay_in_scope(self):
        for title in ("The OLT XIII Discussion Thread", "OU Fall Seasonal - Round 7 (Losers Only)",
                      "Tours Plaza Premier Revival - Week 1", "OUPL X - Sign-ups", "OU Open Tournament Discussion",
                      "SSPL IV - Replays", "PTSL II - Quarta Semana", "Official Smogon Tournament XXII - Round 4-A",
                      "Metagame Discussion Week 3 Match Thread"):
            self.assertFalse(is_discussion_title(title), title)


    def test_commencement_threads_are_always_skipped(self):
        for title in ("PUPL XII - Commencement Thread", "OUPL X - Commencement",
                      "TLT X Tours' Leaderboard Tournament Commencement Thread",
                      "Official Smogon Tournament XXII - Commencement"):
            self.assertTrue(is_discussion_title(title), title)


class Warm(unittest.TestCase):
    def run_warm(self, passes, extra=()):
        calls, out = [], io.StringIO()
        tmp = tempfile.mkdtemp()

        def fake_run(argv, **kw):
            calls.append(argv)
            summary = argv[argv.index("--output") + 1]
            reasons = passes[min(len(calls), len(passes)) - 1]
            with open(summary, "w") as f:
                json.dump({"total_requests_used": 5, "subforums": [{"stopped_reason": r} for r in reasons]}, f)
            return SimpleNamespace(returncode=0)
        code = warm_cli.main(["gen9ou", "--since", "2026-01-01", *extra], run=fake_run,
                             ids_fn=lambda fmt, since: ["463", "464"], out=out, stop_file=os.path.join(tmp, "stop"))
        return code, calls, out.getvalue()

    def test_it_crawls_in_slices_until_every_subforum_is_done(self):
        code, calls, text = self.run_warm([["done", "crawl-seconds budget"], ["done", "older than since cutoff"]])
        self.assertEqual((code, len(calls)), (0, 2))
        argv = calls[0]
        self.assertIn("--crawl-only", argv)
        self.assertEqual(argv[argv.index("--subforums") + 1], "463,464")
        self.assertEqual(argv[argv.index("--format") + 1], "gen9ou")
        self.assertNotIn("--player", argv)
        self.assertIn("The cache is warm", text)

    def test_a_failed_pass_stops_with_a_resume_hint(self):
        out = io.StringIO()
        code = warm_cli.main(["gen9ou"], run=lambda argv, **kw: SimpleNamespace(returncode=3),
                             ids_fn=lambda f, s: ["463"], out=out, stop_file="/nonexistent/stop")
        self.assertEqual(code, 1)
        self.assertIn("continue from the cache", out.getvalue())

    def test_the_stop_file_stops_it(self):
        with tempfile.NamedTemporaryFile() as stop:
            out = io.StringIO()
            code = warm_cli.main(["gen9ou"], run=lambda *a, **k: self.fail("must not run"),
                                 ids_fn=lambda f, s: ["463"], out=out, stop_file=stop.name)
        self.assertEqual(code, 1)

    def test_scout_cli_dispatches_the_warm_command(self):
        seen = {}
        orig = warm_cli.main
        warm_cli.main = lambda argv, out=None, **kw: seen.setdefault("argv", argv) and 0
        try:
            self.assertEqual(scout_cli.main(["warm", "gen8ou"], out=io.StringIO()), 0)
        finally:
            warm_cli.main = orig
        self.assertEqual(seen["argv"], ["gen8ou"])


if __name__ == "__main__":
    unittest.main()
