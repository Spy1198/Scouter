"""Tests for discover_alts policy."""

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


def bgames(n, days=2, cand="Bb"):
    return [{"id": f"gen9ou-{k}", "players": [cand, "Bob"], "uploadtime": 1_700_000_000 + (k % days) * 86400}
            for k in range(n)]


BPOST = [{"thread_id": "1", "author": "Embery", "text_raw": "Embery vs Bob",
          "replay_links": ["https://replay.pokemonshowdown.com/gen9ou-1"]}]
BWEAK = {"strong": {}, "weak": {"bb": {"name": "Bb", "reason": "B_PAIRING only"}}}


class TestBOnlyPromotion(unittest.TestCase):
    def test_supported_b_only_applies_with_search_items(self):
        items = bgames(4)
        d = run(auto=BWEAK, posts=BPOST, search=search_with(items))
        self.assertEqual([(x["id"], x["status"], x["source"]) for x in d], [("bb", "applied", "pairing")])
        self.assertEqual(d[0]["search_items"], items)
        self.assertEqual(d[0]["evidence"]["reason"], "B_PAIRING+showdown")

    def test_no_showdown_support_stays_candidate(self):
        for items in ([], bgames(2), bgames(5, days=1)):
            d = run(auto=BWEAK, posts=BPOST, search=search_with(items))
            self.assertEqual([x["status"] for x in d], ["candidate"], items)
            self.assertEqual(d[0]["search_items"], [])

    def test_forum_unlinked_games_stay_candidate(self):
        posts = [{"thread_id": "1", "author": "Embery", "text_raw": "Embery vs Bob"}]
        d = run(auto=BWEAK, posts=posts, search=search_with(bgames(5)))
        self.assertEqual(d[0]["status"], "candidate")

    def test_skipped_search_is_pending_never_applied(self):
        d = run(auto=BWEAK, posts=BPOST, search=search_with(bgames(5), skipped=True, reason="deadline"))
        self.assertEqual((d[0]["status"], d[0]["evidence"]["skipped"]), ("pending", "deadline"))
        self.assertIn("elapsed_s", d[0]["evidence"])
        self.assertEqual(d[0]["search_items"], [])

    def test_removed_b_only_not_searched(self):
        calls = []
        d = run(auto=BWEAK, posts=BPOST, removed_ids=["bb"],
                search=lambda *a, **k: calls.append(1) or {"items": [], "skipped": False})
        self.assertEqual((d, calls), ([], []))

    def test_b_only_searched_before_titles_and_total_capped(self):
        calls = []

        def s(name, *a, **k):
            calls.append(name)
            return {"items": [], "skipped": False, "reason": ""}

        weak = {f"b{i}": {"name": f"B{i}", "reason": "B_PAIRING only"} for i in range(5)}
        d = run(auto={"strong": {}, "weak": weak}, posts=BPOST, search=s,
                titles={"Aaa": 3, "Bbb": 2, "Ccc": 1})
        self.assertEqual(calls, ["B0", "B1", "B2", "Aaa", "Bbb"])
        self.assertEqual(len(d), 5 + 2)  # b3/b4 recorded unsearched; titles beyond the cap dropped
        self.assertTrue(all(x["status"] == "candidate" for x in d if x["source"] == "strong"))

    def test_budget_clock_starts_after_auto_discovery(self):
        t = [0.0]
        seen = {}

        def slow_auto(**kw):
            t[0] += 50.0  # slow scan: would have eaten a clock started before it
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
