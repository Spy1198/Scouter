import unittest
from fetcher import fetch_replay_search, fetch_replay_log
from db import ScoutingDB

class TestStages1And2(unittest.TestCase):
    def test_fetcher_and_db(self):
        player = "sapling"
        format_tier = "gen8ou"

        # Test fetching replay search for sapling gen8ou (limit search or fetch small batch)
        replays = fetch_replay_search(player, format_tier, since_timestamp=0)
        self.assertIsInstance(replays, list)
        print(f"Found {len(replays)} replays for {player} in {format_tier}")

        if replays:
            sample_replay = replays[0]
            replay_id = sample_replay.get("id")
            self.assertIsNotNone(replay_id)

            # Test fetching replay log
            log_data = fetch_replay_log(replay_id)
            self.assertIsInstance(log_data, dict)

            # Test DB caching
            db = ScoutingDB("test_scout.db")
            db.save_replay(
                replay_id=replay_id,
                format_tier=sample_replay.get("format", format_tier),
                uploadtime=sample_replay.get("uploadtime", 0),
                players=sample_replay.get("players", []),
                winner=sample_replay.get("winner"),
                log_data=log_data
            )

            cached = db.get_replay(replay_id)
            self.assertIsNotNone(cached)
            self.assertEqual(cached["id"], replay_id)
            self.assertEqual(cached["format"], sample_replay.get("format", format_tier))

            # Test player alts
            db.save_player_alt(player, "sapling_alt")
            alts = db.get_player_alts(player)
            self.assertIn("sapling_alt", alts)

if __name__ == "__main__":
    unittest.main()
