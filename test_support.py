"""Shared test helper: keep tests away from the real scout.db.

scout.py and pipeline.run_pipeline() open DEFAULT_DB_PATH ("scout.db", relative to the working folder) when no
database is given. Run from the project folder that is the 2.8 GB live database: tests that forgot a db argument
read (and could write) it, and took over an hour. Modules that call scout.main() / run_pipeline() use

    from test_support import isolate_default_db
    setUpModule, tearDownModule = isolate_default_db()

so those calls get a throw-away database in a temp folder instead.
"""
import builtins
import io
import os
import shutil
import sys
import tempfile
from unittest import mock


class StdinReadError(AssertionError):
    """A test tried to read from stdin (input() / sys.stdin.read*); patch the prompt in the test instead."""


class _NoStdin(io.StringIO):
    """Stand-in for sys.stdin: never a terminal, always empty, and any read fails loudly instead of blocking."""

    def isatty(self):
        return False

    def _refuse(self, *a, **k):
        raise StdinReadError("test read from stdin; patch input()/sys.stdin or pass auto_confirm=True")

    read = readline = readlines = _refuse


def _refusing_input(prompt=""):
    raise StdinReadError(f"test called input({prompt!r}); patch builtins.input in the test")


_guard = {"installed": False}


def install_stdin_guard():
    """Make a test run unable to block on stdin, even in a real terminal (idempotent, process-wide).

    sys.stdin becomes a non-tty that errors on read, and builtins.input raises. Tests that exercise a prompt
    patch both explicitly (mock.patch("builtins.input", ...) and mock.patch("sys.stdin")); those patches win.
    Importing this module installs the guard, so `import test_support` in a test module is enough.
    """
    if _guard["installed"]:
        return
    _guard["installed"] = True
    sys.stdin = _NoStdin()
    builtins.input = _refusing_input


install_stdin_guard()


def isolate_default_db():
    state = {}

    def set_up():
        state["dir"] = tempfile.mkdtemp(prefix="scout_test_db_")
        path = os.path.join(state["dir"], "scout.db")
        state["patches"] = [mock.patch(f"{mod}.DEFAULT_DB_PATH", path) for mod in ("config", "scout", "pipeline")]
        for p in state["patches"]:
            p.start()

    def tear_down():
        for p in reversed(state.get("patches", [])):
            p.stop()
        shutil.rmtree(state.get("dir", ""), ignore_errors=True)

    return set_up, tear_down
