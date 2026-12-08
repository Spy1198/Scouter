"""Damage with the effects a replay shows as they happen, checked against the real Pokemon Showdown sim, and that the
log reader records them. fixtures/ev_damage_state_cases.json comes from:
    node tools/gen_state_damage_fixtures.js /path/to/pokemon-showdown fixtures/ev_damage_state_cases.json 2000 4242
"""
import json
import os
import unittest

import ev_infer as E
import ev_log
import ev_solve as V

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "ev_damage_state_cases.json")


def _mon(x):
    return E.Mon(x["species"], x["level"], x["evs"], x["ivs"], x["nature"], x["item"], x["ability"], x["boosts"],
                 x["status"], x.get("full", False), tera=x.get("tera"), paradox=x.get("paradox"),
                 flash_fire=x.get("flash_fire", False), fallen=x.get("fallen", 0))


class TestStatesAgainstShowdownSim(unittest.TestCase):
    def test_every_sim_roll_is_produced(self):
        with open(FIXTURE, encoding="utf-8") as fh:
            cases = json.load(fh)
        bad, done = [], 0
        for c in cases:
            field_ = E.Field_(c["weather"], knock_boost=c["move"] == "Knock Off" and bool(c["def"]["item"]))
            try:
                sets = E.damage_roll_sets(c["gen"], _mon(c["atk"]), _mon(c["def"]), c["move"], field_, c["crit"])
            except E.Unsupported:
                continue
            done += 1
            if any(want not in got for got, want in zip(sets, c["rolls"])):
                bad.append((c["move"], c["atk"]["species"], c["atk"]["ability"], c["def"]["ability"]))
        self.assertGreater(done, 1500)
        self.assertEqual(bad, [], f"{len(bad)} of {done} cases disagree with the sim: {bad[:3]}")


LOG = """|gen|9
|gametype|singles
|player|p1|alice
|player|p2|bob
|switch|p1a: Valiant|Iron Valiant, L100|100/100
|switch|p2a: Kingambit|Kingambit, L100, M|100/100
|-activate|p2a: Kingambit|ability: Supreme Overlord
|-start|p2a: Kingambit|fallen2|[silent]
|-enditem|p1a: Valiant|Booster Energy
|-start|p1a: Valiant|quarkdriveatk
|turn|1
|-terastallize|p2a: Kingambit|Flying
|move|p1a: Valiant|Close Combat|p2a: Kingambit
|-damage|p2a: Kingambit|40/100
|
|move|p2a: Kingambit|Iron Head|p1a: Valiant
|-damage|p1a: Valiant|30/100
|
"""


class TestLogStates(unittest.TestCase):
    def test_states_reach_the_hit(self):
        first, second = ev_log.parse_game(LOG, game_id="x").hits
        self.assertEqual((first["att"]["paradox"], first["dfn"]["tera_type"]), ("atk", "Flying"))
        self.assertEqual((second["att"]["fallen"], second["att"]["tera_type"]), (2, "Flying"))
        for hit in (first, second):
            self.assertTrue(V.make_hit(hit, True).preps)

    def test_tera_is_kept_when_the_switch_line_says_so(self):
        back = LOG + ("|switch|p2a: Ogerpon|Ogerpon-Wellspring-Tera, L100, F, tera:Water|100/100\n|turn|2\n"
                      "|move|p1a: Valiant|Close Combat|p2a: Ogerpon\n|-damage|p2a: Ogerpon|40/100\n|\n")
        self.assertEqual(ev_log.parse_game(back, game_id="x").hits[-1]["dfn"]["tera_type"], "Water")

    def test_other_stats(self):
        hit = ev_log.parse_game(LOG, game_id="x").hits[0]
        psyshock = V.make_hit(dict(hit, move="Psyshock"), True)
        self.assertEqual((psyshock.stat, psyshock.preps[0][0].a_stat), ("def", "spa"))
        press = V.make_hit(dict(hit, move="Body Press"), True)
        self.assertEqual((press.stat, press.preps[0][0].a_stat), ("def", "def"))

    def test_fixed_damage_bounds_hp(self):
        obs = {"att": {"level": 100}, "hp_before": 100, "hp_after": 75, "maxhp": 100}
        self.assertEqual([h for h in (300, 394, 400, 403, 450) if V.fixed_fits(obs, h)], [394, 400])


if __name__ == "__main__":
    unittest.main()
