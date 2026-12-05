"""Stage C tests: speed bounds from move order (hand-made turns with known answers; no network)."""
import unittest

import ev_infer as E
import ev_log


def view(species, *, boosts=None, status=None, item=None, ability=None, item_gone=False, hp=100, maxhp=100):
    return {"species": species, "level": 100, "item": item, "item_gone": item_gone, "ability": ability, "status": status,
            "boosts": boosts or {}, "types": None, "hp": hp, "maxhp": maxhp, "repeat": 0, "boosts_known": True,
            "dynamaxed": False, "forced_grounded": False, "lifted": False}


def event(first, p1, p2, m1="Earthquake", m2="Earthquake", *, tr=False, tw=None, weather=None, terrain=None, gen=8):
    return {"game": "g", "gen": gen, "turn": 3, "exact": True, "first_side": first, "second_side": "p2" if first == "p1" else "p1",
            "moves": {"p1": m1, "p2": m2},
            "snap": {"p1": p1, "p2": p2, "tailwind": tw or {"p1": False, "p2": False}, "trick_room": tr,
                     "weather": weather, "weather_unknown": False, "terrain": terrain, "gravity": False}}


def raw(species, ev, nature_mult, iv=31, gen=8):
    return E.calc_stat(E.species_info(gen, species)[0][5], ev, iv, 100, nature_mult)


LEFT = dict(item="Leftovers")


class TestOrderBounds(unittest.TestCase):
    def bounds(self, ev, side="p1"):
        stats, _ = E.analyse_order(ev, side)
        return min(stats), max(stats)

    def test_moving_second_to_a_slow_mon_gives_an_upper_bound(self):
        ev = event("p2", view("Snorlax", **LEFT), view("Ferrothorn", **LEFT))
        stats, _ = E.analyse_order(ev, "p1")
        self.assertLessEqual(max(stats), raw("Ferrothorn", 252, 1.1) + 1)
        self.assertNotIn(raw("Snorlax", 252, 1.1), stats)           # a max-speed Snorlax cannot be slower than any Ferrothorn
        self.assertIn(raw("Snorlax", 0, 0.9, iv=0), stats)

    def test_moving_first_against_a_fast_mon_gives_a_lower_bound(self):
        ev = event("p1", view("Garchomp", **LEFT), view("Dragapult", **LEFT))
        stats, _ = E.analyse_order(ev, "p1")
        self.assertGreaterEqual(min(stats), E.calc_stat(E.species_info(8, "Dragapult")[0][5], 0, 0, 100, 0.9) - 1)
        self.assertNotIn(raw("Garchomp", 0, 0.9, iv=0), stats)

    def test_truth_is_inside_for_several_matchups(self):
        checked = 0
        for t_ev, t_m, o_species in [(252, 1.1, "Corviknight"), (0, 1.0, "Pikachu"), (252, 1.0, "Heatran"), (4, 0.9, "Dragapult")]:
            t_raw = raw("Garchomp", t_ev, t_m)
            for o_ev, o_m in [(0, 0.9), (252, 1.1), (100, 1.0)]:
                o_raw = raw(o_species, o_ev, o_m)
                first = "p1" if t_raw >= o_raw else "p2"
                ev = event(first, view("Garchomp"), view(o_species, item="Leftovers", ability="Pressure"))
                out = E.analyse_order(ev, "p1")
                if out is not None:
                    checked += 1
                    self.assertIn(t_raw, out[0], (t_ev, t_m, o_species, o_ev, o_m))
        self.assertGreater(checked, 8)

    def test_trick_room_reverses_the_bounds(self):
        normal = self.bounds(event("p2", view("Garchomp", **LEFT), view("Heatran", **LEFT)))
        trick = self.bounds(event("p2", view("Garchomp", **LEFT), view("Heatran", **LEFT), tr=True))
        self.assertLess(normal[1], trick[1])          # normally "second" caps the stat; under Trick Room it does not
        # moving second to Shuckle under Trick Room would need to be FASTER than Shuckle: fine for Garchomp, impossible for a slower mon
        self.assertEqual(E.analyse_order(event("p2", view("Shuckle", **LEFT), view("Garchomp", **LEFT), tr=True), "p1")[0], frozenset())

    def test_paralysis_tailwind_and_boosts_move_the_bounds(self):
        opp = view("Heatran", **LEFT)
        plain = self.bounds(event("p2", view("Garchomp", **LEFT), opp))[1]
        par = self.bounds(event("p2", view("Garchomp", status="par", **LEFT), opp))[1]
        opp_tail = self.bounds(event("p2", view("Garchomp", **LEFT), opp, tw={"p1": False, "p2": True}))[1]
        slowed = self.bounds(event("p2", view("Garchomp", boosts={"spe": -1}, **LEFT), opp))[1]
        self.assertGreater(par, plain)          # halved speed: a higher raw stat can still be the slower one
        self.assertGreater(opp_tail, plain)     # the opponent's Tailwind raises how fast it may be
        self.assertGreater(slowed, plain)

    def test_a_revealed_scarf_counts_and_an_unseen_one_is_allowed_for(self):
        opp = view("Dragapult", **LEFT)
        scarfed = self.bounds(event("p2", view("Garchomp", item="Choice Scarf"), opp))[1]
        plain = self.bounds(event("p2", view("Garchomp", **LEFT), opp))[1]
        unknown = self.bounds(event("p2", view("Garchomp"), opp))[1]
        self.assertLess(scarfed, plain)
        self.assertEqual(unknown, plain)        # unknown item: an Iron Ball could hide a fast stat, so no tighter than plain
        opp_scarf = self.bounds(event("p2", view("Garchomp", **LEFT), view("Heatran", item="Choice Scarf")))[1]
        self.assertGreater(opp_scarf, self.bounds(event("p2", view("Garchomp", **LEFT), view("Heatran", **LEFT)))[1])

    def test_speed_abilities_in_weather_are_allowed_for(self):
        opp = view("Poliwrath", **LEFT)            # Swift Swim possible
        dry = self.bounds(event("p2", view("Garchomp", **LEFT), opp))[1]
        rain = self.bounds(event("p2", view("Garchomp", **LEFT), opp, weather="rain"))[1]
        self.assertGreater(rain, dry)

    def test_a_paradox_speed_boost_in_the_log_is_counted(self):
        lead = ["|gen|9", "|player|p1|A|1", "|player|p2|B|2",
                "|switch|p1a: Zamazenta|Zamazenta|100/100", "|switch|p2a: Great Tusk|Great Tusk|100/100",
                "|-enditem|p2a: Great Tusk|Booster Energy", "|-heal|p1a: Zamazenta|100/100|[from] item: Leftovers"]
        turn = ["|turn|1", "|move|p2a: Great Tusk|Earthquake|p1a: Zamazenta", "|move|p1a: Zamazenta|Crunch|p2a: Great Tusk",
                "|turn|2"]
        boost = ["|-activate|p2a: Great Tusk|ability: Protosynthesis|[fromitem]", "|-start|p2a: Great Tusk|protosynthesisspe"]
        fast = raw("Zamazenta", 252, 1.1, gen=9)                     # outspeeds any unboosted Great Tusk
        bounds = {}
        for name, extra in (("plain", []), ("boosted", boost),
                            ("ended", boost + ["|-end|p2a: Great Tusk|Protosynthesis|[silent]"]),
                            ("other stat", ["|-start|p2a: Great Tusk|protosynthesisatk"])):
            (ev,) = ev_log.parse_game("\n".join(lead + extra + turn)).speed_events
            bounds[name] = E.analyse_order(ev, "p1")[0]
        self.assertNotIn(fast, bounds["plain"])
        self.assertIn(fast, bounds["boosted"])
        self.assertEqual(bounds["ended"], bounds["plain"])
        self.assertEqual(bounds["other stat"], bounds["plain"])

    def test_priority_decides_so_there_is_no_speed_information(self):
        ev = event("p1", view("Garchomp"), view("Shuckle", **LEFT), m1="Aqua Jet", m2="Earthquake")
        self.assertIsNone(E.analyse_order(ev, "p1"))
        ev = event("p2", view("Garchomp"), view("Shuckle", **LEFT), m1="Earthquake", m2="Aqua Jet")
        self.assertIsNone(E.analyse_order(ev, "p1"))

    def test_order_that_contradicts_priority_is_refused(self):
        ev = event("p2", view("Garchomp"), view("Shuckle", **LEFT), m1="Aqua Jet", m2="Earthquake")
        with self.assertRaises(E.Unsupported):
            E.analyse_order(ev, "p1")

    def test_turn_order_breakers_are_refused_not_guessed(self):
        for opp, kw in [(view("Sableye"), {}), (view("Comfey"), {}), (view("Whimsicott"), {"m2": "Thunder Wave"}),
                        (view("Talonflame", hp=100, maxhp=100), {"m2": "Brave Bird"})]:
            with self.assertRaises(E.Unsupported, msg=opp["species"]):
                E.analyse_order(event("p1", view("Garchomp"), opp, **kw), "p1")
        with self.assertRaises(E.Unsupported):
            E.analyse_order(event("p1", view("Garchomp"), view("Shuckle"), m1="Grassy Glide"), "p1")

    def test_a_transformed_opponent_is_refused(self):
        copied = view("Ditto", **LEFT)
        copied["transformed"] = True
        with self.assertRaises(E.Unsupported):
            E.analyse_order(event("p1", view("Garchomp", **LEFT), copied), "p1")

    def test_unknown_speed_boosts_are_refused(self):
        bad = view("Garchomp")
        bad["boosts_known"] = False
        with self.assertRaises(E.Unsupported):
            E.analyse_order(event("p1", bad, view("Shuckle", **LEFT)), "p1")


class TestInferSpeed(unittest.TestCase):
    def test_turns_combine_by_intersection_and_conflicts_are_flagged(self):
        e1 = event("p2", view("Snorlax", **LEFT), view("Ferrothorn", **LEFT))
        e2 = event("p2", view("Snorlax", **LEFT), view("Heatran", **LEFT))
        one = E.infer_speed([(e1, "p1")])
        both = E.infer_speed([(e1, "p1"), (e2, "p1")])
        self.assertTrue(both.possible <= one.possible)
        self.assertEqual(both.informative, 2)
        fast = event("p1", view("Snorlax", **LEFT), view("Pikachu", **LEFT))
        clash = E.infer_speed([(e1, "p1"), (fast, "p1")])
        self.assertTrue(clash.conflict)               # slower than any Ferrothorn AND faster than any Pikachu: impossible

    def test_no_data_and_skips(self):
        self.assertIsNone(E.infer_speed([]).possible)
        r = E.infer_speed([(event("p1", view("Garchomp"), view("Sableye")), "p1")])
        self.assertIsNone(r.possible)
        self.assertEqual(sum(r.skipped.values()), 1)

    def test_candidates_and_ranking_stay_inside_the_possible_set(self):
        e = event("p2", view("Snorlax", **LEFT), view("Ferrothorn", **LEFT))
        r = E.infer_speed([(e, "p1")])
        self.assertTrue(E.speed_candidates(r.possible, 8, "Snorlax"))
        ranked = E.likely_speed(r, 8, "Snorlax", top=5)
        self.assertTrue(ranked)
        for x in ranked:
            self.assertIn(x["stat"], r.possible)


class TestParserTurnOrder(unittest.TestCase):
    HEAD = ("|gametype|singles\n|player|p1|A|1|\n|player|p2|B|2|\n|gen|8\n|switch|p1a: Garchomp|Garchomp, M|420/420\n"
            "|switch|p2a: Heatran|Heatran, M|386/386\n")

    def events(self, body):
        return ev_log.parse_game(self.HEAD + body, game_id="x").speed_events

    def test_first_two_moves_of_a_turn(self):
        ev = self.events("|turn|1\n|move|p2a: Heatran|Magma Storm|p1a: Garchomp\n|-damage|p1a: Garchomp|300/420\n"
                         "|move|p1a: Garchomp|Earthquake|p2a: Heatran\n|-damage|p2a: Heatran|100/386\n|upkeep\n|turn|2\n")
        self.assertEqual(len(ev), 1)
        self.assertEqual((ev[0]["first_side"], ev[0]["second_side"], ev[0]["turn"], ev[0]["game"]), ("p2", "p1", 1, "x"))
        self.assertEqual(ev[0]["moves"], {"p2": "Magma Storm", "p1": "Earthquake"})

    def test_state_is_the_one_at_turn_start(self):
        ev = self.events("|-weather|RainDance\n|-sidestart|p1: A|move: Tailwind\n|turn|1\n|move|p1a: Garchomp|Swords Dance|p1a: Garchomp\n"
                         "|-boost|p1a: Garchomp|atk|2\n|move|p2a: Heatran|Flamethrower|p1a: Garchomp\n|-damage|p1a: Garchomp|300/420\n")
        s = ev[0]["snap"]
        self.assertEqual((s["weather"], s["tailwind"]), ("rain", {"p1": True, "p2": False}))
        self.assertEqual(s["p1"]["boosts"]["atk"], 0)

    def test_switches_cant_called_moves_and_megas_make_the_turn_unreadable(self):
        for body in ("|turn|1\n|switch|p1a: Heatran|Heatran, M|386/386\n|move|p2a: Heatran|Flamethrower|p1a: Heatran\n",
                     "|turn|1\n|cant|p1a: Garchomp|par\n|move|p2a: Heatran|Flamethrower|p1a: Garchomp\n",
                     "|turn|1\n|move|p1a: Garchomp|Earthquake|p2a: Heatran|[from]move: Sleep Talk\n|move|p2a: Heatran|Flamethrower|p1a: Garchomp\n",
                     "|turn|1\n|detailschange|p1a: Garchomp|Garchomp-Mega\n|move|p1a: Garchomp|Earthquake|p2a: Heatran\n|move|p2a: Heatran|Flamethrower|p1a: Garchomp\n",
                     "|turn|1\n|move|p1a: Garchomp|Earthquake|p2a: Heatran\n|-activate|p2a: Heatran|item: Quick Claw\n|move|p2a: Heatran|Flamethrower|p1a: Garchomp\n",
                     "|turn|1\n|move|p1a: Garchomp|Earthquake|p2a: Heatran\n"):
            self.assertEqual(self.events(body), [], body)

    def test_pivot_switches_do_not_spoil_the_pair(self):
        ev = self.events("|turn|1\n|move|p1a: Garchomp|U-turn|p2a: Heatran\n|-damage|p2a: Heatran|300/386\n"
                         "|switch|p1a: Heatran|Heatran, M|386/386|[from] U-turn\n|move|p2a: Heatran|Flamethrower|p1a: Heatran\n")
        self.assertEqual(len(ev), 1)

    def test_illusion_game_drops_the_events(self):
        ev = ev_log.parse_game(self.HEAD + "|turn|1\n|move|p2a: Heatran|Magma Storm|p1a: Garchomp\n|move|p1a: Garchomp|Earthquake|p2a: Heatran\n"
                               "|replace|p1a: Zorua|Zorua, M\n").speed_events
        self.assertEqual(ev, [])


if __name__ == "__main__":
    unittest.main()
