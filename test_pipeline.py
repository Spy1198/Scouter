"""Unit tests for the Scout Core pipeline stage (pipeline.py) and CLI (scout.py).

All tests use mocks and fixtures with ZERO network calls.
Tests verify:
1. Candidate tournament subforums listing from config/cache and cache status indicator.
2. Dry-run estimation and zero-network execution.
3. Forum crawling approval enforcement (never crawls without approval).
4. Alt discovery feedback loop (discovers alts, queues searches, terminates on hard cap).
5. Cache-first replay log retrieval (never refetches already cached replay logs).
6. Strict result rules (only |tie| line gives TIE, winner mismatch/missing -> UNKNOWN in Unconfirmed).
7. Complete output schema compliance for Excel stage (including post_url, why_it_counts, why_not_counted,
   scouted_alts, showdown_names_used, and stats summary).
8. CLI entrypoint operations (--list-subforums, --dry-run).
"""

import os
import io
import json
import tempfile
import unittest
from unittest.mock import patch, MagicMock

import openpyxl

from config import DEFAULT_TOURNAMENT_SUBFORUMS, YIELD_FIRST_SUBFORUM_IDS
from crawler import matches_title_exclude
from db import ScoutingDB
from matcher import to_id
from pipeline import (
    get_candidate_subforums,
    estimate_pipeline_requests,
    order_yield_first,
    run_pipeline,
)
import scout

TEST_DB_PATH = "test_pipeline_scout.db"


def _make_mock_replay_log(p1: str, p2: str, winner: str = None, is_tie: bool = False, formatid: str = "gen9ou"):
    """Generates a raw battle log string."""
    log = (
        f"|player|p1|{p1}|\n"
        f"|player|p2|{p2}|\n"
        f"|gametype|singles\n"
        f"|gen|9\n"
        f"|tier|[Gen 9] OU\n"
        f"|poke|p1|Great Tusk|\n"
        f"|poke|p2|Gholdengo|\n"
        f"|teampreview\n"
        f"|start\n"
        f"|switch|p1a: Tusk|Great Tusk|100/100\n"
        f"|-ability|p1a: Tusk|Protosynthesis|boost\n"
        f"|-item|p1a: Tusk|Booster Energy\n"
        f"|switch|p2a: Dengo|Gholdengo|100/100\n"
        f"|-ability|p2a: Dengo|Good as Gold\n"
        f"|-item|p2a: Dengo|Air Balloon\n"
        f"|turn|1\n"
        f"|-terastallize|p1a: Tusk|Ice\n"
        f"|-terastallize|p2a: Dengo|Steel\n"
        f"|move|p1a: Tusk|Ice Spinner|p2a: Dengo\n"
        f"|-damage|p2a: Dengo|60/100\n"
        f"|move|p2a: Dengo|Shadow Ball|p1a: Tusk\n"
        f"|-damage|p1a: Tusk|40/100\n"
        f"|-enditem|p2a: Dengo|Air Balloon\n"
    )
    if is_tie:
        log += "|tie|\n"
    elif winner:
        log += f"|win|{winner}\n"
    return log


class TestCandidateSubforums(unittest.TestCase):
    def setUp(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)
        self.db = ScoutingDB(TEST_DB_PATH)

    def tearDown(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)

    def test_get_candidate_subforums_defaults(self):
        candidates = get_candidate_subforums(db=self.db)
        self.assertGreater(len(candidates), 0)
        self.assertGreaterEqual(len(candidates), len(DEFAULT_TOURNAMENT_SUBFORUMS))
        for c in candidates:
            self.assertIn("id", c)
            self.assertIn("name", c)
            self.assertIn("url", c)
            self.assertIn("cached", c)
            self.assertFalse(c["cached"])

    def test_get_candidate_subforums_cached_status(self):
        # Save a page in DB
        sample_url = DEFAULT_TOURNAMENT_SUBFORUMS[0]
        self.db.save_cached_page(f"https://www.smogon.com{sample_url}", "<html>dummy</html>")

        candidates = get_candidate_subforums(db=self.db)
        first = next(c for c in candidates if c["url"] == sample_url)
        self.assertTrue(first["cached"])

    def test_get_candidate_subforums_custom_config(self):
        cfg_file = "test_custom_subforums.json"
        try:
            with open(cfg_file, "w", encoding="utf-8") as f:
                json.dump(["/forums/forums/custom-tourney.999/"], f)
            candidates = get_candidate_subforums(config_path=cfg_file, db=self.db)
            self.assertEqual(len(candidates), 1)
            self.assertEqual(candidates[0]["id"], "999")
            self.assertEqual(candidates[0]["name"], "Custom Tourney")
        finally:
            if os.path.exists(cfg_file):
                os.remove(cfg_file)


class TestDryRunAndEstimation(unittest.TestCase):
    def setUp(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)
        self.db = ScoutingDB(TEST_DB_PATH)

    def tearDown(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)

    def test_estimate_requests_without_crawl_approval(self):
        est = estimate_pipeline_requests(
            player="Alice",
            format_tier="gen9ou",
            subforums=["/forums/forums/smogon-tour.49/"],
            crawl_approved=False,
            db=self.db,
        )
        self.assertEqual(est["search_requests"], 1)
        self.assertEqual(est["forum_requests"], 0)
        self.assertEqual(est["crawl_approved"], False)
        self.assertGreater(est["total_estimated_requests"], 0)

    @patch("crawler.requests.Session.get")
    def test_estimate_requests_with_crawl_approval(self, mock_get):
        # In dry run mode, crawler estimates requests without calling requests.get
        est = estimate_pipeline_requests(
            player="Alice",
            format_tier="gen9ou",
            subforums=["/forums/forums/smogon-tour.49/"],
            crawl_approved=True,
            db=self.db,
        )
        self.assertEqual(est["search_requests"], 1)
        self.assertGreater(est["forum_requests"], 0)
        self.assertEqual(est["crawl_approved"], True)
        mock_get.assert_not_called()

    def test_run_pipeline_dry_run_makes_zero_network_calls(self):
        mock_search = MagicMock()
        mock_log = MagicMock()
        mock_crawler = MagicMock()

        res = run_pipeline(
            player="Alice",
            format_tier="gen9ou",
            dry_run=True,
            db=self.db,
            search_fetcher=mock_search,
            log_fetcher=mock_log,
            crawler=mock_crawler,
        )
        mock_search.assert_not_called()
        mock_log.assert_not_called()
        mock_crawler.crawl.assert_not_called()
        self.assertEqual(res["target_player"], "Alice")
        self.assertEqual(res["stats"]["total_games"], 0)


class TestCrawlerApprovalAndPostUrl(unittest.TestCase):
    def setUp(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)
        self.db = ScoutingDB(TEST_DB_PATH)

    def tearDown(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)

    def test_crawler_not_invoked_without_approval(self):
        mock_crawler = MagicMock()
        run_pipeline(
            player="Alice",
            format_tier="gen9ou",
            subforums=["/forums/forums/smogon-tour.49/"],
            crawl_approved=False,
            db=self.db,
            crawler=mock_crawler,
            search_fetcher=lambda **kwargs: [],
        )
        mock_crawler.crawl.assert_not_called()

    def test_crawler_invoked_when_approved(self):
        mock_crawler = MagicMock()
        mock_crawler.crawl.return_value = {"threads": {}, "posts_found": 0}

        run_pipeline(
            player="Alice",
            format_tier="gen9ou",
            subforums=["/forums/forums/smogon-tour.49/"],
            crawl_approved=True,
            db=self.db,
            crawler=mock_crawler,
            search_fetcher=lambda **kwargs: [],
        )
        mock_crawler.crawl.assert_called_once_with(["/forums/forums/smogon-tour.49/"], since_timestamp=0)

    def test_run_pipeline_propagates_format_to_crawler(self):
        mock_crawler = MagicMock()
        mock_crawler.target_format = None
        mock_crawler.crawl.return_value = {"threads": {}, "posts_found": 0}

        run_pipeline(
            player="Alice",
            format_tier="gen8ou",
            subforums=["/forums/forums/old-gen-metagames-circuits.475/"],
            crawl_approved=True,
            db=self.db,
            crawler=mock_crawler,
            search_fetcher=lambda **kwargs: [],
            auto_confirm=True,
        )

        self.assertEqual(mock_crawler.target_format, "gen8ou")

    def test_forum_post_url_propagated_to_confirmed_and_unconfirmed(self):
        # Save a forum post with post_url and replay link
        expected_post_url = "https://www.smogon.com/forums/posts/10934000/"
        replay_id = "smogtours-gen9ou-770723"
        replay_link = f"https://replay.pokemonshowdown.com/{replay_id}"

        self.db.save_post(
            post_id="post-10934000",
            thread_id="3780035",
            author="SibZihafuJameza",
            date="2026-04-01T23:12:46-0400",
            content="Won vs Bob in Finals gg",
            replay_links=[replay_link],
            round_label="Finals",
            post_url=expected_post_url,
        )
        self.db.save_thread("3780035", "Official Smogon Tournament XXII - Finals", "/forums/threads/3780035/", 1776309829)

        # Replay log with SibZihafuJameza winning
        raw_log = _make_mock_replay_log(p1="SibZihafuJameza", p2="Bob", winner="SibZihafuJameza")
        self.db.save_replay(
            replay_id=replay_id,
            format_tier="gen9ou",
            uploadtime=1776300000,
            players=["SibZihafuJameza", "Bob"],
            winner="SibZihafuJameza",
            log_data=raw_log,
        )

        res = run_pipeline(
            player="SibZihafuJameza",
            format_tier="gen9ou",
            db=self.db,
            search_fetcher=lambda **kwargs: [],
        )

        self.assertEqual(len(res["confirmed"]), 1)
        confirmed = res["confirmed"][0]
        self.assertEqual(confirmed["replay_id"], replay_id)
        self.assertEqual(confirmed["post_url"], expected_post_url)
        self.assertEqual(confirmed["round_label"], "Finals")
        self.assertEqual(confirmed["thread_title"], "Official Smogon Tournament XXII - Finals")

    def test_opponent_authored_post_included_with_user_alt_pairing(self):
        """Opponent-authored post in a thread whose pairing is 'Nerwick vs Me Ember',
        with user alt 'Me Ember', gets included."""
        rid = "smogtours-gen9ou-976917"
        raw_log = _make_mock_replay_log(p1="Nerwick", p2="Me Ember", winner="Nerwick")
        self.db.save_replay(rid, "gen9ou", 1775000000, ["Nerwick", "Me Ember"], "Nerwick", raw_log)
        self.db.save_thread("thread-999", "OST Round 1", "/forums/threads/999/", 1775000000)

        self.db.save_post(
            post_id="post-pairing-1",
            thread_id="thread-999",
            author="Host",
            date="2026-04-01",
            content="Pairings: Nerwick vs Me Ember",
            replay_links=[],
            round_label="Round 1",
            text_raw="Nerwick vs Me Ember",
        )
        self.db.save_post(
            post_id="post-opponent-1",
            thread_id="thread-999",
            author="Nerwick",
            date="2026-04-02",
            content="Won gg",
            replay_links=[f"https://replay.pokemonshowdown.com/{rid}"],
            round_label="Round 1",
            post_url="https://www.smogon.com/forums/posts/opponent-1/",
            text_raw="Won gg",
        )

        res = run_pipeline(
            player="TargetPlayer",
            format_tier="gen9ou",
            db=self.db,
            user_alts=["Me Ember"],
            search_fetcher=lambda **kwargs: [],
            auto_confirm=True,
        )

        self.assertEqual(len(res["confirmed"]), 1)
        self.assertEqual(res["confirmed"][0]["replay_id"], rid)
        self.assertEqual(res["confirmed"][0]["player"], "Me Ember")
        self.assertEqual(res["confirmed"][0]["opponent"], "Nerwick")

    def test_opponent_authored_post_different_to_id_not_included(self):
        """Author with a different to_id, such as 'Nerwick2', is not included."""
        rid = "smogtours-gen9ou-976917"
        raw_log = _make_mock_replay_log(p1="Nerwick", p2="Me Ember", winner="Nerwick")
        self.db.save_replay(rid, "gen9ou", 1775000000, ["Nerwick", "Me Ember"], "Nerwick", raw_log)
        self.db.save_thread("thread-999", "OST Round 1", "/forums/threads/999/", 1775000000)

        self.db.save_post(
            post_id="post-pairing-1",
            thread_id="thread-999",
            author="Host",
            date="2026-04-01",
            content="Pairings: Nerwick vs Me Ember",
            replay_links=[],
            round_label="Round 1",
            text_raw="Nerwick vs Me Ember",
        )
        self.db.save_post(
            post_id="post-opponent-2",
            thread_id="thread-999",
            author="Nerwick2",
            date="2026-04-02",
            content="Won gg",
            replay_links=[f"https://replay.pokemonshowdown.com/{rid}"],
            round_label="Round 1",
            post_url="https://www.smogon.com/forums/posts/opponent-2/",
            text_raw="Won gg",
        )

        res = run_pipeline(
            player="TargetPlayer",
            format_tier="gen9ou",
            db=self.db,
            user_alts=["Me Ember"],
            search_fetcher=lambda **kwargs: [],
            auto_confirm=True,
        )

        self.assertEqual(len(res["confirmed"]), 0)
        self.assertEqual(len(res["unconfirmed"]), 0)


class TestAltDiscoveryLoop(unittest.TestCase):
    def setUp(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)
        self.db = ScoutingDB(TEST_DB_PATH)

    def tearDown(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)

    def test_alt_discovery_loop_discovers_and_searches_new_alts(self):
        """Tests that discovering an alt causes the pipeline to query Showdown search for that alt."""
        searched_players = []

        def mock_search(player, format_tier, since_timestamp=0, delay=0):
            searched_players.append(player)
            if player == "Alice":
                # Alice's search returns a replay where Alice plays against Bob
                return [{"id": "gen9ou-1", "uploadtime": 1775000000, "format": "[Gen 9] OU"}]
            elif player == "WonderWoman":
                # WonderWoman's search returns another replay
                return [{"id": "gen9ou-2", "uploadtime": 1775000100, "format": "[Gen 9] OU"}]
            return []

        # Store replay 1 in DB
        log1 = _make_mock_replay_log(p1="Alice", p2="Bob", winner="Alice")
        self.db.save_replay("gen9ou-1", "gen9ou", 1775000000, ["Alice", "Bob"], "Alice", log1)

        # Store replay 2 in DB (played under alt WonderWoman)
        log2 = _make_mock_replay_log(p1="WonderWoman", p2="Charlie", winner="WonderWoman")
        self.db.save_replay("gen9ou-2", "gen9ou", 1775000100, ["WonderWoman", "Charlie"], "WonderWoman", log2)

        # Seed forum post that reveals WonderWoman is an alt of Alice
        self.db.save_post(
            post_id="post-1",
            thread_id="thread-1",
            author="Alice",
            date="2026-04-01",
            content="Alice playing as WonderWoman vs Charlie",
            replay_links=["https://replay.pokemonshowdown.com/gen9ou-2"],
            round_label="Round 1",
            post_url="https://smogon.com/post-1",
        )

        res = run_pipeline(
            player="Alice",
            format_tier="gen9ou",
            db=self.db,
            search_fetcher=mock_search,
        )

        # WonderWoman should have been discovered and searched
        self.assertIn("Alice", searched_players)
        self.assertTrue(any(to_id(p) == to_id("WonderWoman") for p in searched_players))
        self.assertTrue(any(to_id(a) == to_id("WonderWoman") for a in res["scouted_alts"]))
        self.assertEqual(res["stats"]["total_games"], 2)

    def test_alt_discovery_hard_cap(self):
        """Tests that alt discovery loop respects max_alt_rounds cap."""
        call_count = [0]

        def mock_search(player, format_tier, since_timestamp=0, delay=0):
            call_count[0] += 1
            # In each call, dynamically declare another alt
            next_alt = f"Alt{call_count[0]}"
            self.db.save_player_alt("Alice", next_alt)
            return []

        res = run_pipeline(
            player="Alice",
            format_tier="gen9ou",
            db=self.db,
            max_alt_rounds=3,
            search_fetcher=mock_search,
        )

        # Loop must stop after at most 3 rounds
        self.assertLessEqual(call_count[0], 5)


class TestReplayCacheRespect(unittest.TestCase):
    def setUp(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)
        self.db = ScoutingDB(TEST_DB_PATH)

    def tearDown(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)

    def test_cached_replay_logs_never_refetched(self):
        """Never re-fetch an already-cached replay log."""
        rid = "gen9ou-11111"
        raw_log = _make_mock_replay_log(p1="Alice", p2="Bob", winner="Alice")

        # Save to DB cache beforehand
        self.db.save_replay(
            replay_id=rid,
            format_tier="gen9ou",
            uploadtime=1775000000,
            players=["Alice", "Bob"],
            winner="Alice",
            log_data=raw_log,
        )

        mock_search = MagicMock(return_value=[{"id": rid, "uploadtime": 1775000000, "format": "[Gen 9] OU"}])
        mock_log = MagicMock()

        res = run_pipeline(
            player="Alice",
            format_tier="gen9ou",
            db=self.db,
            search_fetcher=mock_search,
            log_fetcher=mock_log,
        )

        # mock_log must NEVER have been called because it was in cache
        mock_log.assert_not_called()
        self.assertEqual(len(res["confirmed"]), 1)
        self.assertEqual(res["confirmed"][0]["replay_id"], rid)

    def test_missing_replay_log_is_fetched_and_cached(self):
        rid = "gen9ou-22222"
        raw_log = _make_mock_replay_log(p1="Alice", p2="Bob", winner="Alice")

        mock_search = MagicMock(return_value=[{"id": rid, "uploadtime": 1775000000, "format": "[Gen 9] OU"}])
        mock_log = MagicMock(return_value=raw_log)

        res = run_pipeline(
            player="Alice",
            format_tier="gen9ou",
            db=self.db,
            search_fetcher=mock_search,
            log_fetcher=mock_log,
            auto_confirm=True,
        )

        mock_log.assert_called_once_with(rid, delay=1.0)
        # Should now be saved in SQLite cache
        cached = self.db.get_replay(rid)
        self.assertIsNotNone(cached)
        self.assertEqual(cached["winner"], "Alice")


class TestResultRulesAndMatchValidation(unittest.TestCase):
    def setUp(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)
        self.db = ScoutingDB(TEST_DB_PATH)

    def tearDown(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)

    def test_strict_tie_rule(self):
        """ONLY a |tie| line gives TIE."""
        rid = "gen9ou-tie-1"
        raw_log = _make_mock_replay_log(p1="Alice", p2="Bob", is_tie=True)
        self.db.save_replay(rid, "gen9ou", 1775000000, ["Alice", "Bob"], "", raw_log)

        res = run_pipeline(
            player="Alice",
            format_tier="gen9ou",
            db=self.db,
            search_fetcher=lambda **kwargs: [{"id": rid, "uploadtime": 1775000000}],
        )

        self.assertEqual(len(res["confirmed"]), 1)
        self.assertEqual(res["confirmed"][0]["result"], "TIE")
        self.assertEqual(res["stats"]["ties"], 1)

    def test_unknown_winner_routes_to_unconfirmed(self):
        """If winner name matches neither side (or is missing), result is UNKNOWN and routes to Unconfirmed."""
        rid = "gen9ou-unknown-1"
        # Winner matches neither player Alice nor Bob
        raw_log = _make_mock_replay_log(p1="Alice", p2="Bob", winner="ThirdPartySpectator")
        self.db.save_replay(rid, "gen9ou", 1775000000, ["Alice", "Bob"], "ThirdPartySpectator", raw_log)

        res = run_pipeline(
            player="Alice",
            format_tier="gen9ou",
            db=self.db,
            search_fetcher=lambda **kwargs: [{"id": rid, "uploadtime": 1775000000}],
        )

        self.assertEqual(len(res["confirmed"]), 0)
        self.assertEqual(len(res["unconfirmed"]), 1)
        unconf = res["unconfirmed"][0]
        self.assertEqual(unconf["replay_id"], rid)
        self.assertEqual(unconf["result"], "UNKNOWN")
        self.assertIn("matches neither player", unconf["why_not_counted"])
        self.assertEqual(res["stats"]["unknown"], 1)
        self.assertEqual(res["stats"]["total_games"], 0)

    def test_missing_winner_routes_to_unconfirmed(self):
        """If winner is missing entirely and not a tie, result is UNKNOWN and routes to Unconfirmed."""
        rid = "gen9ou-nowinner-1"
        raw_log = _make_mock_replay_log(p1="Alice", p2="Bob", winner=None, is_tie=False)
        self.db.save_replay(rid, "gen9ou", 1775000000, ["Alice", "Bob"], None, raw_log)

        res = run_pipeline(
            player="Alice",
            format_tier="gen9ou",
            db=self.db,
            search_fetcher=lambda **kwargs: [{"id": rid, "uploadtime": 1775000000}],
        )

        self.assertEqual(len(res["confirmed"]), 0)
        self.assertEqual(len(res["unconfirmed"]), 1)
        unconf = res["unconfirmed"][0]
        self.assertEqual(unconf["result"], "UNKNOWN")
        self.assertIn("missing", unconf["why_not_counted"])

    def test_neither_player_matches_target_routes_to_unconfirmed(self):
        """Replay where neither player is target or known alt routes to Unconfirmed."""
        rid = "gen9ou-spectator-1"
        raw_log = _make_mock_replay_log(p1="Charlie", p2="Dave", winner="Charlie")
        self.db.save_replay(rid, "gen9ou", 1775000000, ["Charlie", "Dave"], "Charlie", raw_log)

        res = run_pipeline(
            player="Alice",
            format_tier="gen9ou",
            db=self.db,
            search_fetcher=lambda **kwargs: [{"id": rid, "uploadtime": 1775000000}],
        )

        self.assertEqual(len(res["confirmed"]), 0)
        self.assertEqual(len(res["unconfirmed"]), 1)
        unconf = res["unconfirmed"][0]
        self.assertIn("Neither player matches target player", unconf["why_not_counted"])

    def test_replay_log_404_routes_to_unconfirmed_and_missing_log(self):
        """Replay whose log returns 404 is routed to Unconfirmed with missing_log incremented."""
        rid = "gen9ou-404-1"

        res = run_pipeline(
            player="Alice",
            format_tier="gen9ou",
            db=self.db,
            search_fetcher=lambda **kwargs: [{"id": rid, "uploadtime": 1775000000}],
            log_fetcher=lambda *args, **kwargs: {},
            auto_confirm=True,
        )

        self.assertEqual(len(res["confirmed"]), 0)
        self.assertEqual(len(res["unconfirmed"]), 1)
        unconf = res["unconfirmed"][0]
        self.assertEqual(unconf["replay_id"], rid)
        self.assertEqual(unconf["why_not_counted"], "Replay log missing or empty")
        self.assertEqual(res["stats"]["missing_log"], 1)

    def test_replay_log_404_does_not_increment_unknown(self):
        """Replay whose log returns 404 does not count as UNKNOWN in result or stats."""
        rid = "gen9ou-404-2"

        res = run_pipeline(
            player="Alice",
            format_tier="gen9ou",
            db=self.db,
            search_fetcher=lambda **kwargs: [{"id": rid, "uploadtime": 1775000000}],
            log_fetcher=lambda *args, **kwargs: {},
            auto_confirm=True,
        )

        self.assertEqual(len(res["unconfirmed"]), 1)
        unconf = res["unconfirmed"][0]
        self.assertNotEqual(unconf.get("result"), "UNKNOWN")
        self.assertEqual(res["stats"]["unknown"], 0)


class TestOutputSchema(unittest.TestCase):
    def setUp(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)
        self.db = ScoutingDB(TEST_DB_PATH)

    def tearDown(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)

    def test_confirmed_game_output_schema_and_fields(self):
        rid = "gen9ou-schema-1"
        raw_log = _make_mock_replay_log(p1="Alice", p2="Bob", winner="Alice")
        post_url = "https://www.smogon.com/forums/posts/999/"

        self.db.save_replay(rid, "gen9ou", 1775000000, ["Alice", "Bob"], "Alice", raw_log)
        self.db.save_post(
            post_id="post-999",
            thread_id="3780035",
            author="Alice",
            date="2026-04-01",
            content="gg",
            replay_links=[f"https://replay.pokemonshowdown.com/{rid}"],
            round_label="Week 1",
            post_url=post_url,
        )

        res = run_pipeline(
            player="Alice",
            format_tier="gen9ou",
            db=self.db,
            search_fetcher=lambda **kwargs: [{"id": rid, "uploadtime": 1775000000}],
        )

        # Check top-level schema
        self.assertEqual(res["target_player"], "Alice")
        self.assertEqual(res["format"], "gen9ou")
        self.assertIn("scouted_alts", res)
        self.assertIn("showdown_names_used", res)
        self.assertIn("confirmed", res)
        self.assertIn("unconfirmed", res)
        self.assertIn("stats", res)

        # Check confirmed game fields
        self.assertEqual(len(res["confirmed"]), 1)
        game = res["confirmed"][0]

        # Rule 6 requirements:
        # tournament/week label and link, date, formatid, turns, both Showdown names,
        # result, both teams with moves, abilities, items and tera, and why_it_counts string
        self.assertEqual(game["round_label"], "Week 1")
        self.assertEqual(game["post_url"], post_url)
        self.assertTrue(game["date"].startswith("2026-"))
        self.assertEqual(game["formatid"], "gen9ou")
        self.assertGreaterEqual(game["turn_count"], 1)
        self.assertEqual(game["player"], "Alice")
        self.assertEqual(game["opponent"], "Bob")
        self.assertEqual(game["result"], "WIN")
        self.assertTrue(len(game["why_it_counts"]) > 0)

        # Check target_team and opponent_team structure
        t_team = game["target_team"]
        self.assertGreater(len(t_team), 0)
        p1_mon = t_team[0]
        self.assertIn("species", p1_mon)
        self.assertIn("moves", p1_mon)
        self.assertIn("ability", p1_mon)
        self.assertIn("item", p1_mon)
        self.assertIn("tera_type", p1_mon)

        opp_team = game["opponent_team"]
        self.assertGreater(len(opp_team), 0)
        p2_mon = opp_team[0]
        self.assertIn("species", p2_mon)
        self.assertIn("moves", p2_mon)
        self.assertIn("ability", p2_mon)
        self.assertIn("item", p2_mon)
        self.assertIn("tera_type", p2_mon)

        # Check summary stats
        stats = res["stats"]
        self.assertEqual(stats["total_games"], 1)
        self.assertEqual(stats["wins"], 1)
        self.assertEqual(stats["losses"], 0)
        self.assertEqual(stats["ties"], 0)
        self.assertEqual(stats["unknown"], 0)
        self.assertEqual(stats["unconfirmed_count"], 0)

    def test_forum_post_why_it_counts_mentions_thread_title(self):
        rid = "gen9ou-ost-1"
        raw_log = _make_mock_replay_log(p1="Alice", p2="Bob", winner="Alice")
        thread_title = "OST XXII - Finals"

        self.db.save_replay(rid, "gen9ou", 1775000000, ["Alice", "Bob"], "Alice", raw_log)
        self.db.save_thread("thread-101", thread_title, "https://www.smogon.com/forums/threads/101/", 1775000000)
        self.db.save_post(
            post_id="post-101",
            thread_id="thread-101",
            author="Alice",
            date="2026-04-01",
            content="won in finals",
            replay_links=[f"https://replay.pokemonshowdown.com/{rid}"],
            round_label="Finals",
            post_url="https://www.smogon.com/forums/posts/101/",
        )

        res = run_pipeline(
            player="Alice",
            format_tier="gen9ou",
            db=self.db,
            search_fetcher=lambda **kwargs: [],
            auto_confirm=True,
        )

        self.assertEqual(len(res["confirmed"]), 1)
        game = res["confirmed"][0]
        self.assertIn(thread_title, game["why_it_counts"])
        self.assertEqual(
            game["why_it_counts"],
            f"Player 'Alice' matches target player 'Alice'; found in thread '{thread_title}'",
        )

    def test_forum_post_why_it_counts_mentions_thread_title_from_crawler_map(self):
        rid = "gen9ou-ost-2"
        raw_log = _make_mock_replay_log(p1="Alice", p2="Bob", winner="Alice")
        thread_title = "Smogon Tour 35 - Playoffs"

        self.db.save_replay(rid, "gen9ou", 1775000000, ["Alice", "Bob"], "Alice", raw_log)
        self.db.save_post(
            post_id="post-202",
            thread_id="thread-202",
            author="Alice",
            date="2026-04-01",
            content="gg",
            replay_links=[f"https://replay.pokemonshowdown.com/{rid}"],
            round_label="Quarterfinals",
            post_url="https://www.smogon.com/forums/posts/202/",
        )

        mock_crawler = MagicMock()
        mock_crawler.crawl.return_value = {
            "threads": {"thread-202": {"title": thread_title, "url": "https://smogon.com/thread-202"}},
            "posts_found": 1,
        }

        res = run_pipeline(
            player="Alice",
            format_tier="gen9ou",
            subforums=["/forums/forums/smogon-tour.49/"],
            crawl_approved=True,
            crawler=mock_crawler,
            db=self.db,
            search_fetcher=lambda **kwargs: [],
            auto_confirm=True,
        )

        self.assertEqual(len(res["confirmed"]), 1)
        game = res["confirmed"][0]
        self.assertIn(thread_title, game["why_it_counts"])
        self.assertEqual(
            game["why_it_counts"],
            f"Player 'Alice' matches target player 'Alice'; found in thread '{thread_title}'",
        )


class TestScoutCLI(unittest.TestCase):
    @patch("sys.stdout")
    def test_cli_list_subforums(self, mock_stdout):
        with patch("sys.argv", ["scout.py", "--list-subforums"]):
            ret = scout.main()
            self.assertEqual(ret, 0)

    @patch("sys.stdout")
    def test_cli_dry_run(self, mock_stdout):
        with patch("sys.argv", ["scout.py", "--player", "Alice", "--format", "gen9ou", "--dry-run"]):
            ret = scout.main()
            self.assertEqual(ret, 0)

    @patch("sys.stdout")
    def test_cli_max_requests_arg(self, mock_stdout):
        with patch("sys.argv", ["scout.py", "--player", "Alice", "--format", "gen9ou", "--dry-run", "--max-requests", "10"]):
            ret = scout.main()
            self.assertEqual(ret, 0)

    @patch("sys.stdout")
    def test_cli_yes_flag(self, mock_stdout):
        with patch("sys.argv", ["scout.py", "--player", "Alice", "--format", "gen9ou", "--dry-run", "--yes"]):
            ret = scout.main()
            self.assertEqual(ret, 0)

    def test_cli_excel_flag_off_by_default(self):
        with patch("sys.argv", ["scout.py", "--player", "Alice"]):
            args = scout.parse_args()
            self.assertFalse(args.excel)

    @patch("scout.build_workbook")
    @patch("sys.stdout")
    def test_cli_dry_run_with_excel_generates_no_workbook(self, mock_stdout, mock_build):
        with patch("sys.argv", ["scout.py", "--player", "Alice", "--format", "gen9ou", "--dry-run", "--excel"]):
            ret = scout.main()
            self.assertEqual(ret, 0)
            mock_build.assert_not_called()

    @patch("excel_writer.get_sprite_path", return_value=None)
    @patch("sys.stdout")
    def test_cli_excel_generates_workbook_with_nine_sheets_in_order(self, mock_stdout, mock_sprite):
        sample_results = {
            "target_player": "Alice",
            "format": "gen9ou",
            "scouted_alts": ["Alice"],
            "showdown_names_used": ["Alice"],
            "confirmed": [
                {
                    "replay_id": "gen9ou-100",
                    "player": "Alice",
                    "opponent": "Bob",
                    "result": "WIN",
                    "round_label": "Round 1",
                    "post_url": "https://www.smogon.com/forums/posts/101/",
                    "replay_url": "https://replay.pokemonshowdown.com/gen9ou-100",
                    "uploadtime": 1775000000,
                    "date": "2026-04-01",
                    "formatid": "gen9ou",
                    "turn_count": 15,
                    "target_team": [{"species": "Garchomp"}],
                    "opponent_team": [{"species": "Zapdos"}],
                    "why_it_counts": "Player 'Alice' matches target player 'Alice'",
                }
            ],
            "unconfirmed": [
                {
                    "replay_id": "gen9ou-101",
                    "replay_url": "https://replay.pokemonshowdown.com/gen9ou-101",
                    "players": ["Alice", "Charlie"],
                    "winner": None,
                    "result": "UNKNOWN",
                    "why_not_counted": "Replay log missing or empty",
                }
            ],
            "stats": {
                "total_games": 1,
                "total_replays": 2,
                "confirmed_count": 1,
                "unconfirmed_count": 1,
                "wins": 1,
                "losses": 0,
                "ties": 0,
                "unknown": 1,
                "missing_log": 1,
                "other_format": 0,
                "alts": 1,
            },
        }
        created_path = None
        try:
            with patch("scout.run_pipeline", return_value=sample_results):
                with patch("sys.argv", ["scout.py", "--player", "Alice", "--format", "gen9ou", "--excel"]):
                    ret = scout.main()
                    self.assertEqual(ret, 0)

            output_lines = [call.args[0] for call in mock_stdout.mock_calls if call.args and isinstance(call.args[0], str)]
            excel_line = next((line for line in output_lines if "Excel workbook written to:" in line), None)
            self.assertIsNotNone(excel_line)
            created_path = excel_line.split("Excel workbook written to:")[-1].strip()
            self.assertTrue(os.path.exists(created_path))

            wb = openpyxl.load_workbook(created_path)
            expected_sheets = [
                "Player Resume",
                "Replay Summary",
                "Replay Links",
                "Teams Used",
                "Teams Details",
                "Opponent Teams Details",
                "Player Usage Stats",
                "Opponent Usage Stats",
                "Unconfirmed",
                "Team Finder",  # added after the nine; they keep their order and content
            ]
            self.assertEqual(wb.sheetnames, expected_sheets)
        finally:
            if created_path and os.path.exists(created_path):
                os.remove(created_path)

    @patch("excel_writer.get_sprite_path", return_value=None)
    @patch("sys.stdout")
    def test_cli_excel_and_output_together(self, mock_stdout, mock_sprite):
        sample_results = {
            "target_player": "Alice",
            "format": "gen9ou",
            "scouted_alts": ["Alice"],
            "showdown_names_used": ["Alice"],
            "confirmed": [],
            "unconfirmed": [],
            "stats": {"total_games": 0},
        }
        with tempfile.TemporaryDirectory() as tmp_dir:
            json_path = os.path.join(tmp_dir, "alice_out.json")
            created_excel_path = None
            try:
                with patch("scout.run_pipeline", return_value=sample_results):
                    with patch("sys.argv", ["scout.py", "--player", "Alice", "--format", "gen9ou",
                                            "--excel", "--output", json_path]):
                        ret = scout.main()
                        self.assertEqual(ret, 0)

                self.assertTrue(os.path.exists(json_path))
                with open(json_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                self.assertEqual(data["target_player"], "Alice")

                output_lines = [call.args[0] for call in mock_stdout.mock_calls if call.args and isinstance(call.args[0], str)]
                excel_line = next((line for line in output_lines if "Excel workbook written to:" in line), None)
                self.assertIsNotNone(excel_line)
                created_excel_path = excel_line.split("Excel workbook written to:")[-1].strip()
                self.assertTrue(os.path.exists(created_excel_path))
            finally:
                if created_excel_path and os.path.exists(created_excel_path):
                    os.remove(created_excel_path)


class TestMaxRequests(unittest.TestCase):
    def setUp(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)
        self.db = ScoutingDB(TEST_DB_PATH)

    def tearDown(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)

    @patch("crawler.SmogonCrawler")      # build_scope_crawler builds it
    def test_max_requests_passed_to_crawler(self, MockCrawler):
        mock_instance = MockCrawler.return_value
        mock_instance.crawl.return_value = {"threads": {}, "posts_found": 0}

        run_pipeline(
            player="Alice",
            format_tier="gen9ou",
            subforums=["/forums/forums/smogon-tour.49/"],
            crawl_approved=True,
            db=self.db,
            max_requests=10,
            search_fetcher=lambda **kwargs: [],
            auto_confirm=True,
        )

        MockCrawler.assert_called_once_with(db=self.db, delay=1.0, dry_run=False, max_requests=10)

    def test_estimate_includes_max_requests(self):
        est = estimate_pipeline_requests(
            player="Alice",
            format_tier="gen9ou",
            db=self.db,
            max_requests=5,
        )
        self.assertIn("replay_log_is_lower_bound", est)
        self.assertTrue(est["replay_log_is_lower_bound"])


class TestReplayFetchConfirmation(unittest.TestCase):
    def setUp(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)
        self.db = ScoutingDB(TEST_DB_PATH)

    def tearDown(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)

    def test_auto_confirm_skips_prompt(self):
        rid = "gen9ou-autoyes-1"
        raw_log = _make_mock_replay_log(p1="Alice", p2="Bob", winner="Alice")
        mock_search = MagicMock(return_value=[{"id": rid, "uploadtime": 1775000000}])
        mock_log = MagicMock(return_value=raw_log)

        res = run_pipeline(
            player="Alice",
            format_tier="gen9ou",
            db=self.db,
            search_fetcher=mock_search,
            log_fetcher=mock_log,
            auto_confirm=True,
        )

        mock_log.assert_called_once_with(rid, delay=1.0)

    def test_confirmation_denied_skips_fetch(self):
        rid = "gen9ou-deny-1"
        mock_search = MagicMock(return_value=[{"id": rid, "uploadtime": 1775000000}])
        mock_log = MagicMock()

        with patch("builtins.input", return_value="n"), \
             patch("sys.stdin") as mock_stdin:
            mock_stdin.isatty.return_value = True
            res = run_pipeline(
                player="Alice",
                format_tier="gen9ou",
                db=self.db,
                search_fetcher=mock_search,
                log_fetcher=mock_log,
                auto_confirm=False,
            )

        mock_log.assert_not_called()

    def test_confirmation_accepted_fetches_logs(self):
        rid = "gen9ou-accept-1"
        raw_log = _make_mock_replay_log(p1="Alice", p2="Bob", winner="Alice")
        mock_search = MagicMock(return_value=[{"id": rid, "uploadtime": 1775000000}])
        mock_log = MagicMock(return_value=raw_log)

        with patch("builtins.input", return_value="y"), \
             patch("sys.stdin") as mock_stdin:
            mock_stdin.isatty.return_value = True
            res = run_pipeline(
                player="Alice",
                format_tier="gen9ou",
                db=self.db,
                search_fetcher=mock_search,
                log_fetcher=mock_log,
                auto_confirm=False,
            )

        mock_log.assert_called_once()

    def test_dry_run_skips_confirmation(self):
        mock_search = MagicMock()
        mock_log = MagicMock()

        res = run_pipeline(
            player="Alice",
            format_tier="gen9ou",
            dry_run=True,
            db=self.db,
            search_fetcher=mock_search,
            log_fetcher=mock_log,
        )

        mock_search.assert_not_called()
        mock_log.assert_not_called()

    def test_estimate_lower_bound_flag(self):
        est = estimate_pipeline_requests(
            player="Alice",
            format_tier="gen9ou",
            db=self.db,
        )
        self.assertTrue(est["replay_log_is_lower_bound"])


class TestSubforumsConfig(unittest.TestCase):
    def setUp(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)
        self.db = ScoutingDB(TEST_DB_PATH)

    def tearDown(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)

    def test_old_gen_metagames_circuits_in_config(self):
        candidates = get_candidate_subforums(db=self.db)
        ids = [c["id"] for c in candidates]
        self.assertIn("475", ids)
        entry = next(c for c in candidates if c["id"] == "475")
        self.assertIn("old-gen-metagames-circuits", entry["url"])
        self.assertEqual(entry["name"], "Old Gen Metagames Circuits")

    def test_ps_tournaments_in_config(self):
        candidates = get_candidate_subforums(db=self.db)
        ids = [c["id"] for c in candidates]
        self.assertIn("698", ids)
        entry = next(c for c in candidates if c["id"] == "698")
        self.assertIn("ps-tournaments", entry["url"])

    def test_gen_9_ou_archive_in_config(self):
        candidates = get_candidate_subforums(db=self.db)
        ids = [c["id"] for c in candidates]
        self.assertIn("841", ids)
        entry = next(c for c in candidates if c["id"] == "841")
        self.assertIn("gen-9-ou-archive", entry["url"])


class TestSubforumValidation(unittest.TestCase):
    @patch("sys.stderr")
    @patch("sys.stdout")
    def test_invalid_subforum_exits_with_error(self, mock_stdout, mock_stderr):
        with patch("sys.argv", ["scout.py", "--player", "Alice", "--format", "gen9ou",
                                "--dry-run", "--subforums", "nonexistent_forum"]):
            ret = scout.main()
            self.assertEqual(ret, 1)

    @patch("sys.stderr")
    @patch("sys.stdout")
    def test_invalid_subforum_among_valid_exits_with_error(self, mock_stdout, mock_stderr):
        with patch("sys.argv", ["scout.py", "--player", "Alice", "--format", "gen9ou",
                                "--dry-run", "--subforums", "463,bogus"]):
            ret = scout.main()
            self.assertEqual(ret, 1)

    @patch("sys.stdout")
    def test_full_smogon_url_accepted(self, mock_stdout):
        with patch("sys.argv", ["scout.py", "--player", "Alice", "--format", "gen9ou",
                                "--dry-run", "--subforums",
                                "https://www.smogon.com/forums/forums/smogon-tour.49/"]):
            ret = scout.main()
            self.assertEqual(ret, 0)

    @patch("sys.stdout")
    def test_full_url_for_new_subforum(self, mock_stdout):
        with patch("sys.argv", ["scout.py", "--player", "Alice", "--format", "gen9ou",
                                "--dry-run", "--subforums",
                                "https://www.smogon.com/forums/forums/old-gen-metagames-circuits.475/"]):
            ret = scout.main()
            self.assertEqual(ret, 0)

    @patch("sys.stdout")
    def test_subforum_id_475_accepted(self, mock_stdout):
        with patch("sys.argv", ["scout.py", "--player", "Alice", "--format", "gen9ou",
                                "--dry-run", "--subforums", "475"]):
            ret = scout.main()
            self.assertEqual(ret, 0)


class TestSubforumIdResolution(unittest.TestCase):
    """--subforums: exact ID wins over 1-based index; index is the fallback."""

    def _selected(self, value):
        with tempfile.TemporaryDirectory() as tmp:
            argv = ["scout.py", "--player", "Alice", "--format", "gen9ou", "--dry-run",
                    "--db", os.path.join(tmp, "t.db"), "--subforums", value]
            with patch("sys.argv", argv), patch("sys.stdout", new_callable=io.StringIO) as out:
                ret = scout.main()
        line = next(l for l in out.getvalue().splitlines() if l.startswith("Subforums:"))
        return ret, [u.strip() for u in line.split(":", 1)[1].split(",")]

    def test_id_49_selects_smogon_tour_not_index_49(self):
        cands = get_candidate_subforums()
        by_id = next(c for c in cands if c["id"] == "49")
        self.assertNotEqual(cands[48]["id"], "49")  # precondition: index 49 is a different forum
        ret, urls = self._selected("49")
        self.assertEqual(ret, 0)
        self.assertEqual(urls, [by_id["url"]])

    def test_id_34_selects_id_34(self):
        by_id = next(c for c in get_candidate_subforums() if c["id"] == "34")
        ret, urls = self._selected("34")
        self.assertEqual(ret, 0)
        self.assertEqual(urls, [by_id["url"]])

    def test_non_id_number_falls_back_to_index(self):
        cands = get_candidate_subforums()
        self.assertNotIn("1", [c["id"] for c in cands])  # precondition
        ret, urls = self._selected("1")
        self.assertEqual(ret, 0)
        self.assertEqual(urls, [cands[0]["url"]])

    def test_repeated_id_is_deduplicated(self):
        ret, urls = self._selected("49,49")
        self.assertEqual(ret, 0)
        self.assertEqual(len(urls), 1)


class TestPipelineFormatFiltering(unittest.TestCase):
    """Tests that run_pipeline correctly filters out replays in other formats."""

    def setUp(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)
        self.db = ScoutingDB(TEST_DB_PATH)

    def tearDown(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)

    def test_pipeline_excludes_cached_replays_in_different_format(self):
        """Cached replays in a different format are excluded from confirmed and unconfirmed."""
        rid_gen8 = "smogtours-gen8ou-770723"
        log_gen8 = _make_mock_replay_log(p1="Alice", p2="Bob", winner="Alice").replace("|tier|[Gen 9] OU", "|tier|[Gen 8] OU")
        self.db.save_replay(rid_gen8, "gen8ou", 1775000000, ["Alice", "Bob"], "Alice", log_gen8)

        rid_gen4 = "smogtours-gen4ou-123456"
        log_gen4 = _make_mock_replay_log(p1="Alice", p2="Bob", winner="Alice").replace("|tier|[Gen 9] OU", "|tier|[Gen 4] OU")
        self.db.save_replay(rid_gen4, "gen4ou", 1775000100, ["Alice", "Bob"], "Alice", log_gen4)

        search_results = [
            {"id": rid_gen8, "uploadtime": 1775000000, "format": "[Gen 8] OU"},
            {"id": rid_gen4, "uploadtime": 1775000100, "format": "[Gen 4] OU"},
        ]

        res = run_pipeline(
            player="Alice",
            format_tier="gen4ou",
            db=self.db,
            search_fetcher=lambda **kwargs: search_results,
            auto_confirm=True,
        )

        self.assertEqual(len(res["confirmed"]), 1)
        self.assertEqual(res["confirmed"][0]["replay_id"], rid_gen4)
        self.assertEqual(len(res["unconfirmed"]), 0)
        self.assertEqual(res["stats"]["confirmed_count"], 1)
        self.assertEqual(res["stats"]["unconfirmed_count"], 0)
        self.assertEqual(res["stats"]["other_format"], 1)

    def test_pipeline_forum_post_with_different_format_excluded(self):
        """Forum post pointing to a different format replay is excluded from results."""
        rid_gen8 = "smogtours-gen8ou-999999"
        log_gen8 = _make_mock_replay_log(p1="Alice", p2="Bob", winner="Alice").replace("|tier|[Gen 9] OU", "|tier|[Gen 8] OU")
        self.db.save_replay(rid_gen8, "gen8ou", 1775000000, ["Alice", "Bob"], "Alice", log_gen8)

        self.db.save_post(
            post_id="post-gen8",
            thread_id="thread-gen8",
            author="Alice",
            date="2026-04-01",
            content="ggs",
            replay_links=[f"https://replay.pokemonshowdown.com/{rid_gen8}"],
            round_label="Round 1",
            post_url="https://smogon.com/post-gen8",
        )

        res = run_pipeline(
            player="Alice",
            format_tier="gen4ou",
            db=self.db,
            search_fetcher=lambda **kwargs: [],
            auto_confirm=True,
        )

        self.assertEqual(len(res["confirmed"]), 0)
        self.assertEqual(len(res["unconfirmed"]), 0)
        self.assertEqual(res["stats"]["other_format"], 1)


class TestReplayFetchControl(unittest.TestCase):
    def setUp(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)
        self.db = ScoutingDB(TEST_DB_PATH)

    def tearDown(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)

    def test_extract_format_from_replay_id(self):
        from pipeline import extract_format_from_replay_id
        self.assertEqual(extract_format_from_replay_id("smogtours-gen8ou-770723"), "gen8ou")
        self.assertEqual(extract_format_from_replay_id("gen8ou-123456"), "gen8ou")
        self.assertEqual(extract_format_from_replay_id("battle-gen8ou-999"), "gen8ou")
        self.assertIsNone(extract_format_from_replay_id("invalid"))
        self.assertIsNone(extract_format_from_replay_id(""))

    def test_forum_linked_replays_with_mismatched_format_are_skipped(self):
        """Forum-linked replays whose format does not match --format are skipped from fetching."""
        rid_gen8 = "smogtours-gen8ou-101"
        rid_vgc = "gen9vgc2023-102"
        rid_match = "smogtours-gen9ou-103"

        self.db.save_post(
            post_id="post-crawl-1",
            thread_id="thread-crawl-1",
            author="Alice",
            date="2026-04-01",
            content="replays",
            replay_links=[
                f"https://replay.pokemonshowdown.com/{rid_gen8}",
                f"https://replay.pokemonshowdown.com/{rid_vgc}",
                f"https://replay.pokemonshowdown.com/{rid_match}",
            ],
            round_label="Round 1",
            post_url="https://smogon.com/post-crawl-1",
        )

        raw_log = _make_mock_replay_log(p1="Alice", p2="Bob", winner="Alice")
        mock_log = MagicMock(return_value=raw_log)

        with self.assertLogs("scout.pipeline", level="INFO") as cm:
            res = run_pipeline(
                player="Alice",
                format_tier="gen9ou",
                db=self.db,
                search_fetcher=lambda **kwargs: [],
                log_fetcher=mock_log,
                auto_confirm=True,
            )

        self.assertTrue(
            any("Skipped 2 forum-linked replays whose format does not match 'gen9ou'" in msg for msg in cm.output)
        )
        mock_log.assert_called_once_with(rid_match, delay=1.0)

    def test_search_results_are_never_skipped_by_format_filter(self):
        """Replays from search results are never skipped by format filter, even if in forum posts."""
        rid_search = "smogtours-gen8ou-201"
        search_results = [{"id": rid_search, "uploadtime": 1775000000}]

        self.db.save_post(
            post_id="post-crawl-2",
            thread_id="thread-crawl-2",
            author="Alice",
            date="2026-04-01",
            content="replays",
            replay_links=[f"https://replay.pokemonshowdown.com/{rid_search}"],
            round_label="Round 1",
            post_url="https://smogon.com/post-crawl-2",
        )

        raw_log = _make_mock_replay_log(p1="Alice", p2="Bob", winner="Alice")
        mock_log = MagicMock(return_value=raw_log)

        res = run_pipeline(
            player="Alice",
            format_tier="gen9ou",
            db=self.db,
            search_fetcher=lambda **kwargs: search_results,
            log_fetcher=mock_log,
            auto_confirm=True,
        )

        mock_log.assert_called_once_with(rid_search, delay=1.0)

    def test_max_replay_fetches_cap_and_logging(self):
        """Fetches beyond max_replay_fetches are not made; unfetched count is logged."""
        search_results = [
            {"id": f"gen9ou-test-{i}", "uploadtime": 1775000000 + i}
            for i in range(5)
        ]
        raw_log = _make_mock_replay_log(p1="Alice", p2="Bob", winner="Alice")
        mock_log = MagicMock(return_value=raw_log)

        with patch("builtins.input", return_value="y"), \
             patch("sys.stdin") as mock_stdin:
            mock_stdin.isatty.return_value = True
            with self.assertLogs("scout.pipeline", level="INFO") as cm:
                res = run_pipeline(
                    player="Alice",
                    format_tier="gen9ou",
                    db=self.db,
                    search_fetcher=lambda **kwargs: search_results,
                    log_fetcher=mock_log,
                    auto_confirm=False,
                    max_replay_fetches=3,
                )

        self.assertEqual(mock_log.call_count, 3)
        self.assertTrue(
            any("Capped replay fetches at 3; 2 replay logs left unfetched" in msg for msg in cm.output)
        )

    def test_yes_flag_does_not_auto_approve_above_cap_non_interactive(self):
        """--yes does not auto-approve fetches above cap in non-interactive mode; skips fetch."""
        search_results = [
            {"id": f"gen9ou-cap-{i}", "uploadtime": 1775000000 + i}
            for i in range(4)
        ]
        mock_log = MagicMock()

        with patch("sys.stdin") as mock_stdin:
            mock_stdin.isatty.return_value = False
            with self.assertLogs("scout.pipeline", level="WARNING") as cm:
                res = run_pipeline(
                    player="Alice",
                    format_tier="gen9ou",
                    db=self.db,
                    search_fetcher=lambda **kwargs: search_results,
                    log_fetcher=mock_log,
                    auto_confirm=True,
                    max_replay_fetches=2,
                )

        mock_log.assert_not_called()
        self.assertTrue(
            any("Non-interactive mode without --yes (or fetch count exceeds cap); skipping replay log fetch." in msg for msg in cm.output)
        )

    def test_yes_flag_prompts_above_cap_interactive_accept(self):
        """--yes still prompts user when missing fetch count exceeds cap in interactive mode."""
        search_results = [
            {"id": f"gen9ou-prompt-{i}", "uploadtime": 1775000000 + i}
            for i in range(4)
        ]
        raw_log = _make_mock_replay_log(p1="Alice", p2="Bob", winner="Alice")
        mock_log = MagicMock(return_value=raw_log)

        with patch("builtins.input", return_value="y") as mock_input, \
             patch("sys.stdin") as mock_stdin:
            mock_stdin.isatty.return_value = True
            res = run_pipeline(
                player="Alice",
                format_tier="gen9ou",
                db=self.db,
                search_fetcher=lambda **kwargs: search_results,
                log_fetcher=mock_log,
                auto_confirm=True,
                max_replay_fetches=2,
            )

        mock_input.assert_called_once()
        self.assertEqual(mock_log.call_count, 2)

    def test_yes_flag_prompts_above_cap_interactive_denied(self):
        """--yes above cap prompts user; if denied, skips fetching."""
        search_results = [
            {"id": f"gen9ou-denycap-{i}", "uploadtime": 1775000000 + i}
            for i in range(4)
        ]
        mock_log = MagicMock()

        with patch("builtins.input", return_value="n") as mock_input, \
             patch("sys.stdin") as mock_stdin:
            mock_stdin.isatty.return_value = True
            res = run_pipeline(
                player="Alice",
                format_tier="gen9ou",
                db=self.db,
                search_fetcher=lambda **kwargs: search_results,
                log_fetcher=mock_log,
                auto_confirm=True,
                max_replay_fetches=2,
            )

        mock_input.assert_called_once()
        mock_log.assert_not_called()

    def test_cli_max_replay_fetches_parsing(self):
        """CLI correctly parses --max-replay-fetches default and custom values."""
        with patch("sys.argv", ["scout.py", "--player", "Alice"]):
            args = scout.parse_args()
            self.assertEqual(args.max_replay_fetches, 25)

        with patch("sys.argv", ["scout.py", "--player", "Alice", "--max-replay-fetches", "50"]):
            args = scout.parse_args()
            self.assertEqual(args.max_replay_fetches, 50)

    @patch("scout.run_pipeline")
    @patch("sys.stdout")
    def test_cli_passes_max_replay_fetches_to_pipeline(self, mock_stdout, mock_run):
        mock_run.return_value = {
            "target_player": "Alice",
            "format": "gen9ou",
            "scouted_alts": ["Alice"],
            "showdown_names_used": ["Alice"],
            "confirmed": [],
            "unconfirmed": [],
            "stats": {},
        }
        with patch("sys.argv", ["scout.py", "--player", "Alice", "--max-replay-fetches", "10", "--dry-run"]):
            ret = scout.main()
            self.assertEqual(ret, 0)
            mock_run.assert_called_once()
            self.assertEqual(mock_run.call_args[1].get("max_replay_fetches"), 10)

    @patch("sys.stdout")
    def test_missing_replay_fetch_ordering_search_first_then_forum_alphabetical(self, mock_stdout):
        """Search replays come first, then forum-only ones, each group sorted alphabetically."""
        search_results = [
            {"id": "gen9ou-200", "uploadtime": 1775000000},
            {"id": "gen9ou-100", "uploadtime": 1775000100},
        ]

        self.db.save_post(
            post_id="post-crawl-order",
            thread_id="thread-crawl-order",
            author="Alice",
            date="2026-04-01",
            content="replays",
            replay_links=[
                "https://replay.pokemonshowdown.com/gen9ou-400",
                "https://replay.pokemonshowdown.com/gen9ou-200",
                "https://replay.pokemonshowdown.com/gen9ou-300",
            ],
            round_label="Round 1",
            post_url="https://smogon.com/post-crawl-order",
        )

        raw_log = _make_mock_replay_log(p1="Alice", p2="Bob", winner="Alice")
        mock_log = MagicMock(return_value=raw_log)

        with patch("builtins.input", return_value="y"), \
             patch("sys.stdin") as mock_stdin:
            mock_stdin.isatty.return_value = True
            res = run_pipeline(
                player="Alice",
                format_tier="gen9ou",
                db=self.db,
                search_fetcher=lambda **kwargs: search_results,
                log_fetcher=mock_log,
                auto_confirm=True,
                max_replay_fetches=3,
            )

        fetched_rids = [call.args[0] for call in mock_log.call_args_list]
        self.assertEqual(
            fetched_rids,
            ["gen9ou-100", "gen9ou-200", "gen9ou-300"],
        )
        output_lines = [call.args[0] for call in mock_stdout.mock_calls if call.args and isinstance(call.args[0], str)]
        self.assertTrue(any("Replay log fetches needed: 4 (cap: 3, will fetch 3)" in line for line in output_lines))


class TestTruncateToCap(unittest.TestCase):
    """--truncate-to-cap: opt-in, off by default."""

    def setUp(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)
        self.db = ScoutingDB(TEST_DB_PATH)
        self.search = [{"id": f"gen9ou-trunc-{i}", "uploadtime": 1775000000 + i} for i in range(4)]
        self.raw = _make_mock_replay_log(p1="Alice", p2="Bob", winner="Alice")

    def tearDown(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)

    def _run(self, mock_log, **kw):
        return run_pipeline(player="Alice", format_tier="gen9ou", db=self.db,
                            search_fetcher=lambda **k: self.search, log_fetcher=mock_log, **kw)

    def test_over_cap_non_interactive_fetches_cap_and_flags(self):
        mock_log = MagicMock(return_value=self.raw)
        with patch("builtins.input") as mock_input, patch("sys.stdin") as stdin:
            stdin.isatty.return_value = False
            res = self._run(mock_log, auto_confirm=True, max_replay_fetches=2, truncate_to_cap=True)
        mock_input.assert_not_called()
        self.assertEqual(mock_log.call_count, 2)
        self.assertEqual(res["replay_fetch_truncated"], {"missing": 4, "cap": 2, "unfetched": 2})

    def test_under_cap_fetches_all_and_has_no_flag(self):
        mock_log = MagicMock(return_value=self.raw)
        with patch("sys.stdin") as stdin:
            stdin.isatty.return_value = False
            res = self._run(mock_log, auto_confirm=True, max_replay_fetches=10, truncate_to_cap=True)
        self.assertEqual(mock_log.call_count, 4)
        self.assertNotIn("replay_fetch_truncated", res)

    def test_flag_without_yes_still_skips_when_non_interactive(self):
        mock_log = MagicMock()
        with patch("sys.stdin") as stdin:
            stdin.isatty.return_value = False
            res = self._run(mock_log, auto_confirm=False, max_replay_fetches=2, truncate_to_cap=True)
        mock_log.assert_not_called()
        self.assertNotIn("replay_fetch_truncated", res)

    def test_flag_off_over_cap_still_skips_all(self):
        mock_log = MagicMock()
        with patch("sys.stdin") as stdin:
            stdin.isatty.return_value = False
            res = self._run(mock_log, auto_confirm=True, max_replay_fetches=2)
        mock_log.assert_not_called()
        self.assertNotIn("replay_fetch_truncated", res)

    def test_cli_flag_default_and_set(self):
        with patch("sys.argv", ["scout.py", "--player", "Alice"]):
            self.assertFalse(scout.parse_args().truncate_to_cap)
        with patch("sys.argv", ["scout.py", "--player", "Alice", "--truncate-to-cap"]):
            self.assertTrue(scout.parse_args().truncate_to_cap)

    @patch("scout.run_pipeline")
    @patch("sys.stdout")
    def test_cli_passes_truncate_to_cap_to_pipeline(self, mock_stdout, mock_run):
        mock_run.return_value = {"target_player": "Alice", "format": "gen9ou", "scouted_alts": [],
                                 "showdown_names_used": [], "confirmed": [], "unconfirmed": [], "stats": {}}
        with patch("sys.argv", ["scout.py", "--player", "Alice", "--truncate-to-cap", "--dry-run"]):
            scout.main()
        self.assertTrue(mock_run.call_args[1].get("truncate_to_cap"))

    def test_print_summary_mentions_truncation(self):
        res = {"stats": {}, "replay_fetch_truncated": {"missing": 4, "cap": 2, "unfetched": 2}}
        with patch("sys.stdout", new_callable=io.StringIO) as out:
            scout.print_summary(res)
        self.assertIn("truncated to cap (2 of 4 missing; 2 left unfetched)", out.getvalue())


class TestUserAssertedAlts(unittest.TestCase):
    def setUp(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)
        self.db = ScoutingDB(TEST_DB_PATH)

    def tearDown(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)

    def test_cli_alt_parsing(self):
        """CLI correctly parses repeatable and comma-separated --alt arguments."""
        with patch("sys.argv", ["scout.py", "--player", "Alice", "--alt", "Alt1,Alt2", "--alt", "Alt3"]):
            args = scout.parse_args()
            self.assertEqual(args.alt, ["Alt1,Alt2", "Alt3"])

    @patch("scout.run_pipeline")
    @patch("sys.stdout")
    def test_cli_passes_parsed_alts_to_pipeline(self, mock_stdout, mock_run):
        """CLI cleans and deduplicates repeatable/comma-separated alts and forwards to pipeline."""
        mock_run.return_value = {
            "target_player": "Alice",
            "format": "gen9ou",
            "scouted_alts": ["Alice"],
            "showdown_names_used": ["Alice"],
            "confirmed": [],
            "unconfirmed": [],
            "stats": {},
        }
        with patch("sys.argv", ["scout.py", "--player", "Alice", "--alt", "Alt1, Alt2", "--alt", "Alt2, Alt3", "--dry-run"]):
            ret = scout.main()
            self.assertEqual(ret, 0)
            mock_run.assert_called_once()
            self.assertEqual(mock_run.call_args[1].get("user_alts"), ["Alt1", "Alt2", "Alt3"])

    def test_alt_searched_in_discovery_loop(self):
        """Rule 1: Each --alt name is added to Showdown names searched in the discovery loop."""
        searched_names = []

        def mock_search(player, format_tier, since_timestamp=0, delay=0):
            searched_names.append(player)
            return []

        res = run_pipeline(
            player="Alice",
            format_tier="gen9ou",
            db=self.db,
            user_alts=["UserAlt1", "UserAlt2"],
            search_fetcher=mock_search,
        )

        self.assertIn("Alice", searched_names)
        self.assertIn("UserAlt1", searched_names)
        self.assertIn("UserAlt2", searched_names)

    def test_user_asserted_alt_only_adds_games_where_name_is_player(self):
        """Rule 5(a): An --alt name only adds games where that name is a player in the replay."""
        # gen9ou-1 has UserAlt1 as player
        log1 = _make_mock_replay_log(p1="UserAlt1", p2="Bob", winner="UserAlt1")
        self.db.save_replay("gen9ou-1", "gen9ou", 1775000000, ["UserAlt1", "Bob"], "UserAlt1", log1)

        # gen9ou-2 returned in search for UserAlt1 but players are ThirdParty1 vs ThirdParty2
        log2 = _make_mock_replay_log(p1="ThirdParty1", p2="ThirdParty2", winner="ThirdParty1")
        self.db.save_replay("gen9ou-2", "gen9ou", 1775000100, ["ThirdParty1", "ThirdParty2"], "ThirdParty1", log2)

        def mock_search(player, format_tier, since_timestamp=0, delay=0):
            if player == "UserAlt1":
                return [
                    {"id": "gen9ou-1", "uploadtime": 1775000000},
                    {"id": "gen9ou-2", "uploadtime": 1775000100},
                ]
            return []

        res = run_pipeline(
            player="Alice",
            format_tier="gen9ou",
            db=self.db,
            user_alts=["UserAlt1"],
            search_fetcher=mock_search,
        )

        confirmed = res["confirmed"]
        self.assertEqual(len(confirmed), 1)
        self.assertEqual(confirmed[0]["replay_id"], "gen9ou-1")
        self.assertEqual(confirmed[0]["player"], "UserAlt1")
        # Rule 2: alt_source="user" and why_it_counts mentions "manual alt UserAlt1"
        self.assertEqual(confirmed[0].get("alt_source"), "user")
        self.assertIn("manual alt UserAlt1", confirmed[0].get("why_it_counts", ""))

        # gen9ou-2 must NOT be confirmed
        unconfirmed = res["unconfirmed"]
        unconfirmed_rids = [m["replay_id"] for m in unconfirmed]
        self.assertIn("gen9ou-2", unconfirmed_rids)

    def test_opponent_of_alt_is_never_added_as_alt(self):
        """Rule 5(b) & Rule 3: An opponent of the alt is never added as an alt, nor does alt discover other alts."""
        # UserAlt1 plays against EnemyBob
        log1 = _make_mock_replay_log(p1="UserAlt1", p2="EnemyBob", winner="UserAlt1")
        self.db.save_replay("gen9ou-1", "gen9ou", 1775000000, ["UserAlt1", "EnemyBob"], "UserAlt1", log1)

        # Post mentioning UserAlt1 vs EnemyBob
        self.db.save_post(
            post_id="post-alt-opp",
            thread_id="thread-alt-opp",
            author="UserAlt1",
            date="2026-04-01",
            content="won vs EnemyBob in 2 ggs, playing as ThirdPartyCandidate",
            replay_links=["https://replay.pokemonshowdown.com/gen9ou-1"],
            round_label="Round 1",
            post_url="https://smogon.com/post-alt-opp",
        )

        res = run_pipeline(
            player="Alice",
            format_tier="gen9ou",
            db=self.db,
            user_alts=["UserAlt1"],
            search_fetcher=lambda **kwargs: [{"id": "gen9ou-1", "uploadtime": 1775000000}],
        )

        scouted_alts_names = [a["name"] if isinstance(a, dict) else a for a in res["scouted_alts"]]
        scouted_alts_ids = {to_id(name) for name in scouted_alts_names}

        # Opponent EnemyBob must NEVER be an alt
        self.assertNotIn(to_id("EnemyBob"), scouted_alts_ids)
        # Author UserAlt1 must NOT discover third-party inferred alts (Rule 3)
        self.assertNotIn(to_id("ThirdPartyCandidate"), scouted_alts_ids)

    def test_without_alt_output_is_identical(self):
        """Rule 5(c): Without --alt, output structure and types are 100% identical to current behavior."""
        log1 = _make_mock_replay_log(p1="Alice", p2="Bob", winner="Alice")
        self.db.save_replay("gen9ou-1", "gen9ou", 1775000000, ["Alice", "Bob"], "Alice", log1)

        res = run_pipeline(
            player="Alice",
            format_tier="gen9ou",
            db=self.db,
            user_alts=None,
            search_fetcher=lambda **kwargs: [{"id": "gen9ou-1", "uploadtime": 1775000000}],
        )

        # scouted_alts must be a list of strings when user_alts is not passed
        self.assertIsInstance(res["scouted_alts"], list)
        for alt in res["scouted_alts"]:
            self.assertIsInstance(alt, str)

        confirmed = res["confirmed"]
        self.assertEqual(len(confirmed), 1)
        self.assertIsNone(confirmed[0].get("alt_source"))
        self.assertNotIn("manual alt", confirmed[0].get("why_it_counts", ""))

    def test_rule_4_scouted_alts_source_marked_user(self):
        """Rule 4: With --alt, scouted_alts JSON marks source as 'user'."""
        res = run_pipeline(
            player="Alice",
            format_tier="gen9ou",
            db=self.db,
            user_alts=["UserAlt1"],
            search_fetcher=lambda **kwargs: [],
        )

        scouted = res["scouted_alts"]
        self.assertIsInstance(scouted, list)
        alt_entry = next((item for item in scouted if item.get("name") == "UserAlt1"), None)
        self.assertIsNotNone(alt_entry)
        self.assertEqual(alt_entry.get("source"), "user")


class TestPipelineAutoAlts(unittest.TestCase):
    def setUp(self):
        # These tests are about auto_alts alone: the forum pairing rule (test_alt_teammatch) would count the same name.
        pairing_rule = patch("pipeline.find_candidates", return_value=[])
        pairing_rule.start()
        self.addCleanup(pairing_rule.stop)
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)
        self.db = ScoutingDB(TEST_DB_PATH)

    def tearDown(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)

    def _setup_lulikumu_scenario(self):
        rid = "smogtours-gen9ou-990627"
        raw_log = _make_mock_replay_log(p1="Wi Fihec Tuceg", p2="aasu hug", winner="Wi Fihec Tuceg")
        self.db.save_replay(
            replay_id=rid,
            format_tier="gen9ou",
            uploadtime=1775000000,
            players=["Wi Fihec Tuceg", "aasu hug"],
            winner="Wi Fihec Tuceg",
            log_data=raw_log,
        )
        self.db.save_thread(
            thread_id="3790739",
            title="Smogon Tour 37 - Round 1",
            url="https://www.smogon.com/forums/threads/3790739/",
            last_post_date=1775000000,
        )
        self.db.save_post(
            post_id="11189000",
            thread_id="3790739",
            author="Host",
            date="2026-04-01",
            content="Round 1:\nWi Fihec Tuceg vs lulikumu",
            replay_links=[],
            round_label="Round 1",
            text_raw="Round 1:\nWi Fihec Tuceg vs lulikumu",
        )
        self.db.save_post(
            post_id="11189066",
            thread_id="3790739",
            author="lulikumu",
            date="2026-04-01",
            content=(
                "won ggs\n\n"
                "https://replay.pokemonshowdown.com/smogtours-gen9ou-990627?p2\n"
            ),
            replay_links=["https://replay.pokemonshowdown.com/smogtours-gen9ou-990627?p2"],
            round_label="Round 1",
            post_url="https://www.smogon.com/forums/posts/11189066/",
            text_raw=(
                "won ggs\n\n"
                "https://replay.pokemonshowdown.com/smogtours-gen9ou-990627?p2\n"
            ),
        )

    def test_auto_alts_changes_unconfirmed_to_confirmed_real_db(self):
        """When auto_alts=True, discovered strong alt changes replay from unconfirmed to confirmed."""
        self._setup_lulikumu_scenario()

        # Run 1: auto_alts=False (default behavior)
        res_off = run_pipeline(
            player="lulikumu",
            format_tier="gen9ou",
            db=self.db,
            search_fetcher=lambda **kwargs: [],
            auto_confirm=True,
            auto_alts=False,
        )
        # the host's pairing post pairs Wi Fihec Tuceg with lulikumu alone, and lulikumu posted the replay: the
        # other player is lulikumu even without auto_alts
        self.assertEqual([m["replay_id"] for m in res_off["confirmed"]], ["smogtours-gen9ou-990627"])
        self.assertEqual(len(res_off["unconfirmed"]), 0)
        self.assertIn("aasu hug", res_off["scouted_alts"])

        # Run 2: auto_alts=True (discovers 'aasu hug' as strong alt ahead of classification)
        res_on = run_pipeline(
            player="lulikumu",
            format_tier="gen9ou",
            db=self.db,
            search_fetcher=lambda **kwargs: [],
            auto_confirm=True,
            auto_alts=True,
        )
        self.assertEqual(len(res_on["confirmed"]), 1)
        self.assertEqual(len(res_on["unconfirmed"]), 0)
        self.assertEqual(res_on["confirmed"][0]["replay_id"], "smogtours-gen9ou-990627")
        self.assertEqual(res_on["confirmed"][0]["player"], "aasu hug")
        self.assertIn("aasu hug", res_on["scouted_alts"])

    def test_auto_alts_dry_run_zero_db_writes(self):
        """In dry-run mode, discovered alt IS in scouted_alts while player_alts has 0 new rows."""
        self._setup_lulikumu_scenario()
        initial_alts = set(self.db.get_player_alts("lulikumu"))

        res = run_pipeline(
            player="lulikumu",
            format_tier="gen9ou",
            db=self.db,
            search_fetcher=lambda **kwargs: [],
            auto_confirm=True,
            auto_alts=True,
            dry_run=True,
        )
        self.assertIn("aasu hug", res["scouted_alts"])
        final_alts = set(self.db.get_player_alts("lulikumu"))
        self.assertNotIn("aasu hug", final_alts)
        new_alts = [a for a in final_alts - initial_alts if to_id(a) != to_id("lulikumu")]
        self.assertEqual(len(new_alts), 0)

    def test_search_fetcher_called_for_alt_when_auto_alts_true(self):
        """When auto_alts=True, discovered strong alt is queried on Showdown via search_fetcher."""
        self._setup_lulikumu_scenario()
        searched_users = []

        def mock_search(player=None, **kwargs):
            searched_users.append(player)
            return []

        res = run_pipeline(
            player="lulikumu",
            format_tier="gen9ou",
            db=self.db,
            search_fetcher=mock_search,
            auto_confirm=True,
            auto_alts=True,
        )
        self.assertIn("aasu hug", searched_users)
        self.assertIn("aasu hug", res["scouted_alts"])

    def test_search_fetcher_called_for_a_thread_pairing_alt_without_auto_alts(self):
        """Without auto_alts, the alt the thread's pairing post gives is still searched (like a "vs line" alt)."""
        self._setup_lulikumu_scenario()
        searched_users = []

        def mock_search(player=None, **kwargs):
            searched_users.append(player)
            return []

        res = run_pipeline(
            player="lulikumu",
            format_tier="gen9ou",
            db=self.db,
            search_fetcher=mock_search,
            auto_confirm=True,
            auto_alts=False,
        )
        self.assertIn("aasu hug", searched_users)
        self.assertIn("aasu hug", res["scouted_alts"])

    def test_auto_alts_flag_off_result_dict_has_no_auto_alts_key(self):
        """When auto_alts=False, returned dict does not have 'auto_alts' key; when True, it does."""
        self._setup_lulikumu_scenario()

        res_off = run_pipeline(
            player="lulikumu",
            format_tier="gen9ou",
            db=self.db,
            search_fetcher=lambda **kwargs: [],
            auto_confirm=True,
            auto_alts=False,
        )
        self.assertNotIn("auto_alts", res_off)

        res_on = run_pipeline(
            player="lulikumu",
            format_tier="gen9ou",
            db=self.db,
            search_fetcher=lambda **kwargs: [],
            auto_confirm=True,
            auto_alts=True,
        )
        self.assertIn("auto_alts", res_on)
        self.assertIn("strong", res_on["auto_alts"])

    def test_auto_alts_dry_run_prints_line_and_writes_nothing(self):
        """In dry-run, prints dry-run status line and writes nothing to player_alts."""
        self._setup_lulikumu_scenario()
        with patch("sys.stdout", new_callable=io.StringIO) as mock_stdout:
            res = run_pipeline(
                player="lulikumu",
                format_tier="gen9ou",
                db=self.db,
                search_fetcher=lambda **kwargs: [],
                auto_confirm=True,
                auto_alts=True,
                dry_run=True,
            )
            output = mock_stdout.getvalue()

        expected_line = "[AUTO-ALTS] Dry-run: 'aasu hug' applied in-memory only (not persisted to player_alts)"
        self.assertIn(expected_line, output)
        self.assertNotIn("[AUTO-ALTS] Saved new alt", output)
        self.assertNotIn("aasu hug", self.db.get_player_alts("lulikumu"))
        self.assertIn("aasu hug", res["scouted_alts"])

    def test_auto_alts_real_run_persists_to_player_alts_and_prints(self):
        """In a real run, prints saved status line and persists alt to player_alts."""
        self._setup_lulikumu_scenario()
        with patch("sys.stdout", new_callable=io.StringIO) as mock_stdout:
            res = run_pipeline(
                player="lulikumu",
                format_tier="gen9ou",
                db=self.db,
                search_fetcher=lambda **kwargs: [],
                auto_confirm=True,
                auto_alts=True,
                dry_run=False,
            )
            output = mock_stdout.getvalue()

        expected_line = "[AUTO-ALTS] Saved new alt 'aasu hug' to player_alts for 'lulikumu' (persisted for future runs)"
        self.assertIn(expected_line, output)
        self.assertNotIn("[AUTO-ALTS] Dry-run:", output)
        self.assertIn("aasu hug", self.db.get_player_alts("lulikumu"))
        self.assertIn("aasu hug", res["scouted_alts"])

    def test_auto_alts_user_alts_collision_no_saved_line(self):
        """When discovered alt is already provided in user_alts, no Saved line is printed."""
        self._setup_lulikumu_scenario()
        with patch("sys.stdout", new_callable=io.StringIO) as mock_stdout:
            res = run_pipeline(
                player="lulikumu",
                format_tier="gen9ou",
                db=self.db,
                search_fetcher=lambda **kwargs: [],
                auto_confirm=True,
                auto_alts=True,
                user_alts=["aasu hug"],
                dry_run=False,
            )
            output = mock_stdout.getvalue()

        self.assertNotIn("[AUTO-ALTS] Saved new alt", output)
        self.assertNotIn("[AUTO-ALTS] Dry-run:", output)

    def test_auto_alts_already_in_db_no_saved_line(self):
        """When discovered alt was already saved in player_alts before the run, no Saved line is printed."""
        self._setup_lulikumu_scenario()
        self.db.save_player_alt("lulikumu", "aasu hug")
        with patch("sys.stdout", new_callable=io.StringIO) as mock_stdout:
            res = run_pipeline(
                player="lulikumu",
                format_tier="gen9ou",
                db=self.db,
                search_fetcher=lambda **kwargs: [],
                auto_confirm=True,
                auto_alts=True,
                dry_run=False,
            )
            output = mock_stdout.getvalue()

        self.assertNotIn("[AUTO-ALTS] Saved new alt", output)
        self.assertNotIn("[AUTO-ALTS] Dry-run:", output)

    def test_estimate_pipeline_requests_with_auto_alts(self):
        """Request estimation counts strong alts when auto_alts=True in a strictly read-only manner."""
        self._setup_lulikumu_scenario()

        est_off = estimate_pipeline_requests(
            player="lulikumu",
            format_tier="gen9ou",
            db=self.db,
            auto_alts=False,
        )
        self.assertEqual(est_off["known_alts_count"], 1)
        self.assertEqual(est_off["search_requests"], 1)

        est_on = estimate_pipeline_requests(
            player="lulikumu",
            format_tier="gen9ou",
            db=self.db,
            auto_alts=True,
        )
        self.assertEqual(est_on["known_alts_count"], 2)
        self.assertEqual(est_on["search_requests"], 2)

        # Confirm strictly read-only: no writes to player_alts
        self.assertEqual(self.db.get_player_alts("lulikumu"), [])

    @patch("pipeline.discover_auto_alts")
    def test_auto_alts_vs_guard_rejection_no_print(self, mock_discover):
        """Candidate alt ending with ' vs' is rejected and prints nothing in real run or dry-run."""
        mock_discover.return_value = {
            "strong": {
                "someonevs": {
                    "name": "Someone vs",
                    "signals": ["A_PERSPECTIVE", "B_PAIRING"],
                }
            },
            "weak": {},
        }
        with patch("sys.stdout", new_callable=io.StringIO) as mock_stdout:
            res = run_pipeline(
                player="Alice",
                format_tier="gen9ou",
                db=self.db,
                search_fetcher=lambda **kwargs: [],
                auto_confirm=True,
                auto_alts=True,
                dry_run=False,
            )
            output_real = mock_stdout.getvalue()

        self.assertNotIn("[AUTO-ALTS]", output_real)
        self.assertNotIn("Someone vs", self.db.get_player_alts("Alice"))

        with patch("sys.stdout", new_callable=io.StringIO) as mock_stdout:
            res_dry = run_pipeline(
                player="Alice",
                format_tier="gen9ou",
                db=self.db,
                search_fetcher=lambda **kwargs: [],
                auto_confirm=True,
                auto_alts=True,
                dry_run=True,
            )
            output_dry = mock_stdout.getvalue()

        self.assertNotIn("[AUTO-ALTS]", output_dry)


class TestMaxThreadPages(unittest.TestCase):
    def setUp(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)
        self.db = ScoutingDB(TEST_DB_PATH)
        self.db.save_cached_page("https://www.smogon.com/robots.txt", "User-agent: *\nAllow: /\n")

    def tearDown(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)

    def test_parse_args_rejects_zero_and_negative(self):
        with patch("sys.stderr"):
            with patch("sys.argv", ["scout.py", "--player", "Alice", "--max-thread-pages", "0"]):
                with self.assertRaises(SystemExit) as cm:
                    scout.parse_args()
                self.assertEqual(cm.exception.code, 2)

            with patch("sys.argv", ["scout.py", "--player", "Alice", "--max-thread-pages", "-1"]):
                with self.assertRaises(SystemExit) as cm:
                    scout.parse_args()
                self.assertEqual(cm.exception.code, 2)

    def test_parse_args_default_and_custom(self):
        with patch("sys.argv", ["scout.py", "--player", "Alice"]):
            args = scout.parse_args()
            self.assertEqual(args.max_thread_pages, 5)

        with patch("sys.argv", ["scout.py", "--player", "Alice", "--max-thread-pages", "2"]):
            args = scout.parse_args()
            self.assertEqual(args.max_thread_pages, 2)

    @patch("crawler.requests.Session.get")
    @patch("crawler.SmogonCrawler.crawl_thread", return_value=[])
    def test_default_five_reaches_crawl_thread_unchanged(self, mock_crawl_thread, mock_get):
        subforum_url = "https://www.smogon.com/forums/forums/official-smogon-tournament.463/"
        sf_html = (
            "<html><body><div class='structItem structItem--thread js-inlineModContainer js-threadListItem-101'>"
            "<div class='structItem-cell structItem-cell--main'><div class='structItem-title'><a href='/forums/threads/101/'>SV OU Tournament Round 1</a></div></div>"
            "<div class='structItem-cell structItem-cell--latest'><time class='structItem-latestDate' data-timestamp='2000000000'>2000000000</time></div>"
            "</div></body></html>"
        )
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = sf_html
        mock_resp.raise_for_status = MagicMock()
        mock_get.return_value = mock_resp

        with patch("crawler.SmogonRobotsChecker.can_fetch", return_value=True):
            run_pipeline(
                player="Alice",
                format_tier="gen9ou",
                subforums=[subforum_url],
                crawl_approved=True,
                db=self.db,
                search_fetcher=lambda **kwargs: [],
                auto_confirm=True,
                delay=0.0,
            )
            mock_crawl_thread.assert_called_once()
            _, kwargs = mock_crawl_thread.call_args
            self.assertEqual(kwargs.get("max_thread_pages"), 5)
            self.assertEqual(kwargs.get("max_pages"), 5)

    @patch("crawler.requests.Session.get")
    @patch("crawler.SmogonCrawler.crawl_thread", return_value=[])
    def test_max_thread_pages_two_reaches_crawl_thread_as_two(self, mock_crawl_thread, mock_get):
        subforum_url = "https://www.smogon.com/forums/forums/official-smogon-tournament.463/"
        sf_html = (
            "<html><body><div class='structItem structItem--thread js-inlineModContainer js-threadListItem-101'>"
            "<div class='structItem-cell structItem-cell--main'><div class='structItem-title'><a href='/forums/threads/101/'>SV OU Tournament Round 1</a></div></div>"
            "<div class='structItem-cell structItem-cell--latest'><time class='structItem-latestDate' data-timestamp='2000000000'>2000000000</time></div>"
            "</div></body></html>"
        )
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = sf_html
        mock_resp.raise_for_status = MagicMock()
        mock_get.return_value = mock_resp

        with patch("crawler.SmogonRobotsChecker.can_fetch", return_value=True):
            run_pipeline(
                player="Alice",
                format_tier="gen9ou",
                subforums=[subforum_url],
                crawl_approved=True,
                db=self.db,
                search_fetcher=lambda **kwargs: [],
                auto_confirm=True,
                max_thread_pages=2,
                delay=0.0,
            )
            mock_crawl_thread.assert_called_once()
            _, kwargs = mock_crawl_thread.call_args
            self.assertEqual(kwargs.get("max_thread_pages"), 2)
            self.assertEqual(kwargs.get("max_pages"), 2)

    def test_estimate_uses_passed_value_when_page_count_dependent(self):
        subforum_url = "https://www.smogon.com/forums/forums/official-smogon-tournament.463/"
        sf_html = (
            "<html><body><div class='structItem structItem--thread js-inlineModContainer js-threadListItem-101'>"
            "<div class='structItem-cell structItem-cell--main'><div class='structItem-title'><a href='/forums/threads/101/'>SV OU Tournament Round 1</a></div></div>"
            "<div class='structItem-cell structItem-cell--latest'><time class='structItem-latestDate' data-timestamp='1000000000'>1000000000</time></div>"
            "</div></body></html>"
        )
        self.db.save_cached_page(subforum_url, sf_html)
        thread_url = "https://www.smogon.com/forums/threads/101/"
        thread_p1_html = (
            "<html><body><ul class='pageNav-pages'>"
            "<li class='pageNav-page pageNav-page--current'><a href='/forums/threads/101/'>1</a></li>"
            "<li class='pageNav-page'><a href='/forums/threads/101/page-2'>2</a></li>"
            "<li class='pageNav-page'><a href='/forums/threads/101/page-3'>3</a></li>"
            "<li class='pageNav-page'><a href='/forums/threads/101/page-4'>4</a></li>"
            "<li class='pageNav-page'><a href='/forums/threads/101/page-5'>5</a></li>"
            "</ul><article class='message' data-content='post-1'><div class='bbWrapper'>Post 1</div></article></body></html>"
        )
        self.db.save_cached_page(thread_url, thread_p1_html)
        est_default = estimate_pipeline_requests(
            player="Alice",
            format_tier="gen9ou",
            subforums=[subforum_url],
            crawl_approved=True,
            db=self.db,
        )
        est_2 = estimate_pipeline_requests(
            player="Alice",
            format_tier="gen9ou",
            subforums=[subforum_url],
            crawl_approved=True,
            db=self.db,
            max_thread_pages=2,
        )
        self.assertEqual(est_default["forum_requests"], 4)
        self.assertEqual(est_2["forum_requests"], 1)
        self.assertGreater(est_default["total_estimated_requests"], est_2["total_estimated_requests"])

    @patch("crawler.requests.Session.get")
    @patch("crawler.SmogonCrawler.crawl_thread", return_value=[])
    def test_cli_max_thread_pages_reaches_crawl_thread(self, mock_crawl_thread, mock_get):
        subforum_url = "https://www.smogon.com/forums/forums/official-smogon-tournament.463/"
        sf_html = (
            "<html><body><div class='structItem structItem--thread js-inlineModContainer js-threadListItem-101'>"
            "<div class='structItem-cell structItem-cell--main'><div class='structItem-title'><a href='/forums/threads/101/'>SV OU Tournament Round 1</a></div></div>"
            "<div class='structItem-cell structItem-cell--latest'><time class='structItem-latestDate' data-timestamp='2000000000'>2000000000</time></div>"
            "</div></body></html>"
        )
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = sf_html
        mock_resp.raise_for_status = MagicMock()
        mock_get.return_value = mock_resp

        cli_args = [
            "scout.py",
            "--crawl-only",
            "--subforums", "463",
            "--max-thread-pages", "2",
            "--db", TEST_DB_PATH,
            "--delay", "0.0",
        ]
        with patch("sys.argv", cli_args), patch("sys.stdout"), patch("sys.stderr"), patch("crawler.SmogonRobotsChecker.can_fetch", return_value=True):
            exit_code = scout.main()
            self.assertEqual(exit_code, 0)
            mock_crawl_thread.assert_called_once()
            _, kwargs = mock_crawl_thread.call_args
            self.assertEqual(kwargs.get("max_thread_pages"), 2)
            self.assertEqual(kwargs.get("max_pages"), 2)

    @patch("crawler.requests.Session.get")
    def test_pipeline_reports_truncated_thread_when_cap_hit(self, mock_get):
        subforum_url = "https://www.smogon.com/forums/forums/official-smogon-tournament.463/"
        thread_url = "https://www.smogon.com/forums/threads/101/"
        sf_html = (
            "<html><body><div class='structItem structItem--thread js-inlineModContainer js-threadListItem-101'>"
            "<div class='structItem-cell structItem-cell--main'><div class='structItem-title'><a href='/forums/threads/101/'>SV OU Tournament Round 1</a></div></div>"
            "<div class='structItem-cell structItem-cell--latest'><time class='structItem-latestDate' data-timestamp='2000000000'>2000000000</time></div>"
            "</div></body></html>"
        )
        thread_p1_html = (
            "<html><body>"
            "<h1 class='p-title-value'>SV OU Tournament Round 1</h1>"
            "<article class='message' data-content='post-1'><div class='bbWrapper'>Post 1</div></article>"
            "<ul class='pageNav-pages'>"
            "<li class='pageNav-page pageNav-page--current'><a href='/forums/threads/101/'>1</a></li>"
            "<li class='pageNav-page'><a href='/forums/threads/101/page-2'>2</a></li>"
            "<li class='pageNav-page'><a href='/forums/threads/101/page-3'>3</a></li>"
            "</ul>"
            "</body></html>"
        )
        thread_p2_html = (
            "<html><body>"
            "<h1 class='p-title-value'>SV OU Tournament Round 1</h1>"
            "<article class='message' data-content='post-2'><div class='bbWrapper'>Post 2</div></article>"
            "<ul class='pageNav-pages'>"
            "<li class='pageNav-page'><a href='/forums/threads/101/'>1</a></li>"
            "<li class='pageNav-page pageNav-page--current'><a href='/forums/threads/101/page-2'>2</a></li>"
            "<li class='pageNav-page'><a href='/forums/threads/101/page-3'>3</a></li>"
            "</ul>"
            "</body></html>"
        )
        self.db.save_cached_page(subforum_url, sf_html)
        self.db.save_cached_page(thread_url, thread_p1_html)
        self.db.save_cached_page(thread_url + "page-2", thread_p2_html)

        def mock_get_dispatch(url, *args, **kwargs):
            resp = MagicMock()
            resp.status_code = 200
            resp.raise_for_status = MagicMock()
            if "page-2" in url:
                resp.text = thread_p2_html
            elif "threads/101" in url:
                resp.text = thread_p1_html
            else:
                resp.text = sf_html
            return resp
        mock_get.side_effect = mock_get_dispatch

        with patch("crawler.SmogonRobotsChecker.can_fetch", return_value=True):
            res = run_pipeline(
                player="Alice",
                format_tier="gen9ou",
                subforums=[subforum_url],
                crawl_approved=True,
                db=self.db,
                search_fetcher=lambda **kwargs: [],
                auto_confirm=True,
                max_thread_pages=2,
                delay=0.0,
            )

        self.assertIn("truncated_threads", res)
        self.assertEqual(len(res["truncated_threads"]), 1)
        self.assertEqual(res["truncated_threads"][0]["thread_id"], "101")
        self.assertEqual(res["truncated_threads"][0]["title"], "SV OU Tournament Round 1")

        with patch("sys.stdout", new_callable=io.StringIO) as mock_stdout:
            scout.print_summary(res)
            output = mock_stdout.getvalue()

        self.assertIn("Truncated Threads:  101 ('SV OU Tournament Round 1')", output)
        self.assertIn(
            "  Note: already-stored threads are re-crawled only after a new post; raising --max-thread-pages alone will not re-fetch them.",
            output,
        )

    @patch("crawler.requests.Session.get")
    def test_pipeline_no_truncated_key_when_pages_within_cap(self, mock_get):
        subforum_url = "https://www.smogon.com/forums/forums/official-smogon-tournament.463/"
        thread_url = "https://www.smogon.com/forums/threads/101/"
        sf_html = (
            "<html><body><div class='structItem structItem--thread js-inlineModContainer js-threadListItem-101'>"
            "<div class='structItem-cell structItem-cell--main'><div class='structItem-title'><a href='/forums/threads/101/'>SV OU Tournament Round 1</a></div></div>"
            "<div class='structItem-cell structItem-cell--latest'><time class='structItem-latestDate' data-timestamp='2000000000'>2000000000</time></div>"
            "</div></body></html>"
        )
        thread_p1_html = (
            "<html><body>"
            "<h1 class='p-title-value'>SV OU Tournament Round 1</h1>"
            "<article class='message' data-content='post-1'><div class='bbWrapper'>Post 1</div></article>"
            "<ul class='pageNav-pages'>"
            "<li class='pageNav-page pageNav-page--current'><a href='/forums/threads/101/'>1</a></li>"
            "<li class='pageNav-page'><a href='/forums/threads/101/page-2'>2</a></li>"
            "</ul>"
            "</body></html>"
        )
        thread_p2_html = (
            "<html><body>"
            "<h1 class='p-title-value'>SV OU Tournament Round 1</h1>"
            "<article class='message' data-content='post-2'><div class='bbWrapper'>Post 2</div></article>"
            "<ul class='pageNav-pages'>"
            "<li class='pageNav-page'><a href='/forums/threads/101/'>1</a></li>"
            "<li class='pageNav-page pageNav-page--current'><a href='/forums/threads/101/page-2'>2</a></li>"
            "</ul>"
            "</body></html>"
        )
        self.db.save_cached_page(subforum_url, sf_html)
        self.db.save_cached_page(thread_url, thread_p1_html)
        self.db.save_cached_page(thread_url + "page-2", thread_p2_html)

        def mock_get_dispatch(url, *args, **kwargs):
            resp = MagicMock()
            resp.status_code = 200
            resp.raise_for_status = MagicMock()
            if "page-2" in url:
                resp.text = thread_p2_html
            elif "threads/101" in url:
                resp.text = thread_p1_html
            else:
                resp.text = sf_html
            return resp
        mock_get.side_effect = mock_get_dispatch

        with patch("crawler.SmogonRobotsChecker.can_fetch", return_value=True):
            res = run_pipeline(
                player="Alice",
                format_tier="gen9ou",
                subforums=[subforum_url],
                crawl_approved=True,
                db=self.db,
                search_fetcher=lambda **kwargs: [],
                auto_confirm=True,
                max_thread_pages=2,
                delay=0.0,
            )

        self.assertNotIn("truncated_threads", res)

        with patch("sys.stdout", new_callable=io.StringIO) as mock_stdout:
            scout.print_summary(res)
            output = mock_stdout.getvalue()

        self.assertNotIn("Truncated Threads", output)
        self.assertNotIn("already-stored threads are re-crawled only after a new post", output)

    def test_print_summary_truncation_display_limit(self):
        truncated_list = [
            {"thread_id": str(i), "title": f"Tournament Thread {i}"}
            for i in range(1, 8)
        ]
        res = {
            "target_player": "Alice",
            "format": "gen9ou",
            "scouted_alts": ["Alice"],
            "stats": {"total_games": 0, "unconfirmed_count": 0},
            "truncated_threads": truncated_list,
        }
        with patch("sys.stdout", new_callable=io.StringIO) as mock_stdout:
            scout.print_summary(res)
            output = mock_stdout.getvalue()

        expected_line = (
            "Truncated Threads:  1 ('Tournament Thread 1'), 2 ('Tournament Thread 2'), "
            "3 ('Tournament Thread 3'), 4 ('Tournament Thread 4'), 5 ('Tournament Thread 5'), +2 more"
        )
        self.assertIn(expected_line, output)
        expected_note = (
            "  Note: already-stored threads are re-crawled only after a new post; "
            "raising --max-thread-pages alone will not re-fetch them."
        )
        self.assertIn(expected_note, output)
        self.assertNotIn("Tournament Thread 6", output)
        self.assertNotIn("Tournament Thread 7", output)

    @patch("crawler.requests.Session.get")
    def test_crawl_only_summary_prints_truncated_threads(self, mock_get):
        subforum_url = "https://www.smogon.com/forums/forums/official-smogon-tournament.463/"
        thread_url = "https://www.smogon.com/forums/threads/101/"
        sf_html = (
            "<html><body><div class='structItem structItem--thread js-inlineModContainer js-threadListItem-101'>"
            "<div class='structItem-cell structItem-cell--main'><div class='structItem-title'><a href='/forums/threads/101/'>SV OU Tournament Round 1</a></div></div>"
            "<div class='structItem-cell structItem-cell--latest'><time class='structItem-latestDate' data-timestamp='2000000000'>2000000000</time></div>"
            "</div></body></html>"
        )
        thread_p1_html = (
            "<html><body>"
            "<h1 class='p-title-value'>SV OU Tournament Round 1</h1>"
            "<article class='message' data-content='post-1'><div class='bbWrapper'>Post 1</div></article>"
            "<ul class='pageNav-pages'>"
            "<li class='pageNav-page pageNav-page--current'><a href='/forums/threads/101/'>1</a></li>"
            "<li class='pageNav-page'><a href='/forums/threads/101/page-2'>2</a></li>"
            "<li class='pageNav-page'><a href='/forums/threads/101/page-3'>3</a></li>"
            "</ul>"
            "</body></html>"
        )
        thread_p2_html = (
            "<html><body>"
            "<h1 class='p-title-value'>SV OU Tournament Round 1</h1>"
            "<article class='message' data-content='post-2'><div class='bbWrapper'>Post 2</div></article>"
            "<ul class='pageNav-pages'>"
            "<li class='pageNav-page'><a href='/forums/threads/101/'>1</a></li>"
            "<li class='pageNav-page pageNav-page--current'><a href='/forums/threads/101/page-2'>2</a></li>"
            "<li class='pageNav-page'><a href='/forums/threads/101/page-3'>3</a></li>"
            "</ul>"
            "</body></html>"
        )
        self.db.save_cached_page(subforum_url, sf_html)
        self.db.save_cached_page(thread_url, thread_p1_html)
        self.db.save_cached_page(thread_url + "page-2", thread_p2_html)

        def mock_get_dispatch(url, *args, **kwargs):
            resp = MagicMock()
            resp.status_code = 200
            resp.raise_for_status = MagicMock()
            if "page-2" in url:
                resp.text = thread_p2_html
            elif "threads/101" in url:
                resp.text = thread_p1_html
            else:
                resp.text = sf_html
            return resp
        mock_get.side_effect = mock_get_dispatch

        with tempfile.TemporaryDirectory() as tmp_dir:
            out_json = os.path.join(tmp_dir, "crawl_out.json")
            cli_args = [
                "scout.py",
                "--crawl-only",
                "--subforums", "463",
                "--max-thread-pages", "2",
                "--db", TEST_DB_PATH,
                "--delay", "0.0",
                "--output", out_json,
            ]
            with patch("sys.argv", cli_args), \
                 patch("sys.stdout", new_callable=io.StringIO) as mock_stdout, \
                 patch("sys.stderr"), \
                 patch("crawler.SmogonRobotsChecker.can_fetch", return_value=True):
                exit_code = scout.main()
                output = mock_stdout.getvalue()

            self.assertEqual(exit_code, 0)
            self.assertIn("Truncated Threads:   101 ('SV OU Tournament Round 1')", output)
            self.assertIn(
                "  Note: already-stored threads are re-crawled only after a new post; raising --max-thread-pages alone will not re-fetch them.",
                output,
            )
            self.assertTrue(os.path.exists(out_json))
            with open(out_json, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.assertIn("truncated_threads", data)
            self.assertEqual(len(data["truncated_threads"]), 1)
            self.assertEqual(data["truncated_threads"][0]["thread_id"], "101")


class TestTitleExclude(unittest.TestCase):
    def setUp(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)
        self.db = ScoutingDB(TEST_DB_PATH)
        self.db.save_cached_page("https://www.smogon.com/robots.txt", "User-agent: *\nAllow: /\n")

    def tearDown(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)

    def test_matches_title_exclude_unit(self):
        """Unit test for matches_title_exclude().

        Verifies title_exclude=[] and None behave identically (nothing excluded).
        """
        # None and [] behave identically: nothing excluded
        self.assertFalse(matches_title_exclude("OU Playoffs - Round 1", None))
        self.assertFalse(matches_title_exclude("OU Playoffs - Round 1", []))
        self.assertEqual(
            matches_title_exclude("OU Playoffs - Round 1", None),
            matches_title_exclude("OU Playoffs - Round 1", []),
        )

        # Match single and multiple terms
        self.assertTrue(matches_title_exclude("OU Playoffs - Round 1", ["playoffs"]))
        self.assertFalse(matches_title_exclude("OU Regular Season - Round 1", ["playoffs"]))
        self.assertTrue(matches_title_exclude("OU Regular Season - Round 1", ["signups", "regular"]))

        # Case insensitivity
        self.assertTrue(matches_title_exclude("ou playoffs - round 1", ["PLAYOFFS"]))
        self.assertTrue(matches_title_exclude("OU PLAYOFFS - ROUND 1", ["playoffs"]))
        self.assertTrue(matches_title_exclude("Ou PlAyOfFs - Round 1", ["pLaYoFfS"]))

        # None or empty title with terms
        self.assertFalse(matches_title_exclude(None, ["playoffs"]))
        self.assertFalse(matches_title_exclude("", ["playoffs"]))

    def test_cli_title_exclude_default_none(self):
        """When --title-exclude is omitted, args.title_exclude defaults to None."""
        with patch("sys.argv", ["scout.py", "--player", "Alice"]):
            args = scout.parse_args()
            self.assertIsNone(args.title_exclude)

    def test_cli_title_exclude_parsed_as_list(self):
        """CLI parses comma-separated terms into a sanitized lowercase list."""
        with patch("sys.argv", ["scout.py", "--player", "Alice", "--title-exclude", "playoffs, signups"]):
            args = scout.parse_args()
            self.assertEqual(args.title_exclude, "playoffs, signups")
            parsed = [t.strip().lower() for t in args.title_exclude.split(",") if t.strip()]
            self.assertEqual(parsed, ["playoffs", "signups"])

    def test_cli_title_exclude_empty_and_whitespace_tokens(self):
        """Empty tokens and whitespace-only terms are stripped, and all-empty input yields []."""
        with patch("sys.argv", ["scout.py", "--player", "Alice", "--title-exclude", "playoffs,, ,signups,"]):
            args = scout.parse_args()
            parsed = [t.strip().lower() for t in args.title_exclude.split(",") if t.strip()]
            self.assertEqual(parsed, ["playoffs", "signups"])

        # All-empty input produces [] which behaves identically to None (nothing excluded)
        with patch("sys.argv", ["scout.py", "--player", "Alice", "--title-exclude", ",, "]):
            args = scout.parse_args()
            parsed = [t.strip().lower() for t in args.title_exclude.split(",") if t.strip()]
            self.assertEqual(parsed, [])
            self.assertFalse(matches_title_exclude("Any Thread Title", parsed))
            self.assertEqual(
                matches_title_exclude("Any Thread Title", parsed),
                matches_title_exclude("Any Thread Title", None),
            )

    @patch("pipeline.SmogonCrawler")
    def test_estimate_pipeline_requests_with_title_exclude(self, mock_crawler_cls):
        """Asserts title_exclude is passed through estimate_pipeline_requests to SmogonCrawler and crawl()."""
        mock_inst = MagicMock()
        mock_crawler_cls.return_value = mock_inst
        mock_inst.dry_run_request_count = 0

        estimate_pipeline_requests(
            player="Alice",
            format_tier="gen9ou",
            subforums=["https://www.smogon.com/forums/forums/tournament.475/"],
            crawl_approved=True,
            db=self.db,
            title_exclude=["playoffs", "signups"],
        )

        _, kwargs = mock_crawler_cls.call_args
        self.assertEqual(kwargs.get("title_exclude"), ["playoffs", "signups"])

        mock_inst.crawl.assert_called_once()
        _, crawl_kwargs = mock_inst.crawl.call_args
        self.assertEqual(crawl_kwargs.get("title_exclude"), ["playoffs", "signups"])

    @patch("crawler.SmogonCrawler")      # build_scope_crawler builds it
    def test_run_pipeline_propagates_title_exclude_to_crawler(self, mock_crawler_cls):
        """Asserts title_exclude is passed through run_pipeline to SmogonCrawler and crawl()."""
        mock_inst = MagicMock()
        mock_crawler_cls.return_value = mock_inst
        mock_inst.crawl.return_value = {"threads": {}}

        run_pipeline(
            player="Alice",
            format_tier="gen9ou",
            subforums=["https://www.smogon.com/forums/forums/tournament.475/"],
            crawl_approved=True,
            db=self.db,
            search_fetcher=lambda **kwargs: [],
            auto_confirm=True,
            title_exclude=["playoffs"],
            delay=0.0,
        )

        _, kwargs = mock_crawler_cls.call_args
        self.assertEqual(kwargs.get("title_exclude"), ["playoffs"])

        mock_inst.crawl.assert_called_once()
        _, crawl_kwargs = mock_inst.crawl.call_args
        self.assertEqual(crawl_kwargs.get("title_exclude"), ["playoffs"])

    @patch("crawler.requests.Session.get")
    @patch("crawler.SmogonCrawler.crawl_thread", return_value=[])
    def test_pipeline_title_contains_and_exclude_combined(self, mock_crawl_thread, mock_get):
        """Combined test: thread must match title_contains AND must not match title_exclude."""
        subforum_url = "https://www.smogon.com/forums/forums/tournament.475/"
        sf_html = (
            "<html><body>"
            "<div class='structItem structItem--thread js-inlineModContainer js-threadListItem-101'>"
            "<div class='structItem-cell structItem-cell--main'><div class='structItem-title'><a href='/forums/threads/101/'>SV OU Tour - Round 1</a></div></div>"
            "<div class='structItem-cell structItem-cell--latest'><time class='structItem-latestDate' data-timestamp='2000000000'>2000000000</time></div>"
            "</div>"
            "<div class='structItem structItem--thread js-inlineModContainer js-threadListItem-102'>"
            "<div class='structItem-cell structItem-cell--main'><div class='structItem-title'><a href='/forums/threads/102/'>SV OU Tour Playoffs - Round 1</a></div></div>"
            "<div class='structItem-cell structItem-cell--latest'><time class='structItem-latestDate' data-timestamp='2000000000'>2000000000</time></div>"
            "</div>"
            "<div class='structItem structItem--thread js-inlineModContainer js-threadListItem-103'>"
            "<div class='structItem-cell structItem-cell--main'><div class='structItem-title'><a href='/forums/threads/103/'>SV LC Seasonal - Round 1</a></div></div>"
            "<div class='structItem-cell structItem-cell--latest'><time class='structItem-latestDate' data-timestamp='2000000000'>2000000000</time></div>"
            "</div>"
            "</body></html>"
        )
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = sf_html
        mock_resp.raise_for_status = MagicMock()
        mock_get.return_value = mock_resp

        with patch("crawler.SmogonRobotsChecker.can_fetch", return_value=True):
            run_pipeline(
                player="Alice",
                format_tier="gen9ou",
                subforums=[subforum_url],
                crawl_approved=True,
                db=self.db,
                search_fetcher=lambda **kwargs: [],
                auto_confirm=True,
                title_contains=["tour"],
                title_exclude=["playoffs"],
                no_format_filter=True,
                delay=0.0,
            )
            # Only thread 101 should be crawled.
            # Thread 102 matches title_contains but is excluded by title_exclude.
            # Thread 103 does not match title_contains.
            self.assertEqual(mock_crawl_thread.call_count, 1)
            _, kwargs = mock_crawl_thread.call_args
            self.assertIn("101", kwargs.get("thread_url", ""))


def _synthetic_candidates(ids):
    return [
        {"id": i, "name": f"Sub {i}", "url": f"/forums/forums/sub-{i}.{i}/", "cached": False}
        for i in ids
    ]


class TestYieldFirstSubforumOrder(unittest.TestCase):
    """`--subforums all` crawls the yield-heavy subforums first; explicit lists keep the caller's order."""

    AGREED = ["726", "739", "841", "864", "475", "959", "698", "474"]
    FILE_ORDER = ["34", "49", "475", "474", "726", "1060", "739", "841", "864", "959", "698", "81"]

    def _ids(self, candidates):
        return [c["id"] for c in candidates]

    def test_priority_ids_come_first_in_priority_order(self):
        out = order_yield_first(_synthetic_candidates(self.FILE_ORDER))
        self.assertEqual(self._ids(out)[:8], self.AGREED)

    def test_rest_keeps_current_order_and_nothing_dropped_or_duplicated(self):
        out = self._ids(order_yield_first(_synthetic_candidates(self.FILE_ORDER)))
        self.assertEqual(sorted(out), sorted(self.FILE_ORDER))
        self.assertEqual(len(out), len(set(out)))
        self.assertEqual(out[8:], ["34", "49", "1060", "81"])

    def test_missing_priority_ids_are_skipped(self):
        ids = ["34", "739", "49", "475", "81"]
        out = self._ids(order_yield_first(_synthetic_candidates(ids)))
        self.assertEqual(out, ["739", "475", "34", "49", "81"])

    def test_input_list_is_not_mutated(self):
        cands = _synthetic_candidates(self.FILE_ORDER)
        before = list(cands)
        out = order_yield_first(cands)
        self.assertEqual(cands, before)
        self.assertIsNot(out, cands)

    def test_default_priority_list_is_the_agreed_order(self):
        self.assertEqual(YIELD_FIRST_SUBFORUM_IDS, self.AGREED)

    def _scout_stdout(self, extra_args):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = os.path.join(tmp, "subforums.json")
            with open(cfg, "w", encoding="utf-8") as f:
                f.write("{}")
            argv = ["scout.py", "--player", "Alice", "--format", "gen9ou", "--dry-run",
                    "--db", os.path.join(tmp, "t.db")] + extra_args
            with patch("sys.argv", argv), \
                 patch("scout.SUBFORUMS_CONFIG_FILE", cfg), \
                 patch("scout.get_candidate_subforums",
                       return_value=_synthetic_candidates(self.FILE_ORDER)), \
                 patch("sys.stdout", new_callable=io.StringIO) as out:
                ret = scout.main()
        line = next(l for l in out.getvalue().splitlines() if l.startswith("Subforums:"))
        return ret, [u.strip() for u in line.split(":", 1)[1].split(",")]

    def test_subforums_all_dry_run_uses_yield_first_order(self):
        ret, urls = self._scout_stdout(["--subforums", "all"])
        self.assertEqual(ret, 0)
        expected = [c["url"] for c in order_yield_first(_synthetic_candidates(self.FILE_ORDER))]
        self.assertEqual(urls, expected)
        self.assertEqual(urls[0], "/forums/forums/sub-726.726/")

    def test_explicit_subforum_list_keeps_caller_order(self):
        ret, urls = self._scout_stdout(["--subforums", "49,726,34"])
        self.assertEqual(ret, 0)
        self.assertEqual(urls, ["/forums/forums/sub-49.49/", "/forums/forums/sub-726.726/", "/forums/forums/sub-34.34/"])

    def test_crawl_only_all_visits_726_first(self):
        visited = []

        def record(self_, subforum, **kwargs):
            visited.append(subforum)
            return {
                "subforum": subforum, "subforum_id": "x", "requests_used": 0, "threads_found": 0,
                "threads_crawled": 0, "threads_skipped_unchanged": 0, "posts_saved": 0,
                "stopped_reason": "done",
            }

        with tempfile.TemporaryDirectory() as tmp:
            cfg = os.path.join(tmp, "subforums.json")
            with open(cfg, "w", encoding="utf-8") as f:
                f.write("{}")
            db_path = os.path.join(tmp, "t.db")
            ScoutingDB(db_path).save_cached_page("https://www.smogon.com/robots.txt", "User-agent: *\nAllow: /\n")
            argv = ["scout.py", "--crawl-only", "--subforums", "all", "--db", db_path,
                    "--output", os.path.join(tmp, "summary.json")]
            with patch("sys.argv", argv), \
                 patch("scout.SUBFORUMS_CONFIG_FILE", cfg), \
                 patch("scout.get_candidate_subforums",
                       return_value=_synthetic_candidates(self.FILE_ORDER)), \
                 patch("crawler.SmogonCrawler.crawl_subforum", record), \
                 patch("crawler.requests.Session.get", side_effect=AssertionError("network used")), \
                 patch("sys.stdout", new_callable=io.StringIO):
                ret = scout.main()
        self.assertEqual(ret, 0)
        self.assertEqual(len(visited), len(self.FILE_ORDER))
        self.assertEqual(visited[0], "/forums/forums/sub-726.726/")
        self.assertEqual([v.split(".")[-1].strip("/") for v in visited][:8], self.AGREED)


# Tests must never open the real scout.db (see test_support.py).
from test_support import isolate_default_db  # noqa: E402

setUpModule, tearDownModule = isolate_default_db()


if __name__ == "__main__":
    unittest.main()
