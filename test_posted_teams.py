"""Teams players posted on the forum: collected, fetched once, and used where they fit the replays."""
import collections
import json
import os
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace

import posted_teams as P
import team_finder
import test_support  # noqa: F401  (stdin guard)

SIX = ["Dragonite", "Ting-Lu", "Toxapex", "Gholdengo", "Great Tusk", "Dragapult"]


def paste(item="Leftovers", nature="Bold"):
    return "\n\n".join(f"{s} @ {item}\nAbility: Pressure\nTera Type: Fairy\nEVs: 252 HP / 252 Def / 4 SpD\n"
                       f"{nature} Nature\n- Protect\n- Toxic\n- Rest\n- Recover" for s in SIX)


def member(species, moves=("Protect",), items=()):
    count = collections.Counter
    return {"species": species, "family": species.lower().replace(" ", "").replace("-", ""), "moves": count(moves),
            "items": count(items), "abilities": count(), "teras": count()}


class CollectTests(unittest.TestCase):
    def test_links_by_author_never_from_a_usage_thread(self):
        path = os.path.join(tempfile.mkdtemp(), "t.db")
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE threads (thread_id TEXT, title TEXT)")
        conn.execute("CREATE TABLE posts (thread_id TEXT, author TEXT, content TEXT, text_raw TEXT)")
        conn.executemany("INSERT INTO threads VALUES (?, ?)", [("1", "OU Team Dump"), ("2", "Tour Usage Statistics")])
        conn.executemany("INSERT INTO posts VALUES (?, ?, ?, ?)", [
            ("1", "Some Player", "https://pokepast.es/00000000000000aa", None),
            ("2", "Host", "https://pokepast.es/00000000000000bb", None)])
        conn.commit()
        conn.close()
        self.assertEqual(P.collect(path), {"00000000000000aa": ["someplayer"]})

    def test_fetch_once_and_stop_when_the_site_fails(self):
        folder, calls = tempfile.mkdtemp(), []

        def get(url, **kwargs):
            calls.append(url)
            return SimpleNamespace(status_code=200, text=paste())

        quiet = dict(sleep=lambda s: None, say=lambda s: None)
        self.assertEqual(P.fetch(["a1", "a2"], folder, get, **quiet), 2)
        self.assertEqual(P.fetch(["a1", "a2"], folder, get, **quiet), 0)
        down = lambda url, **kwargs: (calls.append(url), SimpleNamespace(status_code=503, text=""))[1]
        del calls[:]
        P.fetch([f"b{i}" for i in range(20)], folder, down, **quiet)
        self.assertEqual(len(calls), 5)


class MatchTests(unittest.TestCase):
    def index(self, *teams):
        folder = tempfile.mkdtemp()
        with open(os.path.join(folder, P.INDEX_NAME), "w", encoding="utf-8") as fh:
            json.dump([{"id": f"{i:016x}", "authors": [a], "sets": P.parse_paste(text)}
                       for i, (a, text) in enumerate(teams)], fh)
        return P.load(folder)

    def test_own_team_first_and_only_when_it_fits(self):
        index = self.index(("other", paste("Leftovers")), ("alice", paste("Rocky Helmet")))
        found = P.match(index, [member(s) for s in SIX], 9, ["Alice"])
        self.assertTrue(found["own"])
        self.assertEqual(P.preferences(found, "toxapex")["i"], ["Rocky Helmet"])
        seen = [member(s, items=("Leftovers",) if s == "Toxapex" else ()) for s in SIX]
        self.assertFalse(P.match(index, seen, 9, ["Alice"])["own"])
        self.assertIsNone(P.match(index, [member(s, moves=("Splash",)) for s in SIX], 9, []))
        self.assertIsNone(P.match(index, [member(s) for s in SIX], 8, []))        # Tera types: a gen 9 team

    def test_the_export_uses_it_and_says_so(self):
        index = self.index(("alice", paste("Rocky Helmet")))
        row = {"members": [member(s) for s in SIX], "gen": 9, "format": "gen9ou", "players": "Alice", "alts": []}
        text, note = team_finder._export(row, None, index)
        self.assertEqual(text.count("@ Rocky Helmet"), 6)
        self.assertIn("EVs: 252 HP / 252 Def / 4 SpD\nBold Nature", text)
        self.assertIn("Matches a team this player posted", note)
        self.assertIn("Rocky Helmet: from a matching team", note)


if __name__ == "__main__":
    unittest.main()
