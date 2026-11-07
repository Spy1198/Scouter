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
    build_teams_details,
    build_teams_used,
    build_workbook,
    clean_thread_title,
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
            "Teams Used",
            "Teams Details",
            "Opponent Teams Details",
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
            [
                "Player Resume",
                "Replay Summary",
                "Replay Links",
                "Teams Used",
                "Teams Details",
                "Opponent Teams Details",
                "Unconfirmed",
            ],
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

    def test_clean_thread_title_hand_made_titles(self):
        """Verifies cleaning thread titles: strips trailing status tags, keeps scores and text, collapses whitespace."""
        # 1. 'Smogon Masters IV - Round 7 [4-2]' stays unchanged
        self.assertEqual(
            clean_thread_title("Smogon Masters IV - Round 7 [4-2]"),
            "Smogon Masters IV - Round 7 [4-2]",
        )

        # 2. 'SS OU Last Chance #3: Round 1 [SUBS CLOSED]' becomes 'SS OU Last Chance #3: Round 1'
        self.assertEqual(
            clean_thread_title("SS OU Last Chance #3: Round 1 [SUBS CLOSED]"),
            "SS OU Last Chance #3: Round 1",
        )

        # Other status tags
        self.assertEqual(
            clean_thread_title("SS OU Last Chance #3: Round 1 [SIGNUPS CLOSED]"),
            "SS OU Last Chance #3: Round 1",
        )
        self.assertEqual(
            clean_thread_title("SS OU Last Chance #3: Round 1 [OPEN]"),
            "SS OU Last Chance #3: Round 1",
        )
        self.assertEqual(
            clean_thread_title("SS OU Last Chance #3: Round 1 [CLOSED]"),
            "SS OU Last Chance #3: Round 1",
        )
        self.assertEqual(
            clean_thread_title("SS OU Last Chance #3: Round 1 [SUBS OPEN]"),
            "SS OU Last Chance #3: Round 1",
        )
        self.assertEqual(
            clean_thread_title("SS OU Last Chance #3: Round 1 [IN PROGRESS]"),
            "SS OU Last Chance #3: Round 1",
        )

        # Multiple trailing status tags stripped
        self.assertEqual(
            clean_thread_title("Tournament [OPEN] [SUBS CLOSED]"),
            "Tournament",
        )

        # Whitespace collapsing
        self.assertEqual(
            clean_thread_title("  SS   OU Last Chance #3:   Round 1   [SUBS CLOSED]   "),
            "SS OU Last Chance #3: Round 1",
        )

        # Edge cases: None or empty
        self.assertEqual(clean_thread_title(None), "")
        self.assertEqual(clean_thread_title(""), "")
        self.assertEqual(clean_thread_title("   "), "")

    def test_get_forum_label_fallbacks_and_hyperlinks(self):
        """Verifies get_forum_label logic: cleaned thread_title, fallback to round_label, fallback to (no forum label)."""
        # 1. Cleaned thread_title used over round_label; post_url used
        rec1 = {
            "thread_title": "SS OU Last Chance #3: Round 1 [SUBS CLOSED]",
            "round_label": "Round 1",
            "post_url": "https://www.smogon.com/forums/posts/101/",
            "replay_url": "https://replay.pokemonshowdown.com/game-1",
        }
        self.assertEqual(
            get_forum_label(rec1),
            ("SS OU Last Chance #3: Round 1", "https://www.smogon.com/forums/posts/101/"),
        )

        # 2. Score bracket title unchanged; fallback to replay_url when post_url is missing
        rec2 = {
            "thread_title": "Smogon Masters IV - Round 7 [4-2]",
            "replay_url": "https://replay.pokemonshowdown.com/game-2",
        }
        self.assertEqual(
            get_forum_label(rec2),
            ("Smogon Masters IV - Round 7 [4-2]", "https://replay.pokemonshowdown.com/game-2"),
        )

        # 3. Missing title falls back to round_label
        rec3 = {
            "round_label": "Round 7",
            "post_url": "https://www.smogon.com/forums/posts/103/",
            "replay_url": "https://replay.pokemonshowdown.com/game-3",
        }
        self.assertEqual(
            get_forum_label(rec3),
            ("Round 7", "https://www.smogon.com/forums/posts/103/"),
        )

        # 4. With neither title nor round_label, cell says '(no forum label)'
        rec4 = {
            "replay_url": "https://replay.pokemonshowdown.com/game-4",
        }
        self.assertEqual(
            get_forum_label(rec4),
            ("(no forum label)", "https://replay.pokemonshowdown.com/game-4"),
        )

        # 5. Title cleaning to empty falls back to round_label
        rec5 = {
            "thread_title": "[SUBS CLOSED]",
            "round_label": "Round 2",
            "replay_url": "https://replay.pokemonshowdown.com/game-5",
        }
        self.assertEqual(
            get_forum_label(rec5),
            ("Round 2", "https://replay.pokemonshowdown.com/game-5"),
        )

    @patch("excel_writer.get_sprite_path")
    def test_tournament_week_cell_in_replay_summary_and_unconfirmed(self, mock_sprite_path):
        """Verifies Tournament/Week cell values and hyperlinks in both Replay Summary and Unconfirmed sheets."""
        mock_sprite_path.return_value = self.dummy_sprite_path

        results = {
            "target_player": "Alice",
            "format": "gen8ou",
            "confirmed": [
                {
                    "replay_id": "gen8ou-match1",
                    "player": "Alice",
                    "opponent": "Bob",
                    "result": "WIN",
                    "date": "2026-06-01",
                    "uploadtime": 3000,
                    "thread_title": "Smogon Masters IV - Round 7 [4-2]",
                    "round_label": "Round 7",
                    "post_url": "https://www.smogon.com/forums/posts/201/",
                    "replay_url": "https://replay.pokemonshowdown.com/gen8ou-match1",
                },
                {
                    "replay_id": "gen8ou-match2",
                    "player": "Alice",
                    "opponent": "Charlie",
                    "result": "LOSS",
                    "date": "2026-06-02",
                    "uploadtime": 2000,
                    "thread_title": "SS OU Last Chance #3: Round 1 [SUBS CLOSED]",
                    "round_label": "Round 1",
                    "post_url": None,  # Falls back to replay_url
                    "replay_url": "https://replay.pokemonshowdown.com/gen8ou-match2",
                },
                {
                    "replay_id": "gen8ou-match3",
                    "player": "Alice",
                    "opponent": "Dave",
                    "result": "WIN",
                    "date": "2026-06-03",
                    "uploadtime": 1000,
                    "thread_title": None,  # Falls back to round_label
                    "round_label": "Round 5",
                    "post_url": "https://www.smogon.com/forums/posts/203/",
                    "replay_url": "https://replay.pokemonshowdown.com/gen8ou-match3",
                },
                {
                    "replay_id": "gen8ou-match4",
                    "player": "Alice",
                    "opponent": "Eve",
                    "result": "WIN",
                    "date": "2026-06-04",
                    "uploadtime": 500,
                    "thread_title": None,  # Neither
                    "round_label": None,
                    "post_url": None,
                    "replay_url": "https://replay.pokemonshowdown.com/gen8ou-match4",
                },
            ],
            "unconfirmed": [
                {
                    "replay_id": "gen8ou-unconf1",
                    "date": "2026-06-05",
                    "thread_title": "SS OU Last Chance #3: Round 1 [SUBS CLOSED]",
                    "round_label": "Round 1",
                    "post_url": "https://www.smogon.com/forums/posts/u1/",
                    "replay_url": "https://replay.pokemonshowdown.com/gen8ou-unconf1",
                    "players": ["PlayerA", "PlayerB"],
                    "why_not_counted": "Neither matches target",
                },
                {
                    "replay_id": "gen8ou-unconf2",
                    "date": "2026-06-06",
                    "thread_title": None,  # Falls back to round_label
                    "round_label": "Round 2",
                    "post_url": None,  # Falls back to replay_url
                    "replay_url": "https://replay.pokemonshowdown.com/gen8ou-unconf2",
                    "players": ["PlayerC", "PlayerD"],
                    "why_not_counted": "Neither matches target",
                },
                {
                    "replay_id": "gen8ou-unconf3",
                    "date": "2026-06-07",
                    "thread_title": None,  # Neither
                    "round_label": None,
                    "post_url": None,
                    "replay_url": "https://replay.pokemonshowdown.com/gen8ou-unconf3",
                    "players": ["PlayerE", "PlayerF"],
                    "why_not_counted": "Neither matches target",
                },
            ],
        }

        out_path = build_workbook(results, out_dir=self.temp_dir)
        wb = openpyxl.load_workbook(out_path)

        # 1. Verify Replay Summary (Sheet 2)
        # Matches are sorted newest first by uploadtime:
        # Row 2: match1 (uploadtime 3000)
        # Row 3: match2 (uploadtime 2000)
        # Row 4: match3 (uploadtime 1000)
        # Row 5: match4 (uploadtime 500)
        ws_summary = wb["Replay Summary"]

        # Match 1: 'Smogon Masters IV - Round 7 [4-2]' stays unchanged; post_url link
        c_m1 = ws_summary.cell(row=2, column=1)
        self.assertEqual(c_m1.value, "Smogon Masters IV - Round 7 [4-2]")
        self.assertIsNotNone(c_m1.hyperlink)
        self.assertEqual(c_m1.hyperlink.target, "https://www.smogon.com/forums/posts/201/")

        # Match 2: 'SS OU Last Chance #3: Round 1 [SUBS CLOSED]' -> 'SS OU Last Chance #3: Round 1'; replay_url fallback
        c_m2 = ws_summary.cell(row=3, column=1)
        self.assertEqual(c_m2.value, "SS OU Last Chance #3: Round 1")
        self.assertIsNotNone(c_m2.hyperlink)
        self.assertEqual(c_m2.hyperlink.target, "https://replay.pokemonshowdown.com/gen8ou-match2")

        # Match 3: missing title falls back to round_label 'Round 5'; post_url link
        c_m3 = ws_summary.cell(row=4, column=1)
        self.assertEqual(c_m3.value, "Round 5")
        self.assertIsNotNone(c_m3.hyperlink)
        self.assertEqual(c_m3.hyperlink.target, "https://www.smogon.com/forums/posts/203/")

        # Match 4: neither title nor round_label -> '(no forum label)'; replay_url fallback
        c_m4 = ws_summary.cell(row=5, column=1)
        self.assertEqual(c_m4.value, "(no forum label)")
        self.assertIsNotNone(c_m4.hyperlink)
        self.assertEqual(c_m4.hyperlink.target, "https://replay.pokemonshowdown.com/gen8ou-match4")

        # 2. Verify Unconfirmed (Sheet 9)
        ws_unconf = wb["Unconfirmed"]

        # Unconf 1: 'SS OU Last Chance #3: Round 1 [SUBS CLOSED]' -> 'SS OU Last Chance #3: Round 1'; post_url link
        c_u1 = ws_unconf.cell(row=2, column=1)
        self.assertEqual(c_u1.value, "SS OU Last Chance #3: Round 1")
        self.assertIsNotNone(c_u1.hyperlink)
        self.assertEqual(c_u1.hyperlink.target, "https://www.smogon.com/forums/posts/u1/")

        # Unconf 2: missing title falls back to round_label 'Round 2'; replay_url fallback
        c_u2 = ws_unconf.cell(row=3, column=1)
        self.assertEqual(c_u2.value, "Round 2")
        self.assertIsNotNone(c_u2.hyperlink)
        self.assertEqual(c_u2.hyperlink.target, "https://replay.pokemonshowdown.com/gen8ou-unconf2")

        # Unconf 3: neither title nor round_label -> '(no forum label)'; replay_url fallback
        c_u3 = ws_unconf.cell(row=4, column=1)
        self.assertEqual(c_u3.value, "(no forum label)")
        self.assertIsNotNone(c_u3.hyperlink)
        self.assertEqual(c_u3.hyperlink.target, "https://replay.pokemonshowdown.com/gen8ou-unconf3")

    @patch("excel_writer.get_sprite_path")
    def test_teams_used_same_set_different_order_counts_as_one_team(self, mock_sprite_path):
        """Verifies same set of species in different order counts as one team, in order of most recent game."""
        mock_sprite_path.return_value = self.dummy_sprite_path

        results = {
            "target_player": "Alice",
            "format": "gen4ou",
            "confirmed": [
                {
                    "player": "Alice",
                    "result": "WIN",
                    "uploadtime": 1000,
                    "date": "2026-05-01",
                    "formatid": "gen4ou",
                    "target_team": [
                        {"species": "Garchomp"},
                        {"species": "Tyranitar"},
                        {"species": "Heatran"},
                    ],
                },
                {
                    "player": "Alice",
                    "result": "WIN",
                    "uploadtime": 2000,
                    "date": "2026-05-10",
                    "formatid": "gen4ou",
                    "target_team": [
                        {"species": "Heatran"},
                        {"species": "Tyranitar"},
                        {"species": "Garchomp"},
                    ],
                },
            ],
        }

        out_path = build_workbook(results, out_dir=self.temp_dir)
        wb = openpyxl.load_workbook(out_path)
        ws = wb["Teams Used"]

        # Only 1 data row (row 2)
        self.assertEqual(ws.cell(row=2, column=7).value, "Heatran / Tyranitar / Garchomp")
        self.assertEqual(ws.cell(row=2, column=8).value, 2)
        self.assertEqual(ws.cell(row=2, column=9).value, 2)
        self.assertEqual(ws.cell(row=2, column=10).value, 0)
        self.assertEqual(ws.cell(row=2, column=11).value, "100.0%")
        self.assertEqual(ws.cell(row=2, column=12).value, "2026-05-10")
        self.assertEqual(ws.cell(row=2, column=13).value, "gen4ou")

        # Short team leaves extra sprite cells blank
        self.assertIsNone(ws.cell(row=2, column=4).value)
        self.assertIsNone(ws.cell(row=2, column=5).value)
        self.assertIsNone(ws.cell(row=2, column=6).value)

        # No row 3
        self.assertIsNone(ws.cell(row=3, column=1).value)
        self.assertIsNone(ws.cell(row=3, column=7).value)

    @patch("excel_writer.get_sprite_path")
    def test_teams_used_stats_math(self, mock_sprite_path):
        """Verifies Games/Wins/Losses/Win % math with a WIN, a LOSS, and an UNKNOWN."""
        mock_sprite_path.return_value = self.dummy_sprite_path

        results = {
            "target_player": "Alice",
            "format": "gen9ou",
            "confirmed": [
                {
                    "player": "Alice",
                    "result": "WIN",
                    "date": "2026-05-01",
                    "formatid": "gen9ou",
                    "target_team": [{"species": "Zapdos"}],
                },
                {
                    "player": "Alice",
                    "result": "LOSS",
                    "date": "2026-05-02",
                    "formatid": "gen9ou",
                    "target_team": [{"species": "Zapdos"}],
                },
                {
                    "player": "Alice",
                    "result": "UNKNOWN",
                    "date": "2026-05-03",
                    "formatid": "gen9ou",
                    "target_team": [{"species": "Zapdos"}],
                },
            ],
        }

        out_path = build_workbook(results, out_dir=self.temp_dir)
        wb = openpyxl.load_workbook(out_path)
        ws = wb["Teams Used"]

        self.assertEqual(ws.cell(row=2, column=8).value, 3)  # Games
        self.assertEqual(ws.cell(row=2, column=9).value, 1)  # Wins
        self.assertEqual(ws.cell(row=2, column=10).value, 1)  # Losses
        self.assertEqual(ws.cell(row=2, column=11).value, "50.0%")  # Win %: 1 / (1 + 1) = 50.0%

    @patch("excel_writer.get_sprite_path")
    def test_teams_used_sort_order(self, mock_sprite_path):
        """Verifies sorting by Games descending, then Last Used oldest first."""
        mock_sprite_path.return_value = self.dummy_sprite_path

        results = {
            "target_player": "Alice",
            "format": "gen9ou",
            "confirmed": [
                # Team Pikachu: 2 games, most recent 2026-05-15 (uploadtime 1500)
                {
                    "player": "Alice",
                    "result": "WIN",
                    "uploadtime": 1100,
                    "date": "2026-05-05",
                    "formatid": "gen9ou",
                    "target_team": [{"species": "Pikachu"}],
                },
                {
                    "player": "Alice",
                    "result": "WIN",
                    "uploadtime": 1500,
                    "date": "2026-05-15",
                    "formatid": "gen9ou",
                    "target_team": [{"species": "Pikachu"}],
                },
                # Team Raichu: 2 games, most recent 2026-05-01 (uploadtime 1000)
                {
                    "player": "Alice",
                    "result": "LOSS",
                    "uploadtime": 900,
                    "date": "2026-04-20",
                    "formatid": "gen9ou",
                    "target_team": [{"species": "Raichu"}],
                },
                {
                    "player": "Alice",
                    "result": "WIN",
                    "uploadtime": 1000,
                    "date": "2026-05-01",
                    "formatid": "gen9ou",
                    "target_team": [{"species": "Raichu"}],
                },
                # Team Mew: 4 games, most recent 2026-05-20 (uploadtime 2000)
                {
                    "player": "Alice",
                    "result": "WIN",
                    "uploadtime": 100,
                    "date": "2026-01-01",
                    "formatid": "gen9ou",
                    "target_team": [{"species": "Mew"}],
                },
                {
                    "player": "Alice",
                    "result": "WIN",
                    "uploadtime": 200,
                    "date": "2026-01-02",
                    "formatid": "gen9ou",
                    "target_team": [{"species": "Mew"}],
                },
                {
                    "player": "Alice",
                    "result": "WIN",
                    "uploadtime": 300,
                    "date": "2026-01-03",
                    "formatid": "gen9ou",
                    "target_team": [{"species": "Mew"}],
                },
                {
                    "player": "Alice",
                    "result": "WIN",
                    "uploadtime": 2000,
                    "date": "2026-05-20",
                    "formatid": "gen9ou",
                    "target_team": [{"species": "Mew"}],
                },
            ],
        }

        out_path = build_workbook(results, out_dir=self.temp_dir)
        wb = openpyxl.load_workbook(out_path)
        ws = wb["Teams Used"]

        # Row 2 must be Mew (4 games)
        self.assertEqual(ws.cell(row=2, column=7).value, "Mew")
        self.assertEqual(ws.cell(row=2, column=8).value, 4)
        self.assertEqual(ws.cell(row=2, column=12).value, "2026-05-20")

        # Row 3 must be Raichu (2 games, Last Used 2026-05-01, older than Pikachu's 2026-05-15)
        self.assertEqual(ws.cell(row=3, column=7).value, "Raichu")
        self.assertEqual(ws.cell(row=3, column=8).value, 2)
        self.assertEqual(ws.cell(row=3, column=12).value, "2026-05-01")

        # Row 4 must be Pikachu (2 games, Last Used 2026-05-15)
        self.assertEqual(ws.cell(row=4, column=7).value, "Pikachu")
        self.assertEqual(ws.cell(row=4, column=8).value, 2)
        self.assertEqual(ws.cell(row=4, column=12).value, "2026-05-15")

    @patch("excel_writer.get_sprite_path")
    def test_teams_used_formats_column_with_two_formatids(self, mock_sprite_path):
        """Verifies Formats column lists distinct per-game formatid values, comma-separated."""
        mock_sprite_path.return_value = self.dummy_sprite_path

        results = {
            "target_player": "Alice",
            "format": "gen9ou",
            "confirmed": [
                {
                    "player": "Alice",
                    "result": "WIN",
                    "uploadtime": 1000,
                    "date": "2026-05-01",
                    "formatid": "gen7ou",
                    "target_team": [{"species": "Snorlax"}],
                },
                {
                    "player": "Alice",
                    "result": "LOSS",
                    "uploadtime": 2000,
                    "date": "2026-05-02",
                    "formatid": "gen8ou",
                    "target_team": [{"species": "Snorlax"}],
                },
            ],
        }

        out_path = build_workbook(results, out_dir=self.temp_dir)
        wb = openpyxl.load_workbook(out_path)
        ws = wb["Teams Used"]

        self.assertEqual(ws.cell(row=2, column=13).value, "gen7ou, gen8ou")

    def test_teams_used_empty_confirmed_list_produces_only_header(self):
        """Verifies empty confirmed list produces only the header on Teams Used sheet."""
        results = {
            "target_player": "Alice",
            "format": "gen9ou",
            "confirmed": [],
        }

        out_path = build_workbook(results, out_dir=self.temp_dir)
        wb = openpyxl.load_workbook(out_path)
        ws = wb["Teams Used"]

        # Check header values
        self.assertEqual(ws.cell(row=1, column=1).value, "Team")
        self.assertEqual(ws.cell(row=1, column=7).value, "Pokemon")
        self.assertEqual(ws.cell(row=1, column=8).value, "Games")
        self.assertEqual(ws.cell(row=1, column=9).value, "Wins")
        self.assertEqual(ws.cell(row=1, column=10).value, "Losses")
        self.assertEqual(ws.cell(row=1, column=11).value, "Win %")
        self.assertEqual(ws.cell(row=1, column=12).value, "Last Used")
        self.assertEqual(ws.cell(row=1, column=13).value, "Formats")

        # Check dark header styling for header columns
        header_cols = [1, 7, 8, 9, 10, 11, 12, 13]
        for c in header_cols:
            cell = ws.cell(row=1, column=c)
            self.assertTrue(
                cell.fill.start_color.rgb.endswith("1F2937"),
                f"Expected header cell fill 1F2937 for col {c}, got {cell.fill.start_color.rgb}",
            )
            self.assertTrue(cell.font.bold, f"Header text must be bold for col {c}")
            self.assertTrue(
                cell.font.color.rgb.endswith("FFFFFF"),
                f"Expected white font color FFFFFF for col {c}, got {cell.font.color.rgb}",
            )

        # No data rows (only header row exists)
        self.assertEqual(ws.max_row, 1)
        self.assertIsNone(ws.cell(row=2, column=1).value)
        self.assertIsNone(ws.cell(row=2, column=7).value)

    @patch("excel_writer.get_sprite_path")
    def test_teams_used_missing_sprite_does_not_crash(self, mock_sprite_path):
        """Verifies that missing sprite in Teams Used does not crash."""
        mock_sprite_path.return_value = None

        results = {
            "target_player": "Alice",
            "format": "gen9ou",
            "confirmed": [
                {
                    "player": "Alice",
                    "result": "WIN",
                    "date": "2026-05-01",
                    "formatid": "gen9ou",
                    "target_team": [{"species": "MissingNo"}],
                }
            ],
        }

        out_path = build_workbook(results, out_dir=self.temp_dir)
        self.assertTrue(os.path.exists(out_path))
        wb = openpyxl.load_workbook(out_path)
        ws = wb["Teams Used"]
        self.assertEqual(ws.cell(row=2, column=7).value, "MissingNo")
        self.assertIsNone(ws.cell(row=2, column=1).value)

    @patch("excel_writer.get_sprite_path")
    def test_teams_used_row_fill_colors(self, mock_sprite_path):
        """Verifies Teams Used rows have green fill for win record, red for loss record, grey for even."""
        mock_sprite_path.return_value = self.dummy_sprite_path

        results = {
            "target_player": "Alice",
            "format": "gen9ou",
            "confirmed": [
                # Team Green: 2 wins, 0 losses -> WIN_FILL
                {
                    "player": "Alice",
                    "result": "WIN",
                    "uploadtime": 3000,
                    "date": "2026-05-01",
                    "formatid": "gen9ou",
                    "target_team": [{"species": "Venusaur"}],
                },
                {
                    "player": "Alice",
                    "result": "WIN",
                    "uploadtime": 3100,
                    "date": "2026-05-02",
                    "formatid": "gen9ou",
                    "target_team": [{"species": "Venusaur"}],
                },
                # Team Red: 0 wins, 2 losses -> LOSS_FILL
                {
                    "player": "Alice",
                    "result": "LOSS",
                    "uploadtime": 2000,
                    "date": "2026-04-01",
                    "formatid": "gen9ou",
                    "target_team": [{"species": "Charizard"}],
                },
                {
                    "player": "Alice",
                    "result": "LOSS",
                    "uploadtime": 2100,
                    "date": "2026-04-02",
                    "formatid": "gen9ou",
                    "target_team": [{"species": "Charizard"}],
                },
                # Team Grey: 1 win, 1 loss -> GREY_FILL
                {
                    "player": "Alice",
                    "result": "WIN",
                    "uploadtime": 1000,
                    "date": "2026-03-01",
                    "formatid": "gen9ou",
                    "target_team": [{"species": "Blastoise"}],
                },
                {
                    "player": "Alice",
                    "result": "LOSS",
                    "uploadtime": 1100,
                    "date": "2026-03-02",
                    "formatid": "gen9ou",
                    "target_team": [{"species": "Blastoise"}],
                },
            ],
        }

        out_path = build_workbook(results, out_dir=self.temp_dir)
        wb = openpyxl.load_workbook(out_path)
        ws = wb["Teams Used"]

        # All 3 teams have 2 games, sorted by Last Used oldest first:
        # Row 2: Blastoise (Last Used 2026-03-02) -> 1 win, 1 loss -> GREY_FILL
        # Row 3: Charizard (Last Used 2026-04-02) -> 0 wins, 2 losses -> LOSS_FILL
        # Row 4: Venusaur (Last Used 2026-05-02) -> 2 wins, 0 losses -> WIN_FILL
        self.assertEqual(ws.cell(row=2, column=7).value, "Blastoise")
        for c in range(1, 14):
            self.assertTrue(ws.cell(row=2, column=c).fill.start_color.rgb.endswith("E2E3E5"))

        self.assertEqual(ws.cell(row=3, column=7).value, "Charizard")
        for c in range(1, 14):
            self.assertTrue(ws.cell(row=3, column=c).fill.start_color.rgb.endswith("F8D7DA"))

        self.assertEqual(ws.cell(row=4, column=7).value, "Venusaur")
        for c in range(1, 14):
            self.assertTrue(ws.cell(row=4, column=c).fill.start_color.rgb.endswith("D1E7DD"))

    @patch("excel_writer.get_sprite_path")
    def test_teams_details_structure_and_values(self, mock_sprite_path):
        """Verifies Teams Details layout: header, sprites, rows Pokemon/Ability/Item/Tera/Move 1-4, blank row between blocks."""
        mock_sprite_path.return_value = self.dummy_sprite_path

        results = {
            "target_player": "Alice",
            "format": "gen9ou",
            "confirmed": [
                {
                    "player": "Alice",
                    "opponent": "Bob",
                    "result": "WIN",
                    "date": "2026-05-15",
                    "uploadtime": 2000,
                    "formatid": "gen9ou",
                    "thread_title": "Smogon Masters IV - Round 7 [4-2]",
                    "post_url": "https://www.smogon.com/forums/posts/201/",
                    "target_team": [
                        {
                            "species": "Great Tusk",
                            "ability": "Protosynthesis",
                            "item": "Booster Energy",
                            "tera_type": "Ice",
                            "moves": ["Close Combat", "Earthquake", "Ice Spinner", "Rapid Spin"],
                        },
                        {
                            "species": "Kingambit",
                            "ability": "Supreme Overlord",
                            "item": "Leftovers",
                            "tera_type": "Flying",
                            "moves": ["Kowtow Cleave", "Sucker Punch", "Iron Head", "Swords Dance"],
                        },
                    ],
                    "opponent_team": [
                        {
                            "species": "Dondozo",
                            "ability": "Unaware",
                            "item": "Heavy-Duty Boots",
                            "tera_type": "Grass",
                            "moves": ["Waterfall", "Rest", "Sleep Talk", "Body Press"],
                        }
                    ],
                },
                {
                    "player": "Alice",
                    "opponent": "Charlie",
                    "result": "LOSS",
                    "date": "2026-05-01",
                    "uploadtime": 1000,
                    "formatid": "gen9ou",
                    "round_label": "Round 1",
                    "post_url": "https://www.smogon.com/forums/posts/101/",
                    "target_team": [{"species": "Pikachu"}],
                    "opponent_team": [{"species": "Raichu"}],
                },
            ],
        }

        out_path = build_workbook(results, out_dir=self.temp_dir)
        wb = openpyxl.load_workbook(out_path)
        ws = wb["Teams Details"]

        # Block 1: Newest match (uploadtime 2000, date 2026-05-15)
        # Row 1: Header row
        # Col A: Tournament/Week hyperlinked
        c_a1 = ws.cell(row=1, column=1)
        self.assertEqual(c_a1.value, "Smogon Masters IV - Round 7 [4-2]")
        self.assertIsNotNone(c_a1.hyperlink)
        self.assertEqual(c_a1.hyperlink.target, "https://www.smogon.com/forums/posts/201/")

        # Cols B..F merged: "Alice vs Bob  2026-05-15  gen9ou"
        self.assertEqual(ws.cell(row=1, column=2).value, "Alice vs Bob  2026-05-15  gen9ou")
        self.assertTrue(ws.cell(row=1, column=2).fill.start_color.rgb.endswith("1F2937"))
        self.assertTrue(ws.cell(row=1, column=2).font.bold)

        # Col G: Tag cell "WIN" with green fill
        c_tag1 = ws.cell(row=1, column=7)
        self.assertEqual(c_tag1.value, "WIN")
        self.assertTrue(c_tag1.fill.start_color.rgb.endswith("D1E7DD"))

        # Row 2: Sprite row (Col A is None)
        self.assertIsNone(ws.cell(row=2, column=1).value)

        # Rows 3..10: Pokemon, Ability, Item, Tera, Move 1..4
        expected_labels = [
            "Pokemon",
            "Ability",
            "Item",
            "Tera",
            "Move 1",
            "Move 2",
            "Move 3",
            "Move 4",
        ]
        for idx, lbl in enumerate(expected_labels, start=3):
            self.assertEqual(ws.cell(row=idx, column=1).value, lbl)

        # Great Tusk slot (Col B)
        self.assertEqual(ws.cell(row=3, column=2).value, "Great Tusk")
        self.assertEqual(ws.cell(row=4, column=2).value, "Protosynthesis")
        self.assertEqual(ws.cell(row=5, column=2).value, "Booster Energy")
        self.assertEqual(ws.cell(row=6, column=2).value, "Ice")
        self.assertEqual(ws.cell(row=7, column=2).value, "Close Combat")
        self.assertEqual(ws.cell(row=8, column=2).value, "Earthquake")
        self.assertEqual(ws.cell(row=9, column=2).value, "Ice Spinner")
        self.assertEqual(ws.cell(row=10, column=2).value, "Rapid Spin")

        # Kingambit slot (Col C)
        self.assertEqual(ws.cell(row=3, column=3).value, "Kingambit")
        self.assertEqual(ws.cell(row=4, column=3).value, "Supreme Overlord")
        self.assertEqual(ws.cell(row=5, column=3).value, "Leftovers")
        self.assertEqual(ws.cell(row=6, column=3).value, "Flying")
        self.assertEqual(ws.cell(row=7, column=3).value, "Kowtow Cleave")
        self.assertEqual(ws.cell(row=8, column=3).value, "Sucker Punch")
        self.assertEqual(ws.cell(row=9, column=3).value, "Iron Head")
        self.assertEqual(ws.cell(row=10, column=3).value, "Swords Dance")

        # Empty slots in block 1 (Cols D..G)
        for col_idx in range(4, 8):
            for r_idx in range(3, 11):
                self.assertIsNone(ws.cell(row=r_idx, column=col_idx).value)

        # Row 11: Blank row between blocks
        for c in range(1, 8):
            self.assertIsNone(ws.cell(row=11, column=c).value)

        # Block 2: Older match starts at Row 12
        c_a12 = ws.cell(row=12, column=1)
        self.assertEqual(c_a12.value, "Round 1")
        self.assertIsNotNone(c_a12.hyperlink)
        self.assertEqual(c_a12.hyperlink.target, "https://www.smogon.com/forums/posts/101/")

        self.assertEqual(ws.cell(row=12, column=2).value, "Alice vs Charlie  2026-05-01  gen9ou")
        c_tag2 = ws.cell(row=12, column=7)
        self.assertEqual(c_tag2.value, "LOSS")
        self.assertTrue(c_tag2.fill.start_color.rgb.endswith("F8D7DA"))

        # Row 14: Pokemon row for block 2
        self.assertEqual(ws.cell(row=14, column=1).value, "Pokemon")
        self.assertEqual(ws.cell(row=14, column=2).value, "Pikachu")

    @patch("excel_writer.get_sprite_path")
    def test_teams_details_flipped_tag_on_opponent_sheet(self, mock_sprite_path):
        """Verifies Opponent Teams Details flips header and result tag (WIN -> LOSS, LOSS -> WIN, UNKNOWN -> UNKNOWN)."""
        mock_sprite_path.return_value = self.dummy_sprite_path

        results = {
            "target_player": "Alice",
            "format": "gen9ou",
            "confirmed": [
                {
                    "player": "Alice",
                    "opponent": "Bob",
                    "result": "WIN",
                    "date": "2026-05-15",
                    "uploadtime": 3000,
                    "formatid": "gen9ou",
                    "target_team": [{"species": "Pikachu"}],
                    "opponent_team": [{"species": "Raichu"}],
                },
                {
                    "player": "Alice",
                    "opponent": "Charlie",
                    "result": "LOSS",
                    "date": "2026-05-10",
                    "uploadtime": 2000,
                    "formatid": "gen9ou",
                    "target_team": [{"species": "Pikachu"}],
                    "opponent_team": [{"species": "Meowth"}],
                },
                {
                    "player": "Alice",
                    "opponent": "Dave",
                    "result": "UNKNOWN",
                    "date": "2026-05-05",
                    "uploadtime": 1000,
                    "formatid": "gen9ou",
                    "target_team": [{"species": "Pikachu"}],
                    "opponent_team": [{"species": "Psyduck"}],
                },
            ],
        }

        out_path = build_workbook(results, out_dir=self.temp_dir)
        wb = openpyxl.load_workbook(out_path)

        ws_target = wb["Teams Details"]
        ws_opp = wb["Opponent Teams Details"]

        # 1. Target sheet checks
        # Game 1: WIN
        self.assertEqual(ws_target.cell(row=1, column=2).value, "Alice vs Bob  2026-05-15  gen9ou")
        self.assertEqual(ws_target.cell(row=1, column=7).value, "WIN")
        self.assertTrue(ws_target.cell(row=1, column=7).fill.start_color.rgb.endswith("D1E7DD"))
        self.assertEqual(ws_target.cell(row=3, column=2).value, "Pikachu")

        # Game 2: LOSS (row 12)
        self.assertEqual(ws_target.cell(row=12, column=2).value, "Alice vs Charlie  2026-05-10  gen9ou")
        self.assertEqual(ws_target.cell(row=12, column=7).value, "LOSS")
        self.assertTrue(ws_target.cell(row=12, column=7).fill.start_color.rgb.endswith("F8D7DA"))

        # Game 3: UNKNOWN (row 23)
        self.assertEqual(ws_target.cell(row=23, column=2).value, "Alice vs Dave  2026-05-05  gen9ou")
        self.assertEqual(ws_target.cell(row=23, column=7).value, "UNKNOWN")
        self.assertTrue(ws_target.cell(row=23, column=7).fill.start_color.rgb.endswith("E2E3E5"))

        # 2. Opponent sheet checks (flipped header, flipped tag, opponent species)
        # Game 1: WIN flips to LOSS (red)
        self.assertEqual(ws_opp.cell(row=1, column=2).value, "Bob vs Alice  2026-05-15  gen9ou")
        self.assertEqual(ws_opp.cell(row=1, column=7).value, "LOSS")
        self.assertTrue(ws_opp.cell(row=1, column=7).fill.start_color.rgb.endswith("F8D7DA"))
        self.assertEqual(ws_opp.cell(row=3, column=2).value, "Raichu")

        # Game 2: LOSS flips to WIN (green)
        self.assertEqual(ws_opp.cell(row=12, column=2).value, "Charlie vs Alice  2026-05-10  gen9ou")
        self.assertEqual(ws_opp.cell(row=12, column=7).value, "WIN")
        self.assertTrue(ws_opp.cell(row=12, column=7).fill.start_color.rgb.endswith("D1E7DD"))
        self.assertEqual(ws_opp.cell(row=14, column=2).value, "Meowth")

        # Game 3: UNKNOWN stays UNKNOWN (grey)
        self.assertEqual(ws_opp.cell(row=23, column=2).value, "Dave vs Alice  2026-05-05  gen9ou")
        self.assertEqual(ws_opp.cell(row=23, column=7).value, "UNKNOWN")
        self.assertTrue(ws_opp.cell(row=23, column=7).fill.start_color.rgb.endswith("E2E3E5"))
        self.assertEqual(ws_opp.cell(row=25, column=2).value, "Psyduck")

    @patch("excel_writer.get_sprite_path")
    def test_teams_details_blank_missing_data(self, mock_sprite_path):
        """Verifies missing fields (ability, item, tera, moves) and short teams leave cells blank (None)."""
        mock_sprite_path.return_value = self.dummy_sprite_path

        results = {
            "target_player": "Alice",
            "format": "gen9ou",
            "confirmed": [
                {
                    "player": "Alice",
                    "opponent": "Bob",
                    "result": "WIN",
                    "date": "2026-05-01",
                    "uploadtime": 1000,
                    "formatid": "gen9ou",
                    "target_team": [
                        {
                            "species": "Ditto",
                            # Missing ability, item, tera, and only 1 move
                            "moves": ["Transform"],
                        }
                    ],
                }
            ],
        }

        out_path = build_workbook(results, out_dir=self.temp_dir)
        wb = openpyxl.load_workbook(out_path)
        ws = wb["Teams Details"]

        # Slot 1: Ditto
        self.assertEqual(ws.cell(row=3, column=2).value, "Ditto")
        self.assertIsNone(ws.cell(row=4, column=2).value)  # Ability is None
        self.assertIsNone(ws.cell(row=5, column=2).value)  # Item is None
        self.assertIsNone(ws.cell(row=6, column=2).value)  # Tera is None
        self.assertEqual(ws.cell(row=7, column=2).value, "Transform")  # Move 1
        self.assertIsNone(ws.cell(row=8, column=2).value)  # Move 2 is None
        self.assertIsNone(ws.cell(row=9, column=2).value)  # Move 3 is None
        self.assertIsNone(ws.cell(row=10, column=2).value)  # Move 4 is None

        # Slots 2..6: completely blank (None)
        for c in range(3, 8):
            for r in range(3, 11):
                self.assertIsNone(ws.cell(row=r, column=c).value)

    @patch("excel_writer.get_sprite_path")
    def test_teams_details_missing_sprite_does_not_crash(self, mock_sprite_path):
        """Verifies that unresolvable sprite in Teams Details does not crash workbook creation."""
        mock_sprite_path.return_value = None

        results = {
            "target_player": "Alice",
            "format": "gen9ou",
            "confirmed": [
                {
                    "player": "Alice",
                    "opponent": "Bob",
                    "result": "WIN",
                    "date": "2026-05-01",
                    "uploadtime": 1000,
                    "formatid": "gen9ou",
                    "target_team": [{"species": "MissingNo"}],
                    "opponent_team": [{"species": "Ghost"}],
                }
            ],
        }

        out_path = build_workbook(results, out_dir=self.temp_dir)
        self.assertTrue(os.path.exists(out_path))
        wb = openpyxl.load_workbook(out_path)

        ws_target = wb["Teams Details"]
        self.assertEqual(ws_target.cell(row=3, column=2).value, "MissingNo")
        self.assertIsNone(ws_target.cell(row=2, column=2).value)

        ws_opp = wb["Opponent Teams Details"]
        self.assertEqual(ws_opp.cell(row=3, column=2).value, "Ghost")
        self.assertIsNone(ws_opp.cell(row=2, column=2).value)


if __name__ == "__main__":
    unittest.main()
