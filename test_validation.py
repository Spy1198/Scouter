"""Unit tests for validation.py (Discord bot input validation). No network."""

import unittest
from datetime import date

from validation import (
    DEFAULT_FORMAT,
    ValidationError,
    default_since,
    validate_format,
    validate_player,
    validate_request,
    validate_since,
    validate_tour,
)

ENTRIES = [
    {"id": "34", "name": "Tournaments"},
    {"id": "49", "name": "Smogon Tour"},
    {"id": "463", "name": "Official Smogon Tournament"},
    {"id": "465", "name": "Official Ladder Tournament"},
    {"id": "973", "name": "中文"},
]


class TestValidatePlayer(unittest.TestCase):
    def test_accepts_whitelisted_names(self):
        for name in ["SorRel", "Wi Fihec Tuceg", "cuj.ribaku", "a_b-c", "1-0", "x" * 30]:
            self.assertEqual(validate_player(name), name)

    def test_strips_surrounding_whitespace(self):
        self.assertEqual(validate_player("  SorRel  "), "SorRel")

    def test_rejects_empty_and_none(self):
        for bad in [None, "", "   "]:
            with self.assertRaises(ValidationError):
                validate_player(bad)

    def test_rejects_leading_dash(self):
        for bad in ["-x", "--output", "-"]:
            with self.assertRaises(ValidationError):
                validate_player(bad)

    def test_rejects_unsafe_characters(self):
        for bad in ["a/b", "a\\b", "a;b", "a|b", "a&&b", "a>b", "a<b", "a`b", "$(x)", "a'b", 'a"b',
                    "a\nb", "a\tb", "a*b", "a@b", "../x", "ünï"]:
            with self.assertRaises(ValidationError, msg=repr(bad)):
                validate_player(bad)

    def test_rejects_too_long(self):
        with self.assertRaises(ValidationError):
            validate_player("x" * 31)


class TestValidateFormat(unittest.TestCase):
    def test_blank_gives_default(self):
        for blank in [None, "", "  "]:
            self.assertEqual(validate_format(blank), DEFAULT_FORMAT)
        self.assertEqual(DEFAULT_FORMAT, "gen9ou")

    def test_accepts_and_lowercases(self):
        for raw, want in [("gen9ou", "gen9ou"), ("GEN9OU", "gen9ou"), ("gen9ubers", "gen9ubers"),
                          ("gen9doublesou", "gen9doublesou"), ("gen8ou", "gen8ou"), (" gen9lc ", "gen9lc")]:
            self.assertEqual(validate_format(raw), want)

    def test_rejects_bad_formats(self):
        for bad in ["ou", "gen0ou", "gen9", "gen10ou", "gen9 ou", "gen9ou;ls", "gen9-ou", "../gen9ou", "gen9ou\nx", "gen9o"]:
            with self.assertRaises(ValidationError, msg=repr(bad)):
                validate_format(bad)


class TestValidateSince(unittest.TestCase):
    TODAY = date(2026, 11, 16)

    def test_default_is_today_minus_12_months(self):
        self.assertEqual(validate_since(None, self.TODAY), "2025-11-16")
        self.assertEqual(validate_since("", self.TODAY), "2025-11-16")
        self.assertEqual(default_since(self.TODAY), "2025-11-16")

    def test_leap_day_default_uses_28_feb(self):
        self.assertEqual(default_since(date(2028, 2, 29)), "2027-02-28")

    def test_accepts_explicit_date(self):
        self.assertEqual(validate_since("2026-01-01", self.TODAY), "2026-01-01")
        self.assertEqual(validate_since("2026-11-16", self.TODAY), "2026-11-16")  # today is allowed

    def test_the_option_name_left_in_the_box_is_dropped(self):
        for raw in ["since: 2026-01-01", "since:2026-01-01", "Since : 2026-01-01", "since: since: 2026-01-01"]:
            self.assertEqual(validate_since(raw, self.TODAY), "2026-01-01", raw)
        with self.assertRaises(ValidationError):
            validate_since("since: last year", self.TODAY)

    def test_rejects_future_date(self):
        with self.assertRaises(ValidationError):
            validate_since("2026-11-17", self.TODAY)

    def test_rejects_other_formats_and_unix_timestamps(self):
        # scout.py would silently treat unparseable values as 0 (no limit), and "0" as unlimited
        for bad in ["0", "1775000000", "2026/01/01", "01-01-2026", "last year", "2026-1-1", "2026-01-01T00:00:00"]:
            with self.assertRaises(ValidationError, msg=bad):
                validate_since(bad, self.TODAY)

    def test_rejects_impossible_date(self):
        for bad in ["2026-02-30", "2026-13-01", "2026-00-10"]:
            with self.assertRaises(ValidationError, msg=bad):
                validate_since(bad, self.TODAY)


class TestValidateTour(unittest.TestCase):
    def test_blank_means_all(self):
        for blank in [None, "", "   "]:
            self.assertIsNone(validate_tour(blank, ENTRIES))

    def test_ids_map_exactly(self):
        self.assertEqual(validate_tour("49", ENTRIES), ["49"])
        self.assertEqual(validate_tour("34, 463", ENTRIES), ["34", "463"])

    def test_unknown_id_rejected(self):
        with self.assertRaises(ValidationError):
            validate_tour("999", ENTRIES)

    def test_names_exact_case_insensitive(self):
        self.assertEqual(validate_tour("smogon tour", ENTRIES), ["49"])
        self.assertEqual(validate_tour("中文", ENTRIES), ["973"])

    def test_unique_substring(self):
        self.assertEqual(validate_tour("Ladder", ENTRIES), ["465"])

    def test_ambiguous_substring_rejected(self):
        with self.assertRaises(ValidationError):
            validate_tour("Official", ENTRIES)  # matches 463 and 465

    def test_unknown_name_rejected(self):
        with self.assertRaises(ValidationError):
            validate_tour("nonexistent", ENTRIES)

    def test_duplicates_collapse_and_order_kept(self):
        self.assertEqual(validate_tour("49, Smogon Tour, 34, 49", ENTRIES), ["49", "34"])

    def test_only_commas_rejected(self):
        with self.assertRaises(ValidationError):
            validate_tour(" , ,", ENTRIES)


class TestValidateRequest(unittest.TestCase):
    def test_defaults(self):
        req = validate_request("SorRel", entries=ENTRIES, today=date(2026, 11, 16))
        self.assertEqual((req.player, req.format, req.since, req.tour, req.format_filter),
                         ("SorRel", "gen9ou", "2025-11-16", None, False))

    def test_all_fields(self):
        req = validate_request("SorRel", format="GEN8OU", since="2026-01-01", tour="49",
                               format_filter=True, entries=ENTRIES, today=date(2026, 11, 16))
        self.assertEqual((req.format, req.since, req.tour, req.format_filter),
                         ("gen8ou", "2026-01-01", ["49"], True))

    def test_any_bad_field_raises(self):
        with self.assertRaises(ValidationError):
            validate_request("-bad", entries=ENTRIES)
        with self.assertRaises(ValidationError):
            validate_request("SorRel", format="nope", entries=ENTRIES)
        with self.assertRaises(ValidationError):
            validate_request("SorRel", since="0", entries=ENTRIES)
        with self.assertRaises(ValidationError):
            validate_request("SorRel", tour="999", entries=ENTRIES)


if __name__ == "__main__":
    unittest.main()
