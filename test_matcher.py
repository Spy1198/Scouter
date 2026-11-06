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

import os
import unittest
from matcher import (
    to_id,
    extract_replay_id,
    strip_clan_tag,
    extract_declared_alts,
    extract_matchup_players,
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


if __name__ == "__main__":
    unittest.main()
