"""The importable paste: what the replays showed is kept, every gap is filled and listed."""
import collections
import unittest

import paste_fill
import test_support  # noqa: F401  (stdin guard)


def member(species, moves=(), item=None, ability=None, tera=None, hurt=False):
    count = lambda *values: collections.Counter(v for v in values if v)
    return {"species": species, "family": species.lower(), "moves": count(*moves), "items": count(item),
            "abilities": count(ability), "teras": count(tera), "hurt_by_hazards": hurt}


def parts(text):
    lines = text.split("\n")
    return lines, [x[2:] for x in lines if x.startswith("- ")]


class PasteFillTests(unittest.TestCase):
    def test_seen_things_are_kept_and_the_rest_is_filled(self):
        text, filled = paste_fill.fill_set(member("Dragonite", ["Extreme Speed"], item="Lum Berry"), None, 9, "gen9ou")
        lines, moves = parts(text)
        self.assertEqual(lines[0], "Dragonite @ Lum Berry")
        self.assertEqual((moves[0], len(set(moves))), ("Extreme Speed", 4))
        for start in ("Ability: ", "Tera Type: ", "EVs: "):
            self.assertTrue(any(x.startswith(start) for x in lines), start)
        self.assertTrue(any(x.endswith(" Nature") for x in lines))
        self.assertIn("3 moves", filled)
        self.assertIn("EVs and nature", filled)
        self.assertNotIn("item", filled)
        self.assertNotIn("//", text)

    def test_the_solvers_spread_is_used(self):
        solution = {"spread": {"hp": 248, "atk": 0, "def": 252, "spa": 0, "spd": 8, "spe": 0}, "spread_nature": "Bold"}
        text, filled = paste_fill.fill_set(member("Toxapex"), solution, 9, "gen9ou")
        self.assertIn("EVs: 248 HP / 252 Def / 8 SpD\nBold Nature", text)
        self.assertNotIn("EVs and nature", filled)

    def test_items_the_replays_rule_out_are_not_filled(self):
        text, _ = paste_fill.fill_set(member("Dragonite", hurt=True), None, 9, "gen9ou")
        self.assertNotIn("Heavy-Duty Boots", text)
        likely = ["Assault Vest", "Choice Band", "Leftovers"]
        self.assertEqual(paste_fill._item(9, member("Dragonite"), likely, ["Dragon Dance"]), "Leftovers")
        clued = dict(member("Dragonite"), not_items={"Leftovers"})
        self.assertEqual(paste_fill._item(9, clued, likely + ["Lum Berry"], ["Dragon Dance"]), "Lum Berry")

    def test_battle_only_ability_is_not_written(self):
        text, _ = paste_fill.fill_set(member("Ogerpon-Wellspring", ability="Embody Aspect (Wellspring)"), None, 9,
                                      "gen9ou")
        self.assertIn("Ability: Water Absorb", text)
        self.assertIn("Tera Type: Water", text)

    def test_hidden_power_gets_its_type_and_ivs(self):
        text, _ = paste_fill.fill_set(member("Zapdos", ["Hidden Power"]), None, 7, "gen7ou")
        self.assertRegex(text, r"- Hidden Power \w+")
        self.assertRegex(text, r"IVs: ")

    def test_unknown_species_still_imports(self):
        text, filled = paste_fill.fill_set(member("Notamon", ["Tackle"]), None, 9, "gen9ou")
        self.assertIn("- Tackle", text)
        self.assertIn("only 1 moves known (no published set)", filled)

    def test_old_generations_have_no_evs_or_natures(self):
        text, filled = paste_fill.fill_set(member("Snorlax", ["Body Slam"]), None, 2, "gen2ou")
        lines, moves = parts(text)
        self.assertTrue(lines[0].startswith("Snorlax @ "))
        self.assertEqual(len(moves), 4)
        self.assertFalse(any(x.startswith(("EVs:", "Ability:", "IVs:")) or x.endswith(" Nature") for x in lines))
        first, _ = paste_fill.fill_set(member("Snorlax", ["Body Slam"]), None, 1, "gen1ou")
        self.assertNotIn("@", first)
        third, _ = paste_fill.fill_set(member("Skarmory"), None, 3, "gen3ou")
        self.assertIn("Ability: ", third)
        self.assertIn("EVs: ", third)

    def test_one_mega_stone_per_team(self):
        team = [member("Charizard", item="Charizardite X"), member("Scizor")]
        text, _ = paste_fill.team_export(team, None, 7, "gen7ou")
        self.assertNotIn("Scizorite", text)

    def test_the_players_habit_wins_over_the_tier(self):
        mine = dict(member("Great Tusk"), habit_items={"Shuca Berry": 1.0})
        text, _ = paste_fill.fill_set(mine, None, 9, "gen9ou")
        self.assertTrue(text.startswith("Great Tusk @ Shuca Berry"), text)

    def test_guesses_are_labelled_with_backups(self):
        _, note = paste_fill.team_export([member("Dragonite", ["Extreme Speed"])], None, 9, "gen9ou")
        self.assertRegex(note, r"\n  - [^\n]+: (sure|likely|toss-up)")
        self.assertRegex(note, r"(likely|toss-up), or \S")
        self.assertEqual((paste_fill.label(0.9), paste_fill.label(0.6), paste_fill.label(0.2)),
                         ("sure", "likely", "toss-up"))

    def test_a_form_that_needs_its_item_gets_it(self):
        for species, item in (("Silvally-Steel", "Steel Memory"), ("Genesect-Douse", "Douse Drive")):
            text, _ = paste_fill.fill_set(member(species), None, 7, "gen7ru")
            self.assertTrue(text.startswith(f"{species} @ {item}"), text)

    def test_the_players_usual_moves_move_up(self):
        usage = {"m": {"Knock Off": 30, "Close Combat": 20}}
        self.assertEqual(paste_fill.ranked([], usage, "slots", "m")[0], "Knock Off")
        self.assertEqual(paste_fill.ranked([], usage, "slots", "m", habits={"Close Combat": 1.0})[0], "Close Combat")

    def test_national_dex_sets_are_used_there_and_nowhere_else(self):
        def only_national_dex(formats):
            return all(f.startswith("nationaldex") for f in formats)
        rows = paste_fill._table(paste_fill.PATH)["9"]
        species = next(k for k, v in sorted(rows.items()) if all(only_national_dex(r[1]) for r in v))
        self.assertTrue(paste_fill.ranked_sets(9, member(species), "gen9nationaldex"))
        self.assertEqual(paste_fill.ranked_sets(9, member(species), "gen9ou"), [])

    def test_the_players_usual_ability(self):
        mine = dict(member("Dragonite"), habit_abilities={"Inner Focus": 1.0})
        text, _ = paste_fill.fill_set(mine, None, 9, "gen9ou")
        self.assertIn("Ability: Inner Focus", text)

    def test_team_note_lists_the_filled_parts(self):
        text, note = paste_fill.team_export([member("Dragonite"), member("Toxapex")], None, 9, "gen9ou")
        self.assertEqual(text.count("Ability: "), 2)
        self.assertIn("Dragonite: item", note)


if __name__ == "__main__":
    unittest.main()
