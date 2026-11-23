"""A test must never block on stdin (e.g. the "Fetch missing replay logs? [y/N]:" prompt in a real terminal)."""
import glob
import os
import re
import subprocess
import sys
import unittest

import test_support

HERE = os.path.dirname(os.path.abspath(__file__))
# Test modules that import (or patch) code which can call input() must install the guard via test_support.
RISKY = re.compile(r"^\s*(?:import|from)\s+(?:pipeline|scout|scout_runner|bot|crawler)\b"
                   r"|[\"'](?:pipeline|scout|scout_runner|bot|crawler)\.[A-Za-z_]", re.M)
GUARDED = re.compile(r"^\s*(?:import test_support|from test_support import)", re.M)


class TestGuardInstalled(unittest.TestCase):
    def test_input_refuses(self):
        with self.assertRaises(test_support.StdinReadError):
            input("Fetch missing replay logs? [y/N]: ")

    def test_stdin_is_not_a_tty_and_reads_fail(self):
        self.assertFalse(sys.stdin.isatty())
        with self.assertRaises(test_support.StdinReadError):
            sys.stdin.readline()

    def test_explicit_patches_still_win(self):
        from unittest import mock
        with mock.patch("builtins.input", return_value="n"), mock.patch("sys.stdin") as stdin:
            stdin.isatty.return_value = True
            self.assertEqual(input("?"), "n")
            self.assertTrue(sys.stdin.isatty())


class TestEveryRiskyModuleImportsTheGuard(unittest.TestCase):
    def test_modules_that_can_reach_input_import_test_support(self):
        missing = []
        for path in sorted(glob.glob(os.path.join(HERE, "test_*.py"))):
            name = os.path.basename(path)
            if name in ("test_support.py", "test_stdin_guard.py"):
                continue
            with open(path, encoding="utf-8") as fh:
                src = fh.read()
            if RISKY.search(src) and not GUARDED.search(src):
                missing.append(name)
        self.assertEqual(missing, [], "add `import test_support` to these test modules")


@unittest.skipUnless(sys.platform.startswith("linux"), "needs a pty")
class TestNoHangInRealTerminal(unittest.TestCase):
    def test_input_fails_fast_under_a_pty(self):
        import pty
        import select
        import time
        code = ("import test_support\n"
                "try:\n    input('Fetch missing replay logs? [y/N]: ')\n"
                "except test_support.StdinReadError:\n    print('GUARD-OK')\n")
        pid, fd = pty.fork()
        if pid == 0:  # child: stdin/stdout are the pty slave, i.e. a real terminal
            os.chdir(HERE)
            os.execv(sys.executable, [sys.executable, "-c", code])
        out, end = b"", time.time() + 20
        try:
            while time.time() < end:
                if select.select([fd], [], [], 0.5)[0]:
                    try:
                        chunk = os.read(fd, 4096)
                    except OSError:
                        break
                    if not chunk:
                        break
                    out += chunk
            else:
                self.fail("child blocked on stdin under a pty")
        finally:
            try:
                os.kill(pid, 9)
            except OSError:
                pass
            os.waitpid(pid, 0)
            os.close(fd)
        self.assertIn(b"GUARD-OK", out)


if __name__ == "__main__":
    unittest.main()
