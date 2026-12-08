"""scouter-start: one bot only, and it still starts where polkit refuses the sleep lock."""
import test_support  # noqa: F401  (stdin guard)
import os
import re
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "scouter-start")


class ScouterStart(unittest.TestCase):
    def dry_run(self, inhibit_body, running=()):
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copy(SCRIPT, os.path.join(tmp, "scouter-start"))
            stubs = {"systemd-inhibit": inhibit_body, "pgrep": "".join(f"echo '{line}'\n" for line in running) + f"exit {0 if running else 1}",
                     "warp-cli": "echo 'Status update: Connected'"}
            for name, body in stubs.items():
                path = os.path.join(tmp, name)
                with open(path, "w") as f:
                    f.write("#!/bin/sh\n" + body + "\n")
                os.chmod(path, 0o755)
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"])
            done = subprocess.run(["bash", os.path.join(tmp, "scouter-start"), "--dry-run"], env=env,
                                  capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30)
            return done.returncode, done.stdout + done.stderr

    def test_both_locks_when_allowed(self):
        code, out = self.dry_run("exit 0")
        self.assertEqual(code, 0, out)
        self.assertIn("--what=idle:sleep", out)

    def test_idle_lock_only_when_the_sleep_lock_is_refused(self):
        code, out = self.dry_run('case "$1" in *sleep*) exit 1;; esac')
        self.assertEqual(code, 0, out)
        self.assertIn("would run: systemd-inhibit --what=idle --who", out)

    def test_starts_without_a_lock_when_none_is_available(self):
        code, out = self.dry_run("exit 1")
        self.assertEqual(code, 0, out)
        self.assertRegex(out, r"would run: \S*python\S* bot\.py")

    def test_second_copy_is_refused_with_exit_3(self):
        code, out = self.dry_run("exit 0", running=["4242 .venv/bin/python bot.py"])
        self.assertEqual(code, 3, out)
        self.assertNotIn("would run", out)

    def test_the_practice_opponent_is_not_the_discord_bot(self):
        practice = ["4243 /x/practice/engines/gen9/.venv/bin/python /x/Scouter/practice/bot.py", "4244 python practice/bot.py"]
        code, out = self.dry_run("exit 0", running=practice)
        self.assertEqual(code, 0, out)
        code, out = self.dry_run("exit 0", running=practice + ["4242 python bot.py"])
        self.assertEqual(code, 3, out)
        self.assertIn("pid 4242 ", out)

    def test_only_a_python_process_running_bot_py_counts(self):
        with open(SCRIPT) as f:
            pattern = re.search(r"^running='(.*)'$", f.read(), re.M).group(1)
        for line in (".venv/bin/python bot.py", "/usr/bin/python3.14 -u /home/x/Scouter/bot.py", "python bot.py"):
            self.assertRegex(line, pattern)
        for line in ("nvim bot.py", "python -m unittest test_bot.py", "python test_bot.py",
                     "systemd-inhibit --what=idle --who=Scouter .venv/bin/python bot.py", "bash -c pgrep bot.py"):
            self.assertNotRegex(line, pattern)


if __name__ == "__main__":
    unittest.main()
