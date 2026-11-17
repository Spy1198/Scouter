"""Tests for the display-only "Probable alt" hint."""

import copy
import unittest

from alt_hints import probable_alt_hints
from matcher import NAME_MISMATCH_REASON

HINT = "Probable alt: uuriw k jod (forum pairing evidence, 1 thread)"


def post(pid, tid, author, text):
    return {"post_id": pid, "thread_id": tid, "author": author, "text_raw": text}


def row(rid, tid, pid, players, why=NAME_MISMATCH_REASON):
    return {"replay_id": rid, "thread_id": tid, "post_id": pid, "players": players, "why_not_counted": why,
            "result": "WIN", "round_label": "Week 1"}


def setup(extra_posts=(), rows=None):
    posts = [post("p1", "T1", "qehol", "Me Ember vs junowoc"),
             post("p2", "T1", "Embery", "sorry https://replay.pokemonshowdown.com/smogtours-gen9ou-984081")]
    posts += list(extra_posts)
    by_id = {p["post_id"]: p for p in posts}
    rows = rows if rows is not None else [row("r1", "T1", "p2", ["uuriw k jod", "junowoc雨傘"])]
    return rows, by_id, posts


def hint(rows, by_id, posts, **kw):
    return probable_alt_hints(rows, by_id, posts, "Embery", kw.get("known", ["fesatamubo"]),
                              kw.get("aliases", ["meember"]), kw.get("removed", ()))


class TestProbableAltHint(unittest.TestCase):
    def test_one_thread_gets_hint_only_in_why_text(self):
        rows, by_id, posts = setup()
        before = copy.deepcopy(rows)
        self.assertEqual(hint(rows, by_id, posts), 1)
        self.assertEqual(rows[0]["why_not_counted"], f"{NAME_MISMATCH_REASON}. {HINT}")
        for k in before[0]:
            if k != "why_not_counted":
                self.assertEqual(rows[0][k], before[0][k])

    def test_two_threads_no_hint(self):
        extra = [post("p3", "T2", "qehol", "Me Ember vs junowoc"), post("p4", "T2", "Embery", "x")]
        rows, by_id, posts = setup(extra)
        rows.append(row("r2", "T2", "p4", ["junowoc", "uuriw k jod"]))
        self.assertEqual(hint(rows, by_id, posts), 0)
        self.assertTrue(all(r["why_not_counted"] == NAME_MISMATCH_REASON for r in rows))

    def test_x_in_third_party_match_no_hint(self):  # the Round 7 shape
        extra = [post("p3", "T1", "TPP", "uuriw k jod vs Somebody Else")]
        rows, by_id, posts = setup(extra)
        self.assertEqual(hint(rows, by_id, posts), 0)

    def test_both_players_target_opponents_is_ambiguous_no_hint(self):
        extra = [post("p3", "T1", "TPP", "Me Ember vs uuriw k jod")]
        rows, by_id, posts = setup(extra)
        self.assertEqual(hint(rows, by_id, posts), 0)

    def test_pairing_opponent_must_match_one_player(self):
        rows, by_id, posts = setup(rows=[row("r1", "T1", "p2", ["aij_cosog", "LoberHobFud24"])])
        self.assertEqual(hint(rows, by_id, posts), 0)

    def test_post_must_be_by_target_or_alias(self):
        rows, by_id, posts = setup(rows=[row("r1", "T1", "p1", ["uuriw k jod", "junowoc"])])
        self.assertEqual(hint(rows, by_id, posts), 0)

    def test_other_reasons_and_unrelated_rows_unchanged(self):
        rows, by_id, posts = setup(rows=[row("r1", "T1", "p2", ["uuriw k jod", "junowoc"], why="Replay log missing or empty"),
                                         row("r2", "T9", "nope", ["a", "b"])])
        before = copy.deepcopy(rows)
        self.assertEqual(hint(rows, by_id, posts), 0)
        self.assertEqual(rows, before)

    def test_known_removed_and_invalid_x_rejected(self):
        for kw, name in (({"known": ["uuriwkjod"]}, "uuriw k jod"), ({"removed": ["uuriwkjod"]}, "uuriw k jod"),
                         ({}, "x" * 30)):
            rows, by_id, posts = setup(rows=[row("r1", "T1", "p2", [name, "junowoc"])])
            self.assertEqual(hint(rows, by_id, posts, **kw), 0, kw)

    def test_does_not_mutate_inputs_other_than_rows(self):
        rows, by_id, posts = setup()
        snap = copy.deepcopy((by_id, posts))
        hint(rows, by_id, posts)
        self.assertEqual((by_id, posts), snap)


if __name__ == "__main__":
    unittest.main()
