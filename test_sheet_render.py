"""Unit tests for sheet_render.py.

Most tests inject a fake soffice/pdftoppm. One guarded class runs the real LibreOffice and pdftoppm on a
TINY workbook created in a temp dir (local only, no network, never the real SorRel file).
"""

import asyncio
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

import openpyxl
from openpyxl.drawing.image import Image as XlImage
from PIL import Image

import sheet_render
from sheet_render import (
    RenderError,
    SHEET_NAMES,
    SheetRenderer,
    cap_width,
    convert_to_pdf,
    pdf_to_pngs,
    prepare_single_sheet,
)


def make_workbook(path, sheets=("Player Resume", "Replay Summary"), with_image=True, columns=1):
    """Tiny workbook: each sheet has text in A1; the first sheet carries a red 40x40 'sprite' at B2."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheets[0]
    for name in sheets[1:]:
        wb.create_sheet(name)
    for n, sheet in enumerate(wb.worksheets):
        sheet["A1"] = f"hello from {sheet.title}"
        for c in range(1, columns + 1):
            sheet.cell(row=3, column=c, value=f"c{c}")
    if with_image:
        sprite = os.path.join(os.path.dirname(path), "red.png")
        Image.new("RGB", (40, 40), (255, 0, 0)).save(sprite)
        wb.worksheets[0].add_image(XlImage(sprite), "B2")
    wb.save(path)


def count_red(png_path):
    with Image.open(png_path) as im:
        colors = im.convert("RGB").getcolors(maxcolors=1 << 22) or []
    return sum(n for n, (r, g, b) in colors if r > 200 and g < 60 and b < 60)


class TmpCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name

    def path(self, name):
        return os.path.join(self.dir, name)


class AsyncTmpCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name

    def path(self, name):
        return os.path.join(self.dir, name)


# ---- fakes ---------------------------------------------------------------------------------------

class FakeProc:
    pid = None  # so the process-group kill falls back to .kill()

    def __init__(self, tools, argv, returncode, hang):
        self.tools, self.argv, self._rc, self.hang = tools, argv, returncode, hang
        self.returncode = None
        self.killed = False

    async def wait(self):
        if self.killed:
            return self.returncode
        if self.hang:
            await asyncio.sleep(3600)
        self.tools.active += 1
        self.tools.max_active = max(self.tools.max_active, self.tools.active)
        try:
            await asyncio.sleep(self.tools.delay)
            self.tools.effect(self.argv)
        finally:
            self.tools.active -= 1
        self.returncode = self._rc
        return self._rc

    def kill(self):
        self.killed = True
        self.returncode = -9


class FakeTools:
    """Stands in for create_subprocess_exec for both 'SOFFICE' and 'PDFTOPPM'."""

    def __init__(self, pages=1, page_width=2000, soffice_rc=0, pdftoppm_rc=0, soffice_hang=False,
                 make_pdf=True, delay=0.0, raises=None):
        self.pages, self.page_width = pages, page_width
        self.soffice_rc, self.pdftoppm_rc, self.soffice_hang = soffice_rc, pdftoppm_rc, soffice_hang
        self.make_pdf, self.delay, self.raises = make_pdf, delay, raises
        self.calls, self.procs, self.outdirs = [], [], []
        self.active = self.max_active = 0

    async def __call__(self, *argv, **kwargs):
        if self.raises:
            raise self.raises
        self.calls.append((list(argv), kwargs))
        if argv[0] == "SOFFICE":
            proc = FakeProc(self, list(argv), self.soffice_rc, self.soffice_hang)
        else:
            proc = FakeProc(self, list(argv), self.pdftoppm_rc, False)
        self.procs.append(proc)
        return proc

    def effect(self, argv):
        if argv[0] == "SOFFICE":
            outdir = argv[argv.index("--outdir") + 1]
            self.outdirs.append(outdir)
            if self.make_pdf and self.soffice_rc == 0:
                stem = os.path.splitext(os.path.basename(argv[-1]))[0]
                with open(os.path.join(outdir, stem + ".pdf"), "wb") as f:
                    f.write(b"%PDF-1.4")
        elif self.pdftoppm_rc == 0:
            prefix = argv[-1]
            last = int(argv[argv.index("-l") + 1])
            width = len(str(self.pages))  # poppler pads to the digits of the document's page count
            for n in range(1, min(self.pages, last) + 1):
                Image.new("RGB", (self.page_width, 300), (255, 255, 255)).save(f"{prefix}-{str(n).zfill(width)}.png")


# ---- tests ---------------------------------------------------------------------------------------

class TestConstants(unittest.TestCase):
    def test_sheet_names_match_excel_writer(self):
        from excel_writer import SHEET_BUILDERS
        from team_finder import SHEET
        self.assertEqual(list(SHEET_NAMES), [name for name, _ in SHEET_BUILDERS] + [SHEET])

    def test_defaults(self):
        self.assertEqual((sheet_render.DPI, sheet_render.MAX_WIDTH, sheet_render.MAX_PAGES), (150, 1600, 10))


class TestPrepareSingleSheet(TmpCase):
    def test_keeps_only_target_sheet_with_print_setup(self):
        src, out = self.path("src.xlsx"), self.path("out.xlsx")
        make_workbook(src)
        prepare_single_sheet(src, "Replay Summary", out)
        wb = openpyxl.load_workbook(out)
        self.assertEqual(wb.sheetnames, ["Replay Summary"])
        ws = wb["Replay Summary"]
        self.assertEqual(ws.page_setup.orientation, "landscape")
        self.assertEqual(ws.page_setup.fitToWidth, 1)
        self.assertEqual(ws.page_setup.fitToHeight, 0)
        self.assertTrue(ws.sheet_properties.pageSetUpPr.fitToPage)
        self.assertEqual(ws["A1"].value, "hello from Replay Summary")

    def test_embedded_images_survive_the_in_place_edit(self):
        src, out = self.path("src.xlsx"), self.path("out.xlsx")
        make_workbook(src)
        prepare_single_sheet(src, "Player Resume", out)
        self.assertEqual(len(openpyxl.load_workbook(out)["Player Resume"]._images), 1)

    def test_source_workbook_is_not_modified(self):
        src, out = self.path("src.xlsx"), self.path("out.xlsx")
        make_workbook(src)
        with open(src, "rb") as f:
            before = f.read()
        prepare_single_sheet(src, "Player Resume", out)
        with open(src, "rb") as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(openpyxl.load_workbook(src).sheetnames, ["Player Resume", "Replay Summary"])

    def test_returns_max_column(self):
        src, out = self.path("src.xlsx"), self.path("out.xlsx")
        make_workbook(src, columns=20)
        self.assertEqual(prepare_single_sheet(src, "Player Resume", out), 20)

    def test_errors_are_render_errors_without_paths(self):
        src, out = self.path("src.xlsx"), self.path("out.xlsx")
        make_workbook(src)
        with self.assertRaises(RenderError) as ctx:
            prepare_single_sheet(src, "Teams Used", out)
        self.assertNotIn(self.dir, str(ctx.exception))
        with self.assertRaises(RenderError):
            prepare_single_sheet(self.path("missing.xlsx"), "Player Resume", out)
        bad = self.path("bad.xlsx")
        with open(bad, "wb") as f:
            f.write(b"this is not a zip")
        with self.assertRaises(RenderError) as ctx:
            prepare_single_sheet(bad, "Player Resume", out)
        self.assertNotIn(self.dir, str(ctx.exception))


class TestConvertToPdf(AsyncTmpCase):
    def setUp(self):
        super().setUp()
        self.xlsx = self.path("prepared.xlsx")
        with open(self.xlsx, "wb") as f:
            f.write(b"x")

    async def test_argv_and_spawn_options(self):
        tools = FakeTools()
        with patch.dict(os.environ, {"SCOUT_BOT_TOKEN": "SECRET", "KEEP": "1"}):
            pdf = await convert_to_pdf(self.xlsx, self.dir, soffice="SOFFICE", timeout=5, spawn=tools)
        argv, kwargs = tools.calls[0]
        self.assertEqual(argv[0], "SOFFICE")
        self.assertTrue(argv[1].startswith("-env:UserInstallation=file:///"))
        self.assertEqual(argv[2:], ["--headless", "--infilter=Calc MS Excel 2007 XML", "--convert-to", "pdf",
                                    "--outdir", self.dir, self.xlsx])
        self.assertTrue(kwargs["start_new_session"])
        self.assertEqual(kwargs["stdin"], asyncio.subprocess.DEVNULL)
        self.assertNotIn("shell", kwargs)
        self.assertNotIn("SCOUT_BOT_TOKEN", kwargs["env"])
        self.assertEqual(kwargs["env"].get("KEEP"), "1")
        self.assertEqual(pdf, self.path("prepared.pdf"))
        self.assertTrue(os.path.isfile(pdf))

    async def test_profile_is_unique_per_conversion_and_removed(self):
        tools = FakeTools()
        await convert_to_pdf(self.xlsx, self.dir, soffice="SOFFICE", spawn=tools)
        await convert_to_pdf(self.xlsx, self.dir, soffice="SOFFICE", spawn=tools)
        profiles = [a[0][1].split("file://", 1)[1] for a in tools.calls]
        self.assertNotEqual(profiles[0], profiles[1])
        for p in profiles:
            self.assertFalse(os.path.exists(p))

    async def test_timeout_kills_process_and_cleans_profile(self):
        tools = FakeTools(soffice_hang=True)
        with self.assertRaises(RenderError) as ctx:
            await convert_to_pdf(self.xlsx, self.dir, soffice="SOFFICE", timeout=0.05, spawn=tools)
        self.assertIn("timed out", str(ctx.exception))
        self.assertTrue(tools.procs[0].killed)
        self.assertFalse(os.path.exists(tools.calls[0][0][1].split("file://", 1)[1]))

    async def test_failures_raise_render_error(self):
        for tools in (FakeTools(soffice_rc=1), FakeTools(make_pdf=False),
                      FakeTools(raises=FileNotFoundError("soffice")), FakeTools(raises=PermissionError("x"))):
            with self.assertRaises(RenderError):
                await convert_to_pdf(self.xlsx, self.dir, soffice="SOFFICE", spawn=tools)

    async def test_cancellation_kills_process(self):
        tools = FakeTools(soffice_hang=True)
        task = asyncio.create_task(convert_to_pdf(self.xlsx, self.dir, soffice="SOFFICE", timeout=60, spawn=tools))
        for _ in range(20):
            await asyncio.sleep(0)
            if tools.procs:
                break
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(tools.procs[0].killed)


class TestPdfToPngs(AsyncTmpCase):
    async def test_argv_and_page_order(self):
        tools = FakeTools(pages=3)
        out = self.path("png")
        pngs, truncated = await pdf_to_pngs("/x/doc.pdf", out, pdftoppm="PDFTOPPM", spawn=tools)
        argv, kwargs = tools.calls[0]
        self.assertEqual(argv, ["PDFTOPPM", "-r", "150", "-f", "1", "-l", "11", "-png", "/x/doc.pdf",
                                os.path.join(out, "page")])
        self.assertNotIn("shell", kwargs)
        self.assertEqual([os.path.basename(p) for p in pngs], ["page-1.png", "page-2.png", "page-3.png"])
        self.assertFalse(truncated)

    async def test_more_than_max_pages_is_truncated_in_numeric_order(self):
        tools = FakeTools(pages=12)  # poppler writes page-01 ... page-11 (we ask for 11)
        pngs, truncated = await pdf_to_pngs("/x/doc.pdf", self.path("png"), pdftoppm="PDFTOPPM", spawn=tools)
        self.assertTrue(truncated)
        self.assertEqual(len(pngs), 10)
        self.assertEqual([os.path.basename(p) for p in pngs][:3], ["page-01.png", "page-02.png", "page-03.png"])
        self.assertEqual(os.path.basename(pngs[-1]), "page-10.png")

    async def test_exactly_max_pages_is_not_truncated(self):
        pngs, truncated = await pdf_to_pngs("/x/doc.pdf", self.path("png"), pdftoppm="PDFTOPPM",
                                            spawn=FakeTools(pages=10))
        self.assertEqual(len(pngs), 10)
        self.assertFalse(truncated)

    async def test_custom_dpi_and_max_pages(self):
        tools = FakeTools(pages=2)
        await pdf_to_pngs("/x/doc.pdf", self.path("png"), pdftoppm="PDFTOPPM", dpi=200, max_pages=2, spawn=tools)
        argv = tools.calls[0][0]
        self.assertEqual(argv[argv.index("-r") + 1], "200")
        self.assertEqual(argv[argv.index("-l") + 1], "3")

    async def test_no_pages_or_failure_raise(self):
        with self.assertRaises(RenderError):
            await pdf_to_pngs("/x/doc.pdf", self.path("a"), pdftoppm="PDFTOPPM", spawn=FakeTools(pages=0))
        with self.assertRaises(RenderError):
            await pdf_to_pngs("/x/doc.pdf", self.path("b"), pdftoppm="PDFTOPPM", spawn=FakeTools(pdftoppm_rc=1))


class TestCapWidth(TmpCase):
    def make_png(self, name, size, mode="RGB"):
        p = self.path(name)
        Image.new(mode, size, (10, 20, 30) if mode == "RGB" else (10, 20, 30, 255)).save(p)
        return p

    def test_wide_image_is_scaled_to_1600_with_aspect_preserved(self):
        p = self.make_png("w.png", (2000, 500))
        self.assertEqual(cap_width(p), (1600, 400))
        with Image.open(p) as im:
            self.assertEqual(im.size, (1600, 400))

    def test_narrow_and_exact_images_are_untouched(self):
        for size in [(1200, 300), (1600, 300)]:
            p = self.make_png(f"n{size[0]}.png", size)
            with open(p, "rb") as f:
                before = f.read()
            self.assertEqual(cap_width(p), size)
            with open(p, "rb") as f:
                self.assertEqual(f.read(), before)

    def test_rgba_survives(self):
        p = self.make_png("a.png", (2400, 100), mode="RGBA")
        cap_width(p)
        with Image.open(p) as im:
            self.assertEqual((im.size, im.mode), ((1600, 67), "RGBA"))

    def test_custom_cap(self):
        p = self.make_png("c.png", (1000, 100))
        self.assertEqual(cap_width(p, max_width=500), (500, 50))


class TestSheetRenderer(AsyncTmpCase):
    def setUp(self):
        super().setUp()
        self.xlsx = self.path("report.xlsx")
        make_workbook(self.xlsx)
        self.out = self.path("out")
        os.makedirs(self.out)

    def renderer(self, tools, **kw):
        return SheetRenderer(soffice="SOFFICE", pdftoppm="PDFTOPPM", spawn=tools, **kw)

    async def test_end_to_end_with_fake_tools(self):
        tools = FakeTools(pages=2, page_width=2000)
        res = await self.renderer(tools).render(self.xlsx, "Player Resume", self.out)
        self.assertEqual([os.path.basename(p) for p in res.pngs], ["player_resume_1.png", "player_resume_2.png"])
        for p in res.pngs:
            self.assertEqual(os.path.dirname(p), self.out)
            with Image.open(p) as im:
                self.assertEqual(im.size[0], 1600)  # capped from 2000
        self.assertEqual(sorted(os.listdir(self.out)), ["player_resume_1.png", "player_resume_2.png"])
        self.assertFalse(res.truncated)
        self.assertFalse(res.wide)
        # the scratch directory used for the conversion is gone
        self.assertFalse(os.path.exists(tools.outdirs[0]))
        # the prepared single-sheet workbook was what LibreOffice converted, not the original report
        self.assertEqual(os.path.basename(tools.calls[0][0][-1]), "prepared.xlsx")

    async def test_narrow_pages_are_not_resized(self):
        res = await self.renderer(FakeTools(pages=1, page_width=1200)).render(self.xlsx, "Replay Summary", self.out)
        with Image.open(res.pngs[0]) as im:
            self.assertEqual(im.size[0], 1200)

    async def test_wide_sheet_is_flagged(self):
        wide = self.path("wide.xlsx")
        make_workbook(wide, columns=20)
        res = await self.renderer(FakeTools()).render(wide, "Player Resume", self.out)
        self.assertTrue(res.wide)

    async def test_long_sheet_is_truncated_to_max_pages(self):
        res = await self.renderer(FakeTools(pages=12)).render(self.xlsx, "Replay Summary", self.out)
        self.assertTrue(res.truncated)
        self.assertEqual(len(res.pngs), 10)

    async def test_unknown_sheet_or_missing_workbook_never_spawns(self):
        tools = FakeTools()
        r = self.renderer(tools)
        with self.assertRaises(RenderError):
            await r.render(self.xlsx, "Not A Sheet", self.out)
        with self.assertRaises(RenderError):
            await r.render(self.path("gone.xlsx"), "Player Resume", self.out)
        with self.assertRaises(RenderError):
            await r.render("", "Player Resume", self.out)
        self.assertEqual(tools.calls, [])

    async def test_sheet_missing_from_workbook(self):
        with self.assertRaises(RenderError):
            await self.renderer(FakeTools()).render(self.xlsx, "Teams Used", self.out)  # valid name, not in this file

    async def test_conversion_failure_leaves_out_dir_empty(self):
        with self.assertRaises(RenderError):
            await self.renderer(FakeTools(soffice_rc=1)).render(self.xlsx, "Player Resume", self.out)
        self.assertEqual(os.listdir(self.out), [])

    async def test_renders_are_serialised_by_the_lock(self):
        tools = FakeTools(pages=1, delay=0.03)
        r = self.renderer(tools)
        out2 = self.path("out2")
        os.makedirs(out2)
        await asyncio.gather(r.render(self.xlsx, "Player Resume", self.out),
                             r.render(self.xlsx, "Replay Summary", out2))
        self.assertEqual(tools.max_active, 1)
        self.assertEqual(len(tools.calls), 4)  # 2 renders x (soffice + pdftoppm)

    async def test_timeouts_are_passed_through(self):
        tools = FakeTools(soffice_hang=True)
        with self.assertRaises(RenderError) as ctx:
            await self.renderer(tools, convert_timeout=0.05).render(self.xlsx, "Player Resume", self.out)
        self.assertIn("timed out", str(ctx.exception))
        self.assertTrue(tools.procs[0].killed)


@unittest.skipUnless(shutil.which("soffice") and shutil.which("pdftoppm"),
                     "LibreOffice and pdftoppm are needed for the real-tool test")
class TestRealToolsOnTinyWorkbook(AsyncTmpCase):
    """Local only: real soffice + pdftoppm on a tiny workbook created in a temp dir."""

    async def test_two_sheets_render_and_the_sprite_survives(self):
        xlsx = self.path("tiny.xlsx")
        make_workbook(xlsx)
        renderer = SheetRenderer()
        out1, out2 = self.path("o1"), self.path("o2")
        os.makedirs(out1)
        os.makedirs(out2)

        first = await renderer.render(xlsx, "Player Resume", out1)
        second = await renderer.render(xlsx, "Replay Summary", out2)  # a second, separate LibreOffice profile

        for res in (first, second):
            self.assertGreaterEqual(len(res.pngs), 1)
            for p in res.pngs:
                with open(p, "rb") as f:
                    self.assertEqual(f.read(8), b"\x89PNG\r\n\x1a\n")
                with Image.open(p) as im:
                    self.assertLessEqual(im.size[0], 1600)
        self.assertGreater(count_red(first.pngs[0]), 500)  # the embedded red sprite is rendered
        self.assertEqual(count_red(second.pngs[0]), 0)  # that sheet has no sprite
        self.assertFalse(first.truncated or first.wide)


class TestSheetPageCaps(AsyncTmpCase):
    """Per-sheet page caps: Unconfirmed is cut to 2 pages in the menu; everything else keeps the default."""

    def setUp(self):
        super().setUp()
        self.xlsx = self.path("report.xlsx")
        make_workbook(self.xlsx, sheets=("Unconfirmed", "Player Resume"))

    def out_dir(self, name):
        d = self.path(name)
        os.makedirs(d)
        return d

    def renderer(self, tools, **kw):
        return SheetRenderer(soffice="SOFFICE", pdftoppm="PDFTOPPM", spawn=tools, **kw)

    @staticmethod
    def last_page_asked(tools):
        argv = next(a for a, _ in tools.calls if a[0] == "PDFTOPPM")
        return argv[argv.index("-l") + 1]

    def test_caps_table(self):
        self.assertEqual(sheet_render.SHEET_PAGE_CAPS, {"Unconfirmed": 2})
        self.assertTrue(set(sheet_render.SHEET_PAGE_CAPS) <= set(SHEET_NAMES))

    async def test_unconfirmed_is_cut_to_two_pages_and_flagged_truncated(self):
        tools = FakeTools(pages=8)
        res = await self.renderer(tools).render(self.xlsx, "Unconfirmed", self.out_dir("o"))
        self.assertEqual(self.last_page_asked(tools), "3")  # cap + 1, so truncation can be detected
        self.assertEqual(len(res.pngs), 2)
        self.assertTrue(res.truncated)

    async def test_other_sheets_keep_the_default_cap(self):
        tools = FakeTools(pages=8)
        res = await self.renderer(tools).render(self.xlsx, "Player Resume", self.out_dir("o"))
        self.assertEqual(self.last_page_asked(tools), "11")
        self.assertEqual(len(res.pngs), 8)
        self.assertFalse(res.truncated)

    async def test_unconfirmed_with_two_or_fewer_pages_is_not_truncated(self):
        for pages in (2, 1):
            res = await self.renderer(FakeTools(pages=pages)).render(self.xlsx, "Unconfirmed",
                                                                      self.out_dir(f"o{pages}"))
            self.assertEqual(len(res.pngs), pages)
            self.assertFalse(res.truncated)

    async def test_cap_never_raises_a_lower_renderer_limit(self):
        tools = FakeTools(pages=5)
        res = await self.renderer(tools, max_pages=1).render(self.xlsx, "Unconfirmed", self.out_dir("o"))
        self.assertEqual(self.last_page_asked(tools), "2")
        self.assertEqual(len(res.pngs), 1)
        self.assertTrue(res.truncated)


if __name__ == "__main__":
    unittest.main()
