"""Unit tests for thread ID scoping in suggest_alts condition (ii)."""

import unittest
from suggestions import suggest_alts


class TestSuggestionsScopeThread(unittest.TestCase):

    def test_negative_condition_ii_missing_thread_id(self):
        """Negative: post p2 has matching round_label but no thread_id.

        Target Embery; post_pairings holds post p1, round_label "Week 3", thread "t1",
        pairing (["Embery"], ["Opp1"], "Embery vs Opp1").
        Unconfirmed row: replay_id r1, post_id p2, NO thread_id, round_label "Week 3",
        players ["you ember", "Opp1"]; p2 is not in posts_by_id and not in post_pairings.
        Expect no suggestion in strong or weak.
        """
        target = "Embery"
        post_pairings = [
            {
                "post_id": "p1",
                "round_label": "Week 3",
                "thread_id": "t1",
                "pairs": [(["Embery"], ["Opp1"], "Embery vs Opp1")],
            }
        ]
        unconfirmed = [
            {
                "replay_id": "r1",
                "post_id": "p2",
                "round_label": "Week 3",
                "players": ["you ember", "Opp1"],
            }
        ]
        res = suggest_alts(
            target=target,
            known_alts=[],
            unconfirmed=unconfirmed,
            posts_by_id={},
            post_pairings=post_pairings,
        )
        self.assertEqual(len(res["strong"]), 0)
        self.assertEqual(len(res["weak"]), 0)
        self.assertNotIn("youember", res["weak"])
        self.assertNotIn("youember", res["strong"])

    def test_positive_control_condition_ii_matching_thread_id(self):
        """Positive control: identical, but the row has thread_id "t1".

        Expect "youember" in weak.
        """
        target = "Embery"
        post_pairings = [
            {
                "post_id": "p1",
                "round_label": "Week 3",
                "thread_id": "t1",
                "pairs": [(["Embery"], ["Opp1"], "Embery vs Opp1")],
            }
        ]
        unconfirmed = [
            {
                "replay_id": "r1",
                "post_id": "p2",
                "thread_id": "t1",
                "round_label": "Week 3",
                "players": ["you ember", "Opp1"],
            }
        ]
        res = suggest_alts(
            target=target,
            known_alts=[],
            unconfirmed=unconfirmed,
            posts_by_id={},
            post_pairings=post_pairings,
        )
        self.assertIn("youember", res["weak"])
        self.assertEqual(res["weak"]["youember"]["candidate"], "you ember")
        self.assertEqual(res["weak"]["youember"]["confidence"], "weak")
        self.assertEqual(len(res["strong"]), 0)


if __name__ == "__main__":
    unittest.main()
