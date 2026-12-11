"""Unit tests for Name Resolution and Matching Rules (matcher.py / parser.py).

Covers all 5 core edge cases required for correctness:
1. A player using an alt name (preconfigured in DB, declared in post, or inferred from pairing).
2. A forum name that differs from the Showdown name.
3. Two games between the same players in one thread (best-of-N / multi-game sets).
4. A replay linked in the forum but missing from search.json.
5. A replay whose players match neither side (classified as unconfirmed with explicit reason).
Plus additional edge cases: dual-source merging (search + forum), corrupted logs, P2 win/loss orientation,
and bracketed clan tag normalization.
"""

import test_support  # noqa: F401  (installs the stdin guard: a test must never block on input())
import os
import shutil
import tempfile
import unittest
from matcher import (
    to_id,
    extract_replay_id,
    extract_forum_snippet,
    strip_clan_tag,
    strip_tier_prefix,
    extract_declared_alts,
    extract_matchup_players,
    extract_pairings_from_text,
    MatchClassifier,
    resolve_player_matches,
)
from db import ScoutingDB

TEST_DB_PATH = "test_matcher_scout.db"


def _make_parsed_replay(
    replay_id: str,
    p1: str,
    p2: str,
    winner: str,
    turn_count: int = 15,
    formatid: str = "gen9ou",
    uploadtime: int = 1775000000,
):
    """Creates a mock parsed replay dictionary as returned by parse_replay_log."""
    return {
        "id": replay_id,
        "players": [p1, p2],
        "winner": winner,
        "turn_count": turn_count,
        "uploadtime": uploadtime,
        "formatid": formatid,
        "p1_team": [{"species": "Great Tusk", "moves": ["Earthquake"]}],
        "p2_team": [{"species": "Gholdengo", "moves": ["Shadow Ball"]}],
    }


def _make_replay_log(p1: str, p2: str, winner: str):
    """Creates raw battle log text for parse_replay_log."""
    return (
        f"|player|p1|{p1}|\n"
        f"|player|p2|{p2}|\n"
        f"|poke|p1|Great Tusk|\n"
        f"|poke|p2|Gholdengo|\n"
        f"|start\n"
        f"|win|{winner}\n"
    )


class TestUsernameNormalization(unittest.TestCase):
    def test_to_id(self):
        self.assertEqual(to_id("SibZihafuJameza"), "sibzihafujameza")
        self.assertEqual(to_id("Sib Zihafu Jameza"), "sibzihafujameza")
        self.assertEqual(to_id("Sor_Rel!"), "sorrel")
        self.assertEqual(to_id(""), "")
        self.assertEqual(to_id(None), "")

    def test_strip_clan_tag(self):
        self.assertEqual(strip_clan_tag("[AF] Alice"), "Alice")
        self.assertEqual(strip_clan_tag("(Team) Bob"), "Bob")
        self.assertEqual(strip_clan_tag("NoTag"), "NoTag")
        # Trailing clan/team tag stripping (2-6 chars inside brackets)
        self.assertEqual(strip_clan_tag("sapling [JMA]"), "sapling")
        self.assertEqual(strip_clan_tag("Player (Clan)"), "Player")
        self.assertEqual(strip_clan_tag("Bob (longerthan6)"), "Bob (longerthan6)")
        self.assertEqual(strip_clan_tag("Charlie [X]"), "Charlie [X]")

    def test_extract_replay_id(self):
        self.assertEqual(
            extract_replay_id("https://replay.pokemonshowdown.com/smogtours-gen9ou-770723"),
            "smogtours-gen9ou-770723",
        )
        self.assertEqual(
            extract_replay_id("http://smogtours.psim.us/smogtours-gen9ou-774360"),
            "smogtours-gen9ou-774360",
        )
        self.assertEqual(
            extract_replay_id("https://replay.pokemonshowdown.com/gen8ou-12345.json"),
            "gen8ou-12345",
        )
        self.assertEqual(extract_replay_id("gen9ou-9999"), "gen9ou-9999")


class TestEdgeCase1PlayerUsingAltName(unittest.TestCase):
    """Edge Case 1: A player using an alt name."""

    def setUp(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)
        self.db = ScoutingDB(TEST_DB_PATH)

    def tearDown(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)

    def test_alt_name_preconfigured_in_db(self):
        """Alt name preconfigured in SQLite player_alts table."""
        self.db.save_player_alt("Alice", "SeqAlt")

        classifier = MatchClassifier(target_player="Alice", db=self.db)
        self.assertTrue(classifier.is_target_player("SeqAlt"))

        replay = _make_parsed_replay("r1", p1="SeqAlt", p2="Bob", winner="SeqAlt")
        is_conf, match = classifier.classify_replay(replay)

        self.assertTrue(is_conf)
        self.assertEqual(match.player, "SeqAlt")
        self.assertEqual(match.opponent, "Bob")
        self.assertEqual(match.result, "WIN")
        self.assertIn("seqalt", classifier.get_scouted_alts())

    def test_alt_name_discovered_from_post_text(self):
        """Alt name discovered from forum post declaration: 'playing as WonderWoman'."""
        classifier = MatchClassifier(target_player="Alice", db=self.db)

        post = {
            "post_id": "post-101",
            "thread_id": "t-1",
            "thread_title": "OST Round 1",
            "author": "Alice",
            "content": "Won 2-0 vs Charlie, playing as WonderWoman! gg",
            "replay_links": ["https://replay.pokemonshowdown.com/gen9ou-101"],
            "round_label": "Round 1",
        }
        replays = {
            "gen9ou-101": _make_parsed_replay("gen9ou-101", p1="WonderWoman", p2="Charlie", winner="WonderWoman")
        }

        classifier.process_forum_posts([post], log_provider=replays)

        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 1)
        self.assertEqual(confirmed[0]["replay_id"], "gen9ou-101")
        self.assertEqual(confirmed[0]["player"], "WonderWoman")
        self.assertEqual(confirmed[0]["opponent"], "Charlie")
        self.assertEqual(confirmed[0]["result"], "WIN")

        # Verify WonderWoman is added to scouted alts and saved to DB
        self.assertIn("wonderwoman", classifier.get_scouted_alts())
        db_alts = self.db.get_player_alts("Alice")
        self.assertIn("wonderwoman", db_alts)

    def test_alt_name_discovered_from_pairing(self):
        """Alt name declared in pairing: 'Alice (WonderWoman) vs Bob (BobTheBuilder)'."""
        classifier = MatchClassifier(target_player="Alice", db=self.db)

        post = {
            "post_id": "post-102",
            "thread_id": "t-2",
            "author": "TournamentDirector",
            "content": "Matchups:\nAlice (WonderWoman) vs Bob (BobTheBuilder)\nReplay: https://replay.pokemonshowdown.com/gen9ou-102",
            "replay_links": ["https://replay.pokemonshowdown.com/gen9ou-102"],
            "round_label": "Round 2",
        }
        replays = {
            "gen9ou-102": _make_parsed_replay("gen9ou-102", p1="WonderWoman", p2="BobTheBuilder", winner="WonderWoman")
        }

        classifier.process_forum_posts([post], log_provider=replays)

        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 1)
        self.assertEqual(confirmed[0]["player"], "WonderWoman")
        self.assertEqual(confirmed[0]["opponent"], "BobTheBuilder")

    def test_alt_name_inferred_from_opponent_match(self):
        """Alt name inferred when thread pairing is 'Alice vs Bob' and replay is 'UnknownAlt vs Bob'."""
        classifier = MatchClassifier(target_player="Alice", db=self.db)

        post = {
            "post_id": "post-103",
            "thread_id": "t-3",
            "author": "Alice",
            "thread_title": "Official Smogon Tournament - Alice vs Bob",
            "content": "ggs vs Bob",
            "replay_links": ["https://replay.pokemonshowdown.com/gen9ou-103"],
            "round_label": "Semifinals",
        }
        replays = {
            "gen9ou-103": _make_parsed_replay("gen9ou-103", p1="SecretAlt42", p2="Bob", winner="SecretAlt42")
        }

        classifier.process_forum_posts([post], log_provider=replays)

        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 1)
        self.assertEqual(confirmed[0]["player"], "SecretAlt42")
        self.assertEqual(confirmed[0]["opponent"], "Bob")
        self.assertIn("secretalt42", classifier.get_scouted_alts())

    def test_third_party_post_declared_opponent_does_not_add_alt(self):
        """Negative: post_author is a third party ('Manager'), declared_opponents contains 'Opponent1', replay is 'SomeAlt vs Opponent1': assert SomeAlt is NOT added as an alt."""
        classifier = MatchClassifier(target_player="Alice", db=self.db)
        replay = _make_parsed_replay("r-neg", p1="SomeAlt", p2="Opponent1", winner="SomeAlt")
        forum_context = {
            "post_author": "Manager",
            "declared_opponents": ["Opponent1"],
        }
        is_conf, match = classifier.classify_replay(replay, forum_context=forum_context)
        self.assertFalse(is_conf)
        self.assertNotIn("somealt", classifier.get_scouted_alts())

    def test_target_post_declared_opponent_adds_alt(self):
        """Positive: post_author is the target, same replay: assert SomeAlt IS added as an alt."""
        classifier = MatchClassifier(target_player="Alice", db=self.db)
        replay = _make_parsed_replay("r-pos", p1="SomeAlt", p2="Opponent1", winner="SomeAlt")
        forum_context = {
            "post_author": "Alice",
            "declared_opponents": ["Opponent1"],
        }
        is_conf, match = classifier.classify_replay(replay, forum_context=forum_context)
        self.assertTrue(is_conf)
        self.assertIn("somealt", classifier.get_scouted_alts())
        self.assertEqual(match.player, "SomeAlt")
        self.assertEqual(match.opponent, "Opponent1")


class TestEdgeCase2ForumNameDiffersFromShowdownName(unittest.TestCase):
    """Edge Case 2: A forum name that differs from the Showdown name."""

    def setUp(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)
        self.db = ScoutingDB(TEST_DB_PATH)

    def tearDown(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)

    def test_forum_name_in_pairing_differs_from_showdown_replay(self):
        """Target player is forum user 'SibZihafuJameza', Showdown name is 'padona_nit'."""
        # Target player is the forum user SibZihafuJameza
        classifier = MatchClassifier(target_player="SibZihafuJameza", db=self.db)

        # Finals post authored by SibZihafuJameza in pairing vs Mallory
        post = {
            "post_id": "post-201",
            "thread_id": "t-finals",
            "thread_title": "OST XXII - Finals: SibZihafuJameza vs Mallory",
            "author": "SibZihafuJameza",
            "content": "Won in finals vs Mallory gg!\nhttps://replay.pokemonshowdown.com/smogtours-gen9ou-770723",
            "replay_links": ["https://replay.pokemonshowdown.com/smogtours-gen9ou-770723"],
            "round_label": "Finals",
        }
        replays = {
            "smogtours-gen9ou-770723": _make_parsed_replay(
                "smogtours-gen9ou-770723", p1="padona_nit", p2="Mallory", winner="padona_nit"
            )
        }

        classifier.process_forum_posts([post], log_provider=replays)

        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 1)
        self.assertEqual(confirmed[0]["replay_id"], "smogtours-gen9ou-770723")
        self.assertEqual(confirmed[0]["player"], "padona_nit")
        self.assertEqual(confirmed[0]["opponent"], "Mallory")
        self.assertEqual(confirmed[0]["result"], "WIN")
        self.assertEqual(confirmed[0]["round_label"], "Finals")

        # padona_nit is mapped as a scouted alt of SibZihafuJameza
        self.assertIn("padonanit", classifier.get_scouted_alts())

    def test_explicit_link_forum_identity(self):
        """Link forum username 'SorRel' explicitly with Showdown username 'Spy1198'."""
        classifier = MatchClassifier(target_player="SorRel", db=self.db)
        classifier.link_forum_identity("SorRel", "Spy1198")

        self.assertTrue(classifier.is_target_player("Spy1198"))
        self.assertTrue(classifier.is_target_player("SorRel"))

        replay = _make_parsed_replay("r202", p1="Spy1198", p2="Challenger", winner="Spy1198")
        is_conf, match = classifier.classify_replay(replay)

        self.assertTrue(is_conf)
        self.assertEqual(match.player, "Spy1198")
        self.assertEqual(match.opponent, "Challenger")
        self.assertEqual(match.result, "WIN")

    def test_forum_name_punctuation_and_casing_resolved(self):
        """Forum name 'Sor_Rel' vs Showdown name 'SorRel' automatically matches via canonical ID."""
        classifier = MatchClassifier(target_player="Sor_Rel", db=self.db)
        self.assertTrue(classifier.is_target_player("SorRel"))
        self.assertTrue(classifier.is_target_player("sorrel"))
        self.assertTrue(classifier.is_target_player("SOR Rel"))


class TestEdgeCase3TwoGamesBetweenSamePlayersInOneThread(unittest.TestCase):
    """Edge Case 3: Two games between the same players in one thread."""

    def test_two_games_in_same_thread_different_replays(self):
        """Best of 3 finals set between Alice and Bob in the same thread."""
        classifier = MatchClassifier(target_player="Alice")

        post = {
            "post_id": "post-301",
            "thread_id": "t-finals",
            "thread_title": "Official Smogon Tournament - Finals",
            "author": "TournamentDirector",
            "content": "Replays:\nGame 1: https://replay.pokemonshowdown.com/gen9ou-301\nGame 2: https://replay.pokemonshowdown.com/gen9ou-302",
            "replay_links": [
                "https://replay.pokemonshowdown.com/gen9ou-301",
                "https://replay.pokemonshowdown.com/gen9ou-302",
            ],
            "round_label": "Finals",
        }

        replays = {
            # Game 1: Alice beats Bob
            "gen9ou-301": _make_parsed_replay("gen9ou-301", p1="Alice", p2="Bob", winner="Alice", turn_count=20),
            # Game 2: Bob beats Alice
            "gen9ou-302": _make_parsed_replay("gen9ou-302", p1="Alice", p2="Bob", winner="Bob", turn_count=35),
        }

        classifier.process_forum_posts([post], log_provider=replays)

        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 2)

        match_map = {m["replay_id"]: m for m in confirmed}
        self.assertIn("gen9ou-301", match_map)
        self.assertIn("gen9ou-302", match_map)

        # Game 1 verification
        g1 = match_map["gen9ou-301"]
        self.assertEqual(g1["player"], "Alice")
        self.assertEqual(g1["opponent"], "Bob")
        self.assertEqual(g1["result"], "WIN")
        self.assertEqual(g1["turn_count"], 20)
        self.assertEqual(g1["round_label"], "Finals")

        # Game 2 verification
        g2 = match_map["gen9ou-302"]
        self.assertEqual(g2["player"], "Alice")
        self.assertEqual(g2["opponent"], "Bob")
        self.assertEqual(g2["result"], "LOSS")
        self.assertEqual(g2["turn_count"], 35)
        self.assertEqual(g2["round_label"], "Finals")

    def test_three_game_set_with_tiebreaker_round_labels(self):
        """Three games between same players where post 1 is Finals and post 2 is Tiebreaker."""
        classifier = MatchClassifier(target_player="Alice")

        post1 = {
            "post_id": "post-303",
            "thread_id": "t-finals",
            "thread_title": "OST Finals",
            "author": "Alice",
            "content": "Game 1: https://replay.pokemonshowdown.com/gen9ou-303\nGame 2: https://replay.pokemonshowdown.com/gen9ou-304",
            "replay_links": [
                "https://replay.pokemonshowdown.com/gen9ou-303",
                "https://replay.pokemonshowdown.com/gen9ou-304",
            ],
            "round_label": "Finals",
        }
        post2 = {
            "post_id": "post-304",
            "thread_id": "t-finals",
            "thread_title": "OST Finals",
            "author": "Alice",
            "content": "Tiebreaker game: https://replay.pokemonshowdown.com/gen9ou-305",
            "replay_links": ["https://replay.pokemonshowdown.com/gen9ou-305"],
            "round_label": "Tiebreaker",
        }

        replays = {
            "gen9ou-303": _make_parsed_replay("gen9ou-303", p1="Alice", p2="Bob", winner="Alice"),
            "gen9ou-304": _make_parsed_replay("gen9ou-304", p1="Alice", p2="Bob", winner="Bob"),
            "gen9ou-305": _make_parsed_replay("gen9ou-305", p1="Alice", p2="Bob", winner="Alice"),
        }

        classifier.process_forum_posts([post1, post2], log_provider=replays)

        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 3)

        match_map = {m["replay_id"]: m for m in confirmed}
        self.assertEqual(match_map["gen9ou-303"]["round_label"], "Finals")
        self.assertEqual(match_map["gen9ou-304"]["round_label"], "Finals")
        self.assertEqual(match_map["gen9ou-305"]["round_label"], "Tiebreaker")


class TestEdgeCase4ReplayInForumMissingFromSearch(unittest.TestCase):
    """Edge Case 4: A replay linked in the forum but missing from search.json."""

    def test_smogtours_replay_in_forum_not_in_search(self):
        """Search API returns search-only replays, forum crawl discovers smogtours replay."""
        classifier = MatchClassifier(target_player="Alice")

        # 1. Showdown search only returns search_1 and search_2
        search_replays = [
            {"id": "gen9ou-search-1", "players": ["Alice", "LadderPlayer1"], "uploadtime": 1000},
            {"id": "gen9ou-search-2", "players": ["Alice", "LadderPlayer2"], "uploadtime": 2000},
        ]
        search_logs = {
            "gen9ou-search-1": _make_parsed_replay("gen9ou-search-1", "Alice", "LadderPlayer1", "Alice"),
            "gen9ou-search-2": _make_parsed_replay("gen9ou-search-2", "Alice", "LadderPlayer2", "LadderPlayer2"),
        }
        classifier.process_search_replays(search_replays, log_provider=search_logs)

        # 2. Forum post contains a tournament Smogtours replay absent from search.json
        forum_posts = [
            {
                "post_id": "post-401",
                "thread_id": "t-ost",
                "thread_title": "Official Smogon Tournament XXII - Quarterfinals",
                "author": "Alice",
                "content": "Won QF: https://replay.pokemonshowdown.com/smogtours-gen9ou-770723",
                "replay_links": ["https://replay.pokemonshowdown.com/smogtours-gen9ou-770723"],
                "round_label": "Quarterfinals",
            }
        ]
        forum_logs = {
            "smogtours-gen9ou-770723": _make_parsed_replay(
                "smogtours-gen9ou-770723", p1="Alice", p2="TournamentOpponent", winner="Alice"
            )
        }
        classifier.process_forum_posts(forum_posts, log_provider=forum_logs)

        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 3)

        match_map = {m["replay_id"]: m for m in confirmed}
        self.assertIn("gen9ou-search-1", match_map)
        self.assertIn("gen9ou-search-2", match_map)
        self.assertIn("smogtours-gen9ou-770723", match_map)

        # The forum-only replay is confirmed with source='forum' and tournament context
        smog_match = match_map["smogtours-gen9ou-770723"]
        self.assertEqual(smog_match["source"], "forum")
        self.assertEqual(smog_match["player"], "Alice")
        self.assertEqual(smog_match["opponent"], "TournamentOpponent")
        self.assertEqual(smog_match["result"], "WIN")
        self.assertEqual(smog_match["round_label"], "Quarterfinals")
        self.assertEqual(smog_match["thread_title"], "Official Smogon Tournament XXII - Quarterfinals")

    def test_full_resolution_with_combined_sources(self):
        """Top-level resolve_player_matches seamlessly combines search and forum-only replays."""
        search_replays = [{"id": "gen9ou-s1-1", "players": ["Alice", "Bob"]}]
        forum_posts = [
            {
                "post_id": "p1",
                "thread_id": "t1",
                "replay_links": ["https://replay.pokemonshowdown.com/smogtours-forum-only-999"],
                "round_label": "Finals",
            }
        ]
        logs = {
            "gen9ou-s1-1": _make_parsed_replay("gen9ou-s1-1", "Alice", "Bob", "Alice"),
            "smogtours-forum-only-999": _make_parsed_replay("smogtours-forum-only-999", "Alice", "Charlie", "Alice"),
        }

        result = resolve_player_matches(
            target_player="Alice",
            search_replays=search_replays,
            forum_posts=forum_posts,
            log_provider=logs,
        )

        self.assertEqual(result["stats"]["confirmed_count"], 2)
        confirmed_ids = [m["replay_id"] for m in result["confirmed"]]
        self.assertIn("gen9ou-s1-1", confirmed_ids)
        self.assertIn("smogtours-forum-only-999", confirmed_ids)


class TestEdgeCase5ReplayMatchingNeitherSide(unittest.TestCase):
    """Edge Case 5: A replay whose players match neither side."""

    def test_replay_neither_player_matches_unconfirmed(self):
        """Spectator or banter replay linked in thread where neither player matches target player."""
        classifier = MatchClassifier(target_player="Alice", known_alts=["SeqAlt"])

        # Replay between Charlie and Dave
        post = {
            "post_id": "post-501",
            "thread_id": "t-ost",
            "thread_title": "Official Smogon Tournament XXII",
            "author": "SpectatorUser",
            "content": "Look at this insane game between Charlie and Dave: https://replay.pokemonshowdown.com/gen9ou-501",
            "replay_links": ["https://replay.pokemonshowdown.com/gen9ou-501"],
            "round_label": "Round 1",
        }
        replays = {
            "gen9ou-501": _make_parsed_replay("gen9ou-501", p1="Charlie", p2="Dave", winner="Charlie")
        }

        classifier.process_forum_posts([post], log_provider=replays)

        # Confirmed matches must be EMPTY
        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 0)

        # Unconfirmed matches must contain gen9ou-501 with explicit reason
        unconfirmed = classifier.get_unconfirmed_matches()
        self.assertEqual(len(unconfirmed), 1)

        unconf = unconfirmed[0]
        self.assertEqual(unconf["replay_id"], "gen9ou-501")
        self.assertEqual(unconf["players"], ["Charlie", "Dave"])
        self.assertEqual(unconf["why_not_counted"], "Neither player matches target player or known alts")
        self.assertEqual(unconf["round_label"], "Round 1")
        self.assertEqual(unconf["post_id"], "post-501")

    def test_spectator_replay_does_not_pollute_target_stats(self):
        """Unconfirmed replay does not count toward wins, losses, or confirmed total."""
        search_replays = [{"id": "gen9ou-valid-1", "players": ["Alice", "Bob"]}]
        forum_posts = [
            {
                "post_id": "p502",
                "thread_id": "t502",
                "replay_links": ["https://replay.pokemonshowdown.com/gen9ou-unrelated-1"],
                "round_label": "Round 3",
            }
        ]
        logs = {
            "gen9ou-valid-1": _make_parsed_replay("gen9ou-valid-1", "Alice", "Bob", "Alice"),
            "gen9ou-unrelated-1": _make_parsed_replay("gen9ou-unrelated-1", "Charlie", "Dave", "Charlie"),
        }

        result = resolve_player_matches(
            target_player="Alice",
            search_replays=search_replays,
            forum_posts=forum_posts,
            log_provider=logs,
        )

        stats = result["stats"]
        self.assertEqual(stats["total_replays"], 2)
        self.assertEqual(stats["confirmed_count"], 1)
        self.assertEqual(stats["unconfirmed_count"], 1)
        self.assertEqual(stats["wins"], 1)
        self.assertEqual(stats["losses"], 0)

    def test_unconfirmed_record_date_and_forum_text(self):
        """Unconfirmed record populates date from uploadtime and extracts forum_text snippet."""
        import json
        classifier = MatchClassifier(target_player="Alice")

        lead = "x" * 150
        tail = "y" * 150
        rid = "gen9ou-unconf-meta-1"
        post_content = f"{lead} https://replay.pokemonshowdown.com/{rid} {tail}"

        post = {
            "post_id": "post-meta-1",
            "thread_id": "t-meta-1",
            "replay_links": [f"https://replay.pokemonshowdown.com/{rid}"],
            "content": post_content,
        }
        # uploadtime 1767225600 is 2026-01-01 00:00:00 UTC
        replays = {
            rid: _make_parsed_replay(rid, p1="Charlie", p2="Dave", winner="Charlie", uploadtime=1767225600)
        }

        classifier.process_forum_posts([post], log_provider=replays)

        unconfirmed = classifier.get_unconfirmed_matches()
        self.assertEqual(len(unconfirmed), 1)

        unconf = unconfirmed[0]
        self.assertEqual(unconf["replay_id"], rid)
        self.assertEqual(unconf["date"], "2026-01-01")
        self.assertIsNotNone(unconf["forum_text"])
        self.assertLessEqual(len(unconf["forum_text"]), 200)
        self.assertIn(rid, unconf["forum_text"])

        # Verify exported JSON serialization contains date and forum_text
        exported_json = json.dumps(unconf)
        loaded = json.loads(exported_json)
        self.assertEqual(loaded["date"], "2026-01-01")
        self.assertEqual(loaded["forum_text"], unconf["forum_text"])

        # Case with no post text (forum_text is None)
        classifier_no_text = MatchClassifier(target_player="Alice")
        rid2 = "gen9ou-unconf-meta-2"
        post_no_text = {
            "post_id": "post-meta-2",
            "thread_id": "t-meta-2",
            "replay_links": [f"https://replay.pokemonshowdown.com/{rid2}"],
            "content": "",
        }
        replays2 = {
            rid2: _make_parsed_replay(rid2, p1="Charlie", p2="Dave", winner="Charlie", uploadtime=1767225600)
        }

        classifier_no_text.process_forum_posts([post_no_text], log_provider=replays2)
        unconfirmed2 = classifier_no_text.get_unconfirmed_matches()
        self.assertEqual(len(unconfirmed2), 1)
        self.assertEqual(unconfirmed2[0]["date"], "2026-01-01")
        self.assertIsNone(unconfirmed2[0]["forum_text"])

    def test_extract_forum_snippet_behavior(self):
        """Snippet helper correctly centers around replay ID and handles edge cases."""
        self.assertIsNone(extract_forum_snippet(None, "rid"))
        self.assertIsNone(extract_forum_snippet("", "rid"))
        self.assertIsNone(extract_forum_snippet("short text", "rid"))

        long_text = "a" * 300
        # If ID is not found, returns None
        self.assertIsNone(extract_forum_snippet(long_text, "notfound"))

        # Centered around replay ID
        centered_text = "l" * 150 + "gen9ou-12345" + "r" * 150
        snippet = extract_forum_snippet(centered_text, "gen9ou-12345")
        self.assertEqual(len(snippet), 200)
        self.assertIn("gen9ou-12345", snippet)
        # Left padding and right padding should be roughly balanced
        idx = snippet.find("gen9ou-12345")
        self.assertEqual(idx, 94)  # 94 left, 12 id, 94 right (total 200)

    def test_extract_forum_snippet_player_matchup_line(self):
        """When replay ID and numeric ID are absent, snippet centers on player matchup line."""
        post_text = (
            "Round 1 Pairings:\n"
            + "x" * 120
            + "\nPlayerA vs PlayerB\n"
            + "y" * 120
        )
        snippet = extract_forum_snippet(
            post_text,
            replay_id="smogtours-gen8ou-966598",
            players=["PlayerA", "PlayerB"],
        )
        self.assertIsNotNone(snippet)
        self.assertLessEqual(len(snippet), 200)
        self.assertIn("PlayerA vs PlayerB", snippet)

    def test_extract_forum_snippet_nothing_found_returns_none(self):
        """When neither replay ID, numeric ID, nor both players appear in post text, return None."""
        post_text = "Some unrelated discussion about the tournament meta."
        snippet = extract_forum_snippet(
            post_text,
            replay_id="smogtours-gen8ou-966598",
            players=["PlayerA", "PlayerB"],
        )
        self.assertIsNone(snippet)

    def test_extract_forum_snippet_numeric_id_only(self):
        """When full replay ID is absent but numeric part is present, snippet centers on numeric ID."""
        post_text = "l" * 120 + "Replay 966598 g1" + "r" * 120
        snippet = extract_forum_snippet(
            post_text,
            replay_id="smogtours-gen8ou-966598",
            players=["PlayerA", "PlayerB"],
        )
        self.assertIsNotNone(snippet)
        self.assertLessEqual(len(snippet), 200)
        self.assertIn("966598", snippet)


class TestAdditionalEdgeCases(unittest.TestCase):
    """Additional edge cases ensuring full system correctness."""

    def test_dual_source_merging_search_and_forum(self):
        """Replay present in BOTH search.json and forum crawl merges into one record."""
        classifier = MatchClassifier(target_player="Alice")

        search_replays = [{"id": "gen9ou-both-1", "players": ["Alice", "Bob"], "uploadtime": 1000}]
        forum_posts = [
            {
                "post_id": "post-601",
                "thread_id": "t-601",
                "thread_title": "OST Finals",
                "replay_links": ["https://replay.pokemonshowdown.com/gen9ou-both-1"],
                "round_label": "Finals",
            }
        ]
        logs = {
            "gen9ou-both-1": _make_parsed_replay("gen9ou-both-1", "Alice", "Bob", "Alice", uploadtime=1000)
        }

        classifier.process_search_replays(search_replays, log_provider=logs)
        classifier.process_forum_posts(forum_posts, log_provider=logs)

        confirmed = classifier.get_confirmed_matches()
        # Must be deduplicated into exactly 1 record
        self.assertEqual(len(confirmed), 1)

        record = confirmed[0]
        self.assertEqual(record["replay_id"], "gen9ou-both-1")
        self.assertEqual(record["source"], "both")
        self.assertEqual(record["round_label"], "Finals")
        self.assertEqual(record["thread_title"], "OST Finals")

    def test_missing_or_corrupted_log_routed_to_unconfirmed(self):
        """Replay with 404 or corrupted log is routed to unconfirmed."""
        classifier = MatchClassifier(target_player="Alice")

        post = {
            "post_id": "post-602",
            "thread_id": "t-602",
            "replay_links": ["https://replay.pokemonshowdown.com/gen9ou-broken-1"],
            "round_label": "Round 1",
        }
        # Log provider returns None (e.g. 404)
        logs = {"gen9ou-broken-1": None}

        classifier.process_forum_posts([post], log_provider=logs)

        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 0)

        unconfirmed = classifier.get_unconfirmed_matches()
        self.assertEqual(len(unconfirmed), 1)
        self.assertEqual(unconfirmed[0]["why_not_counted"], "Replay log missing or empty")

    def test_target_player_as_p2_win_loss_and_teams(self):
        """Target player is P2: opponent is P1, teams and win/loss correctly inverted."""
        classifier = MatchClassifier(target_player="Alice")

        # P1 is Bob, P2 is Alice; Alice wins
        replay_win = _make_parsed_replay("r-p2-win", p1="Bob", p2="Alice", winner="Alice")
        is_conf, match_win = classifier.classify_replay(replay_win)
        self.assertTrue(is_conf)
        self.assertEqual(match_win.player, "Alice")
        self.assertEqual(match_win.opponent, "Bob")
        self.assertEqual(match_win.result, "WIN")
        # Target team is p2's team (Gholdengo), opponent team is p1's team (Great Tusk)
        self.assertEqual(match_win.target_team[0]["species"], "Gholdengo")
        self.assertEqual(match_win.opponent_team[0]["species"], "Great Tusk")

        # P1 is Bob, P2 is Alice; Bob wins
        replay_loss = _make_parsed_replay("r-p2-loss", p1="Bob", p2="Alice", winner="Bob")
        is_conf2, match_loss = classifier.classify_replay(replay_loss)
        self.assertTrue(is_conf2)
        self.assertEqual(match_loss.player, "Alice")
        self.assertEqual(match_loss.opponent, "Bob")
        self.assertEqual(match_loss.result, "LOSS")

    def test_bracketed_clan_tags_normalized(self):
        """Target player 'Alice' matches '[Clan] Alice' and '(TAG) Alice'."""
        classifier = MatchClassifier(target_player="Alice")
        self.assertTrue(classifier.is_target_player("[AF] Alice"))
        self.assertTrue(classifier.is_target_player("(Team) Alice"))

        replay = _make_parsed_replay("r-clan", p1="[AF] Alice", p2="Opponent", winner="[AF] Alice")
        is_conf, match = classifier.classify_replay(replay)
        self.assertTrue(is_conf)
        self.assertEqual(match.player, "[AF] Alice")
        self.assertEqual(match.opponent, "Opponent")
        self.assertEqual(match.result, "WIN")

    def test_raw_log_parsing_integration(self):
        """Replay data containing raw battle log string invokes parse_replay_log seamlessly."""
        classifier = MatchClassifier(target_player="Alice")
        raw_log = _make_replay_log(p1="Alice", p2="Bob", winner="Alice")
        replay_dict = {
            "id": "gen9ou-raw-log",
            "log": raw_log,
            "uploadtime": 1775123456,
            "formatid": "gen9ou",
        }

        is_conf, match = classifier.classify_replay(replay_dict)
        self.assertTrue(is_conf)
        self.assertEqual(match.player, "Alice")
        self.assertEqual(match.opponent, "Bob")
        self.assertEqual(match.result, "WIN")
        self.assertEqual(match.target_team[0]["species"], "Great Tusk")
        self.assertEqual(match.opponent_team[0]["species"], "Gholdengo")


class TestReplayLinkValidation(unittest.TestCase):
    """Tests for replay link and ID validation."""

    def setUp(self):
        self.test_db_path = "test_val_scout.db"
        if os.path.exists(self.test_db_path):
            os.remove(self.test_db_path)
        self.db = ScoutingDB(self.test_db_path)

    def tearDown(self):
        if os.path.exists(self.test_db_path):
            os.remove(self.test_db_path)

    def test_homepage_ignored(self):
        """Homepages or domain roots without real replay IDs are ignored."""
        from crawler import extract_replay_links
        html = (
            'Check out <a href="https://smogtours.psim.us/">Smogtours</a> and '
            '<a href="https://play.pokemonshowdown.com/">Showdown</a> or visit '
            'https://replay.pokemonshowdown.com/ directly.'
        )
        links = extract_replay_links(html)
        self.assertEqual(links, [])

        self.assertEqual(extract_replay_id("https://smogtours.psim.us/"), "")
        self.assertEqual(extract_replay_id("https://play.pokemonshowdown.com/"), "")
        self.assertEqual(extract_replay_id("https://replay.pokemonshowdown.com/"), "")

    def test_hash_suffixed_replay_id_accepted(self):
        """Replay IDs with hash suffixes or smogtours prefix are accepted."""
        from crawler import extract_replay_links
        hash_url = "https://replay.pokemonshowdown.com/gen8ou-2701876480-v6a8qyhrnj3ortbiklrm79fla3wh3t4pw"
        smog_url = "https://replay.pokemonshowdown.com/smogtours-gen8ou-983368"
        html = f'<a href="{hash_url}">Game 1</a> and {smog_url}'
        links = extract_replay_links(html)
        self.assertEqual(links, [hash_url, smog_url])

        self.assertEqual(
            extract_replay_id(hash_url),
            "gen8ou-2701876480-v6a8qyhrnj3ortbiklrm79fla3wh3t4pw",
        )
        self.assertEqual(
            extract_replay_id(smog_url),
            "smogtours-gen8ou-983368",
        )

    def test_old_bad_db_row_filtered(self):
        """Old DB rows with bad homepage links are filtered out when reading/processing posts."""
        self.db.save_post(
            post_id="post-bad-1",
            thread_id="t-bad",
            author="Alice",
            date="2026-04-01T00:00:00Z",
            content="Check our site https://smogtours.psim.us/",
            replay_links=["https://smogtours.psim.us/", "https://play.pokemonshowdown.com/"],
            round_label="Round 1",
        )

        posts = self.db.find_posts_for_player(["Alice"])
        self.assertEqual(len(posts), 1)

        classifier = MatchClassifier(target_player="Alice", db=self.db)
        classifier.process_forum_posts(posts)

        self.assertEqual(len(classifier.get_confirmed_matches()), 0)
        self.assertEqual(len(classifier.get_unconfirmed_matches()), 0)


class TestPairingBasedLabelling(unittest.TestCase):
    """Tests for tournament pairing-based linking (matcher.py / pipeline.py).

    Verifies the 5 required conditions:
    1. Pairing match labels confirmed game.
    2. Outside date range not labelled.
    3. Two threads for the same pairing not labelled.
    4. Non-smogtours game not labelled.
    5. Host post by the target must not label anything.
    Plus round label validation and replay link preservation.
    """

    def test_pairing_match(self):
        """Confirmed smogtours game matching pairing within thread date range is labelled."""
        classifier = MatchClassifier(target_player="Alice")

        search_replays = [
            {"id": "smogtours-gen9ou-101", "players": ["Alice", "Bob"], "uploadtime": 1775000500}
        ]
        logs = {
            "smogtours-gen9ou-101": _make_parsed_replay(
                "smogtours-gen9ou-101", "Alice", "Bob", "Alice", uploadtime=1775000500
            )
        }
        classifier.process_search_replays(search_replays, log_provider=logs)

        # Pairing post in tournament thread
        post = {
            "post_id": "post-101",
            "thread_id": "thread-ost",
            "thread_title": "OST XXII - Round 1",
            "author": "TournamentDirector",
            "content": "Round 1 Pairings:\nAlice vs Bob\nCharlie vs Dave",
            "date": 1775000000,
            "round_label": "Round 1",
            "post_url": "https://www.smogon.com/forums/posts/101/",
        }

        classifier.label_pairing_matches([post])

        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 1)

        m = confirmed[0]
        self.assertEqual(m["replay_id"], "smogtours-gen9ou-101")
        self.assertEqual(m["player"], "Alice")
        self.assertEqual(m["opponent"], "Bob")
        self.assertEqual(m["result"], "WIN")
        self.assertEqual(m["round_label"], "Round 1")
        self.assertEqual(m["thread_title"], "OST XXII - Round 1")
        self.assertEqual(m["thread_id"], "thread-ost")
        self.assertEqual(m["post_id"], "post-101")
        self.assertEqual(m["post_url"], "https://www.smogon.com/forums/posts/101/")
        self.assertEqual(m["link_type"], "pairing")
        self.assertIsNone(m["why_not_labelled"])
        self.assertIn("linked via tournament pairing", m["why_it_counts"])

    def test_outside_date_range_not_labelled(self):
        """Smogtours replay uploaded outside thread date range (+3 days) is not labelled."""
        classifier = MatchClassifier(target_player="Alice")

        # Thread dates: first post = 1775000000, last post = 1775000000
        # Valid window is [1775000000, 1775000000 + 259200]
        # Replay 1: uploadtime before thread first post (1774900000)
        # Replay 2: uploadtime > 3 days after thread last post (1775300000)
        search_replays = [
            {"id": "smogtours-gen9ou-201", "players": ["Alice", "Bob"], "uploadtime": 1774900000},
            {"id": "smogtours-gen9ou-202", "players": ["Alice", "Bob"], "uploadtime": 1775300000},
        ]
        logs = {
            "smogtours-gen9ou-201": _make_parsed_replay(
                "smogtours-gen9ou-201", "Alice", "Bob", "Alice", uploadtime=1774900000
            ),
            "smogtours-gen9ou-202": _make_parsed_replay(
                "smogtours-gen9ou-202", "Alice", "Bob", "Bob", uploadtime=1775300000
            ),
        }
        classifier.process_search_replays(search_replays, log_provider=logs)

        post = {
            "post_id": "post-201",
            "thread_id": "thread-ost-r1",
            "thread_title": "OST XXII - Round 1",
            "author": "HostUser",
            "content": "Alice vs Bob",
            "date": 1775000000,
            "round_label": "Round 1",
            "post_url": "https://www.smogon.com/forums/posts/201/",
        }

        classifier.label_pairing_matches([post])

        confirmed = classifier.get_confirmed_matches()
        # Games remain confirmed: pairing linking NEVER changes which games count
        self.assertEqual(len(confirmed), 2)

        for m in confirmed:
            self.assertNotEqual(m["link_type"], "pairing")
            self.assertIsNone(m["round_label"])
            self.assertEqual(m["why_not_labelled"], "no thread covers this replay date")

    def test_two_threads_for_the_same_pairing_not_labelled(self):
        """If the same pairing matches more than one thread, do not label it."""
        classifier = MatchClassifier(target_player="Alice")

        search_replays = [
            {"id": "smogtours-gen9ou-301", "players": ["Alice", "Bob"], "uploadtime": 1775000100}
        ]
        logs = {
            "smogtours-gen9ou-301": _make_parsed_replay(
                "smogtours-gen9ou-301", "Alice", "Bob", "Alice", uploadtime=1775000100
            )
        }
        classifier.process_search_replays(search_replays, log_provider=logs)

        post_thread1 = {
            "post_id": "post-t1",
            "thread_id": "thread-1",
            "thread_title": "OST XXII - Round 1",
            "author": "Host1",
            "content": "Alice vs Bob",
            "date": 1775000000,
            "round_label": "Round 1",
            "post_url": "https://www.smogon.com/forums/posts/t1/",
        }
        post_thread2 = {
            "post_id": "post-t2",
            "thread_id": "thread-2",
            "thread_title": "Smogon Premier League - Week 1",
            "author": "Host2",
            "content": "Alice vs Bob",
            "date": 1775000000,
            "round_label": "Week 1",
            "post_url": "https://www.smogon.com/forums/posts/t2/",
        }

        classifier.label_pairing_matches([post_thread1, post_thread2])

        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 1)

        m = confirmed[0]
        self.assertNotEqual(m["link_type"], "pairing")
        self.assertIsNone(m["round_label"])
        self.assertEqual(m["why_not_labelled"], "pairing matches more than one thread")

    def test_non_smogtours_game_not_labelled(self):
        """Non-smogtours replay (e.g. standard ladder) is not labelled by pairing."""
        classifier = MatchClassifier(target_player="Alice")

        search_replays = [
            {"id": "gen9ou-ladder-999", "players": ["Alice", "Bob"], "uploadtime": 1775000100}
        ]
        logs = {
            "gen9ou-ladder-999": _make_parsed_replay(
                "gen9ou-ladder-999", "Alice", "Bob", "Alice", uploadtime=1775000100
            )
        }
        classifier.process_search_replays(search_replays, log_provider=logs)

        post = {
            "post_id": "post-ladder",
            "thread_id": "thread-ost",
            "thread_title": "OST XXII - Round 1",
            "author": "HostUser",
            "content": "Alice vs Bob",
            "date": 1775000000,
            "round_label": "Round 1",
            "post_url": "https://www.smogon.com/forums/posts/ladder/",
        }

        classifier.label_pairing_matches([post])

        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 1)

        m = confirmed[0]
        self.assertNotEqual(m["link_type"], "pairing")
        self.assertIsNone(m["round_label"])
        self.assertEqual(m["why_not_labelled"], "ladder game (not a tournament replay)")

    def test_host_post_by_target_must_not_label_anything(self):
        """Post authored by the target or naming target as host must not label matches."""
        classifier = MatchClassifier(target_player="Alice")

        # Alice has a confirmed smogtours replay against Dave
        search_replays = [
            {"id": "smogtours-gen9ou-501", "players": ["Alice", "Dave"], "uploadtime": 1775000100}
        ]
        logs = {
            "smogtours-gen9ou-501": _make_parsed_replay(
                "smogtours-gen9ou-501", "Alice", "Dave", "Alice", uploadtime=1775000100
            )
        }
        classifier.process_search_replays(search_replays, log_provider=logs)

        # Alice hosts a tournament and posts pairings for other players
        host_post = {
            "post_id": "post-host-alice",
            "thread_id": "thread-hosted",
            "thread_title": "Alice's Tourney - Round 1",
            "author": "Alice",
            "content": "Host: Alice\nRound 1 Pairings:\nBob vs Charlie\nDave vs Frank",
            "date": 1775000000,
            "round_label": "Round 1",
            "post_url": "https://www.smogon.com/forums/posts/host-alice/",
        }

        classifier.label_pairing_matches([host_post])

        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 1)

        m = confirmed[0]
        # Must NOT be labelled as Alice vs Dave was not in the pairing
        self.assertNotEqual(m["link_type"], "pairing")
        self.assertIsNone(m["round_label"])

    def test_thread_without_round_label_not_labelled(self):
        """Thread without round label must not label confirmed games."""
        classifier = MatchClassifier(target_player="Alice")

        search_replays = [
            {"id": "smogtours-gen9ou-601", "players": ["Alice", "Bob"], "uploadtime": 1775000100}
        ]
        logs = {
            "smogtours-gen9ou-601": _make_parsed_replay(
                "smogtours-gen9ou-601", "Alice", "Bob", "Alice", uploadtime=1775000100
            )
        }
        classifier.process_search_replays(search_replays, log_provider=logs)

        post = {
            "post_id": "post-noround",
            "thread_id": "thread-general",
            "thread_title": "General Discussion Thread",
            "author": "User",
            "content": "Alice vs Bob",
            "date": 1775000000,
            "round_label": None,
            "post_url": "https://www.smogon.com/forums/posts/noround/",
        }

        classifier.label_pairing_matches([post])

        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 1)

        m = confirmed[0]
        self.assertNotEqual(m["link_type"], "pairing")
        self.assertIsNone(m["round_label"])
        self.assertEqual(m["why_not_labelled"], "thread has no round label")

    def test_replay_link_match_preserves_replay_link_type(self):
        """Existing replay-link matches stay link_type='replay' and are not overwritten."""
        classifier = MatchClassifier(target_player="Alice")

        # Forum post with direct replay link
        direct_link_post = {
            "post_id": "post-direct",
            "thread_id": "thread-ost",
            "thread_title": "OST XXII - Finals",
            "author": "Alice",
            "content": "Won finals gg: https://replay.pokemonshowdown.com/smogtours-gen9ou-direct-1",
            "replay_links": ["https://replay.pokemonshowdown.com/smogtours-gen9ou-direct-1"],
            "round_label": "Finals",
            "date": 1775000000,
            "post_url": "https://www.smogon.com/forums/posts/direct/",
        }
        logs = {
            "smogtours-gen9ou-direct-1": _make_parsed_replay(
                "smogtours-gen9ou-direct-1", "Alice", "Bob", "Alice", uploadtime=1775000100
            )
        }
        classifier.process_forum_posts([direct_link_post], log_provider=logs)

        # Another post with pairings in the same or another thread
        pairing_post = {
            "post_id": "post-pair",
            "thread_id": "thread-ost",
            "thread_title": "OST XXII - Finals",
            "author": "Host",
            "content": "Finals Pairing:\nAlice vs Bob",
            "round_label": "Finals",
            "date": 1775000000,
            "post_url": "https://www.smogon.com/forums/posts/pair/",
        }
        classifier.label_pairing_matches([pairing_post])

        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 1)

        m = confirmed[0]
        self.assertEqual(m["link_type"], "replay")
        self.assertEqual(m["post_url"], "https://www.smogon.com/forums/posts/direct/")

    def test_real_matchup_lines_pairing_extraction(self):
        """Extract pairings from real tournament matchup lines with whitespace, symbols, and byes."""
        text = (
            "Vozojavap  vs  sapling\n"
            "Savimun  vs  Nerwick\n"
            "IZolaMekucuk  vs  MO Lamuj\n"
            "Wun ne Vahibovav?  vs  kilivoz\n"
            "Sikodulu Rih  vs  Bye 1\n"
        )
        pairings = extract_pairings_from_text(text)
        # "Sikodulu Rih vs Bye 1" must be ignored due to Bye N opponent
        self.assertEqual(len(pairings), 4)

        # 1. Vozojavap  vs  sapling
        p1, p2, raw = pairings[0]
        self.assertEqual(to_id(p1[0]), "vozojavap")
        self.assertEqual(to_id(p2[0]), "sapling")
        self.assertIn("Vozojavap  vs  sapling", raw)

        # 2. Savimun  vs  Nerwick
        p1, p2, raw = pairings[1]
        self.assertEqual(to_id(p1[0]), "savimun")
        self.assertEqual(to_id(p2[0]), "nerwick")

        # 3. IZolaMekucuk  vs  MO Lamuj (name with space)
        p1, p2, raw = pairings[2]
        self.assertEqual(to_id(p1[0]), "izolamekucuk")
        self.assertEqual(to_id(p2[0]), "molamuj")
        self.assertIn("MO Lamuj", p2)

        # 4. Wun ne Vahibovav?  vs  kilivoz (name with space and question mark)
        p1, p2, raw = pairings[3]
        self.assertEqual(to_id(p1[0]), "wunnevahibovav")
        self.assertEqual(to_id(p2[0]), "kilivoz")
        self.assertIn("Wun ne Vahibovav?", p1)

    def test_real_matchup_lines_labelling(self):
        """Label confirmed games matching real lines with spaces, symbols, and bye opponents."""
        # Target: MO Lamuj (space in name)
        classifier_mt = MatchClassifier(target_player="MO Lamuj")
        search_mt = [{"id": "smogtours-gen8ou-901", "players": ["MO Lamuj", "IZolaMekucuk"], "uploadtime": 1775000500}]
        logs_mt = {"smogtours-gen8ou-901": _make_parsed_replay("smogtours-gen8ou-901", "MO Lamuj", "IZolaMekucuk", "MO Lamuj", uploadtime=1775000500)}
        classifier_mt.process_search_replays(search_mt, log_provider=logs_mt)
        post_mt = {
            "post_id": "post-mt",
            "thread_id": "thread-mt",
            "thread_title": "Tournament - Round 1",
            "author": "TD",
            "text_raw": "IZolaMekucuk  vs  MO Lamuj",
            "date": 1775000000,
            "round_label": "Round 1",
            "post_url": "https://www.smogon.com/forums/posts/mt/",
        }
        classifier_mt.label_pairing_matches([post_mt])
        confirmed_mt = classifier_mt.get_confirmed_matches()
        self.assertEqual(confirmed_mt[0]["link_type"], "pairing")
        self.assertEqual(confirmed_mt[0]["round_label"], "Round 1")

        # Target: Wun ne Vahibovav? (question mark in name)
        classifier_nw = MatchClassifier(target_player="Wun ne Vahibovav?")
        search_nw = [{"id": "smogtours-gen8ou-902", "players": ["Wun ne Vahibovav?", "kilivoz"], "uploadtime": 1775000500}]
        logs_nw = {"smogtours-gen8ou-902": _make_parsed_replay("smogtours-gen8ou-902", "Wun ne Vahibovav?", "kilivoz", "kilivoz", uploadtime=1775000500)}
        classifier_nw.process_search_replays(search_nw, log_provider=logs_nw)
        post_nw = {
            "post_id": "post-nw",
            "thread_id": "thread-nw",
            "thread_title": "Tournament - Round 2",
            "author": "TD",
            "text_raw": "Wun ne Vahibovav?  vs  kilivoz",
            "date": 1775000000,
            "round_label": "Round 2",
            "post_url": "https://www.smogon.com/forums/posts/nw/",
        }
        classifier_nw.label_pairing_matches([post_nw])
        confirmed_nw = classifier_nw.get_confirmed_matches()
        self.assertEqual(confirmed_nw[0]["link_type"], "pairing")
        self.assertEqual(confirmed_nw[0]["round_label"], "Round 2")

        # Target: Sikodulu Rih vs Bye 1 (opponent is Bye 1, must NOT label)
        classifier_bye = MatchClassifier(target_player="Sikodulu Rih")
        search_bye = [{"id": "smogtours-gen8ou-903", "players": ["Sikodulu Rih", "Bye 1"], "uploadtime": 1775000500}]
        logs_bye = {"smogtours-gen8ou-903": _make_parsed_replay("smogtours-gen8ou-903", "Sikodulu Rih", "Bye 1", "Sikodulu Rih", uploadtime=1775000500)}
        classifier_bye.process_search_replays(search_bye, log_provider=logs_bye)
        post_bye = {
            "post_id": "post-bye",
            "thread_id": "thread-bye",
            "thread_title": "Tournament - Round 1",
            "author": "TD",
            "text_raw": "Sikodulu Rih  vs  Bye 1",
            "date": 1775000000,
            "round_label": "Round 1",
            "post_url": "https://www.smogon.com/forums/posts/bye/",
        }
        classifier_bye.label_pairing_matches([post_bye])
        confirmed_bye = classifier_bye.get_confirmed_matches()
        self.assertNotEqual(confirmed_bye[0]["link_type"], "pairing")

    def test_round_label_title_priority_over_body_playoffs(self):
        """Thread title 'Round 1' takes precedence over 'Playoffs' in body rules text."""
        classifier = MatchClassifier(target_player="sapling")
        search_replays = [
            {"id": "smogtours-gen8ou-983348", "players": ["Vozojavap", "sapling"], "uploadtime": 1792790000}
        ]
        logs = {
            "smogtours-gen8ou-983348": _make_parsed_replay(
                "smogtours-gen8ou-983348", "Vozojavap", "sapling", "sapling", uploadtime=1792790000
            )
        }
        classifier.process_search_replays(search_replays, log_provider=logs)

        # Post has round_label="Playoffs" (extracted from body prose "circuit playoffs"),
        # but thread title specifies "Round 1"
        post = {
            "post_id": "post-11168432",
            "thread_id": "3789926",
            "thread_title": "SS OU Last Chance #3: Round 1 [SUBS CLOSED]",
            "author": "TD",
            "text_raw": "Earn points to qualify for circuit playoffs.\n\nMatchups:\nVozojavap  vs  sapling\nSavimun  vs  Nerwick",
            "date": 1792700000,
            "round_label": "Playoffs",
            "post_url": "https://www.smogon.com/forums/posts/11168432/",
        }

        threads_map = {
            "3789926": {
               "thread_id": "3789926",
               "title": "SS OU Last Chance #3: Round 1 [SUBS CLOSED]",
               "url": "https://www.smogon.com/forums/threads/3789926/",
               "last_post_date": 1792800000,
            }
        }

        classifier.label_pairing_matches([post], threads_map=threads_map)

        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 1)
        m = confirmed[0]
        self.assertEqual(m["link_type"], "pairing")
        self.assertEqual(m["round_label"], "Round 1")
        self.assertNotEqual(m["round_label"], "Playoffs")
        self.assertEqual(m["thread_title"], "SS OU Last Chance #3: Round 1 [SUBS CLOSED]")
        self.assertEqual(m["post_url"], "https://www.smogon.com/forums/posts/11168432/")

    def test_pairing_labelling_with_narrow_no_break_space(self):
        """Pairing lines with narrow no-break space (\\u202f) around 'vs' are matched and labelled."""
        classifier = MatchClassifier(target_player="PlayerA")
        search_replays = [
            {"id": "smogtours-gen8ou-999001", "players": ["PlayerA", "PlayerB"], "uploadtime": 1780000500}
        ]
        logs = {
            "smogtours-gen8ou-999001": _make_parsed_replay(
                "smogtours-gen8ou-999001", "PlayerA", "PlayerB", "PlayerA", uploadtime=1780000500
            )
        }
        classifier.process_search_replays(search_replays, log_provider=logs)

        # Post text using   around vs
        post = {
            "post_id": "post-u202f",
            "thread_id": "thread-u202f",
            "thread_title": "Summer Seasonal - Round 1",
            "author": "TD",
            "text_raw": "Pairings:\nPlayerA vs PlayerB\nPlayerC vs PlayerD",
            "date": 1780000000,
            "round_label": "Round 1",
            "post_url": "https://www.smogon.com/forums/posts/u202f/",
        }

        classifier.label_pairing_matches([post])
        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 1)
        m = confirmed[0]
        self.assertEqual(m["link_type"], "pairing")
        self.assertEqual(m["round_label"], "Round 1")
        self.assertEqual(m["opponent"], "PlayerB")

    def test_pairing_labelling_bracketed_clan_tags(self):
        """Pairing lines with leading and trailing bracketed tags like '[GLU] I Kuhu Pacoro vs sapling [JMA]'."""
        classifier = MatchClassifier(target_player="sapling")
        search_replays = [
            {"id": "smogtours-gen8ou-967626", "players": ["sapling", "I Kuhu Pacoro"], "uploadtime": 1775000500}
        ]
        logs = {
            "smogtours-gen8ou-967626": _make_parsed_replay(
                "smogtours-gen8ou-967626", "sapling", "I Kuhu Pacoro", "sapling", uploadtime=1775000500
            )
        }
        classifier.process_search_replays(search_replays, log_provider=logs)

        post = {
            "post_id": "post-npl-w3",
            "thread_id": "thread-npl-w3",
            "thread_title": "NPL 2026 - Woche 3",
            "author": "TD",
            "text_raw": "[GLU] I Kuhu Pacoro vs sapling [JMA]",
            "date": 1775000000,
            "round_label": "Woche 3",
            "post_url": "https://www.smogon.com/forums/posts/npl-w3/",
        }

        classifier.label_pairing_matches([post])
        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 1)
        m = confirmed[0]
        self.assertEqual(m["link_type"], "pairing")
        self.assertEqual(m["round_label"], "Woche 3")
        self.assertEqual(m["opponent"], "I Kuhu Pacoro")

    def test_round_label_thread_title_priority_over_post_prose(self):
        """Thread title round label ('Round 2 (Losers Only)') takes precedence over post prose ('Round 1')."""
        classifier = MatchClassifier(target_player="PlayerA")
        search_replays = [
            {"id": "smogtours-gen8ou-999002", "players": ["PlayerA", "PlayerB"], "uploadtime": 1780000500}
        ]
        logs = {
            "smogtours-gen8ou-999002": _make_parsed_replay(
                "smogtours-gen8ou-999002", "PlayerA", "PlayerB", "PlayerA", uploadtime=1780000500
            )
        }
        classifier.process_search_replays(search_replays, log_provider=logs)

        # Thread title specifies Round 2 (Losers Only), but post prose mentions Round 1
        post = {
            "post_id": "post-losers",
            "thread_id": "thread-losers",
            "thread_title": "SS OU Summer Seasonal #4: Round 2 (Losers Only) (REPLAYS REQUIRED)",
            "author": "TD",
            "text_raw": "Welcome to the losers bracket! Round 1 was full of upsets.\n\nPairings:\nPlayerA vs PlayerB",
            "date": 1780000000,
            "round_label": "Round 1",  # previously extracted from prose
            "post_url": "https://www.smogon.com/forums/posts/losers/",
        }
        threads_map = {
            "thread-losers": {
                "thread_id": "thread-losers",
                "title": "SS OU Summer Seasonal #4: Round 2 (Losers Only) (REPLAYS REQUIRED)",
                "url": "https://www.smogon.com/forums/threads/thread-losers/",
                "last_post_date": 1780001000,
            }
        }

        classifier.label_pairing_matches([post], threads_map=threads_map)
        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 1)
        m = confirmed[0]
        self.assertEqual(m["link_type"], "pairing")
        self.assertEqual(m["round_label"], "Round 2 (Losers Only)")
        self.assertNotEqual(m["round_label"], "Round 1")

    def test_round_label_fallback_to_post_prose_when_title_has_none(self):
        """Falls back to post prose round label when thread title does not specify a round."""
        classifier = MatchClassifier(target_player="PlayerA")
        search_replays = [
            {"id": "smogtours-gen8ou-999003", "players": ["PlayerA", "PlayerB"], "uploadtime": 1780000500}
        ]
        logs = {
            "smogtours-gen8ou-999003": _make_parsed_replay(
                "smogtours-gen8ou-999003", "PlayerA", "PlayerB", "PlayerA", uploadtime=1780000500
            )
        }
        classifier.process_search_replays(search_replays, log_provider=logs)

        # Thread title has no round info, but post prose has Round 3
        post = {
            "post_id": "post-fallback",
            "thread_id": "thread-general",
            "thread_title": "SS OU Invitational Tournament Main Thread",
            "author": "TD",
            "text_raw": "Round 3 pairings are now live:\nPlayerA vs PlayerB",
            "date": 1780000000,
            "round_label": None,
            "post_url": "https://www.smogon.com/forums/posts/fallback/",
        }
        threads_map = {
            "thread-general": {
                "thread_id": "thread-general",
                "title": "SS OU Invitational Tournament Main Thread",
                "url": "https://www.smogon.com/forums/threads/thread-general/",
                "last_post_date": 1780001000,
            }
        }

        classifier.label_pairing_matches([post], threads_map=threads_map)
        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 1)
        m = confirmed[0]
        self.assertEqual(m["link_type"], "pairing")
        self.assertEqual(m["round_label"], "Round 3")

    def test_same_pairing_two_threads_different_date_windows(self):
        """The same pairing in two threads with different date windows labels each replay from its own thread."""
        classifier = MatchClassifier(target_player="Alice")

        # Two replays between Alice and Bob:
        # Replay 1 in June (uploadtime 1781910000)
        # Replay 2 in August (uploadtime 1788130000)
        search_replays = [
            {"id": "smogtours-gen8ou-701", "players": ["Alice", "Bob"], "uploadtime": 1781910000},
            {"id": "smogtours-gen8ou-702", "players": ["Alice", "Bob"], "uploadtime": 1788130000},
        ]
        logs = {
            "smogtours-gen8ou-701": _make_parsed_replay(
                "smogtours-gen8ou-701", "Alice", "Bob", "Alice", uploadtime=1781910000
            ),
            "smogtours-gen8ou-702": _make_parsed_replay(
                "smogtours-gen8ou-702", "Alice", "Bob", "Bob", uploadtime=1788130000
            ),
        }
        classifier.process_search_replays(search_replays, log_provider=logs)

        # Thread 1: Round 3 (first post 1781500000, last post 1782500000)
        post_r3 = {
            "post_id": "post-r3",
            "thread_id": "thread-r3",
            "thread_title": "SS OU Tournament - Round 3",
            "author": "Host1",
            "content": "Alice vs Bob",
            "date": 1781500000,
            "round_label": "Round 3",
            "post_url": "https://www.smogon.com/forums/posts/r3/",
        }
        # Thread 2: Finals (first post 1787600000, last post 1788200000)
        post_finals = {
            "post_id": "post-finals",
            "thread_id": "thread-finals",
            "thread_title": "SS OU Tournament - Finals",
            "author": "Host2",
            "content": "Alice vs Bob",
            "date": 1787600000,
            "round_label": "Finals",
            "post_url": "https://www.smogon.com/forums/posts/finals/",
        }

        threads_map = {
            "thread-r3": {
                "thread_id": "thread-r3",
                "title": "SS OU Tournament - Round 3",
                "first_post_date": 1781500000,
                "last_post_date": 1782500000,
            },
            "thread-finals": {
                "thread_id": "thread-finals",
                "title": "SS OU Tournament - Finals",
                "first_post_date": 1787600000,
                "last_post_date": 1788200000,
            },
        }

        classifier.label_pairing_matches([post_r3, post_finals], threads_map=threads_map)

        confirmed = {m["replay_id"]: m for m in classifier.get_confirmed_matches()}
        self.assertEqual(len(confirmed), 2)

        m_r3 = confirmed["smogtours-gen8ou-701"]
        self.assertEqual(m_r3["link_type"], "pairing")
        self.assertEqual(m_r3["round_label"], "Round 3")
        self.assertEqual(m_r3["thread_id"], "thread-r3")
        self.assertEqual(m_r3["post_url"], "https://www.smogon.com/forums/posts/r3/")
        self.assertIsNone(m_r3["why_not_labelled"])

        m_finals = confirmed["smogtours-gen8ou-702"]
        self.assertEqual(m_finals["link_type"], "pairing")
        self.assertEqual(m_finals["round_label"], "Finals")
        self.assertEqual(m_finals["thread_id"], "thread-finals")
        self.assertEqual(m_finals["post_url"], "https://www.smogon.com/forums/posts/finals/")
        self.assertIsNone(m_finals["why_not_labelled"])

    def test_same_pairing_two_overlapping_threads_stays_unlabelled(self):
        """The same pairing in two overlapping threads stays unlabelled due to ambiguity."""
        classifier = MatchClassifier(target_player="Alice")

        # Replay at timestamp 1775050000
        search_replays = [
            {"id": "smogtours-gen9ou-801", "players": ["Alice", "Bob"], "uploadtime": 1775050000}
        ]
        logs = {
            "smogtours-gen9ou-801": _make_parsed_replay(
                "smogtours-gen9ou-801", "Alice", "Bob", "Alice", uploadtime=1775050000
            )
        }
        classifier.process_search_replays(search_replays, log_provider=logs)

        # Thread 1: window [1775000000, 1775100000]
        post_a = {
            "post_id": "post-a",
            "thread_id": "thread-tourney-a",
            "thread_title": "Tourney A - Round 1",
            "author": "HostA",
            "content": "Alice vs Bob",
            "date": 1775000000,
            "round_label": "Round 1",
            "post_url": "https://www.smogon.com/forums/posts/a/",
        }
        # Thread 2: window [1775020000, 1775120000] (overlaps replay time 1775050000)
        post_b = {
            "post_id": "post-b",
            "thread_id": "thread-tourney-b",
            "thread_title": "Tourney B - Round 1",
            "author": "HostB",
            "content": "Alice vs Bob",
            "date": 1775020000,
            "round_label": "Round 1",
            "post_url": "https://www.smogon.com/forums/posts/b/",
        }

        threads_map = {
            "thread-tourney-a": {
                "thread_id": "thread-tourney-a",
                "title": "Tourney A - Round 1",
                "first_post_date": 1775000000,
                "last_post_date": 1775100000,
            },
            "thread-tourney-b": {
                "thread_id": "thread-tourney-b",
                "title": "Tourney B - Round 1",
                "first_post_date": 1775020000,
                "last_post_date": 1775120000,
            },
        }

        classifier.label_pairing_matches([post_a, post_b], threads_map=threads_map)

        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 1)

        m = confirmed[0]
        self.assertNotEqual(m["link_type"], "pairing")
        self.assertIsNone(m["round_label"])
        self.assertEqual(m["why_not_labelled"], "pairing matches more than one thread")

    def test_why_not_labelled_ladder_game(self):
        """Non-smogtours confirmed match gets 'ladder game (not a tournament replay)' reason."""
        classifier = MatchClassifier(target_player="Alice")
        search_replays = [{"id": "gen9ou-12345", "players": ["Alice", "Bob"], "uploadtime": 1775000100}]
        logs = {"gen9ou-12345": _make_parsed_replay("gen9ou-12345", "Alice", "Bob", "Alice", uploadtime=1775000100)}
        classifier.process_search_replays(search_replays, log_provider=logs)
        post = {"post_id": "p-1", "thread_id": "t-1", "date": 1775000000, "content": "Alice vs Bob"}
        classifier.label_pairing_matches([post])

        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 1)
        self.assertIsNone(confirmed[0]["round_label"])
        self.assertEqual(confirmed[0]["why_not_labelled"], "ladder game (not a tournament replay)")

    def test_why_not_labelled_no_thread_covers_replay_date(self):
        """Smogtours confirmed match outside all thread date ranges gets 'no thread covers this replay date' reason."""
        classifier = MatchClassifier(target_player="Alice")
        search_replays = [{"id": "smogtours-gen9ou-100", "players": ["Alice", "Bob"], "uploadtime": 1776000000}]
        logs = {"smogtours-gen9ou-100": _make_parsed_replay("smogtours-gen9ou-100", "Alice", "Bob", "Alice", uploadtime=1776000000)}
        classifier.process_search_replays(search_replays, log_provider=logs)

        post = {
            "post_id": "p-1",
            "thread_id": "t-1",
            "thread_title": "OST XXII - Round 1",
            "content": "Alice vs Bob",
            "date": 1775000000,
            "round_label": "Round 1",
        }
        classifier.label_pairing_matches([post])

        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 1)
        self.assertIsNone(confirmed[0]["round_label"])
        self.assertEqual(confirmed[0]["why_not_labelled"], "no thread covers this replay date")

    def test_why_not_labelled_no_pairing_post_found_for_players(self):
        """Smogtours replay covered by thread date but with no pairing post gets 'no pairing post found for these two players' reason."""
        classifier = MatchClassifier(target_player="Alice")
        search_replays = [{"id": "smogtours-gen9ou-200", "players": ["Alice", "Bob"], "uploadtime": 1775000100}]
        logs = {"smogtours-gen9ou-200": _make_parsed_replay("smogtours-gen9ou-200", "Alice", "Bob", "Alice", uploadtime=1775000100)}
        classifier.process_search_replays(search_replays, log_provider=logs)

        post = {
            "post_id": "p-2",
            "thread_id": "t-2",
            "thread_title": "OST XXII - Round 1",
            "content": "Charlie vs Dave\nFrank vs George",
            "date": 1775000000,
            "round_label": "Round 1",
        }
        classifier.label_pairing_matches([post])

        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 1)
        self.assertIsNone(confirmed[0]["round_label"])
        self.assertEqual(confirmed[0]["why_not_labelled"], "no pairing post found for these two players")

    def test_why_not_labelled_pairing_matches_more_than_one_thread(self):
        """Smogtours replay whose pairing matches multiple date-covering threads gets 'pairing matches more than one thread'."""
        classifier = MatchClassifier(target_player="Alice")
        search_replays = [{"id": "smogtours-gen9ou-300", "players": ["Alice", "Bob"], "uploadtime": 1775000100}]
        logs = {"smogtours-gen9ou-300": _make_parsed_replay("smogtours-gen9ou-300", "Alice", "Bob", "Alice", uploadtime=1775000100)}
        classifier.process_search_replays(search_replays, log_provider=logs)

        post1 = {
            "post_id": "p-3a",
            "thread_id": "t-3a",
            "thread_title": "Tourney A - Round 1",
            "content": "Alice vs Bob",
            "date": 1775000000,
            "round_label": "Round 1",
        }
        post2 = {
            "post_id": "p-3b",
            "thread_id": "t-3b",
            "thread_title": "Tourney B - Week 1",
            "content": "Alice vs Bob",
            "date": 1775000000,
            "round_label": "Week 1",
        }
        classifier.label_pairing_matches([post1, post2])

        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 1)
        self.assertIsNone(confirmed[0]["round_label"])
        self.assertEqual(confirmed[0]["why_not_labelled"], "pairing matches more than one thread")

    def test_why_not_labelled_thread_has_no_round_label(self):
        """Smogtours replay matching thread without round label gets 'thread has no round label' reason."""
        classifier = MatchClassifier(target_player="Alice")
        search_replays = [{"id": "smogtours-gen9ou-400", "players": ["Alice", "Bob"], "uploadtime": 1775000100}]
        logs = {"smogtours-gen9ou-400": _make_parsed_replay("smogtours-gen9ou-400", "Alice", "Bob", "Alice", uploadtime=1775000100)}
        classifier.process_search_replays(search_replays, log_provider=logs)

        post = {
            "post_id": "p-4",
            "thread_id": "t-4",
            "thread_title": "Discussion Thread",
            "content": "Alice vs Bob",
            "date": 1775000000,
            "round_label": None,
        }
        classifier.label_pairing_matches([post])

        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 1)
        self.assertIsNone(confirmed[0]["round_label"])
        self.assertEqual(confirmed[0]["why_not_labelled"], "thread has no round label")

    def test_resolve_player_matches_assigns_reasons_to_all_unlabelled_confirmed_games(self):
        """resolve_player_matches ensures confirmed games without round_label carry why_not_labelled."""
        search_replays = [
            {"id": "gen9ou-111", "players": ["Alice", "Bob"], "uploadtime": 1775000000},
            {"id": "smogtours-gen9ou-222", "players": ["Alice", "Charlie"], "uploadtime": 1776000000},
        ]
        logs = {
            "gen9ou-111": _make_parsed_replay("gen9ou-111", "Alice", "Bob", "Alice", uploadtime=1775000000),
            "smogtours-gen9ou-222": _make_parsed_replay("smogtours-gen9ou-222", "Alice", "Charlie", "Alice", uploadtime=1776000000),
        }
        forum_posts = [
            {"post_id": "p-forum", "thread_id": "t-1", "thread_title": "Tourney", "date": 1775000000, "content": "David vs Frank"}
        ]
        result = resolve_player_matches(target_player="Alice", search_replays=search_replays, forum_posts=forum_posts, log_provider=logs)
        confirmed = {m["replay_id"]: m for m in result["confirmed"]}
        self.assertEqual(len(confirmed), 2)
        self.assertEqual(confirmed["gen9ou-111"]["why_not_labelled"], "ladder game (not a tournament replay)")
        self.assertEqual(confirmed["smogtours-gen9ou-222"]["why_not_labelled"], "no thread covers this replay date")

    def test_round_label_fallback_from_fitting_round_bearing_thread(self):
        """When chosen pairing post's thread has no round label, take round from a fitting round-bearing thread while preserving post_url."""
        search_replays = [
            {"id": "smogtours-gen8ou-969521", "players": ["sapling", "hiharuduc"], "uploadtime": 1775000000}
        ]
        logs = {
            "smogtours-gen8ou-969521": _make_parsed_replay(
                "smogtours-gen8ou-969521", "sapling", "hiharuduc", "sapling", uploadtime=1775000000, formatid="gen8ou"
            )
        }
        replays_post = {
            "post_id": "11115000",
            "post_url": "https://www.smogon.com/forums/posts/11115000/",
            "thread_id": "t-replays",
            "thread_title": "NPL 2026 - Replays",
            "date": 1775000000,
            "content": "sapling vs hiharuduc\nhttps://replay.pokemonshowdown.com/smogtours-gen8ou-969521",
            "replay_links": ["https://replay.pokemonshowdown.com/smogtours-gen8ou-969521"],
        }
        woche_post = {
            "post_id": "11115058",
            "post_url": "https://www.smogon.com/forums/posts/11115058/",
            "thread_id": "t-woche2",
            "thread_title": "NPL 2026 - Woche 2",
            "date": 1775000000,
            "content": "sapling vs hiharuduc",
        }
        result = resolve_player_matches(
            target_player="sapling",
            search_replays=search_replays,
            forum_posts=[replays_post, woche_post],
            log_provider=logs,
        )
        confirmed = result["confirmed"]
        self.assertEqual(len(confirmed), 1)
        m = confirmed[0]
        self.assertEqual(m["round_label"], "Woche 2")
        self.assertEqual(m["post_url"], "https://www.smogon.com/forums/posts/11115000/")
        self.assertEqual(m["thread_title"], "NPL 2026 - Replays")
        self.assertIsNone(m["why_not_labelled"])

    def test_two_fitting_round_bearing_threads_stays_unlabelled(self):
        """When multiple round-bearing threads cover the replay date, leave unlabelled as ambiguous."""
        search_replays = [
            {"id": "smogtours-gen8ou-969522", "players": ["sapling", "hiharuduc"], "uploadtime": 1775000000}
        ]
        logs = {
            "smogtours-gen8ou-969522": _make_parsed_replay(
                "smogtours-gen8ou-969522", "sapling", "hiharuduc", "sapling", uploadtime=1775000000, formatid="gen8ou"
            )
        }
        replays_post = {
            "post_id": "11115001",
            "post_url": "https://www.smogon.com/forums/posts/11115001/",
            "thread_id": "t-replays",
            "thread_title": "NPL 2026 - Replays",
            "date": 1775000000,
            "content": "sapling vs hiharuduc\nhttps://replay.pokemonshowdown.com/smogtours-gen8ou-969522",
            "replay_links": ["https://replay.pokemonshowdown.com/smogtours-gen8ou-969522"],
        }
        woche1_post = {
            "post_id": "11115010",
            "post_url": "https://www.smogon.com/forums/posts/11115010/",
            "thread_id": "t-woche1",
            "thread_title": "NPL 2026 - Woche 1",
            "date": 1775000000,
            "content": "sapling vs hiharuduc",
        }
        woche2_post = {
            "post_id": "11115058",
            "post_url": "https://www.smogon.com/forums/posts/11115058/",
            "thread_id": "t-woche2",
            "thread_title": "NPL 2026 - Woche 2",
            "date": 1775000000,
            "content": "sapling vs hiharuduc",
        }
        result = resolve_player_matches(
            target_player="sapling",
            search_replays=search_replays,
            forum_posts=[replays_post, woche1_post, woche2_post],
            log_provider=logs,
        )
        confirmed = result["confirmed"]
        self.assertEqual(len(confirmed), 1)
        m = confirmed[0]
        self.assertIsNone(m["round_label"])
        self.assertEqual(m["why_not_labelled"], "pairing matches more than one thread")

    def test_round_bearing_thread_outside_date_window_ignored(self):
        """A round-bearing thread whose date window does not cover the replay date is ignored."""
        search_replays = [
            {"id": "smogtours-gen8ou-969523", "players": ["sapling", "hiharuduc"], "uploadtime": 1775000000}
        ]
        logs = {
            "smogtours-gen8ou-969523": _make_parsed_replay(
                "smogtours-gen8ou-969523", "sapling", "hiharuduc", "sapling", uploadtime=1775000000, formatid="gen8ou"
            )
        }
        replays_post = {
            "post_id": "11115002",
            "post_url": "https://www.smogon.com/forums/posts/11115002/",
            "thread_id": "t-replays",
            "thread_title": "NPL 2026 - Replays",
            "date": 1775000000,
            "content": "sapling vs hiharuduc\nhttps://replay.pokemonshowdown.com/smogtours-gen8ou-969523",
            "replay_links": ["https://replay.pokemonshowdown.com/smogtours-gen8ou-969523"],
        }
        woche_old_post = {
            "post_id": "11115020",
            "post_url": "https://www.smogon.com/forums/posts/11115020/",
            "thread_id": "t-woche-old",
            "thread_title": "NPL 2026 - Woche 1",
            "date": 1770000000,
            "content": "sapling vs hiharuduc",
        }
        result = resolve_player_matches(
            target_player="sapling",
            search_replays=search_replays,
            forum_posts=[replays_post, woche_old_post],
            log_provider=logs,
        )
        confirmed = result["confirmed"]
        self.assertEqual(len(confirmed), 1)
        m = confirmed[0]
        self.assertIsNone(m["round_label"])
        self.assertEqual(m["why_not_labelled"], "thread has no round label")

    def test_round_label_fallback_with_tier_prefix_pairing_line(self):
        """When pairing line contains a tier prefix like 'SS OU: sapling  vs Hiharuduc', fallback round is assigned."""
        search_replays = [
            {"id": "smogtours-gen8ou-969521", "players": ["sapling", "Hiharuduc"], "uploadtime": 1775000000}
        ]
        logs = {
            "smogtours-gen8ou-969521": _make_parsed_replay(
                "smogtours-gen8ou-969521", "sapling", "Hiharuduc", "sapling", uploadtime=1775000000, formatid="gen8ou"
            )
        }
        replays_post = {
            "post_id": "11115000",
            "post_url": "https://www.smogon.com/forums/posts/11115000/",
            "thread_id": "t-replays",
            "thread_title": "NPL 2026 - Replays",
            "date": 1775000000,
            "content": "sapling vs Hiharuduc\nhttps://replay.pokemonshowdown.com/smogtours-gen8ou-969521",
            "replay_links": ["https://replay.pokemonshowdown.com/smogtours-gen8ou-969521"],
        }
        woche_post = {
            "post_id": "11115058",
            "post_url": "https://www.smogon.com/forums/posts/11115058/",
            "thread_id": "t-woche2",
            "thread_title": "NPL 2026 - Woche 2",
            "date": 1775000000,
            "content": "SS OU: sapling  vs Hiharuduc",
        }
        result = resolve_player_matches(
            target_player="sapling",
            search_replays=search_replays,
            forum_posts=[replays_post, woche_post],
            log_provider=logs,
        )
        confirmed = result["confirmed"]
        self.assertEqual(len(confirmed), 1)
        m = confirmed[0]
        self.assertEqual(m["round_label"], "Woche 2")
        self.assertEqual(m["post_url"], "https://www.smogon.com/forums/posts/11115000/")
        self.assertIsNone(m["why_not_labelled"])

    def test_strip_tier_prefix_preserves_player_name(self):
        """Prefix like 'Squirtle: mormor' returns 'mormor' without mangling into an unintended name."""
        self.assertEqual(strip_tier_prefix("Squirtle: mormor"), "mormor")
        self.assertEqual(strip_clan_tag("Squirtle: mormor"), "mormor")
        self.assertEqual(strip_tier_prefix("SS OU: sapling"), "sapling")
        self.assertEqual(strip_clan_tag("SS OU: sapling"), "sapling")
        self.assertEqual(strip_tier_prefix("Subahuga vupafi"), "Subahuga vupafi")
        self.assertEqual(strip_clan_tag("Subahuga vupafi"), "Subahuga vupafi")


class TestFormatFiltering(unittest.TestCase):
    """Tests for format filtering in MatchClassifier and resolve_player_matches."""

    def test_same_format_counts_in_confirmed(self):
        """Replay matching the target format is confirmed and other_format is 0."""
        classifier = MatchClassifier(target_player="Alice", target_format="gen4ou")
        replay = _make_parsed_replay("gen4ou-101", p1="Alice", p2="Bob", winner="Alice")
        replay["formatid"] = "gen4ou"

        is_conf, match = classifier.classify_replay(replay)
        self.assertTrue(is_conf)
        self.assertEqual(match.formatid, "gen4ou")
        self.assertEqual(classifier.other_format_count, 0)

    def test_different_format_excluded_and_counted_in_other_format(self):
        """Replay in a different format is excluded from confirmed and unconfirmed, counted in other_format."""
        classifier = MatchClassifier(target_player="Alice", target_format="gen4ou")
        replay = _make_parsed_replay("smogtours-gen8ou-770723", p1="Alice", p2="Bob", winner="Alice")
        replay["formatid"] = "gen8ou"

        is_conf, match = classifier.classify_replay(replay)
        self.assertFalse(is_conf)
        self.assertIsNone(match)
        self.assertEqual(classifier.other_format_count, 1)
        self.assertEqual(len(classifier.get_confirmed_matches()), 0)
        self.assertEqual(len(classifier.get_unconfirmed_matches()), 0)

    def test_format_case_and_punctuation_insensitive(self):
        """Format comparison is case- and punctuation-insensitive ('gen8ou' == '[Gen 8] OU')."""
        # Target format is gen8ou, replay format is "[Gen 8] OU"
        classifier1 = MatchClassifier(target_player="Alice", target_format="gen8ou")
        replay1 = _make_parsed_replay("r-1", p1="Alice", p2="Bob", winner="Alice")
        replay1["formatid"] = "[Gen 8] OU"

        is_conf1, match1 = classifier1.classify_replay(replay1)
        self.assertTrue(is_conf1)
        self.assertEqual(classifier1.other_format_count, 0)

        # Target format is "[Gen 4] OU", replay format is "gen4ou"
        classifier2 = MatchClassifier(target_player="Alice", target_format="[Gen 4] OU")
        replay2 = _make_parsed_replay("r-2", p1="Alice", p2="Bob", winner="Alice")
        replay2["formatid"] = "gen4ou"

        is_conf2, match2 = classifier2.classify_replay(replay2)
        self.assertTrue(is_conf2)
        self.assertEqual(classifier2.other_format_count, 0)

    def test_format_taken_from_replay_id_when_formatid_missing(self):
        """Format is taken from replay ID prefix when formatid/format is missing."""
        classifier = MatchClassifier(target_player="Alice", target_format="gen4ou")

        # 1. Smogtours replay ID with target format
        replay_smog = _make_parsed_replay("smogtours-gen4ou-55555", p1="Alice", p2="Bob", winner="Alice")
        replay_smog.pop("formatid", None)
        replay_smog.pop("format", None)

        is_conf, match = classifier.classify_replay(replay_smog)
        self.assertTrue(is_conf)
        self.assertEqual(match.formatid, "gen4ou")

        # 2. Standard Showdown replay ID with target format
        replay_std = _make_parsed_replay("gen4ou-99999", p1="Alice", p2="Bob", winner="Alice")
        replay_std.pop("formatid", None)
        replay_std.pop("format", None)

        is_conf, match = classifier.classify_replay(replay_std)
        self.assertTrue(is_conf)
        self.assertEqual(match.formatid, "gen4ou")

        # 3. Smogtours replay ID with different format
        replay_diff = _make_parsed_replay("smogtours-gen8ou-12345", p1="Alice", p2="Bob", winner="Alice")
        replay_diff.pop("formatid", None)
        replay_diff.pop("format", None)

        is_conf_diff, match_diff = classifier.classify_replay(replay_diff)
        self.assertFalse(is_conf_diff)
        self.assertIsNone(match_diff)
        self.assertEqual(classifier.other_format_count, 1)

    def test_format_unknown_goes_to_unconfirmed(self):
        """Replay with no determinable format goes to Unconfirmed with reason 'format unknown'."""
        classifier = MatchClassifier(target_player="Alice", target_format="gen4ou")

        # Replay with legacy ID that has no format prefix
        replay_unknown = _make_parsed_replay("smogtours-12345", p1="Alice", p2="Bob", winner="Alice")
        replay_unknown.pop("formatid", None)
        replay_unknown.pop("format", None)

        is_conf, unconf = classifier.classify_replay(replay_unknown)
        self.assertFalse(is_conf)
        self.assertIsNotNone(unconf)
        self.assertEqual(unconf.why_not_counted, "format unknown")
        self.assertEqual(unconf.replay_id, "smogtours-12345")
        self.assertEqual(classifier.other_format_count, 0)

    def test_target_format_none_bypasses_filtering(self):
        """When target_format is None (or omitted), format filtering is bypassed."""
        classifier = MatchClassifier(target_player="Alice", target_format=None)
        replay = _make_parsed_replay("gen8ou-123", p1="Alice", p2="Bob", winner="Alice")
        replay["formatid"] = "gen8ou"

        is_conf, match = classifier.classify_replay(replay)
        self.assertTrue(is_conf)
        self.assertEqual(classifier.other_format_count, 0)

    def test_process_search_replays_and_forum_posts_excludes_other_formats(self):
        """Integration with process_search_replays and process_forum_posts."""
        classifier = MatchClassifier(target_player="Alice", target_format="gen4ou")

        search_items = [
            {"id": "gen4ou-1", "p1": "Alice", "p2": "Bob", "format": "gen4ou", "uploadtime": 1775000000},
            {"id": "gen8ou-1", "p1": "Alice", "p2": "Bob", "format": "gen8ou", "uploadtime": 1775000100},
            {"id": "smogtours-gen8ou-2", "p1": "Alice", "p2": "Bob", "uploadtime": 1775000200},
        ]
        logs = {
            "gen4ou-1": _make_parsed_replay("gen4ou-1", "Alice", "Bob", "Alice", uploadtime=1775000000),
            "gen8ou-1": _make_parsed_replay("gen8ou-1", "Alice", "Bob", "Alice", uploadtime=1775000100),
            "smogtours-gen8ou-2": _make_parsed_replay("smogtours-gen8ou-2", "Alice", "Bob", "Alice", uploadtime=1775000200),
        }
        logs["gen4ou-1"]["formatid"] = "gen4ou"
        logs["gen8ou-1"]["formatid"] = "gen8ou"
        logs["smogtours-gen8ou-2"]["formatid"] = "gen8ou"

        classifier.process_search_replays(search_items, log_provider=logs)

        forum_post = {
            "post_id": "p-1",
            "thread_id": "t-1",
            "thread_title": "Tourney",
            "author": "Alice",
            "replay_links": ["https://replay.pokemonshowdown.com/smogtours-gen8ou-999"],
            "round_label": "Round 1",
            "date": 1775000000,
        }
        logs["smogtours-gen8ou-999"] = _make_parsed_replay("smogtours-gen8ou-999", "Alice", "Bob", "Alice")
        logs["smogtours-gen8ou-999"]["formatid"] = "gen8ou"

        classifier.process_forum_posts([forum_post], log_provider=logs)

        confirmed = classifier.get_confirmed_matches()
        unconfirmed = classifier.get_unconfirmed_matches()

        self.assertEqual(len(confirmed), 1)
        self.assertEqual(confirmed[0]["replay_id"], "gen4ou-1")
        self.assertEqual(len(unconfirmed), 0)
        self.assertEqual(classifier.other_format_count, 3)

    def test_resolve_player_matches_includes_other_format_stat(self):
        """resolve_player_matches forwards target_format and includes other_format in stats."""
        search_items = [
            {"id": "gen4ou-1", "p1": "Alice", "p2": "Bob", "format": "gen4ou", "uploadtime": 1775000000},
            {"id": "gen8ou-1", "p1": "Alice", "p2": "Bob", "format": "gen8ou", "uploadtime": 1775000100},
        ]
        logs = {
            "gen4ou-1": _make_parsed_replay("gen4ou-1", "Alice", "Bob", "Alice"),
            "gen8ou-1": _make_parsed_replay("gen8ou-1", "Alice", "Bob", "Alice"),
        }
        logs["gen4ou-1"]["formatid"] = "gen4ou"
        logs["gen8ou-1"]["formatid"] = "gen8ou"

        res = resolve_player_matches(
            target_player="Alice",
            search_replays=search_items,
            log_provider=logs,
            target_format="gen4ou",
        )

        self.assertEqual(len(res["confirmed"]), 1)
        self.assertEqual(res["confirmed"][0]["replay_id"], "gen4ou-1")
        self.assertEqual(len(res["unconfirmed"]), 0)
        self.assertEqual(res["stats"]["other_format"], 1)


class TestPairingAliasLabelling(unittest.TestCase):
    """Tests for per-game 'pairing_alias' linking for unlabelled confirmed smogtours replays."""

    def test_positive_zekrom_case(self):
        """1. Positive: Zekrom case, replay winner O_ps, post says 'won gg': linked, alias text present, get_scouted_alts() unchanged."""
        classifier = MatchClassifier(target_player="sapling")
        initial_alts = classifier.get_scouted_alts()

        search_replays = [
            {"id": "smogtours-gen8ou-979308", "players": ["sapling", "ZasebePezSI"], "uploadtime": 1775000500}
        ]
        logs = {
            "smogtours-gen8ou-979308": _make_parsed_replay(
                "smogtours-gen8ou-979308", "sapling", "ZasebePezSI", "ZasebePezSI", uploadtime=1775000500
            )
        }
        classifier.process_search_replays(search_replays, log_provider=logs)

        post_pairing = {
            "post_id": "post-w7-op",
            "thread_id": "thread-woche7",
            "thread_title": "NPL 2026 - Woche 7",
            "author": "TD",
            "text_raw": "SS OU: xMovicazitenCWe vs sapling",
            "date": 1775000000,
            "round_label": "Woche 7",
            "post_url": "https://www.smogon.com/forums/posts/w7-op/",
        }
        post_result = {
            "post_id": "post-979308",
            "thread_id": "thread-woche7",
            "thread_title": "NPL 2026 - Woche 7",
            "author": "xMovicazitenCWe",
            "text_raw": "won gg https://replay.pokemonshowdown.com/smogtours-gen8ou-979308",
            "date": 1775000500,
            "post_url": "https://www.smogon.com/forums/posts/979308/",
        }

        classifier.label_pairing_matches([post_pairing, post_result])

        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 1)
        m = confirmed[0]
        self.assertEqual(m["link_type"], "pairing_alias")
        self.assertEqual(m["round_label"], "Woche 7")
        self.assertEqual(m["thread_title"], "NPL 2026 - Woche 7")
        self.assertEqual(m["thread_id"], "thread-woche7")
        self.assertEqual(m["post_id"], "post-979308")
        self.assertEqual(m["post_url"], "https://www.smogon.com/forums/posts/979308/")
        self.assertIsNone(m["why_not_labelled"])
        self.assertIn("alias inferred: xMovicazitenCWe = ZasebePezSI", m["why_it_counts"])
        self.assertEqual(classifier.get_scouted_alts(), initial_alts)

    def test_negative_same_day_non_tour_game(self):
        """2. Negative, same-day non-tour game: another opponent 'Buddy' played the target the same day; O_forum never posted that URL: stays unlabelled."""
        classifier = MatchClassifier(target_player="sapling")

        search_replays = [
            {"id": "smogtours-gen8ou-979308", "players": ["sapling", "ZasebePezSI"], "uploadtime": 1775000500},
            {"id": "smogtours-gen8ou-999999", "players": ["sapling", "Buddy"], "uploadtime": 1775000550},
        ]
        logs = {
            "smogtours-gen8ou-979308": _make_parsed_replay(
                "smogtours-gen8ou-979308", "sapling", "ZasebePezSI", "ZasebePezSI", uploadtime=1775000500
            ),
            "smogtours-gen8ou-999999": _make_parsed_replay(
                "smogtours-gen8ou-999999", "sapling", "Buddy", "sapling", uploadtime=1775000550
            ),
        }
        classifier.process_search_replays(search_replays, log_provider=logs)

        post_pairing = {
            "post_id": "post-w7-op",
            "thread_id": "thread-woche7",
            "thread_title": "NPL 2026 - Woche 7",
            "author": "TD",
            "text_raw": "SS OU: xMovicazitenCWe vs sapling",
            "date": 1775000000,
            "round_label": "Woche 7",
            "post_url": "https://www.smogon.com/forums/posts/w7-op/",
        }
        post_result = {
            "post_id": "post-979308",
            "thread_id": "thread-woche7",
            "thread_title": "NPL 2026 - Woche 7",
            "author": "xMovicazitenCWe",
            "text_raw": "won gg https://replay.pokemonshowdown.com/smogtours-gen8ou-979308",
            "date": 1775000500,
            "post_url": "https://www.smogon.com/forums/posts/979308/",
        }

        classifier.label_pairing_matches([post_pairing, post_result])

        confirmed = {m["replay_id"]: m for m in classifier.get_confirmed_matches()}
        self.assertEqual(len(confirmed), 2)
        # Zekrom tour game is linked
        self.assertEqual(confirmed["smogtours-gen8ou-979308"]["link_type"], "pairing_alias")
        # Buddy non-tour game stays unlabelled
        self.assertIsNone(confirmed["smogtours-gen8ou-999999"]["round_label"])
        self.assertNotEqual(confirmed["smogtours-gen8ou-999999"]["link_type"], "pairing_alias")

    def test_negative_contradiction(self):
        """3. Negative, contradiction: post says 'won' but the replay winner is the target: stays unlabelled."""
        classifier = MatchClassifier(target_player="sapling")

        search_replays = [
            {"id": "smogtours-gen8ou-979308", "players": ["sapling", "ZasebePezSI"], "uploadtime": 1775000500}
        ]
        # Replay winner is sapling (the target), NOT ZasebePezSI (O_ps)
        logs = {
            "smogtours-gen8ou-979308": _make_parsed_replay(
                "smogtours-gen8ou-979308", "sapling", "ZasebePezSI", "sapling", uploadtime=1775000500
            )
        }
        classifier.process_search_replays(search_replays, log_provider=logs)

        post_pairing = {
            "post_id": "post-w7-op",
            "thread_id": "thread-woche7",
            "thread_title": "NPL 2026 - Woche 7",
            "author": "TD",
            "text_raw": "SS OU: xMovicazitenCWe vs sapling",
            "date": 1775000000,
            "round_label": "Woche 7",
            "post_url": "https://www.smogon.com/forums/posts/w7-op/",
        }
        # xMovicazitenCWe claims 'won', but sapling won the replay
        post_result = {
            "post_id": "post-979308",
            "thread_id": "thread-woche7",
            "thread_title": "NPL 2026 - Woche 7",
            "author": "xMovicazitenCWe",
            "text_raw": "won https://replay.pokemonshowdown.com/smogtours-gen8ou-979308",
            "date": 1775000500,
            "post_url": "https://www.smogon.com/forums/posts/979308/",
        }

        classifier.label_pairing_matches([post_pairing, post_result])

        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 1)
        m = confirmed[0]
        self.assertIsNone(m["round_label"])
        self.assertNotEqual(m["link_type"], "pairing_alias")

    def test_negative_two_distinct_opponents_in_thread(self):
        """4. Negative, two distinct opponents for the target in the thread: stays unlabelled."""
        classifier = MatchClassifier(target_player="sapling")

        search_replays = [
            {"id": "smogtours-gen8ou-979308", "players": ["sapling", "ZasebePezSI"], "uploadtime": 1775000500}
        ]
        logs = {
            "smogtours-gen8ou-979308": _make_parsed_replay(
                "smogtours-gen8ou-979308", "sapling", "ZasebePezSI", "ZasebePezSI", uploadtime=1775000500
            )
        }
        classifier.process_search_replays(search_replays, log_provider=logs)

        # Thread contains pairings with two distinct opponents for sapling: xMovicazitenCWe and OtherOpponent
        post_pairing = {
            "post_id": "post-w7-op",
            "thread_id": "thread-woche7",
            "thread_title": "NPL 2026 - Woche 7",
            "author": "TD",
            "text_raw": "SS OU: xMovicazitenCWe vs sapling\nsapling vs OtherOpponent",
            "date": 1775000000,
            "round_label": "Woche 7",
            "post_url": "https://www.smogon.com/forums/posts/w7-op/",
        }
        post_result = {
            "post_id": "post-979308",
            "thread_id": "thread-woche7",
            "thread_title": "NPL 2026 - Woche 7",
            "author": "xMovicazitenCWe",
            "text_raw": "won gg https://replay.pokemonshowdown.com/smogtours-gen8ou-979308",
            "date": 1775000500,
            "post_url": "https://www.smogon.com/forums/posts/979308/",
        }

        classifier.label_pairing_matches([post_pairing, post_result])

        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 1)
        m = confirmed[0]
        self.assertIsNone(m["round_label"])
        self.assertNotEqual(m["link_type"], "pairing_alias")

    def test_positive_no_thread_link_nor_case(self):
        """5. Positive, no thread link: record with source search and no thread (Nor case): linked."""
        classifier = MatchClassifier(target_player="sapling")

        # Record with source search and no thread link initially
        search_replays = [
            {"id": "smogtours-gen8ou-982396", "players": ["sapling", "Subahuga vupafi"], "uploadtime": 1775000500}
        ]
        logs = {
            "smogtours-gen8ou-982396": _make_parsed_replay(
                "smogtours-gen8ou-982396", "sapling", "Subahuga vupafi", "sapling", uploadtime=1775000500
            )
        }
        classifier.process_search_replays(search_replays, log_provider=logs)

        # Verify initial state: source is search, thread_id and post_url are None
        initial_m = classifier.get_confirmed_matches()[0]
        self.assertEqual(initial_m["source"], "search")
        self.assertIsNone(initial_m["thread_id"])
        self.assertIsNone(initial_m["post_url"])
        self.assertIsNone(initial_m["round_label"])

        post_pairing = {
            "post_id": "post-masters-op",
            "thread_id": "thread-masters-r7",
            "thread_title": "SS Masters Round 7",
            "author": "TD",
            "text_raw": "Nor vs sapling",
            "date": 1775000000,
            "round_label": "Round 7",
            "post_url": "https://www.smogon.com/forums/posts/masters-op/",
        }
        # Nor posted the URL claiming lost ("lost gg"), matching replay winner sapling
        post_nor = {
            "post_id": "post-982396",
            "thread_id": "thread-masters-r7",
            "thread_title": "SS Masters Round 7",
            "author": "Nor",
            "text_raw": "lost gg https://replay.pokemonshowdown.com/smogtours-gen8ou-982396",
            "date": 1775000500,
            "post_url": "https://www.smogon.com/forums/posts/982396/",
        }

        classifier.label_pairing_matches([post_pairing, post_nor])

        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 1)
        m = confirmed[0]
        self.assertEqual(m["link_type"], "pairing_alias")
        self.assertEqual(m["round_label"], "Round 7")
        self.assertEqual(m["thread_title"], "SS Masters Round 7")
        self.assertEqual(m["thread_id"], "thread-masters-r7")
        self.assertEqual(m["post_id"], "post-982396")
        self.assertEqual(m["post_url"], "https://www.smogon.com/forums/posts/982396/")
        self.assertIsNone(m["why_not_labelled"])
        self.assertIn("alias inferred: Nor = Subahuga vupafi", m["why_it_counts"])

    def test_positive_with_noise_fitting_threads(self):
        """6. Positive with noise: like the Zekrom test, but also pass 3 other round-bearing threads whose date windows fit the replay (their pairings name the target against other opponents, none containing this replay URL): the game must still be linked to Woche 7."""
        classifier = MatchClassifier(target_player="sapling")
        initial_alts = classifier.get_scouted_alts()

        search_replays = [
            {"id": "smogtours-gen8ou-979308", "players": ["sapling", "ZasebePezSI"], "uploadtime": 1775000500}
        ]
        logs = {
            "smogtours-gen8ou-979308": _make_parsed_replay(
                "smogtours-gen8ou-979308", "sapling", "ZasebePezSI", "ZasebePezSI", uploadtime=1775000500
            )
        }
        classifier.process_search_replays(search_replays, log_provider=logs)

        post_pairing = {
            "post_id": "post-w7-op",
            "thread_id": "thread-woche7",
            "thread_title": "NPL 2026 - Woche 7",
            "author": "TD",
            "text_raw": "SS OU: xMovicazitenCWe vs sapling",
            "date": 1775000000,
            "round_label": "Woche 7",
            "post_url": "https://www.smogon.com/forums/posts/w7-op/",
        }
        post_result = {
            "post_id": "post-979308",
            "thread_id": "thread-woche7",
            "thread_title": "NPL 2026 - Woche 7",
            "author": "xMovicazitenCWe",
            "text_raw": "won gg https://replay.pokemonshowdown.com/smogtours-gen8ou-979308",
            "date": 1775000500,
            "post_url": "https://www.smogon.com/forums/posts/979308/",
        }

        # 3 other round-bearing threads whose date windows fit the replay
        # (their pairings name the target against other opponents, none containing this replay URL)
        noise_posts = []
        for i, opp in enumerate(["OpponentAlpha", "OpponentBeta", "OpponentGamma"], start=1):
            noise_posts.append({
                "post_id": f"post-noise-{i}-op",
                "thread_id": f"thread-noise-{i}",
                "thread_title": f"Other Tour - Round {i}",
                "author": "TD",
                "text_raw": f"sapling vs {opp}",
                "date": 1775000000,
                "round_label": f"Round {i}",
                "post_url": f"https://www.smogon.com/forums/posts/noise-{i}-op/",
            })
            noise_posts.append({
                "post_id": f"post-noise-{i}-end",
                "thread_id": f"thread-noise-{i}",
                "thread_title": f"Other Tour - Round {i}",
                "author": opp,
                "text_raw": "ggs",
                "date": 1775001000,
                "post_url": f"https://www.smogon.com/forums/posts/noise-{i}-end/",
            })

        all_posts = [post_pairing, post_result] + noise_posts
        classifier.label_pairing_matches(all_posts)

        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 1)
        m = confirmed[0]
        self.assertEqual(m["link_type"], "pairing_alias")
        self.assertEqual(m["round_label"], "Woche 7")
        self.assertEqual(m["thread_title"], "NPL 2026 - Woche 7")
        self.assertEqual(m["thread_id"], "thread-woche7")
        self.assertEqual(m["post_id"], "post-979308")
        self.assertEqual(m["post_url"], "https://www.smogon.com/forums/posts/979308/")
        self.assertIsNone(m["why_not_labelled"])
        self.assertIn("alias inferred: xMovicazitenCWe = ZasebePezSI", m["why_it_counts"])
        self.assertEqual(classifier.get_scouted_alts(), initial_alts)

    def test_negative_two_passing_threads_stays_unlabelled(self):
        """7. Negative: the same replay URL posted by the matching opponent in two different round-bearing threads that both pass: stays unlabelled."""
        classifier = MatchClassifier(target_player="sapling")

        search_replays = [
            {"id": "smogtours-gen8ou-979308", "players": ["sapling", "ZasebePezSI"], "uploadtime": 1775000500}
        ]
        logs = {
            "smogtours-gen8ou-979308": _make_parsed_replay(
                "smogtours-gen8ou-979308", "sapling", "ZasebePezSI", "ZasebePezSI", uploadtime=1775000500
            )
        }
        classifier.process_search_replays(search_replays, log_provider=logs)

        # Thread 1: Round 1 of Tour A
        post_pairing_1 = {
            "post_id": "post-tour1-op",
            "thread_id": "thread-tour1",
            "thread_title": "Tour 1 - Round 1",
            "author": "TD",
            "text_raw": "SS OU: xMovicazitenCWe vs sapling",
            "date": 1775000000,
            "round_label": "Round 1",
            "post_url": "https://www.smogon.com/forums/posts/tour1-op/",
        }
        post_result_1 = {
            "post_id": "post-tour1-res",
            "thread_id": "thread-tour1",
            "thread_title": "Tour 1 - Round 1",
            "author": "xMovicazitenCWe",
            "text_raw": "won gg https://replay.pokemonshowdown.com/smogtours-gen8ou-979308",
            "date": 1775000500,
            "post_url": "https://www.smogon.com/forums/posts/tour1-res/",
        }

        # Thread 2: Round 1 of Tour B
        post_pairing_2 = {
            "post_id": "post-tour2-op",
            "thread_id": "thread-tour2",
            "thread_title": "Tour 2 - Round 1",
            "author": "TD",
            "text_raw": "SS OU: xMovicazitenCWe vs sapling",
            "date": 1775000000,
            "round_label": "Round 1",
            "post_url": "https://www.smogon.com/forums/posts/tour2-op/",
        }
        post_result_2 = {
            "post_id": "post-tour2-res",
            "thread_id": "thread-tour2",
            "thread_title": "Tour 2 - Round 1",
            "author": "xMovicazitenCWe",
            "text_raw": "won gg https://replay.pokemonshowdown.com/smogtours-gen8ou-979308",
            "date": 1775000500,
            "post_url": "https://www.smogon.com/forums/posts/tour2-res/",
        }

        classifier.label_pairing_matches([post_pairing_1, post_result_1, post_pairing_2, post_result_2])

        confirmed = classifier.get_confirmed_matches()
        self.assertEqual(len(confirmed), 1)
        m = confirmed[0]
        self.assertIsNone(m["round_label"])
        self.assertNotEqual(m["link_type"], "pairing_alias")


class TestOrderIndependentReclassification(unittest.TestCase):
    """Games rejected only for name mismatch are re-checked after alts learned later in the same pass."""

    NAME_REASON = "Neither player matches target player or known alts"

    def setUp(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)
        self.db = ScoutingDB(TEST_DB_PATH)

    def tearDown(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)

    @staticmethod
    def _link(rid):
        return f"https://replay.pokemonshowdown.com/{rid}"

    def _early_post(self):
        # Target's own "ggwp" post: no pairing text, so the alt cannot be resolved from it alone.
        return {
            "post_id": "post-w2",
            "thread_id": "t-w2",
            "author": "yeti",
            "content": "ggwp " + self._link("gen9ou-7001"),
            "replay_links": [self._link("gen9ou-7001")],
            "round_label": "Week 2",
        }

    def _teaching_post(self):
        # Pairing text names the opponent, which teaches that "Hark The One" is the target's alt.
        return {
            "post_id": "post-ssi",
            "thread_id": "t-ssi",
            "author": "yeti",
            "content": "yeti vs Fz\n" + self._link("gen9ou-7002"),
            "replay_links": [self._link("gen9ou-7002")],
            "round_label": "Round 1",
        }

    def _replays(self):
        return {
            "gen9ou-7001": _make_parsed_replay("gen9ou-7001", p1="Hark The One", p2="mudufomilumar", winner="Hark The One"),
            "gen9ou-7002": _make_parsed_replay("gen9ou-7002", p1="Hark The One", p2="Fz", winner="Fz"),
        }

    def test_alt_learned_later_confirms_earlier_unconfirmed(self):
        classifier = MatchClassifier(target_player="yeti", db=self.db)
        classifier.process_forum_posts([self._early_post(), self._teaching_post()], log_provider=self._replays())

        confirmed = {m["replay_id"]: m for m in classifier.get_confirmed_matches()}
        self.assertEqual(set(confirmed), {"gen9ou-7001", "gen9ou-7002"})
        self.assertEqual(classifier.get_unconfirmed_matches(), [])
        early = confirmed["gen9ou-7001"]
        self.assertEqual(early["player"], "Hark The One")
        self.assertEqual(early["opponent"], "mudufomilumar")
        self.assertEqual(early["result"], "WIN")
        self.assertEqual(early["round_label"], "Week 2")
        self.assertEqual(early["post_id"], "post-w2")
        self.assertEqual(early["source"], "forum")
        self.assertEqual(confirmed["gen9ou-7002"]["result"], "LOSS")

    def test_result_independent_of_post_order(self):
        results = []
        for order in (("early", "teach"), ("teach", "early")):
            if os.path.exists(TEST_DB_PATH):
                os.remove(TEST_DB_PATH)
            db = ScoutingDB(TEST_DB_PATH)
            posts = [self._early_post() if k == "early" else self._teaching_post() for k in order]
            classifier = MatchClassifier(target_player="yeti", db=db)
            classifier.process_forum_posts(posts, log_provider=self._replays())
            results.append((
                {m["replay_id"]: m["result"] for m in classifier.get_confirmed_matches()},
                classifier.get_unconfirmed_matches(),
            ))
        self.assertEqual(results[0], results[1])
        self.assertEqual(set(results[0][0]), {"gen9ou-7001", "gen9ou-7002"})
        self.assertEqual(results[0][1], [])

    def test_unrelated_replays_stay_unconfirmed_negative_control(self):
        # Thread 3786613 shape: replay dump by a third party, no round label, games between unrelated players.
        dump_ids = ["gen9ou-7101", "gen9ou-7102", "gen9ou-7103"]
        dump_post = {
            "post_id": "post-dump",
            "thread_id": "3786613",
            "author": "Pearlita",
            "content": " ".join(self._link(r) for r in dump_ids),
            "replay_links": [self._link(r) for r in dump_ids],
            "round_label": None,
        }
        replays = self._replays()
        replays["gen9ou-7101"] = _make_parsed_replay("gen9ou-7101", p1="Charlie", p2="Dave", winner="Charlie")
        replays["gen9ou-7102"] = _make_parsed_replay("gen9ou-7102", p1="EuleME", p2="Qusig", winner="Qusig")
        replays["gen9ou-7103"] = _make_parsed_replay("gen9ou-7103", p1="Kern u_u", p2="linamope", winner="linamope")

        classifier = MatchClassifier(target_player="yeti", db=self.db)
        classifier.process_forum_posts(
            [dump_post, self._early_post(), self._teaching_post()], log_provider=replays
        )

        self.assertEqual({m["replay_id"] for m in classifier.get_confirmed_matches()}, {"gen9ou-7001", "gen9ou-7002"})
        unconf = {m["replay_id"]: m for m in classifier.get_unconfirmed_matches()}
        self.assertEqual(set(unconf), set(dump_ids))
        for m in unconf.values():
            self.assertEqual(m["why_not_counted"], self.NAME_REASON)
        self.assertEqual({a.lower() for a in self.db.get_player_alts("yeti")} - {"yeti"}, {"hark the one"})

    def test_second_pass_does_not_learn_alts(self):
        classifier = MatchClassifier(target_player="yeti", db=self.db)
        post = {
            "post_id": "post-solo",
            "thread_id": "t-solo",
            "author": "yeti",
            "content": "look at this " + self._link("gen9ou-7201"),
            "replay_links": [self._link("gen9ou-7201")],
            "round_label": "Round 1",
        }
        replays = {"gen9ou-7201": _make_parsed_replay("gen9ou-7201", p1="Charlie", p2="Dave", winner="Charlie")}
        before = dict(classifier.get_scouted_alts())
        classifier.process_forum_posts([post], log_provider=replays)

        self.assertEqual(classifier.get_scouted_alts(), before)
        self.assertEqual(classifier.get_confirmed_matches(), [])
        unconf = classifier.get_unconfirmed_matches()
        self.assertEqual([m["replay_id"] for m in unconf], ["gen9ou-7201"])
        self.assertEqual(unconf[0]["why_not_counted"], self.NAME_REASON)

    def test_search_unconfirmed_reclassified_after_forum_alt(self):
        classifier = MatchClassifier(target_player="yeti", db=self.db)
        search_item = {"id": "gen9ou-7301", "url": self._link("gen9ou-7301")}
        replays = {
            "gen9ou-7301": _make_parsed_replay("gen9ou-7301", p1="Hark The One", p2="Zed", winner="Zed"),
            "gen9ou-7002": self._replays()["gen9ou-7002"],
        }
        classifier.process_search_replays([search_item], log_provider=replays)
        self.assertEqual([m["replay_id"] for m in classifier.get_unconfirmed_matches()], ["gen9ou-7301"])

        classifier.process_forum_posts([self._teaching_post()], log_provider=replays)

        confirmed = {m["replay_id"]: m for m in classifier.get_confirmed_matches()}
        self.assertEqual(set(confirmed), {"gen9ou-7301", "gen9ou-7002"})
        self.assertEqual(confirmed["gen9ou-7301"]["source"], "search")
        self.assertEqual(confirmed["gen9ou-7301"]["result"], "LOSS")
        self.assertEqual(classifier.get_unconfirmed_matches(), [])

    def test_missing_log_unconfirmed_not_retried(self):
        classifier = MatchClassifier(target_player="yeti", db=self.db)
        post = {
            "post_id": "post-nolog",
            "thread_id": "t-nolog",
            "author": "yeti",
            "content": "gg " + self._link("gen9ou-7401"),
            "replay_links": [self._link("gen9ou-7401")],
            "round_label": "Round 1",
        }
        classifier.process_forum_posts([post, self._teaching_post()], log_provider=self._replays())

        unconf = {m["replay_id"]: m for m in classifier.get_unconfirmed_matches()}
        self.assertEqual(set(unconf), {"gen9ou-7401"})
        self.assertEqual(unconf["gen9ou-7401"]["why_not_counted"], "Replay log missing or empty")
        self.assertEqual({m["replay_id"] for m in classifier.get_confirmed_matches()}, {"gen9ou-7002"})

    def test_reclassify_is_idempotent(self):
        classifier = MatchClassifier(target_player="yeti", db=self.db)
        classifier.process_forum_posts([self._early_post(), self._teaching_post()], log_provider=self._replays())
        confirmed_before = classifier.get_confirmed_matches()
        unconfirmed_before = classifier.get_unconfirmed_matches()

        classifier._reclassify_name_unmatched()
        classifier._reclassify_name_unmatched()

        self.assertEqual(classifier.get_confirmed_matches(), confirmed_before)
        self.assertEqual(classifier.get_unconfirmed_matches(), unconfirmed_before)


if __name__ == "__main__":
    unittest.main()



class TestThreadPairingsAndTeammates(unittest.TestCase):
    """huzi's cases: a host's pairing post names the opponent; a captain reports a teammate's win."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = ScoutingDB(os.path.join(self.tmp, "t.db"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    @staticmethod
    def _link(rid):
        return f"https://replay.pokemonshowdown.com/{rid}"

    def _run(self, posts, replays):
        c = MatchClassifier(target_player="huzi", db=self.db)
        c.process_forum_posts(posts, log_provider=replays)
        return c

    def test_the_hosts_pairing_post_names_the_opponent(self):
        replays = {"gen9pu-1": _make_parsed_replay("gen9pu-1", p1="OagiTevomFusuvol54", p2="eelu wis 8",
                                                   winner="eelu wis 8")}
        posts = [{"post_id": "op", "thread_id": "t", "author": "host", "content": "Round 3\nvbhl vs Rimahozu\n"
                  "OagiTevomFusuvol54 vs huzi", "replay_links": []},
                 {"post_id": "p", "thread_id": "t", "author": "huzi", "content": "won in a nailbiter series " +
                  self._link("gen9pu-1"), "replay_links": [self._link("gen9pu-1")]}]
        c = self._run(posts, replays)
        self.assertEqual({m["replay_id"] for m in c.get_confirmed_matches()}, {"gen9pu-1"})

    def test_a_teammates_result_is_not_the_posters_game(self):
        replays = {"gen9pu-2": _make_parsed_replay("gen9pu-2", p1="bahifolu", p2="mabu rumoto", winner="mabu rumoto")}
        posts = [{"post_id": "p", "thread_id": "t", "author": "huzi", "content": "mabu won vs bahifolu gg,\n" +
                  self._link("gen9pu-2"), "replay_links": [self._link("gen9pu-2")]}]
        c = self._run(posts, replays)
        self.assertEqual(c.get_confirmed_matches(), [])
        self.assertNotIn("maburumoto", c.scouted_alts)

    def test_an_opponent_paired_with_a_teammate_too_says_nothing(self):
        replays = {"gen9pu-3": _make_parsed_replay("gen9pu-3", p1="X", p2="Teammate", winner="X")}
        posts = [{"post_id": "op", "thread_id": "t", "author": "host", "content": "X vs huzi\nX vs Teammate",
                  "replay_links": []},
                 {"post_id": "p", "thread_id": "t", "author": "huzi", "content": "gg " + self._link("gen9pu-3"),
                  "replay_links": [self._link("gen9pu-3")]}]
        c = self._run(posts, replays)
        self.assertEqual(c.get_confirmed_matches(), [])


    def test_commencement_thread_replays_never_count(self):
        replays = {"gen9pu-4": _make_parsed_replay("gen9pu-4", p1="huzi", p2="Bob", winner="huzi")}
        posts = [{"post_id": "p", "thread_id": "t", "thread_title": "PUPL XII - Commencement Thread", "author": "huzi",
                  "content": "gg " + self._link("gen9pu-4"), "replay_links": [self._link("gen9pu-4")]}]
        c = self._run(posts, replays)
        self.assertEqual(c.get_confirmed_matches(), [])
        posts[0]["thread_title"] = "PUPL XII - Week 1"
        self.assertEqual([m["replay_id"] for m in self._run(posts, replays).get_confirmed_matches()], ["gen9pu-4"])
