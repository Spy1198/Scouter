"""Unit tests for suggested-only alts heuristic (Task 6).

Covers all 6 heuristic rules with positive controls:
- Rule 1: Author isolation, quote stripping, URL slug
- Rule 2: Exact to_id vs substring (Dan/Jordan), clan tag stripping
- Rule 3: Signal (b) same-thread pairing opponent isolation
- Rule 4: Multi-replay post, empty players
- Rule 5: Known alts excluded, contradictory claims dropped
- Rule 6: Agreement (strong), single signal (weak), disagreement dropped
- Pipeline integration: Counts and scouted alts remain unchanged
"""

import io
import sys
import unittest

from suggestions import (
    strip_urls,
    strip_quotes,
    get_post_replay_ids,
    suggest_alts,
)
from scout import print_suggested_alts


class TestSuggestedAlts(unittest.TestCase):

    def test_author_isolation(self):
        """Rule 1: Post author must be target or known alt for signal (a)."""
        # Negative: Post authored by bystander
        unconfirmed = [
            {
                "replay_id": "gen9ou-1001",
                "post_id": "p1",
                "players": ["UnknownAlt", "OpponentX"],
                "winner": "UnknownAlt",
            }
        ]
        posts_by_id = {
            "p1": {
                "author": "BystanderUser",
                "content": "won in 3 ggs",
                "replay_links": ["https://replay.pokemonshowdown.com/gen9ou-1001"],
            }
        }
        res_neg = suggest_alts(
            target="TargetHero",
            known_alts=[],
            unconfirmed=unconfirmed,
            posts_by_id=posts_by_id,
            pairings_by_thread={},
        )
        self.assertEqual(len(res_neg["strong"]), 0)
        self.assertEqual(len(res_neg["weak"]), 0)

        # Positive control: Post authored by TargetHero
        posts_by_id["p1"]["author"] = "TargetHero"
        res_pos = suggest_alts(
            target="TargetHero",
            known_alts=[],
            unconfirmed=unconfirmed,
            posts_by_id=posts_by_id,
            pairings_by_thread={},
        )
        self.assertIn("unknownalt", res_pos["weak"])
        self.assertEqual(res_pos["weak"]["unknownalt"]["candidate"], "UnknownAlt")
        self.assertEqual(res_pos["weak"]["unknownalt"]["category"], "weak")

    def test_quote_stripping(self):
        """Rule 1: BBCode [QUOTE] and XenForo 'X said:' must be stripped before won/lost check."""
        # Positive control: Text has "won in 3" without quote -> win claim
        text_pos = "won in 3 ggs"
        clean_pos = strip_quotes(text_pos)
        self.assertIn("won", clean_pos)

        # Negative / test: Quoted text says "won", but post author actually says "lost"
        text_bbcode = "[QUOTE=Opponent]I won 2-0[/QUOTE] lost in 3 ggs"
        clean_bbcode = strip_quotes(text_bbcode)
        self.assertNotIn("won", clean_bbcode)
        self.assertIn("lost", clean_bbcode)

        text_xenforo = "Opponent said: won in 2 Click to expand...\nlost in 3 ggs"
        clean_xen = strip_quotes(text_xenforo)
        self.assertNotIn("won", clean_xen)
        self.assertIn("lost", clean_xen)

        # End-to-end with suggest_alts: author claimed loss, winner was OpponentX, candidate is loser
        unconfirmed = [
            {
                "replay_id": "gen9ou-1002",
                "post_id": "p2",
                "players": ["UnknownAlt", "OpponentX"],
                "winner": "OpponentX",
            }
        ]
        posts_by_id = {
            "p2": {
                "author": "TargetHero",
                "content": "[QUOTE=OpponentX]I won in 3[/QUOTE] lost in 3 ggs",
                "replay_links": ["https://replay.pokemonshowdown.com/gen9ou-1002"],
            }
        }
        res = suggest_alts(
            target="TargetHero",
            known_alts=[],
            unconfirmed=unconfirmed,
            posts_by_id=posts_by_id,
            pairings_by_thread={},
        )
        # Because quote was stripped, claim is "lost", so candidate is the replay loser (UnknownAlt)
        self.assertIn("unknownalt", res["weak"])
        self.assertEqual(res["weak"]["unknownalt"]["candidate"], "UnknownAlt")

    def test_url_slug(self):
        """Rule 1: URL slugs like '...-won-...' must be stripped so they don't trigger win regex."""
        # Positive control: Bare "won" keyword triggers win
        self.assertIn("won", strip_urls("I won in 3"))

        # Negative / test: "won" only appears inside URL slug, text actually says "lost"
        text_with_url = "lost in 3 https://replay.pokemonshowdown.com/gen9ou-won-99999999"
        clean = strip_urls(text_with_url)
        self.assertNotIn("won", clean)
        self.assertIn("lost", clean)

        unconfirmed = [
            {
                "replay_id": "gen9ou-1003",
                "post_id": "p3",
                "players": ["UnknownAlt", "OpponentX"],
                "winner": "OpponentX",
            }
        ]
        posts_by_id = {
            "p3": {
                "author": "TargetHero",
                "content": "lost in 3 https://replay.pokemonshowdown.com/gen9ou-won-99999999",
                "replay_links": ["https://replay.pokemonshowdown.com/gen9ou-1003"],
            }
        }
        res = suggest_alts(
            target="TargetHero",
            known_alts=[],
            unconfirmed=unconfirmed,
            posts_by_id=posts_by_id,
            pairings_by_thread={},
        )
        self.assertIn("unknownalt", res["weak"])
        self.assertEqual(res["weak"]["unknownalt"]["candidate"], "UnknownAlt")

    def test_exact_to_id_vs_substring(self):
        """Rule 2: Names compared ONLY by exact to_id(strip_clan_tag(x)) equality (no substring)."""
        # Negative / test: Target is "Dan", thread pairing is "Jordan vs Opponent"
        # "dan" is a substring of "jordan", but must NOT match!
        unconfirmed = [
            {
                "replay_id": "gen9ou-1004",
                "thread_id": "t1",
                "players": ["MysteryAlt", "OpponentBob"],
                "winner": "MysteryAlt",
            }
        ]
        pairings_by_thread = {
            "t1": [
                (["Jordan"], ["OpponentBob"], "Jordan vs OpponentBob"),
            ]
        }
        res_neg = suggest_alts(
            target="Dan",
            known_alts=[],
            unconfirmed=unconfirmed,
            posts_by_id={},
            pairings_by_thread=pairings_by_thread,
        )
        self.assertEqual(len(res_neg["strong"]), 0)
        self.assertEqual(len(res_neg["weak"]), 0)

        # Positive control: Target is "Dan", thread pairing is "Dan vs OpponentBob"
        pairings_by_thread_pos = {
            "t1": [
                (["Dan"], ["OpponentBob"], "Dan vs OpponentBob"),
            ]
        }
        res_pos = suggest_alts(
            target="Dan",
            known_alts=[],
            unconfirmed=unconfirmed,
            posts_by_id={},
            pairings_by_thread=pairings_by_thread_pos,
        )
        self.assertIn("mysteryalt", res_pos["weak"])
        self.assertEqual(res_pos["weak"]["mysteryalt"]["candidate"], "MysteryAlt")

    def test_clan_tag(self):
        """Rule 2: Clan tags bracketed or parenthesized are stripped for equality."""
        # Positive control: Opponent in pairing is "[AF] Bob", replay player is "Bob"
        unconfirmed = [
            {
                "replay_id": "gen9ou-1005",
                "thread_id": "t2",
                "players": ["CandidateAlt", "Bob"],
                "winner": "CandidateAlt",
            }
        ]
        pairings_by_thread = {
            "t2": [
                (["TargetHero"], ["[AF] Bob"], "TargetHero vs [AF] Bob"),
            ]
        }
        res = suggest_alts(
            target="TargetHero",
            known_alts=[],
            unconfirmed=unconfirmed,
            posts_by_id={},
            pairings_by_thread=pairings_by_thread,
        )
        self.assertIn("candidatealt", res["weak"])
        self.assertEqual(res["weak"]["candidatealt"]["candidate"], "CandidateAlt")

        # Negative: Unrelated clan member "[AF] Charlie" does not match "Bob"
        pairings_neg = {
            "t2": [
                (["TargetHero"], ["[AF] Charlie"], "TargetHero vs [AF] Charlie"),
            ]
        }
        res_neg = suggest_alts(
            target="TargetHero",
            known_alts=[],
            unconfirmed=unconfirmed,
            posts_by_id={},
            pairings_by_thread=pairings_neg,
        )
        self.assertEqual(len(res_neg["strong"]), 0)
        self.assertEqual(len(res_neg["weak"]), 0)

    def test_known_alts_excluded(self):
        """Rule 5: Candidate must not be a known alt or the target player."""
        # Positive control: Replay winner is unknown alt -> suggested
        unconfirmed = [
            {
                "replay_id": "gen9ou-1006",
                "post_id": "p6",
                "players": ["AlreadyKnownAlt", "OpponentX"],
                "winner": "AlreadyKnownAlt",
            }
        ]
        posts_by_id = {
            "p6": {
                "author": "TargetHero",
                "content": "won in 3",
                "replay_links": ["https://replay.pokemonshowdown.com/gen9ou-1006"],
            }
        }
        res_pos = suggest_alts(
            target="TargetHero",
            known_alts=[],
            unconfirmed=unconfirmed,
            posts_by_id=posts_by_id,
            pairings_by_thread={},
        )
        self.assertIn("alreadyknownalt", res_pos["weak"])
        self.assertEqual(res_pos["weak"]["alreadyknownalt"]["candidate"], "AlreadyKnownAlt")

        # Negative / test: Candidate is already in known_alts -> excluded!
        res_neg = suggest_alts(
            target="TargetHero",
            known_alts=["AlreadyKnownAlt"],
            unconfirmed=unconfirmed,
            posts_by_id=posts_by_id,
            pairings_by_thread={},
        )
        self.assertEqual(len(res_neg["strong"]), 0)
        self.assertEqual(len(res_neg["weak"]), 0)

    def test_contradictory_claims(self):
        """Rule 5: Claim contradicting X as winner = drop row."""
        # Positive control: Author claims win, replay winner is UnknownAlt (not opponent X)
        unconfirmed = [
            {
                "replay_id": "gen9ou-1007",
                "thread_id": "t7",
                "post_id": "p7",
                "players": ["UnknownAlt", "OpponentX"],
                "winner": "UnknownAlt",
            }
        ]
        pairings = {
            "t7": [
                (["TargetHero"], ["OpponentX"], "TargetHero vs OpponentX"),
            ]
        }
        posts = {
            "p7": {
                "author": "TargetHero",
                "content": "won in 3 ggs",
                "replay_links": ["https://replay.pokemonshowdown.com/gen9ou-1007"],
            }
        }
        res_pos = suggest_alts(
            target="TargetHero",
            known_alts=[],
            unconfirmed=unconfirmed,
            posts_by_id=posts,
            pairings_by_thread=pairings,
        )
        self.assertIn("unknownalt", res_pos["strong"])
        self.assertEqual(res_pos["strong"]["unknownalt"]["candidate"], "UnknownAlt")

        # Negative 1: Author claims win, but replay winner is OpponentX -> drop!
        unconfirmed_neg1 = [
            {
                "replay_id": "gen9ou-1007",
                "thread_id": "t7",
                "post_id": "p7",
                "players": ["UnknownAlt", "OpponentX"],
                "winner": "OpponentX",
            }
        ]
        res_neg1 = suggest_alts(
            target="TargetHero",
            known_alts=[],
            unconfirmed=unconfirmed_neg1,
            posts_by_id=posts,
            pairings_by_thread=pairings,
        )
        self.assertEqual(len(res_neg1["strong"]), 0)
        self.assertEqual(len(res_neg1["weak"]), 0)

        # Negative 2: Author claims loss, but replay winner is UnknownAlt (not OpponentX) -> drop!
        posts_loss = {
            "p7": {
                "author": "TargetHero",
                "content": "lost in 3 ggs",
                "replay_links": ["https://replay.pokemonshowdown.com/gen9ou-1007"],
            }
        }
        res_neg2 = suggest_alts(
            target="TargetHero",
            known_alts=[],
            unconfirmed=unconfirmed,  # winner is UnknownAlt
            posts_by_id=posts_loss,
            pairings_by_thread=pairings,
        )
        self.assertEqual(len(res_neg2["strong"]), 0)
        self.assertEqual(len(res_neg2["weak"]), 0)

    def test_thread_isolation(self):
        """Rule 3: Pairings must come from the SAME thread as the replay."""
        # Positive control: Pairing is in thread 100, replay is in thread 100
        unconfirmed = [
            {
                "replay_id": "gen9ou-1008",
                "thread_id": "100",
                "players": ["CandidateAlt", "OpponentBob"],
                "winner": "CandidateAlt",
            }
        ]
        pairings = {
            "100": [
                (["TargetHero"], ["OpponentBob"], "TargetHero vs OpponentBob"),
            ],
            "200": [],
        }
        res_pos = suggest_alts(
            target="TargetHero",
            known_alts=[],
            unconfirmed=unconfirmed,
            posts_by_id={},
            pairings_by_thread=pairings,
        )
        self.assertIn("candidatealt", res_pos["weak"])
        self.assertEqual(res_pos["weak"]["candidatealt"]["candidate"], "CandidateAlt")

        # Negative / test: Pairing is in thread 200, but replay was in thread 100
        pairings_diff = {
            "200": [
                (["TargetHero"], ["OpponentBob"], "TargetHero vs OpponentBob"),
            ]
        }
        res_neg = suggest_alts(
            target="TargetHero",
            known_alts=[],
            unconfirmed=unconfirmed,
            posts_by_id={},
            pairings_by_thread=pairings_diff,
        )
        self.assertEqual(len(res_neg["strong"]), 0)
        self.assertEqual(len(res_neg["weak"]), 0)

    def test_multi_replay_post(self):
        """Rule 4: Skip posts linking more than one replay for signal (a)."""
        # Positive control: Post linking exactly 1 replay allows signal (a)
        unconfirmed = [
            {
                "replay_id": "gen9ou-1009",
                "post_id": "p9",
                "players": ["CandidateAlt", "OpponentX"],
                "winner": "CandidateAlt",
            }
        ]
        posts_single = {
            "p9": {
                "author": "TargetHero",
                "content": "won in 3",
                "replay_links": ["https://replay.pokemonshowdown.com/gen9ou-1009"],
            }
        }
        res_pos = suggest_alts(
            target="TargetHero",
            known_alts=[],
            unconfirmed=unconfirmed,
            posts_by_id=posts_single,
            pairings_by_thread={},
        )
        self.assertIn("candidatealt", res_pos["weak"])
        self.assertEqual(res_pos["weak"]["candidatealt"]["candidate"], "CandidateAlt")

        # Negative / test: Post links 2 replays -> signal (a) skipped
        posts_multi = {
            "p9": {
                "author": "TargetHero",
                "content": "won in 3",
                "replay_links": [
                    "https://replay.pokemonshowdown.com/gen9ou-1009",
                    "https://replay.pokemonshowdown.com/gen9ou-1010",
                ],
            }
        }
        res_neg = suggest_alts(
            target="TargetHero",
            known_alts=[],
            unconfirmed=unconfirmed,
            posts_by_id=posts_multi,
            pairings_by_thread={},
        )
        self.assertEqual(len(res_neg["strong"]), 0)
        self.assertEqual(len(res_neg["weak"]), 0)

    def test_empty_players(self):
        """Rule 4: Skip rows with empty players."""
        # Positive control: Replay with 2 players is processed
        unconfirmed_pos = [
            {
                "replay_id": "gen9ou-1011",
                "post_id": "p11",
                "players": ["CandidateAlt", "OpponentX"],
                "winner": "CandidateAlt",
            }
        ]
        posts = {
            "p11": {
                "author": "TargetHero",
                "content": "won in 3",
                "replay_links": ["https://replay.pokemonshowdown.com/gen9ou-1011"],
            }
        }
        res_pos = suggest_alts(
            target="TargetHero",
            known_alts=[],
            unconfirmed=unconfirmed_pos,
            posts_by_id=posts,
            pairings_by_thread={},
        )
        self.assertIn("candidatealt", res_pos["weak"])
        self.assertEqual(res_pos["weak"]["candidatealt"]["candidate"], "CandidateAlt")

        # Negative / test: Replay with empty players list
        unconfirmed_neg = [
            {
                "replay_id": "gen9ou-1011",
                "post_id": "p11",
                "players": [],
                "winner": "CandidateAlt",
            }
        ]
        res_neg = suggest_alts(
            target="TargetHero",
            known_alts=[],
            unconfirmed=unconfirmed_neg,
            posts_by_id=posts,
            pairings_by_thread={},
        )
        self.assertEqual(len(res_neg["strong"]), 0)
        self.assertEqual(len(res_neg["weak"]), 0)

    def test_disagreement_dropped(self):
        """Rule 6: If signals (a) and (b) disagree, drop candidate."""
        # Positive control: (a) and (b) agree on CandidateOne -> strong
        unconfirmed = [
            {
                "replay_id": "gen9ou-1012",
                "thread_id": "t12",
                "post_id": "p12",
                "players": ["CandidateOne", "OpponentX"],
                "winner": "CandidateOne",
            }
        ]
        pairings = {
            "t12": [
                (["TargetHero"], ["OpponentX"], "TargetHero vs OpponentX"),
            ]
        }
        posts = {
            "p12": {
                "author": "TargetHero",
                "content": "won in 3",
                "replay_links": ["https://replay.pokemonshowdown.com/gen9ou-1012"],
            }
        }
        res_pos = suggest_alts(
            target="TargetHero",
            known_alts=[],
            unconfirmed=unconfirmed,
            posts_by_id=posts,
            pairings_by_thread=pairings,
        )
        self.assertIn("candidateone", res_pos["strong"])
        self.assertEqual(res_pos["strong"]["candidateone"]["candidate"], "CandidateOne")

        # Negative / test: Author claims "lost", which would make loser OpponentX candidate (a),
        # but pairing isolates CandidateOne as candidate (b). Disagreement -> drop!
        # Or here: author claims win where replay winner is CandidateTwo, but pairing says CandidateOne
        unconfirmed_disagree = [
            {
                "replay_id": "gen9ou-1012",
                "thread_id": "t12",
                "post_id": "p12",
                "players": ["CandidateOne", "OpponentX"],
                "winner": "CandidateTwo",  # Signal (a) suggests CandidateTwo, Signal (b) isolates CandidateOne
            }
        ]
        res_neg = suggest_alts(
            target="TargetHero",
            known_alts=[],
            unconfirmed=unconfirmed_disagree,
            posts_by_id=posts,
            pairings_by_thread=pairings,
        )
        self.assertEqual(len(res_neg["strong"]), 0)
        self.assertEqual(len(res_neg["weak"]), 0)

    def test_strong(self):
        """Rule 6: Both signals present and agree = strong."""
        unconfirmed = [
            {
                "replay_id": "gen9ou-1013",
                "thread_id": "t13",
                "post_id": "p13",
                "players": ["SolidAlt", "OpponentBob"],
                "winner": "SolidAlt",
            }
        ]
        pairings = {
            "t13": [
                (["TargetHero"], ["OpponentBob"], "TargetHero vs OpponentBob"),
            ]
        }
        posts = {
            "p13": {
                "author": "TargetHero",
                "content": "won in 3 ggs",
                "replay_links": ["https://replay.pokemonshowdown.com/gen9ou-1013"],
            }
        }
        res = suggest_alts(
            target="TargetHero",
            known_alts=[],
            unconfirmed=unconfirmed,
            posts_by_id=posts,
            pairings_by_thread=pairings,
        )
        self.assertIn("solidalt", res["strong"])
        self.assertNotIn("solidalt", res["weak"])
        self.assertEqual(res["strong"]["solidalt"]["candidate"], "SolidAlt")
        self.assertEqual(res["strong"]["solidalt"]["confidence"], "strong")
        self.assertEqual(res["strong"]["solidalt"]["replay_ids"], ["gen9ou-1013"])

    def test_weak(self):
        """Rule 6: Only one signal present = weak."""
        # Case 1: Only signal (a) present (no pairings in thread)
        unconfirmed_a = [
            {
                "replay_id": "gen9ou-1014a",
                "post_id": "p14a",
                "players": ["WeakAltA", "OpponentY"],
                "winner": "WeakAltA",
            }
        ]
        posts_a = {
            "p14a": {
                "author": "TargetHero",
                "content": "won in 2",
                "replay_links": ["https://replay.pokemonshowdown.com/gen9ou-1014a"],
            }
        }
        res_a = suggest_alts(
            target="TargetHero",
            known_alts=[],
            unconfirmed=unconfirmed_a,
            posts_by_id=posts_a,
            pairings_by_thread={},
        )
        self.assertIn("weakalta", res_a["weak"])
        self.assertNotIn("weakalta", res_a["strong"])
        self.assertEqual(res_a["weak"]["weakalta"]["candidate"], "WeakAltA")

        # Case 2: Only signal (b) present (no post / author claim)
        unconfirmed_b = [
            {
                "replay_id": "gen9ou-1014b",
                "thread_id": "t14b",
                "players": ["WeakAltB", "OpponentZ"],
                "winner": "WeakAltB",
            }
        ]
        pairings_b = {
            "t14b": [
                (["TargetHero"], ["OpponentZ"], "TargetHero vs OpponentZ"),
            ]
        }
        res_b = suggest_alts(
            target="TargetHero",
            known_alts=[],
            unconfirmed=unconfirmed_b,
            posts_by_id={},
            pairings_by_thread=pairings_b,
        )
        self.assertIn("weakaltb", res_b["weak"])
        self.assertNotIn("weakaltb", res_b["strong"])
        self.assertEqual(res_b["weak"]["weakaltb"]["candidate"], "WeakAltB")

    def test_counts_unchanged(self):
        """Pipeline verification: suggested_alts does NOT mutate scouted_alts, counts, or stats."""
        from pipeline import run_pipeline
        from unittest.mock import MagicMock

        post_record = {
            "post_id": "p100",
            "thread_id": "t100",
            "author": "PlayerA",
            "date": "2026-02-01",
            "content": "won in 3",
            "text_raw": "won in 3",
            "replay_links": ["https://replay.pokemonshowdown.com/smogtours-gen9ou-999"],
        }

        mock_db = MagicMock()
        mock_db.get_all_alts.return_value = {}
        mock_db.get_player_alts.return_value = []
        mock_db.get_all_posts.return_value = [post_record]
        mock_db.find_posts_for_player.return_value = [post_record]
        mock_db.get_posts_with_replay_links.return_value = [post_record]
        mock_db.get_posts_for_thread.return_value = []
        mock_db.get_thread.return_value = {
            "thread_id": "t100",
            "title": "SPL Round 1",
            "last_post_date": 1770000000,
        }

        replay_meta = {
            "id": "smogtours-gen9ou-999",
            "formatid": "gen9ou",
            "uploadtime": 1770000000,
            "players": ["CandidateAlt", "OpponentX"],
            "winner": "CandidateAlt",
            "p1_team": ["Great Tusk"],
            "p2_team": ["Gholdengo"],
        }
        mock_db.get_replay.return_value = replay_meta

        results = run_pipeline(
            player="PlayerA",
            format_tier="gen9ou",
            since="0",
            dry_run=True,
            db=mock_db,
        )

        # Verify suggested_alts exists as key in results
        self.assertIn("suggested_alts", results)
        suggested = results["suggested_alts"]
        self.assertIn("strong", suggested)
        self.assertIn("weak", suggested)
        # Replay players were ["CandidateAlt", "OpponentX"], neither matches "PlayerA"
        # So it is unconfirmed, and CandidateAlt is suggested
        self.assertIn("candidatealt", suggested["weak"])
        self.assertEqual(suggested["weak"]["candidatealt"]["candidate"], "CandidateAlt")

        # Crucial check: scouted_alts MUST NOT contain CandidateAlt
        scouted_names = [a.get("name") if isinstance(a, dict) else a for a in results["scouted_alts"]]
        self.assertNotIn("CandidateAlt", scouted_names)

        # Stats check: counts strictly track confirmed games
        stats = results["stats"]
        self.assertEqual(stats["total_games"], 0)
        self.assertEqual(stats["confirmed_count"], 0)
        self.assertEqual(stats["unconfirmed_count"], 1)
        self.assertEqual(len(results["confirmed"]), 0)
        self.assertEqual(len(results["unconfirmed"]), 1)

    def test_scout_printout(self):
        """Verify print_suggested_alts output format."""
        suggested = {
            "strong": {
                "strongalt": {
                    "candidate": "StrongAlt",
                    "category": "strong",
                    "replay_ids": ["smogtours-gen9ou-100"],
                    "thread_id": "456",
                    "post_url": "https://www.smogon.com/forums/posts/101/",
                }
            },
            "weak": {
                "weakalt": {
                    "candidate": "WeakAlt",
                    "category": "weak",
                    "replay_ids": ["smogtours-gen9ou-200"],
                    "thread_id": "789",
                    "post_url": "https://www.smogon.com/forums/posts/202/",
                }
            },
        }
        captured = io.StringIO()
        old_stdout = sys.stdout
        try:
            sys.stdout = captured
            print_suggested_alts(suggested)
        finally:
            sys.stdout = old_stdout

        out = captured.getvalue()
        self.assertIn("Suggested alts (not applied):", out)
        self.assertIn("[STRONG]", out)
        self.assertIn("Candidate: StrongAlt (strong)", out)
        self.assertIn("smogtours-gen9ou-100", out)
        self.assertIn("Thread:    456", out)
        self.assertIn("[WEAK]", out)
        self.assertIn("Candidate: WeakAlt (weak)", out)
        self.assertIn("smogtours-gen9ou-200", out)

        # When empty, prints nothing
        captured_empty = io.StringIO()
        try:
            sys.stdout = captured_empty
            print_suggested_alts({"strong": {}, "weak": {}})
        finally:
            sys.stdout = old_stdout
        self.assertEqual(captured_empty.getvalue(), "")

    def test_clan_tag_dedup_and_substring(self):
        """Positive control: 'Nor' and '[DPL] Nor' in two rows end up as ONE entry;
        'Nor' and 'Subahuga vupafi' stay TWO separate entries.
        """
        # Case 1: "Nor" and "[DPL] Nor" -> collapses into 1 entry keyed by "nor", first-seen candidate name preserved
        unconfirmed_dedup = [
            {
                "replay_id": "gen9ou-nor-1",
                "post_id": "p_nor1",
                "players": ["Nor", "Opponent1"],
                "winner": "Nor",
            },
            {
                "replay_id": "gen9ou-nor-2",
                "post_id": "p_nor2",
                "players": ["[DPL] Nor", "Opponent2"],
                "winner": "[DPL] Nor",
            },
        ]
        posts_dedup = {
            "p_nor1": {
                "author": "TargetHero",
                "content": "won in 2",
                "replay_links": ["https://replay.pokemonshowdown.com/gen9ou-nor-1"],
            },
            "p_nor2": {
                "author": "TargetHero",
                "content": "won in 3",
                "replay_links": ["https://replay.pokemonshowdown.com/gen9ou-nor-2"],
            },
        }
        res_dedup = suggest_alts(
            target="TargetHero",
            known_alts=[],
            unconfirmed=unconfirmed_dedup,
            posts_by_id=posts_dedup,
            pairings_by_thread={},
        )
        self.assertEqual(len(res_dedup["weak"]), 1)
        self.assertIn("nor", res_dedup["weak"])
        self.assertEqual(res_dedup["weak"]["nor"]["candidate"], "Nor")
        self.assertEqual(res_dedup["weak"]["nor"]["replay_ids"], ["gen9ou-nor-1", "gen9ou-nor-2"])

        # Case 2: "Nor" and "Subahuga vupafi" -> two separate entries ("nor" and "subahugavupafi")
        unconfirmed_distinct = [
            {
                "replay_id": "gen9ou-nor-1",
                "post_id": "p_nor1",
                "players": ["Nor", "Opponent1"],
                "winner": "Nor",
            },
            {
                "replay_id": "gen9ou-mormor-2",
                "post_id": "p_mormor2",
                "players": ["Subahuga vupafi", "Opponent3"],
                "winner": "Subahuga vupafi",
            },
        ]
        posts_distinct = {
            "p_nor1": {
                "author": "TargetHero",
                "content": "won in 2",
                "replay_links": ["https://replay.pokemonshowdown.com/gen9ou-nor-1"],
            },
            "p_mormor2": {
                "author": "TargetHero",
                "content": "won in 3",
                "replay_links": ["https://replay.pokemonshowdown.com/gen9ou-mormor-2"],
            },
        }
        res_distinct = suggest_alts(
            target="TargetHero",
            known_alts=[],
            unconfirmed=unconfirmed_distinct,
            posts_by_id=posts_distinct,
            pairings_by_thread={},
        )
        self.assertEqual(len(res_distinct["weak"]), 2)
        self.assertIn("nor", res_distinct["weak"])
        self.assertIn("subahugavupafi", res_distinct["weak"])
        self.assertEqual(res_distinct["weak"]["nor"]["candidate"], "Nor")
        self.assertEqual(res_distinct["weak"]["subahugavupafi"]["candidate"], "Subahuga vupafi")

    def test_loss_claim_contradiction_no_signal_b(self):
        """Loss-claim contradiction without signal (b):
        - Target claims 'lost', replay winner is target's known alt -> 0 suggestions.
        - Replay winner is the other player -> 1 weak suggestion for the match loser.
        """
        # Sub-case A: target claims "lost", replay winner is target's known alt -> 0 suggestions
        unconfirmed_a = [
            {
                "replay_id": "gen9ou-loss-contra",
                "post_id": "p_loss_a",
                "players": ["KnownHeroAlt", "OpponentGuy"],
                "winner": "KnownHeroAlt",
            }
        ]
        posts_a = {
            "p_loss_a": {
                "author": "TargetHero",
                "content": "lost in 3",
                "replay_links": ["https://replay.pokemonshowdown.com/gen9ou-loss-contra"],
            }
        }
        res_a = suggest_alts(
            target="TargetHero",
            known_alts=["KnownHeroAlt"],
            unconfirmed=unconfirmed_a,
            posts_by_id=posts_a,
            pairings_by_thread={},
        )
        self.assertEqual(len(res_a["strong"]), 0)
        self.assertEqual(len(res_a["weak"]), 0)

        # Sub-case B: winner is the other player ("OpponentGuy") -> 1 weak suggestion for match loser ("UnknownMatchLoser")
        unconfirmed_b = [
            {
                "replay_id": "gen9ou-loss-valid",
                "post_id": "p_loss_b",
                "players": ["UnknownMatchLoser", "OpponentGuy"],
                "winner": "OpponentGuy",
            }
        ]
        posts_b = {
            "p_loss_b": {
                "author": "TargetHero",
                "content": "lost in 3",
                "replay_links": ["https://replay.pokemonshowdown.com/gen9ou-loss-valid"],
            }
        }
        res_b = suggest_alts(
            target="TargetHero",
            known_alts=["KnownHeroAlt"],
            unconfirmed=unconfirmed_b,
            posts_by_id=posts_b,
            pairings_by_thread={},
        )
        self.assertEqual(len(res_b["strong"]), 0)
        self.assertEqual(len(res_b["weak"]), 1)
        self.assertIn("unknownmatchloser", res_b["weak"])
        self.assertEqual(res_b["weak"]["unknownmatchloser"]["candidate"], "UnknownMatchLoser")
        self.assertEqual(res_b["weak"]["unknownmatchloser"]["category"], "weak")


# Tests must never open the real scout.db (see test_support.py).
from test_support import isolate_default_db  # noqa: E402

setUpModule, tearDownModule = isolate_default_db()


if __name__ == "__main__":
    unittest.main()
