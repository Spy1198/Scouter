#!/usr/bin/env python3
"""Keeps scouting more players until a deadline, one scout at a time, Discord requests first.

    ./scout-loop --until "2026-12-10 14:30" [--format gen9ou] [--players more_players.txt] [--dry-run]

Who is scouted next: the opponents of a scouted player's known teams (six Pokemon seen) that nobody scouted yet; for a
player scouted because they met A, only the team they used against A counts, so the chain A -> B/C/E -> their
opponents follows the games. The queue is rebuilt after every scout. When the chain has nobody left: the names in
--players (one per line), then the opponents the earlier scouts met most often. Players with a scout_<name>.done
marker, a result file of their own, or already done by this loop are skipped.
Each player runs through ./scout-cli (same caps, rate limits and block handling as ever) with --use-team-library, and
the report's teams are added to teams_library/teams_master.xlsx. It never starts a scout while the Discord bot has one
running or waiting (scout_turns.py), and the bot lets the scout running here finish first. Needs the bot to have been
restarted with that turn-taking; until then nothing starts. At the deadline a running scout is stopped like Ctrl+C
(run it again later to resume). Three Smogon blocks in a row end the loop.
"""
from __future__ import annotations

import argparse
import collections
import datetime
import glob
import json
import os
import re
import signal
import subprocess
import sys
import time
from typing import Callable, Dict, List, Optional, Tuple

import openpyxl

import scout_turns
import teams_master

SCOUT_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_NAME = "scout_loop_state.json"
MAX_BLOCKS_IN_ROW = 3
POLL = 10.0


def _valid_name(name: str) -> bool:
    """scout-cli refuses other names ("Player name may only contain letters, digits, spaces, '.', '_' and '-'")."""
    return bool(re.fullmatch(r"[A-Za-z0-9 ._-]{1,30}", name.strip()))


def _plain(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


def _done_marker_names(base: str) -> set:
    return {_plain(os.path.basename(p)[len("scout_"):-len(".done")].replace("+", "")) for p in glob.glob(os.path.join(base, "scout_*.done"))}


def candidates(base: str, skip: set, wanted_format: str = "") -> List[Tuple[str, str, int]]:
    """[(player, format, games against the already scouted players)], most met first."""
    scouted = set(skip) | _done_marker_names(base)
    met: Dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    names: Dict[str, str] = {}
    for path in sorted(glob.glob(os.path.join(base, "*.json"))):
        try:
            with open(path, encoding="utf-8") as fh:
                res = json.load(fh)
        except (OSError, ValueError):
            continue
        res = res.get("results", res) if isinstance(res, dict) else None
        if not isinstance(res, dict) or not isinstance(res.get("confirmed"), list):
            continue
        scouted.add(_plain(res.get("target_player") or ""))
        scouted |= {_plain(a) for a in res.get("scouted_alts") or [] if isinstance(a, str)}
        for m in res["confirmed"]:
            who, fmt = m.get("opponent"), m.get("formatid") or res.get("format") or ""
            if isinstance(who, str) and who.strip() and _plain(fmt):
                met[_plain(who)][_plain(fmt)] += 1
                names.setdefault(_plain(who), who.strip())
    out = []
    for pid, formats in met.items():
        fmt, _ = formats.most_common(1)[0]
        if pid and pid not in scouted and _valid_name(names[pid]) and (not wanted_format or fmt == _plain(wanted_format)):
            out.append((names[pid], fmt, sum(formats.values())))
    return sorted(out, key=lambda t: (-t[2], t[0].lower()))


def read_players_file(path: str) -> List[str]:
    if not path or not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return [ln.strip() for ln in fh if ln.strip() and not ln.startswith("#")]


def _report_player_fmt(path: str) -> Optional[Tuple[str, str, str]]:
    """(player, format, stamp) from a report file name <player>_<format>_<YYYYMMDD>_<HHMMSS>.xlsx."""
    m = re.match(r"^(.*)_([A-Za-z0-9]+)_(\d{8}_\d{6})\.xlsx$", os.path.basename(path))
    return (m.group(1), m.group(2), m.group(3)) if m else None


def newest_report(base: str, player: str, fmt: str, since: float) -> Optional[str]:
    """The report this scout wrote: the private one (library) when there is one, else the normal one."""
    for folder in (os.path.join(base, "output", "private_library"), os.path.join(base, "output")):
        found = []
        for p in glob.glob(os.path.join(folder, "*.xlsx")):
            parts = _report_player_fmt(p)
            if parts and _plain(parts[0]) == _plain(player) and _plain(parts[1]) == _plain(fmt) \
                    and os.path.getmtime(p) >= since:
                found.append(p)
        if found:
            return max(found, key=os.path.getmtime)
    return None


def _game_rows(report: str) -> List[Tuple[Tuple[str, ...], str]]:
    """[(scouted player's species that game, opponent name)] from a report's "Teams Details" sheet: a header row
    (kind, date, player, "vs", opponent, turns, result) is followed by a "Pokemon" row listing the team."""
    wb = openpyxl.load_workbook(report, read_only=True, data_only=True)
    try:
        if "Teams Details" not in wb.sheetnames:
            return []
        out, opponent = [], None
        for r in wb["Teams Details"].iter_rows(values_only=True):
            if not r:
                continue
            if len(r) > 4 and r[3] == "vs" and r[4]:
                opponent = str(r[4]).strip()
            elif opponent and r[0] == "Pokemon":
                out.append((tuple(sorted(_plain(v) for v in r[1:7] if v)), opponent))
                opponent = None
        return out
    finally:
        wb.close()


def _scouted_names(base: str, skip: set) -> set:
    scouted = {_plain(x) for x in skip} | _done_marker_names(base)
    for path in glob.glob(os.path.join(base, "*.json")):
        try:
            with open(path, encoding="utf-8") as fh:
                res = json.load(fh)
        except (OSError, ValueError):
            continue
        res = res.get("results", res) if isinstance(res, dict) else None
        if isinstance(res, dict):
            scouted.add(_plain(res.get("target_player") or ""))
            scouted |= {_plain(a) for a in res.get("scouted_alts") or [] if isinstance(a, str)}
    for folder in (os.path.join(base, "output", "private_library"), os.path.join(base, "output")):
        for p in glob.glob(os.path.join(folder, "*.xlsx")):
            parts = _report_player_fmt(p)
            if parts:
                scouted.add(_plain(parts[0]))
    return scouted


def chain_candidates(base: str, skip: set, parents: Dict[str, str],
                     wanted_format: str = "") -> List[Tuple[str, str, str, int]]:
    """[(opponent, format, whose report, games)]: the opponents of a scouted player's known teams, newest report first.

    A known team is one with all six Pokemon seen in a game. For a player the loop scouted because they met `parent`,
    only the teams they used against that parent count (the team A met B with is the team whose opponents come next);
    a player without a parent counts every known team. Only players not scouted yet are listed."""
    scouted = _scouted_names(base, skip)
    reports: Dict[Tuple[str, str], str] = {}
    for folder in (os.path.join(base, "output"), os.path.join(base, "output", "private_library")):
        for p in glob.glob(os.path.join(folder, "*.xlsx")):
            parts = _report_player_fmt(p)
            if not parts:
                continue
            key = (parts[0], parts[1].lower())
            if key not in reports or os.path.getmtime(p) > os.path.getmtime(reports[key]):
                reports[key] = p
    out: List[Tuple[float, str, str, str, int]] = []
    for (player, fmt), path in reports.items():
        if wanted_format and _plain(fmt) != _plain(wanted_format):
            continue
        try:
            games = _game_rows(path)
        except Exception:
            continue
        parent = _plain(parents.get(player) or parents.get(_plain(player)) or "")
        known = {sp for sp, opp in games if len(sp) == 6 and (not parent or _plain(opp) == parent)}
        met = collections.Counter(opp for sp, opp in games if sp in known)
        for opp, n in met.items():
            if _plain(opp) and _valid_name(opp) and _plain(opp) not in scouted:
                out.append((os.path.getmtime(path), opp, fmt.lower(), player, n))
    out.sort(key=lambda t: (-t[0], -t[4], t[1].lower()))
    seen, final = set(), []
    for _, opp, fmt, player, n in out:
        if _plain(opp) not in seen:
            seen.add(_plain(opp))
            final.append((opp, fmt, player, n))
    return final


class Loop:
    def __init__(self, base: str, until: float, fmt: str = "", players_file: str = "", dry: bool = False,
                 turns: Optional[scout_turns.Turns] = None, say: Callable[[str], None] = print,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.time,
                 launch: Optional[Callable[[str, str, str], "subprocess.Popen"]] = None) -> None:
        self.base, self.until, self.fmt, self.players_file, self.dry = base, until, fmt, players_file, dry
        self.turns = turns or scout_turns.Turns(os.path.join(base, "scout_turns"))
        self.say, self.sleep, self.clock = say, sleep, clock
        self.launch = launch or self._launch
        self.state_path = os.path.join(base, "output", STATE_NAME)
        self.done: Dict[str, str] = {}
        self.parents_path = os.path.join(base, "output", "scout_loop_parents.json")
        self.parents: Dict[str, str] = {}      # scouted player -> the player whose game made us scout them
        try:
            with open(self.parents_path, encoding="utf-8") as fh:
                self.parents = json.load(fh)
        except (OSError, ValueError):
            pass
        self.reasons: Dict[str, str] = {}
        if os.path.exists(self.state_path):
            try:
                with open(self.state_path, encoding="utf-8") as fh:
                    self.done = json.load(fh)
            except (OSError, ValueError):
                pass

    def _launch(self, player: str, fmt: str, log_path: str) -> "subprocess.Popen":
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        log = open(log_path, "w", encoding="utf-8")
        return subprocess.Popen([os.path.join(self.base, "scout-cli"), player, fmt, "--use-team-library"], stdout=log,
                                stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, cwd=self.base)

    def queue(self) -> List[Tuple[str, str]]:
        """Opponents of known teams first (the chain), then --players, then the opponents met most often."""
        chain = chain_candidates(self.base, set(self.done), self.parents, self.fmt)
        self.reasons = {_plain(p): by for p, _, by, _ in chain}
        first = [(p, self.fmt or "gen9ou") for p in read_players_file(self.players_file)]
        more = [(p, f) for p, f, _ in candidates(self.base, set(self.done), self.fmt)]
        seen, out = set(), []
        finished = {_plain(d) for d in self.done}
        for player, fmt in [(p, f) for p, f, _, _ in chain] + first + more:
            if _plain(player) not in seen and _plain(player) not in finished:
                seen.add(_plain(player))
                out.append((player, fmt))
        return out

    def _save(self) -> None:
        os.makedirs(os.path.dirname(self.state_path), exist_ok=True)
        with open(self.parents_path, "w", encoding="utf-8") as fh:
            json.dump(self.parents, fh, indent=1)
        with open(self.state_path, "w", encoding="utf-8") as fh:
            json.dump(self.done, fh, indent=1)

    def wait_for_turn(self, player: str) -> bool:
        """True once this scout may start; False at the deadline. Discord goes first."""
        said = None
        while self.clock() < self.until:
            if self.turns.try_start(player):
                return True
            why = ("the bot has not been restarted with turn-taking yet" if not self.turns.bot_present()
                   else "a Discord scout is running or waiting")
            if why != said:
                said = why
                self.say(f"waiting to start {player}: {why}")
            self.sleep(POLL)
        return False

    def run_one(self, player: str, fmt: str) -> str:
        started = self.clock()
        log_path = os.path.join(self.base, "output", "scout_loop", f"{_plain(player)}_{_plain(fmt)}.log")
        proc = self.launch(player, fmt, log_path)
        stopped = False
        try:
            while proc.poll() is None:
                if self.clock() >= self.until and not stopped:
                    stopped = True
                    self.say(f"deadline: stopping {player} (run it again to resume)")
                    proc.send_signal(signal.SIGINT)
                self.sleep(POLL)
        finally:
            if proc.poll() is None:
                proc.terminate()
            self.turns.finish()
        try:
            with open(log_path, encoding="utf-8", errors="replace") as fh:
                blocked = "Smogon blocked the crawler" in fh.read()
        except OSError:
            blocked = False
        status = "blocked" if blocked else "stopped at the deadline" if stopped else f"exit {proc.returncode}"
        report = newest_report(self.base, player, fmt, started - 5)
        if report:
            new, updated = teams_master.add_report(report, player, fmt, os.path.join(self.base, "teams_library"))
            status += f"; teams sheet: {new} new, {updated} updated"
        return status

    def run(self) -> int:
        blocks = 0
        order = self.queue()
        self.say(f"{len(order)} players queued; until {datetime.datetime.fromtimestamp(self.until):%Y-%m-%d %H:%M}")
        if self.dry:
            for player, fmt in order[:40]:
                self.say(f"  {player} [{fmt}]")
            return 0
        while self.clock() < self.until:
            order = self.queue()                  # rebuilt every time: the scout that just ended adds its opponents
            if not order:
                break
            player, fmt = order[0]
            if not self.wait_for_turn(player):
                break
            by = self.reasons.get(_plain(player))
            if by:
                self.parents[player] = by
            self.say(f"scouting {player} [{fmt}]" + (f" (met {by} with a known team)" if by else ""))
            status = self.run_one(player, fmt)
            self.say(f"{player}: {status}")
            if status.startswith("stopped"):
                break
            self.done[player] = status
            self._save()
            blocks = blocks + 1 if status.startswith("blocked") else 0
            if blocks >= MAX_BLOCKS_IN_ROW:
                self.say("Smogon blocked the crawler 3 times in a row: stopping the loop")
                return 1
        self.say("finished")
        return 0


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="scout-loop")
    p.add_argument("--until", required=True, help='local time, "YYYY-MM-DD HH:MM"')
    p.add_argument("--format", default="", help="only players whose most met format is this one")
    p.add_argument("--players", default="", help="a file of names to scout first, one per line")
    p.add_argument("--dry-run", action="store_true", help="list who would be scouted; start nothing")
    args = p.parse_args(argv)
    until = datetime.datetime.strptime(args.until, "%Y-%m-%d %H:%M").timestamp()
    loop = Loop(SCOUT_DIR, until, args.format, args.players, args.dry_run)
    signal.signal(signal.SIGTERM, lambda *_: (loop.turns.finish(), os._exit(143)))
    try:
        return loop.run()
    finally:
        loop.turns.finish()


if __name__ == "__main__":
    sys.exit(main())
