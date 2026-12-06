"""Unit tests for the /scout command handler in bot.py (plan step 6).

A fake responder, fake runner, fake uploader and fake renderer are injected: no subprocess, no network,
no Discord connection.
"""

import test_support  # noqa: F401  (installs the stdin guard: a test must never block on input())
import asyncio
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock

import discord

import bot
from bot import (
    InteractionResponder,
    NOT_AUTHORISED,
    RATE_LIMITED_MESSAGE,
    ScoutService,
    failure_message,
    is_publishable,
)
from bot_config import BotConfig
from scout_runner import RunResult

XLSX = "/srv/Scouter/output/Alice_gen9ou_20261116_020000.xlsx"
CONFIG = BotConfig(token="TOKEN-SECRET", guild_id=1, allowed_user_ids=frozenset({42}))
ENTRIES = [{"id": "49", "name": "Smogon Tour"}]


def make_results(**overrides):
    res = {"target_player": "Alice", "format": "gen9ou", "since": "2025-11-16", "scouted_alts": ["Alice"],
           "stats": {"total_games": 5, "wins": 3, "losses": 2, "ties": 0, "unknown": 0, "unconfirmed_count": 1}}
    res.update(overrides)
    return res


def make_result(problems=(), xlsx_path=XLSX, results="default", tier="cold", exit_code=0, output=""):
    return RunResult(clean=not problems, problems=tuple(problems), tier=tier, job_id="job1",
                     exit_code=exit_code, xlsx_path=xlsx_path,
                     results=make_results() if results == "default" else results, output=output)


class FakeResponder:
    def __init__(self):
        self.events = []

    async def reject(self, text):
        self.events.append(("reject", text))

    async def defer(self):
        self.events.append(("defer", None))

    async def status(self, text):
        self.events.append(("status", text))

    async def post(self, text):
        self.events.append(("post", text))

    async def whisper(self, text):
        self.events.append(("whisper", text))

    def texts(self, kind):
        return [t for k, t in self.events if k == kind]

    def kinds(self):
        return [k for k, _ in self.events]


class FakeRunner:
    def __init__(self, result=None, exc=None):
        self.result = result if result is not None else make_result()
        self.exc = exc
        self.calls = []

    async def __call__(self, request, *, timeout, **kw):
        self.calls.append((request, timeout))
        if self.exc:
            raise self.exc
        return self.result


class FakeUploader:
    def __init__(self, link="https://drive.example/file", exc=None):
        self.link, self.exc, self.calls = link, exc, []

    async def __call__(self, path):
        self.calls.append(path)
        if self.exc:
            raise self.exc
        return self.link


class FakeRenderer:
    def __init__(self, exc=None):
        self.exc, self.calls = exc, []

    async def __call__(self, path):
        self.calls.append(path)
        if self.exc:
            raise self.exc
        return []


async def settle():
    for _ in range(20):
        await asyncio.sleep(0)


class ServiceTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = os.path.join(self.tmp.name, "absent.db")  # summary then says "unknown"
        self.runner = FakeRunner()
        self.uploader = FakeUploader()
        self.renderer = FakeRenderer()

    def make_service(self, **kw):
        args = dict(run_fn=self.runner, upload_fn=self.uploader, render_fn=self.renderer, db_path=self.db_path)
        args.update(kw)
        return ScoutService(CONFIG, ENTRIES, first_tier_fn=lambda p: "cached", **args)

    async def go(self, service=None, user_id=42, **params):
        service = service or self.make_service()
        responder = FakeResponder()
        params.setdefault("player", "Alice")
        await service.handle(user_id, responder, **params)
        return service, responder


class TestGatekeeping(ServiceTestCase):
    async def test_unauthorised_user_is_rejected_before_anything_else(self):
        service, r = await self.go(user_id=7, player="Alice")
        self.assertEqual(r.events, [("reject", NOT_AUTHORISED)])
        self.assertEqual(self.runner.calls, [])

    async def test_unauthorised_user_is_rejected_even_with_invalid_input(self):
        _, r = await self.go(user_id=7, player="-bad/name")
        self.assertEqual(r.events, [("reject", NOT_AUTHORISED)])

    async def test_invalid_input_rejected_without_defer_or_run(self):
        _, r = await self.go(player="a/b")
        self.assertEqual(r.kinds(), ["reject"])
        self.assertTrue(r.texts("reject")[0].startswith("Invalid input:"))
        self.assertEqual(self.runner.calls, [])

    async def test_defer_comes_before_any_status_or_run(self):
        _, r = await self.go()
        self.assertEqual(r.kinds()[0], "defer")
        self.assertEqual(r.kinds()[1], "status")


class TestHappyPath(ServiceTestCase):
    async def test_clean_run_posts_summary_then_upload_stub_message(self):
        service, r = await self.go(tour="49", since="2026-01-01")
        request, timeout = self.runner.calls[0]
        self.assertEqual((request.player, request.since, request.tour), ("Alice", "2026-01-01", ["49"]))
        self.assertEqual(timeout, bot.RUN_TIMEOUT)
        statuses = r.texts("status")
        self.assertTrue(statuses[0].startswith("Running scout for `Alice`"))
        self.assertTrue(statuses[-1].startswith("Scout results for **Alice** [gen9ou]"))
        self.assertEqual(r.texts("post"), ["Excel report: https://drive.example/file"])
        self.assertEqual(self.uploader.calls, [XLSX])
        self.assertEqual(self.renderer.calls, [XLSX])
        self.assertFalse(service.semaphore.locked())
        self.assertEqual(service.waiting, 0)

    async def test_default_stubs_post_host_path_note(self):
        service = ScoutService(CONFIG, ENTRIES, first_tier_fn=lambda p: "cached", run_fn=self.runner, upload_fn=FakeUploader(link=None),
                               db_path=self.db_path)  # upload "fails" (returns None); the render stub stays real
        _, r = await self.go(service)
        self.assertEqual(r.texts("post"),
                         ["The Excel report was not uploaded; the file stays on the host at "
                          "`output/Alice_gen9ou_20261116_020000.xlsx`. To retry: "
                          "`rclone copy \"output/Alice_gen9ou_20261116_020000.xlsx\" gdrive:Scouter/ && "
                          "rclone link \"gdrive:Scouter/Alice_gen9ou_20261116_020000.xlsx\"`"])

    async def test_upload_failure_falls_back_to_host_path_message(self):
        self.uploader.exc = RuntimeError("rclone exploded: TOKEN-SECRET")
        _, r = await self.go()
        self.assertIn("not uploaded", r.texts("post")[0])
        self.assertNotIn("TOKEN-SECRET", " ".join(t or "" for _, t in r.events))

    async def test_render_failure_does_not_break_the_run(self):
        self.renderer.exc = RuntimeError("soffice failed")
        service, r = await self.go()
        self.assertTrue(r.texts("status")[-1].startswith("Scout results"))
        self.assertFalse(service.semaphore.locked())

    async def test_first_job_gets_no_queued_message(self):
        _, r = await self.go()
        self.assertFalse(any("Queued" in t for t in r.texts("status")))


class TestPolicy(ServiceTestCase):
    async def assert_not_published(self, result, expect_text=None):
        self.runner.result = result
        service, r = await self.go()
        self.assertEqual(self.uploader.calls, [])
        self.assertEqual(self.renderer.calls, [])
        self.assertEqual(r.texts("post"), [])
        self.assertFalse(r.texts("status")[-1].startswith("Scout results"))
        if expect_text:
            self.assertIn(expect_text, r.texts("status")[-1])
        self.assertFalse(service.semaphore.locked())
        return r

    async def test_truncated_only_is_uploaded_with_warning(self):
        rft = {"missing": 300, "cap": 200, "unfetched": 100}
        self.runner.result = make_result(problems=("truncated",),
                                         results=make_results(replay_fetch_truncated=rft))
        _, r = await self.go()
        self.assertIn("truncated to the cap: fetched 200 of 300", r.texts("status")[-1])
        self.assertEqual(self.uploader.calls, [XLSX])
        self.assertEqual(len(r.texts("post")), 1)

    async def test_skipped_fetch_not_published(self):
        await self.assert_not_published(make_result(problems=("skipped_fetch",)), "Replay logs were not fetched")

    async def test_rate_limited_not_published(self):
        await self.assert_not_published(
            make_result(problems=("nonzero_exit", "rate_limited", "no_xlsx"), xlsx_path=None, exit_code=1),
            RATE_LIMITED_MESSAGE)

    async def test_nonzero_exit_not_published(self):
        await self.assert_not_published(make_result(problems=("nonzero_exit",), exit_code=2), "exit code 2")

    async def test_no_xlsx_not_published(self):
        await self.assert_not_published(make_result(problems=("no_xlsx",), xlsx_path=None), "failed")

    async def test_xlsx_missing_not_published(self):
        await self.assert_not_published(make_result(problems=("xlsx_missing",), xlsx_path=None), "failed")

    async def test_timeout_not_published(self):
        await self.assert_not_published(
            make_result(problems=("timeout",), xlsx_path=None, results=None, exit_code=None), "timed out")

    async def test_spawn_failed_and_no_output_json_not_published(self):
        await self.assert_not_published(make_result(problems=("spawn_failed",), xlsx_path=None, results=None))
        self.uploader.calls.clear()
        await self.assert_not_published(make_result(problems=("no_output_json",), results=None))

    async def test_truncated_plus_another_problem_not_published(self):
        await self.assert_not_published(make_result(problems=("truncated", "skipped_fetch")))

    async def test_failure_messages_never_leak_raw_output(self):
        r = await self.assert_not_published(
            make_result(problems=("nonzero_exit",), exit_code=1, output="Traceback ... TOKEN-SECRET ..."))
        self.assertNotIn("TOKEN-SECRET", " ".join(t or "" for _, t in r.events))

    def test_is_publishable_table(self):
        self.assertTrue(is_publishable(make_result()))
        self.assertTrue(is_publishable(make_result(problems=("truncated",))))
        self.assertFalse(is_publishable(make_result(xlsx_path=None)))
        for p in ["skipped_fetch", "rate_limited", "nonzero_exit", "no_xlsx", "xlsx_missing", "timeout",
                  "spawn_failed", "no_output_json"]:
            self.assertFalse(is_publishable(make_result(problems=(p,))), msg=p)

    def test_timeout_message_says_partial_and_rerun_continues(self):
        msg = bot.timeout_message("A", 840)
        for text in ["timed out", "14 minutes", "partial", "Nothing was uploaded",
                     "Re-running continues from the pages already cached"]:
            self.assertIn(text, msg)

    def test_failure_message_for_timeout_uses_new_wording(self):
        self.assertIn("partial", failure_message(make_result(problems=("timeout",)), "A"))

    def test_failure_message_priorities(self):
        self.assertTrue(failure_message(make_result(problems=("rate_limited", "nonzero_exit")), "A")
                        .startswith(RATE_LIMITED_MESSAGE))
        self.assertIn("timed out", failure_message(make_result(problems=("timeout", "rate_limited")), "A"))
        self.assertIn("job job1", failure_message(make_result(problems=("nonzero_exit",), exit_code=3), "A"))


class TestSummaryErrors(ServiceTestCase):
    async def test_value_error_from_summary_sends_ephemeral_error_and_no_upload(self):
        self.runner.result = make_result(results=None)  # publishable, but build_summary raises ValueError
        service, r = await self.go()
        self.assertIn("could not be summarised", r.texts("status")[-1])
        self.assertEqual(len(r.texts("whisper")), 1)
        self.assertIn("job job1", r.texts("whisper")[0])
        self.assertEqual(r.texts("post"), [])
        self.assertEqual(self.uploader.calls, [])
        self.assertFalse(service.semaphore.locked())

    async def test_injected_summarizer_value_error_is_caught_too(self):
        def boom(result, db_path):
            raise ValueError("bad")
        service, r = await self.go(self.make_service(summarize_fn=boom))
        self.assertEqual(len(r.texts("whisper")), 1)
        self.assertFalse(service.semaphore.locked())


class TestRunnerFailures(ServiceTestCase):
    async def test_runner_crash_is_reported_without_details_and_semaphore_released(self):
        self.runner.exc = RuntimeError("boom TOKEN-SECRET")
        service = self.make_service()
        with self.assertLogs("scout.bot", level="ERROR"):
            _, r = await self.go(service)
        self.assertIn("failed unexpectedly", r.texts("status")[-1])
        self.assertNotIn("TOKEN-SECRET", " ".join(t or "" for _, t in r.events))
        self.assertFalse(service.semaphore.locked())
        self.assertEqual(service.waiting, 0)

    async def test_hung_runner_is_cancelled_by_backstop(self):
        state = {"cancelled": False}

        async def hang(request, *, timeout):
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                state["cancelled"] = True  # in the real runner this is where the process gets killed
                raise

        service = self.make_service(run_fn=hang, run_timeout=0.05, backstop_grace=0.05)
        _, r = await self.go(service)
        self.assertTrue(state["cancelled"])
        self.assertIn("timed out", r.texts("status")[-1])
        self.assertEqual(self.uploader.calls, [])
        self.assertFalse(service.semaphore.locked())

    async def test_next_job_runs_after_a_failure(self):
        self.runner.exc = RuntimeError("x")
        service = self.make_service()
        with self.assertLogs("scout.bot", level="ERROR"):
            await self.go(service)
        self.runner.exc = None
        _, r = await self.go(service)
        self.assertTrue(r.texts("status")[-1].startswith("Scout results"))


class TestQueue(ServiceTestCase):
    def gated(self):
        gates, calls = [], []

        async def run(request, *, timeout):
            gate = asyncio.Event()
            gates.append(gate)
            calls.append(request.player)
            await gate.wait()
            return make_result(results=make_results(target_player=request.player))

        return run, gates, calls

    async def test_queue_positions_and_one_at_a_time(self):
        run, gates, calls = self.gated()
        service = self.make_service(run_fn=run)
        ra, rb, rc = FakeResponder(), FakeResponder(), FakeResponder()
        a = asyncio.create_task(service.handle(42, ra, player="A"))
        await settle()
        b = asyncio.create_task(service.handle(42, rb, player="B"))
        await settle()
        c = asyncio.create_task(service.handle(42, rc, player="C"))
        await settle()

        self.assertEqual(calls, ["A"])  # only one scout running
        self.assertTrue(ra.texts("status")[0].startswith("Running"))
        self.assertTrue(rb.texts("status")[0].startswith("You are #1 in line."))
        self.assertTrue(rc.texts("status")[0].startswith("You are #2 in line."))
        self.assertEqual(service.waiting, 2)

        gates[0].set()
        await settle()
        self.assertEqual(calls, ["A", "B"])  # B starts only after A finished
        self.assertTrue(a.done())
        self.assertTrue(rb.texts("status")[1].startswith("Running"))
        self.assertEqual(service.waiting, 1)

        gates[1].set()
        await settle()
        self.assertEqual(calls, ["A", "B", "C"])
        gates[2].set()
        await asyncio.gather(a, b, c)
        self.assertEqual(service.waiting, 0)
        self.assertFalse(service.semaphore.locked())
        for r in (ra, rb, rc):
            self.assertTrue(r.texts("status")[-1].startswith("Scout results"))

    async def test_cancelling_a_waiting_job_fixes_the_counter(self):
        run, gates, calls = self.gated()
        service = self.make_service(run_fn=run)
        a = asyncio.create_task(service.handle(42, FakeResponder(), player="A"))
        await settle()
        b = asyncio.create_task(service.handle(42, FakeResponder(), player="B"))
        await settle()
        self.assertEqual(service.waiting, 1)
        b.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await b
        self.assertEqual(service.waiting, 0)
        self.assertTrue(service.semaphore.locked())  # A still running
        gates[0].set()
        await a
        self.assertFalse(service.semaphore.locked())
        self.assertEqual(calls, ["A"])

    async def test_cancelling_the_running_job_releases_the_semaphore(self):
        run, gates, calls = self.gated()
        service = self.make_service(run_fn=run)
        a = asyncio.create_task(service.handle(42, FakeResponder(), player="A"))
        await settle()
        self.assertTrue(service.semaphore.locked())
        a.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await a
        self.assertFalse(service.semaphore.locked())
        self.assertEqual(service.waiting, 0)

    async def test_rejected_requests_never_touch_the_queue(self):
        run, gates, calls = self.gated()
        service = self.make_service(run_fn=run)
        a = asyncio.create_task(service.handle(42, FakeResponder(), player="A"))
        await settle()
        r = FakeResponder()
        await service.handle(7, r, player="B")  # unauthorised
        await service.handle(42, r, player="a/b")  # invalid
        self.assertEqual(service.waiting, 0)
        gates[0].set()
        await a


class TestInteractionResponder(unittest.IsolatedAsyncioTestCase):
    def make(self):
        interaction = MagicMock()
        interaction.response.send_message = AsyncMock()
        interaction.response.defer = AsyncMock()
        interaction.edit_original_response = AsyncMock()
        interaction.followup.send = AsyncMock()
        return interaction, InteractionResponder(interaction)

    def assert_no_mentions(self, kwargs):
        am = kwargs["allowed_mentions"]
        self.assertFalse(am.everyone)
        self.assertFalse(am.users)
        self.assertFalse(am.roles)

    async def test_reject_is_ephemeral_initial_response(self):
        i, r = self.make()
        await r.reject("nope")
        args, kwargs = i.response.send_message.call_args
        self.assertEqual(args, ("nope",))
        self.assertTrue(kwargs["ephemeral"])
        self.assert_no_mentions(kwargs)

    async def test_defer_is_public_thinking(self):
        i, r = self.make()
        await r.defer()
        i.response.defer.assert_awaited_once_with(thinking=True)

    async def test_status_edits_original_response(self):
        i, r = self.make()
        await r.status("hello")
        _, kwargs = i.edit_original_response.call_args
        self.assertEqual(kwargs["content"], "hello")
        self.assert_no_mentions(kwargs)

    async def test_post_is_public_and_whisper_is_ephemeral(self):
        i, r = self.make()
        await r.post("public")
        await r.whisper("private")
        (a1, k1), (a2, k2) = i.followup.send.call_args_list
        self.assertEqual((a1, a2), (("public",), ("private",)))
        self.assertNotIn("ephemeral", k1)
        self.assertTrue(k2["ephemeral"])
        self.assert_no_mentions(k1)
        self.assert_no_mentions(k2)

    async def test_discord_http_errors_are_swallowed(self):
        i, r = self.make()
        err = discord.HTTPException(MagicMock(status=500, reason="boom"), "boom")
        i.edit_original_response.side_effect = err
        i.followup.send.side_effect = err
        i.response.send_message.side_effect = err
        with self.assertLogs("scout.bot", level="WARNING"):
            await r.status("x")
            await r.post("x")
            await r.reject("x")


from datetime import datetime, timedelta, timezone  # used only by the expiry tests below

NOW = datetime(2026, 11, 16, 12, 0, 0, tzinfo=timezone.utc)


def make_interaction(age=timedelta(minutes=1), with_channel=True, user_id=42):
    i = MagicMock()
    i.user.id = user_id
    i.created_at = NOW - age
    i.channel_id = 555
    i.guild_id = 777
    i.response.send_message = AsyncMock()
    i.response.defer = AsyncMock()
    i.edit_original_response = AsyncMock()
    i.followup.send = AsyncMock()
    channel = MagicMock()
    channel.send = AsyncMock()
    i.channel = channel if with_channel else None
    partial = MagicMock()
    partial.send = AsyncMock()
    i.client.get_partial_messageable = MagicMock(return_value=partial)
    i.partial = partial
    return i


class TestInteractionResponderExpiry(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        patcher = unittest.mock.patch.object(bot, "_utcnow", lambda: NOW)
        patcher.start()
        self.addCleanup(patcher.stop)

    def assert_only_requester_pingable(self, kwargs):
        am = kwargs["allowed_mentions"]
        self.assertFalse(am.everyone)
        self.assertFalse(am.roles)
        self.assertEqual([u.id for u in am.users], [42])

    async def test_fresh_interaction_uses_interaction_calls(self):
        i = make_interaction(age=timedelta(minutes=1))
        r = InteractionResponder(i)
        await r.status("summary")
        await r.post("link")
        i.edit_original_response.assert_awaited_once()
        i.followup.send.assert_awaited_once()
        i.channel.send.assert_not_called()

    async def test_switch_happens_exactly_at_fourteen_minutes(self):
        before = make_interaction(age=timedelta(minutes=13, seconds=59))
        await InteractionResponder(before).status("x")
        before.edit_original_response.assert_awaited_once()
        before.channel.send.assert_not_called()

        at = make_interaction(age=timedelta(minutes=14))
        await InteractionResponder(at).status("x")
        at.channel.send.assert_awaited_once()
        at.edit_original_response.assert_not_called()

    async def test_expired_status_goes_to_channel_with_requester_mention_only(self):
        i = make_interaction(age=timedelta(minutes=14, seconds=30))
        await InteractionResponder(i).status("Scout results ...")
        i.channel.send.assert_awaited_once()
        args, kwargs = i.channel.send.call_args
        self.assertEqual(args[0], "<@42> Scout results ...")
        self.assert_only_requester_pingable(kwargs)
        i.edit_original_response.assert_not_called()
        i.followup.send.assert_not_called()

    async def test_expired_post_goes_to_channel_and_only_first_message_mentions(self):
        i = make_interaction(age=timedelta(minutes=20))
        r = InteractionResponder(i)
        await r.status("summary")
        await r.post("Excel report: https://drive.example/x")
        first, second = i.channel.send.call_args_list
        self.assertEqual(first[0][0], "<@42> summary")
        self.assertEqual(second[0][0], "Excel report: https://drive.example/x")
        self.assert_only_requester_pingable(second[1])
        i.followup.send.assert_not_called()

    async def test_expired_whisper_is_dropped_and_logged(self):
        i = make_interaction(age=timedelta(minutes=15))
        with self.assertLogs("scout.bot", level="WARNING") as cm:
            await InteractionResponder(i).whisper("private")
        self.assertIn("interaction expired", " ".join(cm.output))
        i.followup.send.assert_not_called()
        i.channel.send.assert_not_called()

    async def test_channel_falls_back_to_partial_messageable(self):
        i = make_interaction(age=timedelta(minutes=15), with_channel=False)
        await InteractionResponder(i).status("late")
        i.client.get_partial_messageable.assert_called_once_with(555, guild_id=777)
        i.partial.send.assert_awaited_once()
        self.assertEqual(i.partial.send.call_args[0][0], "<@42> late")

    async def test_channel_message_is_cut_to_discord_limit_including_mention(self):
        i = make_interaction(age=timedelta(minutes=15))
        await InteractionResponder(i).status("x" * 2500)
        sent = i.channel.send.call_args[0][0]
        self.assertEqual(len(sent), 2000)
        self.assertTrue(sent.startswith("<@42> x"))

    async def test_channel_send_errors_are_swallowed_and_logged(self):
        for exc_type in (discord.Forbidden, discord.HTTPException):
            i = make_interaction(age=timedelta(minutes=15))
            i.channel.send.side_effect = exc_type(MagicMock(status=403, reason="no"), "no")
            with self.assertLogs("scout.bot", level="WARNING") as cm:
                await InteractionResponder(i).status("late")
            self.assertIn("discord call failed", " ".join(cm.output))

    async def test_unknown_age_counts_as_not_expired(self):
        bad = make_interaction()
        bad.created_at = "yesterday"
        await InteractionResponder(bad).status("x")
        bad.edit_original_response.assert_awaited_once()
        bad.channel.send.assert_not_called()

        missing = make_interaction()
        del missing.created_at
        await InteractionResponder(missing).post("x")
        missing.followup.send.assert_awaited_once()
        missing.channel.send.assert_not_called()

    async def test_reject_and_defer_ignore_age(self):
        i = make_interaction(age=timedelta(minutes=30))
        r = InteractionResponder(i)
        await r.reject("nope")
        await r.defer()
        i.response.send_message.assert_awaited_once()
        i.response.defer.assert_awaited_once()
        i.channel.send.assert_not_called()

    async def test_service_posts_summary_and_link_via_channel_when_expired(self):
        i = make_interaction(age=timedelta(minutes=14, seconds=30))
        service = ScoutService(CONFIG, ENTRIES, first_tier_fn=lambda p: "cached", run_fn=FakeRunner(),
                               upload_fn=FakeUploader(link="https://drive.example/file"),
                               render_fn=FakeRenderer(), db_path="/nonexistent/scout.db")
        await service.handle(42, InteractionResponder(i), player="Alice")
        texts = [c[0][0] for c in i.channel.send.call_args_list]
        self.assertEqual(len(texts), 3)  # "Running ..." progress, the summary, the link
        self.assertTrue(texts[0].startswith("<@42> Running scout for `Alice`"))
        self.assertTrue(texts[1].startswith("Scout results for **Alice**"))
        self.assertEqual(texts[2], "Excel report: https://drive.example/file")
        i.edit_original_response.assert_not_called()
        i.followup.send.assert_not_called()
        self.assertFalse(service.semaphore.locked())
        self.assertEqual(service.waiting, 0)


class KwargsRunner:
    """Accepts any keyword arguments and records them, to see exactly what the service passes."""
    def __init__(self, result):
        self.result = result
        self.kwargs = []

    async def __call__(self, request, **kw):
        self.kwargs.append(kw)
        return self.result


class TestBotAltsSwitch(ServiceTestCase):
    async def _run(self, on, tier):
        cfg = BotConfig(token="T", guild_id=1, allowed_user_ids=frozenset({42}), bot_alts=on)
        runner = KwargsRunner(make_result(tier=tier))
        service = ScoutService(cfg, ENTRIES, first_tier_fn=lambda p: "cached", run_fn=runner, upload_fn=self.uploader,
                               render_fn=self.renderer, db_path=self.db_path)
        await service.handle(42, FakeResponder(), player="Alice")
        return runner.kwargs

    async def test_on_passes_bot_alts_for_both_tiers(self):
        for tier in ("cold", "cached"):
            self.assertEqual(await self._run(True, tier), [{"timeout": bot.RUN_TIMEOUT, "bot_alts": True}])

    async def test_off_passes_only_timeout(self):
        for tier in ("cold", "cached"):
            self.assertEqual(await self._run(False, tier), [{"timeout": bot.RUN_TIMEOUT}])

    async def test_off_default_config_works_with_strict_runner(self):
        service, r = await self.go()  # FakeRunner only accepts (request, *, timeout)
        self.assertEqual(len(self.runner.calls), 1)

    def test_startup_line(self):
        on = BotConfig(token="T", guild_id=1, allowed_user_ids=frozenset({42}), bot_alts=True)
        self.assertEqual(bot.bot_alts_line(on), "bot alts: on")
        self.assertEqual(bot.bot_alts_line(CONFIG), "bot alts: off")


if __name__ == "__main__":
    unittest.main()
