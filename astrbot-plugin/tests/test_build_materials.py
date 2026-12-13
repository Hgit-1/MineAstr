"""Build-materials bridge: material gap -> gather plan (line B).

Covers gap arithmetic (both inventory key spellings), the log->planks
conversion annotation, expansion into a graph that task_graph.compile_graph
accepts, the hardcore hook refusing cave/mine gathering at low health,
night hunt degradation, and the empty-gap empty-plan contract.

Import style follows tests/test_worldmind.py (spec_from_file_location with a
stubbed astrbot.api), except the module under test lives in the plugin root
and imports its siblings relatively, so a minimal package shell pointing at
the plugin root is installed first (same pattern as test_goal_chain_table.py).
The placeholder package in test_survival.py is not touched.
"""
from __future__ import annotations

import importlib
import importlib.util
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# worldmind-style stub for the planner's transitive imports (survival_planner
# imports survival_limits + task_graph; astrobot is stubbed defensively).
api = sys.modules.setdefault("astrbot.api", types.ModuleType("astrbot.api"))
api.logger = types.SimpleNamespace(
    debug=lambda *_a, **_k: None, info=lambda *_a, **_k: None,
    warning=lambda *_a, **_k: None)

PKG = "mineastr_build_materials_test"
package = types.ModuleType(PKG)
package.__path__ = [str(ROOT)]
sys.modules.setdefault(PKG, package)

build_materials = importlib.import_module(f"{PKG}.build_materials")
planner = importlib.import_module(f"{PKG}.survival_planner")
graph = importlib.import_module(f"{PKG}.task_graph")


def target(name, x=0, y=64, z=0, **extra):
    return {"name": name, "x": x, "y": y, "z": z,
            "dimension": "minecraft:overworld", **extra}


def evidence(inventory=None, *, health=20, time_of_day="day", dimension="minecraft:overworld"):
    return {"dimension": dimension, "health": health, "time_of_day": time_of_day,
            "inventory": {f"minecraft:{k}": v for k, v in (inventory or {}).items()}}


def compile_plan(plan, ev, targets):
    """Mirror planner.validate_candidate's initial-evidence assembly."""
    initial = {**ev, "blocks": {key: f"minecraft:{t['name'].removeprefix('minecraft:')}"
                                      for key, t in targets.items()}}
    return graph.compile_graph(
        {"schema_version": plan["schema_version"], "nodes": plan["nodes"]},
        initial, plan["objective"])


class MaterialGapTests(unittest.TestCase):
    def test_missing_lists_shortfall_with_prefixed_and_bare_inventory(self):
        blueprint = [{"block": "oak_planks", "count": 10}, {"block": "cobblestone", "count": 8}]
        gap = build_materials.material_gap(
            blueprint, {"minecraft:oak_planks": 4, "cobblestone": 8})
        self.assertEqual(gap["missing"],
                         [{"item": "oak_planks", "need": 10, "have": 4}])

    def test_wish_style_cells_and_mapping_blueprints(self):
        # wish_plan projection['blocks'] rows: one row per cell, no count key.
        cells = [{"block": "oak_log", "offset": [0, 0, 0]},
                 {"block": "oak_log", "offset": [1, 0, 0]},
                 {"block": "minecraft:oak_planks", "offset": [0, 1, 0]}]
        gap = build_materials.material_gap(cells, {})
        by_item = {row["item"]: row for row in gap["missing"]}
        self.assertEqual(by_item["oak_log"], {"item": "oak_log", "need": 2, "have": 0})
        self.assertEqual(by_item["oak_planks"], {"item": "oak_planks", "need": 1, "have": 0})
        gap2 = build_materials.material_gap({"oak_log": 2}, {"oak_log": 1})
        self.assertEqual(gap2["missing"], [{"item": "oak_log", "need": 2, "have": 1}])

    def test_log_to_planks_is_convertible_with_source_amounts(self):
        gap = build_materials.material_gap(
            [{"block": "oak_planks", "count": 10}], {"oak_planks": 2, "oak_log": 2})
        self.assertEqual(len(gap["convertible"]), 1)
        row = gap["convertible"][0]
        self.assertEqual(row["item"], "oak_planks")
        self.assertEqual(row["via"], "craft")
        self.assertEqual(row["batches"], 2)          # short 8 / 4 per batch
        self.assertIsNone(row["station"])            # planks are hand-crafted
        self.assertEqual(row["sources"], [{"item": "oak_log", "count": 2}])

    def test_smelt_and_direct_dig_classification(self):
        gap = build_materials.material_gap(
            [{"block": "iron_ingot", "count": 2}, {"block": "cobblestone", "count": 3}], {})
        by_item = {row["item"]: row for row in gap["convertible"]}
        self.assertEqual(by_item["iron_ingot"]["via"], "smelt")
        self.assertEqual(by_item["iron_ingot"]["sources"],
                         [{"item": "raw_iron", "count": 2}])
        self.assertNotIn("cobblestone", by_item)  # digged directly, not converted

    def test_invalid_inputs_raise(self):
        with self.assertRaises(ValueError):
            build_materials.material_gap([{"offset": [0, 0, 0]}], {})
        with self.assertRaises(ValueError):
            build_materials.material_gap([{"block": "oak_log", "count": -1}], {})
        with self.assertRaises(ValueError):
            build_materials.material_gap([], {"oak_log": "many"})


class GatherPlanTests(unittest.TestCase):
    def test_empty_gap_returns_empty_plan(self):
        gap = build_materials.material_gap([{"block": "oak_log", "count": 1}], {"oak_log": 1})
        self.assertEqual(gap["missing"], [])
        plan = build_materials.gather_plan(gap, evidence({"oak_log": 1}), {})
        self.assertEqual(plan, {"schema_version": 1, "objective": None, "nodes": []})

    def test_log_to_planks_expands_and_compiles(self):
        # Need 8 oak_planks, have 2 logs + 1 visible log: craft 2 batches, dig 1.
        ev = evidence({"oak_log": 1})
        targets = {"block_0": target("oak_log", 3, 65, 1)}
        gap = build_materials.material_gap([{"block": "oak_planks", "count": 8}], {"oak_log": 1})
        plan = build_materials.gather_plan(gap, ev, targets)
        self.assertNotIn("blocked", plan)
        self.assertEqual(plan["objective"],
                         {"kind": "inventory_at_least", "item": "minecraft:oak_planks", "count": 8})
        ops = [step["op"] for node in plan["nodes"] for step in node["actions"]]
        self.assertTrue(set(ops) <= build_materials.GATHER_ACTIONS)
        self.assertIn("craft", ops)
        self.assertIn("dig_block", ops)

        compiled = compile_plan(plan, ev, targets)
        self.assertTrue(all(n["id"].startswith("bm_") for n in compiled))
        self.assertEqual(compiled[-1]["produces"][0]["item"], "minecraft:oak_planks")
        graph.bindings(compiled, targets)  # every target ref is observed

    def test_cobblestone_dig_with_tool_compiles(self):
        ev = evidence({"stone_pickaxe": 1})
        targets = {"block_0": target("stone", 1, 63, 0), "block_1": target("stone", 2, 63, 0)}
        gap = build_materials.material_gap([{"block": "cobblestone", "count": 2}], {})
        plan = build_materials.gather_plan(gap, ev, targets)
        self.assertNotIn("blocked", plan)
        compiled = compile_plan(plan, ev, targets)
        self.assertEqual(len(compiled), 4)  # break/collect x2, counts chained
        self.assertEqual(compiled[-1]["produces"][0]["count"], 2)

    def test_unexpandable_gap_returns_blocked_not_empty_graph(self):
        # No visible log and no log in bag: must say so, not emit an empty plan.
        gap = build_materials.material_gap([{"block": "oak_planks", "count": 4}], {})
        plan = build_materials.gather_plan(gap, evidence(), {})
        self.assertIn("blocked", plan)
        self.assertIn("oak_log", plan["blocked"])
        self.assertNotIn("nodes", plan)

    def test_unknown_item_blocked_and_bad_gap_shape_raises(self):
        plan = build_materials.gather_plan(
            {"missing": [{"item": "unobtainium", "need": 1}]}, evidence(), {})
        self.assertIn("blocked", plan)
        with self.assertRaises(ValueError):
            build_materials.gather_plan({"missing": [{"need": 1}]}, evidence(), {})


class HardcoreHookTests(unittest.TestCase):
    def test_hardcore_low_health_refuses_cave_mine_gathering_but_allows_surface(self):
        ev = evidence({"stone_pickaxe": 1}, health=10)
        cave_targets = {"block_0": target("iron_ore", 5, 20, 5, zone="cave")}
        gap = build_materials.material_gap([{"block": "raw_iron", "count": 1}], {})
        plan = build_materials.gather_plan(gap, ev, cave_targets, hardcore=True)
        self.assertIn("blocked", plan)
        self.assertIn("血量", plan["blocked"])

        surface = build_materials.gather_plan(
            build_materials.material_gap([{"block": "oak_log", "count": 1}], {}),
            ev, {"block_0": target("oak_log", 1, 64, 1)}, hardcore=True)
        self.assertNotIn("blocked", surface)  # collect-only surface work allowed

    def test_hardcore_hook_off_by_default(self):
        ev = evidence({"stone_pickaxe": 1}, health=10)
        gap = build_materials.material_gap([{"block": "raw_iron", "count": 1}], {})
        plan = build_materials.gather_plan(
            gap, ev, {"block_0": target("iron_ore", 5, 20, 5, zone="cave")})
        self.assertNotIn("blocked", plan)

    def test_hardcore_night_degrades_hunt_gap_to_wait(self):
        ev = evidence(health=20, time_of_day="night")
        gap = build_materials.material_gap([{"block": "beef", "count": 1}], {})
        plan = build_materials.gather_plan(gap, ev, {}, hardcore=True)
        self.assertIn("blocked", plan)
        self.assertIn("夜间", plan["blocked"])
        # hunt is never in the gather whitelist, day or night:
        day = build_materials.gather_plan(gap, evidence(health=20), {}, hardcore=True)
        self.assertIn("blocked", day)
        self.assertIn("白名单", day["blocked"])

    def test_hardcore_tightens_budgets(self):
        ev = evidence({"oak_log": 1}, health=20)
        gap = build_materials.material_gap([{"block": "oak_planks", "count": 4}], {"oak_log": 1})
        plan = build_materials.gather_plan(gap, ev, {}, hardcore=True)
        self.assertNotIn("blocked", plan)
        for node in plan["nodes"]:
            self.assertEqual(node["budget"]["attempts"], 1)
            self.assertLessEqual(node["budget"]["seconds"], 60)


if __name__ == "__main__":
    unittest.main()
