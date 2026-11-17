"""Tests for alt_verify: bounded search and pairing corroboration."""

import unittest

from alt_verify import (
    ALT_VERIFY_BUDGET_S,
    bounded_replay_search,
    corroborated_replays,
    target_opponent_ids,
)


def item(rid, p1, p2, ut=1000):
    return {"id": rid, "players": [p1, p2], "uploadtime": ut}


class Getter:
    def __init__(self, responses):
        self.responses = list(responses)
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        return self.responses.pop(0)


class TestCorroboration(unittest.TestCase):
    def test_opponent_in_pairings_corroborates(self):
        items = [item("r1", "Me Ember", "Bob"), item("r2", "Me Ember", "Stranger")]
        self.assertEqual(corroborated_replays("Me Ember", items, {"bob"}), ["r1"])

    def test_zero_games(self):
        self.assertEqual(corroborated_replays("Me Ember", [], {"bob"}), [])

    def test_candidate_not_in_players_ignored(self):
        self.assertEqual(corroborated_replays("Me Ember", [item("r1", "A", "Bob")], {"bob"}), [])

    def test_duplicate_ids_collapsed(self):
        items = [item("r1", "X", "Bob"), item("r1", "X", "Bob")]
        self.assertEqual(corroborated_replays("X", items, {"bob"}), ["r1"])

    def test_target_opponents_from_posts(self):
        posts = [{"text_raw": "Embery vs Bob\nAlice vs Carol"}]
        self.assertEqual(target_opponent_ids(posts, ["embery"]), {"bob"})

    def test_target_opponents_exclude_known_alt_ids(self):
        posts = [{"text_raw": "Embery vs you ember"}]
        self.assertEqual(target_opponent_ids(posts, ["embery", "you ember"]), set())


class TestBoundedSearch(unittest.TestCase):
    def test_single_page(self):
        g = Getter([(200, [item("r1", "X", "Bob")])])
        res = bounded_replay_search("X", "gen9ou", http_get=g, sleep=lambda s: None)
        self.assertFalse(res["skipped"])
        self.assertEqual([i["id"] for i in res["items"]], ["r1"])

    def test_429_retried_once_then_skipped(self):
        g = Getter([(429, None), (429, None)])
        res = bounded_replay_search("X", "gen9ou", http_get=g, sleep=lambda s: None)
        self.assertTrue(res["skipped"])
        self.assertEqual(res["reason"], "rate_limited")
        self.assertEqual(len(g.urls), 2)

    def test_429_then_success(self):
        g = Getter([(429, None), (200, [item("r1", "X", "Bob")])])
        res = bounded_replay_search("X", "gen9ou", http_get=g, sleep=lambda s: None)
        self.assertFalse(res["skipped"])
        self.assertEqual(len(res["items"]), 1)

    def test_deadline_skips_without_request(self):
        g = Getter([])
        res = bounded_replay_search("X", "gen9ou", deadline=10, now=lambda: 11, http_get=g)
        self.assertTrue(res["skipped"])
        self.assertEqual(res["reason"], "deadline")
        self.assertEqual(g.urls, [])

    def test_page_cap(self):
        full = [item(f"r{i}", "X", "Bob", ut=10000 - i) for i in range(51)]
        pages = [(200, [dict(i, id=f"p{n}{i['id']}", uploadtime=1000000 - n * 100 - k)
                        for k, i in enumerate(full)]) for n in range(10)]
        g = Getter(pages)
        res = bounded_replay_search("X", "gen9ou", http_get=g, sleep=lambda s: None, max_pages=3)
        self.assertEqual(len(g.urls), 3)
        self.assertFalse(res["skipped"])

    def test_http_error_is_skipped_not_empty_result(self):
        g = Getter([(500, None)])
        res = bounded_replay_search("X", "gen9ou", http_get=g)
        self.assertTrue(res["skipped"])

    def test_since_filters_old_items(self):
        g = Getter([(200, [item("new", "X", "B", 2000), item("old", "X", "B", 500)])])
        res = bounded_replay_search("X", "gen9ou", since_timestamp=1000, http_get=g)
        self.assertEqual([i["id"] for i in res["items"]], ["new"])

    def test_budget_constant_fits_cold_cap(self):
        self.assertLessEqual(730 + ALT_VERIFY_BUDGET_S + 10, 840 - 30)  # +10 s in-flight request


class TestTruncatedFlag(unittest.TestCase):
    def full_page(self, n):
        return (200, [item(f"p{n}-{k}", "X", "Bob", ut=1_000_000 - n * 100 - k) for k in range(51)])

    def test_page_cap_hit_with_more_available_is_truncated(self):
        g = Getter([self.full_page(n) for n in range(5)])
        res = bounded_replay_search("X", "gen9ou", http_get=g, sleep=lambda s: None, max_pages=3)
        self.assertTrue(res["truncated"])
        self.assertFalse(res["skipped"])
        self.assertEqual(len(res["items"]), 153)
        self.assertEqual(len(g.urls), 3)

    def test_history_ending_before_cap_not_truncated(self):
        g = Getter([self.full_page(0), (200, [item("last", "X", "Bob", 5)])])
        res = bounded_replay_search("X", "gen9ou", http_get=g, sleep=lambda s: None, max_pages=3)
        self.assertFalse(res["truncated"])

    def test_short_single_page_not_truncated(self):
        g = Getter([(200, [item("r1", "X", "Bob")])])
        self.assertFalse(bounded_replay_search("X", "gen9ou", http_get=g)["truncated"])

    def test_budget_constants(self):
        from alt_verify import ALT_TOTAL_BUDGET_S, BOT_ALT_SEARCH_PAGES
        self.assertEqual(BOT_ALT_SEARCH_PAGES, 3)
        self.assertLessEqual(730 + ALT_TOTAL_BUDGET_S, 840 - 30)
        self.assertGreaterEqual(ALT_TOTAL_BUDGET_S, ALT_VERIFY_BUDGET_S)


class TestBOnlySupported(unittest.TestCase):
    DAY = 86400
    OPP = {"bob", "cy", "di"}

    def games(self, n, days=2, who=("Me Ember", "Bob")):
        return [item(f"gen9ou-{k}", who[0], who[1], ut=1_700_000_000 + (k % days) * self.DAY) for k in range(n)]

    def test_supported(self):
        from alt_verify import b_only_supported
        ok, ev = b_only_supported("Me Ember", self.games(3), self.OPP, ["gen9ou-1"])
        self.assertTrue(ok)
        self.assertEqual((ev["corroborated"], ev["days"], ev["forum_linked"]), (3, 2, 1))

    def test_too_few_games(self):
        from alt_verify import b_only_supported
        self.assertFalse(b_only_supported("Me Ember", self.games(2), self.OPP, ["gen9ou-1"])[0])

    def test_single_day(self):
        from alt_verify import b_only_supported
        self.assertFalse(b_only_supported("Me Ember", self.games(5, days=1), self.OPP, ["gen9ou-1"])[0])

    def test_no_forum_linked_game(self):
        from alt_verify import b_only_supported
        self.assertFalse(b_only_supported("Me Ember", self.games(5), self.OPP, ["gen9ou-999"])[0])

    def test_games_vs_strangers_do_not_count(self):
        from alt_verify import b_only_supported
        self.assertFalse(b_only_supported("Me Ember", self.games(5, who=("Me Ember", "Zed")), self.OPP,
                                          ["gen9ou-1"])[0])


if __name__ == "__main__":
    unittest.main()
