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
from matcher import to_id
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
    extra.setdefault("auto_confirm", True)  # never reach the "Fetch missing replay logs?" prompt
    for name, kwargs in (("plain", {}), ("user_alt", {"user_alts": ["Me Ember"]})):
        with tempfile.TemporaryDirectory() as tmp:
            db = ScoutingDB(os.path.join(tmp, "t.db"))
            seed_db(db)
            res = run_pipeline(player=PLAYER, format_tier="gen9ou", db=db,
                               search_fetcher=lambda **kw: [], log_fetcher=lambda *a, **k: {},
                               **kwargs, **extra)
            for key in ("alt_report", "blocked_alts", "alt_conflicts"):  # additive reporting keys (alt-precision), not part of the golden
                res.pop(key, None)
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
        kw.setdefault("auto_confirm", True)  # never reach the "Fetch missing replay logs?" prompt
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


R10_RID = "gen9ou-2700088097-sf62gyxxqhpyq3uxfb2t1l54a5yhpr7pw"


class TestForumAlias(BotAltsCase):
    """Round 10 shape: the opponent posts the replay; the pairing names the player's forum alias."""

    def setUp(self):
        super().setUp()
        self.db.save_thread("1000", "OU Fall Seasonal - Round 10", "/forums/threads/r10.1000/", 1776000100)
        self.db.save_post(post_id="r10-1", thread_id="1000", author="TPP", date="2026-10-12",
                          content="Zed Alias vs Silezijor", replay_links=[], round_label="Round 10",
                          text_raw="Zed Alias vs Silezijor")
        self.db.save_post(post_id="r10-2", thread_id="1000", author="Silezijor", date="2026-10-13",
                          content="replays", replay_links=[f"https://replay.pokemonshowdown.com/{R10_RID}"],
                          round_label="Round 10", text_raw="replays")
        self.db.upsert_bot_alt(PLAYER, "Zed Alias", "zedalias", "title", "pending", {"title_posts": 116})
        self.fetched = []

    def go(self, **kw):
        return run_pipeline(player=PLAYER, format_tier="gen9ou", db=self.db, search_fetcher=self.search,
                            log_fetcher=lambda rid, **k: self.fetched.append(rid) or {},
                            alt_discoverer=lambda **k: [], auto_confirm=True, **kw)

    def test_flag_on_fetches_opponent_authored_replay(self):
        self.go(bot_alts=True)
        self.assertIn(R10_RID, self.fetched)

    def test_flag_off_does_not(self):
        self.go(bot_alts=False)
        self.assertNotIn(R10_RID, self.fetched)

    def test_alias_is_never_a_showdown_name_or_player_alt(self):
        res = self.go(bot_alts=True)
        self.assertNotIn("zedalias", {to_id(a) for a in res["scouted_alts"]})
        self.assertNotIn("Zed Alias", self.search_calls)
        self.assertNotIn("zed alias", self.db.get_player_alts(PLAYER))
        self.assertEqual([r["status"] for r in self.db.get_bot_alts(PLAYER)], ["pending"])

    def test_removed_alias_is_not_used(self):
        self.db.remove_bot_alt(PLAYER, "zedalias")
        self.go(bot_alts=True)
        self.assertNotIn(R10_RID, self.fetched)

    def test_cached_opponent_replay_becomes_forum_linked_only_with_flag_on(self):
        rid = "smogtours-gen9ou-987582"
        self.db.save_replay(rid, "gen9ou", 1776000200, ["Rollingmooncrest2", "Embery"], "Embery",
                            _make_mock_replay_log("Rollingmooncrest2", "Embery", winner="Embery"))
        self.db.save_post(post_id="r10-3", thread_id="1000", author="Rolling Mooncrest", date="2026-11-01",
                          content="g", replay_links=[f"https://replay.pokemonshowdown.com/{rid}"],
                          round_label="Round 10", text_raw="g")
        self.db.save_post(post_id="r10-4", thread_id="1000", author="TPP", date="2026-10-12",
                          content="Zed Alias vs Rolling Mooncrest", replay_links=[], round_label="Round 10",
                          text_raw="Zed Alias vs Rolling Mooncrest")

        def source(res):
            return [m.get("source") for m in res["confirmed"] if str(m.get("replay_id", "")).endswith("987582")]

        off, on = self.go(bot_alts=False), self.go(bot_alts=True)
        self.assertNotEqual(source(off), source(on))
        self.assertIn(source(on)[0], ("forum", "both"))


class TestProbableAltHintPipeline(BotAltsCase):
    def test_hint_only_with_flag_and_only_in_reason_text(self):
        self.db.save_thread("2000", "TLT X - Week 1", "/forums/threads/tlt.2000/", 1776000100)
        self.db.save_post(post_id="t-1", thread_id="2000", author="qehol", date="2026-10-20", content="Me Ember vs junowoc",
                          replay_links=[], round_label="Bracket", text_raw="Zed Alias vs junowoc")
        self.db.save_post(post_id="t-2", thread_id="2000", author="Embery", date="2026-10-24", content="sorry",
                          replay_links=["https://replay.pokemonshowdown.com/smogtours-gen9ou-984081"],
                          round_label="Week 1", text_raw="sorry")
        self.db.save_replay("smogtours-gen9ou-984081", "gen9ou", 1776000300, ["uuriw k jod", "junowoc"],
                            "junowoc", _make_mock_replay_log("uuriw k jod", "junowoc", winner="junowoc"))
        self.db.upsert_bot_alt(PLAYER, "Zed Alias", "zedalias", "title", "pending")
        # paired under its own name elsewhere, so the forum pairing rule does not count it and the hint remains
        self.db.save_post(post_id="e-1", thread_id="3000", author="Host", date="2026-10-01", content="uuriw k jod vs x",
                          replay_links=[], round_label="Week 1", text_raw="uuriw k jod vs Xavier")
        off = run_pipeline(player=PLAYER, format_tier="gen9ou", db=self.db, search_fetcher=self.search,
                           log_fetcher=lambda *a, **k: {}, auto_confirm=True)
        on = run_pipeline(player=PLAYER, format_tier="gen9ou", db=self.db, search_fetcher=self.search,
                          log_fetcher=lambda *a, **k: {}, bot_alts=True, alt_discoverer=lambda **k: [],
                          auto_confirm=True)
        reasons = lambda res: [m["why_not_counted"] for m in res["unconfirmed"] if "uuriwkjod" in
                               "".join(to_id(p) for p in m.get("players", []))]
        self.assertTrue(reasons(off) and all("Probable alt" not in r for r in reasons(off)))
        self.assertTrue(any("Probable alt: uuriw k jod (forum pairing evidence, 1 thread)" in r for r in reasons(on)))
        self.assertEqual([r["status"] for r in self.db.get_bot_alts(PLAYER)], ["pending"])  # nothing applied
        self.assertNotIn("uuriw k jod", self.db.get_player_alts(PLAYER))


# Tests must never open the real scout.db (see test_support.py).
import test_support  # noqa: E402,F401  (installs the stdin guard)
from test_support import isolate_default_db  # noqa: E402

setUpModule, tearDownModule = isolate_default_db()


if __name__ == "__main__":
    if "--write-golden" in sys.argv:
        with open(GOLDEN_PATH, "w", encoding="utf-8") as f:
            json.dump(run_scenarios(), f, indent=1, sort_keys=True)
        print("wrote", GOLDEN_PATH)
    else:
        unittest.main()
