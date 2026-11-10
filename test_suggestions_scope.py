"""Unit tests for scoped Signal (b) tournament pairing suggestions in suggest_alts."""

import unittest

from suggestions import suggest_alts


class TestSuggestionsScope(unittest.TestCase):

    def test_negative_control_thread_3786613_shape(self):
        """Negative control, thread 3786613 shape: all round_label None, 1 pairing per post.

        Unconfirmed replays posted across weeks must NOT match opponents from other posts.
        Expect NO suggestions for EuleME, Kern u_u, or 7di caga tibe.
        """
        target = "sapling"
        tid = "3786613"

        # 5 distinct posts across the thread, each with 1 pairing and round_label=None
        posts_data = [
            ("11115284", None, [(["I Kuhu Pacoro"], ["sapling"], "I Kuhu Pacoro vs sapling")]),
            ("11116878", None, [(["sapling"], ["Hiharuduc"], "sapling vs Hiharuduc")]),
            ("11124172", None, [(["sapling"], ["Kern"], "sapling vs Kern")]),
            ("11147581", None, [(["sapling"], ["linamope"], "sapling vs linamope")]),
            ("11154718", None, [(["QUSIG"], ["sapling"], "QUSIG vs sapling")]),
        ]

        post_pairings = [
            {
                "post_id": pid,
                "round_label": rlabel,
                "thread_id": tid,
                "pairs": pairs,
            }
            for pid, rlabel, pairs in posts_data
        ]

        posts_by_id = {
            pid: {
                "post_id": pid,
                "thread_id": tid,
                "round_label": rlabel,
            }
            for pid, rlabel, pairs in posts_data
        }

        # Legacy pairings_by_thread pools all pairings from the thread
        all_thread_pairs = []
        for _, _, pairs in posts_data:
            all_thread_pairs.extend(pairs)
        pairings_by_thread = {tid: all_thread_pairs}

        # Unconfirmed replays:
        # - 966598 [EuleME, Qusig] in post 11115284 (post opponent is "I Kuhu Pacoro")
        # - 969439 [EuleME, i kuhu pacoro] in post 11116878 (post opponent is "Hiharuduc")
        # - 969284 [Kern u_u, linamope] in post 11116878 (post opponent is "Hiharuduc")
        # - 970717 [7di caga tibe, linamope] in post 11124172 (post opponent is "Kern")
        unconfirmed = [
            {
                "replay_id": "966598",
                "post_id": "11115284",
                "thread_id": tid,
                "players": ["EuleME", "Qusig"],
            },
            {
                "replay_id": "969439",
                "post_id": "11116878",
                "thread_id": tid,
                "players": ["EuleME", "i kuhu pacoro"],
            },
            {
                "replay_id": "969284",
                "post_id": "11116878",
                "thread_id": tid,
                "players": ["Kern u_u", "linamope"],
            },
            {
                "replay_id": "970717",
                "post_id": "11124172",
                "thread_id": tid,
                "players": ["7di caga tibe", "linamope"],
            },
        ]

        # In legacy mode (post_pairings omitted), pooled opponents cause false suggestions
        legacy_res = suggest_alts(
            target=target,
            known_alts=[],
            unconfirmed=unconfirmed,
            posts_by_id=posts_by_id,
            pairings_by_thread=pairings_by_thread,
        )
        self.assertIn("euleme", legacy_res["weak"])
        self.assertIn("kernuu", legacy_res["weak"])
        self.assertIn("7dicagatibe", legacy_res["weak"])

        # In scoped mode, each replay only sees pairings from its own post (round_label=None)
        scoped_res = suggest_alts(
            target=target,
            known_alts=[],
            unconfirmed=unconfirmed,
            posts_by_id=posts_by_id,
            pairings_by_thread=pairings_by_thread,
            post_pairings=post_pairings,
        )
        self.assertNotIn("euleme", scoped_res["weak"])
        self.assertNotIn("euleme", scoped_res["strong"])
        self.assertNotIn("kernuu", scoped_res["weak"])
        self.assertNotIn("kernuu", scoped_res["strong"])
        self.assertNotIn("7dicagatibe", scoped_res["weak"])
        self.assertNotIn("7dicagatibe", scoped_res["strong"])
        self.assertEqual(len(scoped_res["strong"]), 0)
        self.assertEqual(len(scoped_res["weak"]), 0)

    def test_positive_control_same_post(self):
        """Positive control, same post: pairing and replay in the exact same post.

        One post holds pairing 'Embery vs Opp One' and replay [you ember, Opp One].
        'you ember' is still suggested as weak.
        """
        target = "Embery"
        post_id = "post-9901"
        pairing = (["Embery"], ["Opp One"], "Embery vs Opp One")

        posts_by_id = {
            post_id: {
                "post_id": post_id,
                "round_label": None,
                "thread_id": "100",
            }
        }
        post_pairings = [
            (post_id, None, [pairing], "100")
        ]
        unconfirmed = [
            {
                "replay_id": "rep-9901",
                "post_id": post_id,
                "thread_id": "100",
                "players": ["you ember", "Opp One"],
            }
        ]

        res = suggest_alts(
            target=target,
            known_alts=[],
            unconfirmed=unconfirmed,
            posts_by_id=posts_by_id,
            pairings_by_thread={"100": [pairing]},
            post_pairings=post_pairings,
        )
        self.assertIn("youember", res["weak"])
        self.assertEqual(res["weak"]["youember"]["candidate"], "you ember")
        self.assertEqual(res["weak"]["youember"]["confidence"], "weak")

    def test_positive_control_same_round_label_thread_3790745_shape(self):
        """Positive control, same round label (shape of thread 3790745).

        Pairing 'Embery vs Opp One' in host post-11183578 (round_label 'Week 3'),
        replay smogtours-gen9ou-988882 [you ember, Opp One] in player post-11186749 (round_label 'Week 3').
        'you ember' is still suggested as weak.
        """
        target = "Embery"
        tid = "3790745"
        pairing_pid = "11183578"
        replay_pid = "11186749"
        pairing = (["Embery"], ["Opp One"], "Embery vs Opp One")

        posts_by_id = {
            pairing_pid: {
                "post_id": pairing_pid,
                "thread_id": tid,
                "round_label": "Week 3",
            },
            replay_pid: {
                "post_id": replay_pid,
                "thread_id": tid,
                "round_label": "Week 3",
            },
        }

        post_pairings = [
            (pairing_pid, "Week 3", [pairing], tid),
            (replay_pid, "Week 3", [], tid),
        ]

        unconfirmed = [
            {
                "replay_id": "smogtours-gen9ou-988882",
                "post_id": replay_pid,
                "thread_id": tid,
                "players": ["you ember", "Opp One"],
            }
        ]

        res = suggest_alts(
            target=target,
            known_alts=[],
            unconfirmed=unconfirmed,
            posts_by_id=posts_by_id,
            pairings_by_thread={tid: [pairing]},
            post_pairings=post_pairings,
        )
        self.assertIn("youember", res["weak"])
        self.assertEqual(res["weak"]["youember"]["candidate"], "you ember")
        self.assertEqual(res["weak"]["youember"]["confidence"], "weak")

    def test_negative_different_round_label(self):
        """Negative: pairing in 'Week 2' post, replay in 'Week 3' post, different posts.

        Cross-round pairings must not match. Expect NO suggestion.
        """
        target = "Embery"
        tid = "3790745"
        pairing_pid = "post-w2"
        replay_pid = "post-w3"
        pairing = (["Embery"], ["Opp One"], "Embery vs Opp One")

        posts_by_id = {
            pairing_pid: {
                "post_id": pairing_pid,
                "thread_id": tid,
                "round_label": "Week 2",
            },
            replay_pid: {
                "post_id": replay_pid,
                "thread_id": tid,
                "round_label": "Week 3",
            },
        }

        post_pairings = [
            (pairing_pid, "Week 2", [pairing], tid),
            (replay_pid, "Week 3", [], tid),
        ]

        unconfirmed = [
            {
                "replay_id": "rep-w3-001",
                "post_id": replay_pid,
                "thread_id": tid,
                "players": ["you ember", "Opp One"],
            }
        ]

        res = suggest_alts(
            target=target,
            known_alts=[],
            unconfirmed=unconfirmed,
            posts_by_id=posts_by_id,
            pairings_by_thread={tid: [pairing]},
            post_pairings=post_pairings,
        )
        self.assertNotIn("youember", res["weak"])
        self.assertNotIn("youember", res["strong"])
        self.assertEqual(len(res["weak"]), 0)
        self.assertEqual(len(res["strong"]), 0)

    def test_subset_property(self):
        """Subset test: across all fixtures, scoped results are a subset of legacy results."""
        scenarios = [
            # Scenario 1: Same post
            (
                "Embery",
                [{"replay_id": "r1", "post_id": "p1", "thread_id": "t1", "players": ["you ember", "Opp1"]}],
                {"p1": {"post_id": "p1", "thread_id": "t1", "round_label": "Week 1"}},
                {"t1": [(["Embery"], ["Opp1"], "Embery vs Opp1")]},
                [{"post_id": "p1", "round_label": "Week 1", "thread_id": "t1", "pairs": [(["Embery"], ["Opp1"], "Embery vs Opp1")]}],
            ),
            # Scenario 2: Same round label across posts
            (
                "Embery",
                [{"replay_id": "r2", "post_id": "p2", "thread_id": "t1", "players": ["you ember", "Opp1"]}],
                {
                    "p1": {"post_id": "p1", "thread_id": "t1", "round_label": "Week 3"},
                    "p2": {"post_id": "p2", "thread_id": "t1", "round_label": "Week 3"},
                },
                {"t1": [(["Embery"], ["Opp1"], "Embery vs Opp1")]},
                [
                    {"post_id": "p1", "round_label": "Week 3", "thread_id": "t1", "pairs": [(["Embery"], ["Opp1"], "Embery vs Opp1")]},
                    {"post_id": "p2", "round_label": "Week 3", "thread_id": "t1", "pairs": []},
                ],
            ),
            # Scenario 3: Different round labels
            (
                "Embery",
                [{"replay_id": "r3", "post_id": "p2", "thread_id": "t1", "players": ["you ember", "Opp1"]}],
                {
                    "p1": {"post_id": "p1", "thread_id": "t1", "round_label": "Week 2"},
                    "p2": {"post_id": "p2", "thread_id": "t1", "round_label": "Week 3"},
                },
                {"t1": [(["Embery"], ["Opp1"], "Embery vs Opp1")]},
                [
                    {"post_id": "p1", "round_label": "Week 2", "thread_id": "t1", "pairs": [(["Embery"], ["Opp1"], "Embery vs Opp1")]},
                    {"post_id": "p2", "round_label": "Week 3", "thread_id": "t1", "pairs": []},
                ],
            ),
            # Scenario 4: Thread 3786613 shape
            (
                "sapling",
                [
                    {"replay_id": "966598", "post_id": "11115284", "thread_id": "3786613", "players": ["EuleME", "Qusig"]},
                    {"replay_id": "969439", "post_id": "11116878", "thread_id": "3786613", "players": ["EuleME", "i kuhu pacoro"]},
                    {"replay_id": "969284", "post_id": "11116878", "thread_id": "3786613", "players": ["Kern u_u", "linamope"]},
                    {"replay_id": "970717", "post_id": "11124172", "thread_id": "3786613", "players": ["7di caga tibe", "linamope"]},
                ],
                {
                    "11115284": {"post_id": "11115284", "thread_id": "3786613", "round_label": None},
                    "11116878": {"post_id": "11116878", "thread_id": "3786613", "round_label": None},
                    "11124172": {"post_id": "11124172", "thread_id": "3786613", "round_label": None},
                },
                {
                    "3786613": [
                        (["I Kuhu Pacoro"], ["sapling"], "I Kuhu Pacoro vs sapling"),
                        (["sapling"], ["Hiharuduc"], "sapling vs Hiharuduc"),
                        (["sapling"], ["Kern"], "sapling vs Kern"),
                        (["sapling"], ["linamope"], "sapling vs linamope"),
                        (["QUSIG"], ["sapling"], "QUSIG vs sapling"),
                    ]
                },
                [
                    {"post_id": "11115284", "round_label": None, "thread_id": "3786613", "pairs": [(["I Kuhu Pacoro"], ["sapling"], "I Kuhu Pacoro vs sapling")]},
                    {"post_id": "11116878", "round_label": None, "thread_id": "3786613", "pairs": [(["sapling"], ["Hiharuduc"], "sapling vs Hiharuduc")]},
                    {"post_id": "11124172", "round_label": None, "thread_id": "3786613", "pairs": [(["sapling"], ["Kern"], "sapling vs Kern")]},
                ],
            ),
        ]

        for target, unconfirmed, posts_by_id, pairings_by_thread, post_pairings in scenarios:
            legacy_res = suggest_alts(
                target=target,
                known_alts=[],
                unconfirmed=unconfirmed,
                posts_by_id=posts_by_id,
                pairings_by_thread=pairings_by_thread,
            )
            scoped_res = suggest_alts(
                target=target,
                known_alts=[],
                unconfirmed=unconfirmed,
                posts_by_id=posts_by_id,
                pairings_by_thread=pairings_by_thread,
                post_pairings=post_pairings,
            )

            legacy_strong = set(legacy_res.get("strong", {}).keys())
            legacy_weak = set(legacy_res.get("weak", {}).keys())
            scoped_strong = set(scoped_res.get("strong", {}).keys())
            scoped_weak = set(scoped_res.get("weak", {}).keys())

            self.assertTrue(
                scoped_strong.issubset(legacy_strong),
                f"Scoped strong {scoped_strong} is not subset of legacy strong {legacy_strong}",
            )
            self.assertTrue(
                scoped_weak.issubset(legacy_weak),
                f"Scoped weak {scoped_weak} is not subset of legacy weak {legacy_weak}",
            )
            self.assertEqual(scoped_strong - legacy_strong, set())
            self.assertEqual(scoped_weak - legacy_weak, set())


if __name__ == "__main__":
    unittest.main()
