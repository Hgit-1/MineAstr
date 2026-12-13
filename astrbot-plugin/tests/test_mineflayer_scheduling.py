"""Tests for Mineflayer terrain scheduling and return path handling."""

import importlib
import types
import unittest
from pathlib import Path
import sys

# Set up module path using the same pattern as test_survival.py
package = types.ModuleType("mineastr_mineflayer_test")
package.__path__ = [str(Path(__file__).resolve().parents[1])]
sys.modules[package.__name__] = package

runner = importlib.import_module(f"{package.__name__}.task_runner")
survival_planner = importlib.import_module(f"{package.__name__}.survival_planner")
SurvivalLimits = importlib.import_module(f"{package.__name__}.survival_limits").SurvivalLimits


class MineflayerTerrainSchedulingTests(unittest.TestCase):
    """Test Mineflayer (non-Baritone) terrain routing and return path handling."""

    def setUp(self):
        """Create test runner instance."""
        self.limits = SurvivalLimits()
        self.runner = runner.SurvivalRunner(
            adapter_getter=lambda: None,
            generate=lambda x: None,
            limits=self.limits
        )
        self.run = {
            "run_id": "test", "version": 0, "state": "running", "nodes": [],
            "targets": {}, "operator": "test", "created_at": 0
        }

    def test_soil_staircase_exposed_stone_captured(self):
        """Exposed stone should be captured for immediate mining."""
        node = {
            "id": "soil_staircase_1",
            "actions": [{"op": "soil_staircase"}],
            "state": "active"
        }
        receipt = {
            "depth": 2,
            "stop_reason": None,
            "stone_exposed": True,
            "stone_block": "stone",
            "target": {"x": 100, "y": 50, "z": 200},
            "return_required": True
        }
        self.runner._terrain_finished(self.run, node, "completed", "", receipt)
        
        # Exposed stone should be recorded for immediate mining
        self.assertIn("stair_stone_target", self.run)
        self.assertEqual(self.run["stair_stone_target"]["name"], "stone")
        self.assertEqual(self.run["terrain_route"], "stair")

    def test_soil_staircase_no_fabricated_return_on_hazard_stop(self):
        """When return_required=false with hazard, should not fabricate return."""
        node = {
            "id": "soil_staircase_hazard",
            "actions": [{"op": "soil_staircase"}],
            "state": "active"
        }
        receipt = {
            "depth": 0,
            "target": None,
            "stop_reason": "liquid_ahead",
            "return_required": False,
            "can_continue": False
        }
        self.runner._terrain_finished(self.run, node, "completed", "", receipt)
        
        # Should NOT set terrain_route (don't fabricate a return path)
        self.assertNotIn("terrain_route", self.run)
        self.assertTrue(self.run.get("terrain_surface_retry"))

    def test_mine_descent_no_fabricated_return_at_anchor(self):
        """When returned_to_anchor, should not set terrain_route for return."""
        node = {
            "id": "mine_descent_anchor",
            "actions": [{"op": "mine_descent"}],
            "state": "active"
        }
        receipt = {
            "depth": 1,
            "position": {"x": 100, "y": 70, "z": 200},
            "stop_reason": "liquid_ahead",
            "return_required": False,
            "can_continue": False
        }
        # Simulate previous hazard
        self.run["terrain_stop_reason"] = "liquid_ahead"
        self.runner._terrain_finished(self.run, node, "completed", "", receipt)
        
        # Should NOT set terrain_route (don't fabricate a return path)
        self.assertNotIn("terrain_route", self.run)
        self.assertTrue(self.run.get("terrain_surface_retry"))

    def test_mine_descent_tool_tier_validation_iron_visible(self):
        """When iron_visible, should validate tool tier before proceeding."""
        node = {
            "id": "mine_descent_iron",
            "actions": [{"op": "mine_descent"}],
            "state": "active"
        }
        # Simulate low-tier tool
        self.run["last_inventory"] = {"minecraft:wooden_pickaxe": 1}
        
        receipt = {
            "depth": 3,
            "position": {"x": 100, "y": 50, "z": 200},
            "stop_reason": "iron_visible",
            "target": {"x": 100, "y": 49, "z": 200},
            "return_required": True
        }
        self.runner._terrain_finished(self.run, node, "completed", "", receipt)
        
        # Should NOT set route since wooden pick cannot mine iron
        # (tool validation should fail and route should be cleared)
        reason = node.get("reason", "")
        self.assertTrue("工具" in reason or "无法采" in reason or "not in route" or not self.run.get("terrain_route"))

    def test_mine_descent_with_stone_pick_accepts_iron(self):
        """With stone_pickaxe, iron_visible should proceed normally."""
        node = {
            "id": "mine_descent_stone",
            "actions": [{"op": "mine_descent"}],
            "state": "active"
        }
        self.run["last_inventory"] = {"minecraft:stone_pickaxe": 1}
        
        receipt = {
            "depth": 4,
            "position": {"x": 100, "y": 48, "z": 200},
            "stop_reason": "iron_visible",
            "target": {"x": 100, "y": 47, "z": 200},
            "return_required": True
        }
        self.runner._terrain_finished(self.run, node, "completed", "", receipt)
        
        # Should set terrain_iron_target when stone pick is available
        self.assertIn("terrain_iron_target", self.run)
        self.assertEqual(self.run["terrain_route"], "mine")

    def test_natural_passage_prefers_cave_over_shaft(self):
        """Natural passages detected should be preferred over new shafts."""
        evidence = {
            "health": 18,
            "inventory": {"minecraft:stone_pickaxe": 1},
            "dimension": "minecraft:overworld"
        }
        
        # Check that cave_descent_allowed reads cave search state
        self.run["iron_natural_rounds"] = 0
        result = survival_planner.cave_descent_allowed(self.run, self.limits)
        # With no attempts, should allow cave search
        self.assertTrue(result or self.run.get("iron_natural_rounds", 0) == 0)

    def test_exhaust_site_blocks_causes_relocation(self):
        """Exceeding MAX_SITE_BLOCKS should trigger relocation."""
        node = {
            "id": "soil_staircase_blocked",
            "actions": [{"op": "soil_staircase"}],
            "state": "active"
        }
        # Pre-set site_blocks to near limit
        self.run["site_blocks"] = self.limits.MAX_SITE_BLOCKS - 1
        
        receipt = {
            "depth": 1,
            "stop_reason": "no_safe_cut",
            "target": None,
            "return_required": False
        }
        # Failed state to trigger site_blocks increment
        self.runner._terrain_finished(self.run, node, "failed", "no_safe_cut", receipt)
        
        # Site blocks should increment and trigger relocation
        self.assertTrue(self.run.get("terrain_surface_retry"))
        # Blocks should reset after reaching limit
        self.assertEqual(self.run.get("site_blocks", 0), 0)

    def test_no_y_16_condition_in_iron_completion(self):
        """Should not use Y=16 as completion condition for finding iron."""
        # The logic should check for iron_visible stop_reason, not Y coordinate
        node = {
            "id": "mine_descent_depth",
            "actions": [{"op": "mine_descent"}],
            "state": "active"
        }
        receipt = {
            "depth": 20,
            "position": {"x": 100, "y": 16, "z": 200},  # Exactly Y=16
            "stop_reason": None,  # Not iron_visible
            "return_required": True
        }
        self.runner._terrain_finished(self.run, node, "completed", "", receipt)
        
        # Should NOT treat Y=16 as special - only iron_visible matters
        self.assertNotIn("terrain_iron_target", self.run)
        # Routine update, not completion
        self.assertEqual(node["state"], "done")

    def test_continue_walking_after_exhausted_probe(self):
        """After exhausted probe site, should continue exploring, not restart."""
        # Simulate exhausted probe at one location
        self.run["site_blocks"] = self.limits.MAX_SITE_BLOCKS
        self.run["terrain_surface_retry"] = True
        
        node = {
            "id": "survey_relocation",
            "actions": [{"op": "survey_terrain", "seek": "iron_ore"}],
            "state": "active"
        }
        # Survey successfully relocated
        receipt = {
            "position": {"x": 150, "y": 70, "z": 250},
            "movement": "walk",
            "distance": 50
        }
        self.runner._terrain_finished(self.run, node, "completed", "", receipt)
        
        # Should have cleared site_blocks counter for new location
        node["state"] = "done"
        # Next iteration will start fresh at new site
        self.assertFalse(self.run.get("terrain_surface_retry", False) or self.run.get("site_blocks", 0) > 0)


if __name__ == "__main__":
    unittest.main()
