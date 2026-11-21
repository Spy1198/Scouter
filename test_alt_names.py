"""Regression tests: the MazedireguKafaf4 case ('1-0', '55.55%' shown as Scouted Alts)."""

import os
import tempfile
import unittest

from alt_names import is_plausible_alt_name
from auto_alts import is_valid_alt_name
from db import ScoutingDB
from matcher import MatchClassifier, extract_declared_alts, extract_pairings_from_text
from summary import _alt_names

STANDINGS = "MazedireguKafaf4 (1-0, 55.55%) vs SomeOpponent (0-1, 40%)"


class TestPlausible(unittest.TestCase):
    def test_rejects_real_junk(self):
        for bad in ("1-0", "55.55%", "1-0, 55.55%", "2-1", "12345", "100%", "", "  ", None, 5, "a1234567"):
            self.assertFalse(is_plausible_alt_name(bad), bad)

    def test_keeps_real_names(self):
        for good in ("you ember", "padona_nit", "MalloryPS", "Alt2024", "Me Ember", "Mike 2"):
            self.assertTrue(is_plausible_alt_name(good), good)


class TestSources(unittest.TestCase):
    def test_declared_alts_from_standings_line(self):
        self.assertEqual(extract_declared_alts(STANDINGS), [])

    def test_declared_alts_keep_real_pairing_alt(self):
        self.assertEqual(extract_declared_alts("Mallory (MalloryPS) vs Bob"), [("Mallory", "MalloryPS")])

    def test_pairing_candidates_drop_score(self):
        for p1, p2, _ in extract_pairings_from_text(STANDINGS):
            self.assertFalse([c for c in p1 + p2 if "%" in c or c in ("1-0", "0-1")])

    def test_auto_alt_validator(self):
        self.assertFalse(is_valid_alt_name("1-0", "MazedireguKafaf4"))
        self.assertFalse(is_valid_alt_name("55.55%", "MazedireguKafaf4"))
        self.assertTrue(is_valid_alt_name("MalloryPS", "Mallory"))


class TestClassifier(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = ScoutingDB(os.path.join(self.tmp.name, "t.db"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_stored_junk_rows_are_ignored_and_not_displayed(self):
        for junk in ("1-0", "55.55%", "mazediregukafaf4", "real alt"):
            self.db.save_player_alt("MazedireguKafaf4", junk)
        c = MatchClassifier(target_player="MazedireguKafaf4", db=self.db)
        names = set(c.get_scouted_alts().values())
        self.assertEqual(names, {"MazedireguKafaf4", "real alt"})

    def test_add_alt_does_not_persist_junk(self):
        c = MatchClassifier(target_player="MazedireguKafaf4", db=self.db)
        for junk in ("1-0", "55.55%"):
            c.add_alt(junk)
        self.assertEqual(self.db.get_player_alts("MazedireguKafaf4"), [])

    def test_user_alt_junk_rejected(self):
        c = MatchClassifier(target_player="X", user_alts=["1-0", "Good Alt"])
        self.assertEqual(set(c.user_alts.values()), {"Good Alt"})

    def test_summary_hides_junk(self):
        res = {"target_player": "MazedireguKafaf4", "scouted_alts": ["MazedireguKafaf4", "1-0", "55.55%", "ok alt"]}
        self.assertEqual(_alt_names(res), ["ok alt"])


if __name__ == "__main__":
    unittest.main()
