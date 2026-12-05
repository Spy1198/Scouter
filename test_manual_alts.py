"""Manual alts (/scout and /teams `alts`, scout-cli --alt): validation, argv, cache key, labels, one run only."""
import test_support  # noqa: F401  (stdin guard)
import os
import tempfile
import unittest
from datetime import date

from db import ScoutingDB
from result_cache import ResultCache
from scout_runner import build_argv
from test_alt_precision import TARGET, run, seed
from test_pipeline import _make_mock_replay_log
from validation import ValidationError, validate_request


def request(**kw):
    return validate_request("Alice", "gen9ou", "2026-01-01", today=date(2026, 2, 1), **kw)


class Request(unittest.TestCase):
    def test_comma_separated_names_without_duplicates_or_the_player(self):
        self.assertEqual(request(alts=" you ember, YOU EMBER ,alice, Bob,,").alts, ("you ember", "Bob"))
        self.assertEqual(request().alts, ())
        for bad in ("-x", "a;b", "1-0", ",".join(f"name{i}" for i in range(11))):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                request(alts=bad)

    def test_each_alt_reaches_scout_py(self):
        argv = build_argv(request(alts="you ember,Bob"), "j.json", "cached")
        self.assertEqual([a for a in argv if a.startswith("--alt=")], ["--alt=you ember", "--alt=Bob"])
        self.assertFalse([a for a in build_argv(request(), "j.json", "cached") if a.startswith("--alt")])

    def test_the_cache_key_changes_with_the_alts(self):
        key = ResultCache.key
        self.assertNotEqual(key(request()), key(request(alts="Bob")))
        self.assertNotEqual(key(request(alts="Bob")), key(request(alts="Bob,Carol")))
        self.assertEqual(key(request(alts="Carol,Bob")), key(request(alts="bob,carol")))
        self.assertEqual(key(request()), '["alice", "gen9ou", "2026-01-01"]')       # older entries stay valid


class Pipeline(unittest.TestCase):
    def test_manual_alt_counts_is_labelled_and_is_not_stored(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = ScoutingDB(os.path.join(tmp, "t.db"))
            seed(db)
            db.save_replay("smogtours-gen8ou-9", "gen8ou", 1776000009, ["Newname", "Bob"], "Newname",
                           _make_mock_replay_log("Newname", "Bob", winner="Newname"))
            before = set(db.get_player_alts(TARGET))
            res = run(db, user_alts=["SorRel", "Newname"])           # SorRel is another scouted player
            why = {m["player"]: m["why_it_counts"] for m in res["confirmed"]}
            self.assertTrue(why["SorRel"].startswith("manual alt SorRel"))
            self.assertTrue(why["Newname"].startswith("manual alt Newname"))
            self.assertEqual(set(db.get_player_alts(TARGET)) - before - {TARGET.lower()}, set())
            self.assertNotIn("Newname", {m["player"] for m in run(db)["confirmed"]})


if __name__ == "__main__":
    unittest.main()
