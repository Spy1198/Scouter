"""--since applies to the games reported, not only to the search: a forum post can link a replay of any age.
No network, temp DB only."""

import test_support  # noqa: F401  (installs the stdin guard)
import os
import tempfile
import unittest

from db import ScoutingDB
from pipeline import drop_older_than, run_pipeline
from test_pipeline import _make_mock_replay_log

URL = "https://replay.pokemonshowdown.com/"
SINCE = "2026-10-01"  # 1790812800
CUT = 1790812800


class TestDrop(unittest.TestCase):
    def test_upload_time_then_date_and_undated_games_are_kept(self):
        games = [{"id": "old", "uploadtime": CUT - 1}, {"id": "edge", "uploadtime": CUT},
                 {"id": "old-date", "date": "2026-09-30"}, {"id": "new-date", "date": "2026-10-02"},
                 {"id": "post-date", "date": "2026-09-06T10:00:00Z"}, {"id": "undated", "date": None}]
        self.assertEqual([g["id"] for g in drop_older_than(games, CUT)], ["edge", "new-date", "undated"])
        self.assertEqual(drop_older_than(games, 0), games)


class TestPipelineSince(unittest.TestCase):
    def test_old_forum_linked_replay_is_not_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = ScoutingDB(os.path.join(tmp, "t.db"))
            db.save_thread("w1", "SSPL IV - Week 7", "https://www.smogon.com/forums/threads/w1/", CUT + 100)
            for rid, played in (("gen8ou-1", CUT - 86400), ("gen8ou-2", CUT + 86400)):
                db.save_post("p" + rid, "w1", "SorRel", "2026-10-02", f"gg {URL}{rid}", [URL + rid], None, None,
                             "SorRel vs Bob")
                log = _make_mock_replay_log("SorRel", "Bob", winner="SorRel") + f"|t:|{played}\n"
                db.save_replay(rid, "gen8ou", played, ["SorRel", "Bob"], "SorRel",
                               {"id": rid, "uploadtime": played, "log": log, "formatid": "gen8ou"})

            def run(since):
                res = run_pipeline(player="SorRel", format_tier="gen8ou", since=since, db=db, auto_confirm=True,
                                   search_fetcher=lambda **k: [], log_fetcher=lambda *a, **k: {})
                return res, {m["replay_id"] for m in res["confirmed"]}

            res, ids = run(SINCE)
            self.assertEqual(ids, {"gen8ou-2"})
            self.assertEqual((res["stats"]["total_games"], res["stats"]["wins"]), (1, 1))
            self.assertEqual(run(0)[1], {"gen8ou-1", "gen8ou-2"})


if __name__ == "__main__":
    unittest.main()
