"""Alt precision: evidence for contextual alts is the replay's own pairing line, only the target vouches (no
transitive merging), other scouted players and --exclude-alt names are never merged, and the result says how many
games each alt contributed and how it was attached. No network, temp DBs only."""

import test_support  # noqa: F401  (installs the stdin guard)
import io
import json
import os
import tempfile
import unittest

import scout
import scout_cli
from alt_report import alt_games_lines
from db import ScoutingDB
from matcher import MatchClassifier, local_replay_header
from pipeline import build_alt_report, run_pipeline
from scout_runner import build_argv
from test_matcher import _make_parsed_replay
from test_pipeline import _make_mock_replay_log
from test_scout_runner import make_request

URL = "https://replay.pokemonshowdown.com/"
TARGET = "Sikodulu Rih"

ROUNDUP = (
    "Week One Replays\n\n"
    "DDD vs LLR: 6-6[DDD] LB vs Aesol [LLR]\n\n" + URL + "gen8ou-100\n\n"
    "[DDD] Iekevik vs YoloLofa [LLR]\n\n" + URL + "gen8ou-101\n" + URL + "gen8ou-102\n\n"
    "[DDD] S0rrel vs Toladuvap [LLR]\n\n" + URL + "gen8ou-103\n"
    "[DDD] Sikodulu Rih vs Foo [LLR]\n\n" + URL + "gen8ou-104\n"
)
ROUNDUP_REPLAYS = {
    "gen8ou-100": ("lokeropapobom", "Aesol"),
    "gen8ou-101": ("Iekevik", "YoloLofa"),
    "gen8ou-102": ("Iekevik", "YoloLofa"),
    "gen8ou-103": ("SorRel", "Toladuvap"),
    "gen8ou-104": ("sfan_alt", "Foo"),
}


def post(text, author=TARGET, pid="post-1", tid="t1"):
    links = [URL + r for r in ROUNDUP_REPLAYS if URL + r in text] if text is ROUNDUP else []
    return {"post_id": pid, "thread_id": tid, "thread_title": "League I - Replays", "author": author,
            "content": text, "text_raw": text, "replay_links": links, "round_label": "Week 1"}


def provider():
    return {rid: _make_parsed_replay(rid, p1, p2, winner=p1, formatid="gen8ou")
            for rid, (p1, p2) in ROUNDUP_REPLAYS.items()}


class TestLocalHeader(unittest.TestCase):
    def test_links_of_one_matchup_share_the_header(self):
        h1, n, nh = local_replay_header(ROUNDUP, "gen8ou-101")
        h2, _, _ = local_replay_header(ROUNDUP, "gen8ou-102")
        self.assertEqual(h1, "[DDD] Iekevik vs YoloLofa [LLR]")
        self.assertEqual(h1, h2)
        self.assertEqual((n, nh), (5, 4))

    def test_no_header_and_empty(self):
        self.assertEqual(local_replay_header(URL + "gen8ou-1", "gen8ou-1"), ("", 1, 0))
        self.assertEqual(local_replay_header("", "x"), ("", 0, 0))


class TestRoundupPost(unittest.TestCase):
    def test_teammates_in_a_roundup_are_not_alts_but_the_targets_own_line_is(self):
        c = MatchClassifier(TARGET)
        c.process_forum_posts([post(ROUNDUP)], log_provider=provider())
        alts = c.get_scouted_alts()
        self.assertEqual(sorted(alts), ["sfanalt", "sikodulurih"])  # only the line naming Sikodulu Rih
        origin = c.alt_origin["sfanalt"]
        self.assertEqual((origin["rule"], origin["post_id"], origin["replay_id"]), ("declared opponent", "post-1", "gen8ou-104"))
        self.assertEqual([m["replay_id"] for m in c.get_confirmed_matches()], ["gen8ou-104"])

    def test_single_matchup_post_still_attaches(self):
        text = "Won in finals vs Mallory gg!\n" + URL + "smogtours-gen9ou-1"
        p = {"post_id": "p", "thread_id": "t", "author": "SibZihafuJameza", "content": text,
             "replay_links": [URL + "smogtours-gen9ou-1"]}
        c = MatchClassifier("SibZihafuJameza")
        c.process_forum_posts([p], log_provider={"smogtours-gen9ou-1": _make_parsed_replay(
            "smogtours-gen9ou-1", "padona_nit", "Mallory", "padona_nit")})
        self.assertIn("padonanit", c.get_scouted_alts())
        self.assertEqual(c.alt_origin["padonanit"]["rule"], "vs line")


class TestNoTransitiveVouching(unittest.TestCase):
    def test_an_inferred_alt_cannot_vouch_for_more_alts(self):
        text = "my game vs Foo\n" + URL + "g-1"
        rep = {"g-1": _make_parsed_replay("g-1", "third_acct", "Foo", "third_acct", formatid="gen8ou")}
        p = {"post_id": "p", "thread_id": "t", "author": "Iekevik", "content": text, "replay_links": [URL + "g-1"]}
        c = MatchClassifier(TARGET, known_alts=["Iekevik"])  # Iekevik is a (stored/inferred) alt, not an anchor
        c.process_forum_posts([p], log_provider=rep)
        self.assertNotIn("thirdacct", c.get_scouted_alts())
        p["author"] = TARGET
        c2 = MatchClassifier(TARGET)
        c2.process_forum_posts([p], log_provider=rep)
        self.assertIn("thirdacct", c2.get_scouted_alts())

    def test_stored_alt_does_not_vouch(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = ScoutingDB(os.path.join(tmp, "t.db"))
            db.save_player_alt(TARGET, "Iekevik")
            c = MatchClassifier(TARGET, db=db)
            self.assertFalse(c.is_forum_target("Iekevik"))
            self.assertTrue(c.is_target_player("Iekevik"))  # but its own games still count
            self.assertTrue(c.is_forum_target(TARGET))


class TestProtectedAndExcluded(unittest.TestCase):
    def test_protected_and_excluded_names_are_never_attached(self):
        text = "my game vs Foo\n" + URL + "g-1"
        rep = {"g-1": _make_parsed_replay("g-1", "SorRel", "Foo", "SorRel", formatid="gen8ou")}
        p = {"post_id": "p", "thread_id": "t", "author": TARGET, "content": text, "replay_links": [URL + "g-1"]}
        for kw, why in (({"protected_ids": ["sorrel"]}, "another scouted player"),
                        ({"exclude_ids": ["SorRel"]}, "excluded (--exclude-alt)")):
            c = MatchClassifier(TARGET, **kw)
            c.process_forum_posts([p], log_provider=rep)
            self.assertNotIn("sorrel", c.get_scouted_alts())
            self.assertEqual(c.get_confirmed_matches(), [])
            self.assertEqual(c.blocked["sorrel"], why)

    def test_user_alt_overrides_protection_but_not_exclude(self):
        self.assertIn("sorrel", MatchClassifier(TARGET, user_alts=["SorRel"], protected_ids=["sorrel"]).get_scouted_alts())
        self.assertNotIn("sorrel", MatchClassifier(TARGET, user_alts=["SorRel"], exclude_ids=["sorrel"]).get_scouted_alts())

    def test_known_alts_and_forum_identity_respect_the_block(self):
        c = MatchClassifier(TARGET, known_alts=["Good", "Kamormorl"], protected_ids=["kamormorl"], exclude_ids=["x"])
        c.link_forum_identity("Tgt", "x")
        self.assertEqual(sorted(c.get_scouted_alts()), ["good", "sikodulurih"])


def seed(db):
    """Sikodulu Rih stored with a real alt, a teammate (a separate scouted player) and an excluded name."""
    for alt in ("Realalt", "SorRel", "Kamormorl", "Cordimorla", "Activity win"):
        db.save_player_alt(TARGET, alt)
    db.save_player_alt("SorRel", "SorRel")
    db.save_player_alt("Kamormorl", "Kamormorl")
    db.save_player_alt("Kamormorl", "Cordimorla")
    games = [("smogtours-gen8ou-1", "Realalt", "Bob"), ("smogtours-gen8ou-2", "Sikodulu Rih", "Bob"),
             ("smogtours-gen8ou-3", "SorRel", "Bob"), ("smogtours-gen8ou-4", "Kamormorl", "Bob"),
             ("smogtours-gen8ou-5", "Cordimorla", "Bob")]
    for i, (rid, p1, p2) in enumerate(games):
        db.save_replay(rid, "gen8ou", 1776000000 + i, [p1, p2], p1, _make_mock_replay_log(p1, p2, winner=p1))


def run(db, **kw):
    return run_pipeline(player=TARGET, format_tier="gen8ou", db=db, auto_confirm=True,
                        search_fetcher=lambda **k: db.find_cached_replays_for_players(
                            {"".join(c for c in k["player"].lower() if c.isalnum())}, "gen8ou", 0),
                        log_fetcher=lambda *a, **k: {}, **kw)


class TestPipeline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = ScoutingDB(os.path.join(self.tmp.name, "t.db"))
        seed(self.db)

    def games(self, res):
        return {r["id"]: r["games"] for r in res["alt_report"]}

    def test_other_scouted_players_are_not_merged(self):
        self.assertEqual(self.db.get_other_scouted_ids(TARGET), {"sorrel", "kamormorl", "cordimorla"})
        res = run(self.db)
        self.assertEqual(self.games(res), {"sikodulurih": 1, "realalt": 1, "activitywin": 0})
        self.assertEqual(res["stats"]["total_games"], 2)
        self.assertEqual({b["id"]: b["reason"] for b in res["blocked_alts"]},
                         {k: "another scouted player" for k in ("sorrel", "kamormorl", "cordimorla")})
        self.assertTrue({"sorrel", "kamormorl", "cordimorla"} <= set(self.db.get_player_alts(TARGET)))  # rows are kept

    def test_exclude_alt_skips_for_this_run_only(self):
        res = run(self.db, exclude_alts=["Activity Win", "realalt"])
        self.assertEqual(self.games(res), {"sikodulurih": 1})
        reasons = {b["id"]: b["reason"] for b in res["blocked_alts"]}
        self.assertEqual(reasons["realalt"], "excluded (--exclude-alt)")
        self.assertIn("realalt", {a.lower() for a in self.db.get_player_alts(TARGET)})
        self.assertEqual(self.games(run(self.db))["realalt"], 1)  # next run without the flag: back

    def test_user_alt_overrides_protection(self):
        res = run(self.db, user_alts=["SorRel"])
        self.assertEqual(self.games(res)["sorrel"], 1)
        self.assertNotIn("sorrel", {b["id"] for b in res["blocked_alts"]})

    def test_report_says_how_each_alt_was_attached(self):
        res = run(self.db)
        origin = {r["id"]: r["origin"]["rule"] for r in res["alt_report"]}
        self.assertEqual(origin["realalt"], "stored (player_alts)")
        self.assertEqual(res["alt_report"][0]["id"], "sikodulurih")  # target first
        text = "\n".join(alt_games_lines(res))
        self.assertIn("realalt: 1 games, 1-0-0  [stored (player_alts)]", text)
        self.assertIn("not merged: sorrel (another scouted player)", text)

    def test_alt_found_this_run_keeps_its_rule_not_stored(self):
        """A rule-found alt is saved to player_alts; the final classifier reloads it but must report the rule."""
        db = ScoutingDB(os.path.join(self.tmp.name, "t2.db"))
        text = "Sikodulu Rih vs Bob\n" + URL + "smogtours-gen8ou-9"
        db.save_replay("smogtours-gen8ou-9", "gen8ou", 1776000009, ["newalt", "Bob"], "newalt",
                       _make_mock_replay_log("newalt", "Bob", winner="newalt"))
        db.save_post(post_id="post-9", thread_id="t9", author=TARGET, date="2026-04-01", content=text,
                     replay_links=[URL + "smogtours-gen8ou-9"], round_label="R1", text_raw=text)
        res = run(db)
        row = next(r for r in res["alt_report"] if r["id"] == "newalt")
        self.assertEqual((row["games"], row["origin"]["rule"], row["origin"]["post_id"], row["origin"]["replay_id"]),
                         (1, "declared opponent", "post-9", "smogtours-gen8ou-9"))
        self.assertIn("newalt", {a.lower() for a in db.get_player_alts(TARGET)})  # persisted, still reported by rule

    def test_ignore_stored_alts_rebuilds_from_evidence_and_keeps_rows(self):
        res = run(self.db, ignore_stored_alts=True)
        self.assertEqual(self.games(res), {"sikodulurih": 1})
        self.assertEqual(res["blocked_alts"], [])
        self.assertTrue({"realalt", "activity win"} <= set(self.db.get_player_alts(TARGET)))
        self.assertIn("realalt", self.games(run(self.db)))  # without the flag the rows are used again

    def test_other_names_group_and_clan_tags_fold(self):
        confirmed = [{"player": "Realalt ☬", "result": "WIN"}, {"player": "REALALT", "result": "LOSS"},
                     {"player": "stranger", "result": "WIN"}]
        rep = build_alt_report({"sikodulurih": "Sikodulu Rih", "realalt": "Realalt"}, confirmed, {}, "sikodulurih")
        self.assertEqual([(r["name"], r["games"]) for r in rep], [("Sikodulu Rih", 0), ("Realalt", 2), ("(other names)", 1)])
        self.assertEqual((rep[1]["wins"], rep[1]["losses"]), (1, 1))


class TestPlumbing(unittest.TestCase):
    def test_build_argv_passes_each_excluded_name(self):
        argv = build_argv(make_request(), "/tmp/j.json", "cold", python="PY", exclude_alts=["kamormorl", "Activity win"])
        self.assertIn("--exclude-alt=kamormorl", argv)
        self.assertIn("--exclude-alt=Activity win", argv)
        self.assertFalse([a for a in build_argv(make_request(), "/tmp/j.json", "cold") if "exclude" in a or "stored" in a])
        self.assertIn("--ignore-stored-alts", build_argv(make_request(), "/tmp/j.json", "cold", ignore_stored_alts=True))

    def test_scout_py_accepts_repeatable_comma_separated_flag(self):
        import sys
        old = sys.argv
        sys.argv = ["scout.py", "--player=X", "--exclude-alt=a,b", "--exclude-alt", "c"]
        try:
            args = scout.parse_args()
        finally:
            sys.argv = old
        self.assertEqual(args.exclude_alt, ["a,b", "c"])
        self.assertEqual(scout.parse_args.__module__, "scout")

    def test_scout_cli_forwards_excludes_to_the_runner(self):
        from test_scout_cli import CliCase, FakeRunner, res

        class T(CliCase):
            def runTest(self):
                pass
        t = T()
        t.setUp()
        try:
            runner = FakeRunner([res([], games=3)])
            t.run_cli(runner, "--exclude-alt", "kamormorl,cordimorla", "--exclude-alt", "Activity win",
                      "--ignore-stored-alts")
            self.assertEqual(runner.calls[0]["exclude_alts"], ["kamormorl", "cordimorla", "Activity win"])
            self.assertTrue(runner.calls[0]["ignore_stored_alts"])
            runner2 = FakeRunner([res([], games=3)])
            t.run_cli(runner2)
            self.assertNotIn("exclude_alts", runner2.calls[0])
            self.assertNotIn("ignore_stored_alts", runner2.calls[0])
        finally:
            t.tmp.cleanup()

    def test_final_report_lists_alt_games(self):
        from test_scout_cli import CliCase, FakeRunner, res

        class T(CliCase):
            def runTest(self):
                pass
        t = T()
        t.setUp()
        try:
            r = res([], games=3)
            r.results["alt_report"] = [{"name": "Realalt", "id": "realalt", "games": 3, "wins": 2, "losses": 1, "ties": 0,
                                        "origin": {"rule": "vs line", "post_id": "post-9"}}]
            r.results["blocked_alts"] = [{"id": "sorrel", "name": "sorrel", "reason": "another scouted player"}]
            _, text = t.run_cli(FakeRunner([r]))
            self.assertIn("Realalt: 3 games, 2-1-0  [vs line, post post-9]", text)
            self.assertIn("not merged: sorrel (another scouted player)", text)
        finally:
            t.tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
