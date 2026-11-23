"""Shared test helper: keep tests away from the real scout.db.

scout.py and pipeline.run_pipeline() open DEFAULT_DB_PATH ("scout.db", relative to the working folder) when no
database is given. Run from the project folder that is the 2.8 GB live database: tests that forgot a db argument
read (and could write) it, and took over an hour. Modules that call scout.main() / run_pipeline() use

    from test_support import isolate_default_db
    setUpModule, tearDownModule = isolate_default_db()

so those calls get a throw-away database in a temp folder instead.
"""
import os
import shutil
import tempfile
from unittest import mock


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
