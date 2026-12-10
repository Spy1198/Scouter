"""Turn-taking between the Discord bot and scouts started from a terminal (scout_loop.py), so Smogon only ever sees one
scout at a time and a Discord request is never made to wait behind a whole queue of terminal scouts.

Two small files in scout_turns/, each naming the process that wrote it (a file whose process is gone counts as absent):
  bot.json       {"pid", "running", "waiting"}  written by the bot service: a Discord job is running or waiting.
  terminal.json  {"pid", "player"}              written by a terminal scout while it runs.
The bot waits while a terminal scout runs (that scout is finished first), and the terminal never starts a scout while the
bot has a job running or waiting (Discord goes first). Nothing here talks to Smogon.
"""
from __future__ import annotations

import json
import os
import time
from typing import Any, Callable, Dict, Optional

BOT, TERMINAL = "bot.json", "terminal.json"


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class Turns:
    def __init__(self, folder: str, pid: Optional[int] = None, alive: Callable[[int], bool] = _alive) -> None:
        self.folder, self.pid, self.alive = folder, pid or os.getpid(), alive
        os.makedirs(folder, exist_ok=True)

    def _path(self, name: str) -> str:
        return os.path.join(self.folder, name)

    def read(self, name: str) -> Optional[Dict[str, Any]]:
        """The file's content, or None when it is missing, unreadable or written by a process that has ended."""
        try:
            with open(self._path(name), encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) and self.alive(int(data.get("pid", 0))) else None
        except (OSError, ValueError, TypeError):
            return None

    def _write(self, name: str, data: Dict[str, Any]) -> None:
        tmp = self._path(name) + f".tmp{self.pid}"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(dict(data, pid=self.pid, at=time.time()), fh)
        os.replace(tmp, self._path(name))

    def remove(self, name: str) -> None:
        try:
            os.remove(self._path(name))
        except OSError:
            pass

    # ------------------------------------------------------------------ the bot's side
    def bot_set(self, running: bool, waiting: int) -> None:
        self._write(BOT, {"running": bool(running), "waiting": int(waiting)})

    def terminal_running(self) -> Optional[Dict[str, Any]]:
        return self.read(TERMINAL)

    # ------------------------------------------------------------------ the terminal's side
    def bot_busy(self) -> bool:
        state = self.read(BOT)
        return bool(state and (state.get("running") or state.get("waiting")))

    def bot_present(self) -> bool:
        return self.read(BOT) is not None

    def try_start(self, player: str) -> bool:
        """True and terminal.json written when the bot is present and has nothing running or waiting. The bot is checked
        again after writing, so a Discord request that arrived at the same moment goes first."""
        if not self.bot_present() or self.bot_busy():
            return False
        self._write(TERMINAL, {"player": player})
        if self.bot_busy():
            self.remove(TERMINAL)
            return False
        return True

    def finish(self) -> None:
        self.remove(TERMINAL)
