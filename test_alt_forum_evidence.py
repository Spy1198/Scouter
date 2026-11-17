"""Tests for the local forum-linked corroboration rule (in-memory rows, no DB, no network)."""

import unittest

import alt_forum_evidence as afe
from alt_forum_evidence import forum_linked_support, search_contradiction
from alt_verify import target_opponent_ids

DAY = 86400
T0 = 1_790_000_000  # a UTC midnight is not required; days are derived from the timestamp

# (thread, replay id, players, day offset): the real embery / "you ember" shape (private ids end in pw)
REAL = [
    ("3788326", "gen9ou-2682668292-aaapw", ["TinBI4", "YOU EMBER"], 0),
    ("3788326", "gen9ou-2682672465-bbbpw", ["YOU EMBER", "TinBI4"], 0),
    ("3789018", "gen9ou-2692225151-cccpw", ["you ember", "IOGUHER"], 16),
    ("3789018", "gen9ou-2692227521-dddpw", ["you ember", "IOGUHER"], 16),
    ("3789018", "gen9ou-2692233263-eeepw", ["IOGUHER", "you ember"], 16),
    ("3789287", "gen9ou-2696170882-fffpw", ["TPP", "you ember"], 23),
    ("3789287", "gen9ou-2696179396-gggpw", ["TPP", "you ember"], 23),
    ("3789287", "gen9ou-2696184627-hhhpw", ["TPP", "you ember"], 23),
    ("3790745", "smogtours-gen9ou-988882", ["Fukofim34", "you ember"], 50),
]


def build(games, author="Embery", extra_posts=()):
    """Posts (one per thread, authored by `author`, linking its replays) plus a replay dict."""
    rows, by_thread = {}, {}
    for tid, rid, players, day in games:
        rows[rid] = {"id": rid, "players": players, "uploadtime": T0 + day * DAY + 100, "cached": True}
        by_thread.setdefault(tid, []).append(f"https://replay.pokemonshowdown.com/{rid}")
    posts = [{"thread_id": t, "post_id": f"p{t}", "author": author, "text_raw": "my games",
              "replay_links": links, "date": T0} for t, links in by_thread.items()]
    return list(posts) + list(extra_posts), rows


def run(games, cand="you ember", known=("fesatamubo",), removed=(), **kw):
    posts, rows = build(games, **kw)
    return forum_linked_support(cand, "Embery", known, posts, rows, removed)


class TestRealCase(unittest.TestCase):
    def test_nine_games_four_threads_four_opponents_apply(self):
        ok, ev = run(REAL)
        self.assertTrue(ok, ev)
        self.assertEqual((ev["games"], ev["threads"], ev["opponents"], ev["target_linked"]), (9, 4, 4, 9))
        self.assertGreaterEqual(ev["days"], 2)

    def test_opponent_text_set_is_irrelevant(self):
        posts, _ = build(REAL)
        junk = [{"thread_id": "9", "author": "x", "text_raw": "Embery vs " + "gurorekeh" * 6}]
        self.assertEqual(target_opponent_ids(junk, {"embery"}), set())  # >18 chars dropped
        self.assertTrue(run(REAL)[0])

    def test_works_without_search_items(self):
        self.assertTrue(run(REAL)[0])  # private replays are never in Showdown search


class TestStranger(unittest.TestCase):
    def test_one_or_two_threads_not_applied(self):
        for threads in (1, 2):
            games = [g for g in REAL if g[0] in {"3788326", "3789018", "3789287", "3790745"}
                     and g[0] in sorted({x[0] for x in REAL})[:threads]]
            ok, ev = run(games)
            self.assertFalse(ok)
            self.assertEqual(ev["reject"], "below_threshold")

    def test_no_forum_links_not_applied(self):
        posts, rows = build(REAL)
        for p in posts:
            p["replay_links"] = []
        ok, ev = forum_linked_support("you ember", "Embery", [], posts, rows)
        self.assertEqual((ok, ev["games"]), (False, 0))

    def test_thread_without_target_is_not_counted(self):
        ok, ev = run(REAL, author="Somebody")
        self.assertEqual((ok, ev["games"]), (False, 0))


class TestThresholdsEachFailAlone(unittest.TestCase):
    def test_two_opponents(self):
        games = [(t, r, [("A" if i % 2 else "B"), "you ember"], d) for i, (t, r, _, d) in enumerate(REAL)]
        self.assertEqual(run(games)[1]["reject"], "below_threshold")

    def test_one_day(self):
        self.assertEqual(run([(t, r, p, 0) for t, r, p, _ in REAL])[1]["reject"], "below_threshold")

    def test_too_few_games(self):
        games = [REAL[0], REAL[2]]
        self.assertEqual(run(games)[1]["reject"], "below_threshold")


class TestGuards(unittest.TestCase):
    def test_candidate_is_target_opponent_in_pairing_text(self):
        extra = [{"thread_id": "3788326", "author": "x", "text_raw": "Embery vs You Ember"}]
        ok, ev = run(REAL, extra_posts=extra)
        self.assertEqual((ok, ev["reject"]), (False, "contradiction"))

    def test_known_alt_removed_and_target_names_rejected(self):
        self.assertEqual(run(REAL, known=("you ember",))[1]["reject"], "invalid_name")
        self.assertEqual(run(REAL, removed=("youember",))[1]["reject"], "invalid_name")
        self.assertEqual(run(REAL, cand="Embery")[1]["reject"], "invalid_name")

    def test_round_exclusivity(self):
        games = REAL + [("3789018", "gen9ou-111-tgt", ["Embery", "IOGUHER"], 16)]
        ok, ev = run(games)
        self.assertEqual((ok, ev["reject"]), (False, "round_exclusivity"))

    def test_target_own_game_in_other_thread_is_fine(self):
        games = REAL + [("3790745", "gen9ou-222-tgt", ["Embery", "SomeoneElse"], 50)]
        self.assertTrue(run(games)[0])

    def test_candidate_played_target_name(self):
        games = REAL + [("3788326", "gen9ou-333-me", ["Embery", "you ember"], 1)]
        self.assertEqual(run(games)[1]["reject"], "target_game")

    def test_uncached_three_player_and_long_names_ignored(self):
        games = [(t, r, p, d) for t, r, p, d in REAL]
        posts, rows = build(games)
        for r in list(rows)[:3]:
            rows[r]["cached"] = False
        rows[list(rows)[3]]["players"] = ["a", "b", "you ember"]
        rows[list(rows)[4]]["players"] = ["x" * 30, "you ember"]
        ok, ev = forum_linked_support("you ember", "Embery", [], posts, rows)
        self.assertEqual(ev["games"], 4)


class TestSearchContradiction(unittest.TestCase):
    def test_candidate_vs_target_or_known(self):
        self.assertTrue(search_contradiction("you ember", [{"players": ["You Ember", "Embery"]}], ["embery"]))
        self.assertFalse(search_contradiction("you ember", [{"players": ["You Ember", "Bob"]}], ["embery"]))


if __name__ == "__main__":
    unittest.main()
