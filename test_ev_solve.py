"""ev_solve: the damage engine against @smogon/calc, reading percent HP, the solver on sim battles with known spreads."""
import test_support  # noqa: F401  (stdin guard)
import gzip
import json
import os
import tempfile
import unittest
from unittest import mock

import ev_infer as E
import ev_solve
import ev_truth
import team_finder
from team_reveals import extract_reveals, family

HERE = os.path.dirname(os.path.abspath(__file__))


class AgainstSmogonCalc(unittest.TestCase):
    """50 values from the official @smogon/calc 0.12.0 (gens 8 and 9)."""

    def test_every_case_matches(self):
        with open(os.path.join(HERE, "fixtures", "smogon_calc_cases.json")) as fh:
            cases = json.load(fh)
        self.assertGreaterEqual(len(cases), 20)
        for case in cases:
            gen = case["gen"]
            sides = []
            for who, boosts in (("a", case["boosts"]), ("d", case["dboosts"])):
                spec = case["aset" if who == "a" else "dset"]
                ability = spec.get("ability")
                if ability in ("Infiltrator", "Flash Fire"):   # no effect on this case's damage
                    ability = "Illuminate"
                sides.append(E.Mon(species=case["att" if who == "a" else "dfn"], level=100, evs=spec.get("evs") or {},
                                   ivs={}, nature=spec.get("nature") or "Hardy", item=spec.get("item"),
                                   ability=ability, boosts=boosts or {}, full_hp=True))
            att, dfn = sides
            field_ = E.Field_(weather=(case["weather"] or "").lower() or None,
                              terrain=(case["terrain"] or "").lower() or None, reflect=case["screen"] == "def",
                              light_screen=case["screen"] == "spd", knock_boost=case["move"] == "Knock Off"
                              and bool(case["dset"].get("item")))
            with self.subTest(att=case["att"], move=case["move"], dfn=case["dfn"]):
                prep = ev_solve.prepare(gen, att, dfn, case["move"], field_, case["crit"])
                got = ev_solve.damage_values(prep, att.stat(gen, prep.a_stat), dfn.stat(gen, prep.d_stat))
                self.assertEqual(sorted(got), case["damage"])


class KnockOff(unittest.TestCase):
    def obs(self, **change):
        view = lambda species, item=None: {"species": species, "level": 100, "item": item, "item_gone": False,
                                           "ability": None, "status": None, "boosts": dict.fromkeys(
                                               ("atk", "def", "spa", "spd", "spe"), 0), "types": None, "hp": 100,
                                           "maxhp": 100, "repeat": 0, "forced_grounded": False, "lifted": False}
        base = {"gen": 9, "game": "g", "move": "Knock Off", "crit": False, "weather": None, "terrain": None,
                "gravity": False, "screens_def": [], "hp_before": 100, "hp_after": 59, "maxhp": 100, "exact": False,
                "att_recoil_life_orb": False, "knock_off_item": None, "sticky_hold": False,
                "att": view("Clefable", "Leftovers"), "dfn": view("Ceruledge")}
        if "item" in change:
            base["dfn"] = view("Ceruledge", change.pop("item"))
        return dict(base, **change)

    def power(self, obs):
        return ev_solve.make_hit(obs, False).preps[0][0].bp

    def test_a_popped_air_balloon_still_gave_the_boost(self):
        self.assertGreater(self.power(self.obs(item="Air Balloon")), self.power(self.obs()))

    def test_a_ko_with_an_unknown_item_is_not_used(self):
        with self.assertRaises(E.Unsupported):
            ev_solve.make_hit(self.obs(hp_after=0), False)

    def test_a_user_that_fainted_first_shows_nothing_about_the_item(self):
        with self.assertRaises(E.Unsupported):
            ev_solve.make_hit(self.obs(att_fainted=True), False)
        self.assertGreater(self.power(self.obs(knock_off_item="Weakness Policy")), self.power(self.obs()))


class PercentHp(unittest.TestCase):
    def test_window_holds_exactly_the_values_that_print_that_percent(self):
        for max_hp in (252, 341, 404, 714):
            shown = {h: (100 if h == max_hp else min(99, -(-100 * h // max_hp))) for h in range(1, max_hp + 1)}
            for percent in set(shown.values()):
                lo, hi = ev_solve.hp_window(percent, max_hp, False)
                self.assertEqual([h for h, s in shown.items() if s == percent], list(range(lo, hi + 1)))

    def test_no_evidence_leaves_the_stat_blank_and_invents_no_spread(self):
        text = "\n".join(["|gen|8", "|player|p1|Alice|1", "|player|p2|Bob|2", "|poke|p1|Melmetal|",
                          "|switch|p1a: Melmetal|Melmetal|100/100", "|switch|p2a: Blissey|Blissey|100/100"])
        members = team_finder.aggregate([extract_reveals(text)["p1"]])
        solution = ev_solve.solve_team(8, members, [{"replay_id": "a", "player": "Alice"}], {"a": text}.get)
        paste = ev_solve.team_paste(members, solution)
        self.assertIn("no evidence (left blank): HP, Atk, Def, SpA, SpD, Spe", paste)
        self.assertNotIn("EVs:", paste)
        self.assertNotIn("Nature", paste)


def sim_team(player):
    logs = {str(i): ev_truth.to_percent_log(b["log"]) for i, b in enumerate(player["battles"])}
    matches, teams = [], []
    for rid in logs:
        reveals = extract_reveals(logs[rid])
        wanted = {family(m["species"]) for m in player["team"]}
        side = max(("p1", "p2"), key=lambda s: len({family(m["species"]) for m in reveals[s]} & wanted))
        matches.append({"replay_id": rid, "player": reveals["players"][side]})
        teams.append(reveals[side])
    return team_finder.aggregate(teams), matches, logs


class SimBattles(unittest.TestCase):
    """Real simulator battles with random spreads: the true EV must be inside nearly every range shown."""

    def test_ranges_hold_the_truth_and_spreads_are_legal_and_cached(self):
        with gzip.open(os.path.join(HERE, "fixtures", "ev_truth_battles.json.gz")) as fh:
            players = json.load(fh)["players"][:8]
        shown = inside = 0
        for player in players:
            gen = player["gen"]
            members, matches, logs = sim_team(player)
            with tempfile.TemporaryDirectory() as cache:
                solution = ev_solve.team_solution(gen, members, matches, logs.get, cache)
                self.assertEqual(len(os.listdir(cache)), 1)
                self.assertEqual(ev_solve.team_solution(gen, members, matches, lambda rid: None, cache),
                                 json.loads(json.dumps(solution)))
            for member in player["team"]:
                found = solution.get(family(member["species"]))
                if not found:
                    continue
                self.assertLessEqual(sum(found["evs"].values()), 508)
                self.assertTrue(all(0 <= ev <= 252 and ev % 4 == 0 for ev in found["evs"].values()))
                for stat, ev in member["evs"].items():
                    r = found["ranges"][stat]
                    if r["label"] == "no evidence":
                        self.assertNotIn(stat, found["evs"])
                        continue
                    shown += 1
                    inside += r["lo"] <= min(252, ev) // 4 * 4 <= r["hi"]
        self.assertGreater(shown, 20)
        self.assertGreaterEqual(inside / shown, 0.95)


class TotalLimit(unittest.TestCase):
    def test_a_stat_cannot_take_what_the_others_need(self):
        def r(lo, hi, label="constrained"):
            return {"lo": lo, "hi": hi, "label": label}
        ranges = {"hp": r(248, 252, "locked"), "def": r(200, 252), "spd": r(0, 252), "spe": r(0, 252, "no evidence")}
        ev_solve.Solver._cap_to_total(ranges)
        self.assertEqual((ranges["spd"]["hi"], ranges["def"]["hi"], ranges["hp"]["hi"]), (60, 252, 252))
        self.assertEqual(ranges["spe"]["hi"], 252)             # blank stays blank


class SideBySide(unittest.TestCase):
    def jobs(self, count):
        with gzip.open(os.path.join(HERE, "fixtures", "ev_truth_battles.json.gz")) as fh:
            players = json.load(fh)["players"][:count]
        jobs, logs = [], {}
        for n, player in enumerate(players):
            members, matches, own = sim_team(player)
            logs.update({f"{n}-{rid}": text for rid, text in own.items()})
            jobs.append((player["gen"], members, [dict(m, replay_id=f"{n}-{m['replay_id']}") for m in matches]))
        return jobs, logs

    def test_same_answers_as_one_at_a_time_and_cached(self):
        jobs, logs = self.jobs(3)
        with tempfile.TemporaryDirectory() as cache, mock.patch.object(ev_solve, "WORKERS", 3):
            done = ev_solve.solve_together(jobs, logs.get, cache)
            self.assertEqual(sorted(done), [0, 1, 2])
            for i, (gen, members, matches) in enumerate(jobs):
                self.assertEqual(done[i], ev_solve.solve_team(gen, members, matches, logs.get))
            self.assertEqual(len(os.listdir(cache)), 3)
            self.assertEqual(ev_solve.solve_together(jobs, logs.get, cache), {})     # nothing left to solve

    def test_games_are_read_newest_first_whatever_order_they_come_in(self):
        jobs, logs = self.jobs(1)
        gen, members, matches = jobs[0]
        dated = [dict(m, uploadtime=1000 + i) for i, m in enumerate(matches)]
        self.assertEqual(ev_solve.solve_team(gen, members, dated, logs.get),
                         ev_solve.solve_team(gen, members, dated[::-1], logs.get))
        self.assertEqual([m["uploadtime"] for m in sorted(dated, key=ev_solve._newest_key, reverse=True)][:2],
                         [1000 + len(dated) - 1, 1000 + len(dated) - 2])

    def test_out_of_time_or_broken_is_left_to_the_caller(self):
        jobs, logs = self.jobs(2)
        with mock.patch.object(ev_solve, "WORKERS", 2):
            self.assertEqual(ev_solve.solve_together(jobs, logs.get, None, deadline=0.0), {})
            self.assertEqual(ev_solve.solve_together(jobs, mock.Mock(side_effect=OSError), None), {})


class TestUsualOffence(unittest.TestCase):
    """A stat the usage statistics show the same almost always (gen 8 OU Weavile's 252 Attack) gets most of the
    weight; the limits stay wide, as some sets differ. A stat whose investment varies (Buzzwole's Attack) has none."""

    def test_weavile_attack_is_maxed_and_buzzwole_attack_is_not(self):
        lo, hi, points = ev_solve.usual_offence(8, "gen8ou", "Weavile", "atk")
        self.assertEqual((lo, hi), (337, 372))                 # 252 EVs (and up to 8 fewer), Jolly to Adamant
        main = sum(w for v, w in points if v in (339, 372))
        self.assertGreater(main, 0.6)
        self.assertAlmostEqual(sum(w for _, w in points), 1.0)
        self.assertIsNone(ev_solve.usual_offence(8, "gen8ou", "Buzzwole", "atk"))
        self.assertIsNone(ev_solve.usual_offence(8, "", "Weavile", "atk"))     # no format: no assumption
        self.assertIsNone(ev_solve.usual_offence(8, "gen8ou", "Weavile", "def"))

    def test_the_assumption_moves_the_weight_but_not_the_limits(self):
        obs = {"gen": 8, "format": "gen8ou", "move": "Knock Off", "att": {"species": "Weavile", "level": 100}}
        lo, hi, points = ev_solve.attacker_points(obs, "atk", ["Knock Off", "Icicle Crash"], "Heavy-Duty Boots")
        self.assertLess(lo, 339)                               # an uninvested Weavile is still possible
        self.assertGreater(sum(w for v, w in points if v >= 337), 0.8)
        bulky = ev_solve.attacker_points(obs, "atk", ["Knock Off", "Icicle Crash"], "Leftovers")
        self.assertLess(sum(w for v, w in bulky[2] if v >= 337), 0.8)

    def test_other_stats_are_assumed_where_nearly_every_set_agrees(self):
        self.assertEqual(ev_solve.usual_stat(8, "gen8ou", "Weavile", "hp")[:2], (281, 283))     # 0 HP EVs (to 8)
        self.assertEqual(ev_solve.usual_stat(8, "gen8ou", "Weavile", "spe")[:2], (347, 383))    # 252, Adamant to Jolly
        self.assertIsNone(ev_solve.usual_stat(8, "gen8ou", "Buzzwole", "hp"))
        self.assertIsNone(ev_solve.usual_stat(8, "gen8ou", "Weavile", "spa"))     # 0 EVs: it may run 0 IVs too
        self.assertIsNone(ev_solve.usual_stat(8, "gen8ou", "Armaldo", "def"))     # not an OU Pokemon: no OU statistics


class TestHpChain(unittest.TestCase):
    """Exact HP followed through changes of a known size (Iekevik's Buzzwole, turn 34: 415 max HP)."""

    def test_hazards_and_poison_pin_the_hp_around_an_unknown_hit(self):
        trail = [{"shown": 88, "via": None}, {"shown": 76, "via": ("Stealth Rock", False, ["Bug", "Fighting"])},
                 {"shown": 64, "via": ("spikes1", False, None)}, {"shown": 43, "via": None},
                 {"shown": 30, "via": ("psn", False, None)}]
        iv = ev_solve.chain(trail, 415, False, 8)
        self.assertEqual(iv[2], (262, 263))          # 63-64% alone would be 262-265
        self.assertEqual(iv[3], (175, 175))          # 42-43% alone would be 175-178: poison's 51 pins it
        obs = {"hp_before": 64, "hp_after": 43, "gen": 8, "trail": trail, "at": 3}
        self.assertEqual(ev_solve.windows(obs, 415), (262, 263, 175, 175))

    def test_toxic_grows_by_a_rounded_down_sixteenth_each_turn(self):
        self.assertEqual(ev_solve.passive_amount("tox1", 297, 8, ()), 18)
        self.assertEqual(ev_solve.passive_amount("tox2", 297, 8, ()), 36)      # not 37: 18 x 2
        self.assertIsNone(ev_solve.passive_amount("tox", 297, 8, ()))         # turn count unknown

    def test_rounded_down_replays(self):
        self.assertEqual(ev_solve.hp_window(87, 300, False), (259, 261))
        self.assertEqual(ev_solve.hp_window(87, 300, False, floor=True), (261, 263))
        self.assertEqual(ev_solve.hp_window(1, 300, False, floor=True), (1, 5))
        game = type("G", (), {})()
        game.passive = [{"gen": 8, "kind": "Stealth Rock", "heal": False, "hp_before": 100, "hp_after": 87,
                         "species": "Blissey", "types": None}]
        self.assertTrue(ev_solve.rounds_down(game))            # rounded up, 1/8 from full shows 88 at least
        game.passive[0]["hp_after"] = 88
        self.assertFalse(ev_solve.rounds_down(game))

    def test_halving_moves_chain_exactly(self):
        self.assertEqual([ev_solve._halved(h) for h in (1, 2, 3, 4, 301)], [0, 1, 2, 2, 151])
        trail = [{"shown": 100, "via": None}, {"shown": 51, "via": ("halved", False, None)}]
        self.assertEqual(ev_solve.chain(trail, 301, False, 8)[1], (151, 151))   # 51% alone: 151-153
        back = [{"shown": 61, "via": None}, {"shown": 31, "via": ("halved", False, None)}]
        self.assertEqual(ev_solve.chain(back, 300, False, 8)[0], (181, 183))    # 61% alone: 181-183; 31%: 91-93
        self.assertEqual(ev_solve.chain(back, 300, False, 8)[1], (91, 92))      # 93 would need 185+ before

    def test_contact_and_item_damage_flag_rounded_down_replays(self):
        game = type("G", (), {})()
        game.passive = [{"gen": 8, "kind": "ability: Rough Skin", "heal": False, "hp_before": 100, "hp_after": 87,
                         "species": "Thundurus", "types": None}]
        self.assertTrue(ev_solve.rounds_down(game))

    def test_self_costs_follow_showdowns_rounding(self):
        self.assertEqual(ev_solve.passive_amount("cost: Substitute", 386, 8, ()), 96)
        self.assertEqual(ev_solve.passive_amount("cost: Belly Drum", 385, 8, ()), 192)
        self.assertEqual(ev_solve.passive_amount("cost: Shed Tail", 385, 9, ()), 193)       # rounded up
        self.assertEqual(ev_solve.passive_amount("cost: Clangorous Soul", 341, 8, ()), 112)  # 33% rounded down
        self.assertEqual(ev_solve.passive_amount("steelbeam", 385, 8, ()), 193)             # Math.round
        self.assertIsNone(ev_solve.passive_amount("cost: Swords Dance", 385, 8, ()))
        self.assertEqual(ev_solve.passive_amount("trap8", 385, 8, ()), 48)
        self.assertEqual(ev_solve.passive_amount("trap6", 385, 8, ()), 64)
        self.assertEqual(ev_solve.passive_amount("selfwish", 385, 8, ()), 192)
        self.assertEqual(ev_solve.passive_amount("ability: Volt Absorb", 385, 8, ()), 96)
        self.assertEqual(ev_solve.passive_amount("ability: Rain Dish", 385, 8, ()), 24)

    def test_an_events_own_types_do_not_resize_the_other_steps(self):
        # Lopunny: Stealth Rock as a plain Lopunny (1/8), then as Mega Lopunny (Normal/Fighting, 1/16)
        trail = [{"shown": 100, "via": None}, {"shown": 88, "via": ("Stealth Rock", False, None)},
                 {"shown": 82, "via": ("Stealth Rock", False, ["Normal", "Fighting"])}]
        trail = type("T", (list,), {})(trail)
        trail.species, trail.memo = "Lopunny", {}
        mega = {"hp_before": 88, "hp_after": 82, "gen": 6, "trail": trail, "at": 2}
        a, b, c, d = ev_solve.windows(mega, 241, ("Normal", "Fighting"))
        self.assertTrue(a <= b and c <= d)

    def test_ripen_doubles_berries(self):
        self.assertEqual(ev_solve.passive_amount("item: Sitrus Berry", 400, 8, (), "Snorlax"), 100)
        self.assertIsNone(ev_solve.passive_amount("item: Sitrus Berry", 400, 8, (), "Appletun"))

    def test_synthesis_heals_by_the_weather(self):
        self.assertEqual(ev_solve.passive_amount("move: Synthesis@none", 387, 8, ()), 193)   # half, rounded down
        self.assertEqual(ev_solve.passive_amount("move: Synthesis@sun", 387, 8, ()), 258)
        self.assertEqual(ev_solve.passive_amount("move: Moonlight@rain", 387, 8, ()), 97)   # 96.75, rounded
        self.assertIsNone(ev_solve.passive_amount("move: Synthesis", 387, 8, ()))          # weather unknown

    def test_a_max_hp_the_trail_cannot_explain_gives_an_empty_window(self):
        # Roost while at 35% shown, healing to 86%: impossible at 417 max HP, possible at 415
        trail = [{"shown": 35, "via": None}, {"shown": 86, "via": ("move: Roost", True, None)}]
        a, b = ev_solve.chain(trail, 417, False, 8)[1]
        self.assertGreater(a, b)
        a, b = ev_solve.chain(trail, 415, False, 8)[1]
        self.assertLessEqual(a, b)


class TestNatureLines(unittest.TestCase):
    def test_what_each_nature_allows_is_spelled_out(self):
        sol = {"by_nature": {"spa": [(None, {1.1: (60, 252), 1.0: (184, 252), 0.9: None})],
                             "def": [([80], {1.1: (0, 252), 1.0: (0, 252), 0.9: (116, 252)}),
                                     ([236, 240], {1.1: (0, 252), 1.0: (4, 252), 0.9: (20, 252)})]}}
        lines = ev_solve.nature_lines(sol)
        self.assertIn("// by nature, SpA: + 60-252, neutral 184-252, - none", lines)
        self.assertIn("// HP x Def by nature: HP 80: + 0-252, neutral 0-252, - 116-252; "
                      "HP 236-240: + 0-252, neutral 4-252, - 20-252", lines)
        self.assertEqual(ev_solve.nature_lines({}), [])
        cached = json.loads(json.dumps(sol))
        self.assertEqual(ev_solve.nature_lines(cached), lines)

    def test_with_hp_unknown_the_hp_groups_merge_into_one_line(self):
        rows = [([0, 4], {1.1: (0, 116), 1.0: (0, 164), 0.9: (0, 228)}),
                ([52], {1.1: (0, 88), 1.0: (0, 136), 0.9: None})]
        sol = {"by_nature": {"spd": rows}, "ranges": {"hp": {"label": "no evidence"}}}
        self.assertEqual(ev_solve.nature_lines(sol), ["// by nature, SpD (any HP): + 0-116, neutral 0-164, - 0-228"])
        self.assertEqual(ev_solve.nature_lines(json.loads(json.dumps(sol))), ev_solve.nature_lines(sol))

    def test_counts_line_uses_singular_for_one(self):
        sol = {"species": "Kartana", "evs": {}, "nature": None,
               "ranges": {s: {"lo": 0, "hi": 252, "label": "no evidence"} for s in ev_solve.STATS},
               "counts": {"taken": 1, "dealt": 3, "speed": 1, "passive": 1}}
        text = ev_solve.range_text(sol)
        self.assertIn("// from 1 hit taken, 3 dealt, 1 speed turn, 1 HP change", text)


class TestKnownOpponent(unittest.TestCase):
    def test_a_known_spread_gives_exact_stats(self):
        spread = {"nature": "Jolly", "evs": {"hp": 0, "atk": 252, "spe": 252}, "ivs": {}}
        self.assertEqual(ev_solve.known_value(8, "Weavile", "spe", spread), 383)
        self.assertEqual(ev_solve.known_value(8, "Weavile", "hp", spread), 281)
        self.assertEqual(ev_solve.known_value(8, "Weavile", "def", spread), 166)
        self.assertIsNone(ev_solve.known_value(8, "Weavile", "spe", None))
        self.assertIsNone(ev_solve.known_value(8, "Weavile", "spe", {"nature": "Jolly"}))   # no EVs listed


if __name__ == "__main__":
    unittest.main()


class EruptionExactHp(unittest.TestCase):
    """Real Pokemon Showdown rolls: Modest 252 SpA / 4 HP attacker vs Careful 252 HP / 252 SpD Snorlax."""
    CASES = [('Eruption', 'Heatran', None, 36, 324, [21, 22, 24, 25]), ('Water Spout', 'Kyogre', None, 36, 342, [21, 22, 24, 25]), ('Eruption', 'Heatran', 'Charcoal', 15, 324, [9, 10, 12]), ('Eruption', 'Heatran', 'Charcoal', 43, 324, [28, 30, 31, 33, 34]), ('Eruption', 'Heatran', 'Choice Specs', 155, 324, [129, 130, 132, 133, 135, 136, 138, 139, 141, 142, 144, 145, 147, 148, 150, 153]), ('Water Spout', 'Kyogre', 'Choice Specs', 155, 342, [135, 138, 139, 141, 142, 144, 145, 147, 148, 150, 151, 153, 154, 156, 157, 160]), ('Water Spout', 'Kyogre', None, 64, 342, [39, 40, 42, 43, 45, 46]), ('Water Spout', 'Kyogre', 'Mystic Water', 64, 342, [46, 48, 49, 51, 52, 54, 55]), ('Water Spout', 'Kyogre', 'Choice Specs', 64, 342, [58, 60, 61, 63, 64, 66, 67, 69])]

    def test_power_follows_the_exact_hp(self):
        for move, species, item, hp, maxhp, rolls in self.CASES:
            att = E.Mon(species=species, level=100, evs={"spa": 252, "hp": 4}, ivs={}, nature="Modest", item=item,
                        ability="Pressure", boosts={}, full_hp=hp == maxhp, exact_hp=(hp, maxhp))
            dfn = E.Mon(species="Snorlax", level=100, evs={"hp": 252, "spd": 252}, ivs={}, nature="Careful",
                        item=None, ability="Immunity", boosts={}, full_hp=True)
            with self.subTest(move=move, item=item, hp=hp):
                prep = ev_solve.prepare(9, att, dfn, move, E.Field_(), False)
                got = ev_solve.damage_values(prep, att.stat(9, prep.a_stat), dfn.stat(9, prep.d_stat))
                self.assertEqual(sorted(set(got)), rolls)

    def test_a_percentage_allows_each_power_it_could_mean(self):
        obs = KnockOff().obs(move="Eruption")
        obs["att"] = dict(obs["att"], species="Heatran", hp=98)
        powers = sorted({prep.bp for prep, _ in ev_solve._setup(obs)[0]})
        self.assertEqual(powers, list(range(145, 149)))      # 97-99% of max HP: floor(150 * x)
        obs["exact"], obs["att"] = True, dict(obs["att"], hp=300, maxhp=386)
        self.assertEqual({prep.bp for prep, _ in ev_solve._setup(obs)[0]}, {116})


class RivalryGender(unittest.TestCase):
    """Real Pokemon Showdown rolls (gen 8): Timid 252 SpA Rivalry attacker, Earth Power, vs Calm 252 HP / 100 SpD."""
    CASES = [('Nidoking', 'M', 'Clefable', 'F', None, [75, 76, 78, 79, 81, 82, 84, 85, 87, 88]), ('Nidoqueen', 'F', 'Clefable', 'F', None, [114, 115, 117, 118, 120, 121, 123, 124, 126, 127, 129, 130, 132, 133, 135]), ('Nidoking', 'M', 'Clefable', 'M', None, [123, 124, 126, 127, 129, 130, 132, 133, 135, 136, 138, 139, 141, 142, 144, 145]), ('Nidoqueen', 'F', 'Clefable', 'M', None, [67, 69, 70, 72, 73, 75, 76, 78, 79, 81]), ('Nidoking', 'M', 'Magnezone', None, None, [396, 400, 408, 412, 420, 424, 432, 436, 444, 448, 456, 460, 468]), ('Nidoqueen', 'F', 'Magnezone', None, None, [372, 376, 384, 388, 396, 400, 408, 412, 420, 424, 432, 436]), ('Nidoking', 'M', 'Clefable', 'F', 'Life Orb', [97, 99, 101, 103, 105, 107, 109, 110, 113, 114]), ('Nidoqueen', 'F', 'Clefable', 'F', 'Life Orb', [148, 149, 152, 153, 156, 157, 160, 161, 164, 165, 168, 169, 172, 173, 175])]

    def test_power_follows_the_genders(self):
        for asp, ag, dsp, dg, item, rolls in self.CASES:
            att = E.Mon(species=asp, level=100, evs={"spa": 252}, ivs={}, nature="Timid", item=item, ability="Rivalry",
                        boosts={}, full_hp=True, gender=ag)
            dfn = E.Mon(species=dsp, level=100, evs={"hp": 252, "spd": 100}, ivs={}, nature="Calm", item=None,
                        ability="Pressure", boosts={}, full_hp=True, gender=dg)
            with self.subTest(att=ag, dfn=dg, item=item):
                prep = ev_solve.prepare(8, att, dfn, "Earth Power", E.Field_(), False)
                got = ev_solve.damage_values(prep, att.stat(8, prep.a_stat), dfn.stat(8, prep.d_stat))
                self.assertEqual(sorted(set(got)), rolls)
