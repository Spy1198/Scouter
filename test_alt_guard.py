"""Unit tests for the alt name guard rejecting names ending in ' vs'."""

import os
import unittest
from unittest.mock import MagicMock
from matcher import MatchClassifier, to_id
from db import ScoutingDB

TEST_DB_PATH = "test_alt_guard.db"


class TestAltGuard(unittest.TestCase):
    def setUp(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)
        self.db = ScoutingDB(TEST_DB_PATH)

    def tearDown(self):
        if os.path.exists(TEST_DB_PATH):
            os.remove(TEST_DB_PATH)

    def test_positive_control_you_ember(self):
        """Positive control: add_alt('you ember') reaches save_player_alt and scouted_alts."""
        mock_db = MagicMock(spec=self.db)
        classifier = MatchClassifier(target_player="Alice", db=mock_db)

        classifier.add_alt("you ember")

        self.assertIn("youember", classifier.get_scouted_alts())
        self.assertEqual(classifier.scouted_alts["youember"], "you ember")
        mock_db.save_player_alt.assert_called_once_with("Alice", "you ember")

        # Also verify with real temp DB
        real_classifier = MatchClassifier(target_player="Alice", db=self.db)
        real_classifier.add_alt("you ember")
        self.assertIn("youember", real_classifier.get_scouted_alts())
        self.assertIn("you ember", self.db.get_player_alts("Alice"))

    def test_positive_controls_chavz_and_mr_q(self):
        """Positive controls: 'Chavz' and 'Mr Q' are still accepted."""
        classifier = MatchClassifier(target_player="Alice", db=self.db)

        classifier.add_alt("Chavz")
        self.assertIn("chavz", classifier.get_scouted_alts())
        self.assertIn("chavz", self.db.get_player_alts("Alice"))

        classifier.add_alt("Mr Q")
        self.assertIn("mrq", classifier.get_scouted_alts())
        self.assertIn("mr q", self.db.get_player_alts("Alice"))

    def test_negative_controls_rejected(self):
        """Negative: names ending in ' vs' are rejected from scouted_alts and save_player_alt."""
        rejected_names = [
            "Rupu858 vs",
            "lapiwu vs",
            "Mebuzumaso vs",
            "fumezetuw_ vs",
            "X vs.",
            "rupu858  VS",
        ]
        for name in rejected_names:
            with self.subTest(name=name):
                mock_db = MagicMock(spec=self.db)
                classifier = MatchClassifier(target_player="Alice", db=mock_db)

                classifier.add_alt(name)

                alt_id = to_id(name)
                # Not in scouted_alts or target_ids
                self.assertNotIn(alt_id, classifier.get_scouted_alts())
                self.assertNotIn(name, classifier.scouted_alts.values())
                self.assertNotIn(alt_id, classifier.target_ids)
                mock_db.save_player_alt.assert_not_called()

    def test_propagation_known_alts(self):
        """Propagation: MatchClassifier(known_alts=['Rupu858 vs', 'you ember']) persists only 'you ember'."""
        classifier = MatchClassifier(
            target_player="Alice",
            known_alts=["Rupu858 vs", "you ember"],
            db=self.db,
        )

        scouted = classifier.get_scouted_alts()
        self.assertIn("youember", scouted)
        self.assertNotIn("rupu858vs", scouted)

        persisted = self.db.get_player_alts("Alice")
        self.assertEqual(persisted, ["you ember"])

    def test_end_to_end_forum_post_with_vs(self):
        """End to end: target-authored post containing 'flips: Rupu858 vs  Wi Fihec Tuceg' creates no ' vs' alt."""
        post = {
            "post_id": "post-999",
            "thread_id": "thread-1",
            "author": "Alice",
            "content": "flips: Rupu858 vs  Wi Fihec Tuceg",
            "replay_links": [],
        }

        classifier = MatchClassifier(target_player="Alice", db=self.db)
        classifier.process_forum_posts([post], log_provider={})

        scouted = classifier.get_scouted_alts()
        for alt_id, alt_name in classifier.scouted_alts.items():
            self.assertFalse(
                alt_name.lower().endswith(" vs") or alt_name.lower().endswith(" vs."),
                f"Unexpected ' vs' alt registered: {alt_name}",
            )
        self.assertNotIn("rupu858vs", scouted)

        persisted = self.db.get_player_alts("Alice")
        for alt in persisted:
            self.assertFalse(
                alt.lower().endswith(" vs") or alt.lower().endswith(" vs."),
                f"Unexpected ' vs' alt persisted: {alt}",
            )
        self.assertNotIn("rupu858vs", persisted)


if __name__ == "__main__":
    unittest.main()
