"""Pipeline tests for bot alts. Zero network: every fetcher is a stub.

test_flag_off_identical compares run_pipeline output (flag off / not passed) with
fixtures/golden_flag_off.json, captured from the code as it was BEFORE the bot-alts wiring.
Regenerate it only deliberately: python test_bot_alts_pipeline.py --write-golden (on pre-wiring code).
"""

import json
import os
import sys
import tempfile
import unittest

from db import ScoutingDB
from pipeline import run_pipeline
from test_pipeline import _make_mock_replay_log

GOLDEN_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "golden_flag_off.json")
PLAYER = "Embery"


def seed_db(db: ScoutingDB) -> None:
    """Two forum-linked tournament games for Embery (one under the alt 'Me Ember'), one pairing-only game."""
    games = [
        ("smogtours-gen9ou-900001", "Embery", "Bob", "Embery", 1776000001),
        ("smogtours-gen9ou-900002", "Me Ember", "Carol", "Carol", 1776000002),
    ]
    for rid, p1, p2, winner, ts in games:
        db.save_replay(rid, "gen9ou", ts, [p1, p2], winner,
                       _make_mock_replay_log(p1, p2, winner=winner))
    db.save_thread("999", "OST Round 1", "/forums/threads/ost.999/", 1776000000)
    db.save_post(post_id="post-1", thread_id="999", author="Host", date="2026-04-01",
                 content="Embery vs Bob\nMe Ember vs Carol", replay_links=[], round_label="Round 1",
                 text_raw="Embery vs Bob\nMe Ember vs Carol")
    db.save_post(post_id="post-2", thread_id="999", author="Embery", date="2026-04-02",
                 content="won gg", replay_links=["https://replay.pokemonshowdown.com/smogtours-gen9ou-900001"],
                 round_label="Round 1", text_raw="won gg")
    db.save_post(post_id="post-3", thread_id="999", author="Carol", date="2026-04-02",
                 content="won gg", replay_links=["https://replay.pokemonshowdown.com/smogtours-gen9ou-900002"],
                 round_label="Round 1", text_raw="won gg")


def run_scenarios(**extra):
    """Runs the plain and user-alt scenarios on fresh DBs; returns JSON-safe, key-sorted output."""
    out = {}
    for name, kwargs in (("plain", {}), ("user_alt", {"user_alts": ["Me Ember"]})):
        with tempfile.TemporaryDirectory() as tmp:
            db = ScoutingDB(os.path.join(tmp, "t.db"))
            seed_db(db)
            res = run_pipeline(player=PLAYER, format_tier="gen9ou", db=db,
                               search_fetcher=lambda **kw: [], log_fetcher=lambda *a, **k: {},
                               **kwargs, **extra)
            out[name] = json.loads(json.dumps(res, sort_keys=True, default=str))
    return out


class TestFlagOffIdentical(unittest.TestCase):
    def test_golden_has_content(self):
        with open(GOLDEN_PATH, encoding="utf-8") as f:
            golden = json.load(f)
        self.assertGreater(golden["plain"]["stats"]["total_games"], 0)
        self.assertNotIn("bot_alts", golden["plain"])

    def test_flag_off_identical(self):
        with open(GOLDEN_PATH, encoding="utf-8") as f:
            golden = json.load(f)
        self.assertEqual(run_scenarios(), golden)


def decision(name="Me Ember", source="title", status="applied", items=None, evidence=None):
    return {"name": name, "id": "".join(c for c in name.lower() if c.isalnum()), "source": source,
            "status": status, "evidence": evidence or {"corroborated": 1}, "search_items": items or []}


class BotAltsCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = ScoutingDB(os.path.join(self.tmp.name, "t.db"))
        seed_db(self.db)
        self.search_calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def search(self, **kw):
        self.search_calls.append(kw["player"])
        return []

    def run_it(self, discoverer=None, **kw):
        return run_pipeline(player=PLAYER, format_tier="gen9ou", db=self.db, search_fetcher=self.search,
                            log_fetcher=lambda *a, **k: {}, alt_discoverer=discoverer, **kw)


class TestFlagOffNeverTouchesBotAlts(BotAltsCase):
    def test_discoverer_and_table_untouched(self):
        calls = []
        res = self.run_it(discoverer=lambda **k: calls.append(k) or [], bot_alts=False)
        self.assertEqual(calls, [])
        self.assertNotIn("bot_alts", res)
        self.assertEqual(self.db.get_bot_alts(PLAYER), [])

    def test_stored_applied_row_ignored_when_flag_off(self):
        self.db.upsert_bot_alt(PLAYER, "Me Ember", "meember", "title", "applied")
        res = self.run_it(bot_alts=False)
        self.assertEqual(res["stats"]["total_games"], 1)


class TestFlagOn(BotAltsCase):
    def test_title_alt_applied_without_extra_search(self):
        game = {"id": "smogtours-gen9ou-900002", "players": ["Me Ember", "Carol"], "uploadtime": 1776000002}
        res = self.run_it(discoverer=lambda **k: [decision(items=[game])], bot_alts=True)
        self.assertEqual(res["stats"]["total_games"], 2)
        self.assertEqual([a["name"] for a in res["bot_alts"]], ["Me Ember"])
        self.assertEqual(res["bot_alts"][0]["source"], "title")
        self.assertIn("Me Ember", res["scouted_alts"])
        self.assertNotIn("Me Ember", self.search_calls)  # verification search was reused
        self.assertEqual([r["status"] for r in self.db.get_bot_alts(PLAYER)], ["applied"])

    def test_pairing_source_alt_applied_without_extra_search(self):
        game = {"id": "smogtours-gen9ou-900002", "players": ["Me Ember", "Carol"], "uploadtime": 1776000002}
        res = self.run_it(discoverer=lambda **k: [decision(source="pairing", items=[game])], bot_alts=True)
        self.assertEqual(res["bot_alts"][0]["source"], "pairing")
        self.assertEqual(res["stats"]["total_games"], 2)
        self.assertNotIn("Me Ember", self.search_calls)
        self.assertNotIn("me ember", self.db.get_player_alts(PLAYER))

    def test_never_written_to_player_alts(self):
        self.run_it(discoverer=lambda **k: [decision()], bot_alts=True)
        self.assertNotIn("me ember", self.db.get_player_alts(PLAYER))  # the target itself is always stored

    def test_non_applied_statuses_not_applied_but_recorded(self):
        res = self.run_it(discoverer=lambda **k: [decision(status="pending"), decision("Foo", status="candidate")],
                          bot_alts=True)
        self.assertEqual(res["bot_alts"], [])
        self.assertEqual(res["stats"]["total_games"], 1)
        self.assertEqual(sorted(r["status"] for r in self.db.get_bot_alts(PLAYER)), ["candidate", "pending"])

    def test_stored_applied_alt_reapplied_next_run_and_passed_as_known(self):
        self.db.upsert_bot_alt(PLAYER, "Me Ember", "meember", "title", "applied")
        seen = {}
        res = self.run_it(discoverer=lambda **k: seen.update(k) or [], bot_alts=True)
        self.assertIn("meember", seen["known_alt_ids"])
        self.assertEqual(res["stats"]["total_games"], 2)

    def test_removed_ids_and_deadline_forwarded(self):
        self.db.upsert_bot_alt(PLAYER, "Gone", "gone", "title", "applied")
        self.db.remove_bot_alt(PLAYER, "gone")
        seen = {}
        self.run_it(discoverer=lambda **k: seen.update(k) or [], bot_alts=True, alt_deadline=123.0)
        self.assertEqual((seen["removed_ids"], seen["deadline"]), (["gone"], 123.0))
        self.assertIsInstance(seen["db_or_rows"], ScoutingDB)

    def test_dry_run_reapplies_in_memory_only(self):
        self.db.upsert_bot_alt(PLAYER, "Me Ember", "meember", "title", "applied")
        calls = []
        res = self.run_it(discoverer=lambda **k: calls.append(1) or [decision("New")], bot_alts=True, dry_run=True)
        self.assertEqual(calls, [])
        self.assertEqual([a["name"] for a in res["bot_alts"]], ["Me Ember"])
        self.assertEqual(self.search_calls, [])
        self.assertEqual([r["alt_id"] for r in self.db.get_bot_alts(PLAYER)], ["meember"])

    def test_strong_alt_uses_bounded_search_and_flags_truncation(self):
        from unittest import mock
        fake = {"items": [], "skipped": False, "reason": "", "truncated": True}
        with mock.patch("pipeline.bounded_replay_search", return_value=fake) as bs:
            res = self.run_it(discoverer=lambda **k: [decision("Foo", source="strong")], bot_alts=True,
                              alt_deadline=99.0)
        self.assertEqual(bs.call_args.args[0], "Foo")
        self.assertEqual((bs.call_args.kwargs["deadline"], bs.call_args.kwargs["max_pages"]), (99.0, 3))
        self.assertNotIn("Foo", self.search_calls)  # the unbounded fetcher is never used for bot alts
        self.assertTrue(res["bot_alts"][0]["search_truncated"])

    def test_skipped_search_counts_as_truncated(self):
        from unittest import mock
        fake = {"items": [], "skipped": True, "reason": "deadline", "truncated": False}
        with mock.patch("pipeline.bounded_replay_search", return_value=fake):
            res = self.run_it(discoverer=lambda **k: [decision("Foo", source="strong")], bot_alts=True)
        self.assertTrue(res["bot_alts"][0]["search_truncated"])


if __name__ == "__main__":
    if "--write-golden" in sys.argv:
        with open(GOLDEN_PATH, "w", encoding="utf-8") as f:
            json.dump(run_scenarios(), f, indent=1, sort_keys=True)
        print("wrote", GOLDEN_PATH)
    else:
        unittest.main()
