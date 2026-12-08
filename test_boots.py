"""Heavy-Duty Boots inferred from switching into entry hazards unhurt."""
import unittest

import team_finder
import test_support  # noqa: F401  (stdin guard)
from team_reveals import extract_reveals

START = ["|player|p1|A|1", "|player|p2|B|1", "|gen|9"]


def log(lines, hazard="Stealth Rock", gen=None):
    head = START if gen is None else START[:2] + [f"|gen|{gen}"]
    return "\n".join(head + [f"|-sidestart|p1: A|move: {hazard}"] + lines)


def team(species, lines=(), **kw):
    switch = f"|switch|p1a: X|{species}|100/100"
    return extract_reveals(log([switch, *lines, "|turn|2"], **kw))["p1"]


def items(*games):
    return dict(team_finder.aggregate(list(games))[0]["items"])


class BootsTests(unittest.TestCase):
    def test_unhurt_by_stealth_rock(self):
        self.assertEqual(items(team("Dragonite")), {"Heavy-Duty Boots": 1})

    def test_hurt_by_it(self):
        hurt = team("Dragonite", ["|-damage|p1a: X|75/100|[from] Stealth Rock"])
        self.assertEqual(items(hurt), {})

    def test_damage_printed_after_both_replacements(self):
        text = log(["|switch|p1a: X|Dragonite|100/100", "|switch|p2a: Y|Pelipper|100/100",
                    "|-weather|RainDance|[from] ability: Drizzle|[of] p2a: Y",
                    "|-damage|p1a: X|75/100|[from] Stealth Rock", "|turn|2"])
        self.assertFalse(extract_reveals(text)["p1"][0]["dodged_hazards"])

    def test_no_hazard_removed_hazard_and_old_generation(self):
        self.assertEqual(items(team("Dragonite", gen=7)), {})
        removed = extract_reveals(log(["|-sideend|p1: A|Stealth Rock|[from] move: Defog",
                                       "|switch|p1a: X|Dragonite|100/100", "|turn|2"]))["p1"]
        self.assertEqual(items(removed), {})

    def test_magic_guard_must_be_ruled_out(self):
        self.assertEqual(items(team("Clefable")), {})
        unaware = team("Clefable", ["|-ability|p1a: X|Unaware"])
        self.assertEqual(items(unaware), {"Heavy-Duty Boots": 1})
        # the ability shown in one game rules it out for the others
        self.assertEqual(items(team("Clefable"), unaware), {"Heavy-Duty Boots": 2})
        guard = team("Clefable", ["|-ability|p1a: X|Magic Guard"])
        self.assertEqual(items(guard), {})
        self.assertEqual(items(team("Clefable"), guard, unaware), {"Heavy-Duty Boots": 1})

    def test_another_item_already_known(self):
        text = log(["|switch|p1a: X|Dragonite|100/100", "|-damage|p1a: X|75/100|[from] Stealth Rock",
                    "|-heal|p1a: X|81/100|[from] item: Leftovers", "|switch|p1a: X|Dragonite|81/100", "|turn|3"])
        self.assertFalse(extract_reveals(text)["p1"][0]["dodged_hazards"])

    def test_spikes_need_a_grounded_pokemon(self):
        self.assertEqual(items(team("Great Tusk", hazard="Spikes")), {"Heavy-Duty Boots": 1})
        self.assertEqual(items(team("Corviknight", hazard="Spikes")), {})
        self.assertEqual(items(team("Rotom-Wash", hazard="Spikes")), {})          # Levitate

    def test_swapped_hazards(self):
        text = log(["|-swapsideconditions", "|switch|p1a: X|Dragonite|100/100", "|switch|p2a: Y|Garchomp|100/100",
                    "|turn|2"])
        out = extract_reveals(text)
        self.assertEqual([out["p1"][0]["dodged_hazards"], out["p2"][0]["dodged_hazards"]], [False, True])

    def test_pickpocket_victim_does_not_get_the_ability(self):
        text = "\n".join(START + [
            "|switch|p1a: X|Clefable|100/100", "|switch|p2a: Y|Weavile|100/100", "|move|p1a: X|Knock Off|p2a: Y",
            "|-enditem|p1a: X|Rocky Helmet|[silent]|[from] ability: Pickpocket|[of] p1a: X",
            "|-item|p2a: Y|Rocky Helmet|[from] ability: Pickpocket|[of] p1a: X"])
        out = extract_reveals(text)
        self.assertEqual((out["p1"][0]["ability"], out["p1"][0]["item"]), (None, "Rocky Helmet"))
        self.assertEqual(out["p2"][0]["ability"], "Pickpocket")

    def test_zoroark_team_is_left_alone(self):
        text = "\n".join(START + ["|poke|p1|Zoroark, M|", "|-sidestart|p1: A|move: Stealth Rock",
                                  "|switch|p1a: X|Dragonite|100/100", "|turn|2"])
        self.assertFalse(any(m["dodged_hazards"] for m in extract_reveals(text)["p1"]))


if __name__ == "__main__":
    unittest.main()
