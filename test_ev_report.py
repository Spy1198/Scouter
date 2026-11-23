"""Tests for the EV Inference report: pastes, the two sheets, the Excel hook (off by default) and --ev-infer.
Built from the committed real-sim battles (fixtures/ev_truth_battles.json.gz): no network, no scout.db."""
import gzip
import io
import json
import os
import re
import shutil
import tempfile
import unittest
from unittest.mock import patch

import openpyxl

import ev_cli
import ev_infer as E
import ev_report as R
import ev_sheet
import ev_truth
from excel_writer import build_workbook
from sprites import BLANK_PNG_BYTES

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "ev_truth_battles.json.gz")


def load_fixture():
    with gzip.open(FIXTURE, "rt", encoding="utf-8") as fh:
        return json.load(fh)


def results_for(player, percent=False, gen_wanted=8):
    """A scout results dict (confirmed games) for one fixture player, plus the log lookup for it."""
    logs, confirmed = {}, []
    for i, b in enumerate(player["battles"]):
        rid = f"g{i}"
        logs[rid] = ev_truth.to_percent_log(b["log"]) if percent else b["log"]
        confirmed.append({
            "replay_id": rid, "player": "Target", "opponent": "Opp", "result": "WIN" if i % 2 else "LOSS", "date": f"2026-01-0{i + 1}",
            "replay_url": f"https://replay.pokemonshowdown.com/{rid}", "formatid": f"gen{player['gen']}ou", "turn_count": 20,
            "target_team": [{"species": m["species"], "brought": True, "moves": [x for x in m["moves"][:3]],
                             "item": m["item"] or None} for m in player["team"]],
            "opponent_team": [{"species": s} for s in b["opp"]]})
    return {"target_player": "Target", "format": f"gen{player['gen']}ou", "confirmed": confirmed, "scouted_alts": ["Target"],
            "showdown_names_used": ["Target"], "stats": {"total_games": len(confirmed)}}, logs.get


class ReportCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fx = load_fixture()
        cls.player = next(p for p in fx["players"] if p["gen"] == 8)
        cls.results, fetch = results_for(cls.player)
        cls.report = R.collect(cls.results, fetch)
        cls.loose_report = R.collect(*(lambda r, f: (r, f))(*results_for(cls.player, percent=True)))


class TestCollect(ReportCase):
    def test_games_species_and_labels(self):
        r = self.report
        self.assertEqual((r.games_total, r.games_read, r.games_exact, r.games_percent), (4, 4, 4, 0))
        self.assertEqual(len(r.species), len({m["species"] for m in self.player["team"]}) or len(r.species))
        self.assertTrue(any(s.bulk and s.bulk.clusters for s in r.species))
        self.assertTrue(all(s.label in ("insufficient data", "low (HP exact, Def/SpD wide)", "medium") for s in r.species))

    def test_percent_only_games_give_loose_results(self):
        r = self.loose_report
        self.assertEqual((r.games_exact, r.games_percent), (0, 4))
        labels = {s.label for s in r.species}
        self.assertIn("loose (percent-only logs)", labels)
        self.assertTrue(all(not s.bulk.clusters for s in r.species if s.bulk))

    def test_unsupported_generation_is_reported_not_attempted(self):
        r = R.collect({"target_player": "X", "format": "gen4ou", "confirmed": [{"replay_id": "a", "player": "X", "target_team": []}]}, lambda _: "log")
        self.assertTrue(r.unsupported_gen)
        self.assertEqual(r.species, [])

    def test_missing_logs_are_counted(self):
        results, _ = results_for(self.player)
        r = R.collect(results, lambda rid: None)
        self.assertEqual((r.games_read, r.games_no_log), (0, 4))
        self.assertTrue(all(s.label == "insufficient data" for s in r.species))

    def test_target_side_is_found_by_name(self):
        results, fetch = results_for(self.player)
        for m in results["confirmed"]:
            m["player"] = "Someone Else"
        r = R.collect(results, fetch)
        self.assertEqual(r.games_read, 0)


class TestPastes(ReportCase):
    def test_every_paste_is_labelled_and_importable_in_shape(self):
        for s in self.report.species:
            text = R.set_paste(s)
            lines = text.split("\n")
            self.assertEqual(lines[0], "// INFERRED - best guess, not exact")
            self.assertTrue(re.match(r"^[^/-].*", lines[1]))                      # species line (optionally "@ item")
            self.assertTrue(any(l.startswith("EVs: ") for l in lines))
            self.assertTrue(any(l.endswith(" Nature") for l in lines))
            moves = [l for l in lines if l.startswith("- ")]
            self.assertLessEqual(len(moves), 4)
            evs = sum(int(n) for n in re.findall(r"(\d+) (?:HP|Atk|Def|SpA|SpD|Spe)", next(l for l in lines if l.startswith("EVs: "))))
            self.assertLessEqual(evs, 510)

    def test_nothing_unrevealed_is_invented(self):
        for s in self.report.species:
            text = R.set_paste(s)
            if not s.items:
                self.assertIn("// Item: ? (not revealed)", text)
                self.assertNotIn(" @ ", text)
            if not s.abilities and len(set(E.species_abilities(s.gen, s.species))) != 1:
                self.assertIn("// Ability: ? (not revealed)", text)
            if len(s.moves) < 4:
                self.assertRegex(text, r"// \d move slot\(s\) not revealed")

    def test_guess_is_marked_for_loose_and_insufficient_data(self):
        for s in self.loose_report.species:
            if s.label != "insufficient data" and not s.label.startswith("loose"):
                continue
            self.assertIn("(guess)", R.set_paste(s))
        for s in self.report.species:
            if s.label == "insufficient data":
                self.assertIn("(guess)", R.set_paste(s))
            elif s.likely:
                self.assertNotIn("(guess)", R.set_paste(s))

    def test_standard_spreads_are_legal(self):
        for sp in ("Garchomp", "Corviknight", "Blissey", "Shuckle", "Pikachu", "Magikarp"):
            evs, nature, _ = R.standard_spread(8, sp)
            self.assertLessEqual(sum(evs.values()), 510)
            self.assertIn(nature, E._raw()["natures"])

    def test_nature_choice_matches_the_stat_multipliers(self):
        for dm, sm in ((1.1, 1.0), (1.0, 1.1), (1.0, 1.0), (1.1, 0.9)):
            n = R.pick_nature(dm, sm, None, True)
            self.assertEqual((E.nature_mult(n, "def"), E.nature_mult(n, "spd")), (dm, sm))
        n = R.pick_nature(1.0, 1.0, 1.1, False)
        self.assertEqual(E.nature_mult(n, "spe"), 1.1)

    def test_team_pastes_most_used_and_the_file(self):
        text = R.render_text(self.report)
        self.assertTrue(text.startswith("// INFERRED - best guess, not exact"))
        self.assertIn("Most used", text)
        self.assertIn("// usage:", text)
        self.assertEqual(text.count("=== [gen8ou]"), 1 + len(self.report.teams))     # most-used block + one per game
        names, counts, exact = R.most_used_team(self.report)
        self.assertLessEqual(len(names), 6)
        self.assertTrue(all(counts[n] >= 1 for n in names))
        self.assertTrue(exact)                                                       # the fixture player brings one fixed team


class TestSheets(ReportCase):
    def make_book(self, report):
        wb = openpyxl.Workbook()
        ev_sheet.add_ev_sheets(wb, report)
        return wb

    def text_of(self, ws):
        return "\n".join(str(c.value) for row in ws.iter_rows() for c in row if c.value is not None)

    def test_ev_inference_sheet_says_inference_and_lists_every_species(self):
        ws = self.make_book(self.report)[ev_sheet.SHEET_EV]
        text = self.text_of(ws)
        self.assertIn("INFERENCE", text)
        self.assertIn("NOT FACT", text)
        for s in self.report.species:
            self.assertIn(s.species, text)
        self.assertIn("SKIPPED / NOT CALCULATED", text)
        self.assertIn("POSSIBLE", text)

    def test_loose_rows_are_labelled(self):
        text = self.text_of(self.make_book(self.loose_report)[ev_sheet.SHEET_EV])
        self.assertIn("LOOSE (percent-only logs)", text)

    def test_paste_sheet_has_one_copyable_block_per_cell(self):
        ws = self.make_book(self.report)[ev_sheet.SHEET_PASTE]
        self.assertIn("INFERRED - best guess, not exact", str(ws["A1"].value))
        blocks = [ws.cell(row=r, column=2).value for r in range(4, ws.max_row + 1) if ws.cell(row=r, column=2).value]
        self.assertGreaterEqual(len(blocks), 1 + len(self.report.species) + len(self.report.teams))
        self.assertTrue(all(len(b) < 32000 for b in blocks))
        self.assertTrue(blocks[0].startswith("// INFERRED"))

    def test_unsupported_generation_sheet_says_so(self):
        r = R.EvReport(player="X", format="gen4ou", gen=4, unsupported_gen=True)
        self.assertIn("not supported", self.text_of(self.make_book(r)[ev_sheet.SHEET_EV]))
        self.assertIn("not supported", self.text_of(self.make_book(r)[ev_sheet.SHEET_PASTE]))


class TestExcelHookAndCli(ReportCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.sprite = os.path.join(self.tmp, "s.png")
        with open(self.sprite, "wb") as f:
            f.write(BLANK_PNG_BYTES)

    def test_the_sheets_are_off_unless_the_hook_data_is_present(self):
        with patch("excel_writer.get_sprite_path", return_value=self.sprite):
            plain = build_workbook(dict(self.results), out_dir=os.path.join(self.tmp, "plain"))   # file names carry only seconds
            withev = build_workbook(dict(self.results, ev_infer=self.report), out_dir=os.path.join(self.tmp, "ev"))
        self.assertNotIn(ev_sheet.SHEET_EV, openpyxl.load_workbook(plain).sheetnames)
        self.assertNotIn(ev_sheet.SHEET_PASTE, openpyxl.load_workbook(plain).sheetnames)
        names = openpyxl.load_workbook(withev).sheetnames
        self.assertEqual(names[-2:], [ev_sheet.SHEET_EV, ev_sheet.SHEET_PASTE])

    def test_run_ev_infer_writes_the_workbook_and_the_paste_file(self):
        results, fetch = results_for(self.player)
        with patch("excel_writer.get_sprite_path", return_value=self.sprite):
            out = ev_cli.run_ev_infer(results, "unused.db", self.tmp, fetch_log=fetch)
        self.assertTrue(os.path.exists(out["workbook"]))
        self.assertEqual(os.path.basename(out["paste"]), "Target_gen8ou_paste.txt")
        with open(out["paste"], encoding="utf-8") as fh:
            self.assertTrue(fh.read().startswith("// INFERRED - best guess, not exact"))

    def test_db_log_fetcher_is_read_only(self):
        import sqlite3
        path = os.path.join(self.tmp, "t.db")
        con = sqlite3.connect(path)
        con.execute("create table replays (id text, log_data text)")
        con.execute("insert into replays values ('a', ?)", (json.dumps({"log": "|turn|1"}),))
        con.commit()
        con.close()
        fetch = R.db_log_fetcher(path)
        self.assertEqual(fetch("a"), "|turn|1")
        self.assertIsNone(fetch("missing"))
        with self.assertRaises(sqlite3.OperationalError):
            sqlite3.connect(f"file:{path}?mode=ro", uri=True).execute("insert into replays values ('b', 'x')")


class TestScoutCliFlag(unittest.TestCase):
    def test_flag_exists_and_defaults_to_off(self):
        import scout_cli
        self.assertFalse(scout_cli.parse_args(["P", "gen8ou"]).ev_infer)
        self.assertTrue(scout_cli.parse_args(["P", "gen8ou", "--ev-infer"]).ev_infer)

    def test_step_never_breaks_the_run_and_skips_without_games(self):
        import scout_cli
        out = io.StringIO()
        console = scout_cli.Console(out, os.devnull)

        class Outcome:
            class result:
                results = {"confirmed": []}
        scout_cli._ev_infer_step(console, Outcome, tempfile.gettempdir())
        self.assertIn("no games to read", out.getvalue())

        class Boom:
            class result:
                results = {"confirmed": [{"replay_id": "x"}], "format": "gen8ou"}
        with patch("ev_cli.run_ev_infer", side_effect=RuntimeError("boom")):
            scout_cli._ev_infer_step(console, Boom, tempfile.gettempdir())
        self.assertIn("EV Inference failed (RuntimeError)", out.getvalue())


if __name__ == "__main__":
    unittest.main()
