import json
import os
import unittest
from unittest.mock import patch, MagicMock

from fetcher import fetch_replay_search, fetch_replay_log, SEARCH_PAGE_SIZE
from db import ScoutingDB
from parser import parse_replay_log, normalize_forme

DB_PATH = "test_scout.db"


def _make_replay(replay_id, uploadtime, fmt="gen8ou"):
    return {
        "id": replay_id,
        "format": "[Gen 8] OU",
        "uploadtime": uploadtime,
        "players": ["alice", "bob"],
        "rating": None,
        "private": 0,
        "password": None,
    }


def _make_search_response(count, base_time):
    return [_make_replay(f"gen8ou-{base_time - i}", base_time - i) for i in range(count)]


MINIMAL_LOG = (
    "|player|p1|Alice|\n"
    "|player|p2|Bob|\n"
    "|gametype|singles\n"
    "|gen|8\n"
    "|tier|[Gen 8] OU\n"
    "|poke|p1|Landorus-Therian, M|\n"
    "|poke|p1|Clefable, F|\n"
    "|poke|p2|Dragapult, M|\n"
    "|poke|p2|Heatran, M|\n"
    "|teampreview\n"
    "|start\n"
    "|switch|p1a: Lando|Landorus-Therian, M|100/100\n"
    "|-ability|p1a: Lando|Intimidate|boost\n"
    "|switch|p2a: Pult|Dragapult, M|100/100\n"
    "|turn|1\n"
    "|move|p1a: Lando|Earthquake|p2a: Pult\n"
    "|move|p2a: Pult|Shadow Ball|p1a: Lando\n"
    "|-damage|p1a: Lando|70/100\n"
    "|turn|2\n"
    "|move|p1a: Lando|U-turn|p2a: Pult\n"
    "|switch|p1a: Clef|Clefable, F|100/100\n"
    "|-item|p2a: Pult|Choice Specs\n"
    "|move|p2a: Pult|Draco Meteor|p1a: Clef\n"
    "|turn|3\n"
    "|switch|p2a: Tran|Heatran, M|100/100\n"
    "|-item|p2a: Tran|Air Balloon\n"
    "|move|p1a: Clef|Moonblast|p2a: Tran\n"
    "|-enditem|p2a: Tran|Air Balloon\n"
    "|turn|4\n"
    "|win|Alice\n"
)

TERA_LOG = (
    "|player|p1|Zara|\n"
    "|player|p2|Max|\n"
    "|gen|9\n"
    "|tier|[Gen 9] OU\n"
    "|poke|p1|Kyurem|\n"
    "|poke|p1|Gliscor, F|\n"
    "|poke|p2|Raging Bolt|\n"
    "|poke|p2|Great Tusk|\n"
    "|teampreview\n"
    "|start\n"
    "|switch|p1a: Kyurem|Kyurem|100/100\n"
    "|switch|p2a: Bolt|Raging Bolt|100/100\n"
    "|turn|1\n"
    "|-terastallize|p1a: Kyurem|Poison\n"
    "|move|p1a: Kyurem|Freeze-Dry|p2a: Bolt\n"
    "|-terastallize|p2a: Bolt|Ghost\n"
    "|move|p2a: Bolt|Thunderbolt|p1a: Kyurem\n"
    "|turn|2\n"
    "|win|Zara\n"
)

FORME_CHANGE_LOG = (
    "|player|p1|Red|\n"
    "|player|p2|Blue|\n"
    "|gen|8\n"
    "|poke|p1|Aegislash, M|\n"
    "|poke|p2|Darmanitan-Galar, M|\n"
    "|teampreview\n"
    "|start\n"
    "|switch|p1a: Aegis|Aegislash, M|100/100\n"
    "|switch|p2a: Darm|Darmanitan-Galar, M|100/100\n"
    "|turn|1\n"
    "|-formechange|p1a: Aegis|Aegislash-Blade||[from] ability: Stance Change\n"
    "|move|p1a: Aegis|Shadow Ball|p2a: Darm\n"
    "|-formechange|p2a: Darm|Darmanitan-Galar-Zen||[from] ability: Zen Mode\n"
    "|move|p2a: Darm|Ice Punch|p1a: Aegis\n"
    "|turn|2\n"
    "|win|Red\n"
)


class TestFetcherPagination(unittest.TestCase):
    @patch("fetcher.requests.get")
    @patch("fetcher.time.sleep")
    def test_single_page_under_page_size(self, mock_sleep, mock_get):
        page = _make_search_response(10, 2000)
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = page
        resp.raise_for_status = MagicMock()
        mock_get.return_value = resp

        results = fetch_replay_search("alice", "gen8ou")
        self.assertEqual(len(results), 10)
        self.assertEqual(mock_get.call_count, 1)

    @patch("fetcher.requests.get")
    @patch("fetcher.time.sleep")
    def test_multi_page_pagination(self, mock_sleep, mock_get):
        page1 = _make_search_response(SEARCH_PAGE_SIZE, 5000)
        page2 = _make_search_response(20, 5000 - SEARCH_PAGE_SIZE)

        resp1 = MagicMock()
        resp1.status_code = 200
        resp1.json.return_value = page1
        resp1.raise_for_status = MagicMock()

        resp2 = MagicMock()
        resp2.status_code = 200
        resp2.json.return_value = page2
        resp2.raise_for_status = MagicMock()

        mock_get.side_effect = [resp1, resp2]

        results = fetch_replay_search("alice", "gen8ou")
        self.assertEqual(len(results), SEARCH_PAGE_SIZE + 20)
        self.assertEqual(mock_get.call_count, 2)
        second_url = mock_get.call_args_list[1][0][0]
        self.assertIn("before=", second_url)

    @patch("fetcher.requests.get")
    @patch("fetcher.time.sleep")
    def test_since_timestamp_filters(self, mock_sleep, mock_get):
        page = _make_search_response(SEARCH_PAGE_SIZE, 5000)
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = page
        resp.raise_for_status = MagicMock()
        mock_get.return_value = resp

        cutoff = 4980
        results = fetch_replay_search("alice", "gen8ou", since_timestamp=cutoff)
        for r in results:
            self.assertGreaterEqual(r["uploadtime"], cutoff)

    @patch("fetcher.requests.get")
    @patch("fetcher.time.sleep")
    def test_empty_response_stops(self, mock_sleep, mock_get):
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = []
        resp.raise_for_status = MagicMock()
        mock_get.return_value = resp

        results = fetch_replay_search("nobody", "gen8ou")
        self.assertEqual(len(results), 0)
        self.assertEqual(mock_get.call_count, 1)

    @patch("fetcher.requests.get")
    @patch("fetcher.time.sleep")
    def test_rate_limit_retries(self, mock_sleep, mock_get):
        rate_resp = MagicMock()
        rate_resp.status_code = 429

        ok_resp = MagicMock()
        ok_resp.status_code = 200
        ok_resp.json.return_value = _make_search_response(5, 1000)
        ok_resp.raise_for_status = MagicMock()

        mock_get.side_effect = [rate_resp, ok_resp]

        results = fetch_replay_search("alice", "gen8ou")
        self.assertEqual(len(results), 5)
        self.assertEqual(mock_get.call_count, 2)


class TestFetchReplayLog(unittest.TestCase):
    @patch("fetcher.requests.get")
    @patch("fetcher.time.sleep")
    def test_fetch_log_success(self, mock_sleep, mock_get):
        log_data = {"id": "gen8ou-123", "log": "|start|...", "players": ["a", "b"]}
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = log_data
        resp.raise_for_status = MagicMock()
        mock_get.return_value = resp

        result = fetch_replay_log("gen8ou-123")
        self.assertEqual(result["id"], "gen8ou-123")

    @patch("fetcher.requests.get")
    @patch("fetcher.time.sleep")
    def test_fetch_log_404(self, mock_sleep, mock_get):
        resp = MagicMock()
        resp.status_code = 404
        mock_get.return_value = resp

        result = fetch_replay_log("nonexistent-999")
        self.assertEqual(result, {})


class TestScoutingDB(unittest.TestCase):
    def setUp(self):
        if os.path.exists(DB_PATH):
            os.remove(DB_PATH)
        self.db = ScoutingDB(DB_PATH)

    def tearDown(self):
        if os.path.exists(DB_PATH):
            os.remove(DB_PATH)

    def test_save_and_get_replay(self):
        self.db.save_replay("gen8ou-1", "gen8ou", 1000, ["alice", "bob"], "alice", {"log": "..."})
        cached = self.db.get_replay("gen8ou-1")
        self.assertIsNotNone(cached)
        self.assertEqual(cached["id"], "gen8ou-1")
        self.assertEqual(cached["players"], ["alice", "bob"])
        self.assertEqual(cached["winner"], "alice")

    def test_get_replay_returns_none_for_missing(self):
        self.assertIsNone(self.db.get_replay("nonexistent"))

    def test_save_replay_upserts(self):
        self.db.save_replay("gen8ou-1", "gen8ou", 1000, ["a", "b"], "a", {})
        self.db.save_replay("gen8ou-1", "gen8ou", 1000, ["a", "b"], "b", {"updated": True})
        cached = self.db.get_replay("gen8ou-1")
        self.assertEqual(cached["winner"], "b")

    @patch("fetcher.requests.get")
    @patch("fetcher.time.sleep")
    def test_rerun_from_cache_makes_zero_network_requests(self, mock_sleep, mock_get):
        self.db.save_replay("r1", "gen8ou", 100, ["x", "y"], "x", {"log": "data1"})
        self.db.save_replay("r2", "gen8ou", 200, ["x", "y"], "y", {"log": "data2"})

        cached_ids = self.db.get_cached_replay_ids()
        results = []
        for rid in cached_ids:
            cached = self.db.get_replay(rid)
            if cached:
                results.append(cached)

        self.assertEqual(len(results), 2)
        mock_get.assert_not_called()

    def test_thread_save_and_get(self):
        self.db.save_thread("t1", "Round 1", "https://smogon.com/forums/threads/t1/", 1000)
        thread = self.db.get_thread("t1")
        self.assertIsNotNone(thread)
        self.assertEqual(thread["title"], "Round 1")
        self.assertEqual(thread["last_post_date"], 1000)

    def test_thread_needs_recheck_new_thread(self):
        self.assertTrue(self.db.thread_needs_recheck("t_new", 5000))

    def test_thread_needs_recheck_unchanged(self):
        self.db.save_thread("t1", "Round 1", "http://example.com", 1000)
        self.assertFalse(self.db.thread_needs_recheck("t1", 1000))

    def test_thread_needs_recheck_new_posts(self):
        self.db.save_thread("t1", "Round 1", "http://example.com", 1000)
        self.assertTrue(self.db.thread_needs_recheck("t1", 2000))

    def test_thread_recheck_skips_when_no_new_posts(self):
        self.db.save_thread("t1", "Round 1", "http://example.com", 1000)
        self.assertFalse(self.db.thread_needs_recheck("t1", 999))

    def test_player_alts(self):
        self.db.save_player_alt("sapling", "seq_alt")
        self.db.save_player_alt("sapling", "another_alt")
        alts = self.db.get_player_alts("sapling")
        self.assertIn("seq_alt", alts)
        self.assertIn("another_alt", alts)

    def test_player_alts_case_insensitive(self):
        self.db.save_player_alt("Sapling", "SeqAlt")
        alts = self.db.get_player_alts("SAPLING")
        self.assertIn("seqalt", alts)

    def test_duplicate_alt_ignored(self):
        self.db.save_player_alt("seq", "alt1")
        self.db.save_player_alt("seq", "alt1")
        alts = self.db.get_player_alts("seq")
        self.assertEqual(len(alts), 1)


class TestParser(unittest.TestCase):
    def test_basic_parse(self):
        result = parse_replay_log({"log": MINIMAL_LOG, "uploadtime": 1000, "formatid": "gen8ou"})
        self.assertEqual(result["players"], ["Alice", "Bob"])
        self.assertEqual(result["winner"], "Alice")
        self.assertEqual(result["turn_count"], 4)
        self.assertEqual(result["formatid"], "gen8ou")
        self.assertEqual(result["uploadtime"], 1000)

    def test_teams_from_poke_lines(self):
        result = parse_replay_log({"log": MINIMAL_LOG, "uploadtime": 1000, "formatid": "gen8ou"})
        p1_species = [m["species"] for m in result["p1_team"]]
        p2_species = [m["species"] for m in result["p2_team"]]
        self.assertEqual(p1_species, ["Landorus-Therian", "Clefable"])
        self.assertEqual(p2_species, ["Dragapult", "Heatran"])

    def test_moves_extracted(self):
        result = parse_replay_log({"log": MINIMAL_LOG, "uploadtime": 1000, "formatid": "gen8ou"})
        lando = result["p1_team"][0]
        self.assertIn("Earthquake", lando["moves"])
        self.assertIn("U-turn", lando["moves"])

    def test_abilities_extracted(self):
        result = parse_replay_log({"log": MINIMAL_LOG, "uploadtime": 1000, "formatid": "gen8ou"})
        lando = result["p1_team"][0]
        self.assertEqual(lando["ability"], "Intimidate")

    def test_items_extracted(self):
        result = parse_replay_log({"log": MINIMAL_LOG, "uploadtime": 1000, "formatid": "gen8ou"})
        pult = result["p2_team"][0]
        self.assertEqual(pult["item"], "Choice Specs")
        tran = result["p2_team"][1]
        self.assertEqual(tran["item"], "Air Balloon")

    def test_tera_types(self):
        result = parse_replay_log({"log": TERA_LOG, "uploadtime": 2000, "formatid": "gen9ou"})
        kyurem = result["p1_team"][0]
        self.assertEqual(kyurem["tera_type"], "Poison")
        bolt = result["p2_team"][0]
        self.assertEqual(bolt["tera_type"], "Ghost")

    def test_forme_changes_normalized(self):
        result = parse_replay_log({"log": FORME_CHANGE_LOG, "uploadtime": 3000, "formatid": "gen8ou"})
        aegis = result["p1_team"][0]
        self.assertEqual(aegis["species"], "Aegislash")
        self.assertIn("Shadow Ball", aegis["moves"])
        darm = result["p2_team"][0]
        self.assertEqual(darm["species"], "Darmanitan-Galar")
        self.assertIn("Ice Punch", darm["moves"])

    def test_empty_log_returns_none(self):
        self.assertIsNone(parse_replay_log({"log": ""}))
        self.assertIsNone(parse_replay_log({}))

    def test_parse_from_cached_log_data(self):
        cached = {
            "log_data": {"log": MINIMAL_LOG},
            "uploadtime": 1000,
            "formatid": "gen8ou",
        }
        result = parse_replay_log(cached)
        self.assertEqual(result["winner"], "Alice")


class TestNormalizeForme(unittest.TestCase):
    def test_battle_only_formes_collapse(self):
        self.assertEqual(normalize_forme("Aegislash-Blade"), "Aegislash")
        self.assertEqual(normalize_forme("Darmanitan-Galar-Zen"), "Darmanitan-Galar")
        self.assertEqual(normalize_forme("Palafin-Hero"), "Palafin")

    def test_real_formes_kept(self):
        self.assertEqual(normalize_forme("Landorus-Therian"), "Landorus-Therian")
        self.assertEqual(normalize_forme("Urshifu-Rapid-Strike"), "Urshifu-Rapid-Strike")
        self.assertEqual(normalize_forme("Ogerpon-Wellspring"), "Ogerpon-Wellspring")

    def test_star_suffix_stripped(self):
        self.assertEqual(normalize_forme("Zamazenta-*"), "Zamazenta")

    def test_whitespace_stripped(self):
        self.assertEqual(normalize_forme("  Clefable  "), "Clefable")


class TestLiveEndpoint(unittest.TestCase):
    def test_search_returns_expected_shape(self):
        results = fetch_replay_search("sapling", "gen8ou", since_timestamp=1792000000, delay=2.0)
        self.assertIsInstance(results, list)
        if results:
            item = results[0]
            self.assertIn("id", item)
            self.assertIn("uploadtime", item)
            self.assertIn("players", item)
            self.assertIn("format", item)
            self.assertNotIn("winner", item)


if __name__ == "__main__":
    unittest.main()
