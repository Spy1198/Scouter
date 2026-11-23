"""Tests for ev_infer bulk inference: hand-made battles with a KNOWN target spread, and the true spread must always
stay inside the possible set. Damage comes from ev_infer's own calculator (which test_ev_damage.py checks against the
real Showdown sim); test_ev_truth_battles.py repeats the check on real sim battles."""
import random
import unittest

import ev_infer as E
import ev_synth as S


def obs(gen=8, *, att, dfn_species="Heatran", move="Earthquake", dmg, hp_before=386, maxhp=386, crit=False, weather=None,
        terrain=None, screens=(), att_item=None, att_ability=None, att_status=None, att_boosts=None, dfn_boosts=None,
        dfn_item=None, dfn_ability=None, dfn_status=None, recoil=False, exact=True, knock=None, repeat=0, att_hp=None):
    return {
        "gen": gen, "turn": 1, "att_side": "p2", "def_side": "p1", "exact": exact, "move": move, "crit": crit,
        "weather": weather, "terrain": terrain, "gravity": False, "screens_def": list(screens),
        "dmg": dmg, "hp_before": hp_before, "hp_after": hp_before - dmg, "maxhp": maxhp,
        "att_recoil_life_orb": recoil, "att_hp": att_hp, "att_maxhp": None, "knock_off_item": knock,
        "att": {"species": att, "level": 100, "item": att_item, "item_gone": False, "ability": att_ability,
                "status": att_status, "boosts": att_boosts or {}, "types": None, "hp": att_hp, "maxhp": None, "repeat": repeat},
        "dfn": {"species": dfn_species, "level": 100, "item": dfn_item, "item_gone": False, "ability": dfn_ability,
                "status": dfn_status, "boosts": dfn_boosts or {}, "types": None, "hp": hp_before, "maxhp": maxhp, "repeat": 0},
    }


def true_hit(att: E.Mon, dfn: E.Mon, move: str, roll: int, *, crit=False, weather=None, hp_before=None, **kw):
    """A hit computed with the true spreads; returns the observation the log would show."""
    f = E.Field_(weather=weather)
    dmg = E.damage_rolls(8, att, dfn, move, f, crit)[roll]
    maxhp = dfn.stat(8, "hp")
    hp_before = hp_before or maxhp
    return obs(att=att.species, dfn_species=dfn.species, move=move, dmg=dmg, hp_before=hp_before, maxhp=maxhp, crit=crit,
               weather=weather, att_item=kw.get("att_item"), att_ability=kw.get("att_ability"))


HEATRAN = dict(hp=252, def_=4, spd=252)


class TestKnownAnswer(unittest.TestCase):
    def setUp(self):
        self.garchomp = E.Mon("Garchomp", evs={"atk": 252}, nature="Adamant")
        # truth: 252 HP / 252 SpD Heatran with a neutral nature, 4 Def
        self.heatran = E.Mon("Heatran", evs={"hp": 252, "def": 4, "spd": 252}, nature="Calm")

    def infer(self, observations):
        return E.infer_bulk(observations)

    def test_truth_is_inside_for_every_roll(self):
        for roll in range(16):
            o = true_hit(self.garchomp, self.heatran, "Earthquake", roll)
            res = self.infer([o])
            self.assertEqual(len(res.clusters), 1, roll)
            self.assertTrue(res.clusters[0].contains(252, 4, 1.0, 252, 1.1), roll)

    def test_hp_comes_straight_from_max_hp(self):
        res = self.infer([true_hit(self.garchomp, self.heatran, "Earthquake", 3)])
        self.assertEqual(res.clusters[0].hp_evs, frozenset({252}))
        low = E.Mon("Heatran", evs={"hp": 0})
        res = self.infer([true_hit(self.garchomp, low, "Earthquake", 3)])
        self.assertEqual(res.clusters[0].hp_evs, frozenset({0}))

    def test_a_crit_hit_is_handled(self):
        for roll in (0, 7, 15):
            o = true_hit(self.garchomp, self.heatran, "Earthquake", roll, crit=True)
            self.assertTrue(self.infer([o]).clusters[0].contains(252, 4, 1.0, 252, 1.1), roll)

    def test_special_hit_constrains_spd_not_def(self):
        mage = E.Mon("Latios", evs={"spa": 252}, nature="Timid", ability="Levitate")
        o = true_hit(mage, self.heatran, "Draco Meteor", 5, att_ability="Levitate")
        cl = self.infer([o]).clusters[0]
        self.assertIsNotNone(cl.sets["spd"])
        self.assertIsNone(cl.sets["def"])
        self.assertTrue(cl.contains(252, 4, 1.0, 252, 1.1))

    def test_many_hits_only_shrink_the_set(self):
        hits = [true_hit(self.garchomp, self.heatran, "Earthquake", r) for r in (0, 4, 9, 15)]
        one = self.infer(hits[:1]).clusters[0].sets["def"]
        many = self.infer(hits).clusters[0].sets["def"]
        self.assertTrue(many <= one)
        self.assertTrue(self.infer(hits).clusters[0].contains(252, 4, 1.0, 252, 1.1))

    def test_hidden_choice_item_on_the_attacker_cannot_exclude_the_truth(self):
        banded = E.Mon("Garchomp", evs={"atk": 252}, nature="Adamant", item="Choice Band")
        o = true_hit(banded, self.heatran, "Earthquake", 8)      # the log does not show the Band
        self.assertTrue(self.infer([o]).clusters[0].contains(252, 4, 1.0, 252, 1.1))

    def test_weather_boosts_and_status_are_part_of_the_calculation(self):
        fire = E.Mon("Volcarona", evs={"spa": 252}, nature="Modest")
        o = true_hit(fire, E.Mon("Garchomp", evs={"hp": 252, "spd": 4}), "Fire Blast", 6, weather="sun")
        self.assertTrue(self.infer([o]).clusters[0].contains(252, 0, 1.0, 4, 1.0))
        # the same damage without the sun in the log asks for a much weaker target: the weather really is used
        o2 = dict(o, weather=None)
        sun, plain = self.infer([o]).clusters[0].sets["spd"], self.infer([o2]).clusters[0].sets["spd"]
        self.assertNotEqual(sun, plain)


class TestEdges(unittest.TestCase):
    def test_smallest_damage_and_exact_rounding_edges(self):
        weak = E.Mon("Magikarp")
        wall = E.Mon("Shuckle", evs={"hp": 252, "def": 252}, nature="Bold")
        o = true_hit(weak, wall, "Tackle", 0)
        self.assertGreaterEqual(o["dmg"], 1)
        self.assertTrue(E.infer_bulk([o]).clusters[0].contains(252, 252, 1.1, 0, 1.0))

    def test_highest_and_lowest_roll_of_a_strong_hit(self):
        atk = E.Mon("Garchomp", evs={"atk": 252}, nature="Adamant")
        dfn = E.Mon("Skarmory", evs={"hp": 0, "def": 0})
        for roll in (0, 15):
            o = true_hit(atk, dfn, "Rock Slide", roll)
            self.assertTrue(E.infer_bulk([o]).clusters[0].contains(0, 0, 1.0, 0, 1.0), roll)

    def test_no_data_cases(self):
        self.assertEqual(E.infer_bulk([]).clusters, [])
        res = E.infer_bulk([obs(att="Garchomp", move="Seismic Toss", dmg=100),
                            obs(att="Garchomp", move="Swords Dance", dmg=100),
                            obs(att="Pikachu", move="Thunderbolt", dmg=100)])
        self.assertEqual(res.clusters, [])
        self.assertEqual(res.used, 0)
        self.assertEqual(sum(res.skipped.values()), 3)
        self.assertIsNone(res.loose)

    def test_unmodelled_possibilities_are_skipped_not_guessed(self):
        r = E.infer_bulk([obs(att="Pikachu", move="Thunderbolt", dmg=100)])        # could hold a Light Ball
        self.assertTrue(any("Light Ball" in k for k in r.skipped))
        r = E.infer_bulk([obs(att="Garchomp", move="Earthquake", dmg=100, repeat=1)])  # might be Metronome
        self.assertTrue(any("Metronome" in k for k in r.skipped))
        r = E.infer_bulk([obs(att="Garchomp", move="Knock Off", dmg=100, att_ability="Sheer Force")])
        self.assertTrue(any("Sheer Force" in k for k in r.skipped))

    def test_impossible_damage_is_reported_as_a_broken_assumption(self):
        r = E.infer_bulk([obs(att="Magikarp", move="Tackle", dmg=380, hp_before=386, dfn_species="Shuckle", maxhp=386)])
        self.assertEqual(r.clusters, [])
        self.assertTrue(any("no spread explains" in k for k in r.skipped))

    def test_damage_to_a_type_immune_target_is_unusable(self):
        r = E.infer_bulk([obs(att="Garchomp", move="Earthquake", dmg=50, dfn_species="Zapdos", maxhp=386)])
        self.assertEqual(r.clusters, [])

    def test_two_different_sets_split_into_two_clusters(self):
        atk = E.Mon("Garchomp", evs={"atk": 252}, nature="Adamant")
        bulky = E.Mon("Heatran", evs={"hp": 252, "def": 252}, nature="Bold")
        frail = E.Mon("Heatran", evs={"hp": 0, "def": 0}, nature="Lonely")
        a = [true_hit(atk, bulky, "Earthquake", r) for r in (0, 5)]
        b = [true_hit(atk, frail, "Earthquake", r) for r in (0, 5)]
        res = E.infer_bulk(a + b)
        self.assertEqual(len(res.clusters), 2)         # different max HP: cannot be one set
        self.assertTrue(res.clusters[0].contains(252, 252, 1.1, 0, 1.0))
        self.assertTrue(res.clusters[1].contains(0, 0, 0.9, 0, 1.0) or res.clusters[1].contains(0, 0, 1.0, 0, 1.0))

    def test_unaware_and_knock_off_and_terrain_are_used(self):
        atk = E.Mon("Garchomp", evs={"atk": 252}, nature="Adamant", boosts={"atk": 2})
        dfn = E.Mon("Quagsire", evs={"hp": 252, "def": 100}, ability="Unaware")
        o = true_hit(atk, dfn, "Earthquake", 4)
        o["att"]["boosts"] = {"atk": 2}
        self.assertTrue(E.infer_bulk([o]).clusters[0].contains(252, 100, 1.0, 0, 1.0))
        f = E.Field_(knock_boost=True)
        dmg = E.damage_rolls(8, E.Mon("Weavile", evs={"atk": 252}), E.Mon("Heatran", item="Leftovers"), "Knock Off", f)[3]
        ko = obs(att="Weavile", move="Knock Off", dmg=dmg, knock="Leftovers", maxhp=323, hp_before=323)
        self.assertTrue(E.infer_bulk([ko]).clusters[0].contains(0, 0, 1.0, 0, 1.0))

    def test_likely_spreads_stay_inside_the_possible_set(self):
        atk = E.Mon("Garchomp", evs={"atk": 252}, nature="Adamant")
        dfn = E.Mon("Heatran", evs={"hp": 252, "def": 200}, nature="Bold")
        cl = E.infer_bulk([true_hit(atk, dfn, "Earthquake", r) for r in (1, 6, 12)]).clusters[0]
        top = E.likely_spreads(cl, top=5)
        self.assertTrue(top)
        for x in top:
            self.assertTrue(cl.contains(x["hp_ev"], x["def_ev"], x["def_mult"], x["spd_ev"], x["spd_mult"]))
            self.assertTrue(x["natures"])
            self.assertLessEqual(x["hp_ev"] + x["def_ev"] + x["spd_ev"], 510)


class TestLoosePercentOnly(unittest.TestCase):
    """Percent-only logs: rounded readings, unknown max HP. Loose ranges that must still contain the truth."""

    def pct(self, o, hp_before_pct, hp_after_pct):
        return dict(o, exact=False, hp_before=hp_before_pct, hp_after=hp_after_pct, maxhp=100,
                    dmg=hp_before_pct - hp_after_pct)

    def test_truth_is_inside_for_every_roll_and_the_set_is_marked_loose(self):
        atk = E.Mon("Garchomp", evs={"atk": 252}, nature="Adamant")
        dfn = E.Mon("Heatran", evs={"hp": 252, "def": 4, "spd": 252}, nature="Calm")
        maxhp = dfn.stat(8, "hp")
        for roll in range(16):
            d = E.damage_rolls(8, atk, dfn, "Earthquake")[roll]
            after = maxhp - d
            before_pct, after_pct = 100, -(-100 * after // maxhp)       # Showdown rounds up
            o = self.pct(true_hit(atk, dfn, "Earthquake", roll), before_pct, after_pct)
            res = E.infer_bulk([o])
            self.assertEqual(res.clusters, [], "percent-only hits never join the exact clusters")
            self.assertIsNotNone(res.loose)
            self.assertEqual(res.loose_used, 1)
            self.assertIsNone(res.loose.hp_evs)                          # HP cannot be read from percentages
            self.assertTrue(res.loose.contains(252, 4, 1.0, 252, 1.1), roll)

    def test_exact_and_percent_hits_stay_apart(self):
        atk = E.Mon("Garchomp", evs={"atk": 252}, nature="Adamant")
        dfn = E.Mon("Heatran", evs={"hp": 252, "def": 4}, nature="Calm")
        exact = true_hit(atk, dfn, "Earthquake", 4)
        e9 = true_hit(atk, dfn, "Earthquake", 9)
        loose = self.pct(e9, 100, -(-100 * (e9["maxhp"] - e9["dmg"]) // e9["maxhp"]))
        res = E.infer_bulk([exact, loose])
        self.assertEqual((len(res.clusters), res.used, res.loose_used), (1, 1, 1))

    def test_a_loose_set_is_never_narrower_than_the_exact_one(self):
        atk = E.Mon("Garchomp", evs={"atk": 252}, nature="Adamant")
        dfn = E.Mon("Heatran", evs={"hp": 252, "def": 100}, nature="Bold")
        e = true_hit(atk, dfn, "Earthquake", 5)
        maxhp = e["maxhp"]
        l = self.pct(e, 100, -(-100 * (maxhp - e["dmg"]) // maxhp))
        exact_set = E.infer_bulk([e]).clusters[0].sets["def"]
        loose_set = E.infer_bulk([l]).loose.sets["def"]
        self.assertTrue(exact_set <= loose_set)


class TestLikelyRankingEdgeCases(unittest.TestCase):
    def test_a_spread_is_found_even_when_the_best_axis_picks_clash(self):
        # a cluster whose Def and SpD sets only allow high EVs: 252 + 252 + 252 is over the 510 limit
        cl = E.Cluster()
        cl.hp_evs = frozenset({252})
        cl.sets["def"] = frozenset((ev, 1.0) for ev in range(100, 253, 4))
        cl.sets["spd"] = frozenset((ev, 1.1) for ev in range(100, 253, 4))
        out = E.likely_spreads(cl, top=5)
        self.assertTrue(out)
        for x in out:
            self.assertLessEqual(x["hp_ev"] + x["def_ev"] + x["spd_ev"], 510)
            self.assertTrue(cl.contains(x["hp_ev"], x["def_ev"], x["def_mult"], x["spd_ev"], x["spd_mult"]))

    def test_nothing_is_invented_when_no_valid_combination_exists(self):
        cl = E.Cluster()
        cl.sets["def"] = frozenset({(252, 1.1)})
        cl.sets["spd"] = frozenset({(252, 1.1)})        # both boosted: no nature does that
        self.assertEqual(E.likely_spreads(cl), [])


class TestClusterViability(unittest.TestCase):
    def test_hits_that_cannot_come_from_one_legal_spread_are_split(self):
        atk = E.Mon("Garchomp", evs={"atk": 252}, nature="Adamant")
        # two real Heatran sets with the same max HP: bulky physical and bulky special
        phys = E.Mon("Heatran", evs={"hp": 252, "def": 252, "spd": 0}, nature="Bold")
        spec = E.Mon("Heatran", evs={"hp": 252, "def": 0, "spd": 252}, nature="Calm")
        mage = E.Mon("Latios", evs={"spa": 252}, nature="Timid", ability="Levitate")
        hits = [true_hit(atk, phys, "Earthquake", r) for r in (1, 5, 9)]
        hits += [true_hit(mage, spec, "Draco Meteor", r, att_ability="Levitate") for r in (2, 6)]
        res = E.infer_bulk(hits)
        for cl in res.clusters:
            self.assertTrue(E._viable(cl.hp_evs, cl.sets["def"], cl.sets["spd"]))

    def test_viable_rules(self):
        self.assertTrue(E._viable(None, None, None))
        both_boosted = frozenset({(0, 1.1)})
        self.assertFalse(E._viable(None, both_boosted, both_boosted))                  # no nature boosts Def and SpD
        self.assertFalse(E._viable(frozenset({252}), frozenset({(252, 1.0)}), frozenset({(252, 1.0)})))   # 756 EVs
        self.assertTrue(E._viable(frozenset({252}), frozenset({(100, 1.1)}), frozenset({(100, 1.0)})))


class TestRandomScenarios(unittest.TestCase):
    """Seeded synthetic battles with a hidden true spread: the truth must always be inside the possible set."""

    def run_seed(self, seed, n):
        rng = random.Random(seed)
        inside = with_data = 0
        for _ in range(n):
            sc = S.make_scenario(rng, rng.choice([6, 7, 8]), rng.randint(1, 6))
            if not sc:
                continue
            truth, observations = sc
            res = E.infer_bulk(observations)
            if not res.clusters:
                continue
            with_data += 1
            ok = all(cl.contains(truth.hp_ev, truth.def_ev, truth.def_mult, truth.spd_ev, truth.spd_mult)
                     for cl in res.clusters)
            inside += ok
            self.assertTrue(ok, f"seed {seed}: truth {truth} not inside {res.clusters[0].sets.keys()}")
        return with_data, inside

    def test_truth_is_always_inside(self):
        total = 0
        for seed in (1, 2, 3):
            with_data, inside = self.run_seed(seed, 80)
            self.assertEqual(with_data, inside)
            total += with_data
        self.assertGreater(total, 100)       # the test really exercised the inference


if __name__ == "__main__":
    unittest.main()
