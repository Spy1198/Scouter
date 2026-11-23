"""Unit tests for forum discovery (mocked network only)."""

import io
import json
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

from config import DEFAULT_TOURNAMENT_SUBFORUMS, SUBFORUMS_CONFIG_FILE
from crawler import SmogonCrawler
from db import ScoutingDB
from discovery import (
    DISCOVERY_CRITERIA,
    NEEDS_TITLE_FILTER_RULES,
    check_needs_title_filter,
    discover_subforums,
    filter_discovered_subforums,
    is_candidate_subforum,
    parse_subforums_from_html,
    save_subforums_to_json,
)
import scout


TEST_DB_PATH = "test_discovery.db"
TEST_CONFIG_PATH = "test_subforums_output.json"


class TestDiscoveryParsing(unittest.TestCase):
    """Tests for parsing HTML fixture index and filtering candidate subforums."""

    def test_parsing_fixture_index_html_with_three_categories(self):
        """Parsing a fixture index HTML with 3 categories: kept/dropped entries correct.

        Positive control:
          - 'Official Smogon Tournament' in Tournaments (kept, needs_title_filter: False)
          - 'Old Gen Metagames Circuits' in Tournaments (kept, needs_title_filter: True)
          - 'Gen 9 OU Archive' in Past Generations (kept, needs_title_filter: False)
        Negative control:
          - 'Gen 1 OU Archive' in Past Generations (dropped: excluded gen)
          - 'Gen 9 OU Discussion' in Past Generations (dropped: not an archive)
          - 'Firebot Development' in General Discussion (dropped: non-tournament / non-archive)
        """
        fixture_html = """
        <div class="block block--category block--category1">
          <div class="block-header">Tournaments</div>
          <div class="node"><a href="/forums/official-smogon-tournament.463/">Official Smogon Tournament</a></div>
          <div class="node"><a href="/forums/old-gen-metagames-circuits.475/">Old Gen Metagames Circuits</a></div>
        </div>
        <div class="block block--category block--category2">
          <div class="block-header">Past Generations</div>
          <div class="node"><a href="/forums/gen-9-ou-archive.841/">Gen 9 OU Archive</a></div>
          <div class="node"><a href="/forums/gen-1-ou-archive.201/">Gen 1 OU Archive</a></div>
          <div class="node"><a href="/forums/gen-9-ou-discussion.700/">Gen 9 OU Discussion</a></div>
        </div>
        <div class="block block--category block--category3">
          <div class="block-header">General Discussion</div>
          <div class="node"><a href="/forums/firebot.10/">Firebot Development</a></div>
        </div>
        """
        raw = parse_subforums_from_html(fixture_html)
        self.assertEqual(len(raw), 6)

        filtered = filter_discovered_subforums(raw)
        kept_ids = [sf["id"] for sf in filtered]

        # Positive controls
        self.assertIn("463", kept_ids)
        self.assertIn("475", kept_ids)
        self.assertIn("841", kept_ids)

        # Negative controls (must be dropped)
        self.assertNotIn("201", kept_ids, "Gen 1 OU Archive must be dropped (excluded gen 1)")
        self.assertNotIn("700", kept_ids, "Gen 9 OU Discussion must be dropped (not an archive)")
        self.assertNotIn("10", kept_ids, "Firebot Development must be dropped (unrelated category)")

        # Verify attributes of kept entries
        ost = next(sf for sf in filtered if sf["id"] == "463")
        self.assertEqual(ost["name"], "Official Smogon Tournament")
        self.assertEqual(ost["category"], "Tournaments")
        self.assertFalse(ost["needs_title_filter"])

        circuits = next(sf for sf in filtered if sf["id"] == "475")
        self.assertTrue(circuits["needs_title_filter"])

        archive = next(sf for sf in filtered if sf["id"] == "841")
        self.assertEqual(archive["name"], "Gen 9 OU Archive")
        self.assertEqual(archive["category"], "Past Generations")
        self.assertFalse(archive["needs_title_filter"])

    def test_needs_title_filter_rule(self):
        """Verifies mixed forums receive needs_title_filter: True, and default is False."""
        self.assertTrue(check_needs_title_filter("351", "Circuit Tournaments"))
        self.assertTrue(check_needs_title_filter("475", "Old Gen Metagames Circuits"))
        self.assertTrue(check_needs_title_filter("698", "PS Tournaments"))
        self.assertTrue(check_needs_title_filter("999", "Deutsche Meisterschaft"))
        self.assertFalse(check_needs_title_filter("463", "Official Smogon Tournament"))
        self.assertFalse(check_needs_title_filter("841", "Gen 9 OU Archive"))


class TestManualEntriesPreservation(unittest.TestCase):
    """Tests that manual entries are preserved on regeneration."""

    def tearDown(self):
        for path in (TEST_CONFIG_PATH, TEST_CONFIG_PATH + ".bak"):
            if os.path.exists(path):
                os.remove(path)

    def test_manual_entries_preserved_on_regeneration(self):
        """Preserve any existing entries whose id is already present and marked 'manual': true; never delete manual entries."""
        initial_config = {
            "header": {
                "generated_at": "2026-01-01T00:00:00Z",
                "source_url": "https://www.smogon.com/forums/",
                "count": 3,
            },
            "subforums": [
                {
                    "id": "463",
                    "name": "Custom Named OST",
                    "url": "/forums/forums/custom-ost.463/",
                    "category": "Tournaments",
                    "manual": True,
                    "custom_note": "preserved note",
                },
                {
                    "id": "999",
                    "name": "Unlisted Private Tournament",
                    "url": "/forums/forums/unlisted.999/",
                    "category": "Tournaments",
                    "manual": True,
                },
                {
                    "id": "49",
                    "name": "Old Automatic Name",
                    "url": "/forums/forums/old-tour.49/",
                    "category": "Tournaments",
                    "manual": False,
                },
            ],
        }

        with open(TEST_CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(initial_config, f, indent=2)

        discovered = [
            {
                "id": "49",
                "name": "Smogon Tour Newly Discovered",
                "url": "/forums/smogon-tour.49/",
                "category": "Tournaments",
                "needs_title_filter": False,
            },
            {
                "id": "463",
                "name": "Official Smogon Tournament",
                "url": "/forums/official-smogon-tournament.463/",
                "category": "Tournaments",
                "needs_title_filter": False,
            },
            {
                "id": "841",
                "name": "Gen 9 OU Archive",
                "url": "/forums/gen-9-ou-archive.841/",
                "category": "Past Generations",
                "needs_title_filter": False,
            },
        ]

        saved_result = save_subforums_to_json(discovered, output_path=TEST_CONFIG_PATH)

        with open(TEST_CONFIG_PATH, "r", encoding="utf-8") as f:
            reloaded = json.load(f)

        subforums = reloaded["subforums"]
        ids = [s["id"] for s in subforums]

        # Sorted by numeric ID
        self.assertEqual(ids, ["49", "463", "841", "999"])
        self.assertEqual(reloaded["header"]["count"], 4)
        self.assertIn("generated_at", reloaded["header"])

        # Manual entry with overlapping ID preserved
        sf_463 = next(s for s in subforums if s["id"] == "463")
        self.assertTrue(sf_463.get("manual"))
        self.assertEqual(sf_463["name"], "Custom Named OST")
        self.assertEqual(sf_463["custom_note"], "preserved note")

        # Unvisited manual entry never deleted
        sf_999 = next(s for s in subforums if s["id"] == "999")
        self.assertTrue(sf_999.get("manual"))
        self.assertEqual(sf_999["name"], "Unlisted Private Tournament")

        # Non-manual entry updated
        sf_49 = next(s for s in subforums if s["id"] == "49")
        self.assertEqual(sf_49["name"], "Smogon Tour Newly Discovered")


class TestDiscoveryRequestsAndCache(unittest.TestCase):
    """Tests request counts: discover makes exactly 1 request, and 0 when the index page is cached."""

    def setUp(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)
        self.db = ScoutingDB(TEST_DB_PATH)

    def tearDown(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)

    def test_discover_makes_one_request_and_zero_when_cached(self):
        """Discover makes exactly 1 request on empty cache, and 0 requests when cached."""
        crawler = SmogonCrawler(db=self.db, delay=0.0)

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = """
        <div class="block block--category">
          <div class="block-header">Tournaments</div>
          <div class="node"><a href="/forums/official-smogon-tournament.463/">Official Smogon Tournament</a></div>
        </div>
        """
        mock_resp.headers = {"Content-Type": "text/html"}

        # 1. Uncached run -> exactly 1 network request
        with patch.object(crawler.session, "get", return_value=mock_resp) as mock_get:
            self.assertEqual(crawler.request_count, 0)
            discovered = discover_subforums(crawler, save_to_file=False)
            self.assertEqual(len(discovered), 1)
            self.assertEqual(discovered[0]["id"], "463")
            self.assertEqual(crawler.request_count, 1)
            self.assertEqual(mock_get.call_count, 1)

        # 2. Cached run -> exactly 0 network requests
        crawler_cached = SmogonCrawler(db=self.db, delay=0.0)
        with patch.object(crawler_cached.session, "get", side_effect=AssertionError("Network called on cached page!")) as mock_get_fail:
            self.assertEqual(crawler_cached.request_count, 0)
            discovered_cached = discover_subforums(crawler_cached, save_to_file=False)
            self.assertEqual(len(discovered_cached), 1)
            self.assertEqual(discovered_cached[0]["id"], "463")
            self.assertEqual(crawler_cached.request_count, 0)
            self.assertEqual(mock_get_fail.call_count, 0)


class TestCliSubforumsAllAndDiscovery(unittest.TestCase):
    """Tests CLI handling for --discover-subforums and --subforums all."""

    def setUp(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)
        self.db = ScoutingDB(TEST_DB_PATH)

    def tearDown(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)

    def test_subforums_all_without_subforums_json_exits_with_error_and_zero_requests(self):
        """--subforums all without subforums.json exits with an error and zero requests."""
        # Test crawl-only mode
        with patch("os.path.isfile", return_value=False), \
             patch("sys.argv", ["scout.py", "--crawl-only", "--subforums", "all"]), \
             patch("sys.stderr", new_callable=io.StringIO) as mock_stderr:
            with patch("crawler.SmogonCrawler.crawl", side_effect=AssertionError("Crawl called unexpectedly!")):
                ret = scout.main()
                self.assertEqual(ret, 1)
                err_msg = mock_stderr.getvalue()
                self.assertIn("is missing", err_msg)
                self.assertIn("Cannot resolve '--subforums all'", err_msg)

        # Test player mode
        with patch("os.path.isfile", return_value=False), \
             patch("sys.argv", ["scout.py", "--player", "Alice", "--format", "gen9ou", "--subforums", "all"]), \
             patch("sys.stderr", new_callable=io.StringIO) as mock_stderr:
            with patch("pipeline.run_pipeline", side_effect=AssertionError("Pipeline called unexpectedly!")):
                ret = scout.main()
                self.assertEqual(ret, 1)
                err_msg = mock_stderr.getvalue()
                self.assertIn("is missing", err_msg)
                self.assertIn("Cannot resolve '--subforums all'", err_msg)

    def test_explicit_subforum_ids_work_without_subforums_json(self):
        """Existing --subforums behaviour with explicit ids must not change when subforums.json is missing."""
        with patch("os.path.isfile", side_effect=lambda path: False if "subforums.json" in path else True):
            with patch("sys.argv", ["scout.py", "--player", "Alice", "--format", "gen9ou", "--dry-run", "--subforums", "463"]):
                with patch("sys.stdout", new_callable=io.StringIO) as mock_stdout:
                    ret = scout.main()
                    self.assertEqual(ret, 0)
                    out = mock_stdout.getvalue()
                    self.assertIn("463", out)

    def test_discover_subforums_dry_run_uncached_prints_message(self):
        """Dry-run makes zero requests and prints 'would fetch https://www.smogon.com/forums/ (1 request)'."""
        with patch("sys.argv", ["scout.py", "--discover-subforums", "--dry-run", "--db", TEST_DB_PATH]), \
             patch("sys.stdout", new_callable=io.StringIO) as mock_stdout:
            with patch("crawler.SmogonCrawler.fetch_url", side_effect=AssertionError("Fetch called in dry-run")):
                ret = scout.main()
                self.assertEqual(ret, 0)
                out = mock_stdout.getvalue().strip()
                self.assertEqual(out, "would fetch https://www.smogon.com/forums/ (1 request)")

    def test_discover_subforums_dry_run_cached_uses_cache_with_zero_requests(self):
        """If the cached index page exists, use it and make zero requests."""
        self.db.save_cached_page("https://www.smogon.com/forums/", """
        <div class="block block--category">
          <div class="block-header">Tournaments</div>
          <div class="node"><a href="/forums/official-smogon-tournament.463/">Official Smogon Tournament</a></div>
        </div>
        """)
        with patch("sys.argv", ["scout.py", "--discover-subforums", "--dry-run", "--db", TEST_DB_PATH]), \
             patch("sys.stdout", new_callable=io.StringIO) as mock_stdout:
            with patch("requests.Session.get", side_effect=AssertionError("Network call attempted")):
                ret = scout.main()
                self.assertEqual(ret, 0)
                out = mock_stdout.getvalue()
                self.assertIn("[DRY RUN] Discovered 1 subforums from cache", out)


class TestDiscoverySafetyFixes(unittest.TestCase):
    """Tests for safety fixes in save_subforums_to_json:
    - Legacy entries (plain URL strings, dicts without 'manual') treated as manual and survive regeneration.
    - .bak backup creation and overwrite.
    - Empty discovery result leaves file untouched (positive control: non-empty result does write).
    """

    def setUp(self):
        self.test_output = "test_subforums_safety.json"
        self.test_bak = self.test_output + ".bak"
        self._cleanup()

    def tearDown(self):
        self._cleanup()

    def _cleanup(self):
        for p in [self.test_output, self.test_bak]:
            if os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass

    def test_legacy_string_list_survives_regeneration(self):
        """Legacy string list survives regeneration:
        - String converted to {"id": <trailing number>, "name": "", "url": <string>, "manual": true}.
        - If the same id is in newly discovered list, discovered entry wins but keeps "manual": true.
        """
        legacy_data = [
            "/forums/forums/smogon-tour.49/",
            "/forums/forums/unlisted-legacy.999/",
        ]
        with open(self.test_output, "w", encoding="utf-8") as f:
            json.dump(legacy_data, f, indent=2)

        discovered = [
            {
                "id": "49",
                "name": "Smogon Tour Discovered",
                "url": "/forums/smogon-tour.49/",
                "category": "Tournaments",
                "needs_title_filter": False,
            },
            {
                "id": "100",
                "name": "Brand New Tourney",
                "url": "/forums/brand-new.100/",
                "category": "Tournaments",
                "needs_title_filter": False,
            },
        ]

        save_subforums_to_json(discovered, output_path=self.test_output)

        with open(self.test_output, "r", encoding="utf-8") as f:
            reloaded = json.load(f)

        subforums = reloaded["subforums"]
        sf_map = {s["id"]: s for s in subforums}

        # 1. Matching legacy string entry (49): discovered wins (name, category, etc.) but keeps manual: True
        self.assertIn("49", sf_map)
        self.assertEqual(sf_map["49"]["name"], "Smogon Tour Discovered")
        self.assertEqual(sf_map["49"]["category"], "Tournaments")
        self.assertEqual(sf_map["49"]["url"], "/forums/smogon-tour.49/")
        self.assertTrue(sf_map["49"].get("manual"))

        # 2. Non-matching legacy string entry (999): converted and preserved with manual: True
        self.assertIn("999", sf_map)
        self.assertEqual(sf_map["999"]["name"], "")
        self.assertEqual(sf_map["999"]["url"], "/forums/forums/unlisted-legacy.999/")
        self.assertTrue(sf_map["999"].get("manual"))

        # 3. New entry (100): normal discovered entry without manual flag
        self.assertIn("100", sf_map)
        self.assertEqual(sf_map["100"]["name"], "Brand New Tourney")
        self.assertFalse(sf_map["100"].get("manual", False))

    def test_legacy_dict_without_manual_key_treated_as_manual(self):
        """Legacy dicts without 'manual' key in existing subforums.json are treated as manual."""
        initial_config = {
            "header": {"count": 2},
            "subforums": [
                {
                    "id": "777",
                    "name": "Old Dict Unlisted",
                    "url": "/forums/old-dict.777/",
                },
                {
                    "id": "49",
                    "name": "Old Name",
                    "url": "/forums/old.49/",
                },
            ],
        }
        with open(self.test_output, "w", encoding="utf-8") as f:
            json.dump(initial_config, f, indent=2)

        discovered = [
            {
                "id": "49",
                "name": "Smogon Tour",
                "url": "/forums/smogon-tour.49/",
                "category": "Tournaments",
            }
        ]

        save_subforums_to_json(discovered, output_path=self.test_output)

        with open(self.test_output, "r", encoding="utf-8") as f:
            reloaded = json.load(f)

        sf_map = {s["id"]: s for s in reloaded["subforums"]}
        self.assertTrue(sf_map["777"].get("manual"))
        self.assertEqual(sf_map["777"]["name"], "Old Dict Unlisted")

        self.assertTrue(sf_map["49"].get("manual"))
        self.assertEqual(sf_map["49"]["name"], "Smogon Tour")

    def test_bak_file_created_and_overwritten(self):
        """Before writing, if output_path exists, copies it to output_path + .bak (overwriting previous .bak)."""
        # Step 1: Initial existing file
        initial_content = {"version": "initial_data"}
        with open(self.test_output, "w", encoding="utf-8") as f:
            json.dump(initial_content, f)

        # Pre-create a stale .bak file to verify overwrite
        with open(self.test_bak, "w", encoding="utf-8") as f:
            json.dump({"version": "stale_bak"}, f)

        discovered_1 = [{"id": "1", "name": "Tourney 1", "url": "/t.1/"}]
        save_subforums_to_json(discovered_1, output_path=self.test_output)

        # .bak must exist and contain initial_content (overwriting stale_bak)
        self.assertTrue(os.path.exists(self.test_bak))
        with open(self.test_bak, "r", encoding="utf-8") as f:
            bak_data_1 = json.load(f)
        self.assertEqual(bak_data_1, initial_content)

        # Step 2: Next write updates .bak to what was in output_path
        discovered_2 = [{"id": "2", "name": "Tourney 2", "url": "/t.2/"}]
        save_subforums_to_json(discovered_2, output_path=self.test_output)

        with open(self.test_bak, "r", encoding="utf-8") as f:
            bak_data_2 = json.load(f)
        # Previous output_path had subforum 1
        bak_ids = [s["id"] for s in bak_data_2["subforums"]]
        self.assertIn("1", bak_ids)
        self.assertNotIn("2", bak_ids)

    def test_empty_discovery_leaves_file_untouched_and_positive_control(self):
        """If filtered list is empty, do NOT write; log warning and return existing data unchanged.
        Positive control: non-empty result does write.
        """
        initial_data = {
            "header": {"count": 1, "generated_at": "2026-01-01T00:00:00Z"},
            "subforums": [{"id": "463", "name": "OST", "url": "/forums/ost.463/", "manual": True}],
        }
        with open(self.test_output, "w", encoding="utf-8") as f:
            json.dump(initial_data, f)
        original_mtime = os.path.getmtime(self.test_output)

        # Empty discovery result
        with self.assertLogs("discovery", level="WARNING") as log_cm:
            ret = save_subforums_to_json([], output_path=self.test_output)

        # Returns existing data unchanged
        self.assertEqual(ret, initial_data)

        # Verify warning was logged
        self.assertTrue(any("empty" in msg for msg in log_cm.output))

        # Verify file on disk is untouched
        with open(self.test_output, "r", encoding="utf-8") as f:
            current_content = json.load(f)
        self.assertEqual(current_content, initial_data)
        self.assertEqual(os.path.getmtime(self.test_output), original_mtime)

        # Verify .bak was NOT created
        self.assertFalse(os.path.exists(self.test_bak))

        # Positive control: non-empty discovery does write and creates .bak
        discovered = [{"id": "841", "name": "Gen 9 OU Archive", "url": "/forums/archive.841/"}]
        ret_positive = save_subforums_to_json(discovered, output_path=self.test_output)

        self.assertNotEqual(ret_positive, initial_data)
        with open(self.test_output, "r", encoding="utf-8") as f:
            updated_content = json.load(f)
        updated_ids = [s["id"] for s in updated_content["subforums"]]
        self.assertIn("841", updated_ids)
        self.assertIn("463", updated_ids)  # Manual entry preserved

        # .bak is created and contains initial_data
        self.assertTrue(os.path.exists(self.test_bak))
        with open(self.test_bak, "r", encoding="utf-8") as f:
            bak_content = json.load(f)
        self.assertEqual(bak_content, initial_data)


# Tests must never open the real scout.db (see test_support.py).
from test_support import isolate_default_db  # noqa: E402

setUpModule, tearDownModule = isolate_default_db()


if __name__ == "__main__":
    unittest.main()
