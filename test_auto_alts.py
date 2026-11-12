"""Unit tests for the auto_alts discovery module."""

import copy
import unittest

from auto_alts import (
    _extract_all_post_replay_ids,
    _get_replay,
    discover_auto_alts,
    is_valid_alt_name,
    REPLAY_PERSPECTIVE_REGEX,
    SIGNAL_A_PERSPECTIVE,
    SIGNAL_B_PAIRING,
    SIGNAL_C_RECURRENCE,
    SIGNAL_D_RESULT,
)


class TestAutoAlts(unittest.TestCase):
    def test_lulikumu_case_strong(self):
        """lulikumu case: post links gen9ou-990627?p2, replay p1 'Wi Fihec Tuceg' p2 'aasu hug',

        pairing 'Wi Fihec Tuceg vs lulikumu' gives STRONG 'aasu hug'.
        """
        target = "lulikumu"
        post = {
            "post_id": "11189066",
            "thread_id": "3790739",
            "author": "lulikumu",
            "text_raw": (
                "won ggs\n\n"
                "https://replay.pokemonshowdown.com/smogtours-gen9ou-990627?p2\n"
                "https://replay.pokemonshowdown.com/smogtours-gen8ou-990640\n"
                "https://replay.pokemonshowdown.com/smogtours-gen7ou-990644\n\n"
                "Wi Fihec Tuceg vs lulikumu"
            ),
        }
        replays = {
            "smogtours-gen9ou-990627": {
                "id": "smogtours-gen9ou-990627",
                "players": ["Wi Fihec Tuceg", "aasu hug"],
                "winner": "Wi Fihec Tuceg",
                "cached": True,
            },
            "smogtours-gen8ou-990640": {
                "id": "smogtours-gen8ou-990640",
                "players": ["PlayerA", "PlayerB"],
                "cached": True,
            },
            "smogtours-gen7ou-990644": {
                "id": "smogtours-gen7ou-990644",
                "players": ["PlayerC", "PlayerD"],
                "cached": True,
            },
        }

        res = discover_auto_alts(target, replays, [post])

        self.assertIn("strong", res)
        self.assertIn("aasuhug", res["strong"])
        strong_entry = res["strong"]["aasuhug"]
        self.assertEqual(strong_entry["name"], "aasu hug")
        self.assertIn(SIGNAL_A_PERSPECTIVE, strong_entry["signals"])
        self.assertIn(SIGNAL_B_PAIRING, strong_entry["signals"])
        self.assertEqual(strong_entry["evidence"]["replay_id"], "smogtours-gen9ou-990627")
        self.assertEqual(strong_entry["evidence"]["side"], "p2")
        self.assertEqual(strong_entry["evidence"]["opponent"], "Wi Fihec Tuceg")
        # Multi-replay post gives D_RESULT not evaluated
        self.assertEqual(strong_entry["evidence"]["d_result"], "not evaluated")
        self.assertNotIn(SIGNAL_D_RESULT, strong_entry["signals"])
        # Should not be in weak
        self.assertNotIn("aasuhug", res["weak"])

    def test_uncached_replay_gives_weak(self):
        """Uncached replay gives WEAK even when A_PERSPECTIVE and B_PAIRING hold."""
        target = "lulikumu"
        post = {
            "post_id": "11189066",
            "thread_id": "3790739",
            "author": "lulikumu",
            "text_raw": (
                "https://replay.pokemonshowdown.com/gen9ou-990627?p2\n"
                "Wi Fihec Tuceg vs lulikumu"
            ),
        }
        # Replay marked cached=False
        replays = {
            "gen9ou-990627": {
                "id": "gen9ou-990627",
                "players": ["Wi Fihec Tuceg", "aasu hug"],
                "cached": False,
            }
        }

        res = discover_auto_alts(target, replays, [post])

        self.assertNotIn("aasuhug", res["strong"])
        self.assertIn("aasuhug", res["weak"])
        weak_entry = res["weak"]["aasuhug"]
        self.assertEqual(weak_entry["name"], "aasu hug")
        self.assertEqual(weak_entry["reason"], "uncached replay")

    def test_p1_maps_to_players_0(self):
        """?p1 perspective maps to players[0]."""
        target = "Alice"
        post = {
            "post_id": "101",
            "thread_id": "1",
            "author": "Alice",
            "text_raw": (
                "https://replay.pokemonshowdown.com/gen9ou-11111?p1\n"
                "Alice vs BobOpponent"
            ),
        }
        replays = {
            "gen9ou-11111": {
                "id": "gen9ou-11111",
                "players": ["AliceAlt", "BobOpponent"],
                "cached": True,
            }
        }

        res = discover_auto_alts(target, replays, [post])

        self.assertIn("alicealt", res["strong"])
        self.assertEqual(res["strong"]["alicealt"]["name"], "AliceAlt")
        self.assertEqual(res["strong"]["alicealt"]["evidence"]["side"], "p1")
        self.assertNotIn("bobopponent", res["strong"])

    def test_gg_ggs_never_counts_as_result_word(self):
        """'gg'/'ggs' never counts as a result word for D_RESULT."""
        target = "Alice"
        post = {
            "post_id": "102",
            "thread_id": "1",
            "author": "Alice",
            "text_raw": "ggs https://replay.pokemonshowdown.com/gen9ou-22222?p1\nAlice vs Charlie",
        }
        replays = {
            "gen9ou-22222": {
                "id": "gen9ou-22222",
                "players": ["AliceAlt", "Charlie"],
                "winner": "AliceAlt",
                "cached": True,
            }
        }

        res = discover_auto_alts(target, replays, [post])

        self.assertIn("alicealt", res["strong"])
        # D_RESULT must NOT be present
        self.assertNotIn(SIGNAL_D_RESULT, res["strong"]["alicealt"]["signals"])
        self.assertEqual(res["strong"]["alicealt"]["evidence"]["d_result"], "none")

    def test_multi_replay_post_gives_d_result_not_evaluated(self):
        """Multi-replay post gives D_RESULT 'not evaluated' even if won/win is present."""
        target = "Alice"
        post = {
            "post_id": "103",
            "thread_id": "1",
            "author": "Alice",
            "text_raw": (
                "won the set!\n"
                "https://replay.pokemonshowdown.com/gen9ou-33333?p1\n"
                "https://replay.pokemonshowdown.com/gen9ou-44444\n"
                "Alice vs David"
            ),
        }
        replays = {
            "gen9ou-33333": {
                "id": "gen9ou-33333",
                "players": ["AliceAlt", "David"],
                "winner": "AliceAlt",
                "cached": True,
            },
            "gen9ou-44444": {
                "id": "gen9ou-44444",
                "players": ["AliceAlt", "David"],
                "winner": "AliceAlt",
                "cached": True,
            },
        }

        res = discover_auto_alts(target, replays, [post])

        self.assertIn("alicealt", res["strong"])
        self.assertEqual(res["strong"]["alicealt"]["evidence"]["d_result"], "not evaluated")
        self.assertNotIn(SIGNAL_D_RESULT, res["strong"]["alicealt"]["signals"])

    def test_single_replay_won_evaluates_d_result(self):
        """Single replay post with 'won' evaluates D_RESULT successfully."""
        target = "Alice"
        post = {
            "post_id": "104",
            "thread_id": "1",
            "author": "Alice",
            "text_raw": "won\nhttps://replay.pokemonshowdown.com/gen9ou-55555?p1\nAlice vs Eve",
        }
        replays = {
            "gen9ou-55555": {
                "id": "gen9ou-55555",
                "players": ["AliceAlt", "Eve"],
                "winner": "AliceAlt",
                "cached": True,
            }
        }

        res = discover_auto_alts(target, replays, [post])

        self.assertIn("alicealt", res["strong"])
        self.assertIn(SIGNAL_D_RESULT, res["strong"]["alicealt"]["signals"])
        self.assertEqual(res["strong"]["alicealt"]["evidence"]["d_result"], "won")

    def test_opponent_guard_wi_fihec_tuceg(self):
        """Opponent guard: target Wi Fihec Tuceg must never get lulikumu or aasu hug."""
        target = "Wi Fihec Tuceg"
        post = {
            "post_id": "11189066",
            "thread_id": "3790739",
            "author": "lulikumu",
            "text_raw": (
                "won ggs\n\n"
                "https://replay.pokemonshowdown.com/gen9ou-990627?p2\n\n"
                "Wi Fihec Tuceg vs lulikumu"
            ),
        }
        replays = {
            "gen9ou-990627": {
                "id": "gen9ou-990627",
                "players": ["Wi Fihec Tuceg", "aasu hug"],
                "winner": "Wi Fihec Tuceg",
                "cached": True,
            }
        }

        res = discover_auto_alts(target, replays, [post])

        self.assertNotIn("lulikumu", res["strong"])
        self.assertNotIn("lulikumu", res["weak"])
        self.assertNotIn("aasuhug", res["strong"])
        self.assertNotIn("aasuhug", res["weak"])

    def test_name_checks_valid_and_rejected(self):
        """'aasu hug' and 'Wi Fihec Tuceg' pass name checks; 'x vs' and a 19-char name are rejected."""
        # Valid names
        self.assertTrue(is_valid_alt_name("aasu hug", target="PlayerX"))
        self.assertTrue(is_valid_alt_name("Wi Fihec Tuceg", target="PlayerX"))

        # Ending in ' vs' or ' vs.'
        self.assertFalse(is_valid_alt_name("x vs", target="PlayerX"))
        self.assertFalse(is_valid_alt_name("Rupu858 vs", target="PlayerX"))
        self.assertFalse(is_valid_alt_name("Player vs.", target="PlayerX"))

        # Length checks: 19 characters rejected, 1-18 allowed
        nineteen_char_name = "abcdefghijklmnopqrs"  # len 19
        eighteen_char_name = "abcdefghijklmnopqr"   # len 18
        self.assertEqual(len(nineteen_char_name), 19)
        self.assertEqual(len(eighteen_char_name), 18)
        self.assertFalse(is_valid_alt_name(nineteen_char_name, target="PlayerX"))
        self.assertTrue(is_valid_alt_name(eighteen_char_name, target="PlayerX"))

        # Generic tier words rejected
        self.assertFalse(is_valid_alt_name("gen9ou", target="PlayerX"))
        self.assertFalse(is_valid_alt_name("smogtours", target="PlayerX"))
        self.assertFalse(is_valid_alt_name("replay", target="PlayerX"))

        # Target itself and known alts rejected
        self.assertFalse(is_valid_alt_name("PlayerX", target="PlayerX"))
        self.assertFalse(is_valid_alt_name("KnownAlt", target="PlayerX", known_alt_ids=["KnownAlt"]))

        # Opponents rejected
        self.assertFalse(is_valid_alt_name("OpponentPlayer", target="PlayerX", opponent_ids=["OpponentPlayer"]))

    def test_pure_function_does_not_mutate_or_write(self):
        """discover_auto_alts is a pure function and does not modify its inputs."""
        target = "lulikumu"
        post = {
            "post_id": "11189066",
            "thread_id": "3790739",
            "author": "lulikumu",
            "text_raw": (
                "https://replay.pokemonshowdown.com/gen9ou-990627?p2\n"
                "Wi Fihec Tuceg vs lulikumu"
            ),
        }
        replays = {
            "gen9ou-990627": {
                "id": "gen9ou-990627",
                "players": ["Wi Fihec Tuceg", "aasu hug"],
                "cached": True,
            }
        }

        replays_snapshot = copy.deepcopy(replays)
        post_snapshot = copy.deepcopy(post)

        res = discover_auto_alts(target, replays, [post], known_alt_ids=("myalt",))

        # Inputs must be unchanged
        self.assertEqual(replays, replays_snapshot)
        self.assertEqual(post, post_snapshot)
        self.assertIsInstance(res, dict)
        self.assertIn("strong", res)
        self.assertIn("weak", res)

    def test_c_recurrence_signal(self):
        """C_RECURRENCE appears when candidate is observed across multiple replays."""
        target = "Alice"
        posts = [
            {
                "post_id": "1",
                "thread_id": "t1",
                "author": "Alice",
                "text_raw": "https://replay.pokemonshowdown.com/gen9ou-1?p1\nAlice vs Opponent1",
            },
            {
                "post_id": "2",
                "thread_id": "t1",
                "author": "Alice",
                "text_raw": "https://replay.pokemonshowdown.com/gen9ou-2?p1\nAlice vs Opponent2",
            },
        ]
        replays = {
            "gen9ou-1": {
                "id": "gen9ou-1",
                "players": ["AliceAlt", "Opponent1"],
                "cached": True,
            },
            "gen9ou-2": {
                "id": "gen9ou-2",
                "players": ["AliceAlt", "Opponent2"],
                "cached": True,
            },
        }

        res = discover_auto_alts(target, replays, posts)

        self.assertIn("alicealt", res["strong"])
        self.assertIn(SIGNAL_C_RECURRENCE, res["strong"]["alicealt"]["signals"])

    def test_non_author_post_does_not_give_a_perspective(self):
        """Post authored by someone other than target does not give A_PERSPECTIVE."""
        target = "Alice"
        post = {
            "post_id": "1",
            "thread_id": "t1",
            "author": "CharlieOther",  # not Alice or known alt
            "text_raw": "https://replay.pokemonshowdown.com/gen9ou-1?p1\nAlice vs Opponent1",
        }
        replays = {
            "gen9ou-1": {
                "id": "gen9ou-1",
                "players": ["AliceAlt", "Opponent1"],
                "cached": True,
            }
        }

        res = discover_auto_alts(target, replays, [post])

        # B_PAIRING holds from replay combatants, but A_PERSPECTIVE does not hold because author is CharlieOther.
        # So AliceAlt is WEAK (B_PAIRING only), never STRONG.
        self.assertNotIn("alicealt", res["strong"])
        self.assertIn("alicealt", res["weak"])
        self.assertEqual(res["weak"]["alicealt"]["reason"], "B_PAIRING only")

    def test_extract_replay_links_full_url(self):
        """replay_links with full URL extracts exact replay id, never 'https'."""
        post = {"replay_links": ["https://replay.pokemonshowdown.com/smogtours-gen9ou-990627"]}
        ids = _extract_all_post_replay_ids(post)
        self.assertEqual(ids, ["smogtours-gen9ou-990627"])

    def test_link_in_both_text_raw_and_replay_links_evaluates_d_result(self):
        """Post with link in both text_raw and replay_links is NOT multi-replay and evaluates D_RESULT."""
        target = "Alice"
        link = "https://replay.pokemonshowdown.com/smogtours-gen9ou-990627"
        post = {
            "post_id": "1",
            "thread_id": "t1",
            "author": "Alice",
            "replay_links": [link],
            "text_raw": f"won\n{link}?p1\nAlice vs BobOpponent",
        }
        replays = {
            "smogtours-gen9ou-990627": {
                "id": "smogtours-gen9ou-990627",
                "players": ["AliceAlt", "BobOpponent"],
                "winner": "AliceAlt",
                "cached": True,
            }
        }
        res = discover_auto_alts(target, replays, [post])
        self.assertIn("alicealt", res["strong"])
        strong_entry = res["strong"]["alicealt"]
        self.assertIn(SIGNAL_D_RESULT, strong_entry["signals"])
        self.assertEqual(strong_entry["evidence"]["d_result"], "won")

    def test_bare_id_in_replay_links(self):
        """A bare replay ID in replay_links is recognized and stripped of query/fragment."""
        post = {"replay_links": ["smogtours-gen9ou-990627?p1#anchor"]}
        ids = _extract_all_post_replay_ids(post)
        self.assertEqual(ids, ["smogtours-gen9ou-990627"])

        post2 = {"replay_links": ["gen9ou-123456"]}
        ids2 = _extract_all_post_replay_ids(post2)
        self.assertEqual(ids2, ["gen9ou-123456"])

    def test_two_different_links_count_as_multi_replay(self):
        """Two distinct replay links in post count as multi-replay and mark D_RESULT as not evaluated."""
        post = {
            "replay_links": [
                "https://replay.pokemonshowdown.com/smogtours-gen9ou-990627",
                "https://replay.pokemonshowdown.com/smogtours-gen9ou-990628",
            ]
        }
        ids = _extract_all_post_replay_ids(post)
        self.assertEqual(ids, ["smogtours-gen9ou-990627", "smogtours-gen9ou-990628"])

        # Multi-replay post with 'won' gives 'not evaluated'
        full_post = {
            "post_id": "1",
            "thread_id": "t1",
            "author": "Alice",
            "replay_links": [
                "https://replay.pokemonshowdown.com/smogtours-gen9ou-990627",
                "https://replay.pokemonshowdown.com/smogtours-gen9ou-990628",
            ],
            "text_raw": "won\nhttps://replay.pokemonshowdown.com/smogtours-gen9ou-990627?p1\nAlice vs Bob",
        }
        replays = {
            "smogtours-gen9ou-990627": {
                "id": "smogtours-gen9ou-990627",
                "players": ["AliceAlt", "Bob"],
                "winner": "AliceAlt",
                "cached": True,
            },
            "smogtours-gen9ou-990628": {
                "id": "smogtours-gen9ou-990628",
                "players": ["AliceAlt", "Bob"],
                "winner": "AliceAlt",
                "cached": True,
            },
        }
        res = discover_auto_alts("Alice", replays, [full_post])
        self.assertIn("alicealt", res["strong"])
        self.assertEqual(res["strong"]["alicealt"]["evidence"]["d_result"], "not evaluated")
        self.assertNotIn(SIGNAL_D_RESULT, res["strong"]["alicealt"]["signals"])

    def test_get_replay_exact_and_smogtours_prefix_rules(self):
        """_get_replay matches exact (case-insensitive) or +/- leading 'smogtours-', rejecting fuzzy matches."""
        # Dict lookup:
        data_dict = {
            "gen9ou-100": {"id": "gen9ou-100", "players": ["P1", "P2"]},
            "smogtours-gen9ou-200": {"id": "smogtours-gen9ou-200", "players": ["P3", "P4"]},
        }
        # 1. Exact matches (case-insensitive)
        self.assertIsNotNone(_get_replay(data_dict, "gen9ou-100"))
        self.assertIsNotNone(_get_replay(data_dict, "GEN9OU-100"))
        self.assertIsNotNone(_get_replay(data_dict, "smogtours-gen9ou-200"))
        self.assertIsNotNone(_get_replay(data_dict, "SMOGTOURS-GEN9OU-200"))

        # 2. Add leading 'smogtours-'
        self.assertIsNotNone(_get_replay(data_dict, "smogtours-gen9ou-100"))
        self.assertIsNotNone(_get_replay(data_dict, "SMOGTOURS-gen9ou-100"))

        # 3. Remove leading 'smogtours-'
        self.assertIsNotNone(_get_replay(data_dict, "gen9ou-200"))
        self.assertIsNotNone(_get_replay(data_dict, "GEN9OU-200"))

        # 4. Fuzzy / substring matches must be rejected (return None)
        self.assertIsNone(_get_replay(data_dict, "100"))
        self.assertIsNone(_get_replay(data_dict, "ou-100"))
        self.assertIsNone(_get_replay(data_dict, "gen9ou-10"))
        self.assertIsNone(_get_replay(data_dict, "200"))
        self.assertIsNone(_get_replay(data_dict, "gen9ou-20"))
        self.assertIsNone(_get_replay(data_dict, "other-gen9ou-100"))

        # Sequence (list) lookup:
        data_list = [
            {"id": "gen9ou-100", "players": ["P1", "P2"]},
            {"id": "smogtours-gen9ou-200", "players": ["P3", "P4"]},
        ]
        self.assertIsNotNone(_get_replay(data_list, "gen9ou-100"))
        self.assertIsNotNone(_get_replay(data_list, "smogtours-gen9ou-100"))
        self.assertIsNotNone(_get_replay(data_list, "gen9ou-200"))
        self.assertIsNone(_get_replay(data_list, "100"))
        self.assertIsNone(_get_replay(data_list, "200"))
        self.assertIsNone(_get_replay(data_list, "gen9ou-10"))

    def test_non_perspective_first_then_perspective_updates_evidence(self):
        """Non-perspective post linking replay first, followed by target's ?p2 post, gives correct side and post_id."""
        target = "Alice"
        replays = {
            "gen9ou-9999": {
                "id": "gen9ou-9999",
                "players": ["BobOpponent", "AliceAlt"],
                "cached": True,
            }
        }
        # Post 1: non-perspective post by someone else or pairing thread
        post1 = {
            "post_id": "post-101",
            "thread_id": "thread-1",
            "author": "TournamentDirector",
            "text_raw": (
                "Pairings:\nAlice vs BobOpponent\n"
                "https://replay.pokemonshowdown.com/gen9ou-9999"
            ),
        }
        # Post 2: target-authored post linking the replay with ?p2
        post2 = {
            "post_id": "post-102",
            "thread_id": "thread-1",
            "author": "Alice",
            "text_raw": "https://replay.pokemonshowdown.com/gen9ou-9999?p2",
        }

        res = discover_auto_alts(target, replays, [post1, post2])

        self.assertIn("alicealt", res["strong"])
        evidence = res["strong"]["alicealt"]["evidence"]
        self.assertEqual(evidence["side"], "p2")
        self.assertEqual(evidence["post_id"], "post-102")
        self.assertEqual(evidence["link"], "https://replay.pokemonshowdown.com/gen9ou-9999?p2")
        self.assertEqual(evidence["opponent"], "BobOpponent")
        self.assertEqual(evidence["combatants"], ["BobOpponent", "AliceAlt"])
        self.assertEqual(evidence["recurrence_count"], 1)

    def test_recurrence_counts_cached_replays_only(self):
        """Recurrence and C_RECURRENCE count cached replays only."""
        target = "Alice"
        # 3 replays: 1 cached, 2 uncached
        replays = {
            "gen9ou-1": {
                "id": "gen9ou-1",
                "players": ["AliceAlt", "Opponent1"],
                "cached": True,
            },
            "gen9ou-2": {
                "id": "gen9ou-2",
                "players": ["AliceAlt", "Opponent2"],
                "cached": False,
            },
            "gen9ou-3": {
                "id": "gen9ou-3",
                "players": ["AliceAlt", "Opponent3"],
                "cached": False,
            },
        }
        posts = [
            {
                "post_id": "1",
                "thread_id": "t1",
                "author": "Alice",
                "text_raw": "https://replay.pokemonshowdown.com/gen9ou-1?p1\nAlice vs Opponent1",
            },
            {
                "post_id": "2",
                "thread_id": "t1",
                "author": "Alice",
                "text_raw": "https://replay.pokemonshowdown.com/gen9ou-2?p1\nAlice vs Opponent2",
            },
            {
                "post_id": "3",
                "thread_id": "t1",
                "author": "Alice",
                "text_raw": "https://replay.pokemonshowdown.com/gen9ou-3?p1\nAlice vs Opponent3",
            },
        ]

        res = discover_auto_alts(target, replays, posts)
        self.assertIn("alicealt", res["strong"])
        strong_entry = res["strong"]["alicealt"]
        # Even though there are 3 replays, only 1 is cached, so recurrence_count is 1
        self.assertEqual(strong_entry["evidence"]["recurrence_count"], 1)
        # C_RECURRENCE must NOT be added (requires > 1 cached)
        self.assertNotIn(SIGNAL_C_RECURRENCE, strong_entry["signals"])

        # Now mark gen9ou-2 as cached=True -> 2 cached replays
        replays["gen9ou-2"]["cached"] = True
        res2 = discover_auto_alts(target, replays, posts)
        self.assertIn("alicealt", res2["strong"])
        strong_entry2 = res2["strong"]["alicealt"]
        self.assertEqual(strong_entry2["evidence"]["recurrence_count"], 2)
        # C_RECURRENCE must now be present
        self.assertIn(SIGNAL_C_RECURRENCE, strong_entry2["signals"])


if __name__ == "__main__":
    unittest.main()
