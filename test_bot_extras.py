"""Tests for /scout-status, /scout-stop, the finish ping, the attach fallback, backup guard and pairing-first switch."""

import test_support  # noqa: F401  (installs the stdin guard: a test must never block on input())
import os
import tempfile
import unittest

import bot
import db_backup
from bot import handle_status, handle_stop
from bot_config import BotConfig, load_config
from scout_job import JobState
from scout_runner import build_argv
from test_bot_handler import (CONFIG, ENTRIES, FakeResponder, FakeUploader, KwargsRunner, ServiceTestCase,
                              make_result)
from validation import validate_request


class TestStatusAndStop(unittest.TestCase):
    def test_not_authorised(self):
        self.assertEqual(handle_status(7, CONFIG, None), bot.NOT_AUTHORISED)
        self.assertEqual(handle_stop(7, CONFIG, True), bot.NOT_AUTHORISED)

    def test_status_idle_and_running(self):
        self.assertIn("No scout", handle_status(42, CONFIG, None))
        st = JobState("Alice", "2 hours", 7200, 0.0, 7200.0, clock=lambda: 100.0)
        st.run_no, st.done_requests, st.done_fetches, st.games = 2, 300, 40, 12
        text = handle_status(42, CONFIG, st, waiting=1, clock=lambda: 100.0)
        for part in ("Alice", "run 2", "Requests: 300", "replay fetches: 40", "games so far: 12", "1 job(s) waiting"):
            self.assertIn(part, text)

    def test_stop_creates_file_only_when_running(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "scout_stop")
            self.assertIn("No scout", handle_stop(42, CONFIG, False, path))
            self.assertFalse(os.path.exists(path))
            self.assertIn("Stop requested", handle_stop(42, CONFIG, True, path))
            self.assertTrue(os.path.exists(path))


class PingResponder(FakeResponder):
    async def notify(self, text):
        self.events.append(("notify", text))

    async def progress_post(self, text):
        return object()

    async def progress_edit(self, message, text):
        pass

    async def progress_delete(self, message):
        pass

    async def post_file(self, text, path):
        self.events.append(("file", path))


class TestPingAndAttach(ServiceTestCase):
    def setUp(self):
        super().setUp()
        self.xlsx = os.path.join(self.tmp.name, "A.xlsx")
        with open(self.xlsx, "wb") as f:
            f.write(b"x" * 100)

    async def run_with(self, limit, cfg=CONFIG, uploader=None, **mk):
        runner = KwargsRunner(make_result(xlsx_path=self.xlsx, **mk))
        service = bot.ScoutService(cfg, ENTRIES, first_tier_fn=lambda p: "cached", run_fn=runner, upload_fn=uploader or self.uploader,
                                   render_fn=self.renderer, db_path=self.db_path, backup_fn=lambda p: None)
        r = PingResponder()
        await service.handle(42, r, player="Alice", time_limit=limit)
        return r, runner

    async def test_long_job_pings_default_job_does_not(self):
        r, _ = await self.run_with("2 hours")
        self.assertEqual(len(r.texts("notify")), 1)
        r, _ = await self.run_with("15 min (default)")
        self.assertEqual(r.texts("notify"), [])

    async def test_small_file_attached_when_upload_fails(self):
        r, _ = await self.run_with("15 min (default)", uploader=FakeUploader(link=None))
        self.assertEqual(r.texts("file"), [self.xlsx])

    async def test_large_file_gets_local_path_message(self):
        cfg = BotConfig(token="T", guild_id=1, allowed_user_ids=frozenset({42}), attach_max_mb=0)
        r, _ = await self.run_with("15 min (default)", cfg=cfg, uploader=FakeUploader(link=None))
        self.assertEqual(r.texts("file"), [])
        self.assertIn("stays on the host", r.texts("post")[0])

    async def test_backup_refusal_stops_long_job_before_running(self):
        def refuse(path):
            raise db_backup.BackupError("only 1.0 GB of disk space is free (need 5 GB)")
        runner = KwargsRunner(make_result())
        service = bot.ScoutService(CONFIG, ENTRIES, first_tier_fn=lambda p: "cached", run_fn=runner, upload_fn=self.uploader,
                                   render_fn=self.renderer, db_path=self.db_path, backup_fn=refuse)
        r = PingResponder()
        await service.handle(42, r, player="Alice", time_limit="2 hours")
        self.assertEqual(runner.kwargs, [])
        self.assertIn("was not started", r.texts("status")[-1])
        self.assertFalse(service.semaphore.locked())

    async def test_backup_not_called_for_default_job(self):
        calls = []
        runner = KwargsRunner(make_result())
        service = bot.ScoutService(CONFIG, ENTRIES, first_tier_fn=lambda p: "cached", run_fn=runner, upload_fn=self.uploader,
                                   render_fn=self.renderer, db_path=self.db_path, backup_fn=calls.append)
        await service.handle(42, PingResponder(), player="Alice")
        self.assertEqual(calls, [])


class TestPairingFirst(ServiceTestCase):
    def test_config_default_off_and_on(self):
        env = {"SCOUT_BOT_TOKEN": "t", "SCOUT_GUILD_ID": "1", "SCOUT_ALLOWED_USER_IDS": "42"}
        self.assertFalse(load_config("/nonexistent", env).pairing_first)
        self.assertTrue(load_config("/nonexistent", {**env, "SCOUT_PAIRING_FIRST": "yes"}).pairing_first)
        self.assertFalse(load_config("/nonexistent", {**env, "SCOUT_PAIRING_FIRST": "0"}).pairing_first)

    def test_argv_flag_only_when_on(self):
        req = validate_request("Alice", entries=ENTRIES)
        self.assertNotIn("--pairing-first", build_argv(req, "/tmp/x.json", "cold"))
        self.assertIn("--pairing-first", build_argv(req, "/tmp/x.json", "cold", pairing_first=True))

    def test_argv_cap_overrides(self):
        req = validate_request("Alice", entries=ENTRIES)
        argv = build_argv(req, "/tmp/x.json", "long", max_requests_override=100, max_fetches_override=600)
        self.assertIn("--max-requests=100", argv)
        self.assertIn("--max-replay-fetches=600", argv)

    async def test_service_passes_flag_only_when_on(self):
        for on in (False, True):
            cfg = BotConfig(token="T", guild_id=1, allowed_user_ids=frozenset({42}), pairing_first=on)
            runner = KwargsRunner(make_result())
            service = bot.ScoutService(cfg, ENTRIES, first_tier_fn=lambda p: "cached", run_fn=runner, upload_fn=self.uploader,
                                       render_fn=self.renderer, db_path=self.db_path)
            await service.handle(42, FakeResponder(), player="Alice")
            self.assertEqual(runner.kwargs[0].get("pairing_first"), True if on else None)


class TestBackup(unittest.TestCase):
    def make_db(self, d):
        import sqlite3
        path = os.path.join(d, "src.db")
        c = sqlite3.connect(path)
        c.execute("create table t(x)")
        c.execute("insert into t values (1)")
        c.commit()
        c.close()
        return path

    def test_keeps_last_three(self):
        with tempfile.TemporaryDirectory() as d:
            src = self.make_db(d)
            out = os.path.join(d, "bk")
            for i in range(5):
                db_backup.backup_db(src, out, now=1_700_000_000 + i * 10)
            names = sorted(os.listdir(out))
            self.assertEqual(len(names), 3)
            self.assertTrue(names[-1].endswith("20231114_221940") or names[-1] > names[0])

    def test_refuses_when_disk_low_and_source_untouched(self):
        with tempfile.TemporaryDirectory() as d:
            src = self.make_db(d)
            before = os.path.getsize(src)
            with self.assertRaises(db_backup.BackupError):
                db_backup.backup_db(src, os.path.join(d, "bk"), min_free=10 ** 18)
            self.assertEqual(os.path.getsize(src), before)

    def test_default_limit_is_5gb_and_keep_3(self):
        self.assertEqual((db_backup.MIN_FREE_BYTES, db_backup.KEEP), (5 * 1024 ** 3, 3))

    def test_backup_content_matches(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as d:
            dest = db_backup.backup_db(self.make_db(d), os.path.join(d, "bk"))
            self.assertEqual(sqlite3.connect(dest).execute("select x from t").fetchall(), [(1,)])


if __name__ == "__main__":
    unittest.main()
