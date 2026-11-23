"""Summary lines for bot-found alts (5.5). Absent or empty bot_alts must leave the output unchanged."""

import test_support  # noqa: F401  (installs the stdin guard: a test must never block on input())
import unittest

from scout_runner import RunResult
from summary import build_summary

XLSX = "/srv/Scouter/output/SorRel_gen9ou_20261116_020000.xlsx"


def run_with(**extra):
    res = {"target_player": "SorRel", "format": "gen9ou", "since": "2025-11-16", "scouted_alts": ["SorRel"],
           "stats": {"total_games": 5, "wins": 3, "losses": 2, "ties": 0, "unknown": 0, "unconfirmed_count": 0}}
    res.update(extra)
    return RunResult(clean=True, problems=(), tier="cold", job_id="j", exit_code=0, xlsx_path=XLSX,
                     results=res, output="")


ALTS = [
    {"name": "Old Name", "alt_id": "oldname", "source": "title", "evidence": {"title_posts": 2}, "search_truncated": False},
    {"name": "Pair Alt", "alt_id": "pairalt", "source": "strong", "evidence": {"recurrence_count": 3}, "search_truncated": False},
]


class TestBotAltSummary(unittest.TestCase):
    def test_with_alts(self):
        text = build_summary(run_with(bot_alts=ALTS))
        self.assertIn("Auto-found alts: Old Name", text)
        self.assertNotIn("Showdown-verified", text)
        self.assertIn('Old Name (title "formerly")', text)
        self.assertIn("Pair Alt (forum pairing ×3)", text)
        self.assertNotIn("cut short", text)

    def test_with_alts_truncated(self):
        alts = [dict(ALTS[0], search_truncated=True), ALTS[1]]
        text = build_summary(run_with(bot_alts=alts))
        self.assertIn("⚠ Alt search was cut short for: Old Name;", text)
        self.assertNotIn("cut short for: Old Name, Pair", text)

    def test_none_is_byte_identical(self):
        base = build_summary(run_with())
        self.assertEqual(build_summary(run_with(bot_alts=[])), base)
        self.assertEqual(build_summary(run_with(bot_alts=None)), base)
        self.assertNotIn("Auto-found", base)

    def test_names_escaped(self):
        text = build_summary(run_with(bot_alts=[dict(ALTS[0], name="@everyone *x*")]))
        self.assertNotIn("@everyone", text)


if __name__ == "__main__":
    unittest.main()
