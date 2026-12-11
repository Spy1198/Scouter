"""Tests for discover_alts policy."""

import test_support  # noqa: F401  (installs the stdin guard: a test must never block on input())
import unittest
from unittest import mock

import discover_alts as da


def strong_info(name, recurrence):
    return {"name": name, "signals": ["A_PERSPECTIVE", "B_PAIRING"],
            "evidence": {"replay_id": "r", "recurrence_count": recurrence}}


def run(auto=None, titles=None, search=None, **kw):
    auto = auto or {"strong": {}, "weak": {}}
    posts = kw.pop("posts", [{"thread_id": "1", "author": "Embery", "text_raw": "Embery vs Bob"}])
    with mock.patch.object(da, "discover_auto_alts", return_value=auto):
        return da.discover_alts(
            "Embery", "x.db", posts, kw.pop("known", ["you ember"]), "gen9ou", 0,
            db_or_rows=kw.pop("db_or_rows", {}),
            search=search or (lambda *a, **k: {"items": [], "skipped": False, "reason": ""}),
            title_loader=lambda db, t: titles or {}, **kw)


def search_with(items, skipped=False, reason=""):
    return lambda *a, **k: {"items": items, "skipped": skipped, "reason": reason}


GAME = {"id": "g1", "players": ["Me Ember", "Bob"], "uploadtime": 1}


class TestStrongSource(unittest.TestCase):
    def test_recurrence_two_applies(self):
        d = run(auto={"strong": {"alt": strong_info("Alt", 2)}, "weak": {}})
        self.assertEqual([(x["id"], x["status"], x["source"]) for x in d], [("alt", "applied", "strong")])

    def test_recurrence_one_not_applied(self):
        d = run(auto={"strong": {"alt": strong_info("Alt", 1)}, "weak": {}})
        self.assertEqual(d[0]["status"], "candidate")


class TestBOnly(unittest.TestCase):
    def test_b_only_never_applies(self):
        d = run(auto={"strong": {}, "weak": {"bb": {"name": "BB", "reason": "B_PAIRING only"}}})
        self.assertEqual([x["status"] for x in d], ["candidate"])

    def test_other_weak_reasons_ignored(self):
        d = run(auto={"strong": {}, "weak": {"aa": {"name": "AA", "reason": "A_PERSPECTIVE only"}}})
        self.assertEqual(d, [])


from test_alt_forum_evidence import REAL, build

BWEAK = {"strong": {}, "weak": {"youember": {"name": "you ember", "reason": "B_PAIRING only"}}}
PUBLIC24 = [{"id": f"gen9ou-{k}", "players": ["you ember", f"Rand{k}"], "uploadtime": 1_700_000_000 + k * 86400}
            for k in range(24)]  # Showdown games that are NOT forum-linked


def run_local(games=REAL, auto=BWEAK, search=None, titles=None, **kw):
    posts, rows = build(games)
    return run(auto=auto, posts=posts, db_or_rows=rows, known=["fesatamubo"], titles=titles,
               search=search or search_with(PUBLIC24), **kw)


class TestBOnlyPromotion(unittest.TestCase):
    def test_real_case_applies_from_cached_forum_links(self):
        d = run_local()
        self.assertEqual([(x["id"], x["status"], x["source"]) for x in d], [("youember", "applied", "pairing")])
        self.assertEqual((d[0]["evidence"]["games"], d[0]["evidence"]["threads"]), (9, 4))
        self.assertEqual(d[0]["search_items"], PUBLIC24)  # secondary search reused by the pipeline

    def test_stranger_in_two_threads_not_applied_and_not_rescued_by_search(self):
        d = run_local(games=[g for g in REAL if g[0] in ("3788326", "3789018")])
        self.assertEqual([x["status"] for x in d], ["candidate"])
        self.assertEqual(d[0]["search_items"], [])

    def test_showdown_games_alone_never_apply(self):
        d = run_local(games=[], search=search_with(PUBLIC24))
        self.assertEqual([x["status"] for x in d], ["candidate"])

    def test_skipped_search_never_blocks(self):
        d = run_local(search=search_with([], skipped=True, reason="deadline"))
        self.assertEqual(d[0]["status"], "applied")
        self.assertEqual(d[0]["evidence"]["search_skipped"], "deadline")

    def test_search_contradiction_blocks(self):
        items = [{"id": "g", "players": ["you ember", "Embery"], "uploadtime": 1}]
        d = run_local(search=search_with(items))
        self.assertEqual((d[0]["status"], d[0]["evidence"]["reject"]), ("candidate", "contradiction"))

    def test_round_exclusivity_rejects_without_search(self):
        calls = []
        d = run_local(games=REAL + [("3789018", "gen9ou-111-tgt", ["Embery", "IOGUHER"], 16)],
                      search=lambda *a, **k: calls.append(1) or {"items": [], "skipped": False})
        self.assertEqual((d[0]["status"], d[0]["evidence"]["reject"], calls), ("candidate", "round_exclusivity", []))

    def test_removed_b_only_not_checked(self):
        d = run_local(removed_ids=["youember"])
        self.assertEqual(d, [])

    def test_failing_b_only_not_searched_and_caps_hold(self):
        calls = []

        def s(name, *a, **k):
            calls.append(name)
            return {"items": [], "skipped": False, "reason": ""}

        weak = {f"b{i}": {"name": f"B{i}", "reason": "B_PAIRING only"} for i in range(5)}
        d = run_local(auto={"strong": {}, "weak": weak}, search=s, titles={"Aaa": 3, "Bbb": 2, "Ccc": 1})
        self.assertEqual(calls, ["Aaa", "Bbb", "Ccc"])  # B-only without local support costs no search
        self.assertEqual(len([x for x in d if x["source"] == "strong"]), 5)
        self.assertTrue(all(x["status"] == "candidate" for x in d if x["source"] == "strong"))

    def test_budget_clock_starts_after_auto_discovery(self):
        t = [0.0]
        seen = {}

        def slow_auto(**kw):
            t[0] += 50.0
            return {"strong": {}, "weak": {}}

        def s(name, *a, **k):
            seen.update(k)
            return {"items": [], "skipped": False, "reason": ""}

        with mock.patch.object(da, "discover_auto_alts", side_effect=slow_auto):
            da.discover_alts("Embery", "x.db", [], [], "gen9ou", db_or_rows={}, search=s,
                             title_loader=lambda d_, t_: {"Me Ember": 1}, now=lambda: t[0])
        self.assertEqual(seen["deadline"], 50.0 + da.ALT_PER_CANDIDATE_S)

    def test_budget_constants(self):
        self.assertEqual((da.ALT_HARD_CAP_S, da.ALT_VERIFY_BUDGET_S, da.ALT_PER_CANDIDATE_S), (60, 60, 25))


class TestTitleLocalRule(unittest.TestCase):
    def test_title_with_local_games_applied_source_title(self):
        d = run_local(auto=None, titles={"you ember": 100})
        self.assertEqual([(x["id"], x["status"], x["source"]) for x in d], [("youember", "applied", "title")])
        self.assertEqual(d[0]["evidence"]["title_posts"], 100)

    def test_title_without_local_games_uses_showdown_path(self):
        d = run_local(games=[], auto=None, titles={"Me Ember": 116}, search=search_with([]))
        self.assertEqual([(x["status"], x["evidence"].get("corroborated")) for x in d], [("candidate", 0)])

    def test_title_that_is_target_opponent_is_dropped_without_search(self):
        calls = []
        posts, rows = build(REAL, extra_posts=[{"thread_id": "3788326", "author": "x", "text_raw": "Embery vs You Ember"}])
        d = run(auto=None, posts=posts, db_or_rows=rows, known=["fesatamubo"], titles={"you ember": 5},
                search=lambda *a, **k: calls.append(1) or {"items": [GAME], "skipped": False})
        self.assertEqual((d, calls), ([], []))  # is_valid_alt_name already rejects the target's opponent


class TestTitleSource(unittest.TestCase):
    def test_corroborated_applies_and_carries_search_items(self):
        d = run(titles={"Me Ember": 114}, search=search_with([GAME]))
        self.assertEqual(d[0]["status"], "applied")
        self.assertEqual(d[0]["source"], "title")
        self.assertEqual(d[0]["search_items"], [GAME])

    def test_uncorroborated_not_applied(self):
        d = run(titles={"Me Ember": 5}, search=search_with([{"id": "g", "players": ["Me Ember", "Zed"]}]))
        self.assertEqual(d[0]["status"], "candidate")

    def test_zero_games_not_applied(self):
        d = run(titles={"Me Ember": 5}, search=search_with([]))
        self.assertEqual(d[0]["status"], "candidate")

    def test_skipped_search_is_pending(self):
        d = run(titles={"Me Ember": 5}, search=search_with([], skipped=True, reason="deadline"))
        self.assertEqual((d[0]["status"], d[0]["evidence"]["skipped"]), ("pending", "deadline"))

    def test_removed_alt_never_reapplied(self):
        d = run(titles={"Me Ember": 5}, search=search_with([GAME]), removed_ids=["meember"])
        self.assertEqual(d, [])

    def test_known_alt_title_skipped(self):
        d = run(titles={"you ember": 5}, search=search_with([GAME]))
        self.assertEqual(d, [])

    def test_opponent_name_title_rejected_without_search(self):
        calls = []
        d = run(titles={"Bob": 5}, search=lambda *a, **k: calls.append(1) or {"items": [], "skipped": False})
        self.assertEqual((d, calls), ([], []))

    def test_max_three_title_searches(self):
        calls = []

        def s(*a, **k):
            calls.append(a[0])
            return {"items": [], "skipped": False, "reason": ""}

        run(titles={"Aaa": 4, "Bbb": 3, "Ccc": 2, "Ddd": 1}, search=s)
        self.assertEqual(calls, ["Aaa", "Bbb", "Ccc"])

    def test_deadline_passed_to_search_is_capped_by_budget(self):
        seen = {}

        def s(*a, **k):
            seen.update(k)
            return {"items": [], "skipped": False, "reason": ""}

        run(titles={"Me Ember": 1}, search=s, deadline=10_000, now=lambda: 100.0)
        self.assertEqual(seen["deadline"], 100.0 + da.ALT_PER_CANDIDATE_S)

    def test_loader_failure_is_nonfatal(self):
        with mock.patch.object(da, "discover_auto_alts", return_value={"strong": {}, "weak": {}}):
            d = da.discover_alts("Embery", "x.db", [], [], "gen9ou", db_or_rows={},
                                 title_loader=mock.Mock(side_effect=OSError("db")))
        self.assertEqual(d, [])


class TestReplaySourceGuard(unittest.TestCase):
    def call(self, src):
        return da.discover_alts("Embery", "x.db", [], [], "gen9ou", db_or_rows=src,
                                title_loader=lambda d, t: {})

    def test_path_string_raises(self):
        with self.assertRaisesRegex(TypeError, "not str"):
            self.call("scout.db")

    def test_pathlike_and_bytes_raise(self):
        import pathlib
        for bad in (pathlib.Path("scout.db"), b"scout.db"):
            with self.assertRaises(TypeError):
                self.call(bad)

    def test_none_and_unsupported_raise(self):
        for bad in (None, 42, object()):
            with self.assertRaises(TypeError):
                self.call(bad)

    def test_omitted_source_raises(self):
        with self.assertRaises(TypeError):
            da.discover_alts("Embery", "x.db", [], [], "gen9ou", title_loader=lambda d, t: {})

    def test_valid_sources_accepted(self):
        import sqlite3
        from unittest import mock as m
        for ok in ({}, [], (), m.Mock(get_replay=lambda r: None), sqlite3.connect(":memory:")):
            self.assertEqual(self.call(ok), [])


if __name__ == "__main__":
    unittest.main()


class TestFormerNameFromTitle(unittest.TestCase):
    """A renamed account: Smogon shows "formerly X" on the player's own posts."""
    PAIRED = {"strong": {}, "weak": {"eeluwis8": {"name": "eelu wis 8", "reason": "B_PAIRING only"}}}

    def test_a_former_name_that_played_a_paired_opponent_is_applied(self):
        d = run(auto=self.PAIRED, titles={"Eelu Wis 8": 249}, search=search_with([]))
        self.assertEqual([(x["id"], x["status"], x["source"], x["evidence"]["reason"]) for x in d],
                         [("eeluwis8", "applied", "title", "title+pairing")])
        self.assertNotIn("reject", d[0]["evidence"])

    def test_a_title_on_few_posts_is_not_enough(self):
        d = run(auto=self.PAIRED, titles={"Eelu Wis 8": 4}, search=search_with([]))
        self.assertEqual([(x["id"], x["status"]) for x in d], [("eeluwis8", "candidate")])

    def test_a_former_name_never_seen_against_a_paired_opponent_is_not_applied(self):
        d = run(auto=None, titles={"Eelu Wis 8": 249}, search=search_with([]))
        self.assertEqual([(x["id"], x["status"]) for x in d], [("eeluwis8", "candidate")])

    def test_pairing_only_names_are_taken_in_order_ignoring_case(self):
        weak = {n.lower(): {"name": n, "reason": "B_PAIRING only"} for n in ("Zed", "Yuri", "Xan", "abe")}
        d = run(auto={"strong": {}, "weak": weak})
        self.assertEqual([x["name"] for x in d], ["abe", "Xan", "Yuri", "Zed"])
