import unittest

from parser import parse_replay_log, normalize_forme


class TestParserBrought(unittest.TestCase):
    def test_pokemon_never_switched_in(self):
        log = (
            "|player|p1|Alice|\n"
            "|player|p2|Bob|\n"
            "|poke|p1|Landorus-Therian, M|\n"
            "|poke|p1|Clefable, F|\n"
            "|poke|p2|Dragapult, M|\n"
            "|poke|p2|Heatran, M|\n"
            "|teampreview\n"
            "|start\n"
            "|switch|p1a: Lando|Landorus-Therian, M|100/100\n"
            "|switch|p2a: Pult|Dragapult, M|100/100\n"
            "|turn|1\n"
            "|win|Alice\n"
        )
        result = parse_replay_log(log)
        self.assertIsNotNone(result)

        p1_team = result["p1_team"]
        self.assertEqual(len(p1_team), 2)
        # Landorus-Therian was switched in
        self.assertEqual(p1_team[0]["species"], "Landorus-Therian")
        self.assertTrue(p1_team[0]["brought"])
        # Clefable was never switched in
        self.assertEqual(p1_team[1]["species"], "Clefable")
        self.assertFalse(p1_team[1]["brought"])

        p2_team = result["p2_team"]
        self.assertEqual(len(p2_team), 2)
        # Dragapult was switched in
        self.assertEqual(p2_team[0]["species"], "Dragapult")
        self.assertTrue(p2_team[0]["brought"])
        # Heatran was never switched in
        self.assertEqual(p2_team[1]["species"], "Heatran")
        self.assertFalse(p2_team[1]["brought"])

    def test_pokemon_brought_via_drag(self):
        log = (
            "|player|p1|Alice|\n"
            "|player|p2|Bob|\n"
            "|poke|p1|Landorus-Therian, M|\n"
            "|poke|p1|Clefable, F|\n"
            "|poke|p1|Heatran, M|\n"
            "|poke|p2|Skarmory, M|\n"
            "|poke|p2|Dragapult, M|\n"
            "|teampreview\n"
            "|start\n"
            "|switch|p1a: Lando|Landorus-Therian, M|100/100\n"
            "|switch|p2a: Skarm|Skarmory, M|100/100\n"
            "|turn|1\n"
            "|move|p2a: Skarm|Whirlwind|p1a: Lando\n"
            "|drag|p1a: Clef|Clefable, F|100/100\n"
            "|turn|2\n"
            "|win|Bob\n"
        )
        result = parse_replay_log(log)
        self.assertIsNotNone(result)

        p1_team = result["p1_team"]
        self.assertEqual(len(p1_team), 3)
        # Landorus-Therian switched in
        self.assertEqual(p1_team[0]["species"], "Landorus-Therian")
        self.assertTrue(p1_team[0]["brought"])
        # Clefable appeared ONLY through |drag|
        self.assertEqual(p1_team[1]["species"], "Clefable")
        self.assertTrue(p1_team[1]["brought"])
        # Heatran was never switched or dragged in
        self.assertEqual(p1_team[2]["species"], "Heatran")
        self.assertFalse(p1_team[2]["brought"])

        p2_team = result["p2_team"]
        self.assertEqual(len(p2_team), 2)
        self.assertEqual(p2_team[0]["species"], "Skarmory")
        self.assertTrue(p2_team[0]["brought"])
        self.assertEqual(p2_team[1]["species"], "Dragapult")
        self.assertFalse(p2_team[1]["brought"])

    def test_forme_change_brought(self):
        # A Pokemon that appears as Landorus-Therian in the switch line
        # and is listed as Landorus-Therian in the team preview
        log = (
            "|player|p1|Alice|\n"
            "|player|p2|Bob|\n"
            "|poke|p1|Landorus-Therian, M|\n"
            "|poke|p1|Tornadus-Therian, M|\n"
            "|poke|p2|Thundurus-Therian, M|\n"
            "|poke|p2|Enamorus-Therian, F|\n"
            "|teampreview\n"
            "|start\n"
            "|switch|p1a: Lando|Landorus-Therian, M|100/100\n"
            "|switch|p2a: Thundurus|Thundurus-Therian, M|100/100\n"
            "|turn|1\n"
            "|win|Alice\n"
        )
        result = parse_replay_log(log)
        self.assertIsNotNone(result)

        p1_team = result["p1_team"]
        self.assertEqual(p1_team[0]["species"], "Landorus-Therian")
        self.assertTrue(p1_team[0]["brought"])
        self.assertEqual(p1_team[1]["species"], "Tornadus-Therian")
        self.assertFalse(p1_team[1]["brought"])

        p2_team = result["p2_team"]
        self.assertEqual(p2_team[0]["species"], "Thundurus-Therian")
        self.assertTrue(p2_team[0]["brought"])
        self.assertEqual(p2_team[1]["species"], "Enamorus-Therian")
        self.assertFalse(p2_team[1]["brought"])

    def test_in_battle_forme_change_brought(self):
        log = (
            "|player|p1|Red|\n"
            "|player|p2|Blue|\n"
            "|poke|p1|Aegislash, M|\n"
            "|poke|p1|Snorlax, M|\n"
            "|poke|p2|Darmanitan-Galar, M|\n"
            "|poke|p2|Slowbro, M|\n"
            "|teampreview\n"
            "|start\n"
            "|switch|p1a: Aegis|Aegislash, M|100/100\n"
            "|switch|p2a: Darm|Darmanitan-Galar, M|100/100\n"
            "|turn|1\n"
            "|-formechange|p1a: Aegis|Aegislash-Blade||[from] ability: Stance Change\n"
            "|move|p1a: Aegis|Shadow Ball|p2a: Darm\n"
            "|-formechange|p2a: Darm|Darmanitan-Galar-Zen||[from] ability: Zen Mode\n"
            "|turn|2\n"
            "|win|Red\n"
        )
        result = parse_replay_log(log)
        self.assertIsNotNone(result)

        p1_team = result["p1_team"]
        self.assertEqual(p1_team[0]["species"], "Aegislash")
        self.assertTrue(p1_team[0]["brought"])
        self.assertEqual(p1_team[1]["species"], "Snorlax")
        self.assertFalse(p1_team[1]["brought"])

        p2_team = result["p2_team"]
        self.assertEqual(p2_team[0]["species"], "Darmanitan-Galar")
        self.assertTrue(p2_team[0]["brought"])
        self.assertEqual(p2_team[1]["species"], "Slowbro")
        self.assertFalse(p2_team[1]["brought"])

    def test_forme_wildcard_preview_brought(self):
        log = (
            "|player|p1|Alice|\n"
            "|player|p2|Bob|\n"
            "|poke|p1|Urshifu-*, M|\n"
            "|poke|p1|Zapdos|\n"
            "|poke|p2|Toxapex, M|\n"
            "|teampreview\n"
            "|start\n"
            "|switch|p1a: Urshifu|Urshifu-Rapid-Strike, M|100/100\n"
            "|switch|p2a: Pex|Toxapex, M|100/100\n"
            "|turn|1\n"
            "|win|Alice\n"
        )
        result = parse_replay_log(log)
        self.assertIsNotNone(result)

        p1_team = result["p1_team"]
        self.assertEqual(p1_team[0]["species"], "Urshifu")
        self.assertTrue(p1_team[0]["brought"])
        self.assertEqual(p1_team[1]["species"], "Zapdos")
        self.assertFalse(p1_team[1]["brought"])


if __name__ == "__main__":
    unittest.main()
