"""Turn-taking between the bot and terminal scouts, the loop that keeps scouting, and the master teams sheet.
Everything runs in temporary folders: no scout is started and nothing is fetched."""
import test_support  # noqa: F401  (stdin guard)
import asyncio
import json
import os
import tempfile
import unittest

import openpyxl

import bot
import scout_loop
import scout_turns
import teams_master


class FakeProc:
    def __init__(self, polls=1, code=0):
        self.polls, self.returncode, self.signals = polls, code, []

    def poll(self):
        self.polls -= 1
        return None if self.polls >= 0 else self.returncode

    def send_signal(self, sig):
        self.signals.append(sig)
        self.polls = 0

    def terminate(self):
        self.polls = 0


class TestTurns(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.bot = scout_turns.Turns(self.tmp.name, pid=1)
        self.term = scout_turns.Turns(self.tmp.name, pid=2)
        self.alive = {1: True, 2: True}
        for t in (self.bot, self.term):
            t.alive = lambda pid: self.alive.get(pid, False)

    def test_terminal_waits_until_a_restarted_bot_has_written_its_file(self):
        self.assertFalse(self.term.try_start("x"))

    def test_terminal_starts_only_when_the_bot_has_nothing_running_or_waiting(self):
        self.bot.bot_set(False, 0)
        self.assertTrue(self.term.try_start("x"))
        self.term.finish()
        for running, waiting in ((True, 0), (False, 2)):
            self.bot.bot_set(running, waiting)
            self.assertFalse(self.term.try_start("x"))

    def test_the_bot_sees_the_terminal_scout_and_not_after_it_ends(self):
        self.bot.bot_set(False, 0)
        self.term.try_start("x")
        self.assertEqual(self.bot.terminal_running()["player"], "x")
        self.term.finish()
        self.assertIsNone(self.bot.terminal_running())

    def test_a_file_of_an_ended_process_counts_as_absent(self):
        self.bot.bot_set(True, 3)
        self.alive[1] = False
        self.assertFalse(self.term.bot_present())

    def test_the_bot_waits_for_a_terminal_scout_then_runs(self):
        self.bot.bot_set(False, 0)
        self.term.try_start("x")
        service = bot.ScoutService.__new__(bot.ScoutService)
        service.turns = self.bot
        told, sleeps = [], []

        class Responder:
            async def status(self, text):
                told.append(text)

        async def sleep(_):
            sleeps.append(1)
            if len(sleeps) == 2:
                self.term.finish()

        service.sleep = sleep
        asyncio.run(service._wait_for_terminal(Responder()))
        self.assertEqual((len(told), len(sleeps)), (1, 2))
        self.assertIn("terminal", told[0])


class TestLoop(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = self.tmp.name
        os.makedirs(os.path.join(self.base, "output"))

    def result(self, name, target, opponents, fmt="gen9ou"):
        with open(os.path.join(self.base, name), "w", encoding="utf-8") as fh:
            json.dump({"target_player": target, "format": fmt, "confirmed": [
                {"opponent": o, "formatid": fmt} for o in opponents]}, fh)

    def test_opponents_met_most_are_first_and_scouted_players_are_left_out(self):
        self.result("a.json", "Alpha", ["Beta", "Gamma", "Beta", "Delta"])
        self.result("b.json", "Beta", ["Alpha", "Gamma"])
        open(os.path.join(self.base, "scout_delta.done"), "w").close()
        self.assertEqual([(p, f, n) for p, f, n in scout_loop.candidates(self.base, set())], [("Gamma", "gen9ou", 2)])

    def test_the_players_file_goes_first_and_done_players_are_not_repeated(self):
        self.result("a.json", "Alpha", ["Gamma"])
        path = os.path.join(self.base, "p.txt")
        with open(path, "w") as fh:
            fh.write("# comment\nZed\nGamma\n")
        loop = scout_loop.Loop(self.base, 10**12, players_file=path, dry=True)
        self.assertEqual(loop.queue(), [("Zed", "gen9ou"), ("Gamma", "gen9ou")])
        loop.done["zed"] = "exit 0"
        self.assertEqual(loop.queue(), [("Gamma", "gen9ou")])

    def test_it_waits_for_the_bot_and_stops_at_the_deadline(self):
        turns = scout_turns.Turns(os.path.join(self.base, "t"), pid=os.getpid())
        turns.bot_set(True, 0)
        now = [0.0]
        said = []
        loop = scout_loop.Loop(self.base, 30.0, turns=turns, say=said.append, clock=lambda: now[0],
                               sleep=lambda s: now.__setitem__(0, now[0] + s))
        self.assertFalse(loop.wait_for_turn("x"))
        self.assertEqual(len(said), 1)                      # said once, not every poll
        turns.bot_set(False, 0)
        now[0] = 0.0
        self.assertTrue(loop.wait_for_turn("x"))
        self.assertEqual(turns.terminal_running()["player"], "x")

    def test_a_scout_running_at_the_deadline_is_stopped_like_ctrl_c(self):
        turns = scout_turns.Turns(os.path.join(self.base, "t"), pid=os.getpid())
        turns.bot_set(False, 0)
        now = [100.0]
        proc = FakeProc(polls=50)
        loop = scout_loop.Loop(self.base, 50.0, turns=turns, say=lambda _: None, clock=lambda: now[0],
                               sleep=lambda s: now.__setitem__(0, now[0] + s), launch=lambda *a: proc)
        self.assertTrue(loop.wait_for_turn("x") or True)
        self.assertTrue(loop.run_one("x", "gen9ou").startswith("stopped"))
        self.assertEqual(len(proc.signals), 1)
        self.assertIsNone(turns.terminal_running())         # the turn is handed back


def _report(path, games):
    """A minimal report: Teams Details blocks of (six species, opponent), as the real sheet lays them out."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Teams Details"
    for species, opp in games:
        ws.append(["Ladder", "d", "P", "vs", opp, 20, "WIN"])
        ws.append([None] * 7)
        ws.append(["Pokemon"] + list(species))
        ws.append(["Ability"] + [None] * len(species))
    wb.save(path)


class TestChain(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = os.path.join(self.tmp.name, "output")
        os.makedirs(self.out)
        self.team_a = ["Aa", "Bb", "Cc", "Dd", "Ee", "Ff"]
        self.team_x = ["Gg", "Hh", "Ii", "Jj", "Kk", "Ll"]

    def test_the_opponents_of_a_known_team_are_listed_and_the_scouted_are_not(self):
        _report(os.path.join(self.out, "A_gen9ou_20261201_100000.xlsx"),
                [(self.team_a, "B"), (self.team_a, "C"), (self.team_a, "C"), (self.team_a[:4], "Short"),
                 (self.team_x, "E")])
        got = scout_loop.chain_candidates(self.tmp.name, set(), {})
        self.assertEqual([(o, g) for o, f, by, g in got if by == "A"], [("C", 2), ("B", 1), ("E", 1)])
        self.assertNotIn("Short", [o for o, *_ in got])
        self.assertNotIn("B", [o for o, *_ in scout_loop.chain_candidates(self.tmp.name, {"B"}, {})])

    def test_a_player_scouted_for_meeting_a_counts_only_the_team_used_against_a(self):
        _report(os.path.join(self.out, "B_gen9ou_20261201_110000.xlsx"),
                [(self.team_a, "A"), (self.team_x, "Z1"), (self.team_x, "Z2")])
        _report(os.path.join(self.out, "A_gen9ou_20261201_100000.xlsx"), [(self.team_a, "B")])
        got = scout_loop.chain_candidates(self.tmp.name, set(), {"B": "A"})
        self.assertEqual([o for o, f, by, g in got], [])      # B's team vs A had only A as opponent: A is scouted
        _report(os.path.join(self.out, "B_gen9ou_20261201_110000.xlsx"),
                [(self.team_a, "A"), (self.team_a, "Y"), (self.team_x, "Z1")])
        got = scout_loop.chain_candidates(self.tmp.name, set(), {"B": "A"})
        self.assertEqual([o for o, *_ in got], ["Y"])          # Z1 used another team: not followed

    def test_the_report_of_a_scout_is_found_by_player_and_format(self):
        path = os.path.join(self.out, "Some Name_gen9ou_20261201_100000.xlsx")
        _report(path, [])
        self.assertEqual(scout_loop.newest_report(self.tmp.name, "Some Name", "gen9ou", 0), path)
        self.assertIsNone(scout_loop.newest_report(self.tmp.name, "Some", "gen9ou", 0))


class TestMasterSheet(unittest.TestCase):
    def report(self, folder, games):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Team Finder"
        ws.append(["players", "alts", "games", "W-L"] + [f"mon {i}" for i in range(1, 7)] + ["paste (importable)", "revealed only"])
        ws.append(["P", "p", games, "1-0"] + ["Gengar", "Corviknight", "Garchomp", "Clefable", "Toxapex", "Kingambit"] + ["Gengar @ X", "r"])
        ws.append(["P", "p", 1, "0-1"] + ["A", "B", "C", "D", "E", "F"] + ["(only 4 species seen)", "r"])
        path = os.path.join(folder, "r.xlsx")
        wb.save(path)
        return path

    def test_teams_are_added_once_and_updated_on_a_second_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            lib = os.path.join(tmp, "lib")
            self.assertEqual(teams_master.add_report(self.report(tmp, 3), "Pl", "gen9ou", lib, "2026-12-09"), (2, 0))
            self.assertEqual(teams_master.add_report(self.report(tmp, 5), "Pl", "gen9ou", lib, "2026-12-10"), (0, 2))
            rows = list(openpyxl.load_workbook(os.path.join(lib, teams_master.MASTER_NAME)).active.iter_rows(values_only=True))
            self.assertEqual(len(rows), 3)                      # the header and two teams, not four
            by_games = {r[5]: r for r in rows[1:]}
            self.assertEqual(by_games[5][0], "2026-12-09")      # first-seen date kept
            self.assertEqual(by_games[5][13], "Gengar @ X")
            self.assertIn(by_games[1][13] or "", ("",))         # a "(not enough revealed)" note is not a paste


    def test_a_rescout_that_saw_fewer_games_does_not_replace_the_richer_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            lib = os.path.join(tmp, "lib")
            teams_master.add_report(self.report(tmp, 5), "Pl", "gen9ou", lib, "2026-12-09")
            self.assertEqual(teams_master.add_report(self.report(tmp, 2), "Pl", "gen9ou", lib, "2026-12-10"), (0, 1))
            rows = list(openpyxl.load_workbook(os.path.join(lib, teams_master.MASTER_NAME)).active.iter_rows(values_only=True))
            self.assertIn(5, [r[5] for r in rows[1:]])
            self.assertNotIn(2, [r[5] for r in rows[1:]])

    def test_a_second_sheet_lists_the_teams_whose_evs_and_natures_are_pinned(self):
        pinned = "\n".join(f"//   {i} Atk: constrained (feasible 252-252)" for i in range(36))
        loose = "\n".join(f"//   {i} Atk: constrained (feasible 0-124)" for i in range(36)) + \
            "\n" + "\n".join("//   X nature: typical (not proven), n=3" for _ in range(6))
        self.assertEqual(teams_master.ev_certainty(pinned), 100.0)
        self.assertEqual(teams_master.ev_certainty(loose), 0.0)
        self.assertEqual(teams_master.ev_certainty(""), 0.0)         # no evidence, no credit
        with tempfile.TemporaryDirectory() as tmp:
            lib = os.path.join(tmp, "lib")
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "Team Finder"
            ws.append(["players", "alts", "games", "W-L"] + [f"mon {i}" for i in range(1, 7)] + ["paste (importable)", "filled in / EV evidence"])
            ws.append(["P", "p", 4, "2-2"] + list("ABCDEF") + ["x", pinned])
            ws.append(["P", "p", 3, "1-2"] + list("GHIJKL") + ["x", loose])
            path = os.path.join(tmp, "r.xlsx")
            wb.save(path)
            teams_master.add_report(path, "Pl", "gen9ou", lib, "2026-12-10")
            book = openpyxl.load_workbook(os.path.join(lib, teams_master.MASTER_NAME))
            self.assertEqual(book.sheetnames, ["Teams", "95% sure"])
            rows = list(book["95% sure"].iter_rows(values_only=True))
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[1][10], 100.0)


if __name__ == "__main__":
    unittest.main()
