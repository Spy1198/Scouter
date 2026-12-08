"""pokepast.es links in the Team Finder sheet. No test here touches the network."""
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from openpyxl import Workbook

import test_support  # noqa: F401  (stdin guard)

import pokepaste
import scout_runner
import team_finder


def _poster(calls, status=303):
    def post(url, data, **kwargs):
        calls.append((url, data, kwargs))
        return SimpleNamespace(status_code=status, headers={"Location": f"/{len(calls):016x}"})
    return post


def _row(paste, **extra):
    return dict({"paste": paste, "format": "gen9ou"}, **extra)


class UploadTests(unittest.TestCase):
    def test_link_per_team_and_nothing_personal_sent(self):
        calls, rows = [], [_row("Skarmory", players="Alice"), _row(""), _row("Clefable")]
        count = pokepaste.add_links(rows, None, _poster(calls), sleep=lambda s: None)
        self.assertEqual(count, 2)
        self.assertEqual([r.get("link") for r in rows],
                         ["https://pokepast.es/0000000000000001", None, "https://pokepast.es/0000000000000002"])
        self.assertNotIn("Alice", str(calls))
        self.assertEqual(calls[0][1]["paste"], "Skarmory")

    def test_same_paste_is_uploaded_once_across_runs(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            first, again = [_row("Skarmory")], [_row("Skarmory")]
            pokepaste.add_links(first, tmp, _poster(calls))
            pokepaste.add_links(again, tmp, _poster(calls))
        self.assertEqual(len(calls), 1)
        self.assertEqual(again[0]["link"], first[0]["link"])

    def test_failure_stops_uploading_and_leaves_no_link(self):
        calls, rows = [], [_row("a"), _row("b")]
        pokepaste.add_links(rows, None, _poster(calls, status=500), sleep=lambda s: None)
        self.assertEqual(len(calls), 1)
        self.assertNotIn("link", rows[0])

    def test_the_importable_team_is_what_gets_uploaded(self):
        calls = []
        pokepaste.add_links([_row("// INFERRED\nSkarmory", importable="Skarmory @ Leftovers", import_note="filled: item")],
                            None, _poster(calls))
        self.assertEqual((calls[0][1]["paste"], calls[0][1]["notes"]), ("Skarmory @ Leftovers", "filled: item"))
        pokepaste.add_links([_row("// EVs not worked out", importable="Skarmory")], None, _poster(calls))
        self.assertEqual(len(calls), 1)

    def test_unfinished_paste_is_not_uploaded(self):
        calls = []
        pokepaste.add_links([_row("// EVs not worked out (time limit)")], None, _poster(calls))
        self.assertEqual(calls, [])


class WiringTests(unittest.TestCase):
    def _attach(self, results, **kwargs):
        data = {"rows": [_row("a")], "player": "Alice", "library": False}
        with mock.patch.object(team_finder, "build", return_value=data), \
                mock.patch("ev_report.db_log_fetcher"), \
                mock.patch.object(pokepaste, "add_links") as add:
            team_finder.attach(results, "x.db", **kwargs)
        return add.called

    def test_uploads_only_when_asked_and_complete(self):
        self.assertFalse(self._attach({}))
        self.assertTrue(self._attach({}, links=True))
        self.assertFalse(self._attach({"replay_fetch_truncated": {"missing": 1}}, links=True))

    def test_sheet_links_the_team(self):
        row = {"players": "Alice", "alts": ["Alice"], "games": 1, "wins": 1, "losses": 0, "other": 0,
               "paste": "Skarmory", "revealed": "", "variants": [], "members": [],
               "link": "https://pokepast.es/abc123"}
        wb = Workbook()
        team_finder.add_sheet(wb, {"rows": [row]})
        ws = wb[team_finder.SHEET]
        heads = [c.value for c in ws[1]]
        cell = ws.cell(row=2, column=heads.index("pokepaste") + 1)
        self.assertEqual(cell.hyperlink.target, row["link"])
        self.assertEqual(ws.cell(row=2, column=heads.index("paste (inferred)") + 1).value, "Skarmory")

    def test_sheet_shows_the_importable_team_and_its_evidence(self):
        row = {"players": "Alice", "alts": ["Alice"], "games": 1, "wins": 1, "losses": 0, "other": 0,
               "paste": "// evidence", "importable": "Skarmory @ Leftovers", "import_note": "filled: item",
               "revealed": "", "variants": [], "members": []}
        wb = Workbook()
        team_finder.add_sheet(wb, {"rows": [row]})
        ws = wb[team_finder.SHEET]
        heads = [c.value for c in ws[1]]
        self.assertEqual(ws.cell(row=2, column=heads.index("paste (importable)") + 1).value, row["importable"])
        self.assertIn("// evidence", ws.cell(row=2, column=heads.index("filled in / EV evidence") + 1).value)

    def test_runner_asks_for_links(self):
        with open(scout_runner.__file__, encoding="utf-8") as fh:
            self.assertIn('"--pokepaste",', fh.read())


if __name__ == "__main__":
    unittest.main()
