"""Tests for role-based access to the bot: SCOUT_ROLE_ID, role limits, per-user job/cooldown/queue rules.

Owners (SCOUT_ALLOWED_USER_IDS) keep every command and are exempt from the role limits. Members with the
configured role may use /scout and /scout-status, and may stop only their own job. No network, no Discord.
"""
import test_support  # noqa: F401  (installs the stdin guard: a test must never block on input())
import asyncio
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import bot
from bot import (NOT_AUTHORISED, NOT_YOUR_JOB, ROLE_LIMIT_MESSAGE, ScoutService, handle_alt_remove,
                 handle_scout_request, handle_status, handle_stop, member_role_ids)
from bot_config import (ConfigError, BotConfig, has_scout_role, is_authorised, is_owner, load_config)
from scout_job import JobOutcome
from sheet_menu import SheetSelectView, make_sheet_menu
from test_bot_extras import PingResponder
from test_bot_handler import (ENTRIES, XLSX, FakeRenderer, FakeResponder, FakeRunner, FakeUploader, make_result,
                              make_results, settle)

ROLE = 111111111111111111
OWNER, MEMBER, OTHER_MEMBER, STRANGER = 42, 100, 101, 7
CFG = BotConfig(token="TOKEN-SECRET", guild_id=1, allowed_user_ids=frozenset({OWNER}), role_id=ROLE,
                max_queue=2, cooldown_seconds=600.0)
NO_ROLE_CFG = BotConfig(token="TOKEN-SECRET", guild_id=1, allowed_user_ids=frozenset({OWNER}))
ROLES = (555, ROLE)


class TestRoleConfig(unittest.TestCase):
    ENV = {"SCOUT_BOT_TOKEN": "TOKEN-SECRET", "SCOUT_GUILD_ID": "1", "SCOUT_ALLOWED_USER_IDS": "42"}

    def load(self, **extra):
        return load_config(env_path="/nonexistent/bot.env", environ={**self.ENV, **extra})

    def test_defaults_leave_the_role_feature_off(self):
        c = self.load()
        self.assertIsNone(c.role_id)
        self.assertEqual((c.max_queue, c.cooldown_seconds), (5, 600.0))

    def test_role_and_limits_are_read(self):
        c = self.load(SCOUT_ROLE_ID=str(ROLE), SCOUT_MAX_QUEUE="3", SCOUT_USER_COOLDOWN_MINUTES="0")
        self.assertEqual((c.role_id, c.max_queue, c.cooldown_seconds), (ROLE, 3, 0.0))

    def test_bad_values_are_refused_without_echoing_them(self):
        for name, value in (("SCOUT_ROLE_ID", "not-a-number"), ("SCOUT_ROLE_ID", "-5"), ("SCOUT_MAX_QUEUE", "0"),
                            ("SCOUT_MAX_QUEUE", "999"), ("SCOUT_MAX_QUEUE", "x"), ("SCOUT_USER_COOLDOWN_MINUTES", "9999"),
                            ("SCOUT_USER_COOLDOWN_MINUTES", "1.5")):
            with self.assertRaises(ConfigError, msg=(name, value)) as cm:
                self.load(**{name: value})
            if not value.lstrip("-").isdigit():
                self.assertNotIn(value, str(cm.exception))

    def test_the_owner_list_is_still_required(self):
        with self.assertRaises(ConfigError):
            load_config(env_path="/nonexistent/bot.env",
                        environ={"SCOUT_BOT_TOKEN": "t", "SCOUT_GUILD_ID": "1", "SCOUT_ROLE_ID": str(ROLE)})

    def test_authorisation_rules(self):
        self.assertTrue(is_owner(OWNER, CFG))
        self.assertFalse(is_owner(MEMBER, CFG))
        self.assertTrue(is_authorised(OWNER, CFG))
        self.assertTrue(is_authorised(MEMBER, CFG, ROLES))
        self.assertFalse(is_authorised(MEMBER, CFG, (555,)))
        self.assertFalse(is_authorised(STRANGER, CFG))
        self.assertFalse(is_authorised(MEMBER, NO_ROLE_CFG, ROLES))  # no role configured: owners only
        self.assertTrue(has_scout_role(CFG, ROLES))
        self.assertFalse(has_scout_role(NO_ROLE_CFG, ROLES))

    def test_member_role_ids_reads_the_interaction(self):
        i = MagicMock()
        i.user.roles = [MagicMock(id=1), MagicMock(id=ROLE)]
        self.assertEqual(member_role_ids(i), (1, ROLE))
        i.user = MagicMock(spec=["id"])  # a plain User (DM) has no roles
        self.assertEqual(member_role_ids(i), ())


class TestHandlers(unittest.TestCase):
    def request(self, user, roles=(), **kw):
        return handle_scout_request(user, CFG, player="Alice", entries=ENTRIES, role_ids=roles, **kw)

    def test_who_may_scout(self):
        self.assertTrue(self.request(OWNER)[0])
        self.assertTrue(self.request(MEMBER, ROLES)[0])
        self.assertEqual(self.request(MEMBER, (555,))[:2], (False, NOT_AUTHORISED))
        self.assertEqual(self.request(STRANGER)[:2], (False, NOT_AUTHORISED))

    def test_role_members_are_capped_at_one_hour(self):
        for ok_label in (None, "15 min (default)", "30 min", "1 hour"):
            self.assertTrue(self.request(MEMBER, ROLES, time_limit=ok_label)[0], ok_label)
        for bad in ("2 hours", "4 hours", "Until done"):
            ok, msg, req = self.request(MEMBER, ROLES, time_limit=bad)
            self.assertEqual((ok, msg, req), (False, ROLE_LIMIT_MESSAGE, None), bad)

    def test_owners_keep_every_time_limit(self):
        for label in ("2 hours", "4 hours", "Until done"):
            self.assertTrue(self.request(OWNER, time_limit=label)[0], label)

    def test_alt_remove_is_owner_only(self):
        self.assertEqual(handle_alt_remove(MEMBER, CFG, player="a", alt="b"), NOT_AUTHORISED)
        self.assertEqual(handle_alt_remove(STRANGER, CFG, player="a", alt="b"), NOT_AUTHORISED)

    def test_status(self):
        self.assertEqual(handle_status(MEMBER, CFG, None, role_ids=ROLES), "No scout is running right now.")
        self.assertEqual(handle_status(OWNER, CFG, None), "No scout is running right now.")
        self.assertEqual(handle_status(STRANGER, CFG, None), NOT_AUTHORISED)
        self.assertEqual(handle_status(MEMBER, CFG, None, role_ids=(555,)), NOT_AUTHORISED)

    def test_stop_matrix(self):
        with tempfile.TemporaryDirectory() as d:
            stop = os.path.join(d, "stop")
            self.assertEqual(handle_stop(STRANGER, CFG, True, stop), NOT_AUTHORISED)
            self.assertEqual(handle_stop(MEMBER, CFG, True, stop, role_ids=(555,), job_user_id=MEMBER), NOT_AUTHORISED)
            self.assertEqual(handle_stop(MEMBER, CFG, False, stop, role_ids=ROLES), "No scout is running right now.")
            self.assertEqual(handle_stop(MEMBER, CFG, True, stop, role_ids=ROLES, job_user_id=OTHER_MEMBER), NOT_YOUR_JOB)
            self.assertEqual(handle_stop(MEMBER, CFG, True, stop, role_ids=ROLES, job_user_id=OWNER), NOT_YOUR_JOB)
            self.assertFalse(os.path.exists(stop))  # refused stops create nothing
            self.assertTrue(handle_stop(MEMBER, CFG, True, stop, role_ids=ROLES, job_user_id=MEMBER).startswith("Stop requested"))
            self.assertTrue(os.path.exists(stop))
            os.remove(stop)
            self.assertTrue(handle_stop(OWNER, CFG, True, stop, job_user_id=MEMBER).startswith("Stop requested"))
            self.assertTrue(os.path.exists(stop))


class ServiceCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = os.path.join(self.tmp.name, "absent.db")
        self.stop_file = os.path.join(self.tmp.name, "stop")
        self.now = [1000.0]
        self.runner = FakeRunner()

    def service(self, **kw):
        args = dict(run_fn=self.runner, upload_fn=FakeUploader(), render_fn=FakeRenderer(), db_path=self.db_path,
                    stop_file=self.stop_file, clock=lambda: self.now[0])
        args.update(kw)
        return ScoutService(CFG, ENTRIES, first_tier_fn=lambda p: "cached", **args)

    async def go(self, service, user, roles=ROLES, **params):
        r = PingResponder()  # also handles the progress messages of multi-run jobs
        params.setdefault("player", "Alice")
        await service.handle(user, r, role_ids=roles if user != OWNER else (), **params)
        return r

    def gated(self):
        gates, calls = [], []

        async def run(request, *, timeout, **kw):
            gate = asyncio.Event()
            gates.append(gate)
            calls.append(request.player)
            await gate.wait()
            return make_result(results=make_results(target_player=request.player))

        return run, gates, calls


class TestPerUserLimits(ServiceCase):
    async def test_second_job_from_the_same_member_is_refused_while_running_or_queued(self):
        run, gates, calls = self.gated()
        s = self.service(run_fn=run)
        a = asyncio.create_task(self.go(s, MEMBER, player="A"))
        await settle()
        r2 = await self.go(s, MEMBER, player="B")
        self.assertEqual(r2.kinds(), ["reject"])
        self.assertIn("already have a scout", r2.texts("reject")[0])
        gates[0].set()
        await a
        self.assertEqual(calls, ["A"])

    async def test_a_queued_member_job_also_blocks_a_second(self):
        run, gates, calls = self.gated()
        s = self.service(run_fn=run)
        o = asyncio.create_task(self.go(s, OWNER, player="O"))
        await settle()
        m = asyncio.create_task(self.go(s, MEMBER, player="M1"))
        await settle()
        r = await self.go(s, MEMBER, player="M2")
        self.assertIn("already have a scout", r.texts("reject")[0])
        for g in range(2):
            await settle()
            gates[g].set()
        await asyncio.gather(o, m)

    async def test_owner_is_exempt_from_one_job_and_cooldown(self):
        run, gates, calls = self.gated()
        s = self.service(run_fn=run)
        tasks = [asyncio.create_task(self.go(s, OWNER, player=p)) for p in "ABC"]
        await settle()
        self.assertEqual(s.waiting, 2)  # three owner jobs: one running, two queued, none refused
        for i in range(3):
            await settle()
            gates[i].set()
        await asyncio.gather(*tasks)
        self.assertEqual(calls, ["A", "B", "C"])

    async def test_user_slot_is_freed_after_the_job(self):
        s = self.service()
        await self.go(s, MEMBER)
        self.assertNotIn(MEMBER, s.active_users)

    async def test_user_slot_is_freed_after_a_crash(self):
        self.runner.exc = RuntimeError("boom")
        s = self.service()
        with self.assertLogs("scout.bot", level="ERROR"):
            await self.go(s, MEMBER)
        self.assertNotIn(MEMBER, s.active_users)
        self.assertNotIn(MEMBER, s.cooldown_until)


class TestCooldown(ServiceCase):
    async def test_finished_job_starts_the_cooldown_then_it_expires(self):
        s = self.service()
        ok = await self.go(s, MEMBER)
        self.assertTrue(ok.texts("status")[-1].startswith("Scout results"))
        r = await self.go(s, MEMBER)
        self.assertEqual(r.kinds(), ["reject"])
        self.assertEqual(r.texts("reject")[0], "You can scout again in 10 min.")
        self.now[0] += 301
        self.assertEqual((await self.go(s, MEMBER)).texts("reject"), ["You can scout again in 5 min."])
        self.now[0] += 300
        again = await self.go(s, MEMBER)
        self.assertEqual(again.kinds()[0], "defer")

    async def test_other_members_are_not_affected(self):
        s = self.service()
        await self.go(s, MEMBER)
        r = await self.go(s, OTHER_MEMBER)
        self.assertEqual(r.kinds()[0], "defer")

    async def test_owner_never_gets_a_cooldown(self):
        s = self.service()
        await self.go(s, OWNER)
        self.assertNotIn(OWNER, s.cooldown_until)
        self.assertEqual((await self.go(s, OWNER)).kinds()[0], "defer")

    async def test_failed_job_does_not_start_a_cooldown(self):
        self.runner.result = make_result(problems=("timeout",), exit_code=1, xlsx_path="")
        s = self.service()
        r = await self.go(s, MEMBER)
        self.assertNotIn("Scout results", r.texts("status")[-1])
        self.assertNotIn(MEMBER, s.cooldown_until)

    async def test_refused_request_does_not_start_a_cooldown(self):
        s = self.service()
        for kw in ({"player": "bad/name"}, {"time_limit": "Until done"}):
            r = await self.go(s, MEMBER, **kw)
            self.assertEqual(r.kinds(), ["reject"])
        self.assertNotIn(MEMBER, s.cooldown_until)
        self.assertNotIn(MEMBER, s.active_users)

    async def test_stopped_job_does_not_start_a_cooldown(self):
        stopped = JobOutcome(result=make_result(problems=("crawl_capped",)), runs=1, elapsed=60.0,
                             stop_reason="stopped", multi=True, limit_label="30 min")
        s = self.service()
        with patch.object(bot, "run_job", AsyncMock(return_value=stopped)):
            r = await self.go(s, MEMBER, time_limit="30 min")
        self.assertTrue(any("stopped by the stop file" in t for t in r.texts("status")), r.texts("status"))
        self.assertNotIn(MEMBER, s.cooldown_until)  # the report is still posted, but the member may retry at once

    async def test_a_job_that_ran_to_the_end_does_start_it(self):
        done = JobOutcome(result=make_result(), runs=1, elapsed=60.0, stop_reason="done", multi=True,
                          limit_label="30 min")
        s = self.service()
        with patch.object(bot, "run_job", AsyncMock(return_value=done)):
            await self.go(s, MEMBER, time_limit="30 min")
        self.assertIn(MEMBER, s.cooldown_until)

    async def test_cooldown_zero_disables_it(self):
        cfg = BotConfig(token="t", guild_id=1, allowed_user_ids=frozenset({OWNER}), role_id=ROLE, cooldown_seconds=0.0)
        s = ScoutService(cfg, ENTRIES, first_tier_fn=lambda p: "cached", run_fn=self.runner, upload_fn=FakeUploader(), render_fn=FakeRenderer(),
                         db_path=self.db_path, stop_file=self.stop_file)
        await self.go(s, MEMBER)
        self.assertNotIn(MEMBER, s.cooldown_until)


class TestQueueMessages(ServiceCase):
    async def test_queue_full_refuses_members_not_owners(self):
        run, gates, calls = self.gated()
        s = self.service(run_fn=run)  # max_queue = 2
        first = asyncio.create_task(self.go(s, OWNER, player="O1"))
        await settle()
        q = [asyncio.create_task(self.go(s, u, player=f"P{u}")) for u in (MEMBER, OTHER_MEMBER)]
        await settle()
        self.assertEqual(s.waiting, 2)
        third = await self.go(s, 102, player="Late")
        self.assertEqual(third.texts("reject"), ["The queue is full (2 waiting). Try again later."])
        owner_extra = asyncio.create_task(self.go(s, OWNER, player="O2"))
        await settle()
        self.assertEqual(s.waiting, 3)  # owners are not limited
        for i in range(4):
            await settle()
            if i < len(gates):
                gates[i].set()
        await asyncio.gather(first, owner_extra, *q)

    async def test_you_are_n_in_line_with_an_estimate(self):
        run, gates, calls = self.gated()
        s = self.service(run_fn=run)
        o = asyncio.create_task(self.go(s, OWNER, player="O", time_limit="1 hour"))
        await settle()
        s.job_deadline = self.now[0] + 1800  # the running job has 30 minutes left
        m1 = PingResponder()
        t1 = asyncio.create_task(s.handle(MEMBER, m1, player="M1", time_limit="30 min", role_ids=ROLES))
        await settle()
        m2 = PingResponder()
        t2 = asyncio.create_task(s.handle(OTHER_MEMBER, m2, player="M2", role_ids=ROLES))
        await settle()
        self.assertEqual(m1.texts("status")[0], "You are #1 in line. Estimated wait: up to 30 min.")
        self.assertTrue(m2.texts("status")[0].startswith("You are #2 in line. Estimated wait: up to "))
        self.assertNotIn("Queued", " ".join(m1.texts("status") + m2.texts("status")))
        for i in range(3):
            while len(gates) <= i:  # the next job starts only after the one before it ends: slower on a busy machine
                await settle()
            gates[i].set()
        await asyncio.gather(o, t1, t2)

    async def test_the_first_job_is_not_queued(self):
        r = await self.go(self.service(), MEMBER)
        self.assertFalse(any("in line" in t for t in r.texts("status")))


class TestQueueCapHoldsUnderConcurrency(ServiceCase):
    """Found in the code review: the slot used to be counted only after responder.defer(), so simultaneous requests
    all passed the queue-full check."""

    async def test_simultaneous_requests_cannot_overshoot_the_queue_cap(self):
        class SlowDefer(PingResponder):
            async def defer(self):
                await asyncio.sleep(0)
                await asyncio.sleep(0)
                await super().defer()

        run, gates, calls = self.gated()
        s = self.service(run_fn=run)                                   # max_queue = 2
        owner = asyncio.create_task(s.handle(OWNER, SlowDefer(), player="O"))
        await settle()
        responders = [SlowDefer() for _ in range(4)]
        tasks = [asyncio.create_task(s.handle(100 + i, r, player=f"P{i}", role_ids=ROLES)) for i, r in enumerate(responders)]
        await settle()
        self.assertEqual(s.waiting, 2)
        self.assertEqual(sum(1 for r in responders if r.kinds()[:1] == ["reject"]), 2)
        self.assertTrue(all("queue is full" in t for r in responders for t in r.texts("reject")))
        for _ in range(4):
            await settle()
            for g in gates:
                g.set()
        await asyncio.gather(owner, *tasks)
        self.assertEqual((s.waiting, s.active_users), (0, set()))

    async def test_positions_stay_right_when_requests_arrive_together(self):
        class SlowDefer(PingResponder):
            async def defer(self):
                await asyncio.sleep(0)
                await super().defer()

        run, gates, calls = self.gated()
        s = self.service(run_fn=run)
        owner = asyncio.create_task(s.handle(OWNER, SlowDefer(), player="O"))
        await settle()
        a, b = SlowDefer(), SlowDefer()
        ta = asyncio.create_task(s.handle(MEMBER, a, player="A", role_ids=ROLES))
        tb = asyncio.create_task(s.handle(OTHER_MEMBER, b, player="B", role_ids=ROLES))
        await settle()
        self.assertTrue(a.texts("status")[0].startswith("You are #1 in line."), a.texts("status"))
        self.assertTrue(b.texts("status")[0].startswith("You are #2 in line."), b.texts("status"))
        for _ in range(4):
            await settle()
            for g in gates:
                g.set()
        await asyncio.gather(owner, ta, tb)

    async def test_a_failed_acknowledgement_frees_the_slot(self):
        class Broken(PingResponder):
            async def defer(self):
                raise RuntimeError("discord down")

        s = self.service()
        with self.assertRaises(RuntimeError):
            await s.handle(MEMBER, Broken(), player="A", role_ids=ROLES)
        self.assertEqual((s.waiting, s._queue, s.active_users), (0, [], set()))


class TestStopOwnJob(ServiceCase):
    async def test_service_tracks_who_runs_the_job(self):
        run, gates, _ = self.gated()
        s = self.service(run_fn=run)
        t = asyncio.create_task(self.go(s, MEMBER))
        await settle()
        self.assertEqual(s.current_user_id, MEMBER)
        self.assertEqual(handle_stop(MEMBER, CFG, True, self.stop_file, role_ids=ROLES, job_user_id=s.current_user_id)[:4], "Stop")
        self.assertEqual(handle_stop(OTHER_MEMBER, CFG, True, self.stop_file, role_ids=ROLES,
                                     job_user_id=s.current_user_id), NOT_YOUR_JOB)
        gates[0].set()
        await t
        self.assertIsNone(s.current_user_id)


class TestMenuAccess(unittest.IsolatedAsyncioTestCase):
    def interaction(self, user_id):
        i = MagicMock()
        i.user.id = user_id
        i.response.send_message = AsyncMock()
        return i

    async def test_requester_and_owner_may_use_the_menu_others_may_not(self):
        view = SheetSelectView(XLSX, MagicMock(), frozenset({OWNER}), requester_id=MEMBER)
        self.assertTrue(await view.interaction_check(self.interaction(MEMBER)))
        self.assertTrue(await view.interaction_check(self.interaction(OWNER)))
        other = self.interaction(OTHER_MEMBER)
        self.assertFalse(await view.interaction_check(other))
        other.response.send_message.assert_awaited_once()

    async def test_without_a_requester_only_owners_may(self):
        view = SheetSelectView(XLSX, MagicMock(), frozenset({OWNER}))
        self.assertFalse(await view.interaction_check(self.interaction(MEMBER)))

    async def test_service_menu_is_built_for_the_requester(self):
        with tempfile.NamedTemporaryFile(suffix=".xlsx") as f:
            s = ScoutService(CFG, ENTRIES, first_tier_fn=lambda p: "cached")
            s.current_user_id = MEMBER
            view = await s._build_menu(f.name)
            self.assertEqual(view.requester_id, MEMBER)
            self.assertTrue(await view.interaction_check(self.interaction(MEMBER)))
            self.assertFalse(await view.interaction_check(self.interaction(OTHER_MEMBER)))


if __name__ == "__main__":
    unittest.main()
