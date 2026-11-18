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


def _post(pid, tid, author, text="", links=()):
    return {"post_id": pid, "thread_id": tid, "author": author, "text_raw": text,
            "replay_links": [f"https://replay.pokemonshowdown.com/{r}" for r in links], "date": T0}


def _rows(games):
    """games: (replay id, players, day offset) -> replay dict, all cached."""
    return {rid: {"id": rid, "players": pl, "uploadtime": T0 + d * DAY + 100, "cached": True}
            for rid, pl, d in games}


M = "moboher804"


class TestMusashiFalsePositives(unittest.TestCase):
    """The four alts wrongly applied to moboher804 (gen8ou scouts of 2026-11-17), rebuilt from the real
    evidence: thread ids, posters, players and pairing lines are the cached ones."""

    def test_buvazonavi_substitute_not_applied(self):
        # SSCL I: Wk1 post by moboher804 himself (his pairing that week is vs CatonHCocut, the game is not),
        # Wk2 by his opponent BuluhoMece, the rest in Mojepa Dililo's replay dump. 1 of 4 games target-posted.
        posts = [
            _post("p1", "3779158", "Yake Tokaro", "SS OU moboher804 vs CatonHCocut"),
            _post("p2", "3779158", M, "wongg", ["smogtours-gen8ou-919427"]),
            _post("p3", "3779519", "Yake Tokaro", "moboher804 vs BuluhoMece"),
            _post("p4", "3779519", "BuluhoMece", "won gg", ["smogtours-gen8ou-921275"]),
            _post("p5", "3779616", "Mojepa Dililo", "", ["gen8ou-2575807587-pq9fo1cao3pib2py6ca09j66kuoc1qlpw"]),
            _post("p6", "3779616", "Mojepa Dililo", "", ["gen8ou-2581464761-v2ex8qv8thvu77hb0mdcacrdv4cef9xpw"]),
            _post("p7", "3779616", "Yake Tokaro", "moboher804 vs Fidol"),
        ]
        rows = _rows([
            ("smogtours-gen8ou-919427", ["buvazonavi", "aunuh jusikigon"], 0),
            ("smogtours-gen8ou-921275", ["buvazonavi", "BuluhoMece"], 7),
            ("gen8ou-2575807587-pq9fo1cao3pib2py6ca09j66kuoc1qlpw", ["rocivi", "buvazonavi"], 14),
            ("gen8ou-2581464761-v2ex8qv8thvu77hb0mdcacrdv4cef9xpw", ["buvazonavi", "iif givot"], 21),
        ])
        ok, ev = forum_linked_support("buvazonavi", M, [M], posts, rows, trusted_ids=[M])
        self.assertFalse(ok)
        self.assertEqual((ev["reject"], ev["detail"], ev["target_linked"]), ("below_threshold", "target_link", 1))

    def test_nuzape5346_teammate_concurrent_pairing_rejected(self):
        # Same weekly pairing post lists "NuZape5346 vs X" and "moboher804 vs Y": two people playing one round.
        posts = [
            _post("p1", "3779519", "Yake Tokaro", "NuZape5346 vs Liduwuneno\nmoboher804 vs BuluhoMece"),
            _post("p2", "3779863", "Yake Tokaro", "NuZape5346 vs CatonHCocut\nRaiyan vs moboher804"),
            _post("p3", "3779519", "NuZape5346", "", ["smogtours-gen8ou-920443"]),
            _post("p4", "3779863", "Mojepa Dililo", "", ["smogtours-gen8ou-923349"]),
        ]
        rows = _rows([("smogtours-gen8ou-920443", ["NuZape5346", "Liduwuneno"], 0),
                      ("smogtours-gen8ou-923349", ["NuZape5346", "CatonHCocut"], 9)])
        ok, ev = forum_linked_support("NuZape5346", M, [M], posts, rows, trusted_ids=[M])
        self.assertEqual((ok, ev["reject"], ev["concurrent_posts"]), (False, "concurrent_pairing", 2))
        self.assertIn("concurrent_pairing", afe.HARD_REJECTS)

    def _sspl(self, cand, n_iii, n_iv):
        """SSPL III replay dump (musashi has a pairing there) and SSPL IV threads (only NuZape5346 has)."""
        posts = [_post("t3", "3767981", "Ligecarupaz", "moboher804 vs Fidol")]
        games = []
        for i in range(n_iii):
            rid = f"smogtours-gen8ou-86{i}"
            posts.append(_post(f"a{i}", "3767981", "Ligecarupaz", "", [rid]))
            games.append((rid, [cand, f"Opp{i}"], i * 5))
        for i in range(n_iv):
            tid = f"37848{i}"
            rid = f"smogtours-gen8ou-95{i}"
            posts.append(_post(f"n{i}", tid, "Aafazamigag", "NuZape5346 vs Somebody"))
            posts.append(_post(f"r{i}", tid, "Mojepa Dililo", "", [rid]))
            games.append((rid, [cand, f"Foe{i}"], 40 + i * 5))
        return posts, _rows(games)

    def test_ailor29_needs_the_nuzape5346_cascade_rejected(self):
        posts, rows = self._sspl("Ailor29✞", n_iii=3, n_iv=4)
        known = [M, "NuZape5346"]  # NuZape5346 was applied by an earlier run
        legacy = forum_linked_support("Ailor29✞", M, known, posts, rows)
        self.assertEqual(legacy[1]["games"], 7)  # the cascade made SSPL IV "involved"
        ok, ev = forum_linked_support("Ailor29✞", M, known, posts, rows, trusted_ids=[M])
        self.assertFalse(ok)
        self.assertEqual((ev["reject"], ev["games"], ev["threads"]), ("below_threshold", 3, 1))

    def test_bunmanp_cascade_zero_games_rejected(self):
        posts, rows = self._sspl("BunManP", n_iii=0, n_iv=5)
        known = [M, "NuZape5346", "Ailor29"]
        legacy = forum_linked_support("BunManP", M, known, posts, rows)
        self.assertEqual((legacy[0], legacy[1]["games"], legacy[1]["target_linked"]), (False, 5, 0))
        ok, ev = forum_linked_support("BunManP", M, known, posts, rows, trusted_ids=[M])
        self.assertEqual((ok, ev["games"], ev["reject"]), (False, 0, "below_threshold"))


class TestTrueAltsStillApplied(unittest.TestCase):
    def test_embery_you_ember_still_applied_with_titles_and_trusted(self):
        titles = {"3788326": "Tour A - Round 1", "3789018": "Tour B - Week 1",
                  "3789287": "Tour C - Week 1", "3790745": "Tour D - Round 3"}
        posts, rows = build(REAL)
        ok, ev = forum_linked_support("you ember", "Embery", ["fesatamubo"], posts, rows,
                                      trusted_ids=["fesatamubo"], thread_titles=titles)
        self.assertTrue(ok, ev)
        self.assertEqual((ev["target_linked"], ev["tournaments"]), (9, 4))

    def test_sunfire_arcanine_still_applied(self):
        # declared alt: every game is in a post by Sunfire himself, across several tournaments
        games = [(f"37{i}", f"smogtours-gen8ou-8{i}", ["Sunfire arcanine", f"Opp{i}"], i * 3) for i in range(10)]
        posts, rows = build(games, author="Sunfire")
        titles = {g[0]: ("Smogon Masters III - Round 2" if i < 5 else "SSPL III - Week 1")
                  for i, g in enumerate(games)}
        ok, ev = forum_linked_support("Sunfire arcanine", "Sunfire", [], posts, rows,
                                      trusted_ids=["Dj Breloominati♬"], thread_titles=titles)
        self.assertTrue(ok, ev)
        self.assertEqual((ev["games"], ev["target_linked"], ev["tournaments"]), (10, 10, 2))


class TestTournamentRule(unittest.TestCase):
    def test_stems_merge_one_tournament(self):
        self.assertEqual(afe.tournament_stem("SSCL I - Week 2"), "sscl i")
        self.assertEqual(afe._distinct_tournaments(["sscl", "sscl i", "sscl i", "oupl x"]), 2)

    def test_single_tournament_is_not_enough(self):
        posts, rows = build(REAL)
        titles = {t: f"SSCL I - Week {i}" for i, t in enumerate(["3788326", "3789018", "3789287", "3790745"])}
        ok, ev = forum_linked_support("you ember", "Embery", [], posts, rows, thread_titles=titles)
        self.assertEqual((ok, ev["reject"], ev["detail"], ev["tournaments"]), (False, "below_threshold", "tournaments", 1))


if __name__ == "__main__":
    unittest.main()
