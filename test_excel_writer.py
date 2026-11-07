"""
Unit tests for excel_writer.py.
All sprite network calls and file lookups are mocked or use locally generated dummy images.
"""

import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

import openpyxl

from excel_writer import (
    GREY_FILL,
    HEADER_FILL,
    LOSS_FILL,
    SHEET_BUILDERS,
    WIN_FILL,
    build_workbook,
    get_forum_label,
    sort_matches_newest_first,
)
from sprites import BLANK_PNG_BYTES


class TestExcelWriter(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.dummy_sprite_path = os.path.join(self.temp_dir, "test_sprite.png")
        with open(self.dummy_sprite_path, "wb") as f:
            f.write(BLANK_PNG_BYTES)

        self.sample_results = {
            "target_player": "Alice",
            "format": "gen4ou",
            "scouted_alts": ["Alice", "WonderWoman"],
            "showdown_names_used": ["Alice", "WonderWoman"],
            "confirmed": [
                {
                    "replay_id": "gen4ou-older",
                    "player": "Alice",
                    "opponent": "Bob",
                    "result": "WIN",
                    "round_label": "Round 1",
                    "post_url": "https://www.smogon.com/forums/posts/1001/",
                    "replay_url": "https://replay.pokemonshowdown.com/gen4ou-older",
                    "uploadtime": 1000,
                    "date": "2026-05-01",
                    "formatid": "gen4ou",
                    "turn_count": 20,
                    "target_team": [
                        {"species": "Tyranitar"},
                        {"species": "Garchomp"},
                        {"species": "Heatran"},
                        {"species": "Rotom-Wash"},
                    ],  # 4 Pokémon (short team)
                    "opponent_team": [
                        {"species": "Skarmory"},
                        {"species": "Blissey"},
                    ],  # 2 Pokémon (short team)
                    "why_it_counts": "Player 'Alice' matched target player",
                },
                {
                    "replay_id": "gen4ou-newer",
                    "player": "WonderWoman",
                    "opponent": "Charlie",
                    "result": "LOSS",
                    "round_label": None,  # No forum label
                    "post_url": None,
                    "replay_url": "https://replay.pokemonshowdown.com/gen4ou-newer",
                    "uploadtime": 2000,
                    "date": "2026-05-15",
                    "formatid": "gen4ou",
                    "turn_count": 35,
                    "target_team": [
                        {"species": "Jirachi"},
                        {"species": "Suicune"},
                        {"species": "Breloom"},
                        {"species": "Latias"},
                        {"species": "Lucario"},
                        {"species": "Gengar"},
                    ],  # full 6 Pokémon
                    "opponent_team": [
                        {"species": "Zapdos"},
                        {"species": "Swampert"},
                        {"species": "Scizor"},
                        {"species": "Tyranitar"},
                        {"species": "Celebi"},
                        {"species": "Heatran"},
                    ],
                    "why_it_counts": "Player 'WonderWoman' matches scouted alt",
                },
                {
                    "replay_id": "gen4ou-tie",
                    "player": "Alice",
                    "opponent": "Dave",
                    "result": "TIE",
                    "round_label": "Round 2",
                    "post_url": "https://www.smogon.com/forums/posts/1002/",
                    "replay_url": "https://replay.pokemonshowdown.com/gen4ou-tie",
                    "uploadtime": 1500,
                    "date": "2026-05-10",
                    "formatid": "gen4ou",
                    "turn_count": 50,
                    "target_team": [{"species": "Zapdos"}],
                    "opponent_team": [{"species": "Raikou"}],
                    "why_it_counts": "Player 'Alice' matched target player",
                },
            ],
            "unconfirmed": [
                {
                    "replay_id": "gen4ou-unconf",
                    "round_label": "Round 3",
                    "post_url": "https://www.smogon.com/forums/posts/1003/",
                    "replay_url": "https://replay.pokemonshowdown.com/gen4ou-unconf",
                    "date": "2026-05-20",
                    "formatid": "gen4ou",
                    "players": ["Eve", "Frank"],
                    "forum_text_said": "Eve vs Frank g1",
                    "why_not_counted": "Neither player matches target player or known alts",
                }
            ],
            "stats": {
                "total_games": 3,
                "wins": 1,
                "losses": 1,
                "ties": 1,
                "unknown": 0,
            },
        }

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    @patch("excel_writer.get_sprite_path")
    def test_sheet_names_and_order(self, mock_sprite_path):
        """Verifies sheet names and exact sheet ordering for sheets 1, 2, 3, and 9."""
        mock_sprite_path.return_value = self.dummy_sprite_path
        out_path = build_workbook(self.sample_results, out_dir=self.temp_dir)

        self.assertTrue(os.path.exists(out_path))
        wb = openpyxl.load_workbook(out_path)
        expected_sheets = [
            "Player Resume",
            "Replay Summary",
            "Replay Links",
            "Unconfirmed",
        ]
        self.assertEqual(wb.sheetnames, expected_sheets)

    @patch("excel_writer.get_sprite_path")
    def test_header_text_and_styling(self, mock_sprite_path):
        """Verifies header row text, dark fill, and bold white text across all sheets."""
        mock_sprite_path.return_value = self.dummy_sprite_path
        out_path = build_workbook(self.sample_results, out_dir=self.temp_dir)
        wb = openpyxl.load_workbook(out_path)

        def assert_dark_header(cell):
            self.assertTrue(
                cell.fill.start_color.rgb.endswith("1F2937"),
                f"Expected header cell fill 1F2937, got {cell.fill.start_color.rgb}",
            )
            self.assertTrue(cell.font.bold, "Header text must be bold")
            self.assertTrue(
                cell.font.color.rgb.endswith("FFFFFF"),
                f"Expected white font color FFFFFF, got {cell.font.color.rgb}",
            )

        # 1. Player Resume
        ws1 = wb["Player Resume"]
        expected_ws1_headers = [
            "Primary User",
            "Tier",
            "Scouted Alts",
            "Showdown Names Used",
            "Total Games",
            "Wins",
            "Losses",
            "Unknown",
            "Win %",
        ]
        ws1_headers = [ws1.cell(row=1, column=c).value for c in range(1, len(expected_ws1_headers) + 1)]
        self.assertEqual(ws1_headers, expected_ws1_headers)
        for c in range(1, len(expected_ws1_headers) + 1):
            assert_dark_header(ws1.cell(row=1, column=c))

        # Check Player Resume data row values
        self.assertEqual(ws1.cell(row=2, column=1).value, "Alice")
        self.assertEqual(ws1.cell(row=2, column=2).value, "gen4ou")
        self.assertEqual(ws1.cell(row=2, column=3).value, "Alice, WonderWoman")
        self.assertEqual(ws1.cell(row=2, column=4).value, "Alice, WonderWoman")
        self.assertEqual(ws1.cell(row=2, column=5).value, 3)
        self.assertEqual(ws1.cell(row=2, column=6).value, 1)
        self.assertEqual(ws1.cell(row=2, column=7).value, 1)
        self.assertEqual(ws1.cell(row=2, column=8).value, 0)
        self.assertEqual(ws1.cell(row=2, column=9).value, "33.3%")

        # 2. Replay Summary
        ws2 = wb["Replay Summary"]
        self.assertEqual(ws2.cell(row=1, column=1).value, "Tournament/Week")
        self.assertEqual(ws2.cell(row=1, column=2).value, "Date")
        self.assertEqual(ws2.cell(row=1, column=3).value, "Format")
        self.assertEqual(ws2.cell(row=1, column=4).value, "Turns")
        self.assertEqual(ws2.cell(row=1, column=5).value, "Scouted Team")
        self.assertEqual(ws2.cell(row=1, column=11).value, "Scouted Player")
        self.assertEqual(ws2.cell(row=1, column=12).value, "vs")
        self.assertEqual(ws2.cell(row=1, column=13).value, "Opponent")
        self.assertEqual(ws2.cell(row=1, column=14).value, "Opponent Team")
        self.assertEqual(ws2.cell(row=1, column=20).value, "Result")
        self.assertEqual(ws2.cell(row=1, column=21).value, "Why it counts")
        for c in [1, 2, 3, 4, 5, 11, 12, 13, 14, 20, 21]:
            assert_dark_header(ws2.cell(row=1, column=c))

        # 3. Replay Links
        ws3 = wb["Replay Links"]
        self.assertEqual(ws3.cell(row=1, column=1).value, "Replay")
        assert_dark_header(ws3.cell(row=1, column=1))

        # 9. Unconfirmed
        ws9 = wb["Unconfirmed"]
        expected_ws9_headers = [
            "Tournament/Week",
            "Date",
            "Format",
            "Log Players",
            "Forum Text Said",
            "Why Not Counted",
        ]
        ws9_headers = [ws9.cell(row=1, column=c).value for c in range(1, len(expected_ws9_headers) + 1)]
        self.assertEqual(ws9_headers, expected_ws9_headers)
        for c in range(1, len(expected_ws9_headers) + 1):
            assert_dark_header(ws9.cell(row=1, column=c))

    @patch("excel_writer.get_sprite_path")
    def test_newest_first_ordering(self, mock_sprite_path):
        """Verifies matches are sorted descending by date/uploadtime in Replay Summary & Links."""
        mock_sprite_path.return_value = self.dummy_sprite_path
        out_path = build_workbook(self.sample_results, out_dir=self.temp_dir)
        wb = openpyxl.load_workbook(out_path)

        ws2 = wb["Replay Summary"]
        # Row 2 should be the newest match: uploadtime 2000 (2026-05-15)
        self.assertEqual(ws2.cell(row=2, column=2).value, "2026-05-15")
        self.assertEqual(ws2.cell(row=2, column=11).value, "WonderWoman")

        # Row 3 should be middle match: uploadtime 1500 (2026-05-10)
        self.assertEqual(ws2.cell(row=3, column=2).value, "2026-05-10")
        self.assertEqual(ws2.cell(row=3, column=11).value, "Alice")

        # Row 4 should be oldest match: uploadtime 1000 (2026-05-01)
        self.assertEqual(ws2.cell(row=4, column=2).value, "2026-05-01")
        self.assertEqual(ws2.cell(row=4, column=11).value, "Alice")

        # In Replay Links: rows must match this same newest-first order
        ws3 = wb["Replay Links"]
        self.assertEqual(
            ws3.cell(row=2, column=1).value,
            "https://replay.pokemonshowdown.com/gen4ou-newer",
        )
        self.assertEqual(
            ws3.cell(row=3, column=1).value,
            "https://replay.pokemonshowdown.com/gen4ou-tie",
        )
        self.assertEqual(
            ws3.cell(row=4, column=1).value,
            "https://replay.pokemonshowdown.com/gen4ou-older",
        )

    @patch("excel_writer.get_sprite_path")
    def test_row_fill_colors(self, mock_sprite_path):
        """Verifies row fill colors: light green for WIN, light red for LOSS, grey for UNKNOWN/TIE."""
        mock_sprite_path.return_value = self.dummy_sprite_path
        out_path = build_workbook(self.sample_results, out_dir=self.temp_dir)
        wb = openpyxl.load_workbook(out_path)

        ws2 = wb["Replay Summary"]

        # Row 2 is LOSS
        self.assertEqual(ws2.cell(row=2, column=20).value, "LOSS")
        for c in range(1, 22):
            fill = ws2.cell(row=2, column=c).fill
            self.assertTrue(
                fill.start_color.rgb.endswith("F8D7DA"),
                f"Expected light red F8D7DA for LOSS row, got {fill.start_color.rgb}",
            )

        # Row 3 is TIE
        self.assertEqual(ws2.cell(row=3, column=20).value, "TIE")
        for c in range(1, 22):
            fill = ws2.cell(row=3, column=c).fill
            self.assertTrue(
                fill.start_color.rgb.endswith("E2E3E5"),
                f"Expected grey E2E3E5 for TIE row, got {fill.start_color.rgb}",
            )

        # Row 4 is WIN
        self.assertEqual(ws2.cell(row=4, column=20).value, "WIN")
        for c in range(1, 22):
            fill = ws2.cell(row=4, column=c).fill
            self.assertTrue(
                fill.start_color.rgb.endswith("D1E7DD"),
                f"Expected light green D1E7DD for WIN row, got {fill.start_color.rgb}",
            )

    @patch("excel_writer.get_sprite_path")
    def test_hyperlinks(self, mock_sprite_path):
        """Verifies hyperlinks for forum posts, replay fallbacks, and (no forum label)."""
        mock_sprite_path.return_value = self.dummy_sprite_path
        out_path = build_workbook(self.sample_results, out_dir=self.temp_dir)
        wb = openpyxl.load_workbook(out_path)

        ws2 = wb["Replay Summary"]

        # Row 2: has no forum label -> shows "(no forum label)" hyperlinked to replay URL
        c2 = ws2.cell(row=2, column=1)
        self.assertEqual(c2.value, "(no forum label)")
        self.assertIsNotNone(c2.hyperlink)
        self.assertEqual(
            c2.hyperlink.target,
            "https://replay.pokemonshowdown.com/gen4ou-newer",
        )

        # Row 4: has round_label "Round 1" and post_url -> hyperlinked to forum post
        c4 = ws2.cell(row=4, column=1)
        self.assertEqual(c4.value, "Round 1")
        self.assertIsNotNone(c4.hyperlink)
        self.assertEqual(
            c4.hyperlink.target,
            "https://www.smogon.com/forums/posts/1001/",
        )

        # Replay Links sheet hyperlinks
        ws3 = wb["Replay Links"]
        self.assertIsNotNone(ws3.cell(row=2, column=1).hyperlink)
        self.assertEqual(
            ws3.cell(row=2, column=1).hyperlink.target,
            "https://replay.pokemonshowdown.com/gen4ou-newer",
        )

        # Unconfirmed sheet hyperlinks
        ws9 = wb["Unconfirmed"]
        c_unconf = ws9.cell(row=2, column=1)
        self.assertEqual(c_unconf.value, "Round 3")
        self.assertIsNotNone(c_unconf.hyperlink)
        self.assertEqual(
            c_unconf.hyperlink.target,
            "https://www.smogon.com/forums/posts/1003/",
        )

    @patch("excel_writer.get_sprite_path")
    def test_blank_cells_for_short_teams(self, mock_sprite_path):
        """Verifies that teams under 6 Pokémon leave extra sprite cells blank."""
        mock_sprite_path.return_value = self.dummy_sprite_path
        out_path = build_workbook(self.sample_results, out_dir=self.temp_dir)
        wb = openpyxl.load_workbook(out_path)

        ws2 = wb["Replay Summary"]
        # Row 4 is gen4ou-older:
        # Scouted team has 4 Pokémon (cols 5, 6, 7, 8). Cols 9 and 10 must be blank (None).
        # Opponent team has 2 Pokémon (cols 14, 15). Cols 16, 17, 18, 19 must be blank (None).
        self.assertIsNone(ws2.cell(row=4, column=9).value)
        self.assertIsNone(ws2.cell(row=4, column=10).value)
        self.assertIsNone(ws2.cell(row=4, column=16).value)
        self.assertIsNone(ws2.cell(row=4, column=17).value)
        self.assertIsNone(ws2.cell(row=4, column=18).value)
        self.assertIsNone(ws2.cell(row=4, column=19).value)

    def test_empty_results_dict_not_crashing(self):
        """Verifies build_workbook does not crash when passed an empty dictionary."""
        out_path = build_workbook({}, out_dir=self.temp_dir)
        self.assertTrue(os.path.exists(out_path))

        wb = openpyxl.load_workbook(out_path)
        self.assertEqual(
            wb.sheetnames,
            ["Player Resume", "Replay Summary", "Replay Links", "Unconfirmed"],
        )

        ws1 = wb["Player Resume"]
        self.assertEqual(ws1.cell(row=2, column=5).value, 0)  # Total games
        self.assertEqual(ws1.cell(row=2, column=9).value, "0.0%")  # Win %

    @patch("excel_writer.get_sprite_path")
    def test_missing_sprite_does_not_crash(self, mock_sprite_path):
        """Verifies that missing or unresolvable sprites do not crash workbook creation."""
        mock_sprite_path.return_value = None  # Sprite cannot be found
        out_path = build_workbook(self.sample_results, out_dir=self.temp_dir)
        self.assertTrue(os.path.exists(out_path))

    def test_format_agnostic_filename(self):
        """Verifies file name takes format and player from results dict without hardcoding gen8ou."""
        custom_results = {
            "target_player": "Red",
            "format": "gen1ou",
            "confirmed": [],
        }
        out_path = build_workbook(custom_results, out_dir=self.temp_dir)
        base = os.path.basename(out_path)
        self.assertTrue(base.startswith("Red_gen1ou_"))
        self.assertTrue(base.endswith(".xlsx"))

    @patch("excel_writer.get_sprite_path")
    def test_different_formatids_in_replay_summary_and_unconfirmed(self, mock_sprite_path):
        """Verifies Format column in Replay Summary and Unconfirmed uses each game's own formatid."""
        mock_sprite_path.return_value = self.dummy_sprite_path

        results = {
            "target_player": "Alice",
            "format": "gen9ou",
            "confirmed": [
                {
                    "replay_id": "gen7ou-game1",
                    "player": "Alice",
                    "opponent": "Bob",
                    "result": "WIN",
                    "date": "2026-05-01",
                    "uploadtime": 1000,
                    "formatid": "gen7ou",
                },
                {
                    "replay_id": "gen8ou-game2",
                    "player": "Alice",
                    "opponent": "Charlie",
                    "result": "LOSS",
                    "date": "2026-05-02",
                    "uploadtime": 2000,
                    "formatid": "gen8ou",
                },
            ],
            "unconfirmed": [
                {
                    "replay_id": "gen7ou-unconf1",
                    "date": "2026-05-01",
                    "formatid": "gen7ou",
                    "players": ["Dave", "Eve"],
                    "why_not_counted": "Neither player matches target player or known alts",
                },
                {
                    "replay_id": "gen8ou-unconf2",
                    "date": "2026-05-02",
                    "formatid": "gen8ou",
                    "players": ["Frank", "Grace"],
                    "why_not_counted": "Neither player matches target player or known alts",
                },
            ],
        }

        out_path = build_workbook(results, out_dir=self.temp_dir)
        wb = openpyxl.load_workbook(out_path)

        # 1. Replay Summary sheet: sorted newest first (gen8ou at uploadtime 2000, gen7ou at 1000)
        ws_summary = wb["Replay Summary"]
        self.assertEqual(ws_summary.cell(row=2, column=3).value, "gen8ou")
        self.assertEqual(ws_summary.cell(row=3, column=3).value, "gen7ou")

        # 2. Unconfirmed sheet: in order (gen7ou, then gen8ou)
        ws_unconf = wb["Unconfirmed"]
        self.assertEqual(ws_unconf.cell(row=2, column=3).value, "gen7ou")
        self.assertEqual(ws_unconf.cell(row=3, column=3).value, "gen8ou")

        # File name still uses results["format"]
        base = os.path.basename(out_path)
        self.assertTrue(base.startswith("Alice_gen9ou_"))


if __name__ == "__main__":
    unittest.main()
