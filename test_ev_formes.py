"""Hits in another forme, and the replay reading that wrong EV ranges were traced to."""
import unittest

import ev_solve
import team_reveals


class FormeTests(unittest.TestCase):
    def test_blade_forme_maps_to_its_own_stats(self):
        solver = ev_solve.Solver(8, "Aegislash")
        values, of = solver.forme_values("Aegislash-Blade", "atk")
        low = of[solver._index("atk", 0, 1.0)]
        self.assertIn(ev_solve._stat_value(8, "Aegislash-Blade", "atk", 0, 1.0, 100), [values[j] for j in low])
        self.assertGreater(values[low[0]], solver.values["atk"][solver._index("atk", 252, 1.1)])

    def test_every_spread_of_a_mega_is_covered(self):
        solver = ev_solve.Solver(7, "Scizor")
        values, of = solver.forme_values("Scizor-Mega", "def")
        for ev in ev_solve.EVS:
            for mult in ev_solve.MULTS:
                got = ev_solve._stat_value(7, "Scizor-Mega", "def", ev, mult, 100)
                self.assertIn(got, [values[j] for j in of[solver._index("def", ev, mult)]])

    def test_same_stat_needs_no_mapping(self):
        solver = ev_solve.Solver(7, "Scizor")
        self.assertIsNone(solver.forme_values("Scizor", "atk"))
        self.assertIsNone(solver.forme_values("Scizor-Mega", "hp"))

    def test_opponent_may_have_zero_attack_ivs_unless_it_attacks_with_that_stat(self):
        obs = {"gen": 6, "att": {"species": "Giratina"}, "move": "Dragon Tail"}
        lowest = lambda moves: ev_solve.attacker_points(obs, "atk", moves, None)[0]
        self.assertEqual(lowest(["Dragon Tail", "Will-O-Wisp"]), ev_solve.E.calc_stat(100, 0, 0, 100, 0.9))
        self.assertEqual(lowest(["Dragon Tail", "Earthquake"]), ev_solve.E.calc_stat(100, 0, 31, 100, 0.9))


class CursedBodyTests(unittest.TestCase):
    def test_ability_belongs_to_the_pokemon_that_has_it(self):
        log = "\n".join([
            "|player|p1|Alice|1", "|player|p2|Bob|2", "|gen|8",
            "|switch|p1a: Mamoswine|Mamoswine, M|100/100", "|switch|p2a: Dragapult|Dragapult, F|100/100",
            "|turn|1", "|move|p1a: Mamoswine|Earthquake|p2a: Dragapult", "|-damage|p2a: Dragapult|50/100",
            "|-start|p1a: Mamoswine|Disable|Earthquake|[from] ability: Cursed Body|[of] p2a: Dragapult",
        ])
        reveals = team_reveals.extract_reveals(log)
        self.assertEqual(reveals["p2"][0]["ability"], "Cursed Body")
        self.assertFalse(reveals["p1"][0]["ability"])


if __name__ == "__main__":
    unittest.main()
