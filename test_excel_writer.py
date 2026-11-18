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
    HEADER_HEIGHT,
    LOSS_FILL,
    SHEET_BUILDERS,
    SPRITE_COL_WIDTH,
    SPRITE_PX,
    SPRITE_ROW_HEIGHT,
    WIN_FILL,
    build_teams_details,
    build_teams_used,
    build_workbook,
    clean_thread_title,
    format_date_display,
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
            "Player Usage Stats",
            "Opponent Usage Stats",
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
        self.assertEqual(ws2.cell(row=1, column=1).value, "Date")
        self.assertEqual(ws2.cell(row=1, column=2).value, "Tournament")
        self.assertEqual(ws2.cell(row=1, column=3).value, "Scouted Team")
        self.assertEqual(ws2.cell(row=1, column=9).value, "Player")
        self.assertEqual(ws2.cell(row=1, column=10).value, "vs")
        self.assertEqual(ws2.cell(row=1, column=11).value, "Opponent")
        self.assertEqual(ws2.cell(row=1, column=12).value, "Opponent Team")
        self.assertEqual(ws2.cell(row=1, column=18).value, "Turns")
        self.assertEqual(ws2.cell(row=1, column=19).value, "Why it counts")
        self.assertEqual(ws2.cell(row=1, column=20).value, "Source")
        for c in [1, 2, 3, 9, 10, 11, 12, 18, 19, 20]:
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
        self.assertEqual(ws2.cell(row=2, column=1).value, "May 15, 2026")
        self.assertEqual(ws2.cell(row=2, column=9).value, "WonderWoman")

        # Row 3 should be middle match: uploadtime 1500 (2026-05-10)
        self.assertEqual(ws2.cell(row=3, column=1).value, "May 10, 2026")
        self.assertEqual(ws2.cell(row=3, column=9).value, "Alice")

        # Row 4 should be oldest match: uploadtime 1000 (2026-05-01)
        self.assertEqual(ws2.cell(row=4, column=1).value, "May 01, 2026")
        self.assertEqual(ws2.cell(row=4, column=9).value, "Alice")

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
        """Row tint: light red LOSS, grey TIE, light green WIN; the winner's player cell is a stronger shade."""
        mock_sprite_path.return_value = self.dummy_sprite_path
        out_path = build_workbook(self.sample_results, out_dir=self.temp_dir)
        wb = openpyxl.load_workbook(out_path)

        ws2 = wb["Replay Summary"]

        def fill(r, c):
            return ws2.cell(row=r, column=c).fill.start_color.rgb

        # (row, tint, strong tint, winner column or None); cols 1..20 = Date..Source
        cases = [
            (2, "F8D7DA", "EFA1AB", 11),  # LOSS: the opponent won
            (3, "E2E3E5", None, None),  # TIE: nobody won
            (4, "D1E7DD", "8FD3AE", 9),  # WIN: the player won
        ]
        for r, tint, strong, winner_col in cases:
            for c in range(1, 21):
                if c == 10:  # the blue "vs" cell
                    self.assertTrue(fill(r, c).endswith("2563EB"))
                elif c == winner_col:
                    self.assertTrue(fill(r, c).endswith(strong), f"row {r} col {c}: {fill(r, c)}")
                    self.assertTrue(ws2.cell(row=r, column=c).font.bold)
                else:
                    self.assertTrue(fill(r, c).endswith(tint), f"row {r} col {c}: {fill(r, c)}")

    @patch("excel_writer.get_sprite_path")
    def test_hyperlinks(self, mock_sprite_path):
        """Verifies hyperlinks for forum posts, replay fallbacks, and Ladder."""
        mock_sprite_path.return_value = self.dummy_sprite_path
        out_path = build_workbook(self.sample_results, out_dir=self.temp_dir)
        wb = openpyxl.load_workbook(out_path)

        ws2 = wb["Replay Summary"]

        # Row 2: has no forum label -> shows "Ladder" hyperlinked to replay URL
        c2 = ws2.cell(row=2, column=2)
        self.assertEqual(c2.value, "Ladder")
        self.assertIsNotNone(c2.hyperlink)
        self.assertEqual(
            c2.hyperlink.target,
            "https://replay.pokemonshowdown.com/gen4ou-newer",
        )

        # Row 4: has round_label "Round 1" and post_url -> hyperlinked to forum post
        c4 = ws2.cell(row=4, column=2)
        self.assertEqual(c4.value, "Round 1")
        self.assertIsNotNone(c4.hyperlink)
        self.assertEqual(
            c4.hyperlink.target,
            "https://www.smogon.com/forums/posts/1001/",
        )

        # Date cells link to the replay (text is "Mon DD, YYYY")
        d2 = ws2.cell(row=2, column=1)
        self.assertEqual(d2.value, "May 15, 2026")
        self.assertEqual(d2.hyperlink.target, "https://replay.pokemonshowdown.com/gen4ou-newer")
        self.assertEqual(ws2.cell(row=4, column=1).hyperlink.target, "https://replay.pokemonshowdown.com/gen4ou-older")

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
        # Scouted team has 4 Pokémon (cols 3-6). Cols 7 and 8 must be blank (None).
        # Opponent team has 2 Pokémon (cols 12, 13). Cols 14-17 must be blank (None).
        for c in (7, 8, 14, 15, 16, 17):
            self.assertIsNone(ws2.cell(row=4, column=c).value)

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
                "Player Usage Stats",
                "Opponent Usage Stats",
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
        """Verifies the Unconfirmed Format column uses each game's own formatid (Replay Summary has none)."""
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

        # 1. Replay Summary no longer has a Format column (the sheet shows the sprites and players instead)
        ws_summary = wb["Replay Summary"]
        self.assertNotIn("Format", [ws_summary.cell(row=1, column=c).value for c in range(1, 21)])

        # 2. Unconfirmed sheet: in order (gen7ou, then gen8ou)
        ws_unconf = wb["Unconfirmed"]
        self.assertEqual(ws_unconf.cell(row=2, column=3).value, "gen7ou")
        self.assertEqual(ws_unconf.cell(row=3, column=3).value, "gen8ou")

        # File name still uses results["format"]
        base = os.path.basename(out_path)
        self.assertTrue(base.startswith("Alice_gen9ou_"))

    def test_format_date_display(self):
        self.assertEqual(format_date_display("2026-11-08"), "Nov 08, 2026")
        self.assertEqual(format_date_display("2026-11-08T10:00:00"), "Nov 08, 2026")
        self.assertEqual(format_date_display(""), "")
        self.assertEqual(format_date_display(None), "")
        self.assertEqual(format_date_display("sometime"), "sometime")

    @patch("excel_writer.get_sprite_path")
    def test_replay_summary_layout_details(self, mock_sprite_path):
        """Hidden Why/Source columns, SPRITE_PX sprites, replay_id date-link fallback."""
        mock_sprite_path.return_value = self.dummy_sprite_path
        results = {
            "confirmed": [{
                "replay_id": "gen9ou-1", "player": "Alice", "opponent": "Bob", "result": "WIN",
                "date": "2026-11-08", "uploadtime": 1, "target_team": [{"species": "A"}],
                "opponent_team": [{"species": "B"}], "why_it_counts": "x", "source": "forum",
            }],
        }
        wb = openpyxl.load_workbook(build_workbook(results, out_dir=self.temp_dir))
        ws = wb["Replay Summary"]
        self.assertTrue(ws.column_dimensions["S"].hidden)
        self.assertTrue(ws.column_dimensions["T"].hidden)
        self.assertEqual(ws.cell(row=2, column=19).value, "x")
        self.assertEqual(ws.cell(row=2, column=1).value, "Nov 08, 2026")
        self.assertEqual(ws.cell(row=2, column=1).hyperlink.target, "https://replay.pokemonshowdown.com/gen9ou-1")
        self.assertEqual(ws.cell(row=2, column=2).value, "Ladder")
        self.assertEqual(len(ws._images), 2)
        for img in ws._images:  # anchor extent in EMU (9525 per px)
            self.assertEqual((img.anchor.ext.width, img.anchor.ext.height), (SPRITE_PX * 9525, SPRITE_PX * 9525))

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
        """Verifies get_forum_label logic: cleaned thread_title, fallback to round_label, fallback to Ladder."""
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

        # 4. With neither title nor round_label, cell says 'Ladder'
        rec4 = {
            "replay_url": "https://replay.pokemonshowdown.com/game-4",
        }
        self.assertEqual(
            get_forum_label(rec4),
            ("Ladder", "https://replay.pokemonshowdown.com/game-4"),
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
        c_m1 = ws_summary.cell(row=2, column=2)
        self.assertEqual(c_m1.value, "Smogon Masters IV - Round 7 [4-2]")
        self.assertIsNotNone(c_m1.hyperlink)
        self.assertEqual(c_m1.hyperlink.target, "https://www.smogon.com/forums/posts/201/")

        # Match 2: 'SS OU Last Chance #3: Round 1 [SUBS CLOSED]' -> 'SS OU Last Chance #3: Round 1'; replay_url fallback
        c_m2 = ws_summary.cell(row=3, column=2)
        self.assertEqual(c_m2.value, "SS OU Last Chance #3: Round 1")
        self.assertIsNotNone(c_m2.hyperlink)
        self.assertEqual(c_m2.hyperlink.target, "https://replay.pokemonshowdown.com/gen8ou-match2")

        # Match 3: missing title falls back to round_label 'Round 5'; post_url link
        c_m3 = ws_summary.cell(row=4, column=2)
        self.assertEqual(c_m3.value, "Round 5")
        self.assertIsNotNone(c_m3.hyperlink)
        self.assertEqual(c_m3.hyperlink.target, "https://www.smogon.com/forums/posts/203/")

        # Match 4: neither title nor round_label -> 'Ladder'; replay_url fallback
        c_m4 = ws_summary.cell(row=5, column=2)
        self.assertEqual(c_m4.value, "Ladder")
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

        # Unconf 3: neither title nor round_label -> 'Ladder'; replay_url fallback
        c_u3 = ws_unconf.cell(row=4, column=1)
        self.assertEqual(c_u3.value, "Ladder")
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

        # B Date (linked), C Player (winner: strong green), D vs (blue), E Opponent, F Turns
        self.assertEqual(ws.cell(row=1, column=2).value, "May 15, 2026")
        self.assertEqual(ws.cell(row=1, column=3).value, "Alice")
        self.assertTrue(ws.cell(row=1, column=3).fill.start_color.rgb.endswith("8FD3AE"))
        self.assertEqual(ws.cell(row=1, column=4).value, "vs")
        self.assertTrue(ws.cell(row=1, column=4).fill.start_color.rgb.endswith("2563EB"))
        self.assertEqual(ws.cell(row=1, column=5).value, "Bob")
        self.assertTrue(ws.cell(row=1, column=5).fill.start_color.rgb.endswith("D1E7DD"))
        # Whole block is tinted with the result colour
        self.assertTrue(ws.cell(row=5, column=4).fill.start_color.rgb.endswith("D1E7DD"))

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

        self.assertEqual(ws.cell(row=12, column=2).value, "May 01, 2026")
        self.assertEqual(ws.cell(row=12, column=3).value, "Alice")
        self.assertEqual(ws.cell(row=12, column=5).value, "Charlie")
        self.assertTrue(ws.cell(row=12, column=5).fill.start_color.rgb.endswith("EFA1AB"))  # opponent won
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
        self.assertEqual((ws_target.cell(row=1, column=2).value, ws_target.cell(row=1, column=3).value,
                          ws_target.cell(row=1, column=5).value), ('May 15, 2026', 'Alice', 'Bob'))
        self.assertEqual(ws_target.cell(row=1, column=7).value, "WIN")
        self.assertTrue(ws_target.cell(row=1, column=7).fill.start_color.rgb.endswith("D1E7DD"))
        self.assertEqual(ws_target.cell(row=3, column=2).value, "Pikachu")

        # Game 2: LOSS (row 12)
        self.assertEqual((ws_target.cell(row=12, column=2).value, ws_target.cell(row=12, column=3).value,
                          ws_target.cell(row=12, column=5).value), ('May 10, 2026', 'Alice', 'Charlie'))
        self.assertEqual(ws_target.cell(row=12, column=7).value, "LOSS")
        self.assertTrue(ws_target.cell(row=12, column=7).fill.start_color.rgb.endswith("F8D7DA"))

        # Game 3: UNKNOWN (row 23)
        self.assertEqual((ws_target.cell(row=23, column=2).value, ws_target.cell(row=23, column=3).value,
                          ws_target.cell(row=23, column=5).value), ('May 05, 2026', 'Alice', 'Dave'))
        self.assertEqual(ws_target.cell(row=23, column=7).value, "UNKNOWN")
        self.assertTrue(ws_target.cell(row=23, column=7).fill.start_color.rgb.endswith("E2E3E5"))

        # 2. Opponent sheet checks (flipped header, flipped tag, opponent species)
        # Game 1: WIN flips to LOSS (red)
        self.assertEqual((ws_opp.cell(row=1, column=2).value, ws_opp.cell(row=1, column=3).value,
                          ws_opp.cell(row=1, column=5).value), ('May 15, 2026', 'Bob', 'Alice'))
        self.assertEqual(ws_opp.cell(row=1, column=7).value, "LOSS")
        self.assertTrue(ws_opp.cell(row=1, column=7).fill.start_color.rgb.endswith("F8D7DA"))
        self.assertEqual(ws_opp.cell(row=3, column=2).value, "Raichu")

        # Game 2: LOSS flips to WIN (green)
        self.assertEqual((ws_opp.cell(row=12, column=2).value, ws_opp.cell(row=12, column=3).value,
                          ws_opp.cell(row=12, column=5).value), ('May 10, 2026', 'Charlie', 'Alice'))
        self.assertEqual(ws_opp.cell(row=12, column=7).value, "WIN")
        self.assertTrue(ws_opp.cell(row=12, column=7).fill.start_color.rgb.endswith("D1E7DD"))
        self.assertEqual(ws_opp.cell(row=14, column=2).value, "Meowth")

        # Game 3: UNKNOWN stays UNKNOWN (grey)
        self.assertEqual((ws_opp.cell(row=23, column=2).value, ws_opp.cell(row=23, column=3).value,
                          ws_opp.cell(row=23, column=5).value), ('May 05, 2026', 'Dave', 'Alice'))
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

    # =========================================================================
    # Task D2: Usage Stats Tests
    # =========================================================================

    @patch("excel_writer.get_sprite_path")
    def test_usage_stats_headers_and_sheet_titles(self, mock_sprite_path):
        """Verifies sheet titles, 3-table headers, dark fill, and spacer columns for usage stats."""
        mock_sprite_path.return_value = self.dummy_sprite_path

        results_named = {
            "target_player": "Alice",
            "format": "gen9ou",
            "confirmed": [],
        }
        out_path1 = build_workbook(results_named, out_dir=self.temp_dir)
        wb1 = openpyxl.load_workbook(out_path1)

        # Check sheet existence and titles
        self.assertIn("Player Usage Stats", wb1.sheetnames)
        self.assertIn("Opponent Usage Stats", wb1.sheetnames)

        # When target_player is missing/empty, opponent sheet tab is still "Opponent Usage Stats"
        results_unnamed = {
            "format": "gen9ou",
            "confirmed": [],
        }
        out_path2 = build_workbook(results_unnamed, out_dir=self.temp_dir)
        wb2 = openpyxl.load_workbook(out_path2)
        self.assertIn("Opponent Usage Stats", wb2.sheetnames)

        # In-sheet title text for opponent sheet: "Brought Against <player>" in Column 2
        # When target_player is "Alice":
        self.assertEqual(wb1["Opponent Usage Stats"].cell(row=1, column=2).value, "Brought Against Alice")
        # When target_player is missing/empty:
        self.assertEqual(wb2["Opponent Usage Stats"].cell(row=1, column=2).value, "Brought Against <player>")

        # Verify headers on both sheets
        for sheet_name, col2_expected in [
            ("Player Usage Stats", "Pokemon"),
            ("Opponent Usage Stats", "Brought Against Alice"),
        ]:
            ws = wb1[sheet_name]

            # Table 1: Left Table (Cols 1..9)
            left_headers = [
                "Sprite", col2_expected, "Games On Team", "Usage %",
                "Times Brought", "Brought %", "Wins", "Losses", "Win %",
            ]
            for c_idx, h in enumerate(left_headers, start=1):
                cell = ws.cell(row=1, column=c_idx)
                self.assertEqual(cell.value, h)
                self.assertTrue(cell.fill.start_color.rgb.endswith("1F2937"))
                self.assertTrue(cell.font.bold)
                self.assertTrue(cell.font.color.rgb.endswith("FFFFFF"))

            # Col 10: Spacer
            self.assertIsNone(ws.cell(row=1, column=10).value)

            # Table 2: Common Pairings (Cols 11..18)
            pair_headers = [
                "Sprite", "Sprite", "Common Pairings", "Games Together",
                "Usage %", "Wins", "Losses", "Win %",
            ]
            for c_idx, h in enumerate(pair_headers, start=11):
                cell = ws.cell(row=1, column=c_idx)
                self.assertEqual(cell.value, h)
                self.assertTrue(cell.fill.start_color.rgb.endswith("1F2937"))
                self.assertTrue(cell.font.bold)
                self.assertTrue(cell.font.color.rgb.endswith("FFFFFF"))

            # Col 19: Spacer
            self.assertIsNone(ws.cell(row=1, column=19).value)

            # Table 3: Common Trios (Cols 20..28)
            trio_headers = [
                "Sprite", "Sprite", "Sprite", "Common Trios",
                "Games Together", "Usage %", "Wins", "Losses", "Win %",
            ]
            for c_idx, h in enumerate(trio_headers, start=20):
                cell = ws.cell(row=1, column=c_idx)
                self.assertEqual(cell.value, h)
                self.assertTrue(cell.fill.start_color.rgb.endswith("1F2937"))
                self.assertTrue(cell.font.bold)
                self.assertTrue(cell.font.color.rgb.endswith("FFFFFF"))

    @patch("excel_writer.get_sprite_path")
    def test_usage_stats_exact_numbers_and_formulas(self, mock_sprite_path):
        """Verifies exact usage %, brought %, and win % math on hand-made data."""
        mock_sprite_path.return_value = self.dummy_sprite_path

        # 4 confirmed games:
        # Game 1: WIN, Garchomp (brought: True), Heatran (brought: True), Tyranitar (brought: True)
        # Game 2: LOSS, Garchomp (brought: False), Tyranitar (brought: False), Rotom-Wash (brought: False)
        # Game 3: WIN, Garchomp (brought: True), Heatran (brought: True), Tyranitar (brought: False)
        # Game 4: LOSS, Heatran (brought: True), Rotom-Wash (brought: False)
        results = {
            "target_player": "Alice",
            "format": "gen9ou",
            "confirmed": [
                {
                    "player": "Alice",
                    "result": "WIN",
                    "target_team": [
                        {"species": "Garchomp", "brought": True},
                        {"species": "Heatran", "brought": True},
                        {"species": "Tyranitar", "brought": True},
                    ],
                },
                {
                    "player": "Alice",
                    "result": "LOSS",
                    "target_team": [
                        {"species": "Garchomp", "brought": False},
                        {"species": "Tyranitar", "brought": False},
                        {"species": "Rotom-Wash", "brought": False},
                    ],
                },
                {
                    "player": "Alice",
                    "result": "WIN",
                    "target_team": [
                        {"species": "Garchomp", "brought": True},
                        {"species": "Heatran", "brought": True},
                        {"species": "Tyranitar", "brought": False},
                    ],
                },
                {
                    "player": "Alice",
                    "result": "LOSS",
                    "target_team": [
                        {"species": "Heatran", "brought": True},
                        {"species": "Rotom-Wash", "brought": False},
                    ],
                },
            ],
        }

        out_path = build_workbook(results, out_dir=self.temp_dir)
        wb = openpyxl.load_workbook(out_path)
        ws = wb["Player Usage Stats"]

        # Left Table verification:
        # Garchomp, Heatran, Tyranitar have 3 games each -> sorted alphabetically: Garchomp, Heatran, Tyranitar
        # Row 2: Garchomp
        # 3 games on team, total games = 4 -> usage % = 3/4 = 75.0%
        # Brought in G1 and G3 (2 times) -> brought % = 2/3 = 66.7%
        # Wins = 2 (G1, G3), Losses = 1 (G2) -> win % = 2/3 = 66.7%
        self.assertEqual(ws.cell(row=2, column=2).value, "Garchomp")
        self.assertEqual(ws.cell(row=2, column=3).value, 3)
        self.assertEqual(ws.cell(row=2, column=4).value, "75.0%")
        self.assertEqual(ws.cell(row=2, column=5).value, 2)
        self.assertEqual(ws.cell(row=2, column=6).value, "66.7%")
        self.assertEqual(ws.cell(row=2, column=7).value, 2)
        self.assertEqual(ws.cell(row=2, column=8).value, 1)
        self.assertEqual(ws.cell(row=2, column=9).value, "66.7%")

        # Row 3: Heatran
        # 3 games on team (G1, G3, G4) -> usage % = 3/4 = 75.0%
        # Brought in G1, G3, G4 (3 times) -> brought % = 3/3 = 100.0%
        # Wins = 2 (G1, G3), Losses = 1 (G4) -> win % = 2/3 = 66.7%
        self.assertEqual(ws.cell(row=3, column=2).value, "Heatran")
        self.assertEqual(ws.cell(row=3, column=3).value, 3)
        self.assertEqual(ws.cell(row=3, column=4).value, "75.0%")
        self.assertEqual(ws.cell(row=3, column=5).value, 3)
        self.assertEqual(ws.cell(row=3, column=6).value, "100.0%")
        self.assertEqual(ws.cell(row=3, column=7).value, 2)
        self.assertEqual(ws.cell(row=3, column=8).value, 1)
        self.assertEqual(ws.cell(row=3, column=9).value, "66.7%")

        # Row 4: Tyranitar
        # 3 games on team (G1, G2, G3) -> usage % = 3/4 = 75.0%
        # Brought in G1 (1 time) -> brought % = 1/3 = 33.3%
        # Wins = 2 (G1, G3), Losses = 1 (G2) -> win % = 2/3 = 66.7%
        self.assertEqual(ws.cell(row=4, column=2).value, "Tyranitar")
        self.assertEqual(ws.cell(row=4, column=3).value, 3)
        self.assertEqual(ws.cell(row=4, column=4).value, "75.0%")
        self.assertEqual(ws.cell(row=4, column=5).value, 1)
        self.assertEqual(ws.cell(row=4, column=6).value, "33.3%")
        self.assertEqual(ws.cell(row=4, column=7).value, 2)
        self.assertEqual(ws.cell(row=4, column=8).value, 1)
        self.assertEqual(ws.cell(row=4, column=9).value, "66.7%")

        # Row 5: Rotom-Wash
        # 2 games on team (G2, G4) -> usage % = 2/4 = 50.0%
        # Brought 0 times (brought: False in both) -> brought % = 0/2 = 0.0%
        # Wins = 0, Losses = 2 (G2, G4) -> win % = 0.0%
        self.assertEqual(ws.cell(row=5, column=2).value, "Rotom-Wash")
        self.assertEqual(ws.cell(row=5, column=3).value, 2)
        self.assertEqual(ws.cell(row=5, column=4).value, "50.0%")
        self.assertEqual(ws.cell(row=5, column=5).value, 0)
        self.assertEqual(ws.cell(row=5, column=6).value, "0.0%")
        self.assertEqual(ws.cell(row=5, column=7).value, 0)
        self.assertEqual(ws.cell(row=5, column=8).value, 2)
        self.assertEqual(ws.cell(row=5, column=9).value, "0.0%")

        # Common Pairings verification:
        # Garchomp / Tyranitar: G1, G2, G3 (3 games together) -> usage % = 3/4 = 75.0%, 2 Wins, 1 Loss, 66.7%
        self.assertEqual(ws.cell(row=2, column=13).value, "Garchomp / Tyranitar")
        self.assertEqual(ws.cell(row=2, column=14).value, 3)
        self.assertEqual(ws.cell(row=2, column=15).value, "75.0%")
        self.assertEqual(ws.cell(row=2, column=16).value, 2)
        self.assertEqual(ws.cell(row=2, column=17).value, 1)
        self.assertEqual(ws.cell(row=2, column=18).value, "66.7%")

        # 2 games together pairs: Garchomp / Heatran, Heatran / Tyranitar, Rotom-Wash / Tyranitar (only G2 -> 1 game, excluded), Heatran / Rotom-Wash (only G4 -> 1 game, excluded)
        # Garchomp / Heatran: G1, G3 (2 games together) -> usage % = 2/4 = 50.0%, 2 Wins, 0 Losses, 100.0%
        self.assertEqual(ws.cell(row=3, column=13).value, "Garchomp / Heatran")
        self.assertEqual(ws.cell(row=3, column=14).value, 2)
        self.assertEqual(ws.cell(row=3, column=15).value, "50.0%")
        self.assertEqual(ws.cell(row=3, column=16).value, 2)
        self.assertEqual(ws.cell(row=3, column=17).value, 0)
        self.assertEqual(ws.cell(row=3, column=18).value, "100.0%")

        # Heatran / Tyranitar: G1, G3 (2 games together) -> usage % = 2/4 = 50.0%, 2 Wins, 0 Losses, 100.0%
        self.assertEqual(ws.cell(row=4, column=13).value, "Heatran / Tyranitar")
        self.assertEqual(ws.cell(row=4, column=14).value, 2)
        self.assertEqual(ws.cell(row=4, column=15).value, "50.0%")
        self.assertEqual(ws.cell(row=4, column=16).value, 2)
        self.assertEqual(ws.cell(row=4, column=17).value, 0)
        self.assertEqual(ws.cell(row=4, column=18).value, "100.0%")

        # Row 5 pairings must be empty (only 3 pairs had >= 2 games together)
        self.assertIsNone(ws.cell(row=5, column=13).value)

        # Common Trios verification:
        # Garchomp / Heatran / Tyranitar: G1, G3 (2 games together) -> usage % = 2/4 = 50.0%, 2 Wins, 0 Losses, 100.0%
        self.assertEqual(ws.cell(row=2, column=23).value, "Garchomp / Heatran / Tyranitar")
        self.assertEqual(ws.cell(row=2, column=24).value, 2)
        self.assertEqual(ws.cell(row=2, column=25).value, "50.0%")
        self.assertEqual(ws.cell(row=2, column=26).value, 2)
        self.assertEqual(ws.cell(row=2, column=27).value, 0)
        self.assertEqual(ws.cell(row=2, column=28).value, "100.0%")

        # Row 3 trios must be empty (no other trio has >= 2 games together)
        self.assertIsNone(ws.cell(row=3, column=23).value)

    @patch("excel_writer.get_sprite_path")
    def test_usage_stats_missing_brought_key(self, mock_sprite_path):
        """Verifies that missing 'brought' key leaves Times Brought and Brought % blank (None), not 0."""
        mock_sprite_path.return_value = self.dummy_sprite_path

        results = {
            "target_player": "Alice",
            "format": "gen9ou",
            "confirmed": [
                {
                    "player": "Alice",
                    "result": "WIN",
                    "target_team": [
                        # Unknown brought (key omitted entirely)
                        {"species": "Zapdos"},
                        # Known brought: False
                        {"species": "Moltres", "brought": False},
                        # Mixed: 1 unknown, 1 brought: True
                        {"species": "Articuno"},
                    ],
                },
                {
                    "player": "Alice",
                    "result": "LOSS",
                    "target_team": [
                        # Unknown brought again
                        {"species": "Zapdos"},
                        # Known brought: False again
                        {"species": "Moltres", "brought": False},
                        # Known brought: True
                        {"species": "Articuno", "brought": True},
                    ],
                },
            ],
        }

        out_path = build_workbook(results, out_dir=self.temp_dir)
        wb = openpyxl.load_workbook(out_path)
        ws = wb["Player Usage Stats"]

        # All 3 have 2 games on team -> alphabetical order: Articuno, Moltres, Zapdos
        # Row 2: Articuno (has known brought: True in game 2)
        self.assertEqual(ws.cell(row=2, column=2).value, "Articuno")
        self.assertEqual(ws.cell(row=2, column=5).value, 1)  # Times Brought = 1
        self.assertEqual(ws.cell(row=2, column=6).value, "50.0%")  # Brought % = 1/2 = 50.0%

        # Row 3: Moltres (has known brought: False in both games) -> 0 and 0.0%, NOT blank
        self.assertEqual(ws.cell(row=3, column=2).value, "Moltres")
        self.assertEqual(ws.cell(row=3, column=5).value, 0)  # Times Brought = 0
        self.assertEqual(ws.cell(row=3, column=6).value, "0.0%")  # Brought % = 0.0%

        # Row 4: Zapdos (no known brought data in ANY game) -> blank (None)
        self.assertEqual(ws.cell(row=4, column=2).value, "Zapdos")
        self.assertIsNone(ws.cell(row=4, column=5).value)  # Times Brought is None
        self.assertIsNone(ws.cell(row=4, column=6).value)  # Brought % is None

    @patch("excel_writer.get_sprite_path")
    def test_usage_stats_opponent_perspective(self, mock_sprite_path):
        """Verifies that on opponent sheet, wins/losses are from opponent perspective and UNKNOWN counts in neither."""
        mock_sprite_path.return_value = self.dummy_sprite_path

        # 3 games:
        # Game 1: player WIN -> opponent LOSS
        # Game 2: player LOSS -> opponent WIN
        # Game 3: player UNKNOWN -> opponent UNKNOWN (neither win nor loss)
        results = {
            "target_player": "Alice",
            "format": "gen9ou",
            "confirmed": [
                {
                    "player": "Alice",
                    "opponent": "Bob",
                    "result": "WIN",
                    "target_team": [{"species": "Pikachu", "brought": True}],
                    "opponent_team": [{"species": "Raichu", "brought": True}],
                },
                {
                    "player": "Alice",
                    "opponent": "Charlie",
                    "result": "LOSS",
                    "target_team": [{"species": "Pikachu", "brought": True}],
                    "opponent_team": [{"species": "Raichu", "brought": True}],
                },
                {
                    "player": "Alice",
                    "opponent": "Dave",
                    "result": "UNKNOWN",
                    "target_team": [{"species": "Pikachu", "brought": True}],
                    "opponent_team": [{"species": "Raichu", "brought": True}],
                },
            ],
        }

        out_path = build_workbook(results, out_dir=self.temp_dir)
        wb = openpyxl.load_workbook(out_path)

        # 1. Player sheet
        ws_player = wb["Player Usage Stats"]
        self.assertEqual(ws_player.cell(row=2, column=2).value, "Pikachu")
        self.assertEqual(ws_player.cell(row=2, column=3).value, 3)  # Games
        self.assertEqual(ws_player.cell(row=2, column=7).value, 1)  # Wins = 1 (Game 1)
        self.assertEqual(ws_player.cell(row=2, column=8).value, 1)  # Losses = 1 (Game 2)
        # UNKNOWN does not count in wins or losses: decided = 1 + 1 = 2 -> 1/2 = 50.0%
        self.assertEqual(ws_player.cell(row=2, column=9).value, "50.0%")

        # 2. Opponent sheet ("Brought Against Alice")
        ws_opp = wb["Opponent Usage Stats"]
        self.assertEqual(ws_opp.cell(row=2, column=2).value, "Raichu")
        self.assertEqual(ws_opp.cell(row=2, column=3).value, 3)  # Games
        # Opponent wins Game 2 (player LOSS) -> Wins = 1
        self.assertEqual(ws_opp.cell(row=2, column=7).value, 1)
        # Opponent loses Game 1 (player WIN) -> Losses = 1
        self.assertEqual(ws_opp.cell(row=2, column=8).value, 1)
        # Win %: 1/2 = 50.0%
        self.assertEqual(ws_opp.cell(row=2, column=9).value, "50.0%")

        # Add another game where player wins to verify asymmetric win %
        results2 = {
            "target_player": "Alice",
            "format": "gen9ou",
            "confirmed": [
                {
                    "player": "Alice",
                    "opponent": "Bob",
                    "result": "WIN",
                    "target_team": [{"species": "Pikachu"}],
                    "opponent_team": [{"species": "Raichu"}],
                },
                {
                    "player": "Alice",
                    "opponent": "Charlie",
                    "result": "WIN",
                    "target_team": [{"species": "Pikachu"}],
                    "opponent_team": [{"species": "Raichu"}],
                },
                {
                    "player": "Alice",
                    "opponent": "Dave",
                    "result": "LOSS",
                    "target_team": [{"species": "Pikachu"}],
                    "opponent_team": [{"species": "Raichu"}],
                },
            ],
        }
        out_path2 = build_workbook(results2, out_dir=self.temp_dir)
        wb2 = openpyxl.load_workbook(out_path2)
        ws_player2 = wb2["Player Usage Stats"]
        ws_opp2 = wb2["Opponent Usage Stats"]

        # Player: 2 wins, 1 loss -> 66.7%
        self.assertEqual(ws_player2.cell(row=2, column=7).value, 2)
        self.assertEqual(ws_player2.cell(row=2, column=8).value, 1)
        self.assertEqual(ws_player2.cell(row=2, column=9).value, "66.7%")

        # Opponent: 1 win, 2 losses -> 33.3%
        self.assertEqual(ws_opp2.cell(row=2, column=7).value, 1)
        self.assertEqual(ws_opp2.cell(row=2, column=8).value, 2)
        self.assertEqual(ws_opp2.cell(row=2, column=9).value, "33.3%")

    @patch("excel_writer.get_sprite_path")
    def test_usage_stats_pokemon_appearing_twice_in_one_game(self, mock_sprite_path):
        """Verifies duplicate species in one match counts only once per game and doesn't pair with itself."""
        mock_sprite_path.return_value = self.dummy_sprite_path

        results = {
            "target_player": "Alice",
            "format": "gen9ou",
            "confirmed": [
                {
                    "player": "Alice",
                    "result": "WIN",
                    "target_team": [
                        {"species": "Ditto", "brought": True},
                        {"species": "Ditto", "brought": False},
                        {"species": "Mew", "brought": True},
                    ],
                },
                {
                    "player": "Alice",
                    "result": "LOSS",
                    "target_team": [
                        {"species": "Ditto"},
                        {"species": "Mew", "brought": True},
                    ],
                },
            ],
        }

        out_path = build_workbook(results, out_dir=self.temp_dir)
        wb = openpyxl.load_workbook(out_path)
        ws = wb["Player Usage Stats"]

        # Ditto was in 2 games (not 3)
        # In Game 1: one entry had brought: True -> brought in Game 1
        # In Game 2: brought key missing -> unknown
        # Times Brought = 1, Brought % = 1/2 = 50.0%
        self.assertEqual(ws.cell(row=2, column=2).value, "Ditto")
        self.assertEqual(ws.cell(row=2, column=3).value, 2)  # Games On Team
        self.assertEqual(ws.cell(row=2, column=4).value, "100.0%")  # Usage % (2/2)
        self.assertEqual(ws.cell(row=2, column=5).value, 1)  # Times Brought
        self.assertEqual(ws.cell(row=2, column=6).value, "50.0%")  # Brought %

        # Pairings: Ditto and Mew were in both games (2 games together)
        self.assertEqual(ws.cell(row=2, column=13).value, "Ditto / Mew")
        self.assertEqual(ws.cell(row=2, column=14).value, 2)
        # Ditto must NOT be paired with itself
        self.assertNotEqual(ws.cell(row=2, column=13).value, "Ditto / Ditto")
        self.assertIsNone(ws.cell(row=3, column=13).value)

    @patch("excel_writer.get_sprite_path")
    def test_usage_stats_ties_in_sorting(self, mock_sprite_path):
        """Verifies deterministic tie-breaking (alphabetical) for Left Table, Pairings, and Trios."""
        mock_sprite_path.return_value = self.dummy_sprite_path

        results = {
            "target_player": "Alice",
            "format": "gen9ou",
            "confirmed": [
                {
                    "player": "Alice",
                    "result": "WIN",
                    "target_team": [
                        {"species": "Zapdos"},
                        {"species": "Moltres"},
                        {"species": "Articuno"},
                    ],
                },
                {
                    "player": "Alice",
                    "result": "WIN",
                    "target_team": [
                        {"species": "Zapdos"},
                        {"species": "Moltres"},
                        {"species": "Articuno"},
                    ],
                },
            ],
        }

        out_path = build_workbook(results, out_dir=self.temp_dir)
        wb = openpyxl.load_workbook(out_path)
        ws = wb["Player Usage Stats"]

        # Left table: All 3 have 2 games on team -> alphabetical: Articuno, Moltres, Zapdos
        self.assertEqual(ws.cell(row=2, column=2).value, "Articuno")
        self.assertEqual(ws.cell(row=3, column=2).value, "Moltres")
        self.assertEqual(ws.cell(row=4, column=2).value, "Zapdos")

        # Pairings: All 3 pairs have 2 games together -> alphabetical:
        # 1. Articuno / Moltres
        # 2. Articuno / Zapdos
        # 3. Moltres / Zapdos
        self.assertEqual(ws.cell(row=2, column=13).value, "Articuno / Moltres")
        self.assertEqual(ws.cell(row=3, column=13).value, "Articuno / Zapdos")
        self.assertEqual(ws.cell(row=4, column=13).value, "Moltres / Zapdos")

        # Trios: Exactly 1 trio: Articuno / Moltres / Zapdos
        self.assertEqual(ws.cell(row=2, column=23).value, "Articuno / Moltres / Zapdos")
        self.assertEqual(ws.cell(row=2, column=24).value, 2)

    @patch("excel_writer.get_sprite_path")
    def test_usage_stats_combinations_threshold_and_top_30(self, mock_sprite_path):
        """Verifies combinations with < 2 games together are excluded, and capped at top 30 rows."""
        mock_sprite_path.return_value = self.dummy_sprite_path

        # Generate 10 distinct species: S01..S10
        # 10 choose 2 = 45 possible pairs
        # Game 1 has all 10 species -> all 45 pairs have 1 game together
        # Game 2 has species S01..S09 -> 9 choose 2 = 36 pairs have 2 games together (>= 2)
        # Those 36 pairs must be capped at 30 rows!
        species_10 = [f"Species_{i:02d}" for i in range(1, 11)]
        species_9 = species_10[:9]

        results = {
            "target_player": "Alice",
            "format": "gen9ou",
            "confirmed": [
                {
                    "player": "Alice",
                    "result": "WIN",
                    "target_team": [{"species": s} for s in species_10],
                },
                {
                    "player": "Alice",
                    "result": "WIN",
                    "target_team": [{"species": s} for s in species_9],
                },
            ],
        }

        out_path = build_workbook(results, out_dir=self.temp_dir)
        wb = openpyxl.load_workbook(out_path)
        ws = wb["Player Usage Stats"]

        # Exactly 30 rows of pairings (rows 2..31)
        for r in range(2, 32):
            self.assertIsNotNone(ws.cell(row=r, column=13).value, f"Row {r} should have a pairing")
            self.assertEqual(ws.cell(row=r, column=14).value, 2)

        # Row 32 must be empty
        self.assertIsNone(ws.cell(row=32, column=13).value)

    @patch("excel_writer.get_sprite_path")
    def test_usage_stats_missing_sprite_does_not_crash(self, mock_sprite_path):
        """Verifies that missing sprites in usage stats do not crash workbook creation."""
        mock_sprite_path.return_value = None

        results = {
            "target_player": "Alice",
            "format": "gen9ou",
            "confirmed": [
                {
                    "player": "Alice",
                    "result": "WIN",
                    "target_team": [
                        {"species": "MissingNo", "brought": True},
                        {"species": "Ghost", "brought": True},
                    ],
                },
                {
                    "player": "Alice",
                    "result": "WIN",
                    "target_team": [
                        {"species": "MissingNo", "brought": True},
                        {"species": "Ghost", "brought": True},
                    ],
                },
            ],
        }

        out_path = build_workbook(results, out_dir=self.temp_dir)
        self.assertTrue(os.path.exists(out_path))
        wb = openpyxl.load_workbook(out_path)
        ws = wb["Player Usage Stats"]

        # Cell values are present even if sprites were missing
        self.assertEqual(ws.cell(row=2, column=2).value, "Ghost")
        self.assertEqual(ws.cell(row=3, column=2).value, "MissingNo")
        self.assertEqual(ws.cell(row=2, column=13).value, "Ghost / MissingNo")

    @patch("excel_writer.get_sprite_path")
    def test_player_resume_scouted_alts_dict_list(self, mock_sprite_path):
        """Verifies Player Resume Scouted Alts cell formats dicts with 'name' and appends ' (user-asserted)' when source is 'user'."""
        mock_sprite_path.return_value = self.dummy_sprite_path
        results = {
            "target_player": "Alice",
            "format": "gen9ou",
            "scouted_alts": [
                {"name": "AliceUser", "source": "user"},
                {"name": "AliceInferred", "source": "inferred"},
                {"name": "AlicePrimary", "source": "primary"},
            ],
            "confirmed": [],
        }
        out_path = build_workbook(results, out_dir=self.temp_dir)
        wb = openpyxl.load_workbook(out_path)
        ws = wb["Player Resume"]
        self.assertEqual(
            ws.cell(row=2, column=3).value,
            "AliceUser (user-asserted), AliceInferred, AlicePrimary",
        )

    @patch("excel_writer.get_sprite_path")
    def test_player_resume_scouted_alts_string_list(self, mock_sprite_path):
        """Verifies Player Resume Scouted Alts cell accepts a plain string list."""
        mock_sprite_path.return_value = self.dummy_sprite_path
        results = {
            "target_player": "Alice",
            "format": "gen9ou",
            "scouted_alts": ["Alice", "Alt1", "Alt2"],
            "confirmed": [],
        }
        out_path = build_workbook(results, out_dir=self.temp_dir)
        wb = openpyxl.load_workbook(out_path)
        ws = wb["Player Resume"]
        self.assertEqual(ws.cell(row=2, column=3).value, "Alice, Alt1, Alt2")

    @patch("excel_writer.get_sprite_path")
    def test_opponent_usage_stats_title_cell_widened(self, mock_sprite_path):
        """Verifies Opponent Usage Stats title cell (B1) is readable with widened column."""
        mock_sprite_path.return_value = self.dummy_sprite_path
        results = {
            "target_player": "Alice",
            "format": "gen9ou",
            "confirmed": [],
        }
        out_path = build_workbook(results, out_dir=self.temp_dir)
        wb = openpyxl.load_workbook(out_path)
        ws_opp = wb["Opponent Usage Stats"]
        ws_player = wb["Player Usage Stats"]

        # Title cell is in column B (row 1, col 2)
        self.assertEqual(ws_opp.cell(row=1, column=2).value, "Brought Against Alice")
        self.assertGreaterEqual(ws_opp.column_dimensions["B"].width, 28.0)
        self.assertEqual(ws_player.column_dimensions["B"].width, 18.0)

        # Fallback when target_player is missing
        results_fallback = {
            "format": "gen9ou",
            "confirmed": [],
        }
        out_path_fb = build_workbook(results_fallback, out_dir=self.temp_dir)
        wb_fb = openpyxl.load_workbook(out_path_fb)
        ws_opp_fb = wb_fb["Opponent Usage Stats"]
        self.assertEqual(ws_opp_fb.cell(row=1, column=2).value, "Brought Against <player>")
        self.assertGreaterEqual(ws_opp_fb.column_dimensions["B"].width, 28.0)

    @patch("excel_writer.get_sprite_path")
    def test_replay_summary_source_column_and_showdown_only_count(self, mock_sprite_path):
        """Verifies Replay Summary 'Source' column display mapping and Showdown-only count."""
        mock_sprite_path.return_value = self.dummy_sprite_path
        results = {
            "target_player": "Alice",
            "format": "gen9ou",
            "confirmed": [
                {
                    "replay_id": "gen9ou-forum",
                    "date": "2026-05-01",
                    "uploadtime": 1000,
                    "player": "Alice",
                    "opponent": "Bob",
                    "result": "WIN",
                    "source": "forum",
                },
                {
                    "replay_id": "gen9ou-search",
                    "date": "2026-05-02",
                    "uploadtime": 2000,
                    "player": "Alice",
                    "opponent": "Charlie",
                    "result": "WIN",
                    "source": "search",
                },
                {
                    "replay_id": "gen9ou-both",
                    "date": "2026-05-03",
                    "uploadtime": 3000,
                    "player": "Alice",
                    "opponent": "Dave",
                    "result": "LOSS",
                    "source": "both",
                },
                {
                    "replay_id": "gen9ou-other",
                    "date": "2026-05-04",
                    "uploadtime": 4000,
                    "player": "Alice",
                    "opponent": "Eve",
                    "result": "WIN",
                    "source": "custom_val",
                },
            ],
        }
        out_path = build_workbook(results, out_dir=self.temp_dir)
        wb = openpyxl.load_workbook(out_path)

        # 1. Replay Summary Source column checks
        ws_summary = wb["Replay Summary"]
        self.assertEqual(ws_summary.cell(row=1, column=20).value, "Source")
        self.assertTrue(ws_summary.cell(row=1, column=20).fill.start_color.rgb.endswith("1F2937"))
        self.assertTrue(ws_summary.cell(row=1, column=20).font.bold)
        self.assertTrue(ws_summary.column_dimensions["T"].hidden)

        # Matches sorted newest-first (uploadtime: 4000, 3000, 2000, 1000)
        # Row 2 (uploadtime 4000): source "custom_val" -> unmapped value kept unchanged
        self.assertEqual(ws_summary.cell(row=2, column=20).value, "custom_val")
        # Row 3 (uploadtime 3000): source "both" -> "Both"
        self.assertEqual(ws_summary.cell(row=3, column=20).value, "Both")
        # Row 4 (uploadtime 2000): source "search" -> "Showdown-only"
        self.assertEqual(ws_summary.cell(row=4, column=20).value, "Showdown-only")
        # Row 5 (uploadtime 1000): source "forum" -> "Forum"
        self.assertEqual(ws_summary.cell(row=5, column=20).value, "Forum")

        # 2. Showdown-only count check on Player Resume
        ws_resume = wb["Player Resume"]
        self.assertEqual(ws_resume.cell(row=1, column=10).value, "Showdown-only")
        self.assertTrue(ws_resume.cell(row=1, column=10).fill.start_color.rgb.endswith("1F2937"))
        self.assertTrue(ws_resume.cell(row=1, column=10).font.bold)
        self.assertEqual(ws_resume.cell(row=2, column=10).value, 1)

    @patch("excel_writer.get_sprite_path")
    def test_unconfirmed_date_and_forum_text_cells(self, mock_sprite_path):
        """Verifies Unconfirmed sheet: Date in col 2, collapsed forum_text in col 5, empty cells when missing/None."""
        mock_sprite_path.return_value = self.dummy_sprite_path
        results = {
            "target_player": "Alice",
            "format": "gen9ou",
            "confirmed": [],
            "unconfirmed": [
                {
                    "replay_id": "gen9ou-unconf1",
                    "date": "2026-05-01",
                    "forum_text": "  Alice vs Bob \n\n Game 1 on smogtours \t  ",
                    "players": ["Alice", "Bob"],
                    "why_not_counted": "Format unknown",
                },
                {
                    "replay_id": "gen9ou-unconf2",
                    "date": "2026-05-02",
                    "forum_text": None,
                    "players": ["Charlie", "Dave"],
                    "why_not_counted": "Neither player matches",
                },
                {
                    "replay_id": "gen9ou-unconf3",
                    # no date key
                    "forum_text": "Eve vs Frank g3",
                    "players": ["Eve", "Frank"],
                    "why_not_counted": "Neither player matches",
                },
            ],
        }
        out_path = build_workbook(results, out_dir=self.temp_dir)
        wb = openpyxl.load_workbook(out_path)
        ws = wb["Unconfirmed"]

        # Record 1: date present, multi-line forum_text collapsed to single spaces
        self.assertEqual(ws.cell(row=2, column=2).value, "2026-05-01")
        self.assertEqual(ws.cell(row=2, column=5).value, "Alice vs Bob Game 1 on smogtours")

        # Record 2: date present, forum_text None -> empty cell
        self.assertEqual(ws.cell(row=3, column=2).value, "2026-05-02")
        self.assertIsNone(ws.cell(row=3, column=5).value)

        # Record 3: no date key -> empty cell, forum_text present
        self.assertIsNone(ws.cell(row=4, column=2).value)
        self.assertEqual(ws.cell(row=4, column=5).value, "Eve vs Frank g3")

        # Col 5 width widened to at least 60
        self.assertGreaterEqual(ws.column_dimensions["E"].width, 60.0)

    @patch("excel_writer.get_sprite_path")
    def test_replay_summary_why_it_counts_hyperlink_and_column_widths(self, mock_sprite_path):
        """Verifies (1) game with post_url gets hyperlink, (2) game without post_url has none, (3) column widths."""
        mock_sprite_path.return_value = self.dummy_sprite_path
        results = {
            "target_player": "Alice",
            "format": "gen9ou",
            "confirmed": [
                {
                    "replay_id": "gen9ou-with-url",
                    "player": "Alice",
                    "opponent": "Bob",
                    "result": "WIN",
                    "date": "2026-05-02",
                    "uploadtime": 2000,
                    "post_url": "https://www.smogon.com/forums/posts/9999/",
                    "why_it_counts": "Target player matched",
                },
                {
                    "replay_id": "gen9ou-without-url",
                    "player": "Alice",
                    "opponent": "Charlie",
                    "result": "LOSS",
                    "date": "2026-05-01",
                    "uploadtime": 1000,
                    "post_url": None,
                    "why_it_counts": "Scouted alt matched",
                },
            ],
            "unconfirmed": [
                {
                    "replay_id": "gen9ou-unconf",
                    "date": "2026-05-01",
                    "why_not_counted": "Unknown",
                }
            ],
        }
        out_path = build_workbook(results, out_dir=self.temp_dir)
        wb = openpyxl.load_workbook(out_path)

        ws_summary = wb["Replay Summary"]
        # (1) Game with post_url gets a hyperlink on "Why it counts" (col 19), keeping text unchanged
        c_with = ws_summary.cell(row=2, column=19)
        self.assertEqual(c_with.value, "Target player matched")
        self.assertIsNotNone(c_with.hyperlink)
        self.assertEqual(c_with.hyperlink.target, "https://www.smogon.com/forums/posts/9999/")

        # (2) Game without post_url has no hyperlink on "Why it counts" (col 19), keeping text unchanged
        c_without = ws_summary.cell(row=3, column=19)
        self.assertEqual(c_without.value, "Scouted alt matched")
        self.assertIsNone(c_without.hyperlink)

        # (3) Column widths:
        # "Why it counts" on Replay Summary (col 19 / S) set to width 60 and hidden
        self.assertEqual(ws_summary.column_dimensions["S"].width, 60.0)
        self.assertTrue(ws_summary.column_dimensions["S"].hidden)

        # Date column (B) on Unconfirmed sheet keeps room for ISO timestamps
        ws_unconf = wb["Unconfirmed"]
        self.assertEqual(ws_unconf.column_dimensions["B"].width, 22.0)


class TestWorkbookPolish(unittest.TestCase):
    """Uniform look across sheets, big sprites, wrapped Unconfirmed rows."""

    LONG = "Probable alt: SomeVeryLongAltName (forum pairing evidence, 1 thread) " * 3

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.temp_dir, ignore_errors=True)
        self.sprite = os.path.join(self.temp_dir, "s.png")
        with open(self.sprite, "wb") as f:
            f.write(BLANK_PNG_BYTES)
        team = [{"species": f"Mon{i}", "ability": "A", "item": "I", "moves": ["m1", "m2"]} for i in range(6)]
        self.results = {
            "target_player": "Alice", "format": "gen9ou",
            "confirmed": [{
                "replay_id": "gen9ou-1", "player": "Alice", "opponent": "Bob", "result": "WIN",
                "date": "2026-11-08", "uploadtime": 1, "target_team": team, "opponent_team": team,
                "why_it_counts": "x", "source": "forum",
            }],
            "unconfirmed": [
                {"replay_id": "u1", "date": "2026-05-01", "why_not_counted": "short"},
                {"replay_id": "u2", "date": "2026-05-02", "why_not_counted": self.LONG, "forum_text": "x " * 100},
            ],
        }
        with patch("excel_writer.get_sprite_path", return_value=self.sprite):
            self.wb = openpyxl.load_workbook(build_workbook(self.results, out_dir=self.temp_dir))

    def test_header_style_identical_on_every_sheet(self):
        for ws in self.wb.worksheets:
            if "Teams Details" in ws.title:  # block layout: row 1 is a result-tinted match block, not a header
                continue
            c = ws.cell(row=1, column=1)
            self.assertEqual(c.fill.start_color.rgb, HEADER_FILL.start_color.rgb, ws.title)
            self.assertEqual((c.font.name, c.font.size, c.font.bold), ("Calibri", 11, True), ws.title)
            self.assertEqual(c.alignment.horizontal, "center", ws.title)
            self.assertEqual(ws.row_dimensions[1].height, HEADER_HEIGHT, ws.title)
            self.assertIsNotNone(c.border.left.style, ws.title)

    def test_sprite_rows_and_columns_fit_sprites(self):
        self.assertGreaterEqual(SPRITE_ROW_HEIGHT * 96 / 72, SPRITE_PX)
        self.assertGreaterEqual(SPRITE_COL_WIDTH * 7 + 5, SPRITE_PX)
        for name in ("Replay Summary", "Teams Used", "Teams Details", "Opponent Teams Details",
                     "Player Usage Stats", "Opponent Usage Stats"):
            ws = self.wb[name]
            self.assertTrue(ws._images, name)
            for img in ws._images:
                self.assertEqual(img.anchor.ext.width, SPRITE_PX * 9525, name)
                row = img.anchor._from.row + 1
                col = img.anchor._from.col + 1
                self.assertGreaterEqual(ws.row_dimensions[row].height * 96 / 72, SPRITE_PX, name)
                from openpyxl.utils import get_column_letter
                width = ws.column_dimensions[get_column_letter(col)].width
                self.assertGreaterEqual(width * 7 + 5, SPRITE_PX, name)

    def test_unconfirmed_wraps_and_row_height_grows(self):
        ws = self.wb["Unconfirmed"]
        for col in (1, 4, 5, 6):
            self.assertTrue(ws.cell(row=3, column=col).alignment.wrap_text, col)
        short, long_ = ws.row_dimensions[2].height, ws.row_dimensions[3].height
        self.assertEqual(short, 22.0)
        self.assertGreater(long_, short)
        self.assertLessEqual(long_, 120.0)
        self.assertEqual(ws.cell(row=3, column=6).value, self.LONG)  # text itself unchanged

    def test_hidden_columns_and_spacers(self):
        ws = self.wb["Replay Summary"]
        self.assertTrue(ws.column_dimensions["S"].hidden and ws.column_dimensions["T"].hidden)
        self.assertEqual(ws.cell(row=2, column=19).value, "x")
        stats = self.wb["Player Usage Stats"]
        self.assertEqual(stats.column_dimensions["J"].width, 3.0)
        self.assertIsNone(stats.cell(row=2, column=10).border.left.style)  # blank spacer stays unbordered


class TestPlayerResumeTies(unittest.TestCase):
    """moboher804 run: 84 games = 52 W + 31 L + 1 TIE; the Resume showed no tie, so W+L looked like 83."""

    def _resume(self, stats=None):
        import shutil
        import tempfile

        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        confirmed = [{"player": "Alice", "result": r, "date": f"2026-05-0{i + 1}", "formatid": "gen9ou",
                      "target_team": []} for i, r in enumerate(["WIN", "LOSS", "TIE"])]
        results = {"target_player": "Alice", "format": "gen9ou", "confirmed": confirmed}
        if stats is not None:
            results["stats"] = stats
        wb = openpyxl.load_workbook(build_workbook(results, out_dir=tmp))
        return wb["Player Resume"]

    def test_ties_column_and_total_is_w_plus_l_plus_t(self):
        ws = self._resume()
        self.assertEqual(ws.cell(row=1, column=11).value, "Ties")
        self.assertEqual(ws.cell(row=1, column=9).value, "Win %")  # existing columns did not move
        self.assertEqual(ws.cell(row=1, column=10).value, "Showdown-only")
        total, wins, losses, ties = (ws.cell(row=2, column=c).value for c in (5, 6, 7, 11))
        self.assertEqual((total, wins, losses, ties), (3, 1, 1, 1))
        self.assertEqual(total, wins + losses + ties)
        self.assertTrue(ws.cell(row=1, column=11).font.bold)

    def test_ties_taken_from_stats_when_present(self):
        ws = self._resume(stats={"total_games": 84, "wins": 52, "losses": 31, "ties": 1, "unknown": 0})
        self.assertEqual([ws.cell(row=2, column=c).value for c in (5, 6, 7, 11)], [84, 52, 31, 1])


if __name__ == "__main__":
    unittest.main()
