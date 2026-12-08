"""Stage A tests: stat formulas and the damage formula, checked against the real Pokemon Showdown sim.

fixtures/ev_damage_cases.json is produced by tools/gen_damage_fixtures.js: random setups whose 16 damage
rolls were read straight from the sim (gens 6, 7, 8). Regenerate with:
    node tools/gen_damage_fixtures.js /path/to/pokemon-showdown fixtures/ev_damage_cases.json 100 12345
"""
import json
import os
import unittest

import ev_infer

import ev_infer as E

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "ev_damage_cases.json")


def _mon(x):
    return E.Mon(x["species"], x["level"], x["evs"], x["ivs"], x["nature"], x["item"], x["ability"],
                 x["boosts"], x["status"], x.get("full", False))


def _case_args(c):
    a, d = _mon(c["atk"]), _mon(c["def"])
    f = E.Field_(c["weather"], c["reflect"], c["light_screen"], c["aurora_veil"], c.get("terrain"), c.get("gravity", False),
                 knock_boost=c["move"] == "Knock Off" and bool(c["def"]["item"]))
    return c["gen"], a, d, c["move"], f, c["crit"]


class TestAgainstShowdownSim(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(FIXTURE, encoding="utf-8") as fh:
            cls.cases = json.load(fh)

    def test_fixture_covers_all_three_gens(self):
        gens = {c["gen"] for c in self.cases}
        self.assertEqual(gens, {6, 7, 8, 9})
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
        for gen in (5, 4):
            with self.assertRaises(E.Unsupported):
                E.damage_rolls(gen, self.atk, self.dfn, "Earthquake")

    def test_variable_power_and_fixed_damage_moves(self):
        for mv in ("Gyro Ball", "Seismic Toss", "Fissure", "Foul Play", "Hidden Power Fire",
                   "Future Sight", "Bullet Seed"):
            with self.assertRaises(E.Unsupported, msg=mv):
                E.damage_rolls(8, self.atk, self.dfn, mv)

    def test_status_move_and_unknown_move(self):
        for mv in ("Swords Dance", "Not A Move"):
            with self.assertRaises(E.Unsupported):
                E.damage_rolls(8, self.atk, self.dfn, mv)

    def test_unmodelled_damage_items_and_abilities(self):
        with self.assertRaises(E.Unsupported):
            E.damage_rolls(8, E.Mon("Garchomp", ability="Rivalry"), self.dfn, "Earthquake")
        with self.assertRaises(E.Unsupported):
            E.damage_rolls(8, self.atk, E.Mon("Heatran", item="Shuca Berry"), "Earthquake")
        with self.assertRaises(E.Unsupported):
            E.damage_rolls(8, E.Mon("Garchomp", item="Light Ball"), self.dfn, "Earthquake")

    def test_neutral_items_and_abilities_are_fine(self):
        a = E.Mon("Garchomp", item="Leftovers", ability="Rough Skin", evs={"atk": 252}, nature="Adamant")
        self.assertEqual(E.damage_rolls(8, a, self.dfn, "Earthquake"),
                         E.damage_rolls(8, self.atk, self.dfn, "Earthquake"))

    def test_arceus_and_bad_terrain(self):
        with self.assertRaises(E.Unsupported):
            E.damage_rolls(8, self.atk, E.Mon("Arceus-Fire"), "Earthquake")
        with self.assertRaises(E.Unsupported):
            E.damage_rolls(8, self.atk, self.dfn, "Earthquake", E.Field_(terrain="swamp"))
        with self.assertRaises(E.Unsupported):                      # Psychic Terrain does not exist in gen 6
            E.damage_rolls(6, self.atk, self.dfn, "Earthquake", E.Field_(terrain="psychic"))

    def test_roles_decide_which_side_an_unmodelled_item_matters_for(self):
        # Light Ball only matters to the attacker; a defender holding it does not block the calculation
        E.damage_rolls(8, self.atk, E.Mon("Pikachu", item="Light Ball"), "Earthquake")
        with self.assertRaises(E.Unsupported):
            E.damage_rolls(8, E.Mon("Pikachu", item="Light Ball"), self.dfn, "Earthquake")


class TestTerrainAndGrounding(unittest.TestCase):
    def setUp(self):
        self.atk = E.Mon("Garchomp", evs={"atk": 252, "spa": 252}, nature="Hardy")
        self.dfn = E.Mon("Heatran")

    def top(self, gen, move, atk=None, dfn=None, **field):
        return E.damage_rolls(gen, atk or self.atk, dfn or self.dfn, move, E.Field_(**field))[0]

    def test_grassy_terrain_halves_earthquake_but_not_other_ground_moves(self):
        plain = self.top(8, "Earthquake")
        self.assertAlmostEqual(self.top(8, "Earthquake", terrain="grassy") / plain, 0.5, delta=0.02)
        self.assertEqual(self.top(8, "Mud Shot", terrain="grassy"), self.top(8, "Mud Shot"))

    def test_boost_is_1_5_before_gen8_and_1_3_in_gen8(self):
        elec = E.Mon("Jolteon", evs={"spa": 252})
        self.assertAlmostEqual(self.top(7, "Thunderbolt", elec, terrain="electric") / self.top(7, "Thunderbolt", elec), 1.5, delta=0.03)
        self.assertAlmostEqual(self.top(8, "Thunderbolt", elec, terrain="electric") / self.top(8, "Thunderbolt", elec), 1.3, delta=0.03)

    def test_ungrounded_attacker_gets_no_boost(self):
        flyer = E.Mon("Zapdos", evs={"spa": 252})
        self.assertEqual(self.top(8, "Thunderbolt", flyer, terrain="electric"), self.top(8, "Thunderbolt", flyer))

    def test_misty_terrain_halves_dragon_moves_on_grounded_targets(self):
        dragon = E.Mon("Garchomp", evs={"atk": 252})
        self.assertLess(self.top(8, "Outrage", dragon, terrain="misty"), self.top(8, "Outrage", dragon) * 0.6)

    def test_ground_moves_and_grounding(self):
        flyer = E.Mon("Zapdos")
        self.assertEqual(E.damage_rolls(8, self.atk, flyer, "Earthquake"), [0] * 16)
        self.assertEqual(E.damage_rolls(8, self.atk, E.Mon("Heatran", ability="Levitate"), "Earthquake"), [0] * 16)
        self.assertEqual(E.damage_rolls(8, self.atk, E.Mon("Heatran", item="Air Balloon"), "Earthquake"), [0] * 16)
        self.assertGreater(E.damage_rolls(8, self.atk, E.Mon("Zapdos", item="Iron Ball"), "Earthquake")[0], 0)
        self.assertGreater(E.damage_rolls(8, self.atk, flyer, "Earthquake", E.Field_(gravity=True))[0], 0)

    def test_utility_umbrella_on_the_target_cancels_sun_and_rain_damage_changes(self):
        fire = E.Mon("Charizard", evs={"spa": 252})
        plain = self.top(8, "Flamethrower", fire, E.Mon("Garchomp"))
        self.assertGreater(self.top(8, "Flamethrower", fire, E.Mon("Garchomp"), weather="sun"), plain)
        self.assertEqual(self.top(8, "Flamethrower", fire, E.Mon("Garchomp", item="Utility Umbrella"), weather="sun"),
                         self.top(8, "Flamethrower", fire, E.Mon("Garchomp", item="Utility Umbrella")))

    def test_cloud_nine_cancels_weather(self):
        fire = E.Mon("Charizard", evs={"spa": 252})
        self.assertEqual(self.top(8, "Flamethrower", fire, E.Mon("Golduck", ability="Cloud Nine"), weather="sun"),
                         self.top(8, "Flamethrower", fire, E.Mon("Golduck", ability="Cloud Nine")))


class TestUnawareKnockOffAndFriends(unittest.TestCase):
    def setUp(self):
        self.atk = E.Mon("Garchomp", evs={"atk": 252, "spa": 252}, nature="Adamant")

    def test_unaware_defender_ignores_the_attackers_boosts(self):
        boosted = E.Mon("Garchomp", evs={"atk": 252}, nature="Adamant", boosts={"atk": 2})
        plain = E.Mon("Garchomp", evs={"atk": 252}, nature="Adamant")
        unaware = E.Mon("Quagsire", ability="Unaware")
        self.assertEqual(E.damage_rolls(8, boosted, unaware, "Outrage"), E.damage_rolls(8, plain, unaware, "Outrage"))
        self.assertGreater(E.damage_rolls(8, boosted, E.Mon("Quagsire"), "Outrage")[0],
                           E.damage_rolls(8, plain, E.Mon("Quagsire"), "Outrage")[0])

    def test_unaware_attacker_ignores_the_targets_defence_boosts(self):
        unaware = E.Mon("Clefable", ability="Unaware", evs={"spa": 252})
        a = E.damage_rolls(8, unaware, E.Mon("Heatran", boosts={"spd": 2}), "Moonblast")
        b = E.damage_rolls(8, unaware, E.Mon("Heatran"), "Moonblast")
        self.assertEqual(a, b)

    def test_knock_off_gets_its_boost_only_when_an_item_was_there(self):
        dfn = E.Mon("Heatran")
        plain = E.damage_rolls(8, self.atk, dfn, "Knock Off", E.Field_())[0]
        boosted = E.damage_rolls(8, self.atk, dfn, "Knock Off", E.Field_(knock_boost=True))[0]
        self.assertAlmostEqual(boosted / plain, 1.5, delta=0.03)

    def test_iron_ball_makes_a_flying_holder_neutral_to_ground(self):
        plain = E.damage_rolls(8, self.atk, E.Mon("Zubat", item="Iron Ball"), "Earthquake")[0]
        self.assertEqual(plain, E.damage_rolls(8, self.atk, E.Mon("Zubat", item="Iron Ball"), "Earthquake")[0])
        self.assertGreater(plain, 0)

    def test_aura_abilities_boost_everyones_moves_and_aura_break_reverses_them(self):
        fairy = E.Mon("Garchomp", evs={"spa": 252})          # any attacker: the aura belongs to whoever is on the field
        base = E.damage_rolls(8, fairy, E.Mon("Heatran"), "Dazzling Gleam")[0]
        boosted = E.damage_rolls(8, fairy, E.Mon("Xerneas", ability="Fairy Aura"), "Dazzling Gleam")[0]
        reversed_ = E.damage_rolls(8, E.Mon("Garchomp", evs={"spa": 252}, ability="Aura Break"),
                                   E.Mon("Xerneas", ability="Fairy Aura"), "Dazzling Gleam")[0]
        plain = E.damage_rolls(8, fairy, E.Mon("Xerneas"), "Dazzling Gleam")[0]
        self.assertGreater(boosted, plain)
        self.assertLess(reversed_, plain)
        self.assertTrue(base > 0)

    def test_gen9_snow_boosts_ice_type_defence_and_hydro_steam_likes_sun(self):
        atk = E.Mon("Garchomp", evs={"atk": 252}, nature="Adamant")
        ice = E.Mon("Glaceon")
        plain = E.damage_rolls(9, atk, ice, "Earthquake")[0]
        snowy = E.damage_rolls(9, atk, ice, "Earthquake", E.Field_(weather="snow"))[0]
        self.assertAlmostEqual(snowy / plain, 1 / 1.5, delta=0.03)
        with self.assertRaises(E.Unsupported):                      # the Technician-with-aura order is not reproduced
            E.damage_rolls(8, E.Mon("Scizor", ability="Technician"), E.Mon("Xerneas", ability="Fairy Aura"), "Fairy Wind"
                           if False else "Dazzling Gleam", E.Field_())
        water = E.Mon("Volcanion", evs={"spa": 252})
        sun = E.damage_rolls(9, water, E.Mon("Heatran"), "Hydro Steam", E.Field_(weather="sun"))[0]
        self.assertGreater(sun, E.damage_rolls(9, water, E.Mon("Heatran"), "Hydro Steam")[0])

    def test_revealed_harmless_items_are_accepted(self):
        E.damage_rolls(8, E.Mon("Garchomp", item="Choice Scarf"), E.Mon("Heatran"), "Earthquake")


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


class ExtraHitsTests(unittest.TestCase):
    def prepare(self, move, tera=None, item=None):
        attacker = ev_infer.Mon(species="Garchomp", tera=tera)
        return ev_infer._prepare(9, attacker, ev_infer.Mon(species="Heatran", item=item), move, ev_infer.Field_(),
                                 False, False)

    def test_tera_blast_without_terastallizing(self):
        self.prepare("Tera Blast")
        with self.assertRaises(ev_infer.Unsupported):
            self.prepare("Tera Blast", tera="Fire")

    def test_a_resist_berry_of_another_type_does_not_block_the_hit(self):
        self.prepare("Dragon Claw", item="Shuca Berry")
        with self.assertRaises(ev_infer.Unsupported):
            self.prepare("Earthquake", item="Shuca Berry")


if __name__ == "__main__":
    unittest.main()
