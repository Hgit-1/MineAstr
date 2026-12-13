"""The table-driven dispatcher must handle every skill its own table names.

Two defects were found by the v3 development benchmark (forest, seed
-2360454841290595300, round 110), which blocked at t=26 s with
"分派表登记了未知技能 craft" while the stone pickaxe was one craft away:

1. ``GOAL_CHAINS`` contains ``craft`` rows (planks, sticks, a spare pickaxe,
   torches), but ``goal_chain_plan`` only understood ``mine`` and ``smelt``.
   Any path that reached a craft row raised instead of planning.

2. ``charcoal`` was registered as a bare dict instead of a one-element tuple.
   ``dispatch_starter`` reads ``GOAL_CHAINS[output][0]``, so that row crashed
   with ``KeyError: 0`` for every caller that iterated the table.

Both are table-shape bugs, so they are tested as table properties: every row is
a tuple of dicts with a known skill, and a craft row whose inputs are on hand
produces a node instead of raising.
"""
from __future__ import annotations

import importlib
import sys
import tempfile
import types
import unittest
from pathlib import Path

package = types.ModuleType("mineastr_goal_chain_test")
package.__path__ = [str(Path(__file__).resolve().parents[1])]
sys.modules[package.__name__] = package
planner = importlib.import_module(f"{package.__name__}.survival_planner")
tables = importlib.import_module(f"{package.__name__}.survival_tables")
runner = importlib.import_module(f"{package.__name__}.task_runner")


def inventory(item, count=1):
    return {"kind": "inventory_at_least", "item": f"minecraft:{item}", "count": count}


def evidence(**items):
    payload = {"dimension": "minecraft:overworld", "health": 20, "inventory": {}}
    for key, value in items.items():
        payload["inventory"][f"minecraft:{key}"] = value
    return payload


class GoalChainShapeTests(unittest.TestCase):
    def test_every_row_is_a_non_empty_tuple_of_dicts(self):
        for output, chain in tables.GOAL_CHAINS.items():
            with self.subTest(output=output):
                self.assertIsInstance(chain, tuple,
                                      f"{output} must be a tuple: dispatch_starter reads [0]")
                self.assertTrue(chain, f"{output} must not be empty")
                for step in chain:
                    self.assertIsInstance(step, dict)

    def test_every_skill_is_one_the_planner_understands(self):
        understood = {"mine", "smelt", "craft", "hunt"}
        for output, chain in tables.GOAL_CHAINS.items():
            for step in chain:
                with self.subTest(output=output, step=step):
                    self.assertIn(step["skill"], understood,
                                  "a table row must name a skill goal_chain_plan can build")

    def test_a_craft_row_with_inputs_on_hand_plans_a_node(self):
        # Planks: 1 log -> 4 planks, no station.
        built = planner.goal_chain_plan(evidence(oak_log=1), {}, "oak_planks")
        self.assertIsNotNone(built, "a craft row with its inputs on hand must plan")
        node = built["nodes"][-1]
        self.assertEqual(node["id"], "tools_oak_planks")
        self.assertEqual(node["actions"], [{"op": "craft", "item": "minecraft:oak_planks", "count": 1}])

    def test_a_craft_row_missing_an_input_declines(self):
        # No log on hand: the chain has an upstream producer, so this function
        # must decline rather than emit a craft that cannot succeed.
        self.assertIsNone(planner.goal_chain_plan(evidence(), {}, "oak_planks"))

    def test_a_craft_row_with_a_station_needs_an_observed_table(self):
        # Sticks need 2 planks and a crafting table. Planks on hand but no table
        # in view: decline, so the caller plans the table instead.
        self.assertIsNone(planner.goal_chain_plan(evidence(oak_planks=4), {}, "stick"))
        targets = {"table": {"name": "minecraft:crafting_table", "dimension": "minecraft:overworld",
                             "x": 1, "y": 64, "z": 0}}
        built = planner.goal_chain_plan(evidence(oak_planks=4), targets, "stick")
        self.assertIsNotNone(built, "an observed table satisfies the station requirement")
        self.assertIn({"fact": {"kind": "block_is", "target": "table",
                                "block": "minecraft:crafting_table"}},
                      built["nodes"][-1]["requires"])

    def test_an_alternatives_row_needs_at_least_one_member(self):
        # A torch is 1 stick + (coal or charcoal). No fuel: decline.
        self.assertIsNone(planner.goal_chain_plan(evidence(stick=2), {}, "torch"))
        built = planner.goal_chain_plan(evidence(stick=2, coal=1), {}, "torch")
        self.assertIsNotNone(built, "coal satisfies the torch's alternative group")


class DispatchStarterTableTests(unittest.TestCase):
    def setUp(self):
        self.runner = runner.SurvivalRunner(lambda: None, None,
                                            path=Path(tempfile.mkdtemp()) / "runs.json")

    def test_the_spare_rule_never_raises_on_a_table_row(self):
        # Round 91's guard: after two failures the spare is not offered, and the
        # dispatcher must then fall through the rest of the table without
        # raising - the charcoal row used to crash here with KeyError: 0.
        data = evidence(stone_pickaxe=1, cobblestone=8, stick=4, crafting_table=1)
        self.assertIsNone(planner.dispatch_starter(data, {}, allow_spare=False))

    def test_a_craft_goal_is_dispatched_when_its_inputs_are_on_hand(self):
        plan = planner.dispatch_starter(evidence(oak_log=2), {})
        self.assertIsNotNone(plan, "a held log makes the planks row runnable")
        self.assertEqual([node["id"] for node in plan["nodes"]], ["tools_oak_planks"])


if __name__ == "__main__":
    unittest.main()
