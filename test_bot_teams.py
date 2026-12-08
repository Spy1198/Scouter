"""/teams without Discord: the same gate, queue and runner as /scout, Team Finder images, reuse of a recent report,
and no way to the private library. Fake runner, uploader and responder; no network."""
import test_support  # noqa: F401  (stdin guard)
import ast
import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import openpyxl

import team_finder
from bot import NOT_AUTHORISED, ScoutBot, ScoutService
from bot_config import BotConfig
from result_cache import ResultCache
from scout_runner import RunResult
from sheet_render import TEAM_FINDER, SheetRender, SheetRenderer, prepare_single_sheet

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = BotConfig(token="TOKEN-SECRET", guild_id=1, allowed_user_ids=frozenset({42}), role_id=7)
SIX = ["Garchomp", "Ferrothorn", "Heatran", "Clefable", "Toxapex", "Blissey"]


class Responder:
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

    async def post_images(self, text, paths):
        self.events.append(("images", (text, [os.path.basename(p) for p in paths])))

    async def post_view(self, text, view):
        self.events.append(("view", text))

    def of(self, kind):
        return [v for k, v in self.events if k == kind]


class Renderer:
    def __init__(self):
        self.calls = []

    async def render(self, xlsx, sheet, out_dir):
        self.calls.append((xlsx, sheet))
        png = os.path.join(out_dir, "team_finder_1.png")
        with open(png, "wb") as fh:
            fh.write(b"png")
        return SheetRender((png,), False, False)


class Teams(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.xlsx = os.path.join(self.tmp.name, "Alice_gen8ou.xlsx")
        open(self.xlsx, "wb").close()
        self.runs, self.uploads, self.renderer, self.now = [], [], Renderer(), 1000.0
        self.problems = ()
        self.service = ScoutService(
            CONFIG, [], run_fn=self.run_fn, upload_fn=self.upload, renderer=self.renderer,
            summarize_fn=lambda result, db: "summary", backup_fn=lambda db: None, first_tier_fn=lambda p: "cached",
            result_cache=ResultCache(self.tmp.name, clock=lambda: self.now))

    async def run_fn(self, request, *, timeout, **kw):
        self.runs.append((request, kw))
        return RunResult(clean=not self.problems, problems=self.problems, tier="cached", job_id="j", exit_code=0,
                         xlsx_path=self.xlsx, results={"stats": {"total_games": 1}})

    async def upload(self, path):
        self.uploads.append(path)
        return "https://drive.example/file"

    async def ask(self, user=42, teams=True, role_ids=(), **kw):
        responder = Responder()
        values = dict(player="Alice", format="gen8ou", since="2026-01-01")
        values.update(kw)
        await self.service.handle(user, responder, teams_only=teams, role_ids=role_ids, **values)
        return responder

    async def test_runs_the_normal_job_and_answers_with_link_and_images(self):
        got = await self.ask()
        self.assertEqual(len(self.runs), 1)
        self.assertIn("Teams of `Alice` [gen8ou]", got.of("status")[-1])
        self.assertEqual(got.of("post"), ["Excel report: https://drive.example/file"])
        text, files = got.of("images")[0]
        self.assertIn("Team Finder", text)
        self.assertEqual(files, ["team_finder_1.png"])
        self.assertEqual(self.renderer.calls, [(self.xlsx, TEAM_FINDER)])
        self.assertEqual(got.of("view"), [])

    async def test_images_are_posted_before_a_slow_upload_and_the_link_follows(self):
        release = asyncio.Event()
        started = []

        async def slow(path):
            started.append(path)
            await release.wait()
            return "https://drive.example/file"

        self.service.upload_fn = slow
        responder = Responder()
        job = asyncio.create_task(self.service.handle(42, responder, teams_only=True, role_ids=(), player="Alice",
                                                      format="gen8ou", since="2026-01-01"))
        for _ in range(200):
            await asyncio.sleep(0.01)
            if responder.of("images"):
                break
        self.assertEqual(started, [self.xlsx])
        self.assertTrue(responder.of("images"))                 # the images did not wait for the upload
        self.assertEqual(responder.of("post"), [])
        self.assertFalse(job.done())
        release.set()
        await job
        kinds = [k for k, _ in responder.events]
        self.assertLess(kinds.index("images"), kinds.index("post"))
        self.assertEqual(responder.of("post"), ["Excel report: https://drive.example/file"])

    async def test_a_failed_upload_posts_the_path_and_the_retry_command(self):
        async def failed(path):
            return None

        self.service.upload_fn = failed
        got = await self.ask()
        self.assertTrue(got.of("images"))
        text = got.of("post")[-1]
        self.assertIn("output/Alice_gen8ou.xlsx", text)
        self.assertIn('rclone copy "output/Alice_gen8ou.xlsx" gdrive:Scouter/', text)

    async def test_reuses_a_scout_result_for_the_same_player_format_and_date(self):
        await self.ask(teams=False)
        got = await self.ask(player="alice")
        self.assertEqual((len(self.runs), len(self.uploads)), (1, 1))
        self.assertIn("not re-run", got.of("status")[0])
        self.assertEqual(got.of("post"), ["Excel report: https://drive.example/file"])
        self.assertTrue(got.of("images"))
        await self.ask(since="2026-02-01")                      # another date: a new scout
        await self.ask(format="gen9ou")
        self.assertEqual(len(self.runs), 3)
        await self.ask(teams=False)                             # /scout itself always runs
        self.assertEqual(len(self.runs), 4)

    async def test_old_partial_or_filtered_results_are_not_reused(self):
        self.problems = ("truncated",)
        await self.ask(teams=False)
        await self.ask()
        self.assertEqual(len(self.runs), 2)
        self.problems = ()
        await self.ask(teams=False, format_filter=True)
        await self.ask()                                        # runs, and is clean, so it is kept
        await self.ask()
        self.assertEqual(len(self.runs), 4)
        self.now += 25 * 3600
        await self.ask()
        self.assertEqual(len(self.runs), 5)

    async def test_manual_alts_are_passed_on_and_a_report_without_them_is_not_reused(self):
        await self.ask(teams=False)
        got = await self.ask(alts="you ember")
        self.assertEqual(len(self.runs), 2)
        self.assertEqual(self.runs[-1][0].alts, ("you ember",))
        self.assertIn("manual alts: `you ember`", got.of("status")[-1])
        self.assertIn("not re-run", (await self.ask(alts="You Ember")).of("status")[0])
        self.assertIn("Invalid input: Alt", (await self.ask(alts="a;b")).of("reject")[0])
        self.assertEqual(len(self.runs), 2)

    async def test_same_permissions_and_limits_as_scout(self):
        got = await self.ask(user=5)
        self.assertEqual((got.of("reject"), self.runs), ([NOT_AUTHORISED], []))
        self.assertTrue((await self.ask(user=5, role_ids=(7,))).of("images"))
        self.service.cooldown_until[5] = self.service.clock() + 600
        blocked = await self.ask(user=5, role_ids=(7,), player="Bob")
        self.assertIn("again in", blocked.of("reject")[0])
        self.assertTrue((await self.ask(user=5, role_ids=(7,))).of("images"))   # cached: nothing is scouted
        self.service.active_users.add(5)
        self.assertIn("already have a scout", (await self.ask(user=5, role_ids=(7,))).of("reject")[0])

    async def test_waits_in_the_same_queue_as_scout(self):
        gate = asyncio.Event()
        inner = self.service.run_fn

        async def slow(request, **kw):
            await gate.wait()
            return await inner(request, **kw)

        self.service.run_fn = slow
        first = asyncio.ensure_future(self.ask(teams=False, player="Bob"))
        await asyncio.sleep(0.05)
        second = asyncio.ensure_future(self.ask())
        await asyncio.sleep(0.05)
        self.assertEqual(self.service.waiting, 1)
        gate.set()
        _, got = await asyncio.gather(first, second)
        self.assertIn("#1 in line", got.of("status")[0])

    def test_cache_never_leaves_the_output_folder(self):
        cache = self.service.results
        inside = os.path.join(self.tmp.name, "sub")
        os.makedirs(inside)
        shutil.copy(self.xlsx, os.path.join(inside, "private.xlsx"))
        request = type("R", (), {"tour": None, "format_filter": False, "player": "a", "format": "b", "since": "c", "alts": (), "include_probable": False})
        cache.put(request, os.path.join(inside, "private.xlsx"), None)
        self.assertIsNone(cache.get(request))
        with open(cache.path, "w") as fh:
            fh.write('{"[\\"a\\", \\"b\\", \\"c\\"]": {"xlsx": "sub/private.xlsx", "at": 1000}}')
        self.assertIsNone(cache.get(request))


class Commands(unittest.TestCase):
    def test_five_commands_and_teams_options(self):
        client = ScoutBot(CONFIG, [])
        import discord
        commands = {c.name: c for c in client.tree.get_commands(guild=discord.Object(id=CONFIG.guild_id))}
        self.assertEqual(sorted(commands), ["scout", "scout-alt-remove", "scout-status", "scout-stop", "teams"])
        self.assertEqual([p.name for p in commands["teams"].parameters], ["player", "format", "since", "alts", "probable"])

    def test_teams_reaches_no_library_module(self):
        code = ("import sys, bot, result_cache, sheet_menu, sheet_render, scout; "
                "print(sorted(m for m in sys.modules if m.startswith(('team_library', 'library_'))))")
        done = subprocess.run([sys.executable, "-c", code], cwd=HERE, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=120)
        self.assertEqual(done.stdout.strip(), "[]", done.stderr[-500:])
        for name in ("bot", "result_cache", "sheet_menu", "sheet_render"):
            with open(os.path.join(HERE, name + ".py"), encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
            imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
            imported |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
            self.assertFalse({m for m in imported if m and "library" in m}, name)


def team_finder_workbook(path):
    """A small real Team Finder sheet, made the way reports make it."""
    lines = ["|player|p1|Alice|1", "|player|p2|Bob|2"] + [f"|poke|p1|{s}|" for s in SIX] + ["|switch|p2a: B|Blissey|100/100"]
    for s in SIX:
        lines.append(f"|switch|p1a: {s}|{s}|100/100")
        lines += [f"|move|p1a: {s}|{m}|p2a: B" for m in ("Protect", "Toxic", "Earthquake", "Roost")]
        lines.append(f"|-heal|p1a: {s}|99/100|[from] item: Leftovers")
    log = "\n".join(lines)
    data = team_finder.build({"target_player": "Alice", "format": "gen8ou", "confirmed": [
        {"replay_id": "a", "result": "WIN", "player": "Alice", "date": "2026-01-01", "formatid": "gen8ou"}]},
        lambda rid: log)
    wb = openpyxl.Workbook()
    team_finder.add_sheet(wb, data)
    wb.save(path)


class Images(unittest.IsolatedAsyncioTestCase):
    def test_image_layout_puts_each_set_under_its_sprite(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, out = os.path.join(tmp, "a.xlsx"), os.path.join(tmp, "b.xlsx")
            team_finder_workbook(src)
            prepare_single_sheet(src, TEAM_FINDER, out)
            ws = openpyxl.load_workbook(out)[TEAM_FINDER]
            self.assertIn("Garchomp\nLeftovers", ws["E2"].value)
            self.assertIn("- Earthquake", ws["E2"].value)
            for column in "KLM":                     # the paste, its evidence and the revealed-only text
                self.assertTrue(ws.column_dimensions[column].hidden, column)

    @unittest.skipUnless(shutil.which("soffice") and shutil.which("pdftoppm"), "LibreOffice / poppler not installed")
    async def test_renders_to_png(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "a.xlsx")
            team_finder_workbook(src)
            rendered = await SheetRenderer().render(src, TEAM_FINDER, tmp)
            self.assertEqual(len(rendered.pngs), 1)
            self.assertGreater(os.path.getsize(rendered.pngs[0]), 10000)


if __name__ == "__main__":
    unittest.main()
