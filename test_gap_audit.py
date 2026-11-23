"""Tests for small parsing helpers that the coverage audit found barely exercised (no source changes, no network).

Covers: matcher.extract_replay_id / to_unix_timestamp, crawler.parse_since_timestamp / extract_round_label /
load_subforums_from_config / extract_replay_links, excel_writer.extract_species.
"""
import test_support  # noqa: F401  (installs the stdin guard: a test must never block on input())
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone

import crawler
import matcher
from excel_writer import extract_species


def ts(y, m, d, hh=0, mm=0, ss=0):
    return int(datetime(y, m, d, hh, mm, ss, tzinfo=timezone.utc).timestamp())


class TestExtractReplayId(unittest.TestCase):
    def test_urls_and_raw_ids(self):
        for text in ("https://replay.pokemonshowdown.com/gen9ou-2123456789", "replay.pokemonshowdown.com/gen9ou-2123456789/",
                     "https://replay.pokemonshowdown.com/gen9ou-2123456789?p2=x", "https://replay.pokemonshowdown.com/gen9ou-2123456789#top",
                     "gen9ou-2123456789", "  gen9ou-2123456789  "):
            self.assertEqual(matcher.extract_replay_id(text), "gen9ou-2123456789", text)

    def test_json_and_log_suffixes_are_removed(self):
        self.assertEqual(matcher.extract_replay_id("https://replay.pokemonshowdown.com/gen9ou-2123456789.json"), "gen9ou-2123456789")
        self.assertEqual(matcher.extract_replay_id("https://replay.pokemonshowdown.com/gen9ou-2123456789.log"), "gen9ou-2123456789")

    def test_smogtours_ids(self):
        self.assertEqual(matcher.extract_replay_id("https://replay.pokemonshowdown.com/smogtours-gen8ou-901234"), "smogtours-gen8ou-901234")

    def test_garbage_gives_an_empty_id(self):
        for text in ("", None, "https://example.com/", "not a replay", "https://replay.pokemonshowdown.com/"):
            self.assertEqual(matcher.extract_replay_id(text), "", text)


class TestToUnixTimestamp(unittest.TestCase):
    def test_numbers_and_digit_strings(self):
        self.assertEqual(matcher.to_unix_timestamp(1700000000), 1700000000)
        self.assertEqual(matcher.to_unix_timestamp(1700000000.9), 1700000000)
        self.assertEqual(matcher.to_unix_timestamp("1700000000"), 1700000000)

    def test_empty_values(self):
        for val in (None, "", "not a date", "2026-13-45", [], {}):
            self.assertIsNone(matcher.to_unix_timestamp(val), val)

    def test_date_and_datetime_strings_are_utc(self):
        self.assertEqual(matcher.to_unix_timestamp("2026-01-02"), ts(2026, 1, 2))
        self.assertEqual(matcher.to_unix_timestamp("2026-01-02T03:04:05"), ts(2026, 1, 2, 3, 4, 5))
        self.assertEqual(matcher.to_unix_timestamp("2026-01-02T03:04:05+00:00"), ts(2026, 1, 2, 3, 4, 5))
        self.assertEqual(matcher.to_unix_timestamp("2026-01-02T05:04:05+02:00"), ts(2026, 1, 2, 3, 4, 5))   # offsets respected
        self.assertEqual(matcher.to_unix_timestamp("2026/01/02"), ts(2026, 1, 2))
        self.assertEqual(matcher.to_unix_timestamp("2026-01-02 03:04:05"), ts(2026, 1, 2, 3, 4, 5))


class TestParseSinceTimestamp(unittest.TestCase):
    def test_none_zero_and_ints(self):
        for val in (None, "", 0):
            self.assertEqual(crawler.parse_since_timestamp(val), 0)
        self.assertEqual(crawler.parse_since_timestamp(1700000000), 1700000000)
        self.assertEqual(crawler.parse_since_timestamp("1700000000"), 1700000000)

    def test_dates(self):
        self.assertEqual(crawler.parse_since_timestamp("2023-10-01"), ts(2023, 10, 1))
        self.assertEqual(crawler.parse_since_timestamp("2023/10/01"), ts(2023, 10, 1))
        self.assertEqual(crawler.parse_since_timestamp("2023-10-01 12:30:00"), ts(2023, 10, 1, 12, 30))
        self.assertEqual(crawler.parse_since_timestamp("2023-10-01T12:30:00+00:00"), ts(2023, 10, 1, 12, 30))

    def test_unparseable_logs_a_warning_and_means_everything(self):
        with self.assertLogs(level="WARNING") as cm:
            self.assertEqual(crawler.parse_since_timestamp("last tuesday"), 0)
        self.assertTrue(any("Could not parse since date" in m for m in cm.output))


class TestRoundLabels(unittest.TestCase):
    def test_normalised_labels(self):
        cases = {
            "Round 7": "Round 7", "round 12 - replays": "Round 12", "Week 3": "Week 3", "week 10": "Week 10",
            "Woche 2": "Woche 2", "Round of 16": "Round of 16", "Round 5 (Losers Only)": "Round 5 (Losers Only)",
            "Quarterfinals": "Quarterfinals", "Quarter Finals": "Quarterfinals", "Semi-Finals": "Semifinals",
            "Semifinal": "Semifinals", "Finals": "Finals", "Tiebreaker": "Tiebreaker", "Tiebreak": "Tiebreaker",
            "Playoffs": "Playoffs", "Playoff": "Playoffs", "Signups": "Signups", "Top 8": "Top 8", "Top Cut": "Top Cut",
        }
        for text, want in cases.items():
            got = crawler.extract_round_label(text)
            self.assertEqual(got, want, f"{text!r} -> {got!r}")

    def test_no_label(self):
        for text in (None, "", "Just chatting about teams"):
            self.assertIsNone(crawler.extract_round_label(text))


class TestExtractReplayLinks(unittest.TestCase):
    def test_links_from_text_are_found_once_and_in_order(self):
        text = ("games: https://replay.pokemonshowdown.com/gen9ou-111 and https://replay.pokemonshowdown.com/gen9ou-222 "
                "again https://replay.pokemonshowdown.com/gen9ou-111 and a bare gen9ou-333")
        links = crawler.extract_replay_links(text)
        self.assertEqual(len(links), len(set(links)))
        self.assertIn("https://replay.pokemonshowdown.com/gen9ou-111", links)
        self.assertIn("https://replay.pokemonshowdown.com/gen9ou-222", links)
        self.assertLess(links.index("https://replay.pokemonshowdown.com/gen9ou-111"), links.index("https://replay.pokemonshowdown.com/gen9ou-222"))

    def test_no_links(self):
        self.assertEqual(crawler.extract_replay_links("nothing to see"), [])
        self.assertEqual(crawler.extract_replay_links(""), [])


class TestLoadSubforums(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def write(self, name, payload, raw=False):
        path = os.path.join(self.tmp.name, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(payload if raw else json.dumps(payload))
        return path

    def test_dict_form_with_urls_and_blanks(self):
        path = self.write("a.json", {"subforums": [{"url": "/forums/forums/one.1/"}, {"id": "no url"}, {"url": "/forums/forums/two.2/"}]})
        self.assertEqual(crawler.load_subforums_from_config(path), ["/forums/forums/one.1/", "/forums/forums/two.2/"])

    def test_list_form(self):
        path = self.write("b.json", ["/forums/forums/one.1/", {"url": "/forums/forums/two.2/"}])
        self.assertEqual(crawler.load_subforums_from_config(path), ["/forums/forums/one.1/", "/forums/forums/two.2/"])

    def test_missing_corrupt_or_odd_files_fall_back_to_the_defaults(self):
        self.assertEqual(crawler.load_subforums_from_config(os.path.join(self.tmp.name, "missing.json")), crawler.DEFAULT_TOURNAMENT_SUBFORUMS)
        bad = self.write("bad.json", "{not json", raw=True)
        with self.assertLogs(level="WARNING"):
            self.assertEqual(crawler.load_subforums_from_config(bad), crawler.DEFAULT_TOURNAMENT_SUBFORUMS)
        odd = self.write("odd.json", 42)
        self.assertEqual(crawler.load_subforums_from_config(odd), crawler.DEFAULT_TOURNAMENT_SUBFORUMS)


class TestPairingLines(unittest.TestCase):
    """matcher.extract_pairings_from_text: shapes the main matcher tests do not use."""

    def pairs(self, text):
        return [(a, b) for a, b, _ in matcher.extract_pairings_from_text(text)]

    def test_empty_and_lines_without_vs(self):
        self.assertEqual(matcher.extract_pairings_from_text(""), [])
        self.assertEqual(matcher.extract_pairings_from_text(None), [])
        self.assertEqual(self.pairs("Round 3 replays\nGood luck everyone"), [])

    def test_bye_pairings_are_ignored(self):
        self.assertEqual(self.pairs("Alice vs Bye 3\nBye vs Bob\n[Bye 2] vs Carol"), [])

    def test_numbering_bullets_and_trailing_notes_are_stripped(self):
        self.assertEqual(self.pairs("1. Alice vs Bob - won 2-1"), [(["Alice"], ["Bob"])])
        self.assertEqual(self.pairs("* Alice v. Bob"), [(["Alice"], ["Bob"])])
        self.assertEqual(self.pairs("[3] Alice VS Bob"), [(["Alice"], ["Bob"])])

    def test_alt_names_in_brackets_become_extra_candidates_but_scores_do_not(self):
        got = self.pairs("Alice (AliceAlt) vs Bob (1-0, 55.5%)")
        self.assertEqual(got[0][0][0], "Alice (AliceAlt)")
        self.assertIn("Alice", got[0][0])
        self.assertIn("AliceAlt", got[0][0])
        self.assertEqual(got[0][1], ["Bob"])                 # '(1-0, 55.5%)' is a score, never an alt

    def test_several_pairings_on_one_line(self):
        got = self.pairs("Alice vs Bob; Carol vs Dan | Erin vs Frank")
        self.assertEqual([(a[0], b[0]) for a, b in got], [("Alice", "Bob"), ("Carol", "Dan"), ("Erin", "Frank")])

    def test_unicode_spaces_around_vs(self):
        self.assertEqual(self.pairs("Alice\u00a0vs\u00a0Bob"), [(["Alice"], ["Bob"])])
        self.assertEqual(self.pairs("Alice\u202fvs\u202fBob"), [(["Alice"], ["Bob"])])


class TestExtractSpecies(unittest.TestCase):
    def test_shapes(self):
        self.assertEqual(extract_species({"species": " Garchomp "}), "Garchomp")
        self.assertEqual(extract_species({"name": "Heatran"}), "Heatran")
        self.assertEqual(extract_species({"species": "", "name": "Landorus-Therian"}), "Landorus-Therian")
        self.assertEqual(extract_species("  Corviknight "), "Corviknight")
        for bad in (None, 5, [], {}, {"species": None}):
            self.assertEqual(extract_species(bad), "")


if __name__ == "__main__":
    unittest.main()
