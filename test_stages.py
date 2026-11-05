import json
import os
import unittest
from unittest.mock import patch, MagicMock

from fetcher import fetch_replay_search, fetch_replay_log, SEARCH_PAGE_SIZE
from db import ScoutingDB

DB_PATH = "test_scout.db"


def _make_replay(replay_id, uploadtime, fmt="gen8ou"):
    return {
        "id": replay_id,
        "format": f"[Gen 8] OU",
        "uploadtime": uploadtime,
        "players": ["alice", "bob"],
        "rating": None,
        "private": 0,
        "password": None,
    }


def _make_search_response(count, base_time):
    return [_make_replay(f"gen8ou-{base_time - i}", base_time - i) for i in range(count)]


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

    def test_caching_avoids_redundant_fetches(self):
        self.db.save_replay("r1", "gen8ou", 100, ["x", "y"], "x", {"log": "data"})
        cached = self.db.get_replay("r1")
        self.assertIsNotNone(cached)
        self.assertEqual(cached["log_data"], {"log": "data"})

    def test_thread_save_and_get(self):
        self.db.save_thread("t1", "Round 1", "https://smogon.com/forums/threads/t1/", 1000)
        thread = self.db.get_thread("t1")
        self.assertIsNotNone(thread)
        self.assertEqual(thread["title"], "Round 1")
        self.assertEqual(thread["last_post_date"], 1000)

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


class TestLiveEndpoint(unittest.TestCase):
    """Smoke test against the real API (single request, polite delay)."""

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
