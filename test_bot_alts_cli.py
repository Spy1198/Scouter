"""CLI wiring for --bot-alts / --alt-deadline (scout.py) and the runner argv. Zero network."""

import unittest
from unittest.mock import patch

import scout

FAKE_RESULT = {"target_player": "Alice", "format": "gen9ou", "scouted_alts": [], "showdown_names_used": [],
               "confirmed": [], "unconfirmed": [], "stats": {}}


class TestCliFlags(unittest.TestCase):
    def parse(self, *extra):
        with patch("sys.argv", ["scout.py", "--player", "Alice", *extra]):
            return scout.parse_args()

    def test_defaults_off(self):
        args = self.parse()
        self.assertFalse(args.bot_alts)
        self.assertIsNone(args.alt_deadline)

    def test_flags_parse(self):
        args = self.parse("--bot-alts", "--alt-deadline=1763400000")
        self.assertTrue(args.bot_alts)
        self.assertEqual(args.alt_deadline, 1763400000.0)

    @patch("scout.run_pipeline")
    @patch("sys.stdout")
    def test_main_passes_flags_through(self, _out, mock_run):
        mock_run.return_value = FAKE_RESULT
        with patch("sys.argv", ["scout.py", "--player", "Alice", "--dry-run", "--bot-alts",
                                "--alt-deadline", "123"]):
            scout.main()
        kwargs = mock_run.call_args[1]
        self.assertTrue(kwargs["bot_alts"])
        self.assertEqual(kwargs["alt_deadline"], 123.0)

    @patch("scout.run_pipeline")
    @patch("sys.stdout")
    def test_main_default_is_off(self, _out, mock_run):
        mock_run.return_value = FAKE_RESULT
        with patch("sys.argv", ["scout.py", "--player", "Alice", "--dry-run"]):
            scout.main()
        kwargs = mock_run.call_args[1]
        self.assertFalse(kwargs["bot_alts"])
        self.assertIsNone(kwargs["alt_deadline"])

    @patch("scout.run_pipeline")
    @patch("sys.stdout")
    def test_flag_off_has_no_bot_alts_section_output(self, mock_out, mock_run):
        mock_run.return_value = FAKE_RESULT
        with patch("sys.argv", ["scout.py", "--player", "Alice", "--dry-run"]):
            scout.main()
        printed = "".join(c.args[0] for c in mock_out.write.call_args_list if c.args)
        self.assertNotIn("bot_alts", printed)


# Tests must never open the real scout.db (see test_support.py).
from test_support import isolate_default_db  # noqa: E402

setUpModule, tearDownModule = isolate_default_db()


if __name__ == "__main__":
    unittest.main()
