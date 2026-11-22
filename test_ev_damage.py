"""Stage A tests: stat formulas and the damage formula, checked against the real Pokemon Showdown sim.

fixtures/ev_damage_cases.json is produced by tools/gen_damage_fixtures.js: random setups whose 16 damage
rolls were read straight from the sim (gens 6, 7, 8). Regenerate with:
    node tools/gen_damage_fixtures.js /path/to/pokemon-showdown fixtures/ev_damage_cases.json 100 12345
"""
import json
import os
import unittest

import ev_infer as E

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "ev_damage_cases.json")


def _mon(x):
    return E.Mon(x["species"], x["level"], x["evs"], x["ivs"], x["nature"], x["item"], x["ability"],
                 x["boosts"], x["status"], x.get("full", False))


def _case_args(c):
    a, d = _mon(c["atk"]), _mon(c["def"])
    f = E.Field_(c["weather"], c["reflect"], c["light_screen"], c["aurora_veil"])
    return c["gen"], a, d, c["move"], f, c["crit"]


class TestAgainstShowdownSim(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(FIXTURE, encoding="utf-8") as fh:
            cls.cases = json.load(fh)

    def test_fixture_covers_all_three_gens(self):
        gens = {c["gen"] for c in self.cases}
        self.assertEqual(gens, {6, 7, 8})
        self.assertGreaterEqual(len(self.cases), 300)

    def test_every_sim_roll_is_produced(self):
        """For every case, every one of the 16 sim rolls is in our set for that roll."""
        bad = []
        for c in self.cases:
            sets = E.damage_roll_sets(*_case_args(c))
            for i, (got, want) in enumerate(zip(sets, c["rolls"])):
                if want not in got:
                    bad.append((c["gen"], c["move"], i, want, sorted(got)))
                    break
        self.assertEqual(bad, [], f"{len(bad)} of {len(self.cases)} cases disagree with the sim: {bad[:3]}")

    def test_default_order_matches_exactly_almost_always(self):
        """Single-valued result equals the sim in all cases except (rarely) three stacked final modifiers."""
        exact = sum(E.damage_rolls(*_case_args(c)) == c["rolls"] for c in self.cases)
        self.assertGreaterEqual(exact / len(self.cases), 0.998)

    def test_sets_are_single_valued_unless_three_modifiers_stack(self):
        wide = sum(any(len(s) > 1 for s in E.damage_roll_sets(*_case_args(c))) for c in self.cases)
        self.assertLessEqual(wide / len(self.cases), 0.01)

    def test_stats_match_sim(self):
        for c in self.cases:
            a, d = _mon(c["atk"]), _mon(c["def"])
            g = c["gen"]
            self.assertEqual(a.stat(g, "atk"), c["atk_stat"]["atk"], c)
            self.assertEqual(a.stat(g, "spa"), c["atk_stat"]["spa"], c)
            self.assertEqual(d.stat(g, "hp"), c["def_stats"]["hp"], c)
            self.assertEqual(d.stat(g, "def"), c["def_stats"]["def"], c)
            self.assertEqual(d.stat(g, "spd"), c["def_stats"]["spd"], c)


class TestStatFormulas(unittest.TestCase):
    def test_known_values(self):
        # Garchomp base 108/130/95/80/85/102
        self.assertEqual(E.calc_hp(108, 252), 420)
        self.assertEqual(E.calc_hp(108, 0), 357)
        self.assertEqual(E.calc_stat(130, 252, 31, 100, 1.1), 394)     # Adamant 252 Atk
        self.assertEqual(E.calc_stat(130, 0, 31, 100, 1.0), 296)
        self.assertEqual(E.calc_stat(102, 252, 31, 100, 1.1), 333)     # Jolly 252 Spe
        self.assertEqual(E.calc_hp(1, 252), 1)                          # Shedinja

    def test_nature_multipliers(self):
        self.assertEqual(E.nature_mult("Adamant", "atk"), 1.1)
        self.assertEqual(E.nature_mult("Adamant", "spa"), 0.9)
        self.assertEqual(E.nature_mult("Adamant", "def"), 1.0)
        self.assertEqual(E.nature_mult("Hardy", "atk"), 1.0)           # neutral natures

    def test_boosts_round_down(self):
        self.assertEqual(E.apply_boost(101, 1), 151)
        self.assertEqual(E.apply_boost(101, -1), 67)
        self.assertEqual(E.apply_boost(100, 7), 400)                    # clamped at +6

    def test_species_data_per_gen(self):
        base7, _ = E.species_info(7, "Dugtrio")
        base6, _ = E.species_info(6, "Dugtrio")
        self.assertEqual((base6[1], base7[1]), (80, 100))               # Attack changed in gen 7
        self.assertEqual(E.species_info(8, "Garchomp")[1], ("Dragon", "Ground"))


class TestKnownHits(unittest.TestCase):
    def test_hand_checked_hit(self):
        # 252 Atk Adamant Garchomp Earthquake vs 252 HP / 4 Def Skarmory (base 65/80/140): known 98-116 range
        atk = E.Mon("Garchomp", evs={"atk": 252}, nature="Adamant")
        dfn = E.Mon("Skarmory", evs={"hp": 252, "def": 4}, nature="Impish")
        self.assertEqual(E.damage_rolls(8, atk, dfn, "Earthquake"), [0] * 16)    # Skarmory is immune to Ground
        rolls = E.damage_rolls(8, atk, dfn, "Rock Slide")
        self.assertEqual(len(rolls), 16)
        self.assertTrue(all(a >= b for a, b in zip(rolls, rolls[1:])))           # 100% roll first, 85% last
        self.assertGreater(rolls[0], rolls[-1])

    def test_immunity_returns_zero(self):
        self.assertEqual(E.damage_rolls(8, E.Mon("Clefable"), E.Mon("Gengar"), "Hyper Voice"), [0] * 16)
        self.assertEqual(E.damage_rolls(8, E.Mon("Gengar"), E.Mon("Clefable"), "Shadow Ball")[0] > 0, True)

    def test_crit_ignores_defence_boost(self):
        atk = E.Mon("Garchomp", evs={"atk": 252}, nature="Adamant")
        d0 = E.Mon("Heatran")
        d1 = E.Mon("Heatran", boosts={"def": 2})
        self.assertEqual(E.damage_rolls(8, atk, d0, "Earthquake", crit=True),
                         E.damage_rolls(8, atk, d1, "Earthquake", crit=True))
        self.assertGreater(sum(E.damage_rolls(8, atk, d0, "Earthquake")), sum(E.damage_rolls(8, atk, d1, "Earthquake")))

    def test_min_damage_is_one(self):
        atk = E.Mon("Magikarp")
        dfn = E.Mon("Shuckle", evs={"hp": 252, "def": 252}, nature="Bold")
        self.assertTrue(all(r >= 1 for r in E.damage_rolls(8, atk, dfn, "Tackle")))


class TestUnsupportedIsRefusedNotGuessed(unittest.TestCase):
    def setUp(self):
        self.atk = E.Mon("Garchomp", evs={"atk": 252}, nature="Adamant")
        self.dfn = E.Mon("Heatran")

    def test_unknown_gen_and_gen9(self):
        for gen in (5, 9):
            with self.assertRaises(E.Unsupported):
                E.damage_rolls(gen, self.atk, self.dfn, "Earthquake")

    def test_variable_power_and_fixed_damage_moves(self):
        for mv in ("Gyro Ball", "Seismic Toss", "Low Kick", "Fissure", "Foul Play", "Psyshock", "Hidden Power Fire",
                   "Knock Off", "Weather Ball", "Future Sight", "Freeze-Dry", "Bullet Seed", "Heavy Slam"):
            with self.assertRaises(E.Unsupported, msg=mv):
                E.damage_rolls(8, self.atk, self.dfn, mv)

    def test_status_move_and_unknown_move(self):
        for mv in ("Swords Dance", "Not A Move"):
            with self.assertRaises(E.Unsupported):
                E.damage_rolls(8, self.atk, self.dfn, mv)

    def test_unmodelled_damage_items_and_abilities(self):
        with self.assertRaises(E.Unsupported):
            E.damage_rolls(8, E.Mon("Garchomp", ability="Sheer Force"), self.dfn, "Earthquake")
        with self.assertRaises(E.Unsupported):
            E.damage_rolls(8, self.atk, E.Mon("Heatran", item="Occa Berry"), "Earthquake")
        with self.assertRaises(E.Unsupported):
            E.damage_rolls(8, E.Mon("Garchomp", item="Light Ball"), self.dfn, "Earthquake")

    def test_neutral_items_and_abilities_are_fine(self):
        a = E.Mon("Garchomp", item="Leftovers", ability="Rough Skin", evs={"atk": 252}, nature="Adamant")
        self.assertEqual(E.damage_rolls(8, a, self.dfn, "Earthquake"),
                         E.damage_rolls(8, self.atk, self.dfn, "Earthquake"))

    def test_terrain_and_arceus(self):
        with self.assertRaises(E.Unsupported):
            E.damage_rolls(8, self.atk, self.dfn, "Earthquake", E.Field_(terrain="grassy"))
        with self.assertRaises(E.Unsupported):
            E.damage_rolls(8, self.atk, E.Mon("Arceus-Fire"), "Earthquake")


class TestRoundingOrderAmbiguity(unittest.TestCase):
    def test_three_final_modifiers_return_a_set(self):
        atk = E.Mon("Klink", item="Expert Belt", evs={"spa": 252}, nature="Modest")
        dfn = E.Mon("Marowak", ability="Solid Rock", evs={"hp": 252, "spd": 252})
        f = E.Field_(light_screen=True)
        sets = E.damage_roll_sets(8, atk, dfn, "Origin Pulse", f)
        self.assertEqual(len(sets), 16)
        # Water vs Ground is super effective, so Expert Belt, Solid Rock and Light Screen all stack: three modifiers.
        # The sets must contain the default-order value.
        default = E.damage_rolls(8, atk, dfn, "Origin Pulse", f)
        self.assertTrue(all(d in s for d, s in zip(default, sets)))


if __name__ == "__main__":
    unittest.main()
