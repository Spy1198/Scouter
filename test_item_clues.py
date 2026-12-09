"""Items ruled out by what did not happen in a replay."""
import unittest

import item_clues
import test_support  # noqa: F401  (stdin guard)
from team_reveals import extract_reveals


def ruled_out(lines, species="Garchomp", gen=9, ours="p1"):
    text = "\n".join([f"|gen|{gen}"] + lines)
    return item_clues.not_items(text)[ours].get(species.lower(), set())


IN = ["|switch|p1a: A|Garchomp|100/100", "|switch|p2a: B|Blissey|100/100", "|turn|1"]


def race(first, second, extra=()):
    """One turn in which `first` (p1) moves before `second` (p2)."""
    return "\n".join(["|gametype|singles", "|player|p1|A|1", "|player|p2|B|2", "|gen|9",
                      f"|switch|p1a: X|{first}|100/100", f"|switch|p2a: Y|{second}|100/100", *extra, "|turn|1",
                      "|move|p1a: X|Earthquake|p2a: Y", "|-damage|p2a: Y|80/100", "|move|p2a: Y|Earthquake|p1a: X",
                      "|-damage|p1a: X|80/100", "|", "|upkeep", "|turn|2"])


class ScarfTests(unittest.TestCase):
    def seen(self, log):
        return item_clues.scarf_seen(log, extract_reveals(log))["p1"]

    def test_a_slow_pokemon_moving_first_has_a_scarf(self):
        self.assertEqual(self.seen(race("Great Tusk", "Dragapult")), {"greattusk"})

    def test_a_faster_pokemon_moving_first_says_nothing(self):
        self.assertEqual(self.seen(race("Dragapult", "Great Tusk")), set())

    def test_a_speed_boost_explains_it(self):
        self.assertEqual(self.seen(race("Great Tusk", "Dragapult", ["|-boost|p1a: X|spe|2"])), set())


class ItemClueTests(unittest.TestCase):
    def test_two_moves_without_switching_is_not_choice(self):
        out = ruled_out(IN + ["|move|p1a: A|Earthquake|p2a: B", "|turn|2", "|move|p1a: A|Dragon Claw|p2a: B"])
        self.assertIn("Choice Scarf", out)
        one = ruled_out(IN + ["|move|p1a: A|Earthquake|p2a: B", "|turn|2", "|move|p1a: A|Earthquake|p2a: B"])
        self.assertNotIn("Choice Scarf", one)

    def test_no_recoil_means_no_life_orb(self):
        hit = IN + ["|move|p1a: A|Earthquake|p2a: B", "|-damage|p2a: B|40/100"]
        self.assertIn("Life Orb", ruled_out(hit + ["|"]))
        self.assertNotIn("Life Orb", ruled_out(hit + ["|-damage|p1a: A|90/100|[from] item: Life Orb", "|"]))

    def test_contact_without_helmet_damage(self):
        hit = IN + ["|move|p1a: A|Dragon Claw|p2a: B", "|-damage|p2a: B|80/100", "|"]
        self.assertIn("Rocky Helmet", ruled_out(hit, species="Blissey", ours="p2"))

    def test_hit_and_still_in_means_no_eject_button_or_red_card(self):
        hit = IN + ["|move|p1a: A|Earthquake|p2a: B", "|-damage|p2a: B|40/100"]
        out = ruled_out(hit + ["|"], species="Blissey", ours="p2")
        self.assertTrue({"Eject Button", "Red Card"} <= out)
        pressed = ruled_out(hit + ["|-enditem|p2a: B|Eject Button", "|"], species="Blissey", ours="p2")
        self.assertNotIn("Eject Button", pressed)

    def test_berries_and_weakness_policy_that_never_went_off(self):
        low = IN + ["|move|p2a: B|Ice Beam|p1a: A", "|-supereffective|p1a: A", "|-damage|p1a: A|30/100",
                    "|-status|p1a: A|brn", "|", "|upkeep", "|turn|2"]
        out = ruled_out(low)
        self.assertTrue({"Sitrus Berry", "Lum Berry", "Weakness Policy"} <= out, out)
        self.assertNotIn("Chesto Berry", out)
        ate = list(low)
        ate.insert(ate.index("|-status|p1a: A|brn") + 1, "|-enditem|p1a: A|Lum Berry|[eat]")
        self.assertNotIn("Lum Berry", ruled_out(ate))
        late = low[:-1] + ["|-enditem|p1a: A|Sitrus Berry|[eat]", "|turn|2"]
        self.assertNotIn("Sitrus Berry", ruled_out(late))
        self.assertNotIn("Sitrus Berry", ruled_out(IN + ["|-ability|p2a: B|Unnerve"] + low[len(IN):]))

    def test_hurt_all_turn_without_leftovers(self):
        lines = IN + ["|-damage|p1a: A|60/100", "|turn|2", "|move|p1a: A|Swords Dance|p1a: A", "|", "|upkeep"]
        self.assertIn("Leftovers", ruled_out(lines))
        healed = lines[:-1] + ["|-heal|p1a: A|66/100|[from] item: Leftovers", "|upkeep"]
        self.assertNotIn("Leftovers", ruled_out(healed))
        fainted = IN + ["|-damage|p1a: A|60/100", "|turn|2", "|faint|p1a: A", "|upkeep"]
        self.assertNotIn("Leftovers", ruled_out(fainted))

    def test_knocked_out_from_full_without_sash(self):
        lines = IN + ["|move|p2a: B|Seismic Toss|p1a: A", "|-damage|p1a: A|0 fnt"]
        self.assertIn("Focus Sash", ruled_out(lines))

    def test_nothing_is_learned_after_the_item_is_gone(self):
        lines = IN + ["|-enditem|p1a: A|Leftovers|[from] move: Knock Off", "|move|p1a: A|Earthquake|p2a: B",
                      "|turn|2", "|move|p1a: A|Dragon Claw|p2a: B"]
        self.assertNotIn("Choice Band", ruled_out(lines))

    def test_illusion_side_is_left_alone(self):
        lines = IN + ["|switch|p1a: Z|Zoroark|100/100", "|move|p1a: Z|Nasty Plot|p1a: Z"]
        self.assertEqual(ruled_out(lines, species="Zoroark"), set())


if __name__ == "__main__":
    unittest.main()
