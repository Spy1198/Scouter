"""Tests for alt_titles: parsing 'formerly X' user titles out of cached thread HTML."""

import os
import sqlite3
import tempfile
import unittest

from alt_titles import (
    extract_titles_from_html,
    former_name_candidates,
    parse_former_names,
    title_candidates_for_target,
)


def block(author, title=None):
    t = f'<div class="userTitle message-userTitle" dir="auto">{title}</div>' if title is not None else ""
    return (
        '<div class="message-userDetails"><h4 class="message-name">'
        f'<a href="/forums/members/x.1/" class="username " dir="auto">{author}</a></h4>{t}'
        '<div class="message-userBadges"></div></div>'
    )


class TestParseFormerNames(unittest.TestCase):
    def test_simple(self):
        self.assertEqual(parse_former_names("formerly Me Ember"), ["Me Ember"])

    def test_now_clause_dropped(self):
        self.assertEqual(parse_former_names("formerly Floppy, now Rock hard"), ["Floppy"])

    def test_not_formerly(self):
        self.assertEqual(parse_former_names("ANGEL FADE"), [])
        self.assertEqual(parse_former_names(""), [])

    def test_split_and_cap_at_three(self):
        self.assertEqual(parse_former_names("formerly A, B / C & D"), ["A", "B", "C"])

    def test_dedupe_case_insensitive(self):
        self.assertEqual(parse_former_names("formerly Foo, foo"), ["Foo"])


class TestExtractTitles(unittest.TestCase):
    def test_only_target_blocks(self):
        html = block("Other", "formerly Zed") + block("Embery", "formerly Me Ember")
        self.assertEqual(extract_titles_from_html(html, "embery"), ["formerly Me Ember"])

    def test_no_title_block(self):
        self.assertEqual(extract_titles_from_html(block("Embery"), "embery"), [])

    def test_html_entities_unescaped(self):
        self.assertEqual(extract_titles_from_html(block("Embery", "formerly A &amp; B"), "embery"),
                         ["formerly A & B"])

    def test_empty_inputs(self):
        self.assertEqual(extract_titles_from_html("", "embery"), [])
        self.assertEqual(extract_titles_from_html(block("X", "formerly Y"), ""), [])

    def test_counts_across_pages(self):
        pages = [block("Embery", "formerly Me Ember"), block("Embery", "formerly Me Ember")]
        self.assertEqual(former_name_candidates(pages, "Embery"), {"Me Ember": 2})


class TestLoadFromDb(unittest.TestCase):
    def test_reads_only_target_threads(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.db")
            c = sqlite3.connect(path)
            c.execute("CREATE TABLE posts (post_id TEXT, thread_id TEXT, author TEXT)")
            c.execute("CREATE TABLE cached_pages (url TEXT, content TEXT)")
            c.execute("INSERT INTO posts VALUES ('p1','111','Embery')")
            c.execute("INSERT INTO posts VALUES ('p2','222','Someone')")
            c.execute("INSERT INTO cached_pages VALUES (?,?)",
                      ("https://x/forums/threads/a.111/", block("Embery", "formerly Me Ember")))
            c.execute("INSERT INTO cached_pages VALUES (?,?)",
                      ("https://x/forums/threads/b.222/", block("Embery", "formerly Wrong")))
            c.commit()
            c.close()
            self.assertEqual(title_candidates_for_target(path, "Embery"), {"Me Ember": 1})


if __name__ == "__main__":
    unittest.main()
