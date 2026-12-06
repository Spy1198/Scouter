"""Unit tests for drive_upload.py. A fake rclone (injected spawn, or a local shell script): no network."""

import test_support  # noqa: F401  (installs the stdin guard: a test must never block on input())
import asyncio
import os
import stat
import tempfile
import unittest
from unittest.mock import patch

import drive_upload
from drive_upload import sheets_link, upload_to_drive, valid_link

FILE_ID = "1AbCdEfGhIjKlMnOpQrStUvWxYz012345"
LINK = f"https://drive.google.com/open?id={FILE_ID}"       # what `rclone link` prints
SHEETS = f"https://docs.google.com/spreadsheets/d/{FILE_ID}/edit"   # what the bot posts
NOTICE = "NOTICE: gdrive: This remote uses rclone's shared Google Drive client_id, which is being retired\n"


class FakeProc:
    def __init__(self, stdout=b"", stderr=b"", returncode=0, hang=False):
        self._out, self._err, self.hang = stdout, stderr, hang
        self.returncode = None if hang else returncode
        self.killed = False

    async def communicate(self):
        if self.hang:
            await asyncio.sleep(3600)
        return self._out, self._err

    def kill(self):
        self.killed = True
        self.returncode = -9

    async def wait(self):
        return self.returncode


class FakeRclone:
    """Callable standing in for asyncio.create_subprocess_exec; behaviour is keyed on the rclone sub-command."""

    def __init__(self, copy=None, link=None, raises=None):
        self.copy = copy or dict(returncode=0)
        self.link = link or dict(stdout=(LINK + "\n").encode(), stderr=NOTICE.encode(), returncode=0)
        self.raises = raises
        self.calls = []  # (argv, kwargs)
        self.procs = []

    async def __call__(self, *argv, **kwargs):
        if self.raises:
            raise self.raises
        self.calls.append((list(argv), kwargs))
        spec = self.copy if argv[1] == "copy" else self.link
        proc = FakeProc(**spec)
        self.procs.append(proc)
        return proc

    @property
    def subcommands(self):
        return [argv[1] for argv, _ in self.calls]


class UploadTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.xlsx = os.path.join(self.tmp.name, "SorRel_gen9ou_20261116_020000.xlsx")
        with open(self.xlsx, "wb") as f:
            f.write(b"x")


class TestValidLink(unittest.TestCase):
    def test_accepts_single_https_url(self):
        self.assertEqual(valid_link(LINK + "\n"), LINK)
        self.assertEqual(valid_link("  " + LINK + "  "), LINK)

    def test_rejects_everything_else(self):
        for bad in ["", "   \n", "not a url", "http://drive.google.com/x", "https://a b", "https://a\nhttps://b",
                    "ftp://x", "https://", "ERROR: boom https://x"]:
            self.assertIsNone(valid_link(bad), msg=repr(bad))


class TestUploadWithFakeSpawn(UploadTestCase):
    async def test_success_returns_link_and_runs_copy_then_link(self):
        fake = FakeRclone()
        link = await upload_to_drive(self.xlsx, spawn=fake)
        self.assertEqual(link, SHEETS)
        self.assertEqual(fake.subcommands, ["copy", "link"])
        self.assertEqual(fake.calls[0][0][:4], ["rclone", "copy", self.xlsx, "gdrive:Scouter/"])
        self.assertEqual(fake.calls[1][0][:3], ["rclone", "link", "gdrive:Scouter/SorRel_gen9ou_20261116_020000.xlsx"])

    async def test_rclone_gets_its_own_timeouts_and_retries(self):
        fake = FakeRclone()
        await upload_to_drive(self.xlsx, spawn=fake)
        copy = fake.calls[0][0]
        for flag, value in (("--timeout", "60s"), ("--contimeout", "30s"), ("--retries", "3"),
                            ("--low-level-retries", "5")):
            self.assertEqual(copy[copy.index(flag) + 1], value)

    async def test_argv_only_no_shell_and_no_stdin(self):
        fake = FakeRclone()
        with patch.dict(os.environ, {"SCOUT_BOT_TOKEN": "SECRET", "HOME_LIKE": "kept"}):
            await upload_to_drive(self.xlsx, spawn=fake)
        for argv, kwargs in fake.calls:
            self.assertTrue(all(isinstance(a, str) for a in argv))
            self.assertNotIn("shell", kwargs)
            self.assertEqual(kwargs["stdin"], asyncio.subprocess.DEVNULL)
            self.assertEqual(kwargs["stdout"], asyncio.subprocess.PIPE)
            self.assertEqual(kwargs["stderr"], asyncio.subprocess.PIPE)
            self.assertNotIn("SCOUT_BOT_TOKEN", kwargs["env"])
            self.assertEqual(kwargs["env"].get("HOME_LIKE"), "kept")

    async def test_stderr_notice_is_ignored(self):
        link = await upload_to_drive(self.xlsx, spawn=FakeRclone())
        self.assertEqual(link, SHEETS)  # the NOTICE text on stderr did not leak into the link

    async def test_custom_remote_without_trailing_slash(self):
        fake = FakeRclone()
        await upload_to_drive(self.xlsx, remote="gdrive:Other", rclone="/usr/bin/rclone", spawn=fake)
        self.assertEqual(fake.calls[0][0][:4], ["/usr/bin/rclone", "copy", self.xlsx, "gdrive:Other/"])
        self.assertEqual(fake.calls[1][0][2], "gdrive:Other/SorRel_gen9ou_20261116_020000.xlsx")

    async def test_copy_failure_returns_none_and_skips_link(self):
        fake = FakeRclone(copy=dict(returncode=1, stderr=b"Failed to copy"))
        self.assertIsNone(await upload_to_drive(self.xlsx, spawn=fake, pauses=(0, 0)))
        self.assertEqual(fake.subcommands, ["copy", "copy", "copy"])         # three attempts, then no link

    async def test_link_failure_returns_none(self):
        fake = FakeRclone(link=dict(returncode=1, stdout=b"", stderr=b"boom"))
        self.assertIsNone(await upload_to_drive(self.xlsx, spawn=fake, link_retry_pause=0))
        self.assertEqual(fake.subcommands, ["copy", "link", "link"])  # one retry, copy not repeated

    async def test_link_timeout_then_retry_with_longer_timeout_succeeds(self):
        class Flaky(FakeRclone):
            async def __call__(self, *argv, **kw):
                proc = await super().__call__(*argv, **kw)
                if argv[1] == "link" and self.subcommands.count("link") == 1:
                    proc.hang = True
                    proc.returncode = None
                return proc

        fake = Flaky()
        link = await upload_to_drive(self.xlsx, link_timeout=0.05, link_retry_timeout=5, link_retry_pause=0, spawn=fake)
        self.assertEqual(link, SHEETS)
        self.assertEqual(fake.subcommands, ["copy", "link", "link"])

    async def test_empty_or_non_url_link_returns_none(self):
        for out in [b"", b"\n", b"hello world\n", b"http://insecure.example/x\n", b"https://a\nhttps://b\n"]:
            fake = FakeRclone(link=dict(stdout=out, returncode=0))
            self.assertIsNone(await upload_to_drive(self.xlsx, spawn=fake, link_retry_pause=0), msg=repr(out))

    async def test_copy_timeout_kills_and_returns_none(self):
        fake = FakeRclone(copy=dict(hang=True))
        self.assertIsNone(await upload_to_drive(self.xlsx, copy_timeout=0.05, pauses=(0, 0), spawn=fake))
        self.assertTrue(all(p.killed for p in fake.procs))
        self.assertEqual(fake.subcommands, ["copy", "copy", "copy"])

    async def test_link_timeout_kills_and_returns_none(self):
        fake = FakeRclone(link=dict(hang=True))
        self.assertIsNone(await upload_to_drive(self.xlsx, link_timeout=0.05, link_retry_timeout=0.05,
                                                     link_retry_pause=0, spawn=fake))
        self.assertTrue(fake.procs[1].killed)

    async def test_a_copy_that_hangs_once_is_retried_and_succeeds(self):
        class HangsOnce(FakeRclone):
            async def __call__(self, *argv, **kw):
                proc = await super().__call__(*argv, **kw)
                if argv[1] == "copy" and self.subcommands.count("copy") == 1:
                    proc.hang, proc.returncode = True, None
                return proc

        fake = HangsOnce()
        with self.assertLogs("scout.drive", level="INFO") as cm:
            link = await upload_to_drive(self.xlsx, copy_timeout=0.05, pauses=(0, 0), spawn=fake)
        self.assertEqual(link, SHEETS)
        self.assertEqual(fake.subcommands, ["copy", "copy", "link"])
        self.assertTrue(fake.procs[0].killed)
        attempts = [m for m in cm.output if "drive upload attempt" in m]
        self.assertEqual(len(attempts), 2)
        self.assertIn("failed", attempts[0])
        self.assertIn("ok", attempts[1])
        self.assertTrue(all(" MB, " in m and "s (timeout" in m for m in attempts))   # size and elapsed time

    async def test_the_wait_between_attempts_grows(self):
        fake = FakeRclone(copy=dict(returncode=1))
        waits = []

        async def record(seconds):
            waits.append(seconds)

        with patch("drive_upload.asyncio.sleep", record):
            self.assertIsNone(await upload_to_drive(self.xlsx, spawn=fake, pauses=(5, 20)))
        self.assertEqual(waits, [5, 20])

    def test_the_timeout_scales_with_the_file_but_never_drops_below_180(self):
        mb = 1024 * 1024
        self.assertEqual(drive_upload.copy_timeout_for(13 * mb), max(180, 13 * drive_upload.COPY_SECONDS_PER_MB))
        self.assertEqual(drive_upload.copy_timeout_for(1), 180)
        self.assertEqual(drive_upload.copy_timeout_for(100 * mb), 100 * drive_upload.COPY_SECONDS_PER_MB)
        self.assertGreater(drive_upload.copy_timeout_for(100 * mb), drive_upload.copy_timeout_for(13 * mb))

    def test_the_retry_command_names_the_file_and_the_remote(self):
        cmd = drive_upload.retry_command("output/A b.xlsx")
        self.assertEqual(cmd, 'rclone copy "output/A b.xlsx" gdrive:Scouter/ && rclone link "gdrive:Scouter/A b.xlsx"')

    async def test_rclone_missing_returns_none(self):
        self.assertIsNone(await upload_to_drive(self.xlsx, spawn=FakeRclone(raises=FileNotFoundError("rclone"))))

    async def test_unexpected_error_returns_none(self):
        self.assertIsNone(await upload_to_drive(self.xlsx, spawn=FakeRclone(raises=RuntimeError("weird"))))

    async def test_missing_workbook_returns_none_without_calling_rclone(self):
        fake = FakeRclone()
        self.assertIsNone(await upload_to_drive(os.path.join(self.tmp.name, "nope.xlsx"), spawn=fake))
        self.assertIsNone(await upload_to_drive("", spawn=fake))
        self.assertEqual(fake.calls, [])

    async def test_cancellation_kills_the_process(self):
        fake = FakeRclone(copy=dict(hang=True))
        task = asyncio.create_task(upload_to_drive(self.xlsx, copy_timeout=60, spawn=fake))
        for _ in range(20):
            await asyncio.sleep(0)
            if fake.procs:
                break
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(fake.procs[0].killed)

    async def test_link_is_never_logged(self):
        with self.assertLogs("scout.drive", level="DEBUG") as cm:
            link = await upload_to_drive(self.xlsx, spawn=FakeRclone())
        self.assertEqual(link, SHEETS)
        text = " ".join(cm.output)
        self.assertNotIn(FILE_ID, text)
        self.assertNotIn("drive.google.com", text)
        self.assertNotIn("docs.google.com", text)

    async def test_failure_logs_do_not_include_stderr_or_paths(self):
        fake = FakeRclone(copy=dict(returncode=3, stderr=b"secret-ish stderr /home/user/.config/rclone"))
        with self.assertLogs("scout.drive", level="WARNING") as cm:
            await upload_to_drive(self.xlsx, spawn=fake, pauses=(0, 0))
        text = " ".join(cm.output)
        self.assertNotIn("secret-ish", text)
        self.assertNotIn(self.xlsx, text)


class TestSheetsLink(unittest.IsolatedAsyncioTestCase):
    def test_every_form_of_the_drive_link_becomes_the_sheets_address(self):
        for link in (LINK, f"https://drive.google.com/file/d/{FILE_ID}/view", f"https://drive.google.com/file/d/{FILE_ID}/view?usp=sharing",
                     f"https://drive.google.com/uc?id={FILE_ID}&export=download"):
            self.assertEqual(sheets_link(link), SHEETS, link)

    def test_a_link_without_a_readable_file_id_stays_as_it_was(self):
        for link in ("https://drive.google.com/open?id=short", "https://example.com/x", "https://drive.google.com/drive/folders/",
                     ""):
            self.assertEqual(sheets_link(link), link)

    async def test_the_upload_and_the_sharing_command_are_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "x.xlsx")
            open(path, "wb").write(b"x")
            fake = FakeRclone()
            link = await upload_to_drive(path, spawn=fake, pauses=(0, 0))
        self.assertEqual(link, SHEETS)                         # the file is still uploaded as an .xlsx and linked by rclone
        self.assertEqual(fake.subcommands, ["copy", "link"])


class TestUploadWithScriptAsRclone(UploadTestCase):
    """Runs a real subprocess, but it is a local shell script standing in for rclone: no network."""

    def make_script(self, body):
        path = os.path.join(self.tmp.name, "fake_rclone.sh")
        self.log = os.path.join(self.tmp.name, "calls.log")
        with open(path, "w") as f:
            f.write("#!/bin/sh\n" + f'echo "$@" >> "{self.log}"\n' + body)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        return path

    def logged(self):
        with open(self.log) as f:
            return f.read().splitlines()

    async def test_success_through_a_real_subprocess(self):
        script = self.make_script(
            'echo "NOTICE: shared client_id" >&2\n'
            'if [ "$1" = "link" ]; then echo "https://drive.google.com/open?id=1AbCdEfGhIjKlMnOpQrStUvWxYz012345"; fi\n'
        )
        link = await upload_to_drive(self.xlsx, rclone=script)
        self.assertEqual(link, SHEETS)
        copy, link = self.logged()
        self.assertTrue(copy.startswith(f"copy {self.xlsx} gdrive:Scouter/ --timeout 60s"))
        self.assertTrue(link.startswith("link gdrive:Scouter/SorRel_gen9ou_20261116_020000.xlsx"))

    async def test_nonzero_exit_through_a_real_subprocess(self):
        script = self.make_script('echo "Failed" >&2\nexit 1\n')
        self.assertIsNone(await upload_to_drive(self.xlsx, rclone=script, pauses=(0, 0)))
        self.assertEqual({l.split()[0] for l in self.logged()}, {"copy"})  # three attempts, link never tried

    async def test_timeout_through_a_real_subprocess(self):
        script = self.make_script("exec sleep 30\n")
        self.assertIsNone(await upload_to_drive(self.xlsx, rclone=script, copy_timeout=0.3, attempts=1))

    async def test_missing_binary(self):
        self.assertIsNone(await upload_to_drive(self.xlsx, rclone=os.path.join(self.tmp.name, "no-such-rclone")))

    async def test_filename_with_spaces_stays_one_argument(self):
        spaced = os.path.join(self.tmp.name, "Wi Fihec Tuceg_gen9ou_20261116_020000.xlsx")
        with open(spaced, "wb") as f:
            f.write(b"x")
        script = self.make_script('if [ "$1" = "link" ]; then echo "https://example.com/ok"; fi\n'
                                  'for a in "$@"; do echo "ARG:$a" >> "$0.args"; done\n')
        self.assertEqual(await upload_to_drive(spaced, rclone=script), "https://example.com/ok")
        with open(script + ".args") as f:
            args = f.read().splitlines()
        self.assertIn(f"ARG:{spaced}", args)
        self.assertIn("ARG:gdrive:Scouter/Wi Fihec Tuceg_gen9ou_20261116_020000.xlsx", args)


class TestModuleDefaults(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(drive_upload.DEFAULT_REMOTE, "gdrive:Scouter/")
        self.assertEqual(drive_upload.DEFAULT_RCLONE, "rclone")
        self.assertGreater(drive_upload.COPY_TIMEOUT, drive_upload.LINK_TIMEOUT)


if __name__ == "__main__":
    unittest.main()
