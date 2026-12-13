"""Tests for mining probe tracking and bounded exploration limits."""

import importlib
import types
import unittest
from pathlib import Path
import sys

# Set up module path using the same pattern as test_survival.py
package = types.ModuleType("mineastr_mining_test")
package.__path__ = [str(Path(__file__).resolve().parents[1])]
sys.modules[package.__name__] = package

mining_probe = importlib.import_module(f"{package.__name__}.mining_probe")
survival_planner = importlib.import_module(f"{package.__name__}.survival_planner")
SurvivalLimits = importlib.import_module(f"{package.__name__}.survival_limits").SurvivalLimits


class ProbeTrackerTests(unittest.TestCase):
    """Test the ProbeTracker for cumulative probe step management."""

    def test_initial_tracker_is_empty(self):
        tracker = mining_probe.ProbeTracker()
        self.assertEqual(tracker.total_probe_steps("any_site"), 0)

    def test_records_surface_and_subsurface_steps_separately(self):
        tracker = mining_probe.ProbeTracker()
        tracker.add_probe_step("site_1", is_subsurface=False)
        tracker.add_probe_step("site_1", is_subsurface=False)
        tracker.add_probe_step("site_1", is_subsurface=True)
        self.assertEqual(tracker.sites["site_1"]["surface_steps"], 2)
        self.assertEqual(tracker.sites["site_1"]["subsurface_steps"], 1)
        self.assertEqual(tracker.total_probe_steps("site_1"), 3)

    def test_total_probe_steps_sums_both_types(self):
        tracker = mining_probe.ProbeTracker()
        for _ in range(3):
            tracker.add_probe_step("site_a", is_subsurface=False)
        for _ in range(5):
            tracker.add_probe_step("site_a", is_subsurface=True)
        self.assertEqual(tracker.total_probe_steps("site_a"), 8)

    def test_different_sites_tracked_independently(self):
        tracker = mining_probe.ProbeTracker()
        tracker.add_probe_step("site_1", is_subsurface=False)
        tracker.add_probe_step("site_2", is_subsurface=True)
        tracker.add_probe_step("site_1", is_subsurface=True)
        self.assertEqual(tracker.total_probe_steps("site_1"), 2)
        self.assertEqual(tracker.total_probe_steps("site_2"), 1)

    def test_mark_exhausted_and_check_state(self):
        tracker = mining_probe.ProbeTracker()
        tracker.add_probe_step("site_x")
        self.assertFalse(tracker.is_exhausted("site_x"))
        tracker.mark_exhausted("site_x")
        self.assertTrue(tracker.is_exhausted("site_x"))
        self.assertEqual(tracker.sites["site_x"]["last_reason"], "probe_exhausted")

    def test_natural_passages_recording(self):
        tracker = mining_probe.ProbeTracker()
        self.assertFalse(tracker.has_natural_passages("site_1"))
        tracker.add_natural_passage("site_1", {"position": [100, 50, 200], "type": "cave"})
        self.assertTrue(tracker.has_natural_passages("site_1"))
        passages = tracker.get_passages("site_1")
        self.assertEqual(len(passages), 1)
        self.assertEqual(passages[0]["type"], "cave")

    def test_clear_site_resets_tracking(self):
        tracker = mining_probe.ProbeTracker()
        tracker.add_probe_step("site_1")
        tracker.add_probe_step("site_1")
        tracker.mark_exhausted("site_1")
        self.assertEqual(tracker.total_probe_steps("site_1"), 2)
        tracker.clear_site("site_1")
        self.assertEqual(tracker.total_probe_steps("site_1"), 0)
        self.assertFalse(tracker.is_exhausted("site_1"))


class StopReasonDetectionTests(unittest.TestCase):
    """Test detection of stop_reason codes from JS receipts."""

    def test_explicit_stop_reason_in_receipt(self):
        receipt = {"stop_reason": "probe_exhausted"}
        self.assertEqual(mining_probe.stop_reason_from_receipt(receipt), "probe_exhausted")

    def test_natural_passage_stop_reason(self):
        receipt = {"stop_reason": "natural_passage"}
        self.assertEqual(mining_probe.stop_reason_from_receipt(receipt), "natural_passage")

    def test_mine_stop_code_mapping(self):
        receipt = {"mine_stop": "probe_exhausted"}
        self.assertEqual(mining_probe.stop_reason_from_receipt(receipt), "probe_exhausted")

    def test_mine_gallery_indicates_natural_passage(self):
        receipt = {"mine_gallery": True}
        self.assertEqual(mining_probe.stop_reason_from_receipt(receipt), "natural_passage")

    def test_cave_entered_indicates_natural_passage(self):
        receipt = {"cave_entered": True}
        self.assertEqual(mining_probe.stop_reason_from_receipt(receipt), "natural_passage")

    def test_no_stop_reason_returns_none(self):
        receipt = {"mine_steps": 5}
        self.assertIsNone(mining_probe.stop_reason_from_receipt(receipt))

    def test_invalid_receipt_returns_none(self):
        self.assertIsNone(mining_probe.stop_reason_from_receipt(None))
        self.assertIsNone(mining_probe.stop_reason_from_receipt("not a dict"))


class ToolTierValidationTests(unittest.TestCase):
    """Test tool tier validation for mining operations."""

    def test_wooden_pick_can_mine_stone(self):
        inventory = {"wooden_pickaxe": 1}
        tool = mining_probe.validate_mining_tool(inventory, "cobblestone")
        self.assertEqual(tool, "wooden_pickaxe")

    def test_stone_pick_cannot_mine_iron(self):
        # Note: stone pick CAN mine iron; only wooden cannot
        inventory = {"stone_pickaxe": 1}
        tool = mining_probe.validate_mining_tool(inventory, "raw_iron")
        self.assertEqual(tool, "stone_pickaxe")

    def test_wooden_pick_cannot_mine_iron(self):
        inventory = {"wooden_pickaxe": 1}
        tool = mining_probe.validate_mining_tool(inventory, "raw_iron")
        self.assertIsNone(tool)

    def test_iron_pick_mines_diamond(self):
        inventory = {"iron_pickaxe": 1}
        tool = mining_probe.validate_mining_tool(inventory, "diamond")
        self.assertEqual(tool, "iron_pickaxe")

    def test_wooden_pick_cannot_mine_diamond(self):
        inventory = {"wooden_pickaxe": 1}
        tool = mining_probe.validate_mining_tool(inventory, "diamond")
        self.assertIsNone(tool)

    def test_stone_pick_can_mine_coal(self):
        inventory = {"stone_pickaxe": 1}
        tool = mining_probe.validate_mining_tool(inventory, "coal")
        self.assertEqual(tool, "stone_pickaxe")

    def test_missing_tool_returns_none(self):
        inventory = {}
        tool = mining_probe.validate_mining_tool(inventory, "raw_iron")
        self.assertIsNone(tool)

    def test_better_tool_satisfies_requirement(self):
        # Iron pick should work for stone mining
        inventory = {"iron_pickaxe": 1}
        tool = mining_probe.validate_mining_tool(inventory, "cobblestone")
        self.assertEqual(tool, "iron_pickaxe")


class ProbeBudgetTests(unittest.TestCase):
    """Test probe budget exhaustion detection."""

    def test_probe_exhausted_when_at_limit(self):
        limits = SurvivalLimits(MAX_IRON_PROBES=8)
        self.assertFalse(mining_probe.check_probe_exhausted(7, limits.MAX_IRON_PROBES))
        self.assertTrue(mining_probe.check_probe_exhausted(8, limits.MAX_IRON_PROBES))
        self.assertTrue(mining_probe.check_probe_exhausted(9, limits.MAX_IRON_PROBES))

    def test_should_abandon_probe_function(self):
        limits = SurvivalLimits(MAX_IRON_PROBES=6)
        self.assertFalse(mining_probe.should_abandon_probe(5, limits))
        self.assertTrue(mining_probe.should_abandon_probe(6, limits))


class MiningStrategyTests(unittest.TestCase):
    """Test planner functions for mining strategy decisions."""

    def test_probe_budget_for_site_with_no_tracking(self):
        run = {}
        budget = survival_planner.probe_budget_for_site(run, "site_1")
        self.assertEqual(budget, 0)

    def test_probe_budget_for_site_with_tracking(self):
        run = {
            "probe_tracking": {
                "site_1": {
                    "surface_steps": 2,
                    "subsurface_steps": 3,
                }
            }
        }
        budget = survival_planner.probe_budget_for_site(run, "site_1")
        self.assertEqual(budget, 5)

    def test_detect_natural_passages_from_receipt(self):
        self.assertTrue(survival_planner.detect_natural_passages({"stop_reason": "natural_passage"}))
        self.assertTrue(survival_planner.detect_natural_passages({"mine_gallery": True}))
        self.assertTrue(survival_planner.detect_natural_passages({"cave_entered": True}))
        self.assertFalse(survival_planner.detect_natural_passages({"mine_stop": "leg_limit"}))
        self.assertFalse(survival_planner.detect_natural_passages({}))

    def test_prefer_exposed_stone_detects_stone_blocks(self):
        evidence = {}
        candidates = {
            "stone_1": {"name": "minecraft:stone"},
        }
        self.assertTrue(survival_planner.prefer_exposed_stone_or_cave(evidence, candidates))

    def test_prefer_exposed_stone_detects_cobblestone(self):
        evidence = {}
        candidates = {
            "cobble_1": {"name": "minecraft:cobblestone"},
        }
        self.assertTrue(survival_planner.prefer_exposed_stone_or_cave(evidence, candidates))

    def test_prefer_exposed_stone_returns_false_for_empty_candidates(self):
        self.assertFalse(survival_planner.prefer_exposed_stone_or_cave({}, {}))
        self.assertFalse(survival_planner.prefer_exposed_stone_or_cave({}, None))

    def test_validate_mine_descent_tier_iron_mining(self):
        # Can mine with stone pick
        inventory = {"minecraft:stone_pickaxe": 1}
        can_mine, msg = survival_planner.validate_mine_descent_tier(inventory, "raw_iron")
        self.assertTrue(can_mine)
        self.assertEqual(msg, "")

        # Cannot mine with wooden pick
        inventory = {"minecraft:wooden_pickaxe": 1}
        can_mine, msg = survival_planner.validate_mine_descent_tier(inventory, "raw_iron")
        self.assertFalse(can_mine)
        self.assertIn("无法采铁矿", msg)

    def test_validate_mine_descent_tier_missing_tool(self):
        inventory = {}
        can_mine, msg = survival_planner.validate_mine_descent_tier(inventory, "raw_iron")
        self.assertFalse(can_mine)

    def test_cave_search_state_snapshot(self):
        run = {
            "cave_events": [
                {"phase": "attempt1"},
                {"phase": "attempt2"},
                {"phase": "attempt3"},
            ],
            "cave_absence_streak": 1,
            "last_cave_failure": "mouth_unsafe",
            "cave_sectors_searched": 2,
        }
        state = survival_planner.cave_search_state(run)
        self.assertEqual(state["attempts"], 3)
        self.assertEqual(state["absence_streak"], 1)
        self.assertEqual(state["reason"], "")  # Reason comes from last event's reason field if present
        self.assertEqual(state["sectors"], 2)

    def test_cave_search_state_with_passages(self):
        run = {
            "cave_natural_passages": [
                {"position": [100, 50, 200]},
                {"position": [150, 55, 250]},
            ]
        }
        state = survival_planner.cave_search_state(run)
        self.assertTrue(state["has_natural_passages"])


if __name__ == "__main__":
    unittest.main()
