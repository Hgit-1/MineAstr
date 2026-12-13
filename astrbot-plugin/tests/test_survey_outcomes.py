"""Check the survey training labels and split boundary."""
from __future__ import annotations

import unittest
from ml import train_survey_outcomes as trainer


def row(seed, outcome="reachable_resource", seek="wood"):
    return trainer.event_to_example(seed, {
        "type": "survey_attempt", "version": 1, "seek": seek, "outcome": outcome,
        "start": [14, 63, -3], "end": [17, 63, -3], "elapsed_ms": 1700, "selected": 1,
        "choices": [{"point": [0, 20, 0], "score": 100},
                    {"point": [18, 60, -3], "score": 40, "visited": True}],
    })


class SurveyOutcomeTests(unittest.TestCase):
    def test_only_executed_choice_and_pre_move_features(self):
        sample = row(123)
        self.assertEqual(sample.features, (0.25, -0.25, 0.4, 1, 0, 0, 1, 0, 0, 0))
        self.assertEqual(sample.seconds, 1.7)
        self.assertTrue(sample.label)
        self.assertIsNone(row(123, "interrupted"))
        self.assertFalse(row(123, "landed").label)

    def test_repeated_seeds_do_not_create_new_folds(self):
        rows = [row(seed, outcome) for seed in (42, 42, 80)
                for outcome in ("landed", "reachable_resource")]
        self.assertIsNone(trainer.summarize(rows)["pooled"])
        report = trainer.summarize([*rows, row(900, "unsafe_landing", "iron_ore")])
        self.assertEqual([fold["attempts"] for fold in report["held_out"]], [4, 2, 1])
        self.assertEqual(report["pooled"]["scored"], 7)
        self.assertEqual(report["by_seek"]["iron_ore"], {"unsafe_landing": 1})


if __name__ == "__main__":
    unittest.main()
