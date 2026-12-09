"""The private team library: parsing, importing, scanning, matching - and the proof that the bot cannot reach it.

All teams here are made up; nothing is read from teams_library/ and nothing is fetched.
"""
import test_support  # noqa: F401  (stdin guard)
import ast
import collections
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import library_cli
import library_match
import team_library as L

HERE = os.path.dirname(os.path.abspath(__file__))
PRIVATE = {"team_library", "library_match", "library_cli", "library_prior"}


def paste(species, item="Leftovers", moves=("Protect", "Toxic", "Recover", "Surf")):
    return f"{species} @ {item}\nAbility: Pressure\nEVs: 252 HP / 4 Def / 252 SpD\nCalm Nature\nIVs: 0 Atk\n" + \
        "".join(f"- {m}\n" for m in moves)


SIX = ["Garchomp", "Ferrothorn", "Heatran", "Clefable", "Toxapex", "Blissey"]


def team(species=SIX):
    return "\n".join(paste(s) for s in species)


class Parsing(unittest.TestCase):
    def test_nickname_gender_item(self):
        one = L.parse_name_line("Big Guy (Urshifu-Rapid-Strike) (M) @ Choice Band")
        self.assertEqual((one["species"], one["nickname"], one["gender"], one["item"]),
                         ("Urshifu-Rapid-Strike", "Big Guy", "M", "Choice Band"))
        self.assertEqual(L.parse_name_line("Blissey (F)")["species"], "Blissey")

    def test_backup_headers_win_over_the_default_also_when_cut_off(self):
        text = f"=== [gen9ou] Folder/First ===\n\n{team()}\n\n=== [gen9uu] a very long name that got cut =\n\n{team()}"
        teams = L.parse_team_text(text, "gen9nu")
        self.assertEqual([(t.format, t.name, len(t.sets), t.rule) for t in teams],
                         [("gen9ou", "Folder/First", 6, "=== headers"),
                          ("gen9uu", "a very long name that got cut", 6, "=== headers")])
        first = teams[0].sets[0]
        self.assertEqual((first["evs"], first["nature"], first["ivs"]),
                         ({"hp": 252, "def": 4, "spd": 252}, "Calm", {"atk": 0}))

    def test_labelled_sections_then_counting(self):
        labelled = L.parse_team_text(f"Team 1\n{team()}\n## Rain\n{team(SIX[:3])}", "gen9ou")
        self.assertEqual([(t.name, len(t.sets), t.rule) for t in labelled],
                         [("Team 1", 6, "labelled sections"), ("Rain", 3, "labelled sections")])
        self.assertEqual(labelled[1].flags(), ["3 Pokemon"])
        counted = L.parse_team_text(team(SIX + SIX), "gen9ou")
        self.assertEqual([len(t.sets) for t in counted], [6, 6])
        self.assertEqual(counted[0].rule, "6 sets per team")
        gapped = L.parse_team_text(team(SIX[:3]) + "\n\n\n\n" + team(SIX[:3]), "gen9ou")
        self.assertEqual(([len(t.sets) for t in gapped], gapped[0].rule), ([3, 3], "blank-line gaps / 6 sets"))

    def test_oversized_header_section_and_repeats_are_flagged(self):
        teams = L.parse_team_text(f"=== [gen9ou] two ===\n{team(SIX + SIX)}")
        self.assertEqual(len(teams), 2)
        self.assertIn("split by count", " ".join(teams[0].flags()))
        self.assertIn("repeated species: garchomp", L.parse_team_text(team(["Garchomp"] * 2 + SIX[2:]))[0].flags())

    def test_format_line_filename_and_unknown(self):
        self.assertEqual(L.parse_team_text("format: gen8ru\n\n" + team())[0].format, "gen8ru")
        self.assertEqual(L.format_from_filename("my_gen7ou teams.txt"), "gen7ou")
        self.assertEqual(L.parse_team_text(team())[0].format, "unknown")

    def test_packed_backup_lines(self):
        mon = "|garchomp|leftovers|roughskin|earthquake,stealthrock|Jolly|,252,,,4,252|M||||,,,,,Steel"
        line = "gen9ou]Folder/Sand|Chomp" + mon[:1] + mon[1:] + "]Blissey||leftovers|naturalcure|softboiled|Bold|"
        names = lambda kind, value: {"leftovers": "Leftovers", "garchomp": "Garchomp"}.get(value, value)
        (one,) = L.parse_team_text(line + "|||||", "unknown", names)
        self.assertEqual((one.format, one.name, one.rule), ("gen9ou", "Folder/Sand", "packed backup lines"))
        chomp = one.sets[0]
        self.assertEqual((chomp["species"], chomp["nickname"], chomp["item"], chomp["tera"], chomp["evs"]["atk"]),
                         ("Garchomp", "Chomp", "Leftovers", "Steel", 252))
        self.assertEqual(one.species[1], "Blissey")


class Importing(unittest.TestCase):
    def test_files_and_links_once_deduplicated_with_positions(self):
        calls = []

        class Response:
            status_code = 200
            content = f"=== [gen9ou] A ===\n{team()}\n=== [gen9uu] B ===\n{team(SIX[::-1])}".encode()

        def get(url, **kw):
            calls.append((url, kw["headers"]["User-Agent"]))
            return Response()

        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "mine_gen9ou.txt"), "w") as fh:
                fh.write(team())
            with open(os.path.join(tmp, "links.txt"), "w") as fh:
                fh.write("https://pokepast.es/abc123 | gen9ou\nnot a link\nhttps://example.com/x | gen9ou\n")
            first = L.run_import(tmp, lambda s: None, get=get, sleep=lambda s: None)
            second = L.run_import(tmp, lambda s: None, get=get, sleep=lambda s: None)
            stored = L.load(tmp)
        self.assertEqual(calls, [("https://pokepast.es/abc123/raw", L.USER_AGENT)])      # cached after the first time
        self.assertNotIn("sorrel", L.USER_AGENT.lower())
        self.assertEqual((first["teams"], second["teams"]), (2, 2))
        link = first["report"][1]
        self.assertEqual((link["teams"], link["duplicates"], link["disagree"]), (2, 1, {"gen9uu": 1}))
        self.assertEqual([(t.format, t.source, t.position, t.total) for t in stored],
                         [("gen9ou", "mine_gen9ou.txt", 1, 1), ("gen9uu", "https://pokepast.es/abc123", 2, 2)])
        self.assertEqual(stored[0].also_in, ["https://pokepast.es/abc123 #1 of 2"])


class NewFormats(unittest.TestCase):
    """Adding a format the library does not have yet, through links.txt (no network: the fetch is faked)."""

    def test_spellings_are_one_format(self):
        for text in ("gen8ou", "[Gen 8] OU", "Gen8OU", " gen 8 ou "):
            self.assertEqual(L.normalize_format(text), "gen8ou", text)
        self.assertEqual(L.parse_team_text(f"=== [Gen 8 OU] a ===\n\n{team()}")[0].format, "gen8ou")
        self.assertEqual(L.parse_team_text(f"format: [Gen 8] OU\n\n{team()}")[0].format, "gen8ou")
        self.assertEqual(L.format_from_filename("[Gen 8] OU samples.txt"), "gen8ou")

    def test_links_import_split_and_only_new_ones_are_fetched(self):
        pastes = {"aaa1": f"=== [gen8ou] one ===\n\n{team()}\n\n=== [gen8ou] two ===\n\n{team(SIX[:5] + ['Slowbro'])}",
                  "bbb2": team(SIX[:5] + ["Buzzwole"])}
        fetched, said = [], []

        def get(url, **kwargs):
            fetched.append(url.split("/")[-2])
            return mock.Mock(status_code=200, content=pastes[fetched[-1]].encode())

        with tempfile.TemporaryDirectory() as tmp:
            links = os.path.join(tmp, "links.txt")
            with open(links, "w") as fh:
                fh.write("# mine\nhttps://pokepast.es/aaa1 | [Gen 8] OU\nhttp://example.com/x | gen8ou\n")
            result = L.run_import(tmp, said.append, get=get, sleep=lambda s: None)
            self.assertEqual((result["formats"], fetched), ({"gen8ou": 2}, ["aaa1"]))
            self.assertTrue(any("line 3: SKIPPED" in line for line in said))
            with open(links, "a") as fh:
                fh.write("https://pokepast.es/bbb2 | Gen8OU\n")
            self.assertTrue(any("bbb2 [| gen8ou]: not imported yet" in x for x in L.stats_lines(tmp)))
            result = L.run_import(tmp, said.append, get=get, sleep=lambda s: None)
            self.assertEqual((result["formats"], fetched), ({"gen8ou": 3}, ["aaa1", "bbb2"]))
            out = []
            self.assertEqual(library_cli.main(["library-stats"], library_dir=tmp, say=out.append), 0)
            self.assertIn("  gen8ou: 3", out)
            self.assertIn("  https://pokepast.es/aaa1 [| gen8ou]: gen8ou 2", out)


class FoldersInPlace(unittest.TestCase):
    """Files with no extension, packed backups included, read where they are."""

    def test_extensionless_packed_files_are_found_imported_and_left_alone(self):
        packed = "gen8ou]Secret Name|" + "]".join(
            f"{s}||leftovers|pressure|protect,toxic|Calm|252,,4,,252,|||||" for s in SIX)
        box = "gen8ou-box]Box|" + "]".join(f"{s}||leftovers|pressure|protect|||||||" for s in SIX + ["Slowbro"])
        with tempfile.TemporaryDirectory() as tmp:
            library, outside = os.path.join(tmp, "lib"), os.path.join(tmp, "Teams")
            os.makedirs(os.path.join(outside, "sub"))
            os.makedirs(library)
            files = {"SS": f"{packed}\n{packed}\n{box}\n", "sub/export": team(), ".hidden": packed, "junk": "\0\1"}
            for name, text in files.items():
                with open(os.path.join(outside, name), "w") as fh:
                    fh.write(text)
            said = []
            self.assertEqual(library_cli.main(["library-scan", outside, "--in-place"], library_dir=library,
                                              say=said.append, ask=lambda q: self.fail("must not ask")), 0)
            self.assertIn("  SS  (3 team(s))", said)
            self.assertIn("  sub/export  (1 team(s))", said)
            self.assertEqual(sorted(os.listdir(library)), ["folders.txt"])       # nothing copied
            result = L.run_import(library, said.append)
            report = {r["source"]: r for r in result["report"]}
            self.assertEqual(sorted(report), ["Teams/SS", "Teams/sub/export"])
            self.assertEqual((report["Teams/SS"]["teams"], report["Teams/SS"]["duplicates"]), (3, 1))
            self.assertEqual(report["Teams/sub/export"]["formats"], {"unknown": 1})      # no clue: not guessed
            self.assertEqual(result["formats"], {"gen8ou": 2, "unknown": 1})
            self.assertTrue(any("junk: skipped (binary)" in line for line in said))
            self.assertNotIn("Secret Name", "\n".join(said + L.report_lines(result)))
            for name, text in files.items():
                with open(os.path.join(outside, name)) as fh:
                    self.assertEqual(fh.read(), text)

    def test_a_box_never_counts_as_a_matching_team(self):
        box = L.Team([{"species": s, "moves": []} for s in SIX + ["Slowbro"]], "gen8ou")
        self.assertEqual(library_match.find({"format": "gen8ou", "members": [member(SIX[0])]}, [box]), [])


class Scanning(unittest.TestCase):
    def test_lists_then_copies_only_after_yes_and_never_touches_originals(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, library = os.path.join(tmp, "downloads"), os.path.join(tmp, "lib")
            os.makedirs(os.path.join(source, "sub"))
            for name, text in (("sub/teams.txt", team()), ("notes.txt", "- milk\n- eggs"), ("picture.bin", "\0" + team())):
                with open(os.path.join(source, name), "w") as fh:
                    fh.write(text)
            said = []
            for answer in ("n", ""):
                library_cli.main(["library-scan", source], library_dir=library, ask=lambda q: answer, say=said.append)
            self.assertFalse(os.path.exists(library))
            self.assertTrue(any("teams.txt" in line for line in said))
            self.assertFalse(any("notes.txt" in line for line in said))
            for _ in range(2):
                library_cli.main(["library-scan", source], library_dir=library, ask=lambda q: "y", say=said.append)
            self.assertEqual(os.listdir(library), ["sub__teams.txt"])
            with open(os.path.join(source, "sub/teams.txt")) as fh:
                self.assertEqual(fh.read(), team())


def member(species, moves=(), item=None, ability=None, tera=None, seen=1):
    from team_reveals import family
    return {"species": species, "family": family(species), "seen_in": seen, "formes": {species} if seen else set(),
            "moves": collections.Counter(moves), "items": collections.Counter([item] if item else []),
            "abilities": collections.Counter([ability] if ability else []),
            "teras": collections.Counter([tera] if tera else [])}


def row(members, fmt="gen9ou"):
    return {"format": fmt, "gen": 9, "members": members, "paste": "", "revealed": "as seen"}


class Matching(unittest.TestCase):
    def setUp(self):
        self.team = L.parse_team_text(f"=== [gen9ou] Sand ===\n{team()}")[0]
        self.team.source, self.team.position, self.team.total = "mine.txt", 1, 1
        self.seen = [member("Garchomp", ["Surf"], "Leftovers"), member("Heatran")] + [
            member(s) for s in ("Ferrothorn", "Clefable", "Toxapex", "Blissey")]

    def test_one_match_fills_the_paste_and_marks_what_was_not_revealed(self):
        data = library_match.annotate({"rows": [row(self.seen)]}, [self.team])
        got = data["rows"][0]
        self.assertTrue(data["library"])
        self.assertIn("Sand [mine.txt #1 of 1]", got["library"])
        chomp = got["paste"].split("\n\n")[0]
        self.assertIn("// from library, not revealed: ability, moves Protect, Toxic, Recover, EVs, nature, IVs", chomp)
        self.assertNotIn("not revealed: item", chomp)
        self.assertIn("EVs: 252 HP / 4 Def / 252 SpD", chomp)
        self.assertEqual(got["revealed"], "as seen")          # the revealed column is never touched

    def test_any_incompatible_detail_or_other_format_is_no_match(self):
        for wrong in (member("Garchomp", ["Fire Fang"]), member("Garchomp", item="Choice Scarf"),
                      member("Garchomp", ability="Rough Skin"), member("Dragapult")):
            members = [wrong] + self.seen[1:]
            self.assertEqual(library_match.find(row(members), [self.team]), [], wrong["species"])
        self.assertEqual(library_match.find(row(self.seen, "gen9uu"), [self.team]), [])

    def test_several_matches_are_listed_and_nothing_is_filled(self):
        other = L.parse_team_text(f"=== [gen9ou] Rain ===\n{team()}".replace("252 SpD", "252 Spe"))[0]
        got = library_match.annotate({"rows": [row(self.seen)]}, [self.team, other])["rows"][0]
        self.assertEqual((got["library_matches"], got["paste"]), (2, ""))
        self.assertIn("2 library teams fit, none chosen", got["library"])
        self.assertIn("Rain", got["library"])


def local_imports(root):
    """Every module of this folder that `root` can import, at module level or inside a function."""
    seen, todo = set(), [root]
    while todo:
        name = todo.pop()
        path = os.path.join(HERE, name + ".py")
        if name in seen or not os.path.exists(path):
            continue
        seen.add(name)
        with open(path, encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                todo += [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                todo.append(node.module.split(".")[0])
    return seen


class BotCannotReachTheLibrary(unittest.TestCase):
    def test_no_module_the_bot_runs_can_import_or_name_the_library(self):
        # bot.py starts scout.py as a separate process, so both are roots
        reachable = local_imports("bot") | local_imports("scout")
        self.assertIn("team_finder", reachable)                     # the walk really follows the report path
        self.assertEqual(reachable & PRIVATE, set())
        self.assertNotIn("scout_cli", reachable)
        for name in reachable:
            with open(os.path.join(HERE, name + ".py"), encoding="utf-8") as fh:
                source = fh.read()
            for word in ("teams_library", "library.db", "use-team-library", "use_team_library"):
                self.assertNotIn(word, source, f"{name}.py")

    def test_importing_the_bot_and_scout_loads_no_library_module(self):
        code = "import sys, bot, scout; print(sorted(set(sys.modules) & %r))" % PRIVATE
        done = subprocess.run([sys.executable, "-c", code], cwd=HERE, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=120)
        self.assertEqual(done.stdout.strip(), "[]", done.stderr[-500:])

    def test_scout_py_has_no_library_option(self):
        done = subprocess.run([sys.executable, "scout.py", "--player", "x", "--use-team-library"], cwd=HERE,
                              capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=120)
        self.assertEqual(done.returncode, 2)
        self.assertIn("unrecognized arguments: --use-team-library", done.stderr)


class TestWorkbook(unittest.TestCase):
    def make(self, folder):
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Data"
        ws.append(["Link", "Import", "Cleaned", "Name", "Format"])
        team = "\n\n".join(paste(s) for s in ("Gengar", "Corviknight", "Garchomp", "Clefable", "Toxapex", "Kingambit"))
        ws.append(["https://example.invalid/1", None, team, "t1", "gen9ou"])
        ws.append(["https://example.invalid/2", None, None, "empty", "gen9ou"])
        ws.append(["https://example.invalid/3", None, team.replace("Gengar", "Gholdengo"), "t2", "gen8nationaldex"])
        path = os.path.join(folder, "sheet.xlsx")
        wb.save(path)
        return path

    def test_rows_with_a_paste_become_teams_in_their_own_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            teams = L.parse_team_text(L.file_text(self.make(tmp)))
            self.assertEqual(sorted(t.format for t in teams), ["gen8nationaldex", "gen9ou"])
            self.assertTrue(all(len(t.sets) == 6 for t in teams))

    def test_unseen_pokemon_are_called_a_guess(self):
        import library_match
        mon = {"moves": ["Protect"], "items": [], "abilities": [], "teras": []}
        self.assertIn("2 unseen Pokemon are this library team's guess", library_match.confidence([mon] * 4, 9))
        self.assertNotIn("guess", library_match.confidence([mon] * 6, 9))

    def test_labels_stripped_from_a_cell_are_put_back(self):
        bare = ("Gengar @ Life Orb\nAbility: Cursed Body\nGhost\n252 SpA\n4 SpD\n252 Spe\nTimid Nature\n0 Atk\n"
                "- Shadow Ball\n- Focus Blast\n- Thunderbolt\n- Protect")
        fixed = L.restore_labels(bare)
        self.assertEqual(fixed.split("\n")[2:6], ["Tera Type: Ghost", "EVs: 252 SpA / 4 SpD / 252 Spe", "Timid Nature", "IVs: 0 Atk"])
        sets = L.parse_team_text(fixed)[0].sets
        self.assertEqual((sets[0]["tera"], sets[0]["evs"]["spa"], sets[0]["ivs"]["atk"]), ("Ghost", 252, 0))
        self.assertEqual(L.restore_labels(paste("Gengar")), paste("Gengar"))

    def test_a_single_workbook_can_be_remembered_and_imported_in_place(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as lib:
            path = self.make(tmp)
            before = open(path, "rb").read()
            out = []
            self.assertEqual(library_cli.main(["library-scan", path, "--in-place"], library_dir=lib, say=out.append), 0)
            self.assertIn("remembered", out[-1])
            result = L.run_import(lib, lambda _: None)
            self.assertEqual(result["teams"], 2)
            self.assertEqual(result["formats"], {"gen8nationaldex": 1, "gen9ou": 1})
            self.assertEqual(os.listdir(lib).count("sheet.xlsx"), 0)     # nothing copied in
            self.assertEqual(open(path, "rb").read(), before)            # the original is untouched


if __name__ == "__main__":
    unittest.main()
