"""Replay-roundup threads are never read, like usage-stats threads; match threads with replay tags still are."""
import test_support  # noqa: F401  (stdin guard)
import os
import sqlite3
import tempfile
import unittest

from crawler import usage_skipped
from db import ScoutingDB
from usage_threads import USAGE_THREAD_IDS_SQL, is_roundup_title, is_skipped_title, register

ROUNDUPS = [
    "The World Cup of Pokémon 2026 - Replays",
    "SCL VI - Replays",
    "SS OU Tournament Replays",
    "(2023-current) RU Tournament Replays",
    "MOMPL III - Administrative Decisions + Replays",
    "Chubbins' Archive of Restored Replays",
    "Smogon Tour Playoffs - Replay Archive",
    "Smogon Classic Playoffs - Log & Replay Archive",
    "Smogon's Official Ladder Tournament XI - Replay Thread",
    "Smogon's Official Ladder Tournament XIII - Replays Thread",
    "Some Cup - Replays - Won by Somebody",
    "Some Cup - Replays [Won by Somebody]",
    "OUPL X - Replays and Usage Stats",
    "FCL XIV - Replays & Usage Stats",
    "Some League - Replays & Schedules",
]
MATCH_THREADS = [
    "SS OU Last Chance #3: Round 6 [Replays Mandatory]",
    "Smogon Masters IV - Round 6 [3-2]",
    "Smogon Masters I - Round 9, Bracket B [6-2 bracket, REPLAYS NEEDED]",
    "SS OU Summer Seasonal #4: Round 12 (REPLAYS REQUIRED)",
    "PU Swiss V - Round 5 (Replays Mandatory)",
    "PU Swiss V - Round 2 (Replay Mandatory) Rotom-Heat is Banned",
    "PU Swiss V - Top Cut (Round of 16) REPLAYS REQUIRED",
    "Monotype Winter Seasonals 2026 - Round 10 - REPLAYS MANDATORY",
    "UU Last Chance Qualifier II - Round Two [No Johns] [Replays Are Mandatory]",
    "Ubers Summer Seasonal IX - Round 9 (loser side only) (POST YOUR REPLAYS)",
    "Some Cup - Round 3 - Mandatory Replays",
    "Some Cup - Round 3 - Replays Required",
    "Some Cup - Round 3 - Replays and screenshots required",
    "Monotype Last Chance Round 2 [REPLAYS MANDATORY",
    "Replay Outage",
    "The World Cup of Pokémon 2026 - Qualifiers (R2 @ 242)",
    "The World Cup of Pokémon 2026 - Round One",
    "The World Cup of Pokémon 2026 - Quarterfinals",
    "The World Cup of Pokémon 2026 - Semifinals",
    "The World Cup of Pokémon 2026 - Finals [Won by Team Latin America]",
]


class RoundupTitles(unittest.TestCase):
    def test_roundups_are_skipped(self):
        for title in ROUNDUPS:
            self.assertTrue(is_skipped_title(title), title)

    def test_match_threads_are_read(self):
        for title in MATCH_THREADS:
            self.assertFalse(is_skipped_title(title), title)
            self.assertFalse(is_roundup_title(title), title)

    def test_sql_database_reads_and_crawler_use_the_same_rule(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = ScoutingDB(os.path.join(tmp.name, "r.db"))
        titles = ROUNDUPS + MATCH_THREADS
        for i, title in enumerate(titles):
            db.save_thread(str(i), title, "url", 1)
            db.save_post(f"p{i}", str(i), "a", "1", "c", ["https://replay.pokemonshowdown.com/gen8ou-1"], None, "u", "t")
        skipped = {str(i) for i in range(len(ROUNDUPS))}
        with sqlite3.connect(db.db_path) as conn:
            register(conn)
            self.assertEqual({r[0] for r in conn.execute(USAGE_THREAD_IDS_SQL)}, skipped)
        read = {str(i) for i in range(len(titles))} - skipped
        self.assertEqual({p["thread_id"] for p in db.get_all_posts()}, read)
        self.assertEqual({p["thread_id"] for p in db.get_posts_with_replay_links()}, read)
        self.assertEqual(db.get_posts_for_thread("0"), [])
        self.assertIsNone(db.get_post("p0"))
        self.assertTrue(usage_skipped(db, ROUNDUPS[0]))
        self.assertTrue(usage_skipped(db, "", "0"))  # by the stored title
        self.assertFalse(usage_skipped(db, MATCH_THREADS[0]))


if __name__ == "__main__":
    unittest.main()
