"""Damage with the effects a replay shows as they happen, checked against the real Pokemon Showdown sim, and that the
log reader records them. fixtures/ev_damage_state_cases.json comes from:
    node tools/gen_state_damage_fixtures.js /path/to/pokemon-showdown fixtures/ev_damage_state_cases.json 3000 4242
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
                 flash_fire=x.get("flash_fire", False), fallen=x.get("fallen", 0), pinch=x.get("pinch", False),
                 moved_last=x.get("moved_last", False), pursuit=x.get("pursuit", False), hp_type=x.get("hp_type"),
                 hit_no=x.get("hit_no", 1))


def _rolls_of(c, atk, field_):
    """Like damage_roll_sets, but multi-hit moves are allowed: the solver reads them one hit at a time."""
    p = E._prepare(c["gen"], _mon(atk), _mon(c["def"]), c["move"], field_, c["crit"], all_orders=True,
                   allow_flags=frozenset(("multi",)))
    return [E._roll_values(p, _mon(atk).stat(c["gen"], p.a_stat), _mon(c["def"]).stat(c["gen"], p.d_stat), r) for r in range(16)]


class TestStatesAgainstShowdownSim(unittest.TestCase):
    def test_every_sim_roll_is_produced(self):
        with open(FIXTURE, encoding="utf-8") as fh:
            cases = json.load(fh)
        bad, done = [], 0
        for c in cases:
            field_ = E.Field_(c["weather"], knock_boost=c["move"] == "Knock Off" and bool(c["def"]["item"]))
            try:
                atk = dict(c["atk"], full=c["atk_full"])
                sets = _rolls_of(c, atk, field_)
            except E.Unsupported:
                continue
            done += 1
            if any(want not in got for got, want in zip(sets, c["rolls"])):
                bad.append((c["move"], c["atk"]["species"], c["atk"]["ability"], c["def"]["ability"]))
        self.assertGreater(done, 2500)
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

    def test_an_eaten_berry_stays_gone(self):
        ate = LOG + ("|-enditem|p1a: Valiant|Sitrus Berry|[eat]\n|-heal|p1a: Valiant|55/100|[from] item: Sitrus Berry\n|turn|2\n"
                     "|move|p1a: Valiant|Close Combat|p2a: Kingambit\n|-damage|p2a: Kingambit|10/100\n|\n")
        att = ev_log.parse_game(ate, game_id="x").hits[-1]["att"]
        self.assertTrue(att["item_gone"])
        self.assertIsNone(att["item"])

    def test_other_stats(self):
        hit = ev_log.parse_game(LOG, game_id="x").hits[0]
        psyshock = V.make_hit(dict(hit, move="Psyshock"), True)
        self.assertEqual((psyshock.stat, psyshock.preps[0][0].a_stat), ("def", "spa"))
        press = V.make_hit(dict(hit, move="Body Press"), True)
        self.assertEqual((press.stat, press.preps[0][0].a_stat), ("def", "def"))

    def test_fixed_damage_bounds_hp(self):
        obs = {"att": {"level": 100}, "hp_before": 100, "hp_after": 75, "maxhp": 100}
        self.assertEqual([h for h in (300, 394, 400, 403, 450) if V.fixed_fits(obs, h)], [394, 400])


class TestLikelihoodShortcut(unittest.TestCase):
    """Taken.likelihood only looks at the damage values that can match; it must equal looking at all of them."""

    def test_same_as_the_long_way(self):
        hit = V.make_hit(ev_log.parse_game(LOG, game_id="x").hits[1], True)
        d_values = list(range(180, 320, 7))
        for before, after in ((100, 30), (45, 1), (30, 0), (99, 98), (60, 59)):
            hit.obs.update(hp_before=before, hp_after=after)
            taken = V.Taken(hit, d_values, (200, 400, [(250, .5), (370, .5)]))
            for max_hp in (260, 289, 341):
                a, b, c, e, ko = taken.span(max_hp)
                for i in range(len(d_values)):
                    full = 0.0
                    for dmg, weight in taken.hist(i).items():
                        count = (min(b, dmg) - a + 1) if ko else (min(b, e + dmg) - max(a, c + dmg) + 1)
                        if count > 0:
                            full += weight * count / (b - a + 1)
                    self.assertAlmostEqual(taken.likelihood(max_hp, i), full, places=12)


if __name__ == "__main__":
    unittest.main()
