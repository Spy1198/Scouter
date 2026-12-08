"""Team Finder: what a log reveals, how games group into teams, when a paste is inferred, and the sheet."""
import test_support  # noqa: F401  (stdin guard)
import os
import tempfile
import unittest
from unittest import mock

import openpyxl

import team_finder
from team_reveals import extract_reveals, family

SIX = ["Garchomp", "Ferrothorn", "Heatran", "Clefable", "Toxapex", "Urshifu-*"]


def log(lines, team=SIX):
    head = ["|player|p1|Alice|1", "|player|p2|Bob|2"] + [f"|poke|p1|{s}, M|" for s in team] + ["|poke|p2|Blissey|"]
    return "\n".join(head + ["|switch|p2a: Blissey|Blissey|100/100"] + lines)


def mon(side_list, species):
    return next(m for m in side_list if family(m["species"]) == family(species))


class Reveals(unittest.TestCase):
    def side(self, lines, **kw):
        return extract_reveals(log(lines, **kw))["p1"]

    def test_items_and_abilities_named_by_from_tags_go_to_their_holder(self):
        side = self.side([
            "|switch|p1a: Nick|Garchomp, M|100/100",
            "|-damage|p2a: Blissey|80/100|[from] ability: Rough Skin|[of] p1a: Nick",
            "|-heal|p1a: Nick|90/100|[from] item: Leftovers",
            "|move|p1a: Nick|Earthquake|p2a: Blissey"])
        chomp = mon(side, "Garchomp")
        self.assertEqual((chomp["item"], chomp["ability"], chomp["moves"]), ("Leftovers", "Rough Skin", ["Earthquake"]))
        self.assertEqual(len(side), 6)

    def test_called_moves_and_tricked_items_are_not_the_set(self):
        side = self.side([
            "|switch|p1a: Heatran|Heatran|100/100",
            "|move|p1a: Heatran|Nature Power|p2a: Blissey",
            "|move|p1a: Heatran|Tri Attack|p2a: Blissey|[from] move: Nature Power",
            "|move|p1a: Heatran|Stealth Rock|p2a: Blissey|[from] ability: Magic Bounce",
            "|move|p2a: Blissey|Trick|p1a: Heatran",
            "|-activate|p2a: Blissey|move: Trick|[of] p1a: Heatran",
            "|-item|p1a: Heatran|Choice Scarf|[from] move: Trick",
            "|-item|p2a: Blissey|Air Balloon|[from] move: Trick",
            "|-enditem|p1a: Heatran|Choice Scarf|[from] move: Knock Off|[of] p2a: Blissey"])
        tran = mon(side, "Heatran")
        self.assertEqual(tran["moves"], ["Nature Power"])
        self.assertEqual(tran["item"], "Air Balloon")      # what Blissey received was Heatran's own item
        self.assertEqual(tran["ability"], "Magic Bounce")

    def test_a_called_two_turn_move_is_not_the_set_on_its_second_turn(self):
        side = self.side(["|switch|p1a: Clefable|Clefable|100/100", "|move|p1a: Clefable|Metronome|p1a: Clefable",
                          "|move|p1a: Clefable|Sky Drop||[from] move: Metronome|[still]",
                          "|move|p1a: Clefable|Sky Drop|p2a: Blissey|[from] lockedmove"])
        self.assertEqual(mon(side, "Clefable")["moves"], ["Metronome"])

    def test_a_z_move_gives_away_the_crystal(self):
        side = self.side(["|switch|p1a: Heatran|Heatran|100/100", "|-zpower|p1a: Heatran",
                          "|move|p1a: Heatran|Inferno Overdrive|p2a: Blissey",
                          "|switch|p1a: Garchomp|Garchomp, M|100/100", "|-zpower|p1a: Garchomp",
                          "|move|p1a: Garchomp|Swords Dance|p1a: Garchomp"])
        tran, chomp = mon(side, "Heatran"), mon(side, "Garchomp")
        self.assertEqual((tran["item"], tran["moves"]), ("Firium Z", []))
        self.assertEqual((chomp["item"], chomp["moves"]), ("Normalium Z", ["Swords Dance"]))

    def test_an_ability_that_only_comes_from_terastallizing_is_not_the_set(self):
        side = self.side(["|switch|p1a: O|Ogerpon, F|100/100", "|-terastallize|p1a: O|Grass",
                          "|-ability|p1a: O|Embody Aspect (Teal)|boost"], team=SIX[:5] + ["Ogerpon"])
        self.assertIsNone(mon(side, "Ogerpon")["ability"])

    def test_mummy_goes_to_its_holder_and_shows_what_the_other_lost(self):
        side = self.side(["|switch|p1a: Clefable|Clefable|100/100", "|switch|p2a: C|Cofagrigus|100/100",
                          "|-activate|p2a: C|ability: Mummy|Magic Guard|[of] p1a: Clefable",
                          "|-activate|p1a: Clefable|ability: Mummy|Regenerator|[of] p2a: C"])
        self.assertEqual(mon(side, "Clefable")["ability"], "Magic Guard")

    def test_teal_ogerpon_is_the_same_team_member(self):
        side = self.side(["|switch|p1a: O|Ogerpon, F|100/100", "|-terastallize|p1a: O|Grass",
                          "|detailschange|p1a: O|Ogerpon-Teal-Tera, F, tera:Grass",
                          "|switch|p1a: O|Ogerpon-Teal-Tera, F, tera:Grass|100/100"], team=SIX[:5] + ["Ogerpon"])
        self.assertEqual(len(side), 6)

    def test_a_traced_ability_announced_first_is_still_trace(self):
        side = self.side(["|switch|p1a: G|Gardevoir, F|100/100", "|-ability|p1a: G|Pressure",
                          "|-ability|p1a: G|Pressure|[from] ability: Trace|[of] p2a: Blissey"],
                         team=SIX[:5] + ["Gardevoir"])
        self.assertEqual(mon(side, "Gardevoir")["ability"], "Trace")

    def test_report_sheets_use_the_same_reading(self):
        import parser as report_parser
        team = report_parser.parse_replay_log(log([
            "|switch|p1a: Heatran|Heatran|100/100", "|-zpower|p1a: Heatran",
            "|move|p1a: Heatran|Inferno Overdrive|p2a: Blissey", "|move|p1a: Heatran|Metronome|p1a: Heatran",
            "|move|p1a: Heatran|Tri Attack|p2a: Blissey|[from] move: Metronome",
            "|switch|p1a: Clefable|Clefable|100/100", "|-heal|p1a: Clefable|100/100|[from] item: Leftovers"]))["p1_team"]
        tran, clef = mon(team, "Heatran"), mon(team, "Clefable")
        self.assertEqual((tran["moves"], tran["item"], clef["item"]), (["Metronome"], "Firium Z", "Leftovers"))
        self.assertEqual(len(team), 6)

    def test_report_sheets_list_the_pokemon_seen_when_there_is_no_team_preview(self):
        import alt_teammatch
        import parser as report_parser
        text = "\n".join(["|player|p1|Alice|1", "|switch|p1a: A|Suicune|100/100", "|move|p1a: A|Surf|p2a: B"])
        team = report_parser.parse_replay_log(text)["p1_team"]
        self.assertEqual([(m["species"], m["moves"]) for m in team], [("Suicune", ["Surf"])])
        self.assertEqual(alt_teammatch._team(team), frozenset())       # not a team to compare for alts

    def test_preview_wildcard_takes_the_forme_the_game_showed(self):
        side = self.side(["|switch|p1a: Urshifu|Urshifu-Rapid-Strike, M|100/100",
                          "|move|p1a: Urshifu|Surging Strikes|p2a: Blissey",
                          "|-terastallize|p1a: Urshifu|Water"])
        urshifu = mon(side, "Urshifu")
        self.assertEqual((urshifu["species"], urshifu["moves"], urshifu["tera"]),
                         ("Urshifu-Rapid-Strike", ["Surging Strikes"], "Water"))

    def test_illusion_moves_belong_to_zoroark(self):
        side = self.side(["|switch|p1a: Heatran|Heatran|100/100", "|move|p1a: Heatran|Nasty Plot|p1a: Heatran",
                          "|replace|p1a: Zoroark|Zoroark-Hisui", "|move|p1a: Zoroark|Hyper Voice|p2a: Blissey"],
                         team=SIX[:5] + ["Zoroark-Hisui"])
        self.assertEqual(mon(side, "Heatran")["moves"], [])
        self.assertEqual(mon(side, "Zoroark-Hisui")["moves"], ["Nasty Plot", "Hyper Voice"])

    def test_no_team_preview_collects_the_pokemon_sent_out(self):
        text = "\n".join(["|player|p1|Alice|1", "|switch|p1a: A|Suicune|100/100", "|switch|p1a: B|Snorlax, M|100/100"])
        self.assertEqual([m["species"] for m in extract_reveals(text)["p1"]], ["Suicune", "Snorlax"])
        self.assertIsNone(extract_reveals(""))


def match(rid, result, player="Alice", team=None, date="2026-01-01", fmt="gen8ou"):
    return {"replay_id": rid, "result": result, "player": player, "date": date, "formatid": fmt,
            "target_team": [{"species": s, "brought": True} for s in team or []]}


def full_game(team, moves=4, items=True):
    lines = []
    for species in team:
        name = species.replace("-*", "")
        lines.append(f"|switch|p1a: {name}|{name}|100/100")
        lines += [f"|move|p1a: {name}|Move{i}|p2a: Blissey" for i in range(moves)]
        if items:
            lines.append(f"|-heal|p1a: {name}|99/100|[from] item: Leftovers")
    return log(lines, team=team)


class Build(unittest.TestCase):
    def build(self, matches, logs, fmt="gen8ou"):
        return team_finder.build({"target_player": "Alice", "format": fmt, "confirmed": matches}, logs.get)

    def test_same_six_in_any_order_is_one_team_and_forfeits_count(self):
        logs = {"a": log([], team=SIX), "b": log(["|switch|p1a: Clefable|Clefable|100/100"], team=SIX[::-1]),
                "c": log([], team=SIX[:5] + ["Blaziken"])}
        data = self.build([match("a", "WIN"), match("b", "LOSS", player="Alice"), match("c", "WIN"),
                           match("forfeit-without-log", "WIN", team=SIX)], logs)
        self.assertEqual([(r["games"], r["wins"], r["losses"]) for r in data["rows"]], [(3, 2, 1), (1, 1, 0)])
        self.assertEqual(sum(r["games"] for r in data["rows"]), 4)
        self.assertEqual(data["rows"][0]["alts"], ["Alice"])

    def test_paste_needs_80_percent_and_notes_variants(self):
        team = SIX[:5] + ["Blaziken"]
        low = self.build([match("a", "WIN")], {"a": full_game(team, moves=2)})["rows"][0]
        self.assertEqual(low["paste"], "")
        self.assertIn("needs 80%", low["paste_note"])
        logs = {"a": full_game(team), "b": full_game(team).replace("item: Leftovers", "item: Rocky Helmet")}
        full = self.build([match("a", "WIN"), match("b", "WIN")], logs)["rows"][0]
        self.assertIn("INFERRED", full["paste"])
        self.assertIn("Move3", full["paste"])
        self.assertNotIn("EVs", full["revealed"])
        self.assertNotIn("standard", full["paste"])           # nothing to go on: blank, never a template spread
        self.assertNotIn("\nEVs:", full["paste"])
        self.assertTrue(any("item Leftovers (1x) / Rocky Helmet (1x)" in n for n in full["variants"]))

    def test_out_of_time_keeps_the_sets_and_gives_no_evs(self):
        team = SIX[:5] + ["Blaziken"]
        with mock.patch.object(team_finder, "SOLVE_SECONDS", -1.0):
            row = self.build([match("a", "WIN")], {"a": full_game(team)})["rows"][0]
        self.assertIn("time limit", row["paste"])
        self.assertIn("Move3", row["paste"])
        self.assertNotIn("\nEVs:", row["paste"])

    def test_leads_and_tera_are_counted(self):
        team = SIX[:5] + ["Blaziken"]
        logs = {"a": log(["|switch|p1a: Heatran|Heatran|100/100", "|turn|1", "|switch|p1a: Clefable|Clefable|100/100",
                          "|-terastallize|p1a: Clefable|Water"], team=team),
                "b": log(["|switch|p1a: Heatran|Heatran|100/100", "|turn|1"], team=team)}
        row = self.build([match("a", "WIN"), match("b", "LOSS")], logs, "gen9ou")["rows"][0]
        self.assertEqual(row["leads_tera"], "Leads (2 games):\n  Heatran 2x\nTera used (2 games):\n  Clefable 1x")
        wb = openpyxl.Workbook()
        team_finder.add_sheet(wb, {"rows": [row]})
        ws = wb[team_finder.SHEET]
        heads = [c.value for c in ws[1]]
        self.assertEqual(ws.cell(row=2, column=heads.index("leads / Tera") + 1).value, row["leads_tera"])

    def test_champions_teams_get_no_guessed_paste(self):
        fmt = "gen9championsvgc2026regmc"
        row = self.build([match("a", "WIN", fmt=fmt)], {"a": full_game(SIX[:5] + ["Blaziken"])}, fmt)["rows"][0]
        self.assertEqual((row["paste"], row.get("importable")), ("", None))
        self.assertIn("Champions", row["paste_note"])
        self.assertIn("Move3", row["revealed"])

    def test_an_old_generation_gets_an_importable_team_with_no_solved_evs(self):
        row = self.build([match("a", "WIN", fmt="gen3ou")], {"a": full_game(SIX[:5] + ["Blaziken"])}, "gen3ou")["rows"][0]
        self.assertIn("// EVs are not calculated for gen 3", row["paste"])
        self.assertEqual(row["importable"].count("EVs: "), 6)
        self.assertNotIn("//", row["importable"])

    def test_sheet_has_one_row_per_team_and_no_library_column(self):
        data = self.build([match("a", "WIN")], {"a": log([])})
        wb = openpyxl.Workbook()
        with mock.patch("excel_writer.embed_sprite") as sprite:
            team_finder.add_sheet(wb, data)
        ws = wb[team_finder.SHEET]
        head = [c.value for c in ws[1]]
        self.assertEqual(head[:5], ["players", "alts", "games", "W-L", "mon 1"])
        self.assertEqual(head[10:], ["paste (inferred)", "revealed only", "variants"])
        self.assertEqual((ws.max_row, ws["C2"].value, ws["D2"].value, sprite.call_count), (2, 1, "1-0", 6))

    def test_attach_leaves_results_alone_when_it_cannot_read(self):
        results = {"confirmed": []}
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIs(team_finder.attach(results, os.path.join(tmp, "no.db")), results)


if __name__ == "__main__":
    unittest.main()
