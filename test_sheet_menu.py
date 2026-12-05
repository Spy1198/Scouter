"""Unit tests for sheet_menu.py and the bot.py wiring of the sheet menu. No network, no Discord connection."""

import test_support  # noqa: F401  (installs the stdin guard: a test must never block on input())
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import discord

import sheet_menu
from bot import InteractionResponder, ScoutService
from sheet_menu import SheetSelect, SheetSelectView, make_sheet_menu
from sheet_render import RenderError, SHEET_NAMES, SheetRender
from test_bot_handler import CONFIG, ENTRIES, XLSX, FakeResponder, FakeRunner, FakeUploader, make_result

ALLOWED = frozenset({42})
NOW = datetime(2026, 11, 16, 12, 0, 0, tzinfo=timezone.utc)


class FakeRenderer:
    """Writes tiny files into out_dir and returns a SheetRender, like SheetRenderer.render does."""

    def __init__(self, pages=1, truncated=False, wide=False, raises=None, per_sheet_raises=None):
        self.pages, self.truncated, self.wide = pages, truncated, wide
        self.raises = raises
        self.per_sheet_raises = per_sheet_raises or {}
        self.calls = []
        self.out_dirs = []

    async def render(self, xlsx_path, sheet_name, out_dir):
        self.calls.append((xlsx_path, sheet_name))
        self.out_dirs.append(out_dir)
        exc = self.per_sheet_raises.get(sheet_name) or self.raises
        if exc:
            raise exc
        paths = []
        for n in range(1, self.pages + 1):
            p = os.path.join(out_dir, f"{sheet_name.lower().replace(' ', '_')}_{n}.png")
            with open(p, "wb") as f:
                f.write(b"\x89PNG fake")
            paths.append(p)
        return SheetRender(pngs=tuple(paths), truncated=self.truncated, wide=self.wide)


def make_interaction(user_id=42):
    i = MagicMock()
    i.user.id = user_id
    i.response.defer = AsyncMock()
    i.response.send_message = AsyncMock()
    i.followup.send = AsyncMock()
    return i


class ViewTestCase(unittest.IsolatedAsyncioTestCase):
    def make_view(self, renderer=None, allowed=ALLOWED):
        self.renderer = renderer or FakeRenderer()
        return SheetSelectView("/srv/Scouter/output/report.xlsx", self.renderer, allowed)

    def sent(self, interaction):
        """[(content, [file names])] for every followup.send call."""
        out = []
        for args, kwargs in interaction.followup.send.call_args_list:
            content = args[0] if args else kwargs.get("content")
            out.append((content, [f.filename for f in kwargs.get("files", [])]))
        return out


class TestSheetSelectView(ViewTestCase):
    async def test_structure(self):
        view = self.make_view()
        self.assertEqual(view.timeout, 300)
        self.assertEqual(len(view.children), 1)
        select = view.children[0]
        self.assertIsInstance(select, SheetSelect)
        self.assertEqual([o.label for o in select.options], list(SHEET_NAMES))
        self.assertEqual([o.value for o in select.options], list(SHEET_NAMES))
        self.assertEqual((select.min_values, select.max_values), (1, 10))

    async def test_interaction_check_allows_only_the_allow_list(self):
        view = self.make_view()
        ok = make_interaction(42)
        self.assertTrue(await view.interaction_check(ok))
        ok.response.send_message.assert_not_called()

        bad = make_interaction(7)
        self.assertFalse(await view.interaction_check(bad))
        args, kwargs = bad.response.send_message.call_args
        self.assertEqual(args, ("Not authorised.",))
        self.assertTrue(kwargs["ephemeral"])

    async def test_on_select_defers_then_posts_in_workbook_order(self):
        view = self.make_view()
        i = make_interaction()
        await view.on_select(i, ["Unconfirmed", "Player Resume", "Replay Links"])  # clicked in a different order
        i.response.defer.assert_awaited_once_with(thinking=True)
        self.assertEqual([name for _, name in self.renderer.calls], ["Player Resume", "Replay Links", "Unconfirmed"])
        contents = [c for c, _ in self.sent(i)]
        self.assertEqual(contents, ["**Player Resume**", "**Replay Links**", "**Unconfirmed**"])
        for _, files in self.sent(i):
            self.assertEqual(len(files), 1)
        for _, kwargs in i.followup.send.call_args_list:
            am = kwargs["allowed_mentions"]
            self.assertFalse(am.everyone or am.roles or am.users)

    async def test_duplicate_and_unknown_names_are_ignored(self):
        view = self.make_view()
        i = make_interaction()
        await view.on_select(i, ["Player Resume", "Player Resume", "Bogus"])
        self.assertEqual(len(self.renderer.calls), 1)

    async def test_temp_png_directory_is_removed_after_posting(self):
        view = self.make_view()
        await view.on_select(make_interaction(), ["Player Resume"])
        self.assertFalse(os.path.exists(self.renderer.out_dirs[0]))

    async def test_more_than_ten_pages_go_out_in_two_messages(self):
        view = self.make_view(FakeRenderer(pages=12))
        i = make_interaction()
        await view.on_select(i, ["Replay Summary"])
        sent = self.sent(i)
        self.assertEqual([len(files) for _, files in sent], [10, 2])
        self.assertEqual(sent[0][0], "**Replay Summary**")
        self.assertEqual(sent[1][0], "**Replay Summary** (continued)")

    async def test_header_notes_for_truncated_and_wide_sheets(self):
        view = self.make_view(FakeRenderer(pages=2, truncated=True, wide=True))
        i = make_interaction()
        await view.on_select(i, ["Teams Details"])
        header = self.sent(i)[0][0]
        self.assertIn("Showing the first 2 pages", header)
        self.assertIn(sheet_menu.WIDE_NOTE, header)

    async def test_oversized_pages_are_skipped_with_a_note(self):
        view = self.make_view(FakeRenderer(pages=2))
        i = make_interaction()
        with patch.object(sheet_menu, "MAX_PNG_BYTES", 5):  # the fake files are 9 bytes
            await view.on_select(i, ["Player Resume"])
        content, files = self.sent(i)[0]
        self.assertEqual(files, [])
        self.assertIn("2 page(s) were too large to upload.", content)

    async def test_render_error_is_reported_and_other_sheets_still_run(self):
        renderer = FakeRenderer(per_sheet_raises={"Replay Links": RenderError("LibreOffice conversion timed out.")})
        view = self.make_view(renderer)
        i = make_interaction()
        await view.on_select(i, ["Player Resume", "Replay Links", "Unconfirmed"])
        contents = [c for c, _ in self.sent(i)]
        self.assertEqual(contents, ["**Player Resume**",
                                    "Could not render **Replay Links**: LibreOffice conversion timed out.",
                                    "**Unconfirmed**"])

    async def test_unexpected_error_gives_a_generic_message_without_details(self):
        view = self.make_view(FakeRenderer(raises=RuntimeError("secret internals /home/user/x")))
        i = make_interaction()
        with self.assertLogs("scout.menu", level="ERROR"):
            await view.on_select(i, ["Player Resume"])
        text = self.sent(i)[0][0]
        self.assertIn("unexpected error", text)
        self.assertNotIn("secret", text)

    async def test_discord_errors_while_posting_are_swallowed(self):
        view = self.make_view()
        i = make_interaction()
        i.followup.send.side_effect = discord.HTTPException(MagicMock(status=500, reason="x"), "boom")
        with self.assertLogs("scout.menu", level="WARNING"):
            await view.on_select(i, ["Player Resume", "Replay Links"])
        self.assertEqual(len(self.renderer.calls), 2)

    async def test_select_callback_uses_selected_values(self):
        view = self.make_view()
        i = make_interaction()
        with patch.object(SheetSelect, "values", new_callable=PropertyMock,
                          return_value=["Replay Summary", "Player Resume"]):
            await view.children[0].callback(i)
        self.assertEqual([name for _, name in self.renderer.calls], ["Player Resume", "Replay Summary"])

    async def test_on_timeout_disables_the_menu_and_edits_the_message(self):
        view = self.make_view()
        view.message = MagicMock()
        view.message.edit = AsyncMock()
        await view.on_timeout()
        self.assertTrue(view.select.disabled)
        view.message.edit.assert_awaited_once_with(view=view)

    async def test_on_timeout_without_message_or_with_discord_error(self):
        view = self.make_view()
        await view.on_timeout()  # no message: must not raise
        self.assertTrue(view.select.disabled)

        view2 = self.make_view()
        view2.message = MagicMock()
        view2.message.edit = AsyncMock(side_effect=discord.HTTPException(MagicMock(status=404, reason="x"), "gone"))
        with self.assertLogs("scout.menu", level="WARNING"):
            await view2.on_timeout()


class TestMakeSheetMenu(unittest.IsolatedAsyncioTestCase):
    async def test_none_when_workbook_missing(self):
        renderer = FakeRenderer()
        self.assertIsNone(make_sheet_menu("/nonexistent/report.xlsx", renderer=renderer, allowed_user_ids=ALLOWED))
        self.assertIsNone(make_sheet_menu("", renderer=renderer, allowed_user_ids=ALLOWED))

    async def test_view_when_workbook_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "report.xlsx")
            open(path, "wb").close()
            renderer = FakeRenderer()
            view = make_sheet_menu(path, renderer=renderer, allowed_user_ids=ALLOWED)
        self.assertIsInstance(view, SheetSelectView)
        self.assertIs(view.renderer, renderer)
        self.assertEqual(view.allowed_user_ids, ALLOWED)
        self.assertEqual(view.xlsx_path, path)


class ViewResponder(FakeResponder):
    async def post_view(self, text, view):
        self.events.append(("post_view", text))
        self.view = view


class TestServiceWiring(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = os.path.join(self.tmp.name, "absent.db")

    def service(self, result=None, **kw):
        args = dict(run_fn=FakeRunner(result), upload_fn=FakeUploader(), db_path=self.db_path)
        args.update(kw)
        return ScoutService(CONFIG, ENTRIES, first_tier_fn=lambda p: "cached", **args)

    async def go(self, service):
        r = ViewResponder()
        await service.handle(42, r, player="Alice")
        return r

    async def test_menu_is_posted_after_the_report_and_link(self):
        sentinel = object()

        async def render_fn(path):
            return sentinel

        r = await self.go(self.service(render_fn=render_fn))
        self.assertEqual(r.kinds()[-3:], ["status", "post", "post_view"])
        self.assertEqual(r.texts("post_view"), ["Pick sheets to view as images:"])
        self.assertIs(r.view, sentinel)

    async def test_no_menu_when_builder_returns_nothing(self):
        for empty in (None, [], False):
            async def render_fn(path, empty=empty):
                return empty

            r = await self.go(self.service(render_fn=render_fn))
            self.assertNotIn("post_view", r.kinds())

    async def test_menu_failure_does_not_break_the_run(self):
        async def render_fn(path):
            raise RuntimeError("boom")

        service = self.service(render_fn=render_fn)
        r = await self.go(service)
        self.assertTrue(r.texts("status")[-1].startswith("Scout results"))
        self.assertFalse(service.semaphore.locked())

    async def test_default_builder_makes_a_real_menu_for_an_existing_workbook(self):
        path = os.path.join(self.tmp.name, "Alice_gen9ou_20261116_020000.xlsx")
        open(path, "wb").close()
        renderer = FakeRenderer()
        service = self.service(make_result(xlsx_path=path), renderer=renderer)
        r = await self.go(service)
        self.assertIsInstance(r.view, SheetSelectView)
        self.assertIs(r.view.renderer, renderer)
        self.assertEqual(r.view.allowed_user_ids, CONFIG.allowed_user_ids)
        self.assertEqual(r.view.xlsx_path, path)

    async def test_default_builder_returns_nothing_when_the_workbook_is_gone(self):
        r = await self.go(self.service(make_result(xlsx_path=XLSX)))  # /srv/... does not exist here
        self.assertNotIn("post_view", r.kinds())

    async def test_no_menu_for_a_run_that_is_not_published(self):
        async def render_fn(path):
            raise AssertionError("must not be called")

        r = await self.go(self.service(make_result(problems=("skipped_fetch",)), render_fn=render_fn))
        self.assertNotIn("post_view", r.kinds())


class TestPostView(unittest.IsolatedAsyncioTestCase):
    def interaction(self, age=timedelta(minutes=1)):
        i = MagicMock()
        i.user.id = 42
        i.created_at = NOW - age
        i.channel_id, i.guild_id = 555, 777
        i.followup.send = AsyncMock()
        i.channel.send = AsyncMock()
        return i

    def setUp(self):
        patcher = patch("bot._utcnow", lambda: NOW)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_fresh_interaction_uses_followup_with_view_and_stores_message(self):
        i = self.interaction()
        message = MagicMock()
        i.followup.send.return_value = message
        view = MagicMock()
        view.message = None
        await InteractionResponder(i).post_view("Pick:", view)
        args, kwargs = i.followup.send.call_args
        self.assertEqual(args, ("Pick:",))
        self.assertIs(kwargs["view"], view)
        self.assertTrue(kwargs["wait"])
        self.assertFalse(kwargs["allowed_mentions"].everyone)
        self.assertIs(view.message, message)
        i.channel.send.assert_not_called()

    async def test_expired_interaction_uses_channel_with_view(self):
        i = self.interaction(age=timedelta(minutes=15))
        message = MagicMock()
        i.channel.send.return_value = message
        view = MagicMock()
        view.message = None
        await InteractionResponder(i).post_view("Pick:", view)
        args, kwargs = i.channel.send.call_args
        self.assertEqual(args[0], "<@42> Pick:")
        self.assertIs(kwargs["view"], view)
        self.assertIs(view.message, message)
        i.followup.send.assert_not_called()

    async def test_send_failure_leaves_view_message_unset(self):
        i = self.interaction()
        i.followup.send.side_effect = discord.HTTPException(MagicMock(status=500, reason="x"), "boom")
        view = MagicMock()
        view.message = None
        with self.assertLogs("scout.bot", level="WARNING"):
            result = await InteractionResponder(i).post_view("Pick:", view)
        self.assertIsNone(result)
        self.assertIsNone(view.message)


if __name__ == "__main__":
    unittest.main()
