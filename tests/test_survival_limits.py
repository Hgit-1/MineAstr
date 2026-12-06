"""Tests for the scheduler budget table.

The diagnostic's rule for this file: never assert "constant equals literal".
What matters is which budgets may move, that they stay inside their bands, and
that a wider budget never produces a worse result than a narrower one.
"""
import importlib
import os
from pathlib import Path
import sys
import types
import unittest

import survival_limits
from survival_limits import (
    BANDS,
    SAFETY_FLOOR,
    WORK_BUDGET,
    SurvivalLimits,
    default_limits,
    survey_counts_as_new_cell,
)

# The planner uses relative imports (`from . import survival_tables`), so it is
# only importable as part of a package, exactly like tests/test_survival.py.
_package = types.ModuleType("mineastr_limits_test")
_package.__path__ = [str(Path(__file__).resolve().parents[1])]
sys.modules[_package.__name__] = _package
survival_planner = importlib.import_module(f"{_package.__name__}.survival_planner")
_graph = importlib.import_module(f"{_package.__name__}.task_graph")
fields = _graph.fields


class BudgetTableTests(unittest.TestCase):
    def test_every_work_budget_is_a_positive_integer_inside_its_band(self):
        for name, default in WORK_BUDGET.items():
            with self.subTest(name=name):
                self.assertIsInstance(default, int)
                self.assertGreater(default, 0)
                low, high = BANDS[name]
                self.assertGreaterEqual(default, low)
                self.assertLessEqual(default, high)

    def test_the_safety_floor_is_not_a_tunable_budget(self):
        self.assertEqual(set(SAFETY_FLOOR), {"MAX_UNPRODUCTIVE"})
        for name in SAFETY_FLOOR:
            self.assertNotIn(name, WORK_BUDGET,
                             "a safety floor must not be overridable")

    def test_the_two_limits_that_made_iron_unreachable_now_cover_the_descent(self):
        # 4 blocks per shaft x 1 shaft is arithmetically short of y~70 -> y<=48.
        # These two numbers are the ones the diagnostic called out; assert the
        # *product* is enough rather than either literal.
        limits = default_limits()
        reach = limits.MAX_RELOCATIONS * 20  # a conservative blocks-per-shaft
        self.assertGreater(reach, 32, "the relocation budget alone must span the stone band")
        self.assertGreater(limits.MAX_RELOCATIONS, 2,
                           "two relocations was the half of the bug that capped depth")


class EnvironmentOverrideTests(unittest.TestCase):
    def setUp(self):
        self._saved = {key: os.environ.get(key) for key in os.environ if key.startswith("MINEASTR_SURVIVAL_")}
        for key in list(self._saved):
            os.environ.pop(key, None)

    def tearDown(self):
        for key in [key for key in os.environ if key.startswith("MINEASTR_SURVIVAL_")]:
            os.environ.pop(key, None)
        os.environ.update({k: v for k, v in self._saved.items() if v is not None})

    def test_an_override_is_read_and_clamped_into_the_band(self):
        os.environ["MINEASTR_SURVIVAL_MAX_RELOCATIONS"] = "12"
        self.assertEqual(SurvivalLimits().MAX_RELOCATIONS, 12)
        os.environ["MINEASTR_SURVIVAL_MAX_RELOCATIONS"] = "1"
        self.assertEqual(SurvivalLimits().MAX_RELOCATIONS, BANDS["MAX_RELOCATIONS"][0])
        os.environ["MINEASTR_SURVIVAL_MAX_RELOCATIONS"] = "99999"
        self.assertEqual(SurvivalLimits().MAX_RELOCATIONS, BANDS["MAX_RELOCATIONS"][1])

    def test_an_unusable_override_falls_back_to_the_default(self):
        for value in ("", "abc", "3.5", None):
            with self.subTest(value=value):
                if value is None:
                    os.environ.pop("MINEASTR_SURVIVAL_MAX_SURVEYS", None)
                else:
                    os.environ["MINEASTR_SURVIVAL_MAX_SURVEYS"] = value
                self.assertEqual(SurvivalLimits().MAX_SURVEYS,
                                 survival_limits.MAX_SURVEYS_DEFAULT)

    def test_an_explicit_override_wins_over_the_environment(self):
        os.environ["MINEASTR_SURVIVAL_MAX_SURVEYS"] = "9"
        self.assertEqual(SurvivalLimits(MAX_SURVEYS=17).MAX_SURVEYS, 17)

    def test_a_unknown_key_is_ignored_rather_than_creating_a_threshold(self):
        limits = SurvivalLimits(STAIR_DEPTH_LIMIT=99, NOPE=1)
        self.assertFalse(hasattr(limits, "STAIR_DEPTH_LIMIT"))
        self.assertFalse(hasattr(limits, "NOPE"))


class OrderingMatrixTests(unittest.TestCase):
    def test_a_wider_budget_never_reaches_less_far(self):
        # Configuration matrix: assert the ordering, never an equality. A larger
        # budget must be at least as permissive as a smaller one.
        narrow = SurvivalLimits(MAX_RELOCATIONS=2, MAX_SURVEYS=4, MAX_REPLANS=16)
        wide = SurvivalLimits(MAX_RELOCATIONS=8, MAX_SURVEYS=64, MAX_REPLANS=512)
        for name in ("MAX_RELOCATIONS", "MAX_SURVEYS", "MAX_REPLANS"):
            with self.subTest(name=name):
                self.assertGreaterEqual(getattr(wide, name), getattr(narrow, name))

    def test_a_derived_copy_is_independent(self):
        base = SurvivalLimits(MAX_SURVEYS=12)
        derived = base.with_(MAX_SURVEYS=40)
        self.assertEqual(base.MAX_SURVEYS, 12, "the original snapshot must not move")
        self.assertEqual(derived.MAX_SURVEYS, 40)
        self.assertEqual(derived.as_dict()["MAX_RELOCATIONS"], base.MAX_RELOCATIONS)


class BarrenSurveyBudgetTests(unittest.TestCase):
    def test_a_wandering_search_has_a_monotonic_budget(self):
        """Round 62: 237 wood surveys in 660 s never tripped the survey budget.

        ``MAX_SURVEYS`` resets whenever a survey enters a new 4x4x4 cell, so a Bot
        that keeps walking earns its budget back forever. The second, monotonic
        counter is what actually bounds a barren search, so it must exist, be
        tunable, and be generous enough not to strangle a real exploration but
        tight enough to end before the wall clock.
        """
        limits = default_limits()
        self.assertGreater(limits.MAX_BARREN_SURVEYS, 0)
        self.assertIn("MAX_BARREN_SURVEYS", WORK_BUDGET)
        self.assertIn("MAX_BARREN_SURVEYS", BANDS)
        self.assertLess(limits.MAX_BARREN_SURVEYS, 512,
                        "an unbounded counter would never stop a wandering survey")
        # A run that keeps moving still never resets the barren counter: that is
        # the whole point, and it is why it is separate from MAX_SURVEYS.
        self.assertGreaterEqual(limits.MAX_BARREN_SURVEYS, limits.MAX_SURVEYS // 2,
                                "the barren budget must not be the binding limit for normal play")

    def test_the_barren_budget_can_be_widened_but_not_disabled(self):
        widened = SurvivalLimits(MAX_BARREN_SURVEYS=80)
        self.assertEqual(widened.MAX_BARREN_SURVEYS, 80)
        clamped = SurvivalLimits(MAX_BARREN_SURVEYS=100000)
        low, high = BANDS["MAX_BARREN_SURVEYS"]
        self.assertLessEqual(clamped.MAX_BARREN_SURVEYS, high)


class SurveyCellTests(unittest.TestCase):
    def test_a_survey_only_counts_again_when_it_left_the_cell(self):
        origin = {"x": 10, "y": 64, "z": 10}
        same_cell = {"x": 11, "y": 65, "z": 11}
        next_cell = {"x": 14, "y": 64, "z": 10}
        self.assertTrue(survey_counts_as_new_cell(None, origin), "the first survey is new ground")
        self.assertFalse(survey_counts_as_new_cell(origin, same_cell),
                         "standing still must not refresh the budget")
        self.assertTrue(survey_counts_as_new_cell(origin, next_cell))

    def test_a_malformed_position_never_counts_as_progress(self):
        # Refreshing the budget on unreadable coordinates would let a broken
        # receipt loop forever; treat it as "no movement".
        for bad in (None, {}, {"x": None, "y": 1, "z": 1}, {"x": "a", "y": 1, "z": 1}):
            with self.subTest(bad=bad):
                self.assertFalse(survey_counts_as_new_cell({"x": 0, "y": 0, "z": 0}, bad))


if __name__ == "__main__":
    unittest.main()


class ExploreLegBudgetTest(unittest.TestCase):
    """The measured reason the survey node was widened.

    Baseline from `ml/dataset/dataset.json` (364 real `survey_terrain`
    dispatches, 25 rounds): median 7.7 blocks of displacement, p90 12.9,
    maximum 14.5 and no survey above 16. The leg budget is a WORK BUDGET, so it
    may be widened; the safety floor may not.
    """

    def test_leg_and_seconds_are_registered_work_budgets(self):
        for name in ("EXPLORE_LEG_BLOCKS", "SURVEY_SECONDS"):
            self.assertIn(name, survival_limits.WORK_BUDGET)
            self.assertIn(name, survival_limits.BANDS)
            self.assertNotIn(name, survival_limits.SAFETY_FLOOR)

    def test_defaults_exceed_the_measured_leg(self):
        limits = survival_limits.default_limits()
        # Widest measured survey was 14.5 blocks; the new leg must beat it.
        self.assertGreater(limits.EXPLORE_LEG_BLOCKS, 15)
        # The old node budget was a flat 60 s for a 3-7 s ask. It stays at 60
        # because the mod-side leg length is what makes a survey longer.
        self.assertGreaterEqual(limits.SURVEY_SECONDS, 60)

    def test_band_refuses_an_unusable_override(self):
        low = survival_limits.SurvivalLimits(EXPLORE_LEG_BLOCKS=1, SURVEY_SECONDS=1)
        self.assertEqual(low.EXPLORE_LEG_BLOCKS, 8)
        self.assertEqual(low.SURVEY_SECONDS, 15)
        high = survival_limits.SurvivalLimits(EXPLORE_LEG_BLOCKS=4096, SURVEY_SECONDS=9000)
        self.assertEqual(high.EXPLORE_LEG_BLOCKS, 48)
        self.assertEqual(high.SURVEY_SECONDS, 300)

    def test_widening_the_leg_leaves_every_other_budget_alone(self):
        wide = survival_limits.default_limits().with_(EXPLORE_LEG_BLOCKS=48, SURVEY_SECONDS=300)
        self.assertEqual(wide.EXPLORE_LEG_BLOCKS, 48)
        self.assertEqual(wide.SURVEY_SECONDS, 300)
        narrow = survival_limits.default_limits()
        for name in survival_limits.WORK_BUDGET:
            if name in {"EXPLORE_LEG_BLOCKS", "SURVEY_SECONDS"}:
                continue
            self.assertEqual(getattr(wide, name), getattr(narrow, name))
        # The safety floor is a separate table and is not part of this patch.
        self.assertEqual(set(survival_limits.SAFETY_FLOOR), {"MAX_UNPRODUCTIVE"})


class SurveyNodeBudgetTest(unittest.TestCase):
    """The planner's survey node reads the runner's snapshot, not a literal."""

    def test_survey_node_uses_the_limits_snapshot(self):
        node = survival_planner.survey("wood", {}, seek="wood",
                                       limits=survival_limits.SurvivalLimits(SURVEY_SECONDS=180))
        self.assertEqual(node["budget"]["seconds"], 180)
        self.assertTrue(node.get("survey"))

    def test_survey_node_falls_back_to_the_documented_default(self):
        node = survival_planner.survey("wood", {}, seek="wood")
        self.assertEqual(node["budget"]["seconds"], survival_limits.SURVEY_SECONDS_DEFAULT)

    def test_survey_node_keeps_its_seek_and_never_widens_permissions(self):
        node = survival_planner.survey("wood", {}, seek="stone")
        action = node["actions"][0]
        self.assertEqual(action, {"op": "explore", "seek": "stone"})
        # A widened clock must not add fields the action validator rejects.
        fields(action, {"op", "seek"})
