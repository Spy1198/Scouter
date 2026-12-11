"""Tests for ev_log.parse_game: replay log text -> damage observations (hand-made logs, no network)."""
import unittest

import ev_log

HEADER = ("|gametype|singles\n|player|p1|Target|1|\n|player|p2|Opp|2|\n|gen|8\n|tier|[Gen 8] OU\n"
          "|switch|p1a: Heatran|Heatran, M|386/386\n|switch|p2a: Garchomp|Garchomp, F|420/420\n")


def parse(body: str, header: str = HEADER):
    return ev_log.parse_game(header + body)


class TestBasicHit(unittest.TestCase):
    def test_one_exact_hit_becomes_one_observation(self):
        g = parse("|turn|1\n|move|p2a: Garchomp|Earthquake|p1a: Heatran\n|-supereffective|p1a: Heatran\n"
                  "|-damage|p1a: Heatran|201/386\n|upkeep\n")
        self.assertEqual(len(g.observations), 1)
        o = g.observations[0]
        self.assertEqual((o["gen"], o["att_side"], o["def_side"], o["move"]), (8, "p2", "p1", "Earthquake"))
        self.assertEqual((o["dmg"], o["hp_before"], o["hp_after"], o["maxhp"]), (185, 386, 201, 386))
        self.assertEqual((o["att"]["species"], o["dfn"]["species"], o["crit"]), ("Garchomp", "Heatran", False))
        self.assertTrue(g.exact_hp)
        self.assertEqual(g.players, {"p1": "Target", "p2": "Opp"})

    def test_hp_before_follows_earlier_damage(self):
        g = parse("|turn|1\n|move|p2a: Garchomp|Earthquake|p1a: Heatran\n|-damage|p1a: Heatran|300/386\n"
                  "|-damage|p1a: Heatran|280/386|[from] Stealth Rock\n"
                  "|move|p2a: Garchomp|Earthquake|p1a: Heatran\n|-damage|p1a: Heatran|100/386\n|upkeep\n")
        self.assertEqual([o["hp_before"] for o in g.observations], [386, 280])
        self.assertEqual([o["dmg"] for o in g.observations], [86, 180])

    def test_crit_is_recorded(self):
        g = parse("|turn|1\n|move|p2a: Garchomp|Earthquake|p1a: Heatran\n|-crit|p1a: Heatran\n|-damage|p1a: Heatran|100/386\n|upkeep\n")
        self.assertTrue(g.observations[0]["crit"])

    def test_nicknames_and_formes_resolve_to_species(self):
        head = HEADER.replace("p1a: Heatran|Heatran, M", "p1a: Hottie|Heatran, M")
        g = parse("|turn|1\n|move|p2a: Garchomp|Earthquake|p1a: Hottie\n|-damage|p1a: Hottie|100/386\n|upkeep\n", head)
        self.assertEqual(g.observations[0]["dfn"]["species"], "Heatran")
        self.assertEqual(ev_log.base_species("Charizard-Mega-X"), "Charizard")
        self.assertEqual(ev_log.base_species("Aegislash-Blade"), "Aegislash")


class TestDroppedHits(unittest.TestCase):
    def drop(self, body, reason, header=HEADER):
        g = parse(body, header)
        self.assertEqual(g.observations, [], body)
        self.assertIn(reason, g.skips)

    def test_ko_is_capped_so_dropped(self):
        self.drop("|turn|1\n|move|p2a: Garchomp|Earthquake|p1a: Heatran\n|-damage|p1a: Heatran|0 fnt\n|faint|p1a: Heatran\n",
                  "KO (damage capped by remaining HP)")

    def test_multi_hit_dropped(self):
        self.drop("|turn|1\n|move|p2a: Garchomp|Bullet Seed|p1a: Heatran\n|-damage|p1a: Heatran|300/386\n"
                  "|-damage|p1a: Heatran|250/386\n|-hitcount|p1a: Heatran|2\n", "multi-hit move")

    def test_percent_only_log_gives_loose_observations(self):
        head = HEADER.replace("386/386", "100/100").replace("420/420", "100/100")
        g = parse("|turn|1\n|move|p2a: Garchomp|Earthquake|p1a: Heatran\n|-damage|p1a: Heatran|52/100\n|upkeep\n", head)
        self.assertFalse(g.exact_hp)
        self.assertEqual(len(g.observations), 1)
        o = g.observations[0]
        self.assertEqual((o["exact"], o["hp_before"], o["hp_after"], o["maxhp"]), (False, 100, 52, 100))

    def test_substitute_sash_berry_disguise(self):
        self.drop("|turn|1\n|move|p2a: Garchomp|Earthquake|p1a: Heatran\n|-activate|p1a: Heatran|Substitute|[damage]\n"
                  "|-damage|p1a: Heatran|300/386\n", "substitute")
        self.drop("|turn|1\n|move|p2a: Garchomp|Earthquake|p1a: Heatran\n|-damage|p1a: Heatran|1/386\n"
                  "|-enditem|p1a: Heatran|Focus Sash\n", "sash/sturdy/endure")
        self.drop("|turn|1\n|move|p2a: Garchomp|Earthquake|p1a: Heatran\n|-enditem|p1a: Heatran|Occa Berry|[eat]|[weaken]\n"
                  "|-damage|p1a: Heatran|300/386\n", "resist berry")

    def test_unknown_boost_swaps_drop_hits(self):
        self.drop("|turn|1\n|-swapboost|p1a: Heatran|p2a: Garchomp|atk, def\n|move|p2a: Garchomp|Earthquake|p1a: Heatran\n"
                  "|-damage|p1a: Heatran|200/386\n", "boosts unknown (swap/copy/baton pass)")

    def test_unsupported_gen_and_doubles(self):
        head = HEADER.replace("|gen|8", "|gen|5")
        self.drop("|turn|1\n|move|p2a: Garchomp|Earthquake|p1a: Heatran\n|-damage|p1a: Heatran|200/386\n", "gen5 not supported yet", head)
        g = parse("|turn|1\n|move|p2a: Garchomp|Earthquake|p1a: Heatran\n|-damage|p1a: Heatran|200/386\n",
                  HEADER.replace("|gametype|singles", "|gametype|doubles"))
        self.assertIsNotNone(g.game_skip_reason)

    def test_illusion_reveal_drops_the_whole_game(self):
        g = parse("|turn|1\n|move|p2a: Garchomp|Earthquake|p1a: Heatran\n|-damage|p1a: Heatran|200/386\n|upkeep\n"
                  "|replace|p1a: Zorua|Zorua, M\n")
        self.assertEqual(g.observations, [])
        self.assertIn("illusion (Zoroark/Zorua revealed)", g.skips)

    def test_zoroark_in_a_team_list(self):
        head = HEADER.replace("|gen|8", "|gen|8\n|poke|p1|Zoroark, M|\n")
        self.drop("|turn|1\n|move|p2a: Garchomp|Earthquake|p1a: Heatran\n|-damage|p1a: Heatran|200/386\n",
                  "illusion possible (Zoroark in a team)", head)

    def test_glaive_rush_drawback_drops_hits_on_the_user(self):
        g = parse("|turn|1\n|move|p1a: Heatran|Glaive Rush|p2a: Garchomp\n|-damage|p2a: Garchomp|300/420\n|upkeep\n"
                  "|turn|2\n|move|p2a: Garchomp|Earthquake|p1a: Heatran\n|-damage|p1a: Heatran|100/386\n|upkeep\n")
        self.assertIn("target is under Glaive Rush's drawback (double damage)", g.skips)
        self.assertEqual([o["att_side"] for o in g.observations], ["p1"])

    def test_empty_and_missing_logs(self):
        self.assertIsNotNone(ev_log.parse_game("").game_skip_reason)
        self.assertEqual(ev_log.parse_game("|turn|1\n").observations, [])


class TestContext(unittest.TestCase):
    def test_boosts_track_and_reset_on_switch(self):
        g = parse("|turn|1\n|-boost|p2a: Garchomp|atk|2\n|move|p2a: Garchomp|Earthquake|p1a: Heatran\n|-damage|p1a: Heatran|100/386\n"
                  "|-unboost|p2a: Garchomp|atk|1\n|move|p2a: Garchomp|Earthquake|p1a: Heatran\n|-damage|p1a: Heatran|10/386\n|upkeep\n")
        self.assertEqual([o["att"]["boosts"]["atk"] for o in g.observations], [2, 1])
        g = parse("|turn|1\n|-boost|p2a: Garchomp|atk|2\n|switch|p2a: Garchomp|Garchomp, F|420/420\n"
                  "|move|p2a: Garchomp|Earthquake|p1a: Heatran\n|-damage|p1a: Heatran|100/386\n|upkeep\n")
        self.assertEqual(g.observations[0]["att"]["boosts"]["atk"], 0)

    def test_clearallboost_and_setboost(self):
        g = parse("|turn|1\n|-setboost|p2a: Garchomp|atk|6\n|-clearallboost\n|move|p2a: Garchomp|Earthquake|p1a: Heatran\n"
                  "|-damage|p1a: Heatran|100/386\n|upkeep\n")
        self.assertEqual(g.observations[0]["att"]["boosts"]["atk"], 0)

    def test_field_is_read_at_move_time_not_when_the_block_closes(self):
        # the terrain ends in the end-of-turn lines that come BEFORE |upkeep|: the hit still happened under it
        g = parse("|-fieldstart|move: Grassy Terrain|[from] ability: Grassy Surge|[of] p1a: Heatran\n|turn|1\n"
                  "|move|p2a: Garchomp|Earthquake|p1a: Heatran\n|-damage|p1a: Heatran|200/386\n"
                  "|-fieldend|move: Grassy Terrain\n|upkeep\n")
        self.assertEqual(g.observations[0]["terrain"], "grassy")

    def test_weather_screens_and_gravity(self):
        g = parse("|-weather|RainDance\n|-sidestart|p1: Target|move: Reflect\n|-fieldstart|move: Gravity\n|turn|1\n"
                  "|move|p2a: Garchomp|Earthquake|p1a: Heatran\n|-damage|p1a: Heatran|200/386\n|upkeep\n")
        o = g.observations[0]
        self.assertEqual((o["weather"], o["screens_def"], o["gravity"]), ("rain", ["Reflect"], True))
        g = parse("|-weather|RainDance\n|-weather|none\n|-sidestart|p2: Opp|move: Reflect\n|turn|1\n"
                  "|move|p2a: Garchomp|Earthquake|p1a: Heatran\n|-damage|p1a: Heatran|200/386\n|upkeep\n")
        self.assertEqual((g.observations[0]["weather"], g.observations[0]["screens_def"]), (None, []))

    def test_items_abilities_and_life_orb_recoil(self):
        g = parse("|turn|1\n|-ability|p2a: Garchomp|Rough Skin\n|move|p2a: Garchomp|Earthquake|p1a: Heatran\n"
                  "|-damage|p1a: Heatran|200/386\n|-damage|p2a: Garchomp|380/420|[from] item: Life Orb\n|upkeep\n")
        o = g.observations[0]
        self.assertEqual((o["att"]["ability"], o["att_recoil_life_orb"]), ("Rough Skin", True))
        g2 = parse("|turn|1\n|move|p2a: Garchomp|Earthquake|p1a: Heatran\n|-damage|p1a: Heatran|200/386\n|upkeep\n"
                   "|move|p2a: Garchomp|Earthquake|p1a: Heatran\n|-damage|p1a: Heatran|100/386\n|upkeep\n")
        self.assertFalse(g2.observations[0]["att_recoil_life_orb"])
        # an item shown earlier is known on later hits, and 'repeat' counts consecutive uses of one move
        g3 = parse("|turn|1\n|-heal|p1a: Heatran|386/386|[from] item: Leftovers\n|move|p2a: Garchomp|Earthquake|p1a: Heatran\n"
                   "|-damage|p1a: Heatran|200/386\n|move|p2a: Garchomp|Earthquake|p1a: Heatran\n|-damage|p1a: Heatran|100/386\n")
        self.assertEqual(g3.observations[0]["dfn"]["item"], "Leftovers")
        self.assertEqual([o["att"]["repeat"] for o in g3.observations], [0, 1])

    def test_knock_off_reports_the_item_it_removed(self):
        g = parse("|turn|1\n|move|p2a: Garchomp|Knock Off|p1a: Heatran\n|-damage|p1a: Heatran|250/386\n"
                  "|-enditem|p1a: Heatran|Leftovers|[from] move: Knock Off|[of] p2a: Garchomp\n|upkeep\n")
        self.assertEqual(g.observations[0]["knock_off_item"], "Leftovers")
        g = parse("|turn|1\n|move|p2a: Garchomp|Knock Off|p1a: Heatran\n|-damage|p1a: Heatran|250/386\n|upkeep\n")
        self.assertIsNone(g.observations[0]["knock_off_item"])

    def test_status_roost_and_protean(self):
        g = parse("|turn|1\n|-status|p2a: Garchomp|brn\n|-singleturn|p1a: Heatran|move: Roost\n"
                  "|move|p2a: Garchomp|Earthquake|p1a: Heatran\n|-damage|p1a: Heatran|200/386\n|upkeep\n")
        o = g.observations[0]
        self.assertEqual(o["att"]["status"], "brn")
        self.assertTrue(o["dfn"].get("roost"))
        g = parse("|turn|1\n|move|p2a: Garchomp|Earthquake|p1a: Heatran\n|-start|p2a: Garchomp|typechange|Ground|[from] ability: Protean\n"
                  "|-damage|p1a: Heatran|200/386\n|upkeep\n")
        self.assertEqual(g.observations[0]["att"]["types"], ["Ground"])

    def test_a_stolen_and_eaten_berry_is_not_the_eaters_item(self):
        g = parse("|turn|1\n|move|p1a: Heatran|Bug Bite|p2a: Garchomp\n|-damage|p2a: Garchomp|300/420\n"
                  "|-enditem|p2a: Garchomp|Sitrus Berry|[from] stealeat|[move] Bug Bite|[of] p1a: Heatran\n"
                  "|-heal|p1a: Heatran|386/386|[from] item: Sitrus Berry\n|upkeep\n"
                  "|move|p2a: Garchomp|Earthquake|p1a: Heatran\n|-damage|p1a: Heatran|200/386\n|upkeep\n")
        self.assertIsNone(g.observations[-1]["dfn"]["item"])

    def test_two_team_members_with_the_same_nickname_stay_apart(self):
        head = HEADER.replace("|switch|p1a: Heatran|Heatran, M|386/386", "|switch|p1a: Twin|Heatran, M|386/386")
        g = parse("|turn|1\n|-heal|p1a: Twin|386/386|[from] item: Leftovers\n|switch|p1a: Twin|Clefable, F|394/394\n"
                  "|move|p2a: Garchomp|Earthquake|p1a: Twin\n|-damage|p1a: Twin|200/394\n|upkeep\n", head)
        o = g.observations[0]
        self.assertEqual((o["dfn"]["species"], o["dfn"]["item"]), ("Clefable", None))      # not Heatran's Leftovers

    def test_a_transformed_pokemon_is_flagged_for_speed(self):
        g = parse("|turn|1\n|-transform|p2a: Garchomp|p1a: Heatran\n|turn|2\n|move|p2a: Garchomp|Earthquake|p1a: Heatran\n"
                  "|move|p1a: Heatran|Flamethrower|p2a: Garchomp\n")
        self.assertTrue(g.speed_events[0]["snap"]["p2"]["transformed"])

    def test_dynamax_transform_and_mega_forme_changes(self):
        g = parse("|turn|1\n|-start|p2a: Garchomp|Dynamax\n|move|p2a: Garchomp|Earthquake|p1a: Heatran\n|-damage|p1a: Heatran|200/386\n")
        self.assertIn("dynamax", g.skips)
        g = parse("|turn|1\n|detailschange|p2a: Garchomp|Garchomp-Mega, F\n|move|p2a: Garchomp|Earthquake|p1a: Heatran\n"
                  "|-damage|p1a: Heatran|200/386\n|upkeep\n")
        self.assertEqual(g.observations[0]["att"]["species"], "Garchomp-Mega")


if __name__ == "__main__":
    unittest.main()


class TestTrailSteps(unittest.TestCase):
    def test_halving_moves_mark_their_step(self):
        g = parse("|turn|1\n|move|p2a: Garchomp|Super Fang|p1a: Heatran\n|-damage|p1a: Heatran|193/386\n|upkeep\n")
        trail = next(e["trail"] for e in g.hits if e["dfn"]["species"] == "Heatran")
        self.assertEqual(trail[-1]["via"], ("halved", False, None))

    def test_a_garbled_toxic_line_still_counts_its_turn(self):
        tox = "|-damage|p1a: Heatran|{}|[from] psn\n"
        g = parse("|turn|1\n|-status|p1a: Heatran|tox\n" + tox.format("362/386 tox") + "|turn|2\n"
                  + tox.format("50/100g") + "|turn|3\n" + tox.format("290/386 tox") + "|upkeep\n")
        self.assertEqual([e["kind"] for e in g.passive], ["tox1", "tox3"])

    def test_substitute_and_belly_drum_cost_their_user_a_known_share(self):
        g = parse("|turn|1\n|move|p1a: Heatran|Substitute|p1a: Heatran\n|-start|p1a: Heatran|Substitute\n"
                  "|-damage|p1a: Heatran|290/386\n|upkeep\n")
        self.assertEqual([e["kind"] for e in g.passive], ["cost: Substitute"])

    def test_partial_trapping_is_sized_by_the_trappers_item(self):
        body = ("|turn|1\n|move|p1a: Heatran|Magma Storm|p2a: Garchomp\n|-damage|p2a: Garchomp|300/420\n"
                "|-activate|p2a: Garchomp|move: Magma Storm|[of] p1a: Heatran\n"
                "|-damage|p2a: Garchomp|248/420|[from] move: Magma Storm|[partiallytrapped]\n"
                "|-heal|p1a: Heatran|386/386|[from] item: {}\n|upkeep\n")
        self.assertEqual([e["kind"] for e in parse(body.format("Leftovers")).passive
                          if "rap" in e["kind"] or "Storm" in e["kind"]], ["trap8"])
        unknown = body.replace("|-heal|p1a: Heatran|386/386|[from] item: {}\n", "")
        self.assertEqual([e["kind"] for e in parse(unknown).passive], ["move: Magma Storm"])   # item never shown
        band = body.replace("|-heal|p1a: Heatran|386/386|[from] item: {}\n",
                            "|-enditem|p1a: Heatran|Binding Band|[from] move: Knock Off\n")
        self.assertEqual([e["kind"] for e in parse(band).passive], ["trap6"])      # knocked off later: still 1/6

    def test_only_a_pokemons_own_wish_is_sized(self):
        body = "|turn|1\n|-heal|p1a: Heatran|386/386|[from] move: Wish|[wisher] {}\n|upkeep\n"
        self.assertEqual([e["kind"] for e in parse(body.format("Heatran")).passive], ["selfwish"])
        self.assertEqual([e["kind"] for e in parse(body.format("Clefable")).passive], ["move: Wish"])

    def test_an_old_pain_split_line_sets_both_pokemon(self):
        g = parse("|turn|1\n|move|p1a: Heatran|Pain Split|p2a: Garchomp\n"
                  "|-sethp|p2a: Garchomp|300/420|p1a: Heatran|300/386|[from] move: Pain Split\n"
                  "|-heal|p1a: Heatran|324/386|[from] item: Leftovers\n|upkeep\n")
        leftovers = next(e for e in g.passive if e["kind"] == "item: Leftovers")
        self.assertEqual(leftovers["hp_before"], 300)
        self.assertEqual(leftovers["trail"][leftovers["at"] - 1]["shown"], 300)

    def test_toxic_count_is_unknown_for_species_that_may_hide_it(self):
        head = HEADER.replace("p1a: Heatran|Heatran, M|386/386", "p1a: Clefable|Clefable, M|394/394")
        g = parse("|turn|1\n|-status|p1a: Clefable|tox\n|-damage|p1a: Clefable|250/394 tox|[from] psn\n|upkeep\n", head)
        self.assertEqual([e["kind"] for e in g.passive], ["tox"])     # Magic Guard may have hidden earlier turns

    def test_a_mega_records_its_own_types_on_hazard_steps(self):
        head = HEADER.replace("p1a: Heatran|Heatran, M|386/386", "p1a: Lopunny|Lopunny, F|241/241")
        g = parse("|turn|1\n|detailschange|p1a: Lopunny|Lopunny-Mega, F\n|switch|p2a: Garchomp|Garchomp, F|420/420\n"
                  "|turn|2\n|switch|p1a: Heatran|Heatran, M|386/386\n|turn|3\n|switch|p1a: Lopunny|Lopunny-Mega, F|241/241\n"
                  "|-damage|p1a: Lopunny|226/241|[from] Stealth Rock\n|upkeep\n", head)
        rock = next(e for e in g.passive if e["kind"] == "Stealth Rock")
        self.assertEqual(rock["types"], ["Normal", "Fighting"])

    def test_knock_off_whose_user_faints_or_whose_item_is_used_up(self):
        rough = parse("|turn|1\n|move|p1a: Heatran|Knock Off|p2a: Garchomp\n|-damage|p2a: Garchomp|300/420\n"
                      "|-damage|p1a: Heatran|0 fnt|[from] ability: Rough Skin|[of] p2a: Garchomp\n|faint|p1a: Heatran\n|upkeep\n")
        hit = next(h for h in rough.hits if h["move"] == "Knock Off")
        self.assertTrue(hit["att_fainted"])
        self.assertIsNone(hit["knock_off_item"])
        policy = parse("|turn|1\n|move|p1a: Heatran|Knock Off|p2a: Garchomp\n|-damage|p2a: Garchomp|300/420\n"
                       "|-enditem|p2a: Garchomp|Weakness Policy\n|-boost|p2a: Garchomp|atk|2|[from] item: Weakness Policy\n|upkeep\n")
        self.assertEqual(next(h for h in policy.hits if h["move"] == "Knock Off")["knock_off_item"], "Weakness Policy")

    def test_court_change_moves_the_spikes_to_the_other_side(self):
        g = parse("|turn|1\n|move|p2a: Garchomp|Spikes|p1a: Heatran\n|-sidestart|p1: Target|Spikes\n"
                  "|move|p1a: Heatran|Court Change|p1a: Heatran\n|-activate|p1a: Heatran|move: Court Change\n"
                  "|turn|2\n|switch|p2a: Garchomp|Garchomp, F|420/420\n|-damage|p2a: Garchomp|368/420|[from] Spikes\n|upkeep\n")
        self.assertEqual([e["kind"] for e in g.passive], ["spikes1"])

    def test_a_garbled_switch_in_breaks_the_chain(self):
        g = parse("|turn|1\n|switch|p1a: Heatran|Heatran, M|50/100g\n|-damage|p1a: Heatran|300/386|[from] Stealth Rock\n|upkeep\n")
        rock = next(e for e in g.passive if e["kind"] == "Stealth Rock")
        self.assertIsNone(rock["trail"][rock["at"] - 1]["shown"])

    def test_future_sight_after_a_plain_curse_is_not_its_cost(self):
        g = parse("|turn|1\n|move|p1a: Heatran|Curse|p1a: Heatran\n|-boost|p1a: Heatran|atk|1\n"
                  "|-end|p1a: Heatran|move: Future Sight\n|-damage|p1a: Heatran|200/386\n|upkeep\n")
        self.assertEqual([e["kind"] for e in g.passive], [])

    def test_burn_on_a_possible_heatproof_pokemon_is_not_sized(self):
        head = HEADER.replace("p1a: Heatran|Heatran, M|386/386", "p1a: Bronzong|Bronzong|300/300")
        g = parse("|turn|1\n|-damage|p1a: Bronzong|291/300 brn|[from] brn\n|upkeep\n", head)
        self.assertEqual([e["kind"] for e in g.passive], ["brn (Heatproof?)"])

    def test_a_garbled_hit_is_not_a_ko_and_the_next_start_is_unknown(self):
        g = parse("|turn|1\n|move|p1a: Heatran|Earth Power|p2a: Garchomp\n|-damage|p2a: Garchomp|50/100g\n"
                  "|turn|2\n|move|p1a: Heatran|Earth Power|p2a: Garchomp\n|-damage|p2a: Garchomp|100/420\n|upkeep\n")
        self.assertEqual([(h["hp_before"], h["hp_after"]) for h in g.hits if h["move"] == "Earth Power"], [])

    def test_healing_wish_cures_a_burn(self):
        g = parse("|turn|1\n|-status|p1a: Heatran|brn\n|-heal|p1a: Heatran|386/386|[from] move: Healing Wish\n"
                  "|move|p1a: Heatran|Earth Power|p2a: Garchomp\n|-damage|p2a: Garchomp|200/420\n|upkeep\n")
        self.assertIsNone(next(h for h in g.hits if h["move"] == "Earth Power")["att"]["status"])

    def test_gender_comes_from_the_switch_details(self):
        head = HEADER.replace("p1a: Heatran|Heatran, M|386/386", "p1a: Nido|Nidoking, L84, F|300/300")
        g = parse("|turn|1\n|move|p1a: Nido|Earth Power|p2a: Garchomp\n|-damage|p2a: Garchomp|200/420\n|upkeep\n", head)
        hit = next(h for h in g.hits if h["move"] == "Earth Power")
        self.assertEqual(hit["att"]["gender"], "F")

    def test_bolt_beak_knows_whether_the_target_had_acted(self):
        g = parse("|turn|1\n|move|p1a: Heatran|Bolt Beak|p2a: Garchomp\n|-damage|p2a: Garchomp|300/420\n"
                  "|move|p2a: Garchomp|Earthquake|p1a: Heatran\n|-damage|p1a: Heatran|200/386\n"
                  "|turn|2\n|move|p2a: Garchomp|Earthquake|p1a: Heatran\n|-damage|p1a: Heatran|100/386\n"
                  "|move|p1a: Heatran|Bolt Beak|p2a: Garchomp\n|-damage|p2a: Garchomp|200/420\n"
                  "|turn|3\n|switch|p2a: Garchomp|Garchomp, F|200/420\n"
                  "|move|p1a: Heatran|Bolt Beak|p2a: Garchomp\n|-damage|p2a: Garchomp|100/420\n|upkeep\n")
        self.assertEqual([h["att"]["target_first"] for h in g.hits if h["move"] == "Bolt Beak"], [True, False, True])

    def test_a_screen_broken_by_the_move_does_not_count_for_its_damage(self):
        g = parse("|turn|1\n|-sidestart|p2: Them|move: Reflect\n|move|p1a: Heatran|Brick Break|p2a: Garchomp\n"
                  "|-sideend|p2: Them|move: Reflect\n|-damage|p2a: Garchomp|300/420\n|upkeep\n")
        self.assertEqual(next(h for h in g.hits if h["move"] == "Brick Break")["screens_def"], [])

    def test_assurance_knows_whether_the_target_was_hurt_this_turn(self):
        g = parse("|turn|1\n|move|p1a: Heatran|Assurance|p2a: Garchomp\n|-damage|p2a: Garchomp|300/420\n"
                  "|turn|2\n|move|p2a: Garchomp|Earthquake|p1a: Heatran\n|-damage|p1a: Heatran|300/386\n"
                  "|move|p1a: Heatran|Earth Power|p2a: Garchomp\n|-damage|p2a: Garchomp|200/420\n"
                  "|move|p1a: Heatran|Assurance|p2a: Garchomp\n|-damage|p2a: Garchomp|100/420\n"
                  "|turn|3\n|move|p2a: Garchomp|Substitute|p2a: Garchomp\n|-start|p2a: Garchomp|Substitute\n"
                  "|-damage|p2a: Garchomp|0/420\n|move|p1a: Heatran|Assurance|p2a: Garchomp\n|upkeep\n")
        self.assertEqual([h["att"]["target_hurt"] for h in g.hits if h["move"] == "Assurance"], [False, True])
