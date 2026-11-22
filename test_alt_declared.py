"""Tests for self-declared alt nomination (alt_declared, discover_alts 'declared' route, reevaluate_candidates,
and the pass-two wiring in pipeline.py). Fake replay sources and temp DBs only: no network."""

import os
import tempfile
import time
import unittest
from unittest import mock

import discover_alts as da
import pipeline
from alt_declared import clean_values, extract_declared_names
from db import ScoutingDB
from pipeline import run_pipeline
from test_pipeline import _make_mock_replay_log

TARGET = "Sunfire"
DECLARED = "Sunfire arcanine"
DAY = 86400


def signup(text, author=TARGET, post_id="s1", thread="sign", date="2025-08-14T15:32:58Z"):
    return {"post_id": post_id, "thread_id": thread, "author": author, "date": date, "replay_links": [],
            "text_raw": text}


def world(n_games=3, text=f"Username: {DECLARED}\nTimezone: +5.5", name=DECLARED, extra_posts=()):
    """Signup post plus n target-posted replays in n threads/days/opponents where `name` played."""
    posts = [signup(text)] if text else []
    replays = {}
    for i in range(n_games):
        rid = f"smogtours-gen8ou-90{i}"
        posts.append({"post_id": f"p{i}", "thread_id": f"t{i}", "author": TARGET,
                      "date": f"2025-01-0{i + 1}T00:00:00Z", "text_raw": "won ggs",
                      "replay_links": [f"https://replay.pokemonshowdown.com/{rid}"]})
        replays[rid] = {"id": rid, "players": [name, f"opp{i}"], "winner": name,
                        "uploadtime": 1735700000 + i * 2 * DAY}
    posts.extend(extra_posts)
    return posts, replays


def run(posts, replays, *, known=(), removed=(), search=None, stats=None, alias=(), **kw):
    empty = {"strong": {}, "weak": {}}
    with mock.patch.object(da, "discover_auto_alts", return_value=empty):
        return da.discover_alts(
            TARGET, "x.db", posts, list(known), "gen8ou", 0, db_or_rows=replays, removed_ids=list(removed),
            search=search or (lambda *a, **k: {"items": [], "skipped": False, "reason": ""}),
            title_loader=lambda db, t: {}, stats=stats, forum_alias_ids=alias, **kw)


def declared(decisions):
    return [d for d in decisions if d["source"] == "declared"]


class TestExtraction(unittest.TestCase):
    def names(self, text, author=TARGET, known=(TARGET,)):
        return [e["name"] for e in extract_declared_names([signup(text, author=author)], known)]

    def test_labelled_self_declaration_is_found_with_its_post(self):
        found = extract_declared_names([signup(f"Player Name: {DECLARED}\n\nRegion: world")], [TARGET])
        self.assertEqual([(e["name"], e["label"], e["post_id"], e["thread_id"]) for e in found],
                         [(DECLARED, "player name", "s1", "sign")])

    def test_label_variants(self):
        for label in ["Player Name", "playername", "Username", "User name", "Showdown Username", "Showdown name",
                      "Showdown ID", "PS Username", "PS name", "PS ID", "Pokemon Showdown Username",
                      "Pokémon Showdown Name", "IGN", "In-game name", "**Username:**", "- Username"]:
            sep = "" if label.endswith(":**") else ":"
            self.assertEqual(self.names(f"{label}{sep} {DECLARED}"), [DECLARED], label)

    def test_separator_and_markdown_variants(self):
        for line in [f"Username - {DECLARED}", f"Username = {DECLARED}", f"**Username**: {DECLARED}",
                     f"> Username: {DECLARED}", f"• Username: **{DECLARED}**", f"USERNAME:   {DECLARED}  "]:
            self.assertEqual(self.names(line), [DECLARED], line)

    def test_no_label_no_nomination(self):
        for text in [f"I play on {DECLARED}", f"{DECLARED} is my alt", f"Name {DECLARED}", f"My username is {DECLARED}"]:
            self.assertEqual(self.names(text), [], text)

    def test_placeholders_are_dropped(self):
        for v in ["TBD", "tbd", "N/A", "n/a", "none", "same", "same as forum", "-", "?", "??", "unknown", "idk",
                  "Same as above", "will update", ""]:
            self.assertEqual(self.names(f"Player Name: {v}"), [], v)

    def test_long_values_and_prose_are_dropped(self):
        self.assertEqual(self.names("Player Name: " + "x" * 19), [])
        self.assertEqual(self.names("Player Name: " + "x" * 18), ["x" * 18])
        self.assertEqual(self.names("Username: I mostly play on the ladder and sometimes in tours"), [])

    def test_value_must_be_on_the_same_line(self):
        self.assertEqual(self.names("Player Name:\nTiers Played: gen8ou"), [])  # the FaveGacete shape
        self.assertEqual(self.names("Player Name: Tiers Played:"), [])
        self.assertEqual(self.names("Player Name:\n\nFoo Bar"), [])

    def test_label_looking_values_are_dropped(self):
        for v in ["Timezone", "Tiers Played", "Region", "Inactivity", "Username"]:
            self.assertEqual(self.names(f"Player Name: {v}"), [], v)

    def test_quoted_text_is_ignored(self):
        self.assertEqual(self.names(f"[QUOTE=\"Bob\"]Player Name: {DECLARED}[/QUOTE]\nthanks"), [])
        self.assertEqual(self.names(f"Bob said:\nPlayer Name: {DECLARED}\nClick to expand...\nok"), [])

    def test_only_posts_by_the_target_or_known_alts_count(self):
        self.assertEqual(self.names(f"Username: {DECLARED}", author="SomeoneElse"), [])
        self.assertEqual(self.names(f"Username: {DECLARED}", author="Foo", known=(TARGET, "foo")), [DECLARED])
        self.assertEqual(self.names(f"Username: {DECLARED}", author="Foo", known=(TARGET, "foo")), [DECLARED])

    def test_name_equal_to_the_forum_username_declares_nothing(self):
        self.assertEqual(self.names(f"Username: {TARGET}"), [])
        self.assertEqual(self.names("Username: SUNFIRE"), [])

    def test_multiple_names_split_and_are_capped(self):
        self.assertEqual(self.names("Username: Foo Bar / Baz Qux"), ["Foo Bar", "Baz Qux"])
        self.assertEqual(self.names("Username: A1, B2, C3"), ["A1", "B2"])
        self.assertEqual(self.names("Username: Foo Bar (my main)"), ["Foo Bar"])

    def test_newest_post_first_and_one_entry_per_name(self):
        posts = [signup("Username: Old Name", post_id="a", date="2024-01-01T00:00:00Z"),
                 signup("Username: New Name", post_id="b", date="2025-01-01T00:00:00Z"),
                 signup("Username: new name", post_id="c", date="2023-01-01T00:00:00Z")]
        self.assertEqual([e["name"] for e in extract_declared_names(posts, [TARGET])], ["New Name", "Old Name"])

    def test_clean_values_helper(self):
        self.assertEqual(clean_values("Sunfire arcanine."), [DECLARED])
        self.assertEqual(clean_values("[PXL] Foo"), ["Foo"])  # clan tag removed


class TestNominationAndRule(unittest.TestCase):
    def test_signup_nominates_and_the_evidence_rule_applies_it(self):
        posts, replays = world(3)
        ds = declared(run(posts, replays))
        self.assertEqual(len(ds), 1)
        d = ds[0]
        self.assertEqual((d["name"], d["status"], d["source"]), (DECLARED, "applied", "declared"))
        ev = d["evidence"]
        self.assertEqual((ev["games"], ev["days"], ev["threads"], ev["opponents"]), (3, 3, 3, 3))
        self.assertEqual((ev["label"], ev["post_id"], ev["thread_id"]), ("username", "s1", "sign"))

    def test_signup_without_a_label_nominates_nothing(self):
        posts, replays = world(3, text=f"I play as {DECLARED}")
        self.assertEqual(declared(run(posts, replays)), [])

    def test_below_threshold_stays_a_candidate_with_its_counts(self):
        posts, replays = world(2)  # 2 games, 2 threads: below >=3
        d = declared(run(posts, replays))[0]
        self.assertEqual(d["status"], "candidate")
        self.assertEqual(d["evidence"]["reject"], "below_threshold")
        self.assertEqual((d["evidence"]["games"], d["evidence"]["threads"]), (2, 2))

    def test_declaration_with_no_cached_games_is_a_candidate_only(self):
        posts, _ = world(3)
        d = declared(run(posts, {}))[0]
        self.assertEqual((d["status"], d["evidence"]["reject"], d["evidence"]["games"]),
                         ("candidate", "below_threshold", 0))

    def test_each_threshold_is_enforced(self):
        # same day (days < 2)
        posts, replays = world(3)
        for r in replays.values():
            r["uploadtime"] = 1735700000
        self.assertEqual(declared(run(posts, replays))[0]["status"], "candidate")
        # one opponent (opponents < 3)
        posts, replays = world(3)
        for r in replays.values():
            r["players"] = [DECLARED, "same opp"]
        self.assertEqual(declared(run(posts, replays))[0]["status"], "candidate")
        # one thread (threads < 3)
        posts, replays = world(3)
        for p in posts:
            if p["post_id"].startswith("p"):
                p["thread_id"] = "only"
        self.assertEqual(declared(run(posts, replays))[0]["status"], "candidate")

    def test_someone_elses_name_declared_without_evidence_never_applies(self):
        posts, replays = world(3, text="Player Name: Totally Other", name="Totally Other")
        replays = {k: dict(v, players=["Somebody", f"opp{i}"]) for i, (k, v) in enumerate(replays.items())}
        d = declared(run(posts, replays))[0]
        self.assertEqual(d["status"], "candidate")

    def test_round_exclusivity_stays_a_candidate(self):
        posts, replays = world(3)
        replays["smogtours-gen8ou-950"] = {"id": "smogtours-gen8ou-950", "players": [TARGET, "opp0"],
                                           "winner": TARGET, "uploadtime": 1735700000}
        posts.append({"post_id": "x", "thread_id": "t0", "author": TARGET, "date": "2025-01-01T01:00:00Z",
                      "text_raw": "also", "replay_links": ["https://replay.pokemonshowdown.com/smogtours-gen8ou-950"]})
        d = declared(run(posts, replays))[0]
        self.assertEqual((d["status"], d["evidence"]["reject"]), ("candidate", "round_exclusivity"))

    def test_a_name_the_target_is_paired_against_is_never_nominated(self):
        # "Sunfire vs Sunfire arcanine" makes it an opponent: the name guard drops it before any rule runs
        posts, replays = world(3)
        posts.append({"post_id": "c", "thread_id": "t1", "author": "Host", "date": "2025-01-02T00:00:00Z",
                      "text_raw": f"{TARGET} vs {DECLARED}", "replay_links": []})
        self.assertEqual(declared(run(posts, replays)), [])

    def test_showdown_contradiction_blocks_application(self):
        posts, replays = world(3)
        items = [{"id": "g", "players": [DECLARED, TARGET], "uploadtime": 1}]
        d = declared(run(posts, replays, search=lambda *a, **k: {"items": items, "skipped": False, "reason": ""}))[0]
        self.assertEqual((d["status"], d["evidence"]["reject"]), ("candidate", "contradiction"))

    def test_skipped_search_never_blocks_a_passing_candidate(self):
        posts, replays = world(3)
        d = declared(run(posts, replays, search=lambda *a, **k: {"items": [], "skipped": True, "reason": "deadline"}))[0]
        self.assertEqual(d["status"], "applied")
        self.assertEqual(d["evidence"]["search_skipped"], "deadline")

    def test_sticky_removal_wins(self):
        posts, replays = world(3)
        self.assertEqual(declared(run(posts, replays, removed=["sunfirearcanine"])), [])

    def test_already_known_alt_is_not_renominated(self):
        posts, replays = world(3)
        self.assertEqual(declared(run(posts, replays, known=["sunfirearcanine"])), [])

    def test_name_guards_apply(self):
        for bad in ["gen9ou", "Sunfire vs", "round"]:
            posts, replays = world(3, text=f"Username: {bad}", name=bad)
            self.assertEqual(declared(run(posts, replays)), [], bad)

    def test_long_names_never_become_rows(self):
        posts, replays = world(3, text="Username: " + "a" * 19, name="a" * 19)
        self.assertEqual(declared(run(posts, replays)), [])

    def test_post_by_an_applied_alt_counts(self):
        posts, replays = world(3, text=None)
        posts.append(signup(f"Showdown Username: {DECLARED}", author="Foo Alt", post_id="alt1"))
        self.assertEqual(declared(run(posts, replays)), [])  # Foo Alt is not known
        self.assertEqual(len(declared(run(posts, replays, known=["fooalt"]))), 1)

    def test_post_by_a_forum_alias_counts(self):
        posts, replays = world(3, text=None)
        posts.append(signup(f"Username: {DECLARED}", author="Dj Breloominati♬", post_id="dj1"))
        self.assertEqual(declared(run(posts, replays)), [])
        self.assertEqual(len(declared(run(posts, replays, alias=["djbreloominati"]))), 1)

    def test_at_most_three_declared_names_per_run(self):
        posts, replays = world(3, text=None)
        for i in range(5):
            posts.append(signup(f"Username: Name{i}", post_id=f"n{i}", date=f"2025-02-0{i + 1}T00:00:00Z"))
        ds = declared(run(posts, replays))
        self.assertEqual(len(ds), da.MAX_DECLARED_CANDIDATES)
        self.assertEqual([d["name"] for d in ds], ["Name4", "Name3", "Name2"])  # newest first

    def test_declaration_by_a_stranger_is_ignored(self):
        posts, replays = world(3, text=None)
        posts.append(signup(f"Username: {DECLARED}", author="Stranger"))
        self.assertEqual(declared(run(posts, replays)), [])

    def test_stats_out_param_carries_the_shared_budget(self):
        posts, replays = world(3)
        stats = {}
        run(posts, replays, stats=stats)
        self.assertEqual(set(stats), {"budget_start", "budget_end", "searches"})
        self.assertEqual(stats["searches"], 1)
        self.assertEqual(stats["budget_end"] - stats["budget_start"], da.ALT_VERIFY_BUDGET_S)

    def test_other_routes_are_unchanged_when_nothing_is_declared(self):
        posts, replays = world(3, text=None)
        self.assertEqual(run(posts, replays), [])


class TestReevaluate(unittest.TestCase):
    def cand(self, name=DECLARED, **ev):
        evidence = {"reason": "self_declared", "label": "username", "post_id": "s1", "thread_id": "sign",
                    "reject": "below_threshold", "games": 0, **ev}
        return {"name": name, "source": "declared", "status": "candidate", "evidence": evidence}

    def reeval(self, posts, replays, cands, **kw):
        return da.reevaluate_candidates(
            TARGET, cands, posts, kw.pop("known", []), "gen8ou", 0, db_or_rows=replays,
            search=kw.pop("search", lambda *a, **k: {"items": [], "skipped": False, "reason": ""}), **kw)

    def test_applies_once_the_logs_are_cached(self):
        posts, replays = world(3)
        out = self.reeval(posts, replays, [self.cand()])
        self.assertEqual(len(out), 1)
        d = out[0]
        self.assertEqual((d["name"], d["status"], d["source"]), (DECLARED, "applied", "declared"))
        self.assertEqual((d["evidence"]["pass"], d["evidence"]["search_pending"], d["evidence"]["games"]), (2, True, 3))
        self.assertEqual((d["evidence"]["label"], d["evidence"]["post_id"]), ("username", "s1"))
        self.assertEqual(d["search_items"], [])

    def test_still_below_threshold_returns_nothing(self):
        posts, replays = world(2)
        self.assertEqual(self.reeval(posts, replays, [self.cand()]), [])

    def test_hard_reject_is_reported(self):
        posts, replays = world(3)
        posts.append({"post_id": "c", "thread_id": "t1", "author": "Host", "date": "2025-01-02T00:00:00Z",
                      "text_raw": f"{TARGET} vs {DECLARED}", "replay_links": []})
        out = self.reeval(posts, replays, [self.cand()])
        self.assertEqual((out[0]["status"], out[0]["evidence"]["reject"]), ("candidate", "contradiction"))

    def test_removed_and_known_are_skipped(self):
        posts, replays = world(3)
        self.assertEqual(self.reeval(posts, replays, [self.cand()], removed_ids=["sunfirearcanine"]), [])
        self.assertEqual(self.reeval(posts, replays, [self.cand()], known=["sunfirearcanine"]), [])

    def test_exhausted_time_budget_skips_the_search_but_the_local_rule_still_decides(self):
        posts, replays = world(3)
        calls = []
        stats = {"budget_start": time.time() - 100, "budget_end": time.time() - 40, "searches": 0}
        out = self.reeval(posts, replays, [self.cand()], stats=stats,
                          search=lambda *a, **k: calls.append(1) or {"items": []})
        self.assertEqual(calls, [])
        self.assertEqual(out[0]["status"], "applied")

    def test_search_cap_is_shared_with_pass_one(self):
        posts, replays = world(3)
        calls = []
        stats = {"budget_start": time.time(), "budget_end": time.time() + 60, "searches": da.MAX_SEARCHES}
        self.reeval(posts, replays, [self.cand()], stats=stats,
                    search=lambda *a, **k: calls.append(1) or {"items": []})
        self.assertEqual(calls, [])

    def test_search_within_budget_runs_once_and_is_counted(self):
        posts, replays = world(3)
        calls = []
        stats = {"budget_start": time.time(), "budget_end": time.time() + 60, "searches": 1}
        self.reeval(posts, replays, [self.cand()], stats=stats,
                    search=lambda *a, **k: calls.append(1) or {"items": [], "skipped": False, "reason": ""})
        self.assertEqual((len(calls), stats["searches"]), (1, 2))

    def test_search_contradiction_blocks_pass_two_too(self):
        posts, replays = world(3)
        items = [{"id": "g", "players": [DECLARED, TARGET], "uploadtime": 1}]
        out = self.reeval(posts, replays, [self.cand()],
                          search=lambda *a, **k: {"items": items, "skipped": False, "reason": ""})
        self.assertEqual((out[0]["status"], out[0]["evidence"]["reject"]), ("candidate", "contradiction"))

    def test_pipeline_deadline_is_honoured(self):
        posts, replays = world(3)
        calls = []
        self.reeval(posts, replays, [self.cand()], deadline=time.time() - 1,
                    search=lambda *a, **k: calls.append(1) or {"items": []})
        self.assertEqual(calls, [])


PLAYER = "Embery"
FOO = "Foo Bar"


class PassTwoCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = ScoutingDB(os.path.join(self.tmp.name, "t.db"))
        self.db.save_thread("900", "Signups", "/forums/threads/s.900/", 1776000000)
        self.db.save_post(post_id="sign", thread_id="900", author=PLAYER, date="2026-03-01",
                          content=f"Username: {FOO}", replay_links=[], text_raw=f"Username: {FOO}")
        for k in (1, 2, 3):
            self.db.save_thread(f"91{k}", f"Round {k}", f"/forums/threads/r.91{k}/", 1776000000 + k)
            self.db.save_post(
                post_id=f"r{k}", thread_id=f"91{k}", author=PLAYER, date=f"2026-04-0{k}", content="won gg",
                replay_links=[f"https://replay.pokemonshowdown.com/smogtours-gen9ou-91{k}"],
                round_label=f"Round {k}", text_raw="won gg")
        self.fetched = []

    def log_fetcher(self, rid, delay=0.5):
        self.fetched.append(rid)
        k = int(rid[-1])
        return {"log": _make_mock_replay_log(FOO, f"Opp{k}", winner=FOO), "uploadtime": 1776000000 + k * 3 * DAY,
                "formatid": "gen9ou"}

    @staticmethod
    def first_pass(name=FOO):
        """What pass one reports when none of the logs were cached yet."""
        cand = {"name": name, "id": "foobar", "source": "declared", "status": "candidate", "search_items": [],
                "evidence": {"reason": "self_declared", "label": "username", "post_id": "sign", "thread_id": "900",
                             "reject": "below_threshold", "games": 0, "days": 0, "threads": 0, "opponents": 0}}
        return lambda **k: [cand]

    def run_it(self, discoverer, **kw):
        return run_pipeline(player=PLAYER, format_tier="gen9ou", db=self.db, search_fetcher=lambda **k: [],
                            log_fetcher=self.log_fetcher, alt_discoverer=discoverer, auto_confirm=True, **kw)


class TestPassTwoInPipeline(PassTwoCase):
    def test_applies_after_the_logs_are_fetched_and_counts_in_the_same_report(self):
        res = self.run_it(self.first_pass(), bot_alts=True)
        self.assertEqual(len(self.fetched), 3)
        self.assertEqual([(a["name"], a["source"]) for a in res["bot_alts"]], [(FOO, "declared")])
        self.assertEqual(res["bot_alts"][0]["evidence"]["pass"], 2)
        self.assertTrue(res["bot_alts"][0]["evidence"]["search_pending"])
        self.assertEqual(res["stats"]["total_games"], 3)  # the three games count in this very report
        row = self.db.get_bot_alts(PLAYER)[0]
        self.assertEqual((row["alt_name"], row["status"], row["source"]), (FOO, "applied", "declared"))

    def test_without_pass_two_the_same_games_are_unconfirmed(self):
        with mock.patch.object(pipeline, "reevaluate_candidates", return_value=[]):
            res = self.run_it(self.first_pass(), bot_alts=True)
        self.assertEqual(len(self.fetched), 3)  # the logs were fetched, but nobody counts them for the target
        self.assertEqual(res["stats"]["total_games"], 0)

    def test_player_alts_is_never_written(self):
        self.run_it(self.first_pass(), bot_alts=True)
        self.assertEqual([a.lower() for a in self.db.get_player_alts(PLAYER)], [PLAYER.lower()])

    def test_no_pass_two_when_nothing_was_fetched(self):
        for k in (1, 2, 3):
            self.db.save_replay(f"smogtours-gen9ou-91{k}", "gen9ou", 1776000000 + k, [FOO, f"Opp{k}"], FOO,
                                _make_mock_replay_log(FOO, f"Opp{k}", winner=FOO))
        with mock.patch.object(pipeline, "reevaluate_candidates", return_value=[]) as m:
            self.run_it(self.first_pass(), bot_alts=True)
        m.assert_not_called()
        self.assertEqual(self.fetched, [])

    def test_no_pass_two_without_a_declared_below_threshold_candidate(self):
        other = lambda **k: [{"name": "X Y", "id": "xy", "source": "title", "status": "candidate",
                              "search_items": [], "evidence": {"title_posts": 3, "corroborated": 0}}]
        with mock.patch.object(pipeline, "reevaluate_candidates", return_value=[]) as m:
            self.run_it(other, bot_alts=True)
        m.assert_not_called()
        applied = lambda **k: [{"name": FOO, "id": "foobar", "source": "declared", "status": "applied",
                                "search_items": [], "evidence": {"games": 3}}]
        with mock.patch.object(pipeline, "reevaluate_candidates", return_value=[]) as m:
            self.run_it(applied, bot_alts=True)
        m.assert_not_called()

    def test_flag_off_never_runs_pass_two(self):
        with mock.patch.object(pipeline, "reevaluate_candidates", return_value=[]) as m:
            res = self.run_it(self.first_pass(), bot_alts=False)
        m.assert_not_called()
        self.assertNotIn("bot_alts", res)
        self.assertEqual(self.db.get_bot_alts(PLAYER), [])

    def test_dry_run_never_runs_pass_two(self):
        with mock.patch.object(pipeline, "reevaluate_candidates", return_value=[]) as m:
            self.run_it(self.first_pass(), bot_alts=True, dry_run=True)
        m.assert_not_called()

    def test_candidate_row_is_kept_when_pass_two_finds_it_still_below_threshold(self):
        two = lambda **k: [{"name": FOO, "id": "foobar", "source": "declared", "status": "candidate",
                            "search_items": [], "evidence": {"reject": "below_threshold", "games": 0}}]
        # only one of the three linked logs can be fetched -> still below the thresholds after the fetch
        def one_log(rid, delay=0.5):
            return self.log_fetcher(rid) if rid.endswith("1") else {}
        res = run_pipeline(player=PLAYER, format_tier="gen9ou", db=self.db, search_fetcher=lambda **k: [],
                           log_fetcher=one_log, alt_discoverer=two, auto_confirm=True, bot_alts=True)
        self.assertEqual(res["bot_alts"], [])
        self.assertEqual(self.db.get_bot_alts(PLAYER)[0]["status"], "candidate")

    def test_injected_discoverers_are_called_without_the_new_arguments(self):
        seen = {}
        self.run_it(lambda **k: seen.update(k) or [], bot_alts=True)
        self.assertNotIn("stats", seen)
        self.assertNotIn("forum_alias_ids", seen)


class TestSummaryLines(unittest.TestCase):
    def lines(self, rows):
        from summary import _bot_alt_lines
        return _bot_alt_lines({"bot_alts": rows})

    def test_declared_alt_line(self):
        out = self.lines([{"name": DECLARED, "source": "declared", "evidence": {"games": 10}}])
        self.assertEqual(out, [f"Auto-found alts: {DECLARED} (self-declared, 10 games)"])

    def test_pass_two_note(self):
        out = self.lines([{"name": DECLARED, "source": "declared", "evidence": {"games": 3, "search_pending": True}}])
        self.assertIn("Showdown-only games of Sunfire arcanine will be added on the next run.", out[-1])

    def test_other_sources_unchanged(self):
        self.assertEqual(self.lines([{"name": "A", "source": "title", "evidence": {}}]),
                         ['Auto-found alts: A (title "formerly")'])


# Tests must never open the real scout.db (see test_support.py).
from test_support import isolate_default_db  # noqa: E402

setUpModule, tearDownModule = isolate_default_db()


if __name__ == "__main__":
    unittest.main()
